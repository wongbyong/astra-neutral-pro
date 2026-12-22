"""US Stocks & ETFs Real Data Adapter.

Multi-source fallback chain (zero fabricated data):
1. yfinance (Yahoo Finance history + info + earnings + news + pre/post market)
2. Direct Yahoo Finance v8 Chart HTTP API
3. Stooq daily CSV fallback
4. Optional Alpaca API (only when ALPACA_API_KEY + ALPACA_SECRET_KEY are set) for borrowability check
"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
import pandas as pd

from backend.config import ALPACA_API_KEY, ALPACA_SECRET_KEY, US_SCAN_UNIVERSE

HEADERS_YAHOO = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
    "Accept": "application/json",
}

US_UNIVERSE_MAP = {item["code"]: item for item in US_SCAN_UNIVERSE}


def fetch_us_history_yahoo_http(symbol: str, range_str: str = "2y") -> Tuple[Optional[pd.DataFrame], Optional[Dict[str, Any]], str]:
    """Fast direct Yahoo Finance v8 chart API (often faster & cleaner than full yfinance info)."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range={range_str}&interval=1d&includePrePost=true"
    try:
        with httpx.Client(timeout=12.0, headers=HEADERS_YAHOO) as client:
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
    """Fetch adjusted daily OHLCV via yfinance."""
    try:
        import yfinance as yf

        hist = yf.Ticker(symbol).history(period=period, auto_adjust=True)
        if hist is None or hist.empty:
            return None, "yfinance(empty)"
        df = hist.reset_index()
        date_col = "Date" if "Date" in df.columns else df.columns[0]
        df["trade_date"] = pd.to_datetime(df[date_col]).dt.tz_localize(None)
        df = df.rename(columns={
            "Open": "open",
            "High": "high",
            "Low": "low",
            "Close": "close",
            "Volume": "volume",
        })
        df["amount"] = df["close"] * df["volume"]
        cols = ["trade_date", "open", "high", "low", "close", "volume", "amount"]
        return df[cols].dropna(subset=["close"]).sort_values("trade_date").reset_index(drop=True), "yfinance:history(auto_adjust)"
    except Exception:
        return None, "yfinance(error)"


def fetch_us_history_stooq(symbol: str) -> Tuple[Optional[pd.DataFrame], str]:
    """Fallback daily OHLCV via Stooq CSV (US tickers)."""
    stooq_sym = f"{symbol.lower().replace('.', '-')}.us"
    url = f"https://stooq.com/q/d/l/?s={stooq_sym}&i=d"
    try:
        with httpx.Client(timeout=10.0, headers=HEADERS_YAHOO) as client:
            r = client.get(url)
            r.raise_for_status()
            if "No data" in r.text or len(r.text) < 60:
                return None, "stooq(empty)"
            df = pd.read_csv(io.StringIO(r.text))
        if df.empty or "Close" not in df.columns:
            return None, "stooq(invalid)"
        df = df.rename(columns={
            "Date": "trade_date",
            "Open": "open",
            "High": "high",
            "Low": "low",
            "Close": "close",
            "Volume": "volume",
        })
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
        df["amount"] = df["close"] * df["volume"]
        return df[["trade_date", "open", "high", "low", "close", "volume", "amount"]].tail(520).reset_index(drop=True), "stooq:csv"
    except Exception:
        return None, "stooq(error)"


def check_alpaca_borrowability(symbol: str) -> Dict[str, Any]:
    """Check shortable & easy_to_borrow via Alpaca if user configured API keys."""
    if not (ALPACA_API_KEY and ALPACA_SECRET_KEY):
        return {
            "borrow_status": "UNCONFIRMED",
            "shortable": None,
            "easy_to_borrow": None,
            "estimated_borrow_fee_annual": None,
            "note": "未连接券商实时融券接口（如Alpaca/IBKR），借券资格及真实费率待下单前向券商确认。",
        }
    try:
        headers = {
            "APCA-API-KEY-ID": ALPACA_API_KEY,
            "APCA-API-SECRET-KEY": ALPACA_SECRET_KEY,
        }
        with httpx.Client(timeout=8.0, headers=headers) as client:
            r = client.get(f"https://paper-api.alpaca.markets/v2/assets/{symbol}")
            if r.status_code == 200:
                data = r.json()
                shortable = bool(data.get("shortable"))
                etb = bool(data.get("easy_to_borrow"))
                return {
                    "borrow_status": "CONFIRMED_ETB" if (shortable and etb) else ("CONFIRMED_HTB" if shortable else "NOT_SHORTABLE"),
                    "shortable": shortable,
                    "easy_to_borrow": etb,
                    "estimated_borrow_fee_annual": 0.005 if etb else (0.035 if shortable else None),
                    "note": "已通过Alpaca资产接口验证可做空状态；实际融券费率以开仓券商实时报价为准。",
                }
    except Exception:
        pass
    return {
        "borrow_status": "UNCONFIRMED",
        "shortable": None,
        "easy_to_borrow": None,
        "estimated_borrow_fee_annual": None,
        "note": "Alpaca接口查询失败，借券资格及费率待券商确认。",
    }


def fetch_us_quote_and_fundamentals(symbol: str, df: Optional[pd.DataFrame] = None, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Extract US stock/ETF live quote, pre/post market, fundamentals, news & borrowability."""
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

    # Enrich with yfinance info & news (gracefully ignore if rate-limited)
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
            quote["pe_ttm"] = info.get("trailingPE")
            quote["pb"] = info.get("priceToBook")
            quote["ps"] = info.get("priceToSalesTrailing12Months")
            quote["ev_ebitda"] = info.get("enterpriseToEbitda")
            mcap = info.get("marketCap")
            quote["total_market_cap"] = float(mcap) if mcap else None
            fcf = info.get("freeCashflow")
            if fcf and mcap and mcap > 0:
                quote["fcf_yield"] = round(float(fcf) / float(mcap) * 100.0, 2)
            if info.get("returnOnEquity") is not None:
                quote["roe"] = round(float(info["returnOnEquity"]) * 100.0, 2)
            if info.get("returnOnAssets") is not None:
                quote["roa"] = round(float(info["returnOnAssets"]) * 100.0, 2)
            if info.get("grossMargins") is not None:
                quote["gross_margin"] = round(float(info["grossMargins"]) * 100.0, 2)
            if info.get("profitMargins") is not None:
                quote["net_margin"] = round(float(info["profitMargins"]) * 100.0, 2)
            if info.get("debtToEquity") is not None:
                dte = float(info["debtToEquity"])
                quote["debt_to_asset"] = round(dte / (100.0 + dte) * 100.0, 2) if dte >= 0 else None
            if info.get("revenueGrowth") is not None:
                quote["revenue_growth"] = round(float(info["revenueGrowth"]) * 100.0, 2)
            if info.get("earningsGrowth") is not None:
                quote["net_profit_growth"] = round(float(info["earningsGrowth"]) * 100.0, 2)
                quote["eps_growth"] = round(float(info["earningsGrowth"]) * 100.0, 2)
            if info.get("operatingCashflow") and info.get("netIncomeToCommon") and abs(info["netIncomeToCommon"]) > 1:
                quote["operating_cashflow_ratio"] = round(float(info["operatingCashflow"]) / abs(float(info["netIncomeToCommon"])) * 100.0, 2)
            if info.get("sharesOutstanding") and quote["volume"]:
                quote["turnover_rate"] = round(float(quote["volume"]) / float(info["sharesOutstanding"]) * 100.0, 3)
            quote["source"] = "yfinance:info+chart"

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
