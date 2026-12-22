"""Section 08: 5d / 20d / 60d Excess Return & Volatility Forecast Engine.

Stage 1: Transparent Linear / Ridge model
Stage 2: LightGBM Regressor
Stage 3: Purged Walk-Forward Out-of-Sample (OOS) validation & strict calibration gate.
Never fabricates fake probability or target price if OOS calibration fails.
"""

from __future__ import annotations

from typing import Any, Dict, List

import lightgbm as lgb
import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from sklearn.linear_model import Ridge


def _build_time_features(stock_df: pd.DataFrame, bench_df: pd.DataFrame) -> pd.DataFrame:
    merged = pd.merge(
        stock_df[["trade_date", "close", "volume", "high", "low"]].rename(columns={"close": "s_close", "volume": "s_vol"}),
        bench_df[["trade_date", "close"]].rename(columns={"close": "b_close"}),
        on="trade_date",
        how="inner",
    ).sort_values("trade_date").reset_index(drop=True)

    sc = merged["s_close"].astype(float)
    bc = merged["b_close"].astype(float)
    sv = merged["s_vol"].astype(float)

    sr = sc.pct_change()
    br = bc.pct_change()
    excess_r = sr - br

    feat = pd.DataFrame(index=merged.index)
    feat["trade_date"] = merged["trade_date"]
    feat["s_close"] = sc
    feat["b_close"] = bc
    feat["excess_ret_5d"] = (sc / sc.shift(5) - 1.0) - (bc / bc.shift(5) - 1.0)
    feat["excess_ret_20d"] = (sc / sc.shift(20) - 1.0) - (bc / bc.shift(20) - 1.0)
    feat["excess_ret_60d"] = (sc / sc.shift(60) - 1.0) - (bc / bc.shift(60) - 1.0)
    feat["dist_ma20"] = sc / sc.rolling(20).mean() - 1.0
    feat["dist_ma60"] = sc / sc.rolling(60).mean() - 1.0
    feat["vol_20d"] = sr.rolling(20).std()
    feat["idio_vol_20d"] = excess_r.rolling(20).std()
    feat["rel_vol"] = sv.rolling(5).mean() / sv.rolling(20).mean().replace(0, np.nan)
    feat["range_pos_20"] = (sc - sc.rolling(20).min()) / (sc.rolling(20).max() - sc.rolling(20).min()).replace(0, np.nan)
    return feat


def _purged_walk_forward(
    df_feat: pd.DataFrame,
    feature_cols: List[str],
    horizon: int,
    trading_days: int,
) -> Dict[str, Any]:
    """Strict chronological purged walk-forward validation (purge gap = horizon to prevent overlap leakage)."""
    work = df_feat.copy()
    # Target: forward H-day excess return over benchmark
    fwd_s = work["s_close"].shift(-horizon) / work["s_close"] - 1.0
    fwd_b = work["b_close"].shift(-horizon) / work["b_close"] - 1.0
    work["target_excess"] = fwd_s - fwd_b

    # Latest live row for inference (does not have target)
    latest_row = work[feature_cols].iloc[-1:].replace([np.inf, -np.inf], np.nan).fillna(0.0)
    train_pool = work.dropna(subset=feature_cols + ["target_excess"]).reset_index(drop=True)

    # Realized forward volatility estimate (GARCH-lite EWMA scaling)
    daily_vol = float(work["vol_20d"].dropna().iloc[-1]) if not work["vol_20d"].dropna().empty else 0.02
    horizon_vol = daily_vol * np.sqrt(horizon)
    downside_95 = -1.645 * horizon_vol

    if len(train_pool) < max(90, horizon * 3):
        return {
            "horizon_days": horizon,
            "calibrated": False,
            "selected_model": "INSUFFICIENT_HISTORY",
            "reason": f"有效对齐样本仅 {len(train_pool)} 条，不足以执行 {horizon} 日窗口的滚动样本外验证，仅展示风险估计，不输出虚构预测概率与目标价。",
            "expected_excess_return_pct": None,
            "prediction_interval_pct": None,
            "outperform_probability_pct": None,
            "expected_horizon_vol_pct": round(horizon_vol * 100.0, 2),
            "downside_var95_pct": round(downside_95 * 100.0, 2),
            "oos_metrics": {"samples": len(train_pool), "linear_ic": None, "lgbm_ic": None},
        }

    # Walk-forward folds: 4 chronological expanding test blocks with strict purge gap = horizon
    n = len(train_pool)
    min_train = int(n * 0.50)
    step = max(15, (n - min_train) // 4)

    lin_preds, lgb_preds, y_true_all = [], [], []
    for split_start in range(min_train, n - 10, step):
        # Purge last `horizon` rows of training set so no forward label overlaps test window
        train_end = max(30, split_start - horizon)
        test_end = min(n, split_start + step)
        tr = train_pool.iloc[:train_end]
        te = train_pool.iloc[split_start:test_end]
        if len(tr) < 40 or len(te) < 5:
            continue

        X_tr = tr[feature_cols].values
        y_tr = tr["target_excess"].values
        X_te = te[feature_cols].values
        y_te = te["target_excess"].values

        # Stage 1: Transparent Ridge linear model
        ridge = Ridge(alpha=5.0)
        ridge.fit(X_tr, y_tr)
        lin_preds.extend(ridge.predict(X_te).tolist())

        # Stage 2: Conservative LightGBM regressor
        gbm = lgb.LGBMRegressor(
            n_estimators=40,
            max_depth=3,
            num_leaves=7,
            learning_rate=0.05,
            min_child_samples=15,
            subsample=0.8,
            colsample_bytree=0.8,
            random_state=42,
            verbose=-1,
        )
        gbm.fit(X_tr, y_tr)
        lgb_preds.extend(gbm.predict(X_te).tolist())
        y_true_all.extend(y_te.tolist())

    oos_n = len(y_true_all)
    if oos_n < 20:
        return {
            "horizon_days": horizon,
            "calibrated": False,
            "selected_model": "INSUFFICIENT_OOS",
            "reason": "样本外验证点数不足，暂不输出概率预测。",
            "expected_excess_return_pct": None,
            "prediction_interval_pct": None,
            "outperform_probability_pct": None,
            "expected_horizon_vol_pct": round(horizon_vol * 100.0, 2),
            "downside_var95_pct": round(downside_95 * 100.0, 2),
            "oos_metrics": {"samples": oos_n, "linear_ic": None, "lgbm_ic": None},
        }

    y_arr = np.array(y_true_all)
    lin_arr = np.array(lin_preds)
    lgb_arr = np.array(lgb_preds)

    lin_ic = float(spearmanr(lin_arr, y_arr).statistic) if np.std(lin_arr) > 1e-10 else 0.0
    lgb_ic = float(spearmanr(lgb_arr, y_arr).statistic) if np.std(lgb_arr) > 1e-10 else 0.0
    lin_ic = 0.0 if np.isnan(lin_ic) else lin_ic
    lgb_ic = 0.0 if np.isnan(lgb_ic) else lgb_ic

    lin_hit = float(np.mean(np.sign(lin_arr) == np.sign(y_arr)))
    lgb_hit = float(np.mean(np.sign(lgb_arr) == np.sign(y_arr)))

    # Stage 3: Strict OOS Model Selection & Calibration Gate
    # Only keep LightGBM if it outperforms Linear on OOS IC and passes reliability threshold
    use_lgb = (lgb_ic > lin_ic + 0.02) and (lgb_ic >= 0.08)
    best_ic = lgb_ic if use_lgb else lin_ic
    best_hit = lgb_hit if use_lgb else lin_hit
    calibrated = (best_ic >= 0.08) and (best_hit >= 0.52) and (oos_n >= 35)

    # Fit final model on all purged historical rows for live estimate (only disclosed if calibrated)
    X_full = train_pool[feature_cols].values
    y_full = train_pool["target_excess"].values
    if use_lgb:
        final_model = lgb.LGBMRegressor(
            n_estimators=40, max_depth=3, num_leaves=7, learning_rate=0.05,
            min_child_samples=15, subsample=0.8, colsample_bytree=0.8, random_state=42, verbose=-1,
        )
        final_model.fit(X_full, y_full)
        raw_pred = float(final_model.predict(latest_row.values)[0])
        resid_std = float(np.std(y_arr - lgb_arr, ddof=1))
        chosen_name = "LightGBM (样本外优于线性基准)"
    else:
        final_model = Ridge(alpha=5.0)
        final_model.fit(X_full, y_full)
        raw_pred = float(final_model.predict(latest_row.values)[0])
        resid_std = float(np.std(y_arr - lin_arr, ddof=1))
        chosen_name = "Ridge线性基准 (LightGBM样本外未显著胜出，未启用AI覆盖)"

    # Shrink extreme point estimates conservatively
    shrunk_pred = float(np.clip(raw_pred * 0.65, -0.20, 0.20))
    prob_outperform = float(100.0 / (1.0 + np.exp(-shrunk_pred / max(0.015, resid_std))))

    return {
        "horizon_days": horizon,
        "calibrated": calibrated,
        "selected_model": chosen_name if calibrated else "UNVERIFIED_RANK_ONLY",
        "direction_hint": "相对基准偏强观察" if shrunk_pred > 0.005 else ("相对基准偏弱观察" if shrunk_pred < -0.005 else "相对基准中性"),
        "expected_excess_return_pct": round(shrunk_pred * 100.0, 2) if calibrated else None,
        "prediction_interval_pct": [
            round((shrunk_pred - 1.28 * resid_std) * 100.0, 2),
            round((shrunk_pred + 1.28 * resid_std) * 100.0, 2),
        ] if calibrated else None,
        "outperform_probability_pct": round(float(np.clip(prob_outperform, 20.0, 80.0)), 1) if calibrated else None,
        "expected_horizon_vol_pct": round(horizon_vol * 100.0, 2),
        "downside_var95_pct": round(downside_95 * 100.0, 2),
        "oos_metrics": {
            "samples": oos_n,
            "purge_gap_days": horizon,
            "linear_ic": round(lin_ic, 3),
            "linear_hit_rate_pct": round(lin_hit * 100.0, 1),
            "lgbm_ic": round(lgb_ic, 3),
            "lgbm_hit_rate_pct": round(lgb_hit * 100.0, 1),
            "oos_resid_vol_pct": round(resid_std * 100.0, 2),
        },
        "reason": (
            f"样本外滚动验证通过（Purged Walk-Forward, N={oos_n}, OOS RankIC={best_ic:.3f}, 方向胜率={best_hit*100:.1f}%），展示80%预测区间。"
            if calibrated
            else f"严格防泄漏样本外验证未同时满足校准门槛（要求 RankIC≥0.08、方向胜率≥52%、样本数N≥35；当前实测 RankIC={best_ic:.3f}、胜率={best_hit*100:.1f}%、N={oos_n}），按风控纪律仅展示因子排名与观察方向，不生成虚构上涨概率或目标价。"
        ),
    }


def forecast_excess_returns(
    stock_df: pd.DataFrame,
    bench_df: pd.DataFrame,
    market: str = "CN",
) -> Dict[str, Any]:
    """Generate 5d / 20d / 60d excess-return & risk forecasts with strict walk-forward calibration."""
    trading_days = 242 if market.upper() == "CN" else 252
    df_feat = _build_time_features(stock_df, bench_df)
    feature_cols = [
        "excess_ret_5d", "excess_ret_20d", "excess_ret_60d",
        "dist_ma20", "dist_ma60", "vol_20d", "idio_vol_20d", "rel_vol", "range_pos_20",
    ]
    horizons = {}
    for h in (5, 20, 60):
        horizons[f"{h}d"] = _purged_walk_forward(df_feat, feature_cols, h, trading_days)

    any_calibrated = any(v["calibrated"] for v in horizons.values())
    return {
        "horizons": horizons,
        "any_calibrated": any_calibrated,
        "validation_method": "Purged Expanding Walk-Forward (禁止未来数据泄漏与重叠标签泄漏)",
        "policy_note": "优先预测相对市场基准的超额表现与波动下行风险；仅样本外通过校准的周期展示概率与区间。",
    }
