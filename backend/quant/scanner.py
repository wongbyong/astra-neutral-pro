"""Section 09: AI Multi-Market Opportunity Scanner (Mode B).

Scans real liquid CN or US universes concurrently, runs full cross-sectional
multi-factor neutralization & de-duplication, filters by user constraints, and
returns ranked actionable opportunities ready for Deep Analysis or Trade Plan generation.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

import numpy as np

from backend.config import CN_SCAN_UNIVERSE, MARKET_RULES, US_SCAN_UNIVERSE
from backend.data_hub.hub import data_hub
from backend.quant.factor_engine import extract_raw_factors, score_cross_section
from backend.quant.market_regime import evaluate_market_regime
from backend.quant.trend_engine import analyze_stock_trend

STRATEGIES: Dict[str, Dict[str, Any]] = {
    "beta_neutral_alpha": {
        "name": "Beta中性Alpha选股",
        "name_en": "Beta-Neutral Alpha",
        "desc": "兼顾残差动量、高质量盈利、合理估值与低特质波动，最适配股指期货/ETF对冲。",
        "weights": {"momentum": 0.24, "quality": 0.24, "valuation": 0.16, "growth": 0.12, "volatility": 0.14, "liquidity": 0.05, "sector": 0.03, "event": 0.02},
    },
    "quality_growth": {
        "name": "优质成长",
        "name_en": "Quality Growth",
        "desc": "侧重高ROE、高利润率与持续营收/盈利增速。",
        "weights": {"momentum": 0.14, "quality": 0.30, "valuation": 0.10, "growth": 0.28, "volatility": 0.08, "liquidity": 0.05, "sector": 0.03, "event": 0.02},
    },
    "strong_momentum": {
        "name": "强势动量",
        "name_en": "Strong Momentum",
        "desc": "聚焦多周期相对收益、残差动量与趋势稳定性突出的强势股。",
        "weights": {"momentum": 0.38, "quality": 0.12, "valuation": 0.06, "growth": 0.12, "volatility": 0.10, "liquidity": 0.12, "sector": 0.08, "event": 0.02},
    },
    "value_reversion": {
        "name": "低估值修复",
        "name_en": "Value Reversion",
        "desc": "挖掘PE/PB/现金流收益率具备安全边际且基本面未恶化的修复标的。",
        "weights": {"momentum": 0.08, "quality": 0.22, "valuation": 0.38, "growth": 0.10, "volatility": 0.12, "liquidity": 0.05, "sector": 0.03, "event": 0.02},
    },
    "sector_leader": {
        "name": "行业龙头",
        "name_en": "Sector Leaders",
        "desc": "筛选行业景气度领先、流动性充裕且盈利质量稳健的核心龙头。",
        "weights": {"momentum": 0.16, "quality": 0.28, "valuation": 0.12, "growth": 0.14, "volatility": 0.10, "liquidity": 0.10, "sector": 0.08, "event": 0.02},
    },
    "defensive_quality": {
        "name": "稳健质量",
        "name_en": "Defensive Quality",
        "desc": "高盈利质量叠加低波动与低最大回撤，适合高波动或下行市场环境。",
        "weights": {"momentum": 0.08, "quality": 0.32, "valuation": 0.18, "growth": 0.08, "volatility": 0.26, "liquidity": 0.04, "sector": 0.02, "event": 0.02},
    },
    "trend_breakout": {
        "name": "趋势突破",
        "name_en": "Trend Breakout",
        "desc": "强调量价突破强度、相对成交量放大与均线多头共振。",
        "weights": {"momentum": 0.32, "quality": 0.10, "valuation": 0.06, "growth": 0.10, "volatility": 0.08, "liquidity": 0.24, "sector": 0.08, "event": 0.02},
    },
    "fundamental_momentum": {
        "name": "基本面与动量共振",
        "name_en": "Fundamental + Momentum",
        "desc": "要求盈利成长/质量与价格残差动量同向确认，过滤纯概念炒作。",
        "weights": {"momentum": 0.28, "quality": 0.24, "valuation": 0.12, "growth": 0.20, "volatility": 0.08, "liquidity": 0.04, "sector": 0.02, "event": 0.02},
    },
}


def scan_market_opportunities(
    market: str = "CN",
    strategy: str = "beta_neutral_alpha",
    sector_filter: Optional[str] = None,
    cap_tier: str = "all",  # all | large | mid
    horizon_days: int = 20,
    max_volatility_pct: float = 60.0,
    min_avg_amount: float = 0.0,
    allow_short: bool = False,
    limit: int = 20,
    fast_mode: bool = True,
) -> Dict[str, Any]:
    """Run real cross-sectional scan over liquid CN or US universe."""
    mkt = market.upper()
    strat_cfg = STRATEGIES.get(strategy, STRATEGIES["beta_neutral_alpha"])
    regime = evaluate_market_regime(mkt, force_refresh=False)

    universe = list(CN_SCAN_UNIVERSE if mkt == "CN" else US_SCAN_UNIVERSE)
    if sector_filter and sector_filter != "all":
        universe = [u for u in universe if sector_filter.lower() in u["sector"].lower()]
    if cap_tier in ("large", "mid"):
        universe = [u for u in universe if u["cap_tier"] == cap_tier]

    # Fetch benchmark once
    bm_code = "000300" if mkt == "CN" else "SPY"
    bench_df, bm_prov = data_hub.get_ohlcv(bm_code, market_hint=mkt, is_index=(mkt == "CN"), days=300)
    trading_days = MARKET_RULES[mkt]["trading_days_per_year"]

    # Concurrent real-data fetch (keep fundamentals lightweight in fast_mode to avoid rate limits)
    snapshots: Dict[str, Dict[str, Any]] = {}
    errors: List[str] = []

    def _fetch_one(item: Dict[str, str]) -> Optional[Dict[str, Any]]:
        try:
            snap = data_hub.get_stock_snapshot(
                item["code"],
                market_hint=mkt,
                include_fundamentals=(not fast_mode),
                force_refresh=False,
            )
            # Ensure sector metadata from curated universe if quote omitted it
            if not snap["quote"].get("sector") or snap["quote"]["sector"] in ("A股综合", "US Equity"):
                snap["quote"]["sector"] = item["sector"]
            if not snap["quote"].get("name") or snap["quote"]["name"] == item["code"]:
                snap["quote"]["name"] = item["name"]
            snap["cap_tier"] = item["cap_tier"]
            return snap
        except Exception as exc:
            errors.append(f"{item['code']}: {exc}")
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(_fetch_one, item) for item in universe]
        for fut in as_completed(futs):
            res = fut.result()
            if res is not None:
                snapshots[res["symbol"]] = res

    if not snapshots:
        return {
            "market": mkt,
            "strategy": strategy,
            "strategy_name": strat_cfg["name"],
            "status": "UNAVAILABLE",
            "message": "股票池行情拉取全部失败，未生成任何虚构候选标的。",
            "errors": errors[:5],
            "results": [],
        }

    # Compute sector 20d momentum & sector PE median from live cross-section
    sector_rets: Dict[str, List[float]] = {}
    sector_pes: Dict[str, List[float]] = {}
    for sym, snap in snapshots.items():
        c = snap["ohlcv"]["close"].astype(float)
        sec = snap["quote"].get("sector", "综合")
        if len(c) >= 21:
            r20 = float((c.iloc[-1] / c.iloc[-21] - 1.0) * 100.0)
            sector_rets.setdefault(sec, []).append(r20)
        pe = snap["quote"].get("pe_ttm")
        if pe and 0 < float(pe) < 200:
            sector_pes.setdefault(sec, []).append(float(pe))

    # Extract raw factors & trend for every stock
    raw_map: Dict[str, Dict[str, Any]] = {}
    trend_map: Dict[str, Dict[str, Any]] = {}
    for sym, snap in snapshots.items():
        sec = snap["quote"].get("sector", "综合")
        sec_mom = float(np.mean(sector_rets.get(sec, [0.0])))
        sec_pe_med = float(np.median(sector_pes[sec])) if sector_pes.get(sec) else None
        raw_map[sym] = extract_raw_factors(
            df=snap["ohlcv"],
            benchmark_df=bench_df,
            quote=snap["quote"],
            fundamentals=snap["fundamentals"] or snap["quote"],
            sector_momentum_20d=sec_mom,
            sector_pe_median=sec_pe_med,
            trading_days=trading_days,
        )
        trend_map[sym] = analyze_stock_trend(snap["ohlcv"], benchmark_df=bench_df, sector_ret_20d=sec_mom)

    # Full cross-sectional winsorization + neutralization + collinearity-controlled 0-100 scoring
    scored = score_cross_section(
        raw_map,
        regime_tilts=regime["linkage"].get("factor_tilts"),
        strategy_weights=strat_cfg["weights"],
    )

    rows: List[Dict[str, Any]] = []
    for sym, sc in scored.items():
        snap = snapshots[sym]
        q = snap["quote"]
        tr = trend_map[sym]
        disp = sc["display_raw"]
        vol_60 = float(disp.get("hist_vol_60d_pct") or 30.0)
        avg_amt = float(disp.get("avg_amount_20d") or 0.0)

        # Apply user risk & liquidity filters
        if vol_60 > max_volatility_pct:
            continue
        if avg_amt < min_avg_amount:
            continue
        if q.get("is_suspended") or q.get("is_st"):
            continue

        cats = sc["categories"]
        top_cat = max(cats.values(), key=lambda x: x["score"])
        weak_cat = min(cats.values(), key=lambda x: x["score"])

        # Clear opportunity & risk bullets
        opp = f"{top_cat['name']} {top_cat['score']:.0f}分；趋势：{tr['classification']}；60日残差动量 {disp.get('resid_mom_60d_pct')}%。"
        risks = []
        if vol_60 > 40:
            risks.append(f"60日年化波动偏高({vol_60:.1f}%)")
        if tr["classification_code"] == "OVEREXTENDED_RISK":
            risks.append("短期乖离过大/高位过热")
        if weak_cat["score"] < 35:
            risks.append(f"{weak_cat['name']}偏弱({weak_cat['score']:.0f}分)")
        if not risks:
            risks.append(f"关注基准相关性与{weak_cat['name']}变化")

        rows.append({
            "symbol": sym,
            "name": q.get("name", sym),
            "market": mkt,
            "sector": q.get("sector", "综合"),
            "cap_tier": snap.get("cap_tier", "large"),
            "price": q["price"],
            "change_pct": q.get("change_pct", 0.0),
            "composite_score": sc["composite_score"],
            "sector_rank": sc["sector_rank"],
            "trend_label": tr["classification"],
            "trend_code": tr["classification_code"],
            "horizon_days": horizon_days,
            "beta_120": round(float(raw_map[sym]["raw"].get("beta_120") or 1.0), 2),
            "vol_60d_pct": round(vol_60, 1),
            "resid_mom_60d_pct": disp.get("resid_mom_60d_pct"),
            "ret_20d_pct": disp.get("ret_20d_pct"),
            "pe_ttm": disp.get("pe_ttm"),
            "pb": disp.get("pb"),
            "avg_amount_20d": avg_amt,
            "data_quality_pct": sc["data_coverage_pct"],
            "oos_status": "截面多因子已中性化（进入个股页查看Purged Walk-Forward样本外验证）",
            "category_scores": {k: v["score"] for k, v in cats.items()},
            "key_opportunity": opp,
            "key_risk": "；".join(risks),
            "side_suggestion": "多头候选" if sc["composite_score"] >= 58 else ("空头观察" if (allow_short and sc["composite_score"] <= 35) else "中性观察"),
            "quote_time": snap["provenance"]["quote_time"],
        })

    rows.sort(key=lambda x: x["composite_score"], reverse=True)
    for idx, r in enumerate(rows, 1):
        r["rank"] = idx

    return {
        "market": mkt,
        "strategy": strategy,
        "strategy_name": strat_cfg["name"],
        "strategy_desc": strat_cfg["desc"],
        "regime": regime["regime"],
        "regime_guidance": regime["linkage"]["guidance"],
        "scanned_count": len(snapshots),
        "matched_count": len(rows),
        "failed_count": len(errors),
        "benchmark_provenance": bm_prov.to_dict(),
        "score_disclaimer": "综合评分为截面0-100分位（行业/市值中性化+共线性降权），不代表上涨概率。",
        "results": rows[:limit],
        "strategies_catalog": {k: {"name": v["name"], "name_en": v["name_en"], "desc": v["desc"]} for k, v in STRATEGIES.items()},
    }
