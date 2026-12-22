"""P0-02 & P0-03: US Stocks & ETFs Real Data Adapter with Official SEC EDGAR XBRL Fundamentals.

Multi-source chain (zero fabricated data):
1. Price/OHLCV: Yahoo Finance v8 Chart HTTP -> yfinance -> Stooq CSV
2. Fundamentals: Official SEC EDGAR XBRL CompanyFacts API (data.sec.gov, 100% free & cloud-reliable,
   exact 10-K/10-Q fiscal period) + yfinance info enrichment
3. Borrowability: Optional Alpaca API if user configured keys; otherwise explicit UNCONFIRMED status
"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
import pandas as pd

from backend.config import ALPACA_API_KEY, ALPACA_SECRET_KEY, US_SCAN_UNIVERSE
from backend.db import cache_get, cache_set

HEADERS_YAHOO = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
    "Accept": "application/json",
}
HEADERS_SEC = {
    "User-Agent": "AstraNeutralPro quant-research@astraneutral.local",
    "Accept": "application/json",
}

US_UNIVERSE_MAP = {item["code"]: item for item in US_SCAN_UNIVERSE}

# Known CIKs for instant zero-latency lookup (auto-falls back to live sec.gov company_tickers.json for any other US ticker)
COMMON_CIK_MAP = {
    "NVDA": "0001045810", "AAPL": "0000320193", "MSFT": "0000789019", "AMZN": "0001018724",
    "META": "0001326801", "GOOGL": "0001652044", "GOOG": "0001652044", "AVGO": "0001730168",
    "TSLA": "0001318605", "AMD": "0000002488", "JPM": "0000019617", "GS": "0000886982",
    "V": "0001403161", "LLY": "0000059478", "UNH": "0000731766", "JNJ": "0000200406",
    "XOM": "0000034088", "CVX": "0000093410", "COST": "0000909832", "WMT": "0000104169",
    "CAT": "0000018230", "GE": "0000040545", "NFLX": "0001065280", "CRM": "0001108524",
    "ORCL": "0001341439", "PLTR": "0001321655", "SNOW": "0001640147", "COIN": "0001679788",
}


def _resolve_sec_cik(symbol: str) -> Optional[str]:
    sym = symbol.upper()
    if sym in COMMON_CIK_MAP:
        return COMMON_CIK_MAP[sym]
    cached = cache_get("sec:company_tickers")
    ticker_map = cached["data"] if cached else None
    if ticker_map is None:
        try:
            with httpx.Client(timeout=8.0, headers=HEADERS_SEC) as client:
                r = client.get("https://www.sec.gov/files/company_tickers.json")
                r.raise_for_status()
                raw = r.json()
            ticker_map = {str(v["ticker"]).upper(): str(v["cik_str"]).zfill(10) for v in raw.values()}
            cache_set("sec:company_tickers", ticker_map, "sec.gov:company_tickers", 86400)
        except Exception:
            return None
    return ticker_map.get(sym)


def _latest_annual_and_prev(us_gaap: Dict[str, Any], tag_candidates: List[str], unit: str = "USD") -> Tuple[Optional[float], Optional[float], Optional[str]]:
    """Extract latest full-year (10-K / FY) value, prior FY value, and period end date from SEC XBRL."""
    for tag in tag_candidates:
        node = us_gaap.get(tag)
        if not node:
            continue
        entries = node.get("units", {}).get(unit, [])
        # Filter annual 10-K filings (duration ~330-380 days or FY balance sheet items)
        annuals = []
        for e in entries:
            if e.get("form") not in ("10-K", "10-K/A"):
                continue
            val = e.get("val")
            end = e.get("end")
            if val is None or not end:
                continue
            start = e.get("start")
            if start:
                try:
                    dur = (datetime.strptime(end, "%Y-%m-%d") - datetime.strptime(start, "%Y-%m-%d")).days
                    if dur < 300:
                        continue
                except Exception:
                    pass
            annuals.append((end, e.get("filed", ""), float(val)))
        if annuals:
            # Deduplicate by period end date keeping latest filed
            by_end: Dict[str, Tuple[str, float]] = {}
            for end, filed, val in annuals:
                if end not in by_end or filed >= by_end[end][0]:
                    by_end[end] = (filed, val)
            ordered = sorted(by_end.items(), key=lambda x: x[0])
            latest_end, (_, latest_val) = ordered[-1]
            prev_val = ordered[-2][1][1] if len(ordered) >= 2 else None
            return latest_val, prev_val, f"FY {latest_end} (SEC 10-K)"
    return None, None, None


def _latest_instant_bs(us_gaap: Dict[str, Any], tag_candidates: List[str], unit: str = "USD") -> Tuple[Optional[float], Optional[str]]:
    """Extract most recent balance-sheet instant fact (10-Q or 10-K) from SEC XBRL."""
    for tag in tag_candidates:
        node = us_gaap.get(tag)
        if not node:
            continue
        entries = [
            e for e in node.get("units", {}).get(unit, [])
            if e.get("form") in ("10-Q", "10-K", "10-K/A") and e.get("val") is not None and e.get("end")
        ]
        if entries:
            entries.sort(key=lambda e: (e["end"], e.get("filed", "")))
            last = entries[-1]
            return float(last["val"]), f"{last['end']} (SEC {last['form']})"
    return None, None


def fetch_us_sec_edgar_fundamentals(symbol: str, price: Optional[float]) -> Optional[Dict[str, Any]]:
    """Fetch real audited GAAP financials from official US SEC EDGAR CompanyFacts API."""
    cik = _resolve_sec_cik(symbol)
    if not cik:
        return None
    cache_key = f"sec:facts:{cik}"
    cached = cache_get(cache_key)
    if cached:
        raw_metrics = cached["data"]
    else:
        try:
            with httpx.Client(timeout=10.0, headers=HEADERS_SEC) as client:
                r = client.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
                if r.status_code != 200:
                    return None
                payload = r.json()
            facts = payload.get("facts", {})
            us_gaap = facts.get("us-gaap", {})
            dei = facts.get("dei", {})

            rev, rev_prev, rev_p = _latest_annual_and_prev(us_gaap, [
                "RevenueFromContractWithCustomerExcludingAssessedTax",
                "Revenues",
                "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax",
            ])
            gp, _, _ = _latest_annual_and_prev(us_gaap, ["GrossProfit"])
            ni, ni_prev, ni_p = _latest_annual_and_prev(us_gaap, ["NetIncomeLoss", "ProfitLoss"])
            ocf, ocf_prev, _ = _latest_annual_and_prev(us_gaap, [
                "NetCashProvidedByUsedInOperatingActivities",
                "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
            ])
            capex, _, _ = _latest_annual_and_prev(us_gaap, [
                "PaymentsToAcquirePropertyPlantAndEquipment",
                "PaymentsToAcquireProductiveAssets",
            ])
            eps, eps_prev, _ = _latest_annual_and_prev(us_gaap, ["EarningsPerShareDiluted", "EarningsPerShareBasic"], unit="USD/shares")

            equity, bs_p = _latest_instant_bs(us_gaap, [
                "StockholdersEquity",
                "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
            ])
            assets, _ = _latest_instant_bs(us_gaap, ["Assets"])
            liab, _ = _latest_instant_bs(us_gaap, ["Liabilities"])
            shares, _ = _latest_instant_bs(dei, ["EntityCommonStockSharesOutstanding"], unit="shares")
            if not shares:
                shares, _ = _latest_instant_bs(us_gaap, ["CommonStockSharesOutstanding", "WeightedAverageNumberOfDilutedSharesOutstanding"], unit="shares")

            raw_metrics = {
                "rev": rev, "rev_prev": rev_prev, "gp": gp, "ni": ni, "ni_prev": ni_prev,
                "ocf": ocf, "ocf_prev": ocf_prev, "capex": capex, "eps": eps, "eps_prev": eps_prev,
                "equity": equity, "assets": assets, "liab": liab, "shares": shares,
                "fiscal_period": rev_p or ni_p or bs_p or "SEC Filing",
                "bs_period": bs_p,
            }
            cache_set(cache_key, raw_metrics, "sec.gov:edgar_xbrl", 43200)
        except Exception:
            return None

    rev = raw_metrics.get("rev")
    rev_prev = raw_metrics.get("rev_prev")
    gp = raw_metrics.get("gp")
    ni = raw_metrics.get("ni")
    ni_prev = raw_metrics.get("ni_prev")
    ocf = raw_metrics.get("ocf")
    ocf_prev = raw_metrics.get("ocf_prev")
    capex = raw_metrics.get("capex")
    eps = raw_metrics.get("eps")
    eps_prev = raw_metrics.get("eps_prev")
    equity = raw_metrics.get("equity")
    assets = raw_metrics.get("assets")
    liab = raw_metrics.get("liab")
    shares = raw_metrics.get("shares")

    mcap = (price * shares) if (price and shares and shares > 0) else None
    fcf = (ocf - abs(capex)) if (ocf is not None and capex is not None) else None

    out: Dict[str, Any] = {
        "pe_ttm": round(mcap / ni, 2) if (mcap and ni and ni > 0) else (round(price / eps, 2) if (price and eps and eps > 0) else None),
        "pb": round(mcap / equity, 2) if (mcap and equity and equity > 0) else None,
        "ps": round(mcap / rev, 2) if (mcap and rev and rev > 0) else None,
        "fcf_yield": round(fcf / mcap * 100.0, 2) if (fcf is not None and mcap and mcap > 0) else None,
        "roe": round(ni / equity * 100.0, 2) if (ni is not None and equity and equity > 0) else None,
        "roa": round(ni / assets * 100.0, 2) if (ni is not None and assets and assets > 0) else None,
        "gross_margin": round(gp / rev * 100.0, 2) if (gp is not None and rev and rev > 0) else None,
        "net_margin": round(ni / rev * 100.0, 2) if (ni is not None and rev and rev > 0) else None,
        "debt_to_asset": round(liab / assets * 100.0, 2) if (liab is not None and assets and assets > 0) else (
            round((assets - equity) / assets * 100.0, 2) if (assets and equity is not None and assets > 0) else None
        ),
        "operating_cashflow_ratio": round(ocf / abs(ni) * 100.0, 2) if (ocf is not None and ni and abs(ni) > 1) else None,
        "revenue_growth": round((rev / rev_prev - 1.0) * 100.0, 2) if (rev is not None and rev_prev and rev_prev > 0) else None,
        "net_profit_growth": round((ni / ni_prev - 1.0) * 100.0, 2) if (ni is not None and ni_prev and ni_prev > 0) else None,
        "eps_growth": round((eps / eps_prev - 1.0) * 100.0, 2) if (eps is not None and eps_prev and eps_prev > 0) else None,
        "cashflow_growth": round((ocf / ocf_prev - 1.0) * 100.0, 2) if (ocf is not None and ocf_prev and ocf_prev > 0) else None,
        "total_market_cap": mcap,
        "fiscal_period": raw_metrics.get("fiscal_period"),
        "source": "sec.gov:edgar_xbrl",
    }
    return out


def fetch_us_history_yahoo_http(symbol: str, range_str: str = "2y") -> Tuple[Optional[pd.DataFrame], Optional[Dict[str, Any]], str]:
    """Fast direct Yahoo Finance v8 chart API."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range={range_str}&interval=1d&includePrePost=true"
    try:
        with httpx.Client(timeout=8.0, headers=HEADERS_YAHOO) as client:
            r = client.get(url)
            r.raise_for_status()
            payload = r.json()
        res = payload.get("chart", {}).get("result")
        if not res:
            return None, None, "yahoo_v8(empty)"
        item = res[0]
        meta = item.get("meta", {})
        ts = item.get("timestamp", [])
        quote = item.get("indicators", {}).get("quote", [{}])[0]
        adj = item.get("indicators", {}).get("adjclose", [{}])
        adj_close = adj[0].get("adjclose") if adj else None
        if not ts or not quote.get("close"):
            return None, meta, "yahoo_v8(no_bars)"
        rows = []
        closes = quote.get("close", [])
        opens = quote.get("open", [])
        highs = quote.get("high", [])
        lows = quote.get("low", [])
        vols = quote.get("volume", [])
        for i, t in enumerate(ts):
            c = closes[i]
            if c is None or c <= 0:
                continue
            adj_ratio = (adj_close[i] / c) if (adj_close and i < len(adj_close) and adj_close[i] and c) else 1.0
            o = (opens[i] if opens[i] is not None else c) * adj_ratio
            h = (highs[i] if highs[i] is not None else c) * adj_ratio
            l = (lows[i] if lows[i] is not None else c) * adj_ratio
            c_adj = c * adj_ratio
            v = float(vols[i]) if (i < len(vols) and vols[i] is not None) else 0.0
            dt = datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d")
            rows.append({
                "trade_date": dt,
                "open": o,
                "high": h,
                "low": l,
                "close": c_adj,
                "volume": v,
                "amount": c_adj * v,
            })
        df = pd.DataFrame(rows)
        if df.empty:
            return None, meta, "yahoo_v8(empty_df)"
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        df = df.drop_duplicates(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)
        return df, meta, "yahoo:v8_chart(adj)"
    except Exception:
        return None, None, "yahoo_v8(error)"


def fetch_us_history_yfinance(symbol: str, period: str = "2y") -> Tuple[Optional[pd.DataFrame], str]:
    try:
        import yfinance as yf

        hist = yf.Ticker(symbol).history(period=period, auto_adjust=True)
        if hist is None or hist.empty:
            return None, "yfinance(empty)"
        df = hist.reset_index()
        date_col = "Date" if "Date" in df.columns else df.columns[0]
        df["trade_date"] = pd.to_datetime(df[date_col]).dt.tz_localize(None)
        df = df.rename(columns={"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"})
        df["amount"] = df["close"] * df["volume"]
        cols = ["trade_date", "open", "high", "low", "close", "volume", "amount"]
        return df[cols].dropna(subset=["close"]).sort_values("trade_date").reset_index(drop=True), "yfinance:history(auto_adjust)"
    except Exception:
        return None, "yfinance(error)"


def fetch_us_history_stooq(symbol: str) -> Tuple[Optional[pd.DataFrame], str]:
    stooq_sym = f"{symbol.lower().replace('.', '-')}.us"
    url = f"https://stooq.com/q/d/l/?s={stooq_sym}&i=d"
    try:
        with httpx.Client(timeout=8.0, headers=HEADERS_YAHOO) as client:
            r = client.get(url)
            r.raise_for_status()
            if "No data" in r.text or len(r.text) < 60:
                return None, "stooq(empty)"
            df = pd.read_csv(io.StringIO(r.text))
        if df.empty or "Close" not in df.columns:
            return None, "stooq(invalid)"
        df = df.rename(columns={"Date": "trade_date", "Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"})
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
        df["amount"] = df["close"] * df["volume"]
        return df[["trade_date", "open", "high", "low", "close", "volume", "amount"]].tail(520).reset_index(drop=True), "stooq:csv"
    except Exception:
        return None, "stooq(error)"


def check_alpaca_borrowability(symbol: str) -> Dict[str, Any]:
    """Check shortable & easy_to_borrow via Alpaca if configured. Otherwise explicitly UNCONFIRMED & fee=None."""
    if not (ALPACA_API_KEY and ALPACA_SECRET_KEY):
        return {
            "borrow_status": "UNCONFIRMED",
            "shortable": None,
            "easy_to_borrow": None,
            "borrow_fee_known": False,
            "borrow_fee_annual_rate": None,
            "borrow_fee_source": "未知（未连接实盘券商融券池接口）",
            "note": "未连接券商实时融券接口（如Alpaca/IBKR），借券资格与真实融券费率均未确认，下单前须向券商核实。",
        }
    try:
        headers = {"APCA-API-KEY-ID": ALPACA_API_KEY, "APCA-API-SECRET-KEY": ALPACA_SECRET_KEY}
        with httpx.Client(timeout=6.0, headers=headers) as client:
            r = client.get(f"https://paper-api.alpaca.markets/v2/assets/{symbol}")
            if r.status_code == 200:
                data = r.json()
                shortable = bool(data.get("shortable"))
                etb = bool(data.get("easy_to_borrow"))
                return {
                    "borrow_status": "CONFIRMED_ETB" if (shortable and etb) else ("CONFIRMED_HTB" if shortable else "NOT_SHORTABLE"),
                    "shortable": shortable,
                    "easy_to_borrow": etb,
                    "borrow_fee_known": False,  # Alpaca assets API confirms shortability, not live HTB fee rate
                    "borrow_fee_annual_rate": None,
                    "borrow_fee_source": "Alpaca 资产接口（已确认可借，具体费率以券商实时报价为准）",
                    "note": "已通过Alpaca确认可做空状态；实际融券年化费率仍以开仓券商实时报价为准。",
                }
    except Exception:
        pass
    return {
        "borrow_status": "UNCONFIRMED",
        "shortable": None,
        "easy_to_borrow": None,
        "borrow_fee_known": False,
        "borrow_fee_annual_rate": None,
        "borrow_fee_source": "查询失败（未知）",
        "note": "Alpaca接口查询失败，借券资格及费率均未确认。",
    }


def fetch_us_quote_and_fundamentals(
    symbol: str,
    df: Optional[pd.DataFrame] = None,
    meta: Optional[Dict[str, Any]] = None,
    include_fundamentals: bool = True,
    fast_scan: bool = False,
) -> Dict[str, Any]:
    """Extract US stock/ETF quote + real SEC EDGAR XBRL & yfinance fundamentals."""
    sym = symbol.upper()
    fallback_meta = US_UNIVERSE_MAP.get(sym, {})
    quote: Dict[str, Any] = {
        "market": "US",
        "symbol": sym,
        "name": (meta or {}).get("shortName") or (meta or {}).get("longName") or fallback_meta.get("name", sym),
        "sector": fallback_meta.get("sector", "US Equity"),
        "industry": "",
        "currency": (meta or {}).get("currency", "USD"),
        "price": None,
        "prev_close": None,
        "change": None,
        "change_pct": None,
        "volume": None,
        "amount": None,
        "pre_market_price": None,
        "post_market_price": None,
        "pe_ttm": None,
        "pb": None,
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
        "total_market_cap": None,
        "turnover_rate": None,
        "dividend_yield_pct": None,
        "fiscal_period": None,
        "fundamental_source": "unavailable",
        "quote_type": (meta or {}).get("instrumentType", "EQUITY"),
        "quote_time": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "source": "yahoo:v8_chart",
        "delay_note": "美股公开接口行情(约15分钟延迟或最新收盘)",
        "news": [],
        "borrow_info": check_alpaca_borrowability(sym),
    }

    if meta:
        px = meta.get("regularMarketPrice")
        prev = meta.get("chartPreviousClose") or meta.get("previousClose")
        if px:
            quote["price"] = round(float(px), 4)
        if prev:
            quote["prev_close"] = round(float(prev), 4)
        if meta.get("regularMarketTime"):
            quote["quote_time"] = datetime.fromtimestamp(meta["regularMarketTime"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        if meta.get("regularMarketVolume"):
            quote["volume"] = float(meta["regularMarketVolume"])

    if df is not None and not df.empty:
        last = df.iloc[-1]
        prev_row = df.iloc[-2] if len(df) >= 2 else last
        if quote["price"] is None:
            quote["price"] = round(float(last["close"]), 4)
        if quote["prev_close"] is None:
            quote["prev_close"] = round(float(prev_row["close"]), 4)
        if quote["volume"] is None:
            quote["volume"] = float(last["volume"])
        quote["open"] = round(float(last["open"]), 4)
        quote["high"] = round(float(last["high"]), 4)
        quote["low"] = round(float(last["low"]), 4)
        quote["amount"] = float(quote["price"] * (quote["volume"] or 0.0))

    if quote["price"] and quote["prev_close"]:
        quote["change"] = round(quote["price"] - quote["prev_close"], 4)
        quote["change_pct"] = round((quote["change"] / quote["prev_close"]) * 100.0, 2)

    if not include_fundamentals:
        return quote

    # 1. Primary cloud-reliable audited fundamentals: Official SEC EDGAR XBRL
    sec_fund = fetch_us_sec_edgar_fundamentals(sym, quote["price"])
    if sec_fund:
        for k, v in sec_fund.items():
            if v is not None and k not in ("source",):
                quote[k] = v
        quote["fundamental_source"] = sec_fund["source"]

    # Skip slow yfinance.Ticker.info/.news during 28-stock batch scanning (SEC EDGAR already populated audited financials!)
    if fast_scan:
        return quote

    # 2. Supplementary enrichment from yfinance info (fills EV/EBITDA, dividend yield, pre/post market, news if not rate-limited)
    try:
        import yfinance as yf

        ticker = yf.Ticker(sym)
        info = ticker.info or {}
        if info:
            quote["name"] = info.get("shortName") or info.get("longName") or quote["name"]
            if info.get("sector"):
                quote["sector"] = str(info["sector"])
            if info.get("industry"):
                quote["industry"] = str(info["industry"])
            if info.get("quoteType"):
                quote["quote_type"] = str(info["quoteType"])
            quote["pre_market_price"] = info.get("preMarketPrice")
            quote["post_market_price"] = info.get("postMarketPrice")
            if info.get("dividendYield") is not None:
                dy = float(info["dividendYield"])
                quote["dividend_yield_pct"] = round(dy * 100.0 if dy < 1.0 else dy, 2)
            # Only overwrite missing fields so SEC EDGAR stays primary
            if quote["pe_ttm"] is None and info.get("trailingPE"):
                quote["pe_ttm"] = round(float(info["trailingPE"]), 2)
            if quote["pb"] is None and info.get("priceToBook"):
                quote["pb"] = round(float(info["priceToBook"]), 2)
            if quote["ps"] is None and info.get("priceToSalesTrailing12Months"):
                quote["ps"] = round(float(info["priceToSalesTrailing12Months"]), 2)
            if info.get("enterpriseToEbitda"):
                quote["ev_ebitda"] = round(float(info["enterpriseToEbitda"]), 2)
            if quote["total_market_cap"] is None and info.get("marketCap"):
                quote["total_market_cap"] = float(info["marketCap"])
            if quote["roe"] is None and info.get("returnOnEquity") is not None:
                quote["roe"] = round(float(info["returnOnEquity"]) * 100.0, 2)
            if quote["roa"] is None and info.get("returnOnAssets") is not None:
                quote["roa"] = round(float(info["returnOnAssets"]) * 100.0, 2)
            if quote["gross_margin"] is None and info.get("grossMargins") is not None:
                quote["gross_margin"] = round(float(info["grossMargins"]) * 100.0, 2)
            if quote["net_margin"] is None and info.get("profitMargins") is not None:
                quote["net_margin"] = round(float(info["profitMargins"]) * 100.0, 2)
            if quote["revenue_growth"] is None and info.get("revenueGrowth") is not None:
                quote["revenue_growth"] = round(float(info["revenueGrowth"]) * 100.0, 2)
            if quote["net_profit_growth"] is None and info.get("earningsGrowth") is not None:
                quote["net_profit_growth"] = round(float(info["earningsGrowth"]) * 100.0, 2)
            if quote["fundamental_source"] == "unavailable" and any(quote[k] is not None for k in ("pe_ttm", "roe", "revenue_growth")):
                quote["fundamental_source"] = "yfinance:info"
                quote["fiscal_period"] = "TTM (Yahoo Finance)"

        try:
            raw_news = ticker.news or []
            parsed_news = []
            for item in raw_news[:6]:
                content = item.get("content", item)
                title = content.get("title") or item.get("title")
                pub = content.get("pubDate") or item.get("providerPublishTime")
                if isinstance(pub, (int, float)):
                    pub = datetime.fromtimestamp(pub, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                provider = (content.get("provider") or {}).get("displayName") or item.get("publisher", "Yahoo Finance")
                link = (content.get("canonicalUrl") or {}).get("url") or item.get("link", "")
                if title:
                    parsed_news.append({
                        "title": str(title),
                        "published_at": str(pub or ""),
                        "source": str(provider),
                        "url": str(link),
                    })
            quote["news"] = parsed_news
        except Exception:
            pass
    except Exception:
        pass

    return quote
