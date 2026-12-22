"""Unified DataHub: caching, validation, fallback, staleness checks, and strict no-fabrication guard."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from backend.config import (
    FUNDAMENTAL_TTL_SECONDS,
    FUTURES_TTL_SECONDS,
    HISTORY_TTL_SECONDS,
    QUOTE_TTL_SECONDS,
    STALE_DATA_WARNING_DAYS,
    TUSHARE_TOKEN,
    ALPACA_API_KEY,
)
from backend.data_hub.adapter_cn import (
    fetch_cffex_futures_live,
    fetch_cn_fundamentals,
    fetch_cn_history_akshare,
    fetch_cn_history_tencent,
    fetch_cn_market_breadth_and_sectors,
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


class UnifiedDataHub:
    """Single source of truth for all A-share, CFFEX futures, US stock & ETF market data."""

    def __init__(self) -> None:
        # Simulation switch ONLY for Scenario 7 automated testing (simulates upstream outage)
        self.simulate_outage: bool = False

    def _check_staleness(self, df: pd.DataFrame, market: str) -> Tuple[bool, Optional[str]]:
        if df is None or df.empty:
            return True, "历史K线数据为空"
        last_dt = pd.to_datetime(df["trade_date"].iloc[-1]).date()
        # Allow weekends & public holidays (up to STALE_DATA_WARNING_DAYS calendar days)
        gap_days = (date.today() - last_dt).days
        if gap_days > STALE_DATA_WARNING_DAYS:
            return True, f"最新行情日期 {last_dt.isoformat()} 距今已超过 {gap_days} 天，数据可能过期"
        return False, None

    def get_ohlcv(
        self,
        raw_symbol: str,
        market_hint: Optional[str] = None,
        is_index: bool = False,
        days: int = 420,
        force_refresh: bool = False,
    ) -> Tuple[pd.DataFrame, DataProvenance]:
        norm = normalize_symbol(raw_symbol, market_hint)
        market = "CN" if norm["market"] in ("CN", "CN_FUTURES") else "US"
        symbol = norm["symbol"]
        cache_tag = f"idx_{symbol}" if is_index else symbol
        attempted: List[str] = []

        if self.simulate_outage:
            raise MarketDataUnavailableError(
                symbol=symbol,
                market=market,
                reason="模拟上游行情接口全部中断（严格防造假模式：禁止生成虚构行情与交易建议）",
                attempted_sources=["live_adapter_primary", "live_adapter_fallback"],
            )

        # 1. Fresh DuckDB OHLCV cache check
        if not force_refresh:
            cached = load_ohlcv_df(market, cache_tag, min_rows=20)
            if cached is not None:
                age_sec = (datetime.now(timezone.utc).replace(tzinfo=None) - cached["fetched_at"]).total_seconds()
                if age_sec < HISTORY_TTL_SECONDS:
                    df = cached["df"]
                    is_stale, stale_msg = self._check_staleness(df, market)
                    prov = DataProvenance(
                        source=cached["source"],
                        market=market,
                        quote_time=str(pd.to_datetime(df["trade_date"].iloc[-1]).date()),
                        delay_note="日线复权历史(本地DuckDB缓存)",
                        coverage=f"{len(df)}个交易日OHLCV",
                        sync_status="STALE" if is_stale else "OK",
                        is_stale=is_stale,
                        from_cache=True,
                        warnings=[stale_msg] if stale_msg else [],
                    )
                    return df, prov

        # 2. Live multi-source fetch
        df: Optional[pd.DataFrame] = None
        source = ""
        if market == "CN":
            df, source = fetch_cn_history_tencent(symbol, days=days, is_index=is_index)
            attempted.append(source)
            if df is None or len(df) < 15:
                df, source = fetch_cn_history_akshare(symbol, days=days, is_index=is_index)
                attempted.append(source)
        else:
            df, _meta, source = fetch_us_history_yahoo_http(symbol, range_str="2y")
            attempted.append(source)
            if df is None or len(df) < 15:
                df, source = fetch_us_history_yfinance(symbol, period="2y")
                attempted.append(source)
            if df is None or len(df) < 15:
                df, source = fetch_us_history_stooq(symbol)
                attempted.append(source)

        # 3. Validate & persist
        if df is not None and len(df) >= 15:
            df = df.dropna(subset=["close"]).sort_values("trade_date").reset_index(drop=True)
            # Sanity check: positive prices
            df = df[df["close"] > 0].reset_index(drop=True)
            if len(df) >= 15:
                save_ohlcv_df(market, cache_tag, df, source)
                is_stale, stale_msg = self._check_staleness(df, market)
                prov = DataProvenance(
                    source=source,
                    market=market,
                    quote_time=str(pd.to_datetime(df["trade_date"].iloc[-1]).date()),
                    delay_note="A股前复权日线" if market == "CN" else "美股复权日线",
                    coverage=f"{len(df)}个交易日OHLCV",
                    sync_status="STALE" if is_stale else "OK",
                    is_stale=is_stale,
                    from_cache=False,
                    warnings=[stale_msg] if stale_msg else [],
                )
                return df, prov

        # 4. Degraded stale cache fallback (explicitly flagged, never silently passed as fresh)
        cached = load_ohlcv_df(market, cache_tag, min_rows=15)
        if cached is not None:
            df = cached["df"]
            prov = DataProvenance(
                source=cached["source"],
                market=market,
                quote_time=str(pd.to_datetime(df["trade_date"].iloc[-1]).date()),
                delay_note="历史缓存回退(实时源暂不可用)",
                coverage=f"{len(df)}个交易日OHLCV",
                sync_status="STALE",
                is_stale=True,
                from_cache=True,
                warnings=[f"实时行情源失败({', '.join(attempted)})，当前展示过期缓存，请勿直接依此下单。"],
            )
            return df, prov

        # 5. Refuse fabrication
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
    ) -> Dict[str, Any]:
        """Unified live quote + fundamentals + OHLCV + explicit provenance for any CN or US stock/ETF."""
        norm = normalize_symbol(raw_symbol, market_hint)
        market = "CN" if norm["market"] in ("CN", "CN_FUTURES") else "US"
        symbol = norm["symbol"]

        if self.simulate_outage:
            raise MarketDataUnavailableError(
                symbol=symbol,
                market=market,
                reason="行情数据源故障（已触发断路保护，禁止生成虚构数据）",
                attempted_sources=["primary_feed", "fallback_feed"],
            )

        df, hist_prov = self.get_ohlcv(symbol, market_hint=market, is_index=False, force_refresh=force_refresh)

        quote_key = f"quote:{market}:{symbol}"
        fund_key = f"fund:{market}:{symbol}"

        quote: Optional[Dict[str, Any]] = None
        if not force_refresh:
            c_q = cache_get(quote_key)
            if c_q:
                quote = c_q["data"]

        if quote is None:
            if market == "CN":
                quote = fetch_cn_quote_tencent(symbol)
                if quote is None:
                    # Derive from latest real OHLCV bar (still 100% real exchange data)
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
                _df_y, meta, _src = fetch_us_history_yahoo_http(symbol, range_str="1mo")
                quote = fetch_us_quote_and_fundamentals(symbol, df=df, meta=meta)
            cache_set(quote_key, quote, quote.get("source", hist_prov.source), QUOTE_TTL_SECONDS)

        fundamentals: Dict[str, Any] = {}
        if include_fundamentals:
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
                            "total_market_cap", "news", "borrow_info", "source",
                        )
                    }
                cache_set(fund_key, fundamentals, str(fundamentals.get("source", "basic")), FUNDAMENTAL_TTL_SECONDS)

        # Merge sector/name improvements
        if fundamentals.get("sector") and (not quote.get("sector") or quote["sector"] == "A股综合"):
            quote["sector"] = fundamentals["sector"]

        provenance = DataProvenance(
            source=f"{quote.get('source', hist_prov.source)} | {hist_prov.source}",
            market=market,
            quote_time=str(quote.get("quote_time") or hist_prov.quote_time),
            delay_note=str(quote.get("delay_note") or hist_prov.delay_note),
            coverage=f"实时/日线快照 + {len(df)}日OHLCV + {'基本面/新闻' if include_fundamentals else '量价数据'}",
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
        if self.simulate_outage:
            raise MarketDataUnavailableError("IF/IH/IC/IM", "CN_FUTURES", "模拟中金所期货接口故障", ["sina:CFFEX"])
        key = "cffex:futures:live"
        if not force_refresh:
            cached = cache_get(key)
            if cached:
                return {**cached["data"], "provenance": DataProvenance(
                    source=cached["source"],
                    market="CN_FUTURES",
                    quote_time=cached["data"].get("market_date", ""),
                    delay_note="中金所股指期货准实时行情(本地缓存)",
                    coverage="IF/IH/IC/IM主力连续 + 实际可交易月份合约",
                    sync_status="OK",
                    from_cache=True,
                ).to_dict()}

        data, source = fetch_cffex_futures_live()
        has_any = any(bool(p.get("tradable_contracts")) for p in data.get("products", {}).values())
        if has_any:
            cache_set(key, data, source, FUTURES_TTL_SECONDS)
            return {**data, "provenance": DataProvenance(
                source=source,
                market="CN_FUTURES",
                quote_time=data.get("market_date", ""),
                delay_note="中金所IF/IH/IC/IM实际月份合约报价",
                coverage="IF/IH/IC/IM主力连续 + 实际可交易月份合约",
                sync_status="OK",
                from_cache=False,
            ).to_dict()}

        stale = cache_get_stale(key)
        if stale:
            return {**stale["data"], "provenance": DataProvenance(
                source=stale["source"],
                market="CN_FUTURES",
                quote_time=stale["data"].get("market_date", ""),
                delay_note="期货实时源暂不可用，展示过期缓存",
                coverage="IF/IH/IC/IM",
                sync_status="STALE",
                is_stale=True,
                from_cache=True,
                warnings=["中金所期货实时行情刷新失败，当前价格为缓存值，请谨慎核对。"],
            ).to_dict()}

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
        """Transparent disclosure of connected vs optional/unconnected data providers (Sec 04 & 30)."""
        return {
            "simulated_outage": self.simulate_outage,
            "connected_free_sources": [
                {"name": "Tencent Finance (qt / ifzq)", "markets": ["CN A-Share", "CN Indices"], "type": "实时快照 + 前复权日线", "status": "ACTIVE"},
                {"name": "Sina Finance CFFEX", "markets": ["CN Futures IF/IH/IC/IM", "USD/CNY FX"], "type": "中金所实际可交易合约 + 汇率", "status": "ACTIVE"},
                {"name": "AKShare (Eastmoney/Sina)", "markets": ["CN A-Share", "CN Fundamentals", "CN Sector Boards", "CN News"], "type": "财务指标、行业板块、个股新闻与历史回退", "status": "ACTIVE"},
                {"name": "Yahoo Finance / yfinance", "markets": ["US Stocks", "US ETFs (SPY/QQQ/IWM/XL*)"], "type": "复权日线、基本面、盘前盘后与新闻", "status": "ACTIVE"},
                {"name": "Stooq Daily CSV", "markets": ["US Stocks & ETFs"], "type": "美股历史K线容灾回退", "status": "ACTIVE"},
            ],
            "optional_api_key_sources": [
                {
                    "name": "Tushare Pro",
                    "env_var": "TUSHARE_TOKEN",
                    "status": "CONFIGURED" if TUSHARE_TOKEN else "NOT_CONFIGURED (可选，需用户自行申请)",
                    "benefit": "更完整的A股财务三表、复权因子与历史指数成分",
                },
                {
                    "name": "Alpaca Markets API",
                    "env_var": "ALPACA_API_KEY / ALPACA_SECRET_KEY",
                    "status": "CONFIGURED" if ALPACA_API_KEY else "NOT_CONFIGURED (可选，未付费)",
                    "benefit": "美股精确可做空(shortable)与易借券(ETB)实时状态查询",
                },
            ],
            "limitations": [
                "公开免费行情接口通常存在3秒至15分钟延迟，不适用于毫秒级高频交易。",
                "未接入券商实盘融券池接口时，美股借券资格与费率明确标注为“待券商确认”。",
                "不连接任何实盘下单接口，所有方案仅供研究决策后在用户个人券商/期货账户手工执行。",
            ],
        }


# Global singleton DataHub
data_hub = UnifiedDataHub()
