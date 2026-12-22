"""P0-01 & P0-04: Unified-Benchmark US Hedging & Pairs Trading Engine.

STRICT INVARIANTS:
- Every hedge instrument (SPY, QQQ, IWM, Sector ETF like XLK, or peer stock) has its Beta
  computed against the EXACT SAME locked `unified_benchmark` over the same window!
- Target short notional = (Current Nominal Beta Exposure - Target Beta * NAV) / Hedge Beta to Unified Benchmark.
- Residual Beta is ALWAYS recalculated AFTER integer share rounding.
- Unknown borrow availability / borrow fee is NEVER treated as confirmed or $0 cost!
  Status is strictly "数学可行，交易条件待确认" whenever borrow_status == UNCONFIRMED.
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
from backend.quant.beta_engine import compute_asset_beta_to_benchmark

# Conservative public ETF dividend yield references (annual %) for short dividend drag transparency
ETF_DIV_YIELD_EST = {"SPY": 1.3, "QQQ": 0.6, "IWM": 1.4, "XLK": 0.7, "XLF": 1.5, "XLV": 1.6, "XLE": 3.2, "XLI": 1.4, "XLP": 2.6}


def _analyze_pair_cointegration(long_df: pd.DataFrame, short_df: pd.DataFrame, long_sym: str, short_sym: str) -> Optional[Dict[str, Any]]:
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
    ols = sm.OLS(log_l, sm.add_constant(log_s)).fit()
    hedge_ratio_log = float(ols.params[1])
    spread = log_l - (ols.params[0] + hedge_ratio_log * log_s)

    try:
        coint_stat, coint_pval, _ = coint(log_l, log_s)
    except Exception:
        coint_stat, coint_pval = 0.0, 1.0

    spread_s = pd.Series(spread)
    mean_60 = float(spread_s.tail(60).mean())
    std_60 = float(spread_s.tail(60).std(ddof=1))
    z_score = float((spread_s.iloc[-1] - mean_60) / max(1e-6, std_60))

    ds = np.diff(spread)
    ar_ols = sm.OLS(ds, sm.add_constant(spread[:-1])).fit()
    phi = float(ar_ols.params[1])
    half_life = float(-np.log(2) / phi) if phi < -0.005 else None

    lr = merged["l"].pct_change().dropna().values
    sr = merged["s"].pct_change().dropna().values
    corr = float(np.corrcoef(lr, sr)[0, 1]) if len(lr) > 20 else 0.0

    mid = len(log_l) // 2
    hr_1 = float(sm.OLS(log_l[:mid], sm.add_constant(log_s[:mid])).fit().params[1])
    hr_2 = float(sm.OLS(log_l[mid:], sm.add_constant(log_s[mid:])).fit().params[1])
    hr_drift = abs(hr_2 - hr_1)
    stable = hr_drift < 0.35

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

    z_series = ((spread_s - spread_s.rolling(60).mean()) / spread_s.rolling(60).std()).dropna()
    chart_series = [
        {"date": pd.to_datetime(merged.iloc[idx]["trade_date"]).strftime("%Y-%m-%d"), "z_score": round(float(z_series.loc[idx]), 3)}
        for idx in z_series.tail(90).index
    ]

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
    long_nominal_beta_unified: float,
    nav: float,
    stock_df: pd.DataFrame,
    beta_matrix: Dict[str, Any],
    target_beta: float = 0.0,
    available_margin: float = 80_000.0,
    horizon_days: int = 20,
    allow_short: bool = True,
    custom_borrow_rate_pct: Optional[float] = None,
    existing_short_positions: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Compare Index ETF, Sector ETF, and Same-Sector Pairs under ONE locked unified benchmark."""
    sym = symbol.upper()
    ub_code = beta_matrix.get("unified_benchmark") or "SPY"
    beta_window = int(beta_matrix.get("beta_window") or 120)
    stock_beta_ub = float(beta_matrix.get("stock_beta_to_unified") or 1.0)
    benchmarks = beta_matrix.get("benchmarks", {})
    bm_betas_to_ub = beta_matrix.get("benchmark_betas_to_unified", {})
    existing_short_positions = existing_short_positions or []

    # Map existing short shares per instrument
    existing_short_shares: Dict[str, int] = {}
    for ep in existing_short_positions:
        esym = str(ep.get("symbol", "")).upper()
        if esym:
            existing_short_shares[esym] = existing_short_shares.get(esym, 0) + abs(int(round(float(ep.get("quantity", 0)))))

    target_nominal_beta = nav * target_beta
    beta_to_offset = max(0.0, long_nominal_beta_unified - target_nominal_beta)

    ub_df, _ = data_hub.get_ohlcv(ub_code, market_hint="US", days=320)

    options: List[Dict[str, Any]] = []
    candidate_etfs = list(US_BENCHMARKS.keys())
    sec_etf = US_SECTOR_ETFS.get(sector or "")
    if sec_etf and sec_etf not in candidate_etfs:
        candidate_etfs.append(sec_etf)

    def _build_option(
        inst: str,
        hedge_type: str,
        hedge_type_cn: str,
        inst_name: str,
        inst_df: pd.DataFrame,
        oos_vol_red: Optional[float],
        oos_hedged_vol: Optional[float],
        pair_diag: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        inst_px = float(inst_df["close"].iloc[-1])
        # Compute instrument's EXACT Beta relative to the LOCKED unified benchmark over same window!
        if inst in bm_betas_to_ub and bm_betas_to_ub[inst].get("beta") is not None:
            inst_beta_ub = float(bm_betas_to_ub[inst]["beta"])
        else:
            b_stats = compute_asset_beta_to_benchmark(inst_df, ub_df, window=beta_window, trading_days=252, same_asset=(inst == ub_code))
            inst_beta_ub = float(b_stats["beta"]) if b_stats.get("beta") is not None else 1.0

        # Protect against near-zero/negative benchmark beta division
        math_valid_beta = inst_beta_ub > 0.15
        if math_valid_beta:
            short_notional_exact = beta_to_offset / inst_beta_ub
            theo_shares = short_notional_exact / max(0.01, inst_px)
            actual_shares = int(round(theo_shares)) if allow_short else 0
        else:
            short_notional_exact = 0.0
            theo_shares = 0.0
            actual_shares = 0

        existing_sh = existing_short_shares.get(inst, 0)
        delta_shares = actual_shares - existing_sh
        actual_notional = actual_shares * inst_px

        # Recalculate residual Beta AFTER integer share rounding under unified benchmark!
        short_nom_beta = actual_notional * inst_beta_ub
        residual_nom_beta = long_nominal_beta_unified - short_nom_beta
        residual_nav_beta = residual_nom_beta / max(1.0, nav)
        margin_req = actual_notional * 0.50  # Reg-T 50% initial short margin estimate

        # Borrowability & Cost (NEVER fake $0 for unknown borrow fee!)
        borrow = check_alpaca_borrowability(inst)
        commission = (max(1.0, abs(delta_shares if delta_shares != 0 else actual_shares) * MARKET_RULES["US"]["commission_per_share"]) * 2.0) if actual_shares > 0 else 0.0
        div_yield_pct = ETF_DIV_YIELD_EST.get(inst, 0.8 if hedge_type != "STOCK_PAIR" else 0.5)
        short_div_cost = actual_notional * (div_yield_pct / 100.0) * (horizon_days / 365.0)

        # Determine borrow cost: real feed OR user sensitivity assumption OR explicitly UNKNOWN (None)
        if custom_borrow_rate_pct is not None:
            eff_borrow_rate = float(custom_borrow_rate_pct) / 100.0
            borrow_cost = actual_notional * eff_borrow_rate * (horizon_days / 365.0)
            borrow_fee_display = f"{custom_borrow_rate_pct:.2f}%/年 (用户敏感性假设)"
            borrow_fee_known = False
            cost_includes_unknown_borrow = False
        elif borrow["borrow_fee_known"] and borrow["borrow_fee_annual_rate"] is not None:
            eff_borrow_rate = float(borrow["borrow_fee_annual_rate"])
            borrow_cost = actual_notional * eff_borrow_rate * (horizon_days / 365.0)
            borrow_fee_display = f"{eff_borrow_rate*100:.2f}%/年 ({borrow['borrow_fee_source']})"
            borrow_fee_known = True
            cost_includes_unknown_borrow = False
        else:
            borrow_cost = None
            borrow_fee_display = "未知（未连接实盘券商融券池，不可按0成本计）"
            borrow_fee_known = False
            cost_includes_unknown_borrow = True

        # Sensitivity scenarios for unknown borrow fee (0.5%, 1.5%, 5.0% annualized)
        borrow_sensitivity = {
            "0.5%_etb": round(actual_notional * 0.005 * (horizon_days / 365.0), 2),
            "1.5%_mid": round(actual_notional * 0.015 * (horizon_days / 365.0), 2),
            "5.0%_htb": round(actual_notional * 0.050 * (horizon_days / 365.0), 2),
        }
        known_cost_only = commission + short_div_cost
        total_estimated_cost = (known_cost_only + borrow_cost) if borrow_cost is not None else known_cost_only

        # 3-Layer Feasibility (P0-04)
        math_ok = math_valid_beta and (actual_shares >= 1 if beta_to_offset > inst_px * inst_beta_ub * 0.5 else True) and (abs(residual_nav_beta - target_beta) <= 0.15)
        capital_ok = margin_req <= available_margin
        exec_confirmed = allow_short and (borrow["borrow_status"] in ("CONFIRMED_ETB", "CONFIRMED_HTB")) and borrow_fee_known

        if not math_ok:
            trade_status = "无法达到目标Beta"
        elif not capital_ok:
            trade_status = "数学可行，资金条件不足"
        elif not allow_short or borrow["borrow_status"] == "NOT_SHORTABLE":
            trade_status = "数学可行，交易条件待确认"
        elif exec_confirmed:
            trade_status = "数学可行，交易条件已确认"
        else:
            trade_status = "数学可行，交易条件待确认"

        return {
            "hedge_type": hedge_type,
            "hedge_type_cn": hedge_type_cn,
            "unified_benchmark": ub_code,
            "instrument": inst,
            "instrument_name": inst_name,
            "instrument_price": round(inst_px, 4),
            "instrument_beta_to_unified": round(inst_beta_ub, 4),
            "instrument_beta_to_spy": round(inst_beta_ub, 4),  # alias for UI compatibility
            "stock_beta_to_unified": round(stock_beta_ub, 4),
            "theoretical_short_shares": round(theo_shares, 2),
            "recommended_short_shares": actual_shares,
            "existing_short_shares": existing_sh,
            "delta_short_shares": delta_shares,
            "action_text": (
                f"新增卖空 {inst} {delta_shares} 股" if delta_shares > 0
                else (f"回补平仓 {inst} {abs(delta_shares)} 股" if delta_shares < 0 else f"维持 {inst} 现有空头不变")
            ),
            "short_notional": round(actual_notional, 2),
            "short_nominal_beta_exposure": round(short_nom_beta, 2),
            "residual_nominal_beta": round(residual_nom_beta, 2),
            "residual_nav_beta": round(residual_nav_beta, 4),
            "margin_estimate_reg_t": round(margin_req, 2),
            "oos_vol_reduction_pct": oos_vol_red,
            "oos_hedged_vol_pct": oos_hedged_vol,
            "borrow_status": borrow["borrow_status"],
            "borrow_fee_known": borrow_fee_known,
            "borrow_fee_display": borrow_fee_display,
            "borrow_fee_source": borrow["borrow_fee_source"],
            "estimated_borrow_cost": round(borrow_cost, 2) if borrow_cost is not None else None,
            "borrow_sensitivity": borrow_sensitivity,
            "short_dividend_yield_est_pct": div_yield_pct,
            "estimated_short_dividend_cost": round(short_div_cost, 2),
            "estimated_commission": round(commission, 2),
            "estimated_total_cost": round(total_estimated_cost, 2),
            "cost_incomplete_due_to_unknown_borrow": cost_includes_unknown_borrow,
            "borrow_note": borrow["note"],
            "trade_status": trade_status,
            "feasibility_layers": {
                "math": {"passed": math_ok, "detail": f"统一基准 {ub_code} 下取整后残余NAV Beta={residual_nav_beta:+.4f}"},
                "capital": {"passed": capital_ok, "detail": f"Reg-T 50%估算保证金 ${margin_req:,.0f} / 可用 ${available_margin:,.0f}"},
                "execution": {
                    "confirmed": exec_confirmed,
                    "detail": (
                        "已确认可做空且费率明确" if exec_confirmed
                        else f"借券状态={borrow['borrow_status']}，费率={borrow_fee_display}（未确认前不得视为可直接执行）"
                    ),
                },
            },
            "feasible": math_ok and capital_ok and allow_short and (borrow["borrow_status"] != "NOT_SHORTABLE"),
            "sector_hedge_overlap": 0.85 if hedge_type in ("SECTOR_ETF", "STOCK_PAIR") else 0.15,
            "pair_diagnostics": pair_diag,
        }

    # 1. Broad Index ETFs & Sector ETF
    for etf in candidate_etfs:
        if etf == sym:
            continue
        try:
            edf, _ = data_hub.get_ohlcv(etf, market_hint="US", days=300)
            bm_info = benchmarks.get(etf, {})
            oos = bm_info.get("oos_hedge_test", {})
            h_type = "SECTOR_ETF" if etf == sec_etf else "INDEX_ETF"
            h_cn = "行业ETF对冲" if etf == sec_etf else "宽基指数ETF对冲"
            options.append(_build_option(
                inst=etf, hedge_type=h_type, hedge_type_cn=h_cn,
                inst_name=US_BENCHMARKS.get(etf, {}).get("name", f"{sector} 行业ETF"),
                inst_df=edf, oos_vol_red=oos.get("oos_vol_reduction_pct"), oos_hedged_vol=oos.get("oos_hedged_vol_pct"),
            ))
        except Exception:
            continue

    # 2. Same-sector Stock Pairs (up to 3 liquid peers)
    peers = [p for p in US_PEER_GROUPS.get(sector or "", ["MSFT", "AAPL", "GOOGL"]) if p != sym][:3]
    pair_analyses: List[Dict[str, Any]] = []
    for peer in peers:
        try:
            pdf, _ = data_hub.get_ohlcv(peer, market_hint="US", days=300)
            pair_stat = _analyze_pair_cointegration(stock_df, pdf, sym, peer)
            if not pair_stat:
                continue
            pair_analyses.append(pair_stat)
            options.append(_build_option(
                inst=peer, hedge_type="STOCK_PAIR", hedge_type_cn="同行业个股多空配对",
                inst_name=f"{peer} (同行业配对空头)",
                inst_df=pdf, oos_vol_red=pair_stat["oos_vol_reduction_pct"],
                oos_hedged_vol=pair_stat["oos_hedged_vol_pct"], pair_diag=pair_stat,
            ))
        except Exception:
            continue

    def _rank(o: Dict[str, Any]) -> float:
        vr = float(o.get("oos_vol_reduction_pct") or 0.0)
        etf_bonus = 8.0 if o["hedge_type"] in ("SECTOR_ETF", "INDEX_ETF") else 0.0
        coint_bonus = 6.0 if (o.get("pair_diagnostics") or {}).get("cointegration_significant") else 0.0
        cap_pen = 0.0 if o["feasibility_layers"]["capital"]["passed"] else 40.0
        return vr + etf_bonus + coint_bonus - cap_pen

    options.sort(key=_rank, reverse=True)

    return {
        "unified_benchmark": ub_code,
        "beta_window": beta_window,
        "feasible": allow_short and any(o["feasible"] for o in options),
        "infeasible_message": None if allow_short else "用户未开启做空/融券权限，仅展示数学理论测算。",
        "target_beta": target_beta,
        "stock_beta_to_unified": round(stock_beta_ub, 4),
        "best_instrument": options[0] if options else None,
        "comparisons": options,
        "pair_analyses": pair_analyses,
        "borrow_disclaimer": "美股做空涉及融券券源、动态年化借券费率、空头股息补偿及逼空风险；未连接实盘券商融券池时，借券状态统一标记为“数学可行，交易条件待确认”，未知费率绝不按$0计。",
    }
