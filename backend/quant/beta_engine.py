"""P0-01: Unified Market Benchmark OLS Beta Engine (60d / 120d / 252d via statsmodels).

CRITICAL INVARIANT:
Every stock leg, existing position, and hedge instrument in a trade plan or stress test
MUST have its Beta measured against the EXACT SAME unified market benchmark over the
same window and synchronized date range. Mixing Betas from different benchmarks is forbidden.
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
    start_dt = pd.to_datetime(sub["trade_date"].iloc[0]).strftime("%Y-%m-%d")
    end_dt = pd.to_datetime(sub["trade_date"].iloc[-1]).strftime("%Y-%m-%d")
    return {
        "window": window,
        "beta": round(beta, 4),
        "ci_95": [round(ci_low, 4), round(ci_high, 4)],
        "ci_width": round(ci_high - ci_low, 4),
        "alpha_annual_pct": round(alpha_daily * trading_days * 100.0, 2),
        "correlation": round(corr, 4),
        "r_squared": round(r2, 4),
        "sample_size": n,
        "date_range": f"{start_dt} ~ {end_dt}",
        "total_vol_pct": round(total_vol * 100.0, 2),
        "residual_vol_pct": round(resid_vol * 100.0, 2),
        "vol_reduction_pct": round(vol_reduction_pct, 2),
        "p_value": round(float(model.pvalues[1]), 6),
    }


def _oos_hedge_effectiveness(merged: pd.DataFrame, trading_days: int) -> Dict[str, Any]:
    """Evaluate out-of-sample variance reduction: estimate Beta on first 60%, test on last 40%."""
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


def compute_asset_beta_to_benchmark(
    asset_df: pd.DataFrame,
    benchmark_df: pd.DataFrame,
    window: int = 120,
    trading_days: int = 252,
    same_asset: bool = False,
) -> Dict[str, Any]:
    """Compute exact OLS Beta of an asset against a chosen unified benchmark over a specific window."""
    if same_asset:
        tail = benchmark_df.tail(window + 1)
        start_dt = pd.to_datetime(tail["trade_date"].iloc[0]).strftime("%Y-%m-%d")
        end_dt = pd.to_datetime(tail["trade_date"].iloc[-1]).strftime("%Y-%m-%d")
        return {
            "window": window,
            "beta": 1.0,
            "ci_95": [1.0, 1.0],
            "r_squared": 1.0,
            "correlation": 1.0,
            "sample_size": max(0, len(tail) - 1),
            "date_range": f"{start_dt} ~ {end_dt}",
            "residual_vol_pct": 0.0,
        }
    merged = pd.merge(
        asset_df[["trade_date", "close"]].rename(columns={"close": "s"}),
        benchmark_df[["trade_date", "close"]].rename(columns={"close": "b"}),
        on="trade_date",
        how="inner",
    ).sort_values("trade_date")
    stats = _ols_window_stats(merged, window, trading_days)
    if stats is None and window > 60:
        stats = _ols_window_stats(merged, 60, trading_days)
    return stats or {
        "window": window,
        "beta": None,
        "ci_95": None,
        "r_squared": None,
        "correlation": None,
        "sample_size": len(merged),
        "date_range": None,
        "residual_vol_pct": None,
    }


def compute_stock_beta_matrix(
    symbol: str,
    market: str,
    stock_df: pd.DataFrame,
    sector: Optional[str] = None,
    unified_benchmark: Optional[str] = None,
    beta_window: int = 120,
    allow_cache_on_outage: bool = False,
) -> Dict[str, Any]:
    """Calculate multi-window (60/120/252d) OLS Beta against all relevant benchmarks,
    AND explicitly lock one `unified_benchmark` for consistent cross-leg hedging & stress testing.
    """
    mkt = market.upper()
    trading_days = 242 if mkt == "CN" else 252
    win = beta_window if beta_window in (60, 120, 252) else 120

    benchmarks: List[Dict[str, str]] = []
    if mkt == "CN":
        for code, meta in CN_BENCHMARKS.items():
            benchmarks.append({"code": code, "name": meta["name"], "hedge_instrument": meta["future"], "is_index": "1"})
        default_unified = "000300"
    else:
        for code, meta in US_BENCHMARKS.items():
            benchmarks.append({"code": code, "name": meta["name"], "hedge_instrument": code, "is_index": "0"})
        sec_etf = US_SECTOR_ETFS.get(sector or "", "")
        if sec_etf and sec_etf not in US_BENCHMARKS:
            benchmarks.append({"code": sec_etf, "name": f"{sector} Sector ETF", "hedge_instrument": sec_etf, "is_index": "0"})
        default_unified = "SPY"

    # Respect user-selected unified benchmark if provided & valid
    requested_ub = unified_benchmark.upper().strip() if unified_benchmark else default_unified
    if requested_ub not in [b["code"] for b in benchmarks]:
        if mkt == "US" and requested_ub:
            benchmarks.append({"code": requested_ub, "name": f"{requested_ub} (自定义基准)", "hedge_instrument": requested_ub, "is_index": "0"})
        else:
            requested_ub = default_unified

    matrix: Dict[str, Any] = {}
    bench_dfs: Dict[str, pd.DataFrame] = {}

    for bm in benchmarks:
        try:
            bdf, _ = data_hub.get_ohlcv(
                bm["code"],
                market_hint=mkt,
                is_index=(bm["is_index"] == "1"),
                days=320,
                force_refresh=False,
                allow_cache_on_outage=allow_cache_on_outage,
            )
            bench_dfs[bm["code"]] = bdf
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

            win_map = {60: w60, 120: w120, 252: w252}
            chosen_w = win_map.get(win) or w120 or w60 or w252
            if chosen_w is None:
                continue

            b60 = w60["beta"] if w60 else None
            b_sel = chosen_w["beta"]
            b252 = w252["beta"] if w252 else b_sel

            drift = "稳定"
            if b60 is not None and b252 is not None:
                diff = b60 - b252
                if diff > 0.22:
                    drift = "Beta显著上升（近60日弹性扩大）"
                elif diff < -0.22:
                    drift = "Beta显著下降（近60日相关性或弹性减弱）"

            window_spread = round(abs((b60 if b60 is not None else b_sel) - (b252 if b252 is not None else b_sel)), 3)
            oos_vr = oos.get("oos_var_reduction_pct") or 0.0
            r2_sel = chosen_w["r_squared"]
            stability_pen = min(20.0, window_spread * 25.0)
            suitability = max(0.0, 0.55 * max(0.0, oos_vr) + 0.45 * (r2_sel * 100.0) - stability_pen)

            matrix[bm["code"]] = {
                "benchmark_code": bm["code"],
                "benchmark_name": bm["name"],
                "hedge_instrument": bm["hedge_instrument"],
                "recommended_beta": round(float(b_sel), 4),
                "selected_window": win,
                "date_range": chosen_w["date_range"],
                "windows": {"60d": w60, "120d": w120, "252d": w252},
                "oos_hedge_test": oos,
                "beta_drift": drift,
                "window_divergence": window_spread,
                "hedge_suitability_score": round(suitability, 1),
            }
        except Exception:
            continue

    # Lock unified benchmark (default SPY for US, 000300 for CN, or user selection)
    if requested_ub in matrix:
        ub_code = requested_ub
    elif default_unified in matrix:
        ub_code = default_unified
    else:
        ub_code = next(iter(matrix.keys()), None)

    best_hedge_bm = max(matrix.keys(), key=lambda k: matrix[k]["hedge_suitability_score"]) if matrix else None

    # Compute EVERY benchmark's own Beta relative to the LOCKED unified_benchmark (same window!)
    benchmark_betas_to_unified: Dict[str, Dict[str, Any]] = {}
    if ub_code and ub_code in bench_dfs:
        ub_df = bench_dfs[ub_code]
        for code, bdf in bench_dfs.items():
            benchmark_betas_to_unified[code] = compute_asset_beta_to_benchmark(
                asset_df=bdf,
                benchmark_df=ub_df,
                window=win,
                trading_days=trading_days,
                same_asset=(code == ub_code),
            )

    # 60d rolling Beta chart series against the LOCKED unified_benchmark
    rolling_series_primary: List[Dict[str, Any]] = []
    if ub_code and ub_code in bench_dfs:
        try:
            merged = pd.merge(
                stock_df[["trade_date", "close"]].rename(columns={"close": "s"}),
                bench_dfs[ub_code][["trade_date", "close"]].rename(columns={"close": "b"}),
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

    ub_entry = matrix.get(ub_code, {})
    return {
        "symbol": symbol,
        "market": mkt,
        "unified_benchmark": ub_code,
        "unified_benchmark_name": ub_entry.get("benchmark_name", ub_code),
        "beta_window": win,
        "date_range": ub_entry.get("date_range"),
        "stock_beta_to_unified": ub_entry.get("recommended_beta"),
        # Back-compat aliases now strictly aligned to unified_benchmark (NEVER mixed!)
        "primary_benchmark": ub_code,
        "primary_beta": ub_entry.get("recommended_beta"),
        "best_hedge_fit_benchmark": best_hedge_bm,
        "benchmarks": matrix,
        "benchmark_betas_to_unified": benchmark_betas_to_unified,
        "rolling_beta_60d": rolling_series_primary,
        "available_unified_benchmarks": [
            {"code": k, "name": v["benchmark_name"]} for k, v in matrix.items()
        ],
        "methodology_note": (
            f"统一市场基准已锁定为 {ub_code} ({ub_entry.get('benchmark_name', ub_code)})，"
            f"回归窗口 {win} 个交易日（{ub_entry.get('date_range', '--')}）。"
            "股票与全部备选对冲工具均在同一基准下重新回归计算Beta，严禁跨基准混算。"
        ),
    }


def compute_portfolio_beta_impact(
    nav: float,
    existing_positions: List[Dict[str, Any]],
    new_position: Optional[Dict[str, Any]] = None,
    unified_benchmark: str = "SPY",
) -> Dict[str, Any]:
    """Compute portfolio NAV Beta & nominal currency Beta exposure under ONE unified benchmark.

    Each position dict expects:
      symbol, market_value (signed: +long / -short), beta (measured vs unified_benchmark!)
    """
    nav = max(1.0, float(nav))

    def _agg(positions: List[Dict[str, Any]]) -> Dict[str, float]:
        gross_long = sum(max(0.0, float(p["market_value"])) for p in positions)
        gross_short = sum(abs(min(0.0, float(p["market_value"]))) for p in positions)
        net_mv = sum(float(p["market_value"]) for p in positions)
        long_nom_beta = sum(max(0.0, float(p["market_value"])) * float(p.get("beta", 1.0)) for p in positions)
        short_nom_beta = sum(abs(min(0.0, float(p["market_value"]))) * float(p.get("beta", 1.0)) for p in positions)
        net_nom_beta = long_nom_beta - short_nom_beta
        return {
            "gross_long": round(gross_long, 2),
            "gross_short": round(gross_short, 2),
            "gross_exposure": round(gross_long + gross_short, 2),
            "net_exposure": round(net_mv, 2),
            "long_nominal_beta_exposure": round(long_nom_beta, 2),
            "short_nominal_beta_exposure": round(short_nom_beta, 2),
            "nominal_beta_exposure": round(net_nom_beta, 2),
            "portfolio_nav_beta": round(net_nom_beta / nav, 4),
            "gross_leverage": round((gross_long + gross_short) / nav, 3),
        }

    before = _agg(existing_positions)
    combined = list(existing_positions) + ([new_position] if new_position else [])
    after = _agg(combined)

    return {
        "unified_benchmark": unified_benchmark,
        "nav": round(nav, 2),
        "before": before,
        "after": after,
        "delta_nominal_beta_exposure": round(after["nominal_beta_exposure"] - before["nominal_beta_exposure"], 2),
        "delta_nav_beta": round(after["portfolio_nav_beta"] - before["portfolio_nav_beta"], 4),
    }
