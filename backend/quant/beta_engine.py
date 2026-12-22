"""Section 12: Core OLS Beta Engine (60d / 120d / 252d rolling windows via statsmodels).

Computes synchronized-return Beta, 95% confidence interval, correlation, R², residual vol,
Beta drift trend, OOS hedge effectiveness, and portfolio-level NAV Beta & nominal Beta exposure.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
import statsmodels.api as sm

from backend.config import CN_BENCHMARKS, US_BENCHMARKS, US_SECTOR_ETFS
from backend.data_hub.hub import data_hub


def _ols_window_stats(merged: pd.DataFrame, window: int, trading_days: int) -> Optional[Dict[str, Any]]:
    sub = merged.tail(window + 1).copy()
    sub["sr"] = sub["s"].pct_change()
    sub["br"] = sub["b"].pct_change()
    sub = sub.dropna()
    n = len(sub)
    if n < 20 or sub["br"].var(ddof=1) < 1e-12:
        return None
    X = sm.add_constant(sub["br"].values)
    model = sm.OLS(sub["sr"].values, X).fit()
    beta = float(model.params[1])
    alpha_daily = float(model.params[0])
    ci = model.conf_int(alpha=0.05)
    ci_low, ci_high = float(ci[1, 0]), float(ci[1, 1])
    r2 = float(model.rsquared)
    corr = float(np.corrcoef(sub["sr"].values, sub["br"].values)[0, 1])
    resid_vol = float(np.std(model.resid, ddof=1) * np.sqrt(trading_days))
    total_vol = float(np.std(sub["sr"].values, ddof=1) * np.sqrt(trading_days))
    vol_reduction_pct = float((1.0 - resid_vol / max(1e-8, total_vol)) * 100.0)
    return {
        "window": window,
        "beta": round(beta, 4),
        "ci_95": [round(ci_low, 4), round(ci_high, 4)],
        "ci_width": round(ci_high - ci_low, 4),
        "alpha_annual_pct": round(alpha_daily * trading_days * 100.0, 2),
        "correlation": round(corr, 4),
        "r_squared": round(r2, 4),
        "sample_size": n,
        "total_vol_pct": round(total_vol * 100.0, 2),
        "residual_vol_pct": round(resid_vol * 100.0, 2),
        "vol_reduction_pct": round(vol_reduction_pct, 2),
        "p_value": round(float(model.pvalues[1]), 6),
    }


def _oos_hedge_effectiveness(merged: pd.DataFrame, trading_days: int) -> Dict[str, Any]:
    """Evaluate true out-of-sample variance reduction: estimate Beta on first 60% of sample, apply to last 40%."""
    sub = merged.tail(255).copy()
    sub["sr"] = sub["s"].pct_change()
    sub["br"] = sub["b"].pct_change()
    sub = sub.dropna()
    if len(sub) < 60:
        return {"oos_var_reduction_pct": None, "oos_vol_reduction_pct": None, "oos_samples": 0}
    split = int(len(sub) * 0.6)
    train = sub.iloc[:split]
    test = sub.iloc[split:]
    if train["br"].var(ddof=1) < 1e-12 or test["sr"].var(ddof=1) < 1e-12:
        return {"oos_var_reduction_pct": None, "oos_vol_reduction_pct": None, "oos_samples": len(test)}
    beta_train = float(np.cov(train["sr"], train["br"], ddof=1)[0, 1] / train["br"].var(ddof=1))
    hedged_test = test["sr"] - beta_train * test["br"]
    var_unhedged = float(test["sr"].var(ddof=1))
    var_hedged = float(hedged_test.var(ddof=1))
    var_red = (1.0 - var_hedged / max(1e-12, var_unhedged)) * 100.0
    vol_red = (1.0 - np.sqrt(var_hedged) / max(1e-12, np.sqrt(var_unhedged))) * 100.0
    return {
        "train_beta": round(beta_train, 4),
        "oos_var_reduction_pct": round(float(var_red), 2),
        "oos_vol_reduction_pct": round(float(vol_red), 2),
        "oos_samples": len(test),
        "oos_hedged_vol_pct": round(float(np.sqrt(var_hedged) * np.sqrt(trading_days) * 100.0), 2),
    }


def compute_stock_beta_matrix(
    symbol: str,
    market: str,
    stock_df: pd.DataFrame,
    sector: Optional[str] = None,
) -> Dict[str, Any]:
    """Calculate multi-window (60/120/252d) OLS Beta against all relevant benchmarks."""
    mkt = market.upper()
    trading_days = 242 if mkt == "CN" else 252

    benchmarks: List[Dict[str, str]] = []
    if mkt == "CN":
        for code, meta in CN_BENCHMARKS.items():
            benchmarks.append({"code": code, "name": meta["name"], "hedge_instrument": meta["future"], "is_index": "1"})
    else:
        for code, meta in US_BENCHMARKS.items():
            benchmarks.append({"code": code, "name": meta["name"], "hedge_instrument": code, "is_index": "0"})
        sec_etf = US_SECTOR_ETFS.get(sector or "", "")
        if sec_etf and sec_etf not in US_BENCHMARKS:
            benchmarks.append({"code": sec_etf, "name": f"{sector} Sector ETF", "hedge_instrument": sec_etf, "is_index": "0"})

    matrix: Dict[str, Any] = {}
    rolling_series_primary: List[Dict[str, Any]] = []

    for bm in benchmarks:
        try:
            bdf, _ = data_hub.get_ohlcv(
                bm["code"],
                market_hint=mkt,
                is_index=(bm["is_index"] == "1"),
                days=320,
                force_refresh=False,
            )
            merged = pd.merge(
                stock_df[["trade_date", "close"]].rename(columns={"close": "s"}),
                bdf[["trade_date", "close"]].rename(columns={"close": "b"}),
                on="trade_date",
                how="inner",
            ).sort_values("trade_date")

            w60 = _ols_window_stats(merged, 60, trading_days)
            w120 = _ols_window_stats(merged, 120, trading_days)
            w252 = _ols_window_stats(merged, 252, trading_days)
            oos = _oos_hedge_effectiveness(merged, trading_days)

            b60 = w60["beta"] if w60 else None
            b120 = w120["beta"] if w120 else (b60 or 1.0)
            b252 = w252["beta"] if w252 else b120

            # Beta drift & divergence
            drift = "稳定"
            if b60 is not None and b252 is not None:
                diff = b60 - b252
                if diff > 0.22:
                    drift = "Beta显著上升（近60日弹性扩大）"
                elif diff < -0.22:
                    drift = "Beta显著下降（近60日相关性或弹性减弱）"

            window_spread = round(abs((b60 or b120) - (b252 or b120)), 3)

            # Composite hedge suitability score (OOS variance reduction + R² + stability, NOT correlation alone)
            oos_vr = oos.get("oos_var_reduction_pct") or 0.0
            r2_120 = (w120["r_squared"] if w120 else (w60["r_squared"] if w60 else 0.0))
            stability_pen = min(20.0, window_spread * 25.0)
            suitability = max(0.0, 0.55 * max(0.0, oos_vr) + 0.45 * (r2_120 * 100.0) - stability_pen)

            matrix[bm["code"]] = {
                "benchmark_code": bm["code"],
                "benchmark_name": bm["name"],
                "hedge_instrument": bm["hedge_instrument"],
                "recommended_beta": round(float(b120), 4),
                "windows": {"60d": w60, "120d": w120, "252d": w252},
                "oos_hedge_test": oos,
                "beta_drift": drift,
                "window_divergence": window_spread,
                "hedge_suitability_score": round(suitability, 1),
            }
        except Exception:
            continue

    # Select best benchmark based on composite OOS hedge suitability (not raw correlation alone)
    best_code = None
    if matrix:
        best_code = max(matrix.keys(), key=lambda k: matrix[k]["hedge_suitability_score"])

        # Build 60d rolling Beta chart series for the best benchmark
        try:
            is_idx = (mkt == "CN")
            bdf, _ = data_hub.get_ohlcv(best_code, market_hint=mkt, is_index=is_idx, days=320, force_refresh=False)
            merged = pd.merge(
                stock_df[["trade_date", "close"]].rename(columns={"close": "s"}),
                bdf[["trade_date", "close"]].rename(columns={"close": "b"}),
                on="trade_date",
                how="inner",
            ).sort_values("trade_date")
            merged["sr"] = merged["s"].pct_change()
            merged["br"] = merged["b"].pct_change()
            merged = merged.dropna().reset_index(drop=True)
            cov = merged["sr"].rolling(60).cov(merged["br"])
            var = merged["br"].rolling(60).var()
            rb = (cov / var.replace(0, np.nan)).dropna()
            for idx in rb.tail(120).index:
                rolling_series_primary.append({
                    "date": pd.to_datetime(merged.loc[idx, "trade_date"]).strftime("%Y-%m-%d"),
                    "beta_60d": round(float(rb.loc[idx]), 3),
                })
        except Exception:
            pass

    return {
        "symbol": symbol,
        "market": mkt,
        "primary_benchmark": best_code,
        "primary_beta": matrix[best_code]["recommended_beta"] if best_code else 1.0,
        "benchmarks": matrix,
        "rolling_beta_60d": rolling_series_primary,
        "methodology_note": "采用同步交易日收益率 OLS 回归（statsmodels），综合样本外方差缩减、R²与跨窗口稳定性选择基准，而非单纯依据最高相关性。",
    }


def compute_portfolio_beta_impact(
    nav: float,
    existing_positions: List[Dict[str, Any]],
    new_position: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute portfolio NAV Beta & nominal currency Beta exposure before and after adding a trade.

    Each position dict expects:
      symbol, market_value (signed: positive for long, negative for short), beta
    """
    nav = max(1.0, float(nav))

    def _agg(positions: List[Dict[str, Any]]) -> Dict[str, float]:
        gross_long = sum(max(0.0, float(p["market_value"])) for p in positions)
        gross_short = sum(abs(min(0.0, float(p["market_value"]))) for p in positions)
        net_mv = sum(float(p["market_value"]) for p in positions)
        nominal_beta_exp = sum(float(p["market_value"]) * float(p.get("beta", 1.0)) for p in positions)
        return {
            "gross_long": round(gross_long, 2),
            "gross_short": round(gross_short, 2),
            "gross_exposure": round(gross_long + gross_short, 2),
            "net_exposure": round(net_mv, 2),
            "nominal_beta_exposure": round(nominal_beta_exp, 2),
            "portfolio_nav_beta": round(nominal_beta_exp / nav, 4),
            "gross_leverage": round((gross_long + gross_short) / nav, 3),
        }

    before = _agg(existing_positions)
    combined = list(existing_positions) + ([new_position] if new_position else [])
    after = _agg(combined)

    return {
        "nav": round(nav, 2),
        "before": before,
        "after": after,
        "delta_nominal_beta_exposure": round(after["nominal_beta_exposure"] - before["nominal_beta_exposure"], 2),
        "delta_nav_beta": round(after["portfolio_nav_beta"] - before["portfolio_nav_beta"], 4),
    }
