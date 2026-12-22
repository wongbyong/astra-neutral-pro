"""Configuration, market rules, CFFEX contract specs, and fee schedules for ASTRA NEUTRAL PRO."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("ASTRA_DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "astra_neutral.duckdb"
PORTFOLIO_DB_PATH = DATA_DIR / "private_vault.sqlite3"

# Optional third-party API keys (never required; never paid without user consent)
TUSHARE_TOKEN = os.getenv("TUSHARE_TOKEN", "").strip()
ALPACA_API_KEY = os.getenv("ALPACA_API_KEY", "").strip()
ALPACA_SECRET_KEY = os.getenv("ALPACA_SECRET_KEY", "").strip()

# Cache TTLs (seconds)
QUOTE_TTL_SECONDS = int(os.getenv("QUOTE_TTL_SECONDS", "90"))
HISTORY_TTL_SECONDS = int(os.getenv("HISTORY_TTL_SECONDS", "3600"))
FUNDAMENTAL_TTL_SECONDS = int(os.getenv("FUNDAMENTAL_TTL_SECONDS", "21600"))
FUTURES_TTL_SECONDS = int(os.getenv("FUTURES_TTL_SECONDS", "120"))

# Strict staleness threshold (hours) - beyond this, mark stale and refuse fabricated trading signal
STALE_DATA_WARNING_DAYS = 5

# Market trading rules & fee schedules (conservative realistic defaults)
MARKET_RULES: Dict[str, Dict[str, Any]] = {
    "CN": {
        "currency": "CNY",
        "symbol_prefix": "¥",
        "timezone": "Asia/Shanghai",
        "lot_size": 100,  # A-share minimum buy lot = 100 shares (1手)
        "commission_rate": 0.00025,  # 万2.5佣金
        "min_commission": 5.0,
        "stamp_duty_sell": 0.0005,  # 卖出印花税 0.05% (2023年8月后减半征收)
        "transfer_fee": 0.00001,  # 过户费 0.001%
        "slippage_bps": 8.0,  # 8 bps conservative slippage
        "price_limit_main": 0.10,
        "price_limit_gem_star": 0.20,  # 300xxx / 688xxx
        "price_limit_st": 0.05,
        "t_plus_n": 1,
        "trading_days_per_year": 242,
    },
    "US": {
        "currency": "USD",
        "symbol_prefix": "$",
        "timezone": "America/New_York",
        "lot_size": 1,
        "commission_per_share": 0.005,
        "min_commission": 1.0,
        "commission_rate": 0.0003,  # effective blended rate estimate
        "sec_fee_sell": 0.0000278,
        "slippage_bps": 5.0,
        "default_borrow_rate_etf": 0.005,  # 0.5% annualized estimate for liquid ETFs
        "default_borrow_rate_stock": 0.015,  # 1.5% annualized estimate (marked unconfirmed without broker feed)
        "t_plus_n": 1,
        "trading_days_per_year": 252,
    },
}

# CFFEX Equity Index Futures official contract specifications
# Reference: China Financial Futures Exchange (CFFEX) public rules
CFFEX_SPECS: Dict[str, Dict[str, Any]] = {
    "IF": {
        "name": "沪深300股指期货",
        "name_en": "CSI 300 Index Futures",
        "index_code": "000300",
        "index_name": "沪深300",
        "index_ak_symbol": "sh000300",
        "multiplier": 300,  # 300 CNY per index point
        "tick_size": 0.2,
        "exchange_margin_rate": 0.12,  # 中金所基础保证金率参考 12%
        "broker_margin_rate": 0.15,  # 期货公司常见加收后保证金率 15%
        "commission_open_rate": 0.000023,  # 万分之0.23
        "commission_close_today_rate": 0.00023,  # 平今手续费参考（实际以交易所最新通知为准）
        "rollover_bps_per_month": 12.0,  # 月均展期冲击与价差参考估算
        "sina_continuous": "IF0",
    },
    "IH": {
        "name": "上证50股指期货",
        "name_en": "SSE 50 Index Futures",
        "index_code": "000016",
        "index_name": "上证50",
        "index_ak_symbol": "sh000016",
        "multiplier": 300,
        "tick_size": 0.2,
        "exchange_margin_rate": 0.12,
        "broker_margin_rate": 0.15,
        "commission_open_rate": 0.000023,
        "commission_close_today_rate": 0.00023,
        "rollover_bps_per_month": 10.0,
        "sina_continuous": "IH0",
    },
    "IC": {
        "name": "中证500股指期货",
        "name_en": "CSI 500 Index Futures",
        "index_code": "000905",
        "index_name": "中证500",
        "index_ak_symbol": "sh000905",
        "multiplier": 200,  # 200 CNY per index point
        "tick_size": 0.2,
        "exchange_margin_rate": 0.12,
        "broker_margin_rate": 0.15,
        "commission_open_rate": 0.000023,
        "commission_close_today_rate": 0.00023,
        "rollover_bps_per_month": 18.0,
        "sina_continuous": "IC0",
    },
    "IM": {
        "name": "中证1000股指期货",
        "name_en": "CSI 1000 Index Futures",
        "index_code": "000852",
        "index_name": "中证1000",
        "index_ak_symbol": "sh000852",
        "multiplier": 200,  # 200 CNY per index point
        "tick_size": 0.2,
        "exchange_margin_rate": 0.12,
        "broker_margin_rate": 0.16,  # IM波动较高，期货公司普遍保证金略高
        "commission_open_rate": 0.000023,
        "commission_close_today_rate": 0.00023,
        "rollover_bps_per_month": 22.0,
        "sina_continuous": "IM0",
    },
}

# CN Benchmarks
CN_BENCHMARKS = {
    "000016": {"name": "上证50", "future": "IH", "ak_symbol": "sh000016"},
    "000300": {"name": "沪深300", "future": "IF", "ak_symbol": "sh000300"},
    "000905": {"name": "中证500", "future": "IC", "ak_symbol": "sh000905"},
    "000852": {"name": "中证1000", "future": "IM", "ak_symbol": "sh000852"},
}

# US Benchmarks & Sector ETFs
US_BENCHMARKS = {
    "SPY": {"name": "S&P 500 ETF", "category": "broad"},
    "QQQ": {"name": "Nasdaq 100 ETF", "category": "broad"},
    "IWM": {"name": "Russell 2000 ETF", "category": "broad"},
}

US_SECTOR_ETFS = {
    "Technology": "XLK",
    "Information Technology": "XLK",
    "Semiconductors": "SMH",
    "Financial Services": "XLF",
    "Financials": "XLF",
    "Healthcare": "XLV",
    "Health Care": "XLV",
    "Consumer Cyclical": "XLY",
    "Consumer Discretionary": "XLY",
    "Consumer Defensive": "XLP",
    "Consumer Staples": "XLP",
    "Communication Services": "XLC",
    "Industrials": "XLI",
    "Energy": "XLE",
    "Utilities": "XLU",
    "Real Estate": "XLRE",
    "Basic Materials": "XLB",
    "Materials": "XLB",
}

# Curated representative liquid universes for fast live cross-sectional scanning
# (Users can also search & analyze ANY A-share 6-digit code or ANY US ticker)
CN_SCAN_UNIVERSE = [
    {"code": "600519", "name": "贵州茅台", "sector": "食品饮料", "cap_tier": "large"},
    {"code": "300750", "name": "宁德时代", "sector": "电力设备", "cap_tier": "large"},
    {"code": "601318", "name": "中国平安", "sector": "非银金融", "cap_tier": "large"},
    {"code": "600036", "name": "招商银行", "sector": "银行", "cap_tier": "large"},
    {"code": "000858", "name": "五粮液", "sector": "食品饮料", "cap_tier": "large"},
    {"code": "002594", "name": "比亚迪", "sector": "汽车", "cap_tier": "large"},
    {"code": "000333", "name": "美的集团", "sector": "家用电器", "cap_tier": "large"},
    {"code": "600900", "name": "长江电力", "sector": "公用事业", "cap_tier": "large"},
    {"code": "601899", "name": "紫金矿业", "sector": "有色金属", "cap_tier": "large"},
    {"code": "600276", "name": "恒瑞医药", "sector": "医药生物", "cap_tier": "large"},
    {"code": "002475", "name": "立讯精密", "sector": "电子", "cap_tier": "large"},
    {"code": "300308", "name": "中际旭创", "sector": "通信", "cap_tier": "mid"},
    {"code": "002371", "name": "北方华创", "sector": "电子", "cap_tier": "mid"},
    {"code": "688981", "name": "中芯国际", "sector": "电子", "cap_tier": "large"},
    {"code": "300059", "name": "东方财富", "sector": "非银金融", "cap_tier": "large"},
    {"code": "600030", "name": "中信证券", "sector": "非银金融", "cap_tier": "large"},
    {"code": "601088", "name": "中国神华", "sector": "煤炭", "cap_tier": "large"},
    {"code": "600887", "name": "伊利股份", "sector": "食品饮料", "cap_tier": "mid"},
    {"code": "300124", "name": "汇川技术", "sector": "机械设备", "cap_tier": "mid"},
    {"code": "688256", "name": "寒武纪", "sector": "电子", "cap_tier": "mid"},
    {"code": "000001", "name": "平安银行", "sector": "银行", "cap_tier": "mid"},
    {"code": "601138", "name": "工业富联", "sector": "电子", "cap_tier": "large"},
    {"code": "002415", "name": "海康威视", "sector": "计算机", "cap_tier": "large"},
    {"code": "300760", "name": "迈瑞医疗", "sector": "医药生物", "cap_tier": "large"},
    {"code": "603259", "name": "药明康德", "sector": "医药生物", "cap_tier": "mid"},
    {"code": "600309", "name": "万华化学", "sector": "基础化工", "cap_tier": "large"},
    {"code": "002230", "name": "科大讯飞", "sector": "计算机", "cap_tier": "mid"},
    {"code": "300015", "name": "爱尔眼科", "sector": "医药生物", "cap_tier": "mid"},
    {"code": "600690", "name": "海尔智家", "sector": "家用电器", "cap_tier": "mid"},
    {"code": "601668", "name": "中国建筑", "sector": "建筑装饰", "cap_tier": "large"},
]

US_SCAN_UNIVERSE = [
    {"code": "NVDA", "name": "NVIDIA Corp", "sector": "Technology", "cap_tier": "large"},
    {"code": "AAPL", "name": "Apple Inc", "sector": "Technology", "cap_tier": "large"},
    {"code": "MSFT", "name": "Microsoft Corp", "sector": "Technology", "cap_tier": "large"},
    {"code": "AMZN", "name": "Amazon.com Inc", "sector": "Consumer Cyclical", "cap_tier": "large"},
    {"code": "META", "name": "Meta Platforms", "sector": "Communication Services", "cap_tier": "large"},
    {"code": "GOOGL", "name": "Alphabet Inc", "sector": "Communication Services", "cap_tier": "large"},
    {"code": "AVGO", "name": "Broadcom Inc", "sector": "Technology", "cap_tier": "large"},
    {"code": "TSLA", "name": "Tesla Inc", "sector": "Consumer Cyclical", "cap_tier": "large"},
    {"code": "AMD", "name": "Advanced Micro Devices", "sector": "Technology", "cap_tier": "large"},
    {"code": "TSM", "name": "TSMC ADR", "sector": "Technology", "cap_tier": "large"},
    {"code": "JPM", "name": "JPMorgan Chase", "sector": "Financial Services", "cap_tier": "large"},
    {"code": "GS", "name": "Goldman Sachs", "sector": "Financial Services", "cap_tier": "large"},
    {"code": "V", "name": "Visa Inc", "sector": "Financial Services", "cap_tier": "large"},
    {"code": "LLY", "name": "Eli Lilly", "sector": "Healthcare", "cap_tier": "large"},
    {"code": "UNH", "name": "UnitedHealth Group", "sector": "Healthcare", "cap_tier": "large"},
    {"code": "JNJ", "name": "Johnson & Johnson", "sector": "Healthcare", "cap_tier": "large"},
    {"code": "XOM", "name": "Exxon Mobil", "sector": "Energy", "cap_tier": "large"},
    {"code": "CVX", "name": "Chevron Corp", "sector": "Energy", "cap_tier": "large"},
    {"code": "COST", "name": "Costco Wholesale", "sector": "Consumer Defensive", "cap_tier": "large"},
    {"code": "WMT", "name": "Walmart Inc", "sector": "Consumer Defensive", "cap_tier": "large"},
    {"code": "CAT", "name": "Caterpillar Inc", "sector": "Industrials", "cap_tier": "large"},
    {"code": "GE", "name": "GE Aerospace", "sector": "Industrials", "cap_tier": "large"},
    {"code": "NFLX", "name": "Netflix Inc", "sector": "Communication Services", "cap_tier": "large"},
    {"code": "CRM", "name": "Salesforce Inc", "sector": "Technology", "cap_tier": "large"},
    {"code": "ORCL", "name": "Oracle Corp", "sector": "Technology", "cap_tier": "large"},
    {"code": "PLTR", "name": "Palantir Technologies", "sector": "Technology", "cap_tier": "mid"},
    {"code": "SNOW", "name": "Snowflake Inc", "sector": "Technology", "cap_tier": "mid"},
    {"code": "COIN", "name": "Coinbase Global", "sector": "Financial Services", "cap_tier": "mid"},
]

US_PEER_GROUPS = {
    "Technology": ["NVDA", "AMD", "AVGO", "TSM", "MSFT", "AAPL", "ORCL", "CRM", "PLTR"],
    "Financial Services": ["JPM", "GS", "V", "BAC", "MS"],
    "Healthcare": ["LLY", "UNH", "JNJ", "ABBV", "MRK"],
    "Communication Services": ["META", "GOOGL", "NFLX", "DIS"],
    "Consumer Cyclical": ["AMZN", "TSLA", "HD", "MCD"],
    "Consumer Defensive": ["COST", "WMT", "PG", "KO"],
    "Energy": ["XOM", "CVX", "COP", "SLB"],
    "Industrials": ["CAT", "GE", "HON", "UNP"],
}
