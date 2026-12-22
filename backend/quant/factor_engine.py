"""Section 07: Full 8-Category Explainable Multi-Factor Engine (A-H).

Features:
- Winsorization (MAD clipping)
- Missing-value handling with coverage reporting
- Cross-sectional z-score standardization
- Industry & log-size neutralization
- Collinearity / redundancy de-duplication (inverse-correlation weighting inside categories)
- Explainable 0-100 percentile scores (explicitly NOT probability of price increase)
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import statsmodels.api as sm

from backend.quant.trend_engine import compute_atr

POSITIVE_WORDS = [
    "增长", "预增", "超预期", "回购", "增持", "分红", "突破", "创新高", "中标", "盈利", "上调", "扩张",
    "beat", "beats", "surge", "record", "upgrade", "raises", "buyback", "growth", "strong", "outperform", "profit",
]
NEGATIVE_WORDS = [
    "亏损", "预减", "下调", "减持", "处罚", "立案", "违约", "诉讼", "暴跌", "风险", "下滑", "不及预期", "质押",
    "miss", "misses", "downgrade", "cuts", "lawsuit", "probe", "decline", "loss", "weak", "warning", "investigation",
]


def _score_news_sentiment(news_items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Deterministic, transparent sentiment scoring on real timestamped headlines only."""
    if not news_items:
        return {
            "score": 0.0,
            "headline_count": 0,
            "label": "无近期公开新闻/公告样本",
            "evidence": [],
        }
    scores = []
    evidence = []
    for item in news_items[:6]:
        title = str(item.get("title", ""))
        low = title.lower()
        pos = sum(1 for w in POSITIVE_WORDS if w in low)
        neg = sum(1 for w in NEGATIVE_WORDS if w in low)
        s = (pos - neg) / max(1, pos + neg) if (pos + neg) > 0 else 0.0
        scores.append(s)
        evidence.append({
            "title": title,
            "published_at": item.get("published_at", ""),
            "source": item.get("source", ""),
            "polarity": "偏正面" if s > 0 else ("偏负面" if s < 0 else "中性"),
        })
    avg = float(np.mean(scores))
    label = "事件情绪偏正面" if avg > 0.15 else ("事件情绪偏负面" if avg < -0.15 else "事件情绪中性")
    return {"score": round(avg, 3), "headline_count": len(scores), "label": label, "evidence": evidence}


def extract_raw_factors(
    df: pd.DataFrame,
    benchmark_df: pd.DataFrame,
    quote: Dict[str, Any],
    fundamentals: Dict[str, Any],
    sector_momentum_20d: float = 0.0,
    sector_pe_median: Optional[float] = None,
    trading_days: int = 242,
) -> Dict[str, Any]:
    """Extract all 8 categories (A-H) of raw factor values from real OHLCV + fundamentals + news."""
    work = df.sort_values("trade_date").reset_index(drop=True)
    close = work["close"].astype(float)
    vol = work["volume"].astype(float)
    amt = work["amount"].astype(float)
    ret = close.pct_change().dropna()
    n = len(close)
    last = float(close.iloc[-1])

    # Align with benchmark
    merged = pd.merge(
        work[["trade_date", "close"]].rename(columns={"close": "s"}),
        benchmark_df[["trade_date", "close"]].rename(columns={"close": "b"}),
        on="trade_date",
        how="inner",
    ).sort_values("trade_date")

    # A. Momentum
    ret_20d = float(close.iloc[-1] / close.iloc[-21] - 1.0) if n >= 21 else np.nan
    ret_60d = float(close.iloc[-1] / close.iloc[-61] - 1.0) if n >= 61 else np.nan
    ret_120d = float(close.iloc[-1] / close.iloc[-121] - 1.0) if n >= 121 else np.nan
    mom_12_1 = float(close.iloc[-22] / close.iloc[-min(n, 252)] - 1.0) if n >= 90 else ret_60d

    rel_idx_60d = np.nan
    beta_120 = np.nan
    resid_mom_60d = np.nan
    idio_vol = np.nan
    if len(merged) >= 65:
        b_ret_60 = float(merged["b"].iloc[-1] / merged["b"].iloc[-61] - 1.0)
        s_ret_60 = float(merged["s"].iloc[-1] / merged["s"].iloc[-61] - 1.0)
        rel_idx_60d = s_ret_60 - b_ret_60
        sub = merged.tail(125).copy()
        sub["sr"] = sub["s"].pct_change()
        sub["br"] = sub["b"].pct_change()
        sub = sub.dropna()
        if len(sub) >= 40 and sub["br"].var() > 1e-10:
            X = sm.add_constant(sub["br"].values)
            ols = sm.OLS(sub["sr"].values, X).fit()
            beta_120 = float(ols.params[1])
            resid = sub["sr"].values - beta_120 * sub["br"].values
            resid_mom_60d = float(np.prod(1.0 + resid[-min(60, len(resid)):]) - 1.0)
            idio_vol = float(np.std(resid, ddof=1) * np.sqrt(trading_days))

    # Trend stability: R² of log(close) vs linear time over 60 days
    trend_stability = np.nan
    if n >= 60:
        y = np.log(close.tail(60).values)
        x = np.arange(len(y), dtype=float)
        corr = np.corrcoef(x, y)[0, 1]
        slope_sign = 1.0 if corr >= 0 else -1.0
        trend_stability = float(slope_sign * (corr ** 2))

    rel_sector_20d = (ret_20d - sector_momentum_20d / 100.0) if pd.notna(ret_20d) else np.nan

    # B. Valuation (lower multiples = higher value; invert PE/PB/PS/EV_EBITDA to earnings/book yield)
    pe = fundamentals.get("pe_ttm") or quote.get("pe_ttm")
    pb = fundamentals.get("pb") or quote.get("pb")
    ps = fundamentals.get("ps")
    ev_ebitda = fundamentals.get("ev_ebitda")
    fcf_yield = fundamentals.get("fcf_yield")

    ep_yield = (1.0 / float(pe)) if (pe is not None and float(pe) > 0) else np.nan
    bp_yield = (1.0 / float(pb)) if (pb is not None and float(pb) > 0) else np.nan
    sp_yield = (1.0 / float(ps)) if (ps is not None and float(ps) > 0) else np.nan
    ebitda_yield = (1.0 / float(ev_ebitda)) if (ev_ebitda is not None and float(ev_ebitda) > 0) else np.nan
    rel_pe_sector = (float(sector_pe_median) / float(pe) - 1.0) if (sector_pe_median and pe and float(pe) > 0) else np.nan
    # Historical price-range valuation percentile proxy (lower price vs 252d range if earnings stable)
    hist_val_pos = float(1.0 - (last - close.tail(252).min()) / max(1e-6, close.tail(252).max() - close.tail(252).min()))

    # C. Quality
    roe = fundamentals.get("roe")
    roa = fundamentals.get("roa")
    gross_margin = fundamentals.get("gross_margin")
    net_margin = fundamentals.get("net_margin")
    debt_to_asset = fundamentals.get("debt_to_asset")
    ocf_ratio = fundamentals.get("operating_cashflow_ratio")
    neg_debt = (-float(debt_to_asset)) if debt_to_asset is not None else np.nan

    # D. Growth
    rev_growth = fundamentals.get("revenue_growth")
    np_growth = fundamentals.get("net_profit_growth")
    eps_growth = fundamentals.get("eps_growth")
    cf_growth = fundamentals.get("cashflow_growth")

    # E. Volatility (lower risk = higher defensive/low-vol score, so negate raw risk for scoring)
    hist_vol_60 = float(ret.tail(60).std() * np.sqrt(trading_days)) if len(ret) >= 20 else np.nan
    downside = ret.tail(60)[ret.tail(60) < 0]
    downside_vol = float(downside.std() * np.sqrt(trading_days)) if len(downside) >= 5 else hist_vol_60
    atr_pct = float(compute_atr(work, 14).iloc[-1] / last) if last > 0 else np.nan
    roll_max = close.tail(252).cummax()
    max_dd_252 = float(((close.tail(252) / roll_max) - 1.0).min())  # negative number, closer to 0 is better

    # F. Volume-Price & Liquidity
    vol_ma20 = float(vol.tail(20).mean()) if n >= 20 else float(vol.mean() or 1.0)
    rel_vol_5d = float(vol.tail(5).mean() / vol_ma20) if vol_ma20 > 0 else 1.0
    avg_amount_20d = float(amt.tail(20).mean()) if n >= 20 else float(amt.mean() or 0.0)
    log_amount_20d = float(np.log1p(max(0.0, avg_amount_20d)))
    turnover = quote.get("turnover_rate")
    breakout_strength = float((last - close.tail(60).min()) / max(1e-6, close.tail(60).max() - close.tail(60).min()))
    # Money flow proxy: signed volume-weighted return over 10d
    mf_10d = float((np.sign(close.diff().tail(10)) * amt.tail(10)).sum() / max(1.0, amt.tail(10).sum()))
    liq_change = float(amt.tail(5).mean() / max(1.0, amt.tail(20).mean()) - 1.0) if n >= 20 else 0.0

    # G. Sector Factor
    sec_mom = float(sector_momentum_20d)

    # H. Event & AI Text Factor
    news_info = _score_news_sentiment(fundamentals.get("news") or quote.get("news") or [])

    mcap = fundamentals.get("total_market_cap") or quote.get("total_market_cap") or (avg_amount_20d * 35.0)
    log_mcap = float(np.log1p(max(1.0, float(mcap))))

    return {
        "meta": {
            "sector": fundamentals.get("sector") or quote.get("sector") or "综合",
            "log_mcap": log_mcap,
            "avg_amount_20d": avg_amount_20d,
            "news_evidence": news_info["evidence"],
            "news_label": news_info["label"],
        },
        "raw": {
            # A. Momentum
            "ret_20d": ret_20d,
            "ret_60d": ret_60d,
            "ret_120d": ret_120d,
            "mom_12_1": mom_12_1,
            "rel_idx_60d": rel_idx_60d,
            "rel_sector_20d": rel_sector_20d,
            "resid_mom_60d": resid_mom_60d,
            "trend_stability": trend_stability,
            # B. Valuation
            "ep_yield": ep_yield,
            "bp_yield": bp_yield,
            "sp_yield": sp_yield,
            "ebitda_yield": ebitda_yield,
            "fcf_yield": float(fcf_yield) if fcf_yield is not None else np.nan,
            "rel_pe_sector": rel_pe_sector,
            "hist_val_pos": hist_val_pos,
            # C. Quality
            "roe": float(roe) if roe is not None else np.nan,
            "roa": float(roa) if roa is not None else np.nan,
            "gross_margin": float(gross_margin) if gross_margin is not None else np.nan,
            "net_margin": float(net_margin) if net_margin is not None else np.nan,
            "neg_debt_ratio": neg_debt,
            "ocf_ratio": float(ocf_ratio) if ocf_ratio is not None else np.nan,
            # D. Growth
            "rev_growth": float(rev_growth) if rev_growth is not None else np.nan,
            "np_growth": float(np_growth) if np_growth is not None else np.nan,
            "eps_growth": float(eps_growth) if eps_growth is not None else np.nan,
            "cf_growth": float(cf_growth) if cf_growth is not None else np.nan,
            # E. Volatility (higher = lower risk)
            "neg_hist_vol": -hist_vol_60 if pd.notna(hist_vol_60) else np.nan,
            "neg_downside_vol": -downside_vol if pd.notna(downside_vol) else np.nan,
            "neg_atr_pct": -atr_pct if pd.notna(atr_pct) else np.nan,
            "max_dd_252": max_dd_252,
            "neg_idio_vol": -idio_vol if pd.notna(idio_vol) else np.nan,
            "beta_120": beta_120,
            # F. Volume-Price & Liquidity
            "rel_vol_5d": rel_vol_5d,
            "log_amount_20d": log_amount_20d,
            "turnover": float(turnover) if turnover is not None else np.nan,
            "breakout_strength": breakout_strength,
            "money_flow_10d": mf_10d,
            "liq_change": liq_change,
            # G. Sector
            "sector_momentum": sec_mom,
            # H. Event/Text
            "event_sentiment": news_info["score"],
        },
        "display_raw": {
            "pe_ttm": round(float(pe), 2) if pe is not None else None,
            "pb": round(float(pb), 2) if pb is not None else None,
            "ps": round(float(ps), 2) if ps is not None else None,
            "ev_ebitda": round(float(ev_ebitda), 2) if ev_ebitda is not None else None,
            "fcf_yield_pct": round(float(fcf_yield), 2) if fcf_yield is not None else None,
            "roe_pct": round(float(roe), 2) if roe is not None else None,
            "roa_pct": round(float(roa), 2) if roa is not None else None,
            "gross_margin_pct": round(float(gross_margin), 2) if gross_margin is not None else None,
            "net_margin_pct": round(float(net_margin), 2) if net_margin is not None else None,
            "debt_to_asset_pct": round(float(debt_to_asset), 2) if debt_to_asset is not None else None,
            "revenue_growth_pct": round(float(rev_growth), 2) if rev_growth is not None else None,
            "net_profit_growth_pct": round(float(np_growth), 2) if np_growth is not None else None,
            "hist_vol_60d_pct": round(hist_vol_60 * 100.0, 2) if pd.notna(hist_vol_60) else None,
            "downside_vol_60d_pct": round(downside_vol * 100.0, 2) if pd.notna(downside_vol) else None,
            "max_dd_252d_pct": round(max_dd_252 * 100.0, 2),
            "idio_vol_pct": round(idio_vol * 100.0, 2) if pd.notna(idio_vol) else None,
            "resid_mom_60d_pct": round(resid_mom_60d * 100.0, 2) if pd.notna(resid_mom_60d) else None,
            "ret_20d_pct": round(ret_20d * 100.0, 2) if pd.notna(ret_20d) else None,
            "ret_60d_pct": round(ret_60d * 100.0, 2) if pd.notna(ret_60d) else None,
            "ret_120d_pct": round(ret_120d * 100.0, 2) if pd.notna(ret_120d) else None,
            "mom_12_1_pct": round(mom_12_1 * 100.0, 2) if pd.notna(mom_12_1) else None,
            "avg_amount_20d": round(avg_amount_20d, 2),
            "turnover_pct": round(float(turnover), 2) if turnover is not None else None,
        },
    }


FACTOR_CATEGORIES: Dict[str, Dict[str, Any]] = {
    "momentum": {
        "name": "动量因子",
        "name_en": "Momentum",
        "cols": ["ret_20d", "ret_60d", "ret_120d", "mom_12_1", "rel_idx_60d", "rel_sector_20d", "resid_mom_60d", "trend_stability"],
        "base_weight": 0.22,
    },
    "valuation": {
        "name": "估值因子",
        "name_en": "Valuation",
        "cols": ["ep_yield", "bp_yield", "sp_yield", "ebitda_yield", "fcf_yield", "rel_pe_sector", "hist_val_pos"],
        "base_weight": 0.16,
    },
    "quality": {
        "name": "质量因子",
        "name_en": "Quality",
        "cols": ["roe", "roa", "gross_margin", "net_margin", "neg_debt_ratio", "ocf_ratio"],
        "base_weight": 0.20,
    },
    "growth": {
        "name": "成长因子",
        "name_en": "Growth",
        "cols": ["rev_growth", "np_growth", "eps_growth", "cf_growth"],
        "base_weight": 0.14,
    },
    "volatility": {
        "name": "低波风控因子",
        "name_en": "Low Volatility",
        "cols": ["neg_hist_vol", "neg_downside_vol", "neg_atr_pct", "max_dd_252", "neg_idio_vol"],
        "base_weight": 0.12,
    },
    "liquidity": {
        "name": "量价与流动性",
        "name_en": "Volume & Liquidity",
        "cols": ["rel_vol_5d", "log_amount_20d", "breakout_strength", "money_flow_10d", "liq_change"],
        "base_weight": 0.08,
    },
    "sector": {
        "name": "行业景气因子",
        "name_en": "Sector Strength",
        "cols": ["sector_momentum"],
        "base_weight": 0.05,
    },
    "event": {
        "name": "事件与文本情绪",
        "name_en": "Event & AI Text",
        "cols": ["event_sentiment"],
        "base_weight": 0.03,
    },
}


def _mad_winsorize(series: pd.Series, n_mad: float = 3.5) -> pd.Series:
    valid = series.dropna()
    if len(valid) < 4:
        return series
    med = float(valid.median())
    mad = float(np.median(np.abs(valid - med)))
    if mad < 1e-10:
        return series
    lo = med - n_mad * 1.4826 * mad
    hi = med + n_mad * 1.4826 * mad
    return series.clip(lower=lo, upper=hi)


def _neutralize_series(series: pd.Series, sectors: pd.Series, log_mcap: pd.Series) -> pd.Series:
    """Industry demeaning + log-size OLS neutralization when cross-section is large enough."""
    s = series.copy()
    valid_idx = s.dropna().index
    if len(valid_idx) < 6:
        return s
    # Industry demean where industry has >= 2 stocks
    sec_counts = sectors.loc[valid_idx].value_counts()
    for sec, cnt in sec_counts.items():
        if cnt >= 2:
            mask = (sectors == sec) & s.notna()
            s.loc[mask] = s.loc[mask] - s.loc[mask].mean()
    # Size neutralization via OLS
    sub = pd.DataFrame({"y": s, "size": log_mcap}).dropna()
    if len(sub) >= 8 and sub["size"].std() > 1e-8:
        X = sm.add_constant(sub["size"].values)
        resid = sm.OLS(sub["y"].values, X).fit().resid
        s.loc[sub.index] = resid
    return s


def _collinearity_weighted_composite(df_z: pd.DataFrame) -> Tuple[pd.Series, List[str]]:
    """Combine sub-factors using inverse-correlation weights to avoid double-counting correlated signals."""
    valid_cols = [c for c in df_z.columns if df_z[c].notna().sum() >= 3 and df_z[c].std() > 1e-8]
    if not valid_cols:
        return pd.Series(0.0, index=df_z.index), []
    if len(valid_cols) == 1:
        return df_z[valid_cols[0]].fillna(0.0), valid_cols
    sub = df_z[valid_cols].fillna(0.0)
    corr = sub.corr().abs().fillna(0.0)
    # Weight each sub-factor inversely proportional to its average absolute correlation with siblings
    inv_redundancy = 1.0 / corr.sum(axis=1).clip(lower=1.0)
    weights = inv_redundancy / inv_redundancy.sum()
    return (sub * weights).sum(axis=1), valid_cols


def score_cross_section(
    universe_factors: Dict[str, Dict[str, Any]],
    regime_tilts: Optional[Dict[str, float]] = None,
    strategy_weights: Optional[Dict[str, float]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Cross-sectionally winsorize, standardize, neutralize, de-duplicate, and score 0-100."""
    symbols = list(universe_factors.keys())
    if not symbols:
        return {}

    raw_df = pd.DataFrame({sym: universe_factors[sym]["raw"] for sym in symbols}).T
    sectors = pd.Series({sym: universe_factors[sym]["meta"]["sector"] for sym in symbols})
    log_mcap = pd.Series({sym: universe_factors[sym]["meta"]["log_mcap"] for sym in symbols}, dtype=float)

    # Winsorize + Neutralize + Z-score every raw factor column
    z_df = pd.DataFrame(index=raw_df.index, columns=raw_df.columns, dtype=float)
    for col in raw_df.columns:
        s = pd.to_numeric(raw_df[col], errors="coerce")
        if s.notna().sum() < 2:
            z_df[col] = 0.0
            continue
        s = _mad_winsorize(s)
        if col not in ("sector_momentum", "event_sentiment"):
            s = _neutralize_series(s, sectors, log_mcap)
        std = float(s.std(ddof=0))
        if std > 1e-9:
            z_df[col] = ((s - float(s.mean())) / std).clip(-3.0, 3.0)
        else:
            z_df[col] = 0.0

    # Category scores (0-100 percentile via empirical rank + smooth normal CDF blend for small universes)
    cat_z: Dict[str, pd.Series] = {}
    cat_pct: Dict[str, pd.Series] = {}
    cat_used_cols: Dict[str, List[str]] = {}
    for cat_key, cfg in FACTOR_CATEGORIES.items():
        cols = [c for c in cfg["cols"] if c in z_df.columns]
        comp_z, used = _collinearity_weighted_composite(z_df[cols])
        cat_z[cat_key] = comp_z
        cat_used_cols[cat_key] = used
        # Empirical percentile rank (0-100), blended with logistic z-score for smoothness when N < 30
        rank_pct = comp_z.rank(pct=True) * 100.0
        smooth_pct = 100.0 / (1.0 + np.exp(-1.15 * comp_z))
        cat_pct[cat_key] = (0.65 * rank_pct + 0.35 * smooth_pct).clip(1.0, 99.0)

    # Combine categories using base weights * regime tilts * strategy override
    weights: Dict[str, float] = {}
    for cat_key, cfg in FACTOR_CATEGORIES.items():
        w = float(strategy_weights[cat_key]) if (strategy_weights and cat_key in strategy_weights) else float(cfg["base_weight"])
        if regime_tilts and cat_key in regime_tilts:
            w *= float(regime_tilts[cat_key])
        weights[cat_key] = w
    total_w = sum(weights.values()) or 1.0
    weights = {k: v / total_w for k, v in weights.items()}

    composite_z = sum(cat_z[k] * weights[k] for k in weights)
    comp_rank_pct = composite_z.rank(pct=True) * 100.0
    comp_smooth_pct = 100.0 / (1.0 + np.exp(-1.25 * composite_z))
    composite_score = (0.65 * comp_rank_pct + 0.35 * comp_smooth_pct).clip(1.0, 99.0)

    # Industry rank for each stock
    sector_ranks: Dict[str, str] = {}
    for sec in sectors.unique():
        members = [sym for sym in symbols if sectors[sym] == sec]
        members_sorted = sorted(members, key=lambda x: float(composite_score[x]), reverse=True)
        for idx, sym in enumerate(members_sorted, 1):
            sector_ranks[sym] = f"{idx}/{len(members_sorted)}"

    results: Dict[str, Dict[str, Any]] = {}
    for sym in symbols:
        raw_vals = universe_factors[sym]["raw"]
        available = sum(1 for v in raw_vals.values() if v is not None and pd.notna(v))
        coverage_pct = round(available / max(1, len(raw_vals)) * 100.0, 1)
        cat_breakdown = {}
        for cat_key, cfg in FACTOR_CATEGORIES.items():
            sc = round(float(cat_pct[cat_key][sym]), 1)
            cat_breakdown[cat_key] = {
                "name": cfg["name"],
                "name_en": cfg["name_en"],
                "score": sc,
                "z_score": round(float(cat_z[cat_key][sym]), 2),
                "weight_pct": round(weights[cat_key] * 100.0, 1),
                "active_subfactors": len(cat_used_cols[cat_key]),
                "direction": "偏强" if sc >= 65 else ("偏弱" if sc <= 35 else "中性"),
            }
        results[sym] = {
            "composite_score": round(float(composite_score[sym]), 1),
            "composite_z": round(float(composite_z[sym]), 2),
            "sector_rank": sector_ranks.get(sym, "1/1"),
            "data_coverage_pct": coverage_pct,
            "score_disclaimer": "0-100分为截面相对分位评分（已做去极值、行业/市值中性化与共线性降权），不代表股票上涨概率。",
            "categories": cat_breakdown,
            "display_raw": universe_factors[sym]["display_raw"],
            "news_label": universe_factors[sym]["meta"]["news_label"],
            "news_evidence": universe_factors[sym]["meta"]["news_evidence"],
        }
    return results


def score_single_stock_standalone(
    raw_factor_bundle: Dict[str, Any],
    regime_tilts: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Fallback single-stock historical/rule-anchored 0-100 score when cross-sectional peer cache is cold."""
    raw = raw_factor_bundle["raw"]

    def _clip_score(val: Any, lo: float, hi: float, default: float = 50.0) -> float:
        if val is None or pd.isna(val):
            return default
        return float(np.clip((float(val) - lo) / max(1e-6, hi - lo) * 100.0, 5.0, 95.0))

    mom_s = float(np.mean([
        _clip_score(raw.get("ret_20d"), -0.15, 0.18),
        _clip_score(raw.get("ret_60d"), -0.25, 0.35),
        _clip_score(raw.get("resid_mom_60d"), -0.20, 0.25),
        _clip_score(raw.get("trend_stability"), -0.8, 0.8),
    ]))
    val_s = float(np.mean([
        _clip_score(raw.get("ep_yield"), 0.01, 0.10),
        _clip_score(raw.get("bp_yield"), 0.08, 0.80),
        _clip_score(raw.get("hist_val_pos"), 0.0, 1.0),
    ]))
    qual_s = float(np.mean([
        _clip_score(raw.get("roe"), 0.0, 28.0),
        _clip_score(raw.get("gross_margin"), 10.0, 65.0),
        _clip_score(raw.get("net_margin"), 0.0, 30.0),
        _clip_score(raw.get("neg_debt_ratio"), -80.0, -15.0),
    ]))
    grow_s = float(np.mean([
        _clip_score(raw.get("rev_growth"), -15.0, 40.0),
        _clip_score(raw.get("np_growth"), -25.0, 50.0),
    ]))
    vol_s = float(np.mean([
        _clip_score(raw.get("neg_hist_vol"), -0.60, -0.15),
        _clip_score(raw.get("max_dd_252"), -0.45, -0.08),
        _clip_score(raw.get("neg_idio_vol"), -0.50, -0.12),
    ]))
    liq_s = float(np.mean([
        _clip_score(raw.get("breakout_strength"), 0.0, 1.0),
        _clip_score(raw.get("money_flow_10d"), -0.5, 0.5),
        _clip_score(raw.get("rel_vol_5d"), 0.5, 2.0),
    ]))
    sec_s = _clip_score(raw.get("sector_momentum"), -8.0, 10.0)
    evt_s = _clip_score(raw.get("event_sentiment"), -0.8, 0.8)

    scores_map = {
        "momentum": mom_s, "valuation": val_s, "quality": qual_s, "growth": grow_s,
        "volatility": vol_s, "liquidity": liq_s, "sector": sec_s, "event": evt_s,
    }
    weights = {}
    for k, cfg in FACTOR_CATEGORIES.items():
        w = float(cfg["base_weight"])
        if regime_tilts and k in regime_tilts:
            w *= float(regime_tilts[k])
        weights[k] = w
    tw = sum(weights.values()) or 1.0
    weights = {k: v / tw for k, v in weights.items()}
    comp = sum(scores_map[k] * weights[k] for k in weights)
    available = sum(1 for v in raw.values() if v is not None and pd.notna(v))

    cat_breakdown = {
        k: {
            "name": cfg["name"],
            "name_en": cfg["name_en"],
            "score": round(scores_map[k], 1),
            "z_score": round((scores_map[k] - 50.0) / 18.0, 2),
            "weight_pct": round(weights[k] * 100.0, 1),
            "active_subfactors": len(cfg["cols"]),
            "direction": "偏强" if scores_map[k] >= 65 else ("偏弱" if scores_map[k] <= 35 else "中性"),
        }
        for k, cfg in FACTOR_CATEGORIES.items()
    }
    return {
        "composite_score": round(comp, 1),
        "composite_z": round((comp - 50.0) / 18.0, 2),
        "sector_rank": "单股基准评估",
        "data_coverage_pct": round(available / max(1, len(raw)) * 100.0, 1),
        "score_disclaimer": "0-100分为多因子综合分位评分，不代表股票上涨概率。",
        "categories": cat_breakdown,
        "display_raw": raw_factor_bundle["display_raw"],
        "news_label": raw_factor_bundle["meta"]["news_label"],
        "news_evidence": raw_factor_bundle["meta"]["news_evidence"],
    }
