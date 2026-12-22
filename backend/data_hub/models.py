"""Unified market data structures, provenance tracking, and strict no-fabrication exceptions."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


class MarketDataUnavailableError(RuntimeError):
    """Raised when live feeds fail and no valid fresh data exists. Never fabricate prices."""

    def __init__(self, symbol: str, market: str, reason: str, attempted_sources: Optional[List[str]] = None):
        self.symbol = symbol
        self.market = market
        self.reason = reason
        self.attempted_sources = attempted_sources or []
        super().__init__(f"[{market}:{symbol}] 真实行情数据暂不可用: {reason}")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error": "MARKET_DATA_UNAVAILABLE",
            "symbol": self.symbol,
            "market": self.market,
            "reason": self.reason,
            "attempted_sources": self.attempted_sources,
            "fabricated_fallback": False,
            "message": f"无法获取 {self.symbol} ({self.market}) 的有效真实行情，系统已拒绝生成虚构价格与交易结论。",
        }


@dataclass
class DataProvenance:
    source: str
    market: str
    quote_time: str
    fetched_at: str = field(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"))
    delay_note: str = "准实时/日线(取决于交易所公开接口)"
    coverage: str = "OHLCV + 基础指标"
    sync_status: str = "OK"  # OK | DEGRADED_CACHE | STALE | UNAVAILABLE
    is_stale: bool = False
    from_cache: bool = False
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def normalize_symbol(raw: str, market_hint: Optional[str] = None) -> Dict[str, str]:
    """Detect market (CN vs US) and normalize ticker symbol cleanly."""
    s = raw.strip().upper()
    # Strip prefixes like SH600519, SZ000858, 600519.SH, 000858.SZ
    clean = s
    if clean.startswith(("SH", "SZ", "BJ")) and len(clean) == 8 and clean[2:].isdigit():
        clean = clean[2:]
        return {"market": "CN", "symbol": clean}
    if "." in clean:
        parts = clean.split(".")
        if parts[0].isdigit() and len(parts[0]) == 6 and parts[1] in ("SH", "SS", "SZ", "BJ"):
            return {"market": "CN", "symbol": parts[0]}
    if clean.isdigit() and len(clean) == 6:
        return {"market": "CN", "symbol": clean}
    if market_hint and market_hint.upper() == "CN" and clean.isdigit():
        return {"market": "CN", "symbol": clean.zfill(6)}
    # CFFEX futures symbols like IF, IF2506, IC0, IM2509
    if any(clean.startswith(p) for p in ("IF", "IH", "IC", "IM")) and (len(clean) == 2 or clean[2:].isdigit()):
        return {"market": "CN_FUTURES", "symbol": clean}
    return {"market": "US", "symbol": clean}


def cn_exchange_prefix(code: str) -> str:
    """Return 'sh', 'sz', or 'bj' prefix for a 6-digit CN stock or index code."""
    c = code.strip()
    if c.startswith(("6", "9", "5")):
        return f"sh{c}"
    if c.startswith(("8", "4")):
        return f"bj{c}"
    return f"sz{c}"
