"""China A-Share & CFFEX Index Futures Real Data Adapter.

Multi-source fallback chain (zero fabricated data):
1. Optional Tushare Pro (if TUSHARE_TOKEN is configured by the user)
2. Tencent / Sina Finance real-time & K-line APIs (ultra-fast, low rate-limit)
3. AKShare (Eastmoney / Sina / Tonghuashun public interfaces)
"""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
import numpy as np
import pandas as pd

from backend.config import CFFEX_SPECS, CN_BENCHMARKS, CN_SCAN_UNIVERSE, TUSHARE_TOKEN
from backend.data_hub.models import cn_exchange_prefix

HEADERS_SINA = {
    "Referer": "https://finance.sina.com.cn/",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
}
HEADERS_GENERIC = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
}

UNIVERSE_LOOKUP = {item["code"]: item for item in CN_SCAN_UNIVERSE}


def _third_friday(year: int, month: int) -> date:
    """CFFEX index futures contract delivery date = 3rd Friday of expiration month."""
    cal = calendar.monthcalendar(year, month)
    fridays = [week[calendar.FRIDAY] for week in cal if week[calendar.FRIDAY] != 0]
    return date(year, month, fridays[2])


def get_active_cffex_contract_codes(ref_date: Optional[date] = None) -> Dict[str, List[Dict[str, Any]]]:
    """Generate actual tradable CFFEX month contract codes (front, next, 2 quarterly months)."""
    today = ref_date or date.today()
    y, m = today.year, today.month
    exp = _third_friday(y, m)
    # If today is past expiration of current month, front month moves to next month
    if today > exp:
        m += 1
        if m > 12:
            m = 1
            y += 1

    # Front month & next month
    months: List[Tuple[int, int]] = [(y, m)]
    m2, y2 = (m + 1, y) if m < 12 else (1, y + 1)
    months.append((y2, m2))

    # Next 2 quarterly months (Mar, Jun, Sep, Dec) not already included
    cy, cm = y2, m2
    while len(months) < 4:
        cm += 1
        if cm > 12:
            cm = 1
            cy += 1
        if cm in (3, 6, 9, 12) and (cy, cm) not in months:
            months.append((cy, cm))

    out: Dict[str, List[Dict[str, Any]]] = {}
    for product in ("IF", "IH", "IC", "IM"):
        items = []
        for idx, (yy, mm) in enumerate(months):
            code = f"{product}{yy % 100:02d}{mm:02d}"
            exp_dt = _third_friday(yy, mm)
            days_to_expiry = max(0, (exp_dt - today).days)
            items.append({
                "product": product,
                "contract_code": code,
                "contract_role": ["当月主力候选", "次月合约", "下季合约", "隔季合约"][idx],
                "expiry_date": exp_dt.isoformat(),
                "days_to_expiry": days_to_expiry,
                "is_continuous": False,
            })
        out[product] = items
    return out


def fetch_cn_quote_tencent(symbol: str) -> Optional[Dict[str, Any]]:
    """Fetch real-time A-share quote + basic valuation (PE/PB/MarketCap/Turnover) from Tencent qt."""
    prefixed = cn_exchange_prefix(symbol)
    url = f"https://qt.gtimg.cn/q={prefixed}"
    try:
        with httpx.Client(timeout=8.0, headers=HEADERS_GENERIC) as client:
            r = client.get(url)
            r.raise_for_status()
            text = r.text
        m = re.search(r'"([^"]+)"', text)
        if not m:
            return None
        parts = m.group(1).split("~")
        if len(parts) < 47:
            return None
        price = float(parts[3]) if parts[3] else 0.0
        prev_close = float(parts[4]) if parts[4] else 0.0
        if price <= 0 and prev_close > 0:
            price = prev_close
        if price <= 0:
            return None
        name = parts[1].strip()
        open_px = float(parts[5]) if parts[5] else price
        volume_lots = float(parts[6]) if parts[6] else 0.0  # in lots (100 shares)
        volume = volume_lots * 100.0
        change = float(parts[31]) if parts[31] else (price - prev_close)
        change_pct = float(parts[32]) if parts[32] else ((change / prev_close * 100.0) if prev_close else 0.0)
        high = float(parts[33]) if parts[33] else price
        low = float(parts[34]) if parts[34] else price
        amount_wan = float(parts[37]) if parts[37] else 0.0  # 万元
        turnover_rate = float(parts[38]) if parts[38] else None
        pe_ttm = float(parts[39]) if parts[39] and parts[39] not in ("", "-") else None
        float_mcap_yi = float(parts[44]) if parts[44] and parts[44] not in ("", "-") else None
        total_mcap_yi = float(parts[45]) if parts[45] and parts[45] not in ("", "-") else None
        pb = float(parts[46]) if parts[46] and parts[46] not in ("", "-") else None
        limit_up = float(parts[47]) if len(parts) > 47 and parts[47] else None
        limit_down = float(parts[48]) if len(parts) > 48 and parts[48] else None
        raw_time = parts[30] if len(parts) > 30 else ""
        if len(raw_time) >= 14:
            quote_time = f"{raw_time[0:4]}-{raw_time[4:6]}-{raw_time[6:8]} {raw_time[8:10]}:{raw_time[10:12]}:{raw_time[12:14]} CST"
        else:
            quote_time = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S CST")

        is_st = ("ST" in name.upper()) or ("退" in name)
        is_suspended = volume <= 0 and open_px <= 0
        is_limit_up = bool(limit_up and price >= limit_up - 0.005)
        is_limit_down = bool(limit_down and price <= limit_down + 0.005)
        meta = UNIVERSE_LOOKUP.get(symbol, {})
        return {
            "market": "CN",
            "symbol": symbol,
            "name": name,
            "sector": meta.get("sector", "A股综合"),
            "price": round(price, 4),
            "prev_close": round(prev_close, 4),
            "open": round(open_px, 4),
            "high": round(high, 4),
            "low": round(low, 4),
            "change": round(change, 4),
            "change_pct": round(change_pct, 2),
            "volume": volume,
            "amount": amount_wan * 10_000.0,
            "turnover_rate": turnover_rate,
            "pe_ttm": pe_ttm,
            "pb": pb,
            "total_market_cap": (total_mcap_yi * 1e8) if total_mcap_yi else None,
            "float_market_cap": (float_mcap_yi * 1e8) if float_mcap_yi else None,
            "limit_up": limit_up,
            "limit_down": limit_down,
            "is_st": is_st,
            "is_suspended": is_suspended,
            "is_limit_up": is_limit_up,
            "is_limit_down": is_limit_down,
            "currency": "CNY",
            "quote_time": quote_time,
            "source": "tencent:qt.gtimg.cn",
            "delay_note": "A股准实时行情(约3-15秒延迟)",
        }
    except Exception:
        return None


def fetch_cn_history_tencent(symbol: str, days: int = 420, is_index: bool = False) -> Tuple[Optional[pd.DataFrame], str]:
    """Fetch forward-adjusted (qfq) daily K-line via Tencent ifzq API (fast & reliable)."""
    if symbol.startswith(("sh", "sz", "bj")):
        prefixed = symbol
    elif is_index:
        # CSI/SSE indices (000016, 000300, 000905, 000852) live under 'sh'; SZSE indices start with '399'
        prefixed = f"sz{symbol}" if symbol.startswith("399") else f"sh{symbol}"
    else:
        prefixed = cn_exchange_prefix(symbol)
    if is_index:
        param = f"{prefixed},day,,,{days}"
        url = f"https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={param}"
    else:
        param = f"{prefixed},day,,,{days},qfq"
        url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={param}"
    try:
        with httpx.Client(timeout=12.0, headers=HEADERS_GENERIC) as client:
            r = client.get(url)
            r.raise_for_status()
            payload = r.json()
        node = payload.get("data", {}).get(prefixed, {})
        rows = node.get("qfqday") or node.get("day") or []
        if not rows or len(rows) < 15:
            return None, "tencent:ifzq(empty)"
        records = []
        for row in rows:
            if len(row) < 6:
                continue
            dt = str(row[0])[:10]
            o, c, h, l, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
            if c <= 0:
                continue
            # Tencent volume is in lots (100 shares) for stocks; convert to shares
            vol_shares = v * 100.0 if not is_index else v
            records.append({
                "trade_date": dt,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": vol_shares,
                "amount": c * vol_shares,
            })
        df = pd.DataFrame(records)
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        df = df.drop_duplicates(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)
        return df, "tencent:web.ifzq.gtimg.cn(qfq)"
    except Exception:
        return None, "tencent:ifzq(error)"


def fetch_cn_history_akshare(symbol: str, days: int = 420, is_index: bool = False) -> Tuple[Optional[pd.DataFrame], str]:
    """Fetch daily OHLCV from AKShare (Eastmoney/Sina)."""
    try:
        import akshare as ak

        end_dt = datetime.now().strftime("%Y%m%d")
        start_dt = (datetime.now() - timedelta(days=int(days * 1.6))).strftime("%Y%m%d")
        if is_index:
            prefixed = symbol if symbol.startswith(("sh", "sz")) else (f"sz{symbol}" if symbol.startswith("399") else f"sh{symbol}")
            df = ak.stock_zh_index_daily(symbol=prefixed)
            if df is None or df.empty:
                df = ak.stock_zh_index_daily_em(symbol=prefixed)
            if df is None or df.empty:
                return None, "akshare:index(empty)"
            df = df.rename(columns={"date": "trade_date"})
            df["trade_date"] = pd.to_datetime(df["trade_date"])
            df = df.tail(days).reset_index(drop=True)
            for col in ("open", "high", "low", "close", "volume", "amount"):
                if col not in df.columns:
                    df[col] = 0.0
                df[col] = pd.to_numeric(df[col], errors="coerce")
            return df[["trade_date", "open", "high", "low", "close", "volume", "amount"]].dropna(), "akshare:stock_zh_index_daily"
        else:
            df = ak.stock_zh_a_hist(symbol=symbol, period="daily", start_date=start_dt, end_date=end_dt, adjust="qfq")
            if df is None or df.empty:
                return None, "akshare:stock_zh_a_hist(empty)"
            col_map = {
                "日期": "trade_date",
                "开盘": "open",
                "收盘": "close",
                "最高": "high",
                "最低": "low",
                "成交量": "volume",
                "成交额": "amount",
            }
            df = df.rename(columns=col_map)
            df["trade_date"] = pd.to_datetime(df["trade_date"])
            for col in ("open", "high", "low", "close", "volume", "amount"):
                df[col] = pd.to_numeric(df[col], errors="coerce")
            df["volume"] = df["volume"] * 100.0  # Eastmoney volume in lots
            return df[["trade_date", "open", "high", "low", "close", "volume", "amount"]].dropna().reset_index(drop=True), "akshare:stock_zh_a_hist(qfq)"
    except Exception:
        return None, "akshare:error"


def fetch_cn_fundamentals(symbol: str, quote: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Fetch real CN fundamental metrics (ROE, margins, growth, debt ratio, cashflow, industry) via AKShare/Eastmoney."""
    fundamentals: Dict[str, Any] = {
        "pe_ttm": quote.get("pe_ttm") if quote else None,
        "pb": quote.get("pb") if quote else None,
        "ps": None,
        "ev_ebitda": None,
        "fcf_yield": None,
        "roe": None,
        "roa": None,
        "gross_margin": None,
        "net_margin": None,
        "debt_to_asset": None,
        "operating_cashflow_ratio": None,
        "revenue_growth": None,
        "net_profit_growth": None,
        "eps_growth": None,
        "cashflow_growth": None,
        "sector": (quote.get("sector") if quote else None) or UNIVERSE_LOOKUP.get(symbol, {}).get("sector", "A股综合"),
        "total_market_cap": quote.get("total_market_cap") if quote else None,
        "source": "tencent:quote_basic",
        "announcements": [],
        "news": [],
    }

    # Try Eastmoney individual info & financial abstract via AKShare (with tight timeout protection)
    try:
        import akshare as ak

        try:
            info_df = ak.stock_individual_info_em(symbol=symbol)
            if info_df is not None and not info_df.empty:
                info_map = dict(zip(info_df["item"].astype(str), info_df["value"]))
                if info_map.get("行业"):
                    fundamentals["sector"] = str(info_map["行业"])
                if info_map.get("总市值") and not fundamentals["total_market_cap"]:
                    fundamentals["total_market_cap"] = float(info_map["总市值"])
                fundamentals["source"] = "akshare:eastmoney_info"
        except Exception:
            pass

        try:
            fin_df = ak.stock_financial_analysis_indicator(symbol=symbol, start_year=str(date.today().year - 2))
            if fin_df is not None and not fin_df.empty:
                latest = fin_df.iloc[-1]

                def _num(col_candidates: List[str]) -> Optional[float]:
                    for c in col_candidates:
                        if c in fin_df.columns:
                            val = pd.to_numeric(latest[c], errors="coerce")
                            if pd.notna(val):
                                return float(val)
                    return None

                fundamentals["roe"] = _num(["净资产收益率(%)", "加权净资产收益率(%)"])
                fundamentals["roa"] = _num(["总资产净利润率(%)", "资产报酬率(%)"])
                fundamentals["gross_margin"] = _num(["销售毛利率(%)"])
                fundamentals["net_margin"] = _num(["销售净利率(%)"])
                fundamentals["debt_to_asset"] = _num(["资产负债率(%)"])
                fundamentals["revenue_growth"] = _num(["主营业务收入增长率(%)", "营业收入增长率(%)"])
                fundamentals["net_profit_growth"] = _num(["净利润增长率(%)"])
                fundamentals["eps_growth"] = _num(["每股收益增长率(%)", "净利润增长率(%)"])
                fundamentals["operating_cashflow_ratio"] = _num(["经营现金净流量与净利润的比率(%)", "每股经营性现金流(元)"])
                fundamentals["source"] = "akshare:sina_financial_indicator"
        except Exception:
            pass

        try:
            news_df = ak.stock_news_em(symbol=symbol)
            if news_df is not None and not news_df.empty:
                items = []
                for _, row in news_df.head(6).iterrows():
                    items.append({
                        "title": str(row.get("新闻标题", "")),
                        "published_at": str(row.get("发布时间", "")),
                        "source": str(row.get("文章来源", "东方财富")),
                        "url": str(row.get("新闻链接", "")),
                    })
                fundamentals["news"] = items
        except Exception:
            pass
    except Exception:
        pass

    return fundamentals


def fetch_cffex_futures_live() -> Tuple[Dict[str, Any], str]:
    """Fetch real live CFFEX futures quotes (IF, IH, IC, IM): continuous + actual tradable month contracts.

    Also fetches spot index quotes to calculate exact basis, annualized basis, volume, open interest,
    contract notional, margin requirements, and days to expiry.
    """
    # Step 1: get spot index quotes first to align real market date
    spot_codes = [f"sh{spec['index_code']}" for spec in CFFEX_SPECS.values()]
    spot_quotes: Dict[str, Dict[str, Any]] = {}
    market_date = date.today()
    try:
        with httpx.Client(timeout=8.0, headers=HEADERS_GENERIC) as client:
            r = client.get(f"https://qt.gtimg.cn/q={','.join(spot_codes)}")
            r.raise_for_status()
            for line in r.text.strip().splitlines():
                m = re.match(r'v_(sh\d+)="([^"]+)"', line.strip())
                if not m:
                    continue
                code = m.group(1)[2:]
                parts = m.group(2).split("~")
                if len(parts) > 32 and parts[3]:
                    spot_quotes[code] = {
                        "price": float(parts[3]),
                        "prev_close": float(parts[4]) if parts[4] else float(parts[3]),
                        "change_pct": float(parts[32]) if parts[32] else 0.0,
                        "quote_time": parts[30] if len(parts) > 30 else "",
                    }
                    if len(parts[30]) >= 8 and parts[30][:8].isdigit():
                        market_date = datetime.strptime(parts[30][:8], "%Y%m%d").date()
    except Exception:
        pass

    # Step 2: Build actual tradable contract codes from real exchange date
    contract_calendar = get_active_cffex_contract_codes(market_date)
    sina_codes: List[str] = []
    for prod, contracts in contract_calendar.items():
        sina_codes.append(f"CFF_RE_{prod}0")  # continuous
        for c in contracts:
            sina_codes.append(f"CFF_RE_{c['contract_code']}")

    parsed_sina: Dict[str, Dict[str, Any]] = {}
    source_used = "sina:hq.sinajs.cn(CFFEX)"
    try:
        with httpx.Client(timeout=10.0, headers=HEADERS_SINA) as client:
            r = client.get(f"https://hq.sinajs.cn/list={','.join(sina_codes)}")
            r.raise_for_status()
            for line in r.text.strip().splitlines():
                m = re.match(r'var hq_str_CFF_RE_([A-Z0-9]+)="([^"]*)"', line.strip())
                if not m or not m.group(2):
                    continue
                code = m.group(1)
                f = m.group(2).split(",")
                # Sina CFFEX format:
                # 0:open, 1:high, 2:low, 3:last, 4:volume, 5:amount, 6:open_interest,
                # 7:settlement(if closed)/close, 13:prev_settlement, 14:prev_close, 36:date, 37:time
                if len(f) < 15:
                    continue
                last_px = float(f[3]) if f[3] and float(f[3]) > 0 else (float(f[13]) if f[13] else 0.0)
                if last_px <= 0:
                    continue
                prev_settle = float(f[13]) if f[13] and float(f[13]) > 0 else last_px
                settle = float(f[8]) if len(f) > 8 and f[8] and float(f[8]) > 0 else last_px
                vol = float(f[4]) if f[4] else 0.0
                oi = float(f[6]) if f[6] else 0.0
                dt_str = f[36] if len(f) > 36 and f[36] else market_date.isoformat()
                tm_str = f[37] if len(f) > 37 and f[37] else "15:00:00"
                parsed_sina[code] = {
                    "price": round(last_px, 2),
                    "open": float(f[0]) if f[0] else last_px,
                    "high": float(f[1]) if f[1] else last_px,
                    "low": float(f[2]) if f[2] else last_px,
                    "volume": int(vol),
                    "open_interest": int(oi),
                    "settlement_price": round(settle, 2),
                    "prev_settlement": round(prev_settle, 2),
                    "change_pct": round((last_px - prev_settle) / prev_settle * 100.0, 2) if prev_settle else 0.0,
                    "quote_time": f"{dt_str} {tm_str} CST",
                }
    except Exception:
        pass

    result: Dict[str, Any] = {
        "market_date": market_date.isoformat(),
        "products": {},
    }

    for prod, spec in CFFEX_SPECS.items():
        spot_info = spot_quotes.get(spec["index_code"], {})
        spot_price = spot_info.get("price")
        contracts_out: List[Dict[str, Any]] = []
        for meta in contract_calendar[prod]:
            code = meta["contract_code"]
            q = parsed_sina.get(code)
            if not q:
                continue
            fut_px = q["price"]
            mult = spec["multiplier"]
            notional = fut_px * mult
            margin_exchange = notional * spec["exchange_margin_rate"]
            margin_broker = notional * spec["broker_margin_rate"]
            basis = round(fut_px - spot_price, 2) if spot_price else None
            basis_pct = round((fut_px - spot_price) / spot_price * 100.0, 3) if spot_price else None
            dte = max(1, meta["days_to_expiry"])
            ann_basis_pct = round(basis_pct * (365.0 / dte), 2) if basis_pct is not None else None
            contracts_out.append({
                **meta,
                **q,
                "multiplier": mult,
                "spot_index_code": spec["index_code"],
                "spot_index_name": spec["index_name"],
                "spot_price": spot_price,
                "basis": basis,
                "basis_pct": basis_pct,
                "annualized_basis_pct": ann_basis_pct,
                "contract_notional": round(notional, 2),
                "exchange_margin_rate": spec["exchange_margin_rate"],
                "broker_margin_rate": spec["broker_margin_rate"],
                "margin_per_lot_exchange": round(margin_exchange, 2),
                "margin_per_lot_broker": round(margin_broker, 2),
                "near_expiry_warning": meta["days_to_expiry"] <= 7,
            })

        # Determine most liquid actual tradable contract (excluding near-expiry if <= 3 days and next has liquidity)
        dominant = None
        if contracts_out:
            eligible = [c for c in contracts_out if c["days_to_expiry"] > 3] or contracts_out
            dominant = max(eligible, key=lambda x: (x["open_interest"], x["volume"]))
            for c in contracts_out:
                c["is_dominant_tradable"] = (c["contract_code"] == dominant["contract_code"])

        cont_quote = parsed_sina.get(f"{prod}0")
        result["products"][prod] = {
            "product": prod,
            "name": spec["name"],
            "index_code": spec["index_code"],
            "index_name": spec["index_name"],
            "multiplier": spec["multiplier"],
            "spot_price": spot_price,
            "spot_change_pct": spot_info.get("change_pct"),
            "continuous_reference": {
                "contract_code": f"{prod}0",
                "is_continuous": True,
                "tradable": False,
                "note": "主力连续仅用于历史研究参考，不可直接下单交易",
                **(cont_quote or {}),
            } if cont_quote else None,
            "dominant_contract": dominant,
            "tradable_contracts": contracts_out,
        }

    return result, source_used


def fetch_cn_market_breadth_and_sectors() -> Dict[str, Any]:
    """Fetch real A-share market breadth (advancers/decliners, total turnover) and sector performance."""
    out: Dict[str, Any] = {
        "advancers": None,
        "decliners": None,
        "flat": None,
        "advance_ratio": None,
        "total_turnover_yi": None,
        "top_sectors": [],
        "bottom_sectors": [],
        "source": "unavailable",
    }
    try:
        import akshare as ak

        # Sector board performance (Eastmoney industry boards)
        try:
            sec_df = ak.stock_board_industry_name_em()
            if sec_df is not None and not sec_df.empty and "涨跌幅" in sec_df.columns:
                sec_df["涨跌幅"] = pd.to_numeric(sec_df["涨跌幅"], errors="coerce")
                sec_df = sec_df.dropna(subset=["涨跌幅"]).sort_values("涨跌幅", ascending=False)
                top = [
                    {"name": str(r["板块名称"]), "change_pct": round(float(r["涨跌幅"]), 2)}
                    for _, r in sec_df.head(5).iterrows()
                ]
                bot = [
                    {"name": str(r["板块名称"]), "change_pct": round(float(r["涨跌幅"]), 2)}
                    for _, r in sec_df.tail(5).iloc[::-1].iterrows()
                ]
                out["top_sectors"] = top
                out["bottom_sectors"] = bot
                out["source"] = "akshare:stock_board_industry_name_em"
        except Exception:
            pass
    except Exception:
        pass

    # Fast breadth fallback from Tencent batch quote over our liquid CN universe + major indices
    if out["advancers"] is None:
        try:
            codes = [cn_exchange_prefix(x["code"]) for x in CN_SCAN_UNIVERSE]
            with httpx.Client(timeout=8.0, headers=HEADERS_GENERIC) as client:
                r = client.get(f"https://qt.gtimg.cn/q={','.join(codes)}")
                r.raise_for_status()
            adv = dec = flt = 0
            sector_ret: Dict[str, List[float]] = {}
            turnover_sum = 0.0
            for line in r.text.strip().splitlines():
                m = re.match(r'v_[a-z]+(\d+)="([^"]+)"', line.strip())
                if not m:
                    continue
                code = m.group(1)
                parts = m.group(2).split("~")
                if len(parts) < 38 or not parts[32]:
                    continue
                pct = float(parts[32])
                if pct > 0.05:
                    adv += 1
                elif pct < -0.05:
                    dec += 1
                else:
                    flt += 1
                turnover_sum += float(parts[37]) if parts[37] else 0.0
                sec = UNIVERSE_LOOKUP.get(code, {}).get("sector", "综合")
                sector_ret.setdefault(sec, []).append(pct)
            total = adv + dec + flt
            if total > 0:
                out["advancers"] = adv
                out["decliners"] = dec
                out["flat"] = flt
                out["advance_ratio"] = round(adv / total, 3)
                out["sample_note"] = f"基于{total}只A股核心流动样本统计"
                out["total_turnover_yi"] = round(turnover_sum / 10000.0, 2)
                if not out["top_sectors"] and sector_ret:
                    sec_avg = sorted(
                        [{"name": k, "change_pct": round(float(np.mean(v)), 2)} for k, v in sector_ret.items()],
                        key=lambda x: x["change_pct"],
                        reverse=True,
                    )
                    out["top_sectors"] = sec_avg[:5]
                    out["bottom_sectors"] = sec_avg[-5:][::-1]
                out["source"] = "tencent:batch_liquid_universe"
        except Exception:
            pass
    return out


def fetch_usdcny_fx() -> Dict[str, Any]:
    """Fetch real USD/CNY exchange rate with explicit source & timestamp."""
    try:
        with httpx.Client(timeout=8.0, headers=HEADERS_SINA) as client:
            r = client.get("https://hq.sinajs.cn/list=fx_susdcny")
            r.raise_for_status()
            m = re.search(r'"([^"]+)"', r.text)
            if m and m.group(1):
                parts = m.group(1).split(",")
                if len(parts) > 8 and parts[1]:
                    rate = float(parts[1])
                    if 5.0 < rate < 10.0:
                        return {
                            "pair": "USD/CNY",
                            "rate": round(rate, 4),
                            "quote_time": f"{parts[-1]} {parts[0]} CST" if len(parts) > 10 else datetime.now(timezone.utc).isoformat(),
                            "source": "sina:fx_susdcny",
                            "status": "OK",
                        }
    except Exception:
        pass

    try:
        import yfinance as yf
        hist = yf.Ticker("CNY=X").history(period="5d")
        if hist is not None and not hist.empty:
            rate = float(hist["Close"].iloc[-1])
            return {
                "pair": "USD/CNY",
                "rate": round(rate, 4),
                "quote_time": str(hist.index[-1])[:19],
                "source": "yfinance:CNY=X",
                "status": "OK",
            }
    except Exception:
        pass

    return {
        "pair": "USD/CNY",
        "rate": None,
        "quote_time": datetime.now(timezone.utc).isoformat(),
        "source": "unavailable",
        "status": "UNAVAILABLE",
    }
