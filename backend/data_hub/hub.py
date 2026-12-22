"""P0-02: Unified DataHub with Multi-Source Cloud-Resilient Fallbacks, Explicit Cache Provenance,
and Independent Per-Service Health Monitoring.

NEVER reports "正常" just because the server is up — every service tracks its real last call!
NEVER fabricates prices on upstream failure!
"""

from __future__ import annotations

import time
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from backend.config import (
    ALPACA_API_KEY,
    FUNDAMENTAL_TTL_SECONDS,
    FUTURES_TTL_SECONDS,
    HISTORY_TTL_SECONDS,
    QUOTE_TTL_SECONDS,
    STALE_DATA_WARNING_DAYS,
    TUSHARE_TOKEN,
)
from backend.data_hub.adapter_cn import (
    fetch_cffex_futures_live,
    fetch_cn_fundamentals,
    fetch_cn_history_akshare,
    fetch_cn_history_sina,
    fetch_cn_history_tencent,
    fetch_cn_history_tushare,
    fetch_cn_history_yahoo,
    fetch_cn_market_breadth_and_sectors,
    fetch_cn_quote_sina,
    fetch_cn_quote_tencent,
    fetch_usdcny_fx,
)
from backend.data_hub.adapter_us import (
    fetch_us_history_stooq,
    fetch_us_history_yahoo_http,
    fetch_us_history_yfinance,
    fetch_us_quote_and_fundamentals,
)
from backend.data_hub.models import DataProvenance, MarketDataUnavailableError, normalize_symbol
from backend.db import cache_get, cache_get_stale, cache_set, load_ohlcv_df, save_ohlcv_df


def _utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


class ServiceHealthRegistry:
    """Tracks genuine live operational status for each of the 6 independent subsystems."""

    SERVICE_LABELS = {
        "cn_equity_feed": "A股行情服务",
        "cn_futures_feed": "股指期货行情服务",
        "us_equity_feed": "美股行情服务",
        "fundamental_feed": "财务数据服务",
        "factor_engine": "因子计算服务",
        "scanner_service": "股票扫描服务",
    }

    def __init__(self) -> None:
        self._state: Dict[str, Dict[str, Any]] = {
            k: {
                "service_key": k,
                "name": label,
                "status": "待检测",  # 正常 | 延迟 | 使用历史缓存 | 部分数据可用 | 暂不可用 | 待检测
                "source": None,
                "last_success_at": None,
                "last_attempt_at": None,
                "latency_ms": None,
                "detail": "尚未触发请求",
            }
            for k, label in self.SERVICE_LABELS.items()
        }

    def record(
        self,
        key: str,
        status: str,
        source: Optional[str] = None,
        latency_ms: Optional[float] = None,
        detail: str = "",
        succeeded: bool = True,
    ) -> None:
        if key not in self._state:
            return
        now = _utc_now_str()
        entry = self._state[key]
        entry["status"] = status
        entry["last_attempt_at"] = now
        if source:
            entry["source"] = source
        if latency_ms is not None:
            entry["latency_ms"] = round(latency_ms, 1)
        if detail:
            entry["detail"] = detail
        if succeeded:
            entry["last_success_at"] = now

    def snapshot(self) -> Dict[str, Any]:
        services = list(self._state.values())
        statuses = [s["status"] for s in services if s["status"] != "待检测"]
        if not statuses:
            overall = "待检测"
        elif any(st == "暂不可用" for st in statuses):
            overall = "部分服务异常"
        elif any(st in ("使用历史缓存", "部分数据可用", "延迟") for st in statuses):
            overall = "部分延迟/降级"
        else:
            overall = "全部正常"
        return {"overall_status": overall, "services": self._state, "checked_at": _utc_now_str()}


class UnifiedDataHub:
    """Single source of truth for all A-share, CFFEX futures, US stock & ETF market data."""

    def __init__(self) -> None:
        self.simulate_outage: bool = False
        self.simulate_outage_market: Optional[str] = None  # None = all, or "CN" / "US"
        self.health = ServiceHealthRegistry()

    def _is_outage_active(self, market: str) -> bool:
        if not self.simulate_outage:
            return False
        if self.simulate_outage_market is None:
            return True
        return self.simulate_outage_market.upper() == market.upper()

    def _check_staleness(self, df: pd.DataFrame) -> Tuple[bool, Optional[str]]:
        if df is None or df.empty:
            return True, "历史K线数据为空"
        last_dt = pd.to_datetime(df["trade_date"].iloc[-1]).date()
        gap_days = (date.today() - last_dt).days
        if gap_days > STALE_DATA_WARNING_DAYS:
            return True, f"最新行情日期 {last_dt.isoformat()} 距今已超过 {gap_days} 天，数据已过期，暂停生成新交易信号"
        return False, None

    def get_ohlcv(
        self,
        raw_symbol: str,
        market_hint: Optional[str] = None,
        is_index: bool = False,
        days: int = 420,
        force_refresh: bool = False,
        allow_cache_on_outage: bool = False,
    ) -> Tuple[pd.DataFrame, DataProvenance]:
        norm = normalize_symbol(raw_symbol, market_hint)
        market = "CN" if norm["market"] in ("CN", "CN_FUTURES") else "US"
        symbol = norm["symbol"]
        svc_key = "cn_equity_feed" if market == "CN" else "us_equity_feed"
        cache_tag = f"idx_{symbol}" if is_index else symbol
        attempted: List[str] = []
        t0 = time.perf_counter()

        if self._is_outage_active(market):
            self.health.record(svc_key, "暂不可用", source="outage_simulated", detail=f"{symbol} 上游行情接口断开", succeeded=False)
            if allow_cache_on_outage:
                cached = load_ohlcv_df(market, cache_tag, min_rows=15)
                if cached is not None:
                    df = cached["df"]
                    last_dt = str(pd.to_datetime(df["trade_date"].iloc[-1]).date())
                    is_stale, stale_msg = self._check_staleness(df)
                    self.health.record(
                        svc_key, "使用历史缓存", source=cached["source"],
                        detail=f"实时接口断开，已回退历史缓存({last_dt})", succeeded=False,
                    )
                    prov = DataProvenance(
                        source=cached["source"],
                        market=market,
                        quote_time=last_dt,
                        fetched_at=str(cached["fetched_at"]),
                        delay_note="实时接口故障，已降级读取历史缓存（非实时行情）",
                        coverage=f"{len(df)}个交易日OHLCV(缓存)",
                        sync_status="STALE" if is_stale else "DEGRADED_CACHE",
                        is_stale=True,  # Outage fallback ALWAYS flagged stale/non-realtime
                        from_cache=True,
                        warnings=[stale_msg or "上游行情接口断开，当前仅展示历史缓存数据，暂停生成新交易信号。"],
                    )
                    return df, prov
            raise MarketDataUnavailableError(
                symbol=symbol,
                market=market,
                reason="上游行情接口中断（严格防造假模式：拒绝生成虚构行情与交易结论）",
                attempted_sources=["live_adapter_primary", "live_adapter_fallback"],
            )

        # 1. Fresh DuckDB OHLCV cache check
        if not force_refresh:
            cached = load_ohlcv_df(market, cache_tag, min_rows=20)
            if cached is not None:
                age_sec = (datetime.now(timezone.utc).replace(tzinfo=None) - cached["fetched_at"]).total_seconds()
                if age_sec < HISTORY_TTL_SECONDS:
                    df = cached["df"]
                    is_stale, stale_msg = self._check_staleness(df)
                    ms = (time.perf_counter() - t0) * 1000.0
                    self.health.record(
                        svc_key,
                        "使用历史缓存" if is_stale else "正常",
                        source=cached["source"],
                        latency_ms=ms,
                        detail=f"{symbol} 命中本地有效缓存 ({int(age_sec)}s前更新)",
                        succeeded=not is_stale,
                    )
                    prov = DataProvenance(
                        source=cached["source"],
                        market=market,
                        quote_time=str(pd.to_datetime(df["trade_date"].iloc[-1]).date()),
                        fetched_at=str(cached["fetched_at"]),
                        delay_note="日线历史(本地有效缓存)",
                        coverage=f"{len(df)}个交易日OHLCV",
                        sync_status="STALE" if is_stale else "OK",
                        is_stale=is_stale,
                        from_cache=True,
                        warnings=[stale_msg] if stale_msg else [],
                    )
                    return df, prov

        # 2. Live multi-source fetch chain (cloud-resilient!)
        df: Optional[pd.DataFrame] = None
        source = ""
        if market == "CN":
            fetchers = [
                fetch_cn_history_tushare,
                fetch_cn_history_tencent,
                fetch_cn_history_sina,
                fetch_cn_history_yahoo,
                fetch_cn_history_akshare,
            ]
            for fn in fetchers:
                df, source = fn(symbol, days=days, is_index=is_index)
                if source != "tushare(not_configured)":
                    attempted.append(source)
                if df is not None and len(df) >= 15:
                    break
        else:
            df, _meta, source = fetch_us_history_yahoo_http(symbol, range_str="2y")
            attempted.append(source)
            if df is None or len(df) < 15:
                df, source = fetch_us_history_yfinance(symbol, period="2y")
                attempted.append(source)
            if df is None or len(df) < 15:
                df, source = fetch_us_history_stooq(symbol)
                attempted.append(source)

        ms = (time.perf_counter() - t0) * 1000.0
        # 3. Validate & persist
        if df is not None and len(df) >= 15:
            df = df.dropna(subset=["close"]).sort_values("trade_date").reset_index(drop=True)
            df = df[df["close"] > 0].reset_index(drop=True)
            if len(df) >= 15:
                save_ohlcv_df(market, cache_tag, df, source)
                is_stale, stale_msg = self._check_staleness(df)
                self.health.record(
                    svc_key,
                    "延迟" if is_stale else "正常",
                    source=source,
                    latency_ms=ms,
                    detail=f"{symbol} 实盘日线拉取成功 ({len(df)} bars, {ms:.0f}ms)",
                    succeeded=True,
                )
                prov = DataProvenance(
                    source=source,
                    market=market,
                    quote_time=str(pd.to_datetime(df["trade_date"].iloc[-1]).date()),
                    delay_note="A股复权日线" if market == "CN" else "美股复权日线",
                    coverage=f"{len(df)}个交易日OHLCV",
                    sync_status="STALE" if is_stale else "OK",
                    is_stale=is_stale,
                    from_cache=False,
                    warnings=[stale_msg] if stale_msg else [],
                )
                return df, prov

        # 4. Degraded stale cache fallback (explicitly flagged, never silently passed as live!)
        cached = load_ohlcv_df(market, cache_tag, min_rows=15)
        if cached is not None:
            df = cached["df"]
            self.health.record(
                svc_key, "使用历史缓存", source=cached["source"], latency_ms=ms,
                detail=f"{symbol} 实时源失败({', '.join(attempted)})，回退至历史缓存", succeeded=False,
            )
            prov = DataProvenance(
                source=cached["source"],
                market=market,
                quote_time=str(pd.to_datetime(df["trade_date"].iloc[-1]).date()),
                fetched_at=str(cached["fetched_at"]),
                delay_note="历史缓存回退(实时源暂不可用)",
                coverage=f"{len(df)}个交易日OHLCV(缓存)",
                sync_status="STALE",
                is_stale=True,
                from_cache=True,
                warnings=[f"实时行情源失败({', '.join(attempted)})，当前展示过期缓存，暂停生成新交易信号。"],
            )
            return df, prov

        # 5. Refuse fabrication
        self.health.record(svc_key, "暂不可用", source=",".join(attempted), latency_ms=ms, detail=f"{symbol} 全部数据源失败", succeeded=False)
        raise MarketDataUnavailableError(
            symbol=symbol,
            market=market,
            reason="所有真实数据源均未返回有效K线数据，且无可用历史缓存。",
            attempted_sources=attempted,
        )

    def get_stock_snapshot(
        self,
        raw_symbol: str,
        market_hint: Optional[str] = None,
        include_fundamentals: bool = True,
        force_refresh: bool = False,
        allow_cache_on_outage: bool = False,
        fast_scan: bool = False,
    ) -> Dict[str, Any]:
        """Unified live quote + audited fundamentals + OHLCV + explicit provenance."""
        norm = normalize_symbol(raw_symbol, market_hint)
        market = "CN" if norm["market"] in ("CN", "CN_FUTURES") else "US"
        symbol = norm["symbol"]

        df, hist_prov = self.get_ohlcv(
            symbol, market_hint=market, is_index=False, force_refresh=force_refresh,
            allow_cache_on_outage=allow_cache_on_outage,
        )

        quote_key = f"quote:{market}:{symbol}"
        fund_key = f"fund:{market}:{symbol}"

        quote: Optional[Dict[str, Any]] = None
        if not force_refresh and not self._is_outage_active(market):
            c_q = cache_get(quote_key)
            if c_q:
                quote = c_q["data"]

        if quote is None:
            if market == "CN":
                if not self._is_outage_active(market):
                    quote = fetch_cn_quote_tencent(symbol) or fetch_cn_quote_sina(symbol)
                if quote is None:
                    last = df.iloc[-1]
                    prev = df.iloc[-2] if len(df) >= 2 else last
                    chg = float(last["close"] - prev["close"])
                    quote = {
                        "market": "CN",
                        "symbol": symbol,
                        "name": symbol,
                        "sector": "A股综合",
                        "price": round(float(last["close"]), 4),
                        "prev_close": round(float(prev["close"]), 4),
                        "open": round(float(last["open"]), 4),
                        "high": round(float(last["high"]), 4),
                        "low": round(float(last["low"]), 4),
                        "change": round(chg, 4),
                        "change_pct": round(chg / float(prev["close"]) * 100.0, 2) if prev["close"] else 0.0,
                        "volume": float(last["volume"]),
                        "amount": float(last["amount"]),
                        "currency": "CNY",
                        "quote_time": hist_prov.quote_time,
                        "source": hist_prov.source,
                        "delay_note": "日线收盘价(实时快照暂不可用)",
                        "is_st": False,
                        "is_suspended": float(last["volume"]) <= 0,
                        "is_limit_up": False,
                        "is_limit_down": False,
                    }
            else:
                meta = None
                if not self._is_outage_active(market) and not fast_scan:
                    _, meta, _ = fetch_us_history_yahoo_http(symbol, range_str="1mo")
                quote = fetch_us_quote_and_fundamentals(symbol, df=df, meta=meta, include_fundamentals=include_fundamentals, fast_scan=fast_scan)
            if not self._is_outage_active(market):
                cache_set(quote_key, quote, quote.get("source", hist_prov.source), QUOTE_TTL_SECONDS)

        fundamentals: Dict[str, Any] = {}
        if include_fundamentals:
            t_f = time.perf_counter()
            c_f = None if force_refresh else cache_get(fund_key)
            if c_f:
                fundamentals = c_f["data"]
            else:
                if market == "CN":
                    fundamentals = fetch_cn_fundamentals(symbol, quote=quote)
                else:
                    fundamentals = {
                        k: quote.get(k)
                        for k in (
                            "pe_ttm", "pb", "ps", "ev_ebitda", "fcf_yield",
                            "roe", "roa", "gross_margin", "net_margin", "debt_to_asset",
                            "operating_cashflow_ratio", "revenue_growth", "net_profit_growth",
                            "eps_growth", "cashflow_growth", "sector", "industry",
                            "total_market_cap", "dividend_yield_pct", "fiscal_period",
                            "news", "borrow_info",
                        )
                    }
                    fundamentals["source"] = quote.get("fundamental_source", "unavailable")
                if fundamentals.get("source") != "unavailable":
                    cache_set(fund_key, fundamentals, str(fundamentals.get("source", "basic")), FUNDAMENTAL_TTL_SECONDS)

            # Update real fundamental_feed health
            key_fund_vals = [fundamentals.get(k) for k in ("pe_ttm", "pb", "roe", "gross_margin", "revenue_growth", "net_profit_growth")]
            present = sum(1 for v in key_fund_vals if v is not None)
            f_ms = (time.perf_counter() - t_f) * 1000.0
            if present >= 4:
                self.health.record("fundamental_feed", "正常", source=str(fundamentals.get("source")), latency_ms=f_ms,
                                   detail=f"{symbol} 财务核心指标命中 {present}/6 ({fundamentals.get('fiscal_period') or '最新'})", succeeded=True)
            elif present >= 1:
                self.health.record("fundamental_feed", "部分数据可用", source=str(fundamentals.get("source")), latency_ms=f_ms,
                                   detail=f"{symbol} 仅获取 {present}/6 项核心财务指标", succeeded=True)
            else:
                self.health.record("fundamental_feed", "暂不可用", source="unavailable", latency_ms=f_ms,
                                   detail=f"{symbol} 财务指标全部缺失（已按P0-03严禁填50分）", succeeded=False)

        if fundamentals.get("sector") and (not quote.get("sector") or quote["sector"] == "A股综合"):
            quote["sector"] = fundamentals["sector"]

        provenance = DataProvenance(
            source=f"{quote.get('source', hist_prov.source)} | {hist_prov.source}",
            market=market,
            quote_time=str(quote.get("quote_time") or hist_prov.quote_time),
            fetched_at=hist_prov.fetched_at,
            delay_note=str(quote.get("delay_note") or hist_prov.delay_note),
            coverage=f"实时/日线快照 + {len(df)}日OHLCV + {'财务/新闻(' + str(fundamentals.get('source', '无')) + ')' if include_fundamentals else '量价数据'}",
            sync_status=hist_prov.sync_status,
            is_stale=hist_prov.is_stale,
            from_cache=hist_prov.from_cache,
            warnings=list(hist_prov.warnings),
        )

        return {
            "market": market,
            "symbol": symbol,
            "quote": quote,
            "fundamentals": fundamentals,
            "ohlcv": df,
            "provenance": provenance.to_dict(),
        }

    def get_cffex_futures(self, force_refresh: bool = False) -> Dict[str, Any]:
        t0 = time.perf_counter()
        if self._is_outage_active("CN"):
            self.health.record("cn_futures_feed", "暂不可用", source="outage_simulated", detail="中金所期货接口中断", succeeded=False)
            stale = cache_get_stale("cffex:futures:live")
            if stale:
                self.health.record("cn_futures_feed", "使用历史缓存", source=stale["source"], detail="期货实时源断开，回退历史缓存", succeeded=False)
                return {**stale["data"], "provenance": DataProvenance(
                    source=stale["source"], market="CN_FUTURES", quote_time=stale["data"].get("market_date", ""),
                    delay_note="期货实时源断开，展示历史缓存（非实时）", coverage="IF/IH/IC/IM(缓存)",
                    sync_status="STALE", is_stale=True, from_cache=True,
                    warnings=["中金所期货实时接口断开，当前为历史缓存，暂停生成新期货对冲指令。"],
                ).to_dict()}
            raise MarketDataUnavailableError("IF/IH/IC/IM", "CN_FUTURES", "模拟中金所期货接口故障", ["sina:CFFEX"])

        key = "cffex:futures:live"
        if not force_refresh:
            cached = cache_get(key)
            if cached:
                self.health.record("cn_futures_feed", "正常", source=cached["source"], latency_ms=(time.perf_counter() - t0) * 1000,
                                   detail="命中中金所合约有效缓存", succeeded=True)
                return {**cached["data"], "provenance": DataProvenance(
                    source=cached["source"], market="CN_FUTURES", quote_time=cached["data"].get("market_date", ""),
                    delay_note="中金所股指期货准实时行情(有效缓存)", coverage="IF/IH/IC/IM主力连续 + 实际可交易月份合约",
                    sync_status="OK", from_cache=True,
                ).to_dict()}

        data, source = fetch_cffex_futures_live()
        ms = (time.perf_counter() - t0) * 1000.0
        has_any = any(bool(p.get("tradable_contracts")) for p in data.get("products", {}).values())
        if has_any:
            cache_set(key, data, source, FUTURES_TTL_SECONDS)
            self.health.record("cn_futures_feed", "正常", source=source, latency_ms=ms, detail=f"IF/IH/IC/IM实盘报价正常 ({ms:.0f}ms)", succeeded=True)
            return {**data, "provenance": DataProvenance(
                source=source, market="CN_FUTURES", quote_time=data.get("market_date", ""),
                delay_note="中金所IF/IH/IC/IM实际月份合约报价", coverage="IF/IH/IC/IM主力连续 + 实际可交易月份合约",
                sync_status="OK", from_cache=False,
            ).to_dict()}

        stale = cache_get_stale(key)
        if stale:
            self.health.record("cn_futures_feed", "使用历史缓存", source=stale["source"], latency_ms=ms, detail="实时源失败，已回退历史缓存", succeeded=False)
            return {**stale["data"], "provenance": DataProvenance(
                source=stale["source"], market="CN_FUTURES", quote_time=stale["data"].get("market_date", ""),
                delay_note="期货实时源暂不可用，展示过期缓存", coverage="IF/IH/IC/IM",
                sync_status="STALE", is_stale=True, from_cache=True,
                warnings=["中金所期货实时行情刷新失败，当前价格为缓存值，暂停生成新期货对冲指令。"],
            ).to_dict()}

        self.health.record("cn_futures_feed", "暂不可用", source=source, latency_ms=ms, detail="无法获取中金所期货报价", succeeded=False)
        raise MarketDataUnavailableError("IF/IH/IC/IM", "CN_FUTURES", "无法获取中金所IF/IH/IC/IM实际可交易合约行情", [source])

    def get_cn_breadth(self, force_refresh: bool = False) -> Dict[str, Any]:
        key = "cn:breadth"
        if not force_refresh:
            c = cache_get(key)
            if c:
                return c["data"]
        data = fetch_cn_market_breadth_and_sectors()
        cache_set(key, data, data.get("source", "cn_breadth"), 300)
        return data

    def get_fx_usdcny(self, force_refresh: bool = False) -> Dict[str, Any]:
        key = "fx:usdcny"
        if not force_refresh:
            c = cache_get(key)
            if c:
                return c["data"]
        data = fetch_usdcny_fx()
        if data.get("rate"):
            cache_set(key, data, data["source"], 600)
        return data

    def get_data_sources_status(self) -> Dict[str, Any]:
        return {
            "simulated_outage": self.simulate_outage,
            "simulated_outage_market": self.simulate_outage_market,
            "service_health": self.health.snapshot(),
            "connected_free_sources": [
                {"name": "Tencent Finance (qt / fqkline / kline)", "markets": ["CN A-Share", "CN Indices"], "type": "A股快照 + 日线主源", "status": "ACTIVE"},
                {"name": "Sina Finance (CN_MarketData / hq.sinajs.cn)", "markets": ["CN A-Share", "CN Futures IF/IH/IC/IM", "USD/CNY FX"], "type": "A股全球云端日线回退 + 中金所实际月份合约 + 汇率", "status": "ACTIVE"},
                {"name": "Yahoo Finance v8 / yfinance / Stooq", "markets": ["US Stocks", "US ETFs", "CN A-Share Cloud Fallback (.SS/.SZ)"], "type": "复权日线、盘前盘后与海外云节点A股容灾", "status": "ACTIVE"},
                {"name": "Official US SEC EDGAR XBRL (data.sec.gov)", "markets": ["US Equities"], "type": "官方10-K/10-Q经审计财务指标（PE/PB/ROE/毛利率/增速/现金流）", "status": "ACTIVE"},
                {"name": "AKShare (Sina/Eastmoney)", "markets": ["CN Fundamentals", "CN News"], "type": "A股财务分析指标与公开新闻", "status": "ACTIVE"},
            ],
            "optional_api_key_sources": [
                {
                    "name": "Tushare Pro",
                    "env_var": "TUSHARE_TOKEN",
                    "status": "CONFIGURED" if TUSHARE_TOKEN else "NOT_CONFIGURED (可选，建议2000+积分以获得最稳定A股财务三表与复权)",
                    "benefit": "云端服务器高稳定A股日线、复权因子、财务三表及指数成分",
                },
                {
                    "name": "Alpaca Markets API",
                    "env_var": "ALPACA_API_KEY / ALPACA_SECRET_KEY",
                    "status": "CONFIGURED" if ALPACA_API_KEY else "NOT_CONFIGURED (可选，免费纸面账户可查可做空标志)",
                    "benefit": "美股可做空(shortable)与易借券(ETB)状态核验（实时费率仍需实盘券商如IBKR）",
                },
            ],
            "limitations": [
                "免费公开接口存在约3秒–15分钟延迟，不适合高频交易。",
                "未连接实盘券商融券池（如IBKR/Alpaca）时，美股借券资格与年化费率严格标记为“待确认/未知”，绝不按0成本处理。",
                "若Render免费容器休眠重启，本地DuckDB缓存会重新预热；建议配置可选TUSHARE_TOKEN提升海外节点A股财务覆盖率。",
            ],
        }


data_hub = UnifiedDataHub()
