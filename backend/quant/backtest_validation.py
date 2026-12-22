"""Section 25: Strict Historical Walk-Forward Strategy Validation (No Lookahead / No Fabrication).

Uses real historical OHLCV from the live liquid universe to validate:
- Cross-sectional multi-factor predictive power (OOS Spearman RankIC)
- High-score quintile vs Low-score quintile spread
- Beta-Hedged (Market-Neutral) vs Unhedged returns net of realistic transaction costs
- Max Drawdown, Sharpe Ratio, Rolling Beta, Regime performance breakdown, and Failed Samples
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from backend.config import CN_SCAN_UNIVERSE, MARKET_RULES, US_SCAN_UNIVERSE
from backend.data_hub.hub import data_hub


def run_historical_validation(market: str = "CN", rebalance_days: int = 20) -> Dict[str, Any]:
    """Run real walk-forward cross-sectional validation on live market universe OHLCV."""
    mkt = market.upper()
    trading_days = MARKET_RULES[mkt]["trading_days_per_year"]
    round_trip_cost = 0.0022 if mkt == "CN" else 0.0012  # realistic commission + stamp duty/slippage
    bm_code = "000300" if mkt == "CN" else "SPY"
    bench_df, bm_prov = data_hub.get_ohlcv(bm_code, market_hint=mkt, is_index=(mkt == "CN"), days=380)

    universe = (CN_SCAN_UNIVERSE if mkt == "CN" else US_SCAN_UNIVERSE)[:18]
    price_map: Dict[str, pd.Series] = {}

    def _load(u: Dict[str, str]):
        try:
            df, _ = data_hub.get_ohlcv(u["code"], market_hint=mkt, days=380)
            s = df.set_index("trade_date")["close"].astype(float)
            return u["code"], s
        except Exception:
            return u["code"], None

    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(_load, u) for u in universe]
        for f in as_completed(futs):
            code, s = f.result()
            if s is not None and len(s) >= 140:
                price_map[code] = s

    if len(price_map) < 8:
        return {
            "status": "INSUFFICIENT_DATA",
            "message": "可用历史样本标的不足8只，暂无法执行严谨的截面样本外回测验证。",
        }

    bm_s = bench_df.set_index("trade_date")["close"].astype(float).rename("BENCH")
    panel = pd.DataFrame(price_map).join(bm_s, how="inner").dropna(thresh=max(6, len(price_map) // 2)).ffill()
    stock_cols = [c for c in panel.columns if c != "BENCH"]
    rets = panel.pct_change()
    dates = panel.index

    # Strict chronological walk-forward: start after 120d lookback, step by rebalance_days (non-overlapping)
    start_idx = 125
    rebal_indices = list(range(start_idx, len(dates) - rebalance_days, rebalance_days))
    if len(rebal_indices) < 4:
        return {
            "status": "INSUFFICIENT_HISTORY",
            "message": "对齐历史交易日不足以形成至少4个非重叠样本外滚动周期。",
        }

    period_records: List[Dict[str, Any]] = []
    cum_unhedged = 1.0
    cum_hedged = 1.0
    cum_bench = 1.0
    cum_bottom = 1.0
    equity_curve: List[Dict[str, Any]] = []
    ics: List[float] = []
    hedged_betas: List[float] = []

    for idx in rebal_indices:
        dt_start = dates[idx]
        dt_end = dates[idx + rebalance_days]
        # Compute strictly past-only composite factor signal at t = idx (NO lookahead!)
        # Combine: 60d residual momentum (beta-stripped), 20d volatility inverse, 120d trend stability
        past_p = panel.iloc[idx - 120: idx + 1]
        past_r = rets.iloc[idx - 120: idx + 1]
        bm_past_r = past_r["BENCH"].dropna()
        bm_var = float(bm_past_r.var(ddof=1))

        scores = {}
        betas = {}
        for col in stock_cols:
            sr = past_r[col].dropna()
            al = pd.concat([sr, bm_past_r], axis=1).dropna().tail(60)
            if len(al) < 30 or bm_var < 1e-10:
                continue
            b = float(np.cov(al.iloc[:, 0], al.iloc[:, 1], ddof=1)[0, 1] / max(1e-10, al.iloc[:, 1].var(ddof=1)))
            resid = al.iloc[:, 0] - b * al.iloc[:, 1]
            resid_mom = float(np.prod(1.0 + resid) - 1.0)
            vol_60 = float(al.iloc[:, 0].std(ddof=1) * np.sqrt(trading_days))
            ret_20 = float(past_p[col].iloc[-1] / past_p[col].iloc[-21] - 1.0)
            # Transparent composite factor: residual momentum + low vol - short-term overextension
            scores[col] = 0.55 * resid_mom - 0.30 * vol_60 - 0.15 * max(0.0, ret_20 - 0.18)
            betas[col] = float(np.clip(b, 0.3, 2.0))

        if len(scores) < 6:
            continue

        # Forward realized return over (idx -> idx + rebalance_days)
        fwd_rets = {}
        for col in scores:
            fwd_rets[col] = float(panel[col].iloc[idx + rebalance_days] / panel[col].iloc[idx] - 1.0)
        bm_fwd = float(panel["BENCH"].iloc[idx + rebalance_days] / panel["BENCH"].iloc[idx] - 1.0)

        # RankIC
        s_list = [scores[c] for c in scores]
        f_list = [fwd_rets[c] for c in scores]
        ic_val = float(spearmanr(s_list, f_list).statistic)
        if not np.isnan(ic_val):
            ics.append(ic_val)

        ranked = sorted(scores.keys(), key=lambda c: scores[c], reverse=True)
        k = max(2, len(ranked) // 3)
        top_bucket = ranked[:k]
        bot_bucket = ranked[-k:]

        top_gross = float(np.mean([fwd_rets[c] for c in top_bucket]))
        bot_gross = float(np.mean([fwd_rets[c] for c in bot_bucket]))
        port_beta_est = float(np.mean([betas[c] for c in top_bucket]))

        # Net of realistic transaction costs (assume 60% turnover per rebalance)
        cost_unhedged = round_trip_cost * 0.60
        cost_hedged = cost_unhedged + (0.0008 if mkt == "CN" else 0.0005)  # futures/ETF hedge cost
        top_net = top_gross - cost_unhedged
        hedged_net = top_gross - port_beta_est * bm_fwd - cost_hedged
        bot_net = bot_gross - cost_unhedged

        cum_unhedged *= (1.0 + top_net)
        cum_hedged *= (1.0 + hedged_net)
        cum_bench *= (1.0 + bm_fwd)
        cum_bottom *= (1.0 + bot_net)

        # Realized daily rolling beta during the holding period
        hold_r = rets.iloc[idx + 1: idx + rebalance_days + 1]
        port_daily = hold_r[top_bucket].mean(axis=1)
        bm_daily = hold_r["BENCH"]
        hedged_daily = port_daily - port_beta_est * bm_daily
        realized_hb = float(np.cov(hedged_daily, bm_daily, ddof=1)[0, 1] / max(1e-10, bm_daily.var(ddof=1))) if len(bm_daily) >= 5 else 0.0
        hedged_betas.append(realized_hb)

        regime_tag = "上涨环境" if bm_fwd > 0.02 else ("下跌环境" if bm_fwd < -0.02 else "震荡环境")
        rec = {
            "start_date": pd.to_datetime(dt_start).strftime("%Y-%m-%d"),
            "end_date": pd.to_datetime(dt_end).strftime("%Y-%m-%d"),
            "regime": regime_tag,
            "top_bucket": top_bucket,
            "unhedged_net_pct": round(top_net * 100.0, 2),
            "hedged_net_pct": round(hedged_net * 100.0, 2),
            "bottom_net_pct": round(bot_net * 100.0, 2),
            "benchmark_pct": round(bm_fwd * 100.0, 2),
            "long_short_spread_pct": round((top_gross - bot_gross) * 100.0, 2),
            "rank_ic": round(ic_val, 3) if not np.isnan(ic_val) else 0.0,
            "realized_hedged_beta": round(realized_hb, 3),
        }
        period_records.append(rec)
        equity_curve.append({
            "date": rec["end_date"],
            "unhedged_nav": round(cum_unhedged, 4),
            "hedged_nav": round(cum_hedged, 4),
            "benchmark_nav": round(cum_bench, 4),
            "bottom_nav": round(cum_bottom, 4),
            "realized_hedged_beta": round(realized_hb, 3),
        })

    def _stats(nav_list: List[float], ret_list: List[float]) -> Dict[str, float]:
        arr = np.array([1.0] + nav_list)
        peaks = np.maximum.accumulate(arr)
        dd = (arr / peaks - 1.0).min() * 100.0
        r_arr = np.array(ret_list) / 100.0
        periods_per_year = trading_days / rebalance_days
        ann_ret = (arr[-1] ** (periods_per_year / max(1, len(ret_list))) - 1.0) * 100.0
        ann_vol = float(np.std(r_arr, ddof=1) * np.sqrt(periods_per_year) * 100.0) if len(r_arr) > 1 else 0.0
        sharpe = (ann_ret / max(0.5, ann_vol)) if ann_vol > 0 else 0.0
        return {
            "total_return_pct": round((arr[-1] - 1.0) * 100.0, 2),
            "annualized_return_pct": round(ann_ret, 2),
            "annualized_vol_pct": round(ann_vol, 2),
            "max_drawdown_pct": round(float(dd), 2),
            "sharpe_ratio": round(sharpe, 2),
        }

    unhedged_stats = _stats([e["unhedged_nav"] for e in equity_curve], [p["unhedged_net_pct"] for p in period_records])
    hedged_stats = _stats([e["hedged_nav"] for e in equity_curve], [p["hedged_net_pct"] for p in period_records])
    bench_stats = _stats([e["benchmark_nav"] for e in equity_curve], [p["benchmark_pct"] for p in period_records])
    bottom_stats = _stats([e["bottom_nav"] for e in equity_curve], [p["bottom_net_pct"] for p in period_records])

    # Regime breakdown
    regime_summary: Dict[str, Any] = {}
    for reg in ("上涨环境", "震荡环境", "下跌环境"):
        sub = [p for p in period_records if p["regime"] == reg]
        if sub:
            regime_summary[reg] = {
                "periods": len(sub),
                "avg_unhedged_pct": round(float(np.mean([p["unhedged_net_pct"] for p in sub])), 2),
                "avg_hedged_pct": round(float(np.mean([p["hedged_net_pct"] for p in sub])), 2),
                "avg_benchmark_pct": round(float(np.mean([p["benchmark_pct"] for p in sub])), 2),
            }

    # Explicitly surface worst failed samples (Section 25)
    failed_samples = sorted(period_records, key=lambda x: x["hedged_net_pct"])[:3]
    mean_ic = float(np.mean(ics)) if ics else 0.0
    ic_ir = mean_ic / max(0.01, float(np.std(ics, ddof=1))) if len(ics) > 1 else 0.0
    passed_validation = (mean_ic > 0.02) and (hedged_stats["max_drawdown_pct"] > unhedged_stats["max_drawdown_pct"] or hedged_stats["annualized_vol_pct"] < unhedged_stats["annualized_vol_pct"])

    return {
        "status": "OK",
        "market": mkt,
        "benchmark": bm_code,
        "universe_size": len(stock_cols),
        "date_range": f"{period_records[0]['start_date']} ~ {period_records[-1]['end_date']}",
        "rebalance_days": rebalance_days,
        "periods_tested": len(period_records),
        "transaction_cost_assumed_bps": round(round_trip_cost * 10000, 1),
        "validation_passed": passed_validation,
        "validation_verdict": (
            "对冲有效降低了波动/回撤，且因子在样本外具备正RankIC区分度；但样本周期有限，仍存在失效窗口。"
            if passed_validation
            else "当前历史窗口内因子样本外IC偏弱或未显著覆盖交易成本，系统按风控原则警示模型有效性有限，切勿盲信回测。"
        ),
        "metrics": {
            "unhedged_top_tier": unhedged_stats,
            "beta_hedged_top_tier": hedged_stats,
            "benchmark": bench_stats,
            "bottom_tier": bottom_stats,
            "mean_oos_rank_ic": round(mean_ic, 3),
            "ic_ir": round(ic_ir, 2),
            "avg_realized_hedged_beta": round(float(np.mean(hedged_betas)), 3) if hedged_betas else 0.0,
            "high_minus_low_total_spread_pct": round(unhedged_stats["total_return_pct"] - bottom_stats["total_return_pct"], 2),
        },
        "regime_breakdown": regime_summary,
        "failed_samples": failed_samples,
        "equity_curve": equity_curve,
        "periods": period_records,
        "bias_controls": [
            "严格使用 t 日及之前已收盘行情计算因子与历史Beta，禁止未来数据泄漏（Zero Lookahead）。",
            "采用非重叠20日调仓窗口与扣费后净值口径。",
            "局限提示：当前核心液态股票池为现存龙头集合，存在一定幸存者偏差，已明确披露且不作为实盘收益保证。",
        ],
        "provenance": bm_prov.to_dict(),
    }
