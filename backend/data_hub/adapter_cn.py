"""P0-02: Resilient China A-Share & CFFEX Index Futures Real Data Adapter.

Multi-source fallback chain (works reliably on BOTH China local & overseas cloud servers like Render Singapore;
zero fabricated data):
1. Optional Tushare Pro (only if user configured TUSHARE_TOKEN)
2. Tencent fqkline (qfq) -> Tencent kline/kline
3. Sina Finance CN_MarketData.getKLineData (global JSON endpoint)
4. Yahoo Finance v8 Chart (600519.SS / 300750.SZ — overseas cloud resilient!)
5. AKShare (Eastmoney/Sina fallback)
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
    if today > exp:
        m += 1
        if m > 12:
            m = 1
            y += 1

    months: List[Tuple[int, int]] = [(y, m)]
    m2, y2 = (m + 1, y) if m < 12 else (1, y + 1)
    months.append((y2, m2))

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
    """Fetch real-time A-share quote + PE/PB/MarketCap/Turnover from Tencent qt."""
    prefixed = cn_exchange_prefix(symbol)
    url = f"https://qt.gtimg.cn/q={prefixed}"
    try:
        with httpx.Client(timeout=6.0, headers=HEADERS_GENERIC) as client:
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
        volume = (float(parts[6]) if parts[6] else 0.0) * 100.0
        change = float(parts[31]) if parts[31] else (price - prev_close)
        change_pct = float(parts[32]) if parts[32] else ((change / prev_close * 100.0) if prev_close else 0.0)
        high = float(parts[33]) if parts[33] else price
        low = float(parts[34]) if parts[34] else price
        amount_wan = float(parts[37]) if parts[37] else 0.0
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


def fetch_cn_quote_sina(symbol: str) -> Optional[Dict[str, Any]]:
    """Fast real-time A-share quote fallback via Sina hq.sinajs.cn (works globally)."""
    prefixed = cn_exchange_prefix(symbol)
    try:
        with httpx.Client(timeout=6.0, headers=HEADERS_SINA) as client:
            r = client.get(f"https://hq.sinajs.cn/list={prefixed}")
            r.raise_for_status()
        m = re.search(r'"([^"]+)"', r.text)
        if not m or not m.group(1):
            return None
        f = m.group(1).split(",")
        if len(f) < 32:
            return None
        name = f[0].strip()
        open_px = float(f[1]) if f[1] else 0.0
        prev_close = float(f[2]) if f[2] else 0.0
        price = float(f[3]) if f[3] and float(f[3]) > 0 else prev_close
        if price <= 0:
            return None
        high = float(f[4]) if f[4] else price
        low = float(f[5]) if f[5] else price
        volume = float(f[8]) if f[8] else 0.0
        amount = float(f[9]) if f[9] else price * volume
        chg = price - prev_close
        chg_pct = (chg / prev_close * 100.0) if prev_close else 0.0
        quote_time = f"{f[30]} {f[31]} CST"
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
            "change": round(chg, 4),
            "change_pct": round(chg_pct, 2),
            "volume": volume,
            "amount": amount,
            "turnover_rate": None,
            "pe_ttm": None,
            "pb": None,
            "total_market_cap": None,
            "float_market_cap": None,
            "is_st": ("ST" in name.upper()) or ("退" in name),
            "is_suspended": volume <= 0 and open_px <= 0,
            "is_limit_up": False,
            "is_limit_down": False,
            "currency": "CNY",
            "quote_time": quote_time,
            "source": "sina:hq.sinajs.cn",
            "delay_note": "A股准实时行情(新浪源)",
        }
    except Exception:
        return None


def fetch_cn_history_tushare(symbol: str, days: int = 420, is_index: bool = False) -> Tuple[Optional[pd.DataFrame], str]:
    """Optional Tushare Pro adapter (used ONLY if user configured TUSHARE_TOKEN)."""
    if not TUSHARE_TOKEN:
        return None, "tushare(not_configured)"
    try:
        ts_code = f"{symbol}.SH" if (is_index and not symbol.startswith("399")) or symbol.startswith(("6", "9")) else f"{symbol}.SZ"
        api_name = "index_daily" if is_index else "daily"
        start_dt = (datetime.now() - timedelta(days=int(days * 1.6))).strftime("%Y%m%d")
        end_dt = datetime.now().strftime("%Y%m%d")
        payload = {
            "api_name": api_name,
            "token": TUSHARE_TOKEN,
            "params": {"ts_code": ts_code, "start_date": start_dt, "end_date": end_dt},
            "fields": "trade_date,open,high,low,close,vol,amount",
        }
        with httpx.Client(timeout=10.0) as client:
            r = client.post("https://api.tushare.pro", json=payload)
            r.raise_for_status()
            data = r.json().get("data", {})
        items = data.get("items") or []
        fields = data.get("fields") or []
        if len(items) < 15:
            return None, "tushare(empty)"
        df = pd.DataFrame(items, columns=fields)
        df["trade_date"] = pd.to_datetime(df["trade_date"], format="%Y%m%d")
        df["volume"] = pd.to_numeric(df["vol"], errors="coerce") * 100.0
        df["amount"] = pd.to_numeric(df["amount"], errors="coerce") * 1000.0
        for col in ("open", "high", "low", "close"):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df = df[["trade_date", "open", "high", "low", "close", "volume", "amount"]].dropna().sort_values("trade_date").reset_index(drop=True)
        return df, "tushare:pro"
    except Exception:
        return None, "tushare(error)"


def fetch_cn_history_tencent(symbol: str, days: int = 420, is_index: bool = False) -> Tuple[Optional[pd.DataFrame], str]:
    """Fetch daily K-line via Tencent ifzq API (tries fqkline qfq first for stocks, then kline/kline fallback)."""
    if symbol.startswith(("sh", "sz", "bj")):
        prefixed = symbol
    elif is_index:
        prefixed = f"sz{symbol}" if symbol.startswith("399") else f"sh{symbol}"
    else:
        prefixed = cn_exchange_prefix(symbol)

    urls = (
        [(f"https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={prefixed},day,,,{days}", "tencent:kline")]
        if is_index
        else [
            (f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={prefixed},day,,,{days},qfq", "tencent:fqkline(qfq)"),
            (f"https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={prefixed},day,,,{days}", "tencent:kline"),
        ]
    )

    last_err = "tencent(empty)"
    for url, tag in urls:
        try:
            with httpx.Client(timeout=8.0, headers=HEADERS_GENERIC) as client:
                r = client.get(url)
                r.raise_for_status()
                payload = r.json()
            node = payload.get("data", {}).get(prefixed, {})
            rows = node.get("qfqday") or node.get("day") or []
            if not rows or len(rows) < 15:
                last_err = f"{tag}(empty)"
                continue
            records = []
            for row in rows:
                if len(row) < 6:
                    continue
                dt = str(row[0])[:10]
                o, c, h, l, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
                if c <= 0:
                    continue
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
            if len(records) >= 15:
                df = pd.DataFrame(records)
                df["trade_date"] = pd.to_datetime(df["trade_date"])
                df = df.drop_duplicates(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)
                return df, tag
        except Exception:
            last_err = f"{tag}(error)"
    return None, last_err


def fetch_cn_history_sina(symbol: str, days: int = 420, is_index: bool = False) -> Tuple[Optional[pd.DataFrame], str]:
    """Global-accessible Sina Finance daily K-line JSON API (reliable on overseas cloud IPs)."""
    if symbol.startswith(("sh", "sz", "bj")):
        prefixed = symbol
    elif is_index:
        prefixed = f"sz{symbol}" if symbol.startswith("399") else f"sh{symbol}"
    else:
        prefixed = cn_exchange_prefix(symbol)
    url = (
        f"https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
        f"CN_MarketData.getKLineData?symbol={prefixed}&scale=240&ma=no&datalen={min(days, 600)}"
    )
    try:
        with httpx.Client(timeout=8.0, headers=HEADERS_SINA) as client:
            r = client.get(url)
            r.raise_for_status()
            rows = r.json()
        if not isinstance(rows, list) or len(rows) < 15:
            return None, "sina:kline(empty)"
        records = []
        for row in rows:
            c = float(row.get("close", 0))
            if c <= 0:
                continue
            v = float(row.get("volume", 0))
            records.append({
                "trade_date": str(row.get("day", ""))[:10],
                "open": float(row.get("open", c)),
                "high": float(row.get("high", c)),
                "low": float(row.get("low", c)),
                "close": c,
                "volume": v,
                "amount": c * v,
            })
        if len(records) < 15:
            return None, "sina:kline(short)"
        df = pd.DataFrame(records)
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        df = df.drop_duplicates(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)
        return df, "sina:CN_MarketData.getKLineData"
    except Exception:
        return None, "sina:kline(error)"


def fetch_cn_history_yahoo(symbol: str, days: int = 420, is_index: bool = False) -> Tuple[Optional[pd.DataFrame], str]:
    """Overseas cloud-friendly Yahoo Finance fallback for A-shares (600519.SS / 300750.SZ / 000300.SS)."""
    if is_index:
        suffix = ".SZ" if symbol.startswith("399") else ".SS"
    else:
        suffix = ".SS" if symbol.startswith(("6", "9", "5")) else ".SZ"
    yf_sym = f"{symbol}{suffix}"
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yf_sym}?range=2y&interval=1d"
    try:
        with httpx.Client(timeout=8.0, headers=HEADERS_GENERIC) as client:
            r = client.get(url)
            r.raise_for_status()
            payload = r.json()
        res = payload.get("chart", {}).get("result")
        if not res:
            return None, f"yahoo:{yf_sym}(empty)"
        item = res[0]
        ts = item.get("timestamp", [])
        quote = item.get("indicators", {}).get("quote", [{}])[0]
        adj = item.get("indicators", {}).get("adjclose", [{}])
        adj_close = adj[0].get("adjclose") if adj else None
        closes = quote.get("close", [])
        opens = quote.get("open", [])
        highs = quote.get("high", [])
        lows = quote.get("low", [])
        vols = quote.get("volume", [])
        rows = []
        for i, t in enumerate(ts):
            c = closes[i] if i < len(closes) else None
            if c is None or c <= 0:
                continue
            ratio = (adj_close[i] / c) if (adj_close and i < len(adj_close) and adj_close[i] and c) else 1.0
            o = (opens[i] if i < len(opens) and opens[i] is not None else c) * ratio
            h = (highs[i] if i < len(highs) and highs[i] is not None else c) * ratio
            l = (lows[i] if i < len(lows) and lows[i] is not None else c) * ratio
            c_adj = c * ratio
            v = float(vols[i]) if (i < len(vols) and vols[i] is not None) else 0.0
            rows.append({
                "trade_date": datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d"),
                "open": o,
                "high": h,
                "low": l,
                "close": c_adj,
                "volume": v,
                "amount": c_adj * v,
            })
        if len(rows) < 15:
            return None, f"yahoo:{yf_sym}(short)"
        df = pd.DataFrame(rows)
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        df = df.drop_duplicates(subset=["trade_date"]).sort_values("trade_date").tail(days).reset_index(drop=True)
        return df, f"yahoo:v8_chart({yf_sym},adj)"
    except Exception:
        return None, f"yahoo:{yf_sym}(error)"


def fetch_cn_history_akshare(symbol: str, days: int = 420, is_index: bool = False) -> Tuple[Optional[pd.DataFrame], str]:
    """Fetch daily OHLCV from AKShare (Sina/Eastmoney)."""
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
            df["volume"] = df["volume"] * 100.0
            return df[["trade_date", "open", "high", "low", "close", "volume", "amount"]].dropna().reset_index(drop=True), "akshare:stock_zh_a_hist(qfq)"
    except Exception:
        return None, "akshare:error"


def _run_with_timeout(fn, timeout_sec: float = 4.5):
    """Run blocking third-party AKShare call with strict hard timeout so overseas cloud IPs never hang."""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
    pool = ThreadPoolExecutor(max_workers=1)
    fut = pool.submit(fn)
    try:
        return fut.result(timeout=timeout_sec)
    except (FuturesTimeout, Exception):
        return None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def fetch_cn_fundamentals(symbol: str, quote: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Fetch real CN fundamental metrics with strict 4.5s timeout protection & explicit period/source tracking."""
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
        "fiscal_period": None,
        "source": "tencent:quote_basic" if (quote and quote.get("pe_ttm")) else "unavailable",
        "announcements": [],
        "news": [],
    }

    try:
        import akshare as ak

        fin_df = _run_with_timeout(
            lambda: ak.stock_financial_analysis_indicator(symbol=symbol, start_year=str(date.today().year - 2)),
            timeout_sec=4.5,
        )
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
            if "日期" in fin_df.columns:
                fundamentals["fiscal_period"] = str(latest["日期"])
            fundamentals["source"] = "akshare:sina_financial_indicator"

        news_df = _run_with_timeout(lambda: ak.stock_news_em(symbol=symbol), timeout_sec=3.0)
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

    return fundamentals


def fetch_cffex_futures_live() -> Tuple[Dict[str, Any], str]:
    """Fetch real live CFFEX futures quotes (IF, IH, IC, IM): continuous + actual tradable month contracts."""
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

    contract_calendar = get_active_cffex_contract_codes(market_date)
    sina_codes: List[str] = []
    for prod, contracts in contract_calendar.items():
        sina_codes.append(f"CFF_RE_{prod}0")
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

    result: Dict[str, Any] = {"market_date": market_date.isoformat(), "products": {}}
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
    """Fetch real A-share market breadth and sector performance."""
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
        codes = [cn_exchange_prefix(x["code"]) for x in CN_SCAN_UNIVERSE]
        with httpx.Client(timeout=6.0, headers=HEADERS_GENERIC) as client:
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
            if sector_ret:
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
        with httpx.Client(timeout=6.0, headers=HEADERS_SINA) as client:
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
