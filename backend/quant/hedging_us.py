"""Section 15: US Hedging & Pairs Trading Engine.

Supports:
- Single stock + Broad Index ETF short (SPY, QQQ, IWM)
- Single stock + Sector ETF short (XLK, XLF, XLV, XLE, etc.)
- Same-sector Stock Long-Short Pairs with statsmodels Engle-Granger cointegration test,
  spread Z-score, half-life, structural stability, and explicit borrowability disclaimers.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
import statsmodels.api as sm
from statsmodels.tsa.stattools import coint

from backend.config import MARKET_RULES, US_BENCHMARKS, US_PEER_GROUPS, US_SECTOR_ETFS
from backend.data_hub.adapter_us import check_alpaca_borrowability
from backend.data_hub.hub import data_hub


def _analyze_pair_cointegration(
    long_df: pd.DataFrame,
    short_df: pd.DataFrame,
    long_sym: str,
    short_sym: str,
) -> Optional[Dict[str, Any]]:
    merged = pd.merge(
        long_df[["trade_date", "close"]].rename(columns={"close": "l"}),
        short_df[["trade_date", "close"]].rename(columns={"close": "s"}),
        on="trade_date",
        how="inner",
    ).sort_values("trade_date").tail(252)
    if len(merged) < 60:
        return None

    log_l = np.log(merged["l"].values)
    log_s = np.log(merged["s"].values)
    X = sm.add_constant(log_s)
    ols = sm.OLS(log_l, X).fit()
    hedge_ratio_log = float(ols.params[1])
    spread = log_l - (ols.params[0] + hedge_ratio_log * log_s)

    # Engle-Granger cointegration p-value
    try:
        coint_stat, coint_pval, _ = coint(log_l, log_s)
    except Exception:
        coint_stat, coint_pval = 0.0, 1.0

    # Spread Z-score (60-day rolling mean/std)
    spread_s = pd.Series(spread)
    mean_60 = float(spread_s.tail(60).mean())
    std_60 = float(spread_s.tail(60).std(ddof=1))
    z_score = float((spread_s.iloc[-1] - mean_60) / max(1e-6, std_60))

    # Mean-reversion half-life via AR(1) on spread
    ds = np.diff(spread)
    lag_s = spread[:-1]
    ar_ols = sm.OLS(ds, sm.add_constant(lag_s)).fit()
    phi = float(ar_ols.params[1])
    half_life = float(-np.log(2) / phi) if phi < -0.005 else None

    # Return correlation & variance reduction (OOS split)
    lr = merged["l"].pct_change().dropna().values
    sr = merged["s"].pct_change().dropna().values
    corr = float(np.corrcoef(lr, sr)[0, 1]) if len(lr) > 20 else 0.0

    # Structural stability: compare hedge ratio first half vs second half
    mid = len(log_l) // 2
    hr_1 = float(sm.OLS(log_l[:mid], sm.add_constant(log_s[:mid])).fit().params[1])
    hr_2 = float(sm.OLS(log_l[mid:], sm.add_constant(log_s[mid:])).fit().params[1])
    hr_drift = abs(hr_2 - hr_1)
    stable = hr_drift < 0.35

    # OOS hedged vol
    split = int(len(lr) * 0.6)
    tr_beta = float(np.cov(lr[:split], sr[:split], ddof=1)[0, 1] / max(1e-10, np.var(sr[:split], ddof=1)))
    oos_hedged = lr[split:] - tr_beta * sr[split:]
    oos_vol = float(np.std(oos_hedged, ddof=1) * np.sqrt(252) * 100.0)
    oos_unhedged_vol = float(np.std(lr[split:], ddof=1) * np.sqrt(252) * 100.0)
    oos_vol_red = (1.0 - oos_vol / max(1e-6, oos_unhedged_vol)) * 100.0

    coint_significant = float(coint_pval) < 0.05
    if coint_significant and half_life and half_life < 45 and stable:
        mr_evidence = "统计协整显著且半衰期可控，具备均值回归统计证据"
    elif coint_significant:
        mr_evidence = "协整p值显著，但半衰期偏长或结构有漂移，需谨慎控制持仓周期"
    else:
        mr_evidence = "未通过5%协整显著性检验（注意：高相关性不等于价差必然回归）"

    # Build spread series for frontend chart (last 90 bars)
    z_series = ((spread_s - spread_s.rolling(60).mean()) / spread_s.rolling(60).std()).dropna()
    chart_series = []
    for idx in z_series.tail(90).index:
        chart_series.append({
            "date": pd.to_datetime(merged.iloc[idx]["trade_date"]).strftime("%Y-%m-%d"),
            "z_score": round(float(z_series.loc[idx]), 3),
        })

    return {
        "long_symbol": long_sym,
        "short_symbol": short_sym,
        "correlation": round(corr, 4),
        "hedge_ratio_beta": round(tr_beta, 4),
        "cointegration_stat": round(float(coint_stat), 3),
        "cointegration_pvalue": round(float(coint_pval), 4),
        "cointegration_significant": coint_significant,
        "spread_z_score": round(z_score, 3),
        "half_life_days": round(half_life, 1) if half_life else None,
        "hedge_ratio_drift": round(hr_drift, 3),
        "structural_stable": stable,
        "oos_hedged_vol_pct": round(oos_vol, 2),
        "oos_vol_reduction_pct": round(oos_vol_red, 2),
        "mean_reversion_evidence": mr_evidence,
        "invalidation_condition": "若价差Z-score突破±3.0且伴随财报/并购基本面结构变化，应终止配对假设。",
        "z_score_series": chart_series,
    }


def compute_us_hedge_options(
    symbol: str,
    sector: str,
    portfolio_long_value: float,
    nav: float,
    stock_df: pd.DataFrame,
    beta_matrix: Dict[str, Any],
    target_beta: float = 0.0,
    horizon_days: int = 20,
    allow_short: bool = True,
) -> Dict[str, Any]:
    """Compare Index ETF, Sector ETF, and Same-Sector Stock Pair hedges for a US equity."""
    sym = symbol.upper()
    benchmarks = beta_matrix.get("benchmarks", {})
    spy_beta = float((benchmarks.get("SPY") or {}).get("recommended_beta", beta_matrix.get("primary_beta", 1.0)))
    current_nominal_beta_spy = portfolio_long_value * spy_beta
    target_nominal_beta = nav * target_beta
    beta_to_offset = max(0.0, current_nominal_beta_spy - target_nominal_beta)

    options: List[Dict[str, Any]] = []

    # 1. Broad Index ETFs & Sector ETF
    candidate_etfs = list(US_BENCHMARKS.keys())
    sec_etf = US_SECTOR_ETFS.get(sector or "")
    if sec_etf and sec_etf not in candidate_etfs:
        candidate_etfs.append(sec_etf)

    # Pre-fetch SPY returns to get each hedge instrument's beta to SPY
    spy_df, _ = data_hub.get_ohlcv("SPY", market_hint="US", days=260)
    spy_ret = spy_df.set_index("trade_date")["close"].pct_change().dropna()

    for etf in candidate_etfs:
        if etf == sym:
            continue
        try:
            edf, _ = data_hub.get_ohlcv(etf, market_hint="US", days=260)
            etf_px = float(edf["close"].iloc[-1])
            etf_ret = edf.set_index("trade_date")["close"].pct_change().dropna()
            al = pd.concat([etf_ret.rename("e"), spy_ret.rename("m")], axis=1).dropna().tail(120)
            etf_beta_to_spy = 1.0 if etf == "SPY" else float(np.cov(al["e"], al["m"], ddof=1)[0, 1] / max(1e-10, np.var(al["m"], ddof=1)))
            etf_beta_to_spy = max(0.25, etf_beta_to_spy)

            # Short notional = Beta exposure to offset / Short instrument Beta
            bm_info = benchmarks.get(etf, {})
            stock_beta_to_etf = float(bm_info.get("recommended_beta", spy_beta / etf_beta_to_spy))
            short_notional = beta_to_offset / etf_beta_to_spy
            shares = int(round(short_notional / max(0.01, etf_px))) if allow_short else 0
            actual_notional = shares * etf_px
            residual_beta_spy = (current_nominal_beta_spy - actual_notional * etf_beta_to_spy) / max(1.0, nav)

            borrow = check_alpaca_borrowability(etf)
            est_borrow_rate = borrow["estimated_borrow_fee_annual"] or MARKET_RULES["US"]["default_borrow_rate_etf"]
            borrow_cost = actual_notional * est_borrow_rate * (horizon_days / 365.0)
            commission = max(1.0, shares * MARKET_RULES["US"]["commission_per_share"]) * 2.0
            total_cost = borrow_cost + commission

            oos = bm_info.get("oos_hedge_test", {})
            cat_label = "行业ETF对冲" if etf == sec_etf else "宽基指数ETF对冲"
            options.append({
                "hedge_type": "SECTOR_ETF" if etf == sec_etf else "INDEX_ETF",
                "hedge_type_cn": cat_label,
                "instrument": etf,
                "instrument_name": US_BENCHMARKS.get(etf, {}).get("name", f"{sector} 行业ETF"),
                "instrument_price": round(etf_px, 4),
                "instrument_beta_to_spy": round(etf_beta_to_spy, 3),
                "stock_beta_to_instrument": round(stock_beta_to_etf, 3),
                "recommended_short_shares": shares,
                "short_notional": round(actual_notional, 2),
                "margin_estimate_reg_t": round(actual_notional * 0.50, 2),
                "residual_nav_beta": round(residual_beta_spy, 4),
                "oos_vol_reduction_pct": oos.get("oos_vol_reduction_pct"),
                "oos_hedged_vol_pct": oos.get("oos_hedged_vol_pct"),
                "estimated_borrow_rate_annual_pct": round(est_borrow_rate * 100.0, 2),
                "estimated_total_cost": round(total_cost, 2),
                "borrow_status": borrow["borrow_status"],
                "borrow_note": borrow["note"],
                "feasible": allow_short and shares >= 1,
            })
        except Exception:
            continue

    # 2. Same-sector Stock Pairs (pick up to 3 liquid peers)
    peers = [p for p in US_PEER_GROUPS.get(sector or "", ["MSFT", "AAPL", "GOOGL"]) if p != sym][:3]
    pair_analyses: List[Dict[str, Any]] = []
    for peer in peers:
        try:
            pdf, _ = data_hub.get_ohlcv(peer, market_hint="US", days=260)
            peer_px = float(pdf["close"].iloc[-1])
            pair_stat = _analyze_pair_cointegration(stock_df, pdf, sym, peer)
            if not pair_stat:
                continue
            p_ret = pdf.set_index("trade_date")["close"].pct_change().dropna()
            al = pd.concat([p_ret.rename("p"), spy_ret.rename("m")], axis=1).dropna().tail(120)
            peer_beta_spy = max(0.30, float(np.cov(al["p"], al["m"], ddof=1)[0, 1] / max(1e-10, np.var(al["m"], ddof=1))))
            short_notional = beta_to_offset / peer_beta_spy
            shares = int(round(short_notional / max(0.01, peer_px))) if allow_short else 0
            actual_notional = shares * peer_px
            residual_beta_spy = (current_nominal_beta_spy - actual_notional * peer_beta_spy) / max(1.0, nav)

            borrow = check_alpaca_borrowability(peer)
            est_borrow_rate = borrow["estimated_borrow_fee_annual"] or MARKET_RULES["US"]["default_borrow_rate_stock"]
            borrow_cost = actual_notional * est_borrow_rate * (horizon_days / 365.0)
            commission = max(1.0, shares * MARKET_RULES["US"]["commission_per_share"]) * 2.0

            pair_entry = {
                "hedge_type": "STOCK_PAIR",
                "hedge_type_cn": "同行业个股多空配对",
                "instrument": peer,
                "instrument_name": f"{peer} (同行业配对空头)",
                "instrument_price": round(peer_px, 4),
                "instrument_beta_to_spy": round(peer_beta_spy, 3),
                "stock_beta_to_instrument": pair_stat["hedge_ratio_beta"],
                "recommended_short_shares": shares,
                "short_notional": round(actual_notional, 2),
                "margin_estimate_reg_t": round(actual_notional * 0.50, 2),
                "residual_nav_beta": round(residual_beta_spy, 4),
                "oos_vol_reduction_pct": pair_stat["oos_vol_reduction_pct"],
                "oos_hedged_vol_pct": pair_stat["oos_hedged_vol_pct"],
                "estimated_borrow_rate_annual_pct": round(est_borrow_rate * 100.0, 2),
                "estimated_total_cost": round(borrow_cost + commission, 2),
                "borrow_status": borrow["borrow_status"],
                "borrow_note": borrow["note"],
                "feasible": allow_short and shares >= 1,
                "pair_diagnostics": pair_stat,
            }
            options.append(pair_entry)
            pair_analyses.append(pair_stat)
        except Exception:
            continue

    # Rank options by OOS vol reduction minus cost & unconfirmed-borrow penalty
    def _rank(o: Dict[str, Any]) -> float:
        vr = float(o.get("oos_vol_reduction_pct") or 0.0)
        etf_bonus = 6.0 if o["hedge_type"] in ("SECTOR_ETF", "INDEX_ETF") else 0.0
        coint_bonus = 8.0 if (o.get("pair_diagnostics") or {}).get("cointegration_significant") else 0.0
        cost_pen = float(o.get("estimated_borrow_rate_annual_pct") or 1.0) * 1.5
        return vr + etf_bonus + coint_bonus - cost_pen

    options.sort(key=_rank, reverse=True)

    return {
        "feasible": allow_short and len(options) > 0,
        "infeasible_message": None if allow_short else "用户未开启做空/融券权限，仅展示理论测算参考。",
        "target_beta": target_beta,
        "spy_beta": round(spy_beta, 4),
        "best_instrument": options[0] if options else None,
        "comparisons": options,
        "pair_analyses": pair_analyses,
        "borrow_disclaimer": "美股做空涉及融券券源、动态借券费率及强制回补/逼空风险；未连接实盘券商融券池时，借券资格与真实费率均标记为待确认。",
    }
