"""P0-01, P0-03, P0-04 & P1-05 Unified Decision Workbench & Trade Plan Orchestrator.

Guarantees:
1. P0-01: Single locked `unified_benchmark` across Stock Beta, Hedge Beta, Plan A/B/C & 3-Class Stress Tests.
   When Plan C post_hedge_nav_beta == 0, Pure Market ±10% PnL == 0!
2. P0-03: Missing financial factors remain None ("N/A — 数据不足"); AI/evidence text NEVER claims strong
   profitability/growth/valuation if underlying metrics are missing.
3. P0-04: Explicit 3-layer feasibility (Math / Capital / Execution) + unified 5-class trade_status + Final Trade Checklist.
4. P1-05: Structured 5-screen progressive decision payload (Overview, Interactive Workbench, Plan A/B/C Comparison,
   Monitoring & Exit Rules, Collapsible Pro Research Details).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np

from backend.config import MARKET_RULES
from backend.data_hub.hub import data_hub
from backend.quant.beta_engine import compute_portfolio_beta_impact, compute_stock_beta_matrix
from backend.quant.factor_engine import extract_raw_factors, score_single_stock_standalone
from backend.quant.forecast_engine import forecast_excess_returns
from backend.quant.hedging_cn import compute_cn_futures_hedge
from backend.quant.hedging_us import compute_us_hedge_options
from backend.quant.market_regime import evaluate_market_regime
from backend.quant.sizing_optimizer import calculate_single_stock_sizing
from backend.quant.stress_test import run_stress_tests
from backend.quant.trend_engine import analyze_stock_trend


def _apply_simulated_missing_fundamentals(fundamentals: Dict[str, Any], quote: Dict[str, Any], mode: str) -> None:
    """Strictly for P0-03 automated verification (simulating missing/partial financial API responses)."""
    if mode == "all":
        for k in ("pe_ttm", "pb", "ps", "ev_ebitda", "fcf_yield", "roe", "roa", "gross_margin",
                  "net_margin", "debt_to_asset", "operating_cashflow_ratio",
                  "revenue_growth", "net_profit_growth", "eps_growth", "cashflow_growth"):
            fundamentals[k] = None
            if k in quote:
                quote[k] = None
        fundamentals["source"] = "simulated_missing_all"
        fundamentals["fiscal_period"] = "N/A"
    elif mode == "partial":
        # Keep valuation (pe/pb), remove quality & growth
        for k in ("roe", "roa", "gross_margin", "net_margin", "debt_to_asset", "operating_cashflow_ratio",
                  "revenue_growth", "net_profit_growth", "eps_growth", "cashflow_growth"):
            fundamentals[k] = None
            if k in quote:
                quote[k] = None
        fundamentals["source"] = "simulated_missing_partial"


def generate_full_stock_decision_and_plans(
    raw_symbol: str,
    market_hint: Optional[str] = None,
    total_capital: float = 1_000_000.0,
    planned_amount: Optional[float] = 250_000.0,
    horizon_days: int = 20,
    target_beta_partial: float = 0.35,
    available_margin: float = 300_000.0,
    max_single_weight: float = 0.25,
    max_risk_budget_pct: float = 12.0,
    allow_futures_or_short: bool = True,
    unified_benchmark: Optional[str] = None,
    beta_window: int = 120,
    custom_borrow_rate_pct: Optional[float] = None,
    existing_positions: Optional[List[Dict[str, Any]]] = None,
    existing_short_futures: Optional[List[Dict[str, Any]]] = None,
    existing_short_positions: Optional[List[Dict[str, Any]]] = None,
    cross_section_factor_override: Optional[Dict[str, Any]] = None,
    force_refresh: bool = False,
    allow_cache_on_outage: bool = False,
    simulate_missing_fundamentals: str = "none",
) -> Dict[str, Any]:
    """Unified Mode A Orchestrator with strict P0-01 / P0-03 / P0-04 / P1-05 invariants."""
    existing_positions = existing_positions or []
    existing_short_futures = existing_short_futures or []
    existing_short_positions = existing_short_positions or []

    # 1. Unified real market snapshot
    snap = data_hub.get_stock_snapshot(
        raw_symbol, market_hint=market_hint, include_fundamentals=True,
        force_refresh=force_refresh, allow_cache_on_outage=allow_cache_on_outage,
    )
    market = snap["market"]
    symbol = snap["symbol"]
    quote = dict(snap["quote"])
    fundamentals = dict(snap["fundamentals"])
    df = snap["ohlcv"]
    provenance = snap["provenance"]

    if simulate_missing_fundamentals in ("all", "partial"):
        _apply_simulated_missing_fundamentals(fundamentals, quote, simulate_missing_fundamentals)

    price = float(quote["price"])
    currency = quote.get("currency", "CNY" if market == "CN" else "USD")
    sector = quote.get("sector") or fundamentals.get("sector") or "综合"

    # 2. Market Regime
    regime = evaluate_market_regime(market, force_refresh=False, allow_cache_on_outage=allow_cache_on_outage)
    regime_linkage = regime["linkage"]

    # 3. Core Beta Matrix with LOCKED Unified Benchmark (P0-01!)
    beta_matrix = compute_stock_beta_matrix(
        symbol=symbol,
        market=market,
        stock_df=df,
        sector=sector,
        unified_benchmark=unified_benchmark,
        beta_window=beta_window,
        allow_cache_on_outage=allow_cache_on_outage,
    )
    ub_code = beta_matrix["unified_benchmark"] or ("000300" if market == "CN" else "SPY")
    ub_name = beta_matrix["unified_benchmark_name"] or ub_code
    stock_beta_ub = float(beta_matrix["stock_beta_to_unified"] if beta_matrix["stock_beta_to_unified"] is not None else 1.0)
    ub_date_range = beta_matrix.get("date_range") or "--"

    bench_df, _ = data_hub.get_ohlcv(ub_code, market_hint=market, is_index=(market == "CN"), days=320, allow_cache_on_outage=allow_cache_on_outage)

    # 4. Trend Analysis Engine
    trend = analyze_stock_trend(df, benchmark_df=bench_df)

    # 5. Strict Missing-Aware Multi-Factor Engine (P0-03!)
    raw_factors = extract_raw_factors(
        df=df,
        benchmark_df=bench_df,
        quote=quote,
        fundamentals=fundamentals,
        trading_days=MARKET_RULES[market]["trading_days_per_year"],
    )
    factors = cross_section_factor_override or score_single_stock_standalone(
        raw_factors, regime_tilts=regime_linkage.get("factor_tilts")
    )

    # 6. Forecast Engine (5d/20d/60d Purged Walk-Forward + OOS Calibration Gate)
    forecast = forecast_excess_returns(df, bench_df, market=market)

    # 7. Position Sizing Engine
    ann_vol_pct = float(factors["display_raw"].get("hist_vol_60d_pct") or 28.0)
    margin_reserve = min(available_margin, total_capital * 0.20) if allow_futures_or_short else 0.0
    score_for_sizing = float(factors["composite_score"]) if factors["composite_score"] is not None else 50.0
    sizing = calculate_single_stock_sizing(
        market=market,
        price=price,
        total_capital=total_capital,
        planned_amount=planned_amount,
        annual_vol_pct=ann_vol_pct,
        factor_score=score_for_sizing,
        max_single_weight=max_single_weight,
        max_risk_budget_pct=max_risk_budget_pct,
        regime_risk_multiplier=float(regime_linkage["risk_budget_multiplier"]),
        futures_margin_reserve=margin_reserve,
    )
    candidate_amt = float(sizing["candidate_amount"])

    # 8. Unified-Benchmark Portfolio Beta Impact (P0-01!)
    new_pos_entry = {"symbol": symbol, "market_value": candidate_amt, "beta": stock_beta_ub}
    portfolio_beta_impact = compute_portfolio_beta_impact(
        nav=total_capital,
        existing_positions=existing_positions,
        new_position=new_pos_entry,
        unified_benchmark=ub_code,
    )
    total_long_value = portfolio_beta_impact["after"]["gross_long"]
    total_long_nominal_beta_ub = portfolio_beta_impact["after"]["long_nominal_beta_exposure"]
    effective_long_beta_ub = (total_long_nominal_beta_ub / total_long_value) if total_long_value > 0 else stock_beta_ub

    # 9. Hedging Engines under EXACT SAME Unified Benchmark (P0-01 & P0-04!)
    if market == "CN":
        hedge_neutral = compute_cn_futures_hedge(
            portfolio_long_value=total_long_value,
            long_nominal_beta_unified=total_long_nominal_beta_ub,
            nav=total_capital,
            beta_matrix=beta_matrix,
            target_beta=0.0,
            available_margin=available_margin,
            horizon_days=horizon_days,
            existing_short_futures=existing_short_futures,
            stock_df=df,
            allow_futures=allow_futures_or_short,
        )
        hedge_partial = compute_cn_futures_hedge(
            portfolio_long_value=total_long_value,
            long_nominal_beta_unified=total_long_nominal_beta_ub,
            nav=total_capital,
            beta_matrix=beta_matrix,
            target_beta=target_beta_partial,
            available_margin=available_margin,
            horizon_days=horizon_days,
            existing_short_futures=existing_short_futures,
            stock_df=df,
            allow_futures=allow_futures_or_short,
        )
    else:
        hedge_neutral = compute_us_hedge_options(
            symbol=symbol,
            sector=sector,
            portfolio_long_value=total_long_value,
            long_nominal_beta_unified=total_long_nominal_beta_ub,
            nav=total_capital,
            stock_df=df,
            beta_matrix=beta_matrix,
            target_beta=0.0,
            available_margin=available_margin,
            horizon_days=horizon_days,
            allow_short=allow_futures_or_short,
            custom_borrow_rate_pct=custom_borrow_rate_pct,
            existing_short_positions=existing_short_positions,
        )
        hedge_partial = compute_us_hedge_options(
            symbol=symbol,
            sector=sector,
            portfolio_long_value=total_long_value,
            long_nominal_beta_unified=total_long_nominal_beta_ub,
            nav=total_capital,
            stock_df=df,
            beta_matrix=beta_matrix,
            target_beta=target_beta_partial,
            available_margin=available_margin,
            horizon_days=horizon_days,
            allow_short=allow_futures_or_short,
            custom_borrow_rate_pct=custom_borrow_rate_pct,
            existing_short_positions=existing_short_positions,
        )

    # 10. Strict Missing-Data-Aware Verdict & Evidence (P0-03 & P1-05!)
    comp_score = factors["composite_score"]
    fund_ok = bool(factors["fundamental_sufficient"])
    trend_code = trend["classification_code"]
    is_stale = bool(provenance.get("is_stale"))
    is_suspended = bool(quote.get("is_suspended"))
    is_st = bool(quote.get("is_st"))
    is_limit = bool(quote.get("is_limit_up") or quote.get("is_limit_down"))

    trend_bullish = trend_code in ("STRONG_UPTREND", "BREAKOUT_WATCH", "PULLBACK_WATCH")
    trend_bearish = trend_code in ("DOWNTREND", "WEAKENING")
    overheated = trend_code == "OVEREXTENDED_RISK"

    if is_stale or is_suspended or is_st:
        verdict = "数据不足" if is_stale else "暂不操作"
        verdict_code = "STALE_DATA" if is_stale else "NOT_ELIGIBLE"
    elif not fund_ok:
        # P0-03: Missing fundamental data -> STOP generating composite fundamental buy signal!
        verdict = "趋势观察" if trend_bullish else "数据不足"
        verdict_code = "TECHNICAL_ONLY"
    elif overheated:
        verdict = "暂不操作"
        verdict_code = "WAIT_OVERHEATED"
    elif (comp_score is not None and comp_score >= 62 and trend_bullish) or (comp_score is not None and comp_score >= 68 and not trend_bearish):
        verdict = "多头候选"
        verdict_code = "LONG_CANDIDATE"
    elif (comp_score is not None and comp_score >= 60 and trend_bearish) or (comp_score is not None and comp_score <= 42 and trend_bullish):
        verdict = "信号冲突"
        verdict_code = "SIGNAL_CONFLICT"
    else:
        verdict = "趋势观察"
        verdict_code = "WATCH"

    # Build STRICTLY EVIDENCE-GROUNDED "Why Watch" (<=3) and "Key Risks" (<=3) — NEVER fabricate fundamental praise!
    why_watch: List[str] = []
    key_risks: List[str] = []
    disp = factors["display_raw"]
    cats = factors["categories"]

    if trend_bullish:
        rm = trend["relative_performance"].get("residual_momentum_60d_pct")
        why_watch.append(f"技术趋势处于「{trend['classification']}」状态" + (f"，剔除市场Beta后60日残差动量 {rm:+.2f}%。" if rm is not None else "。"))
    if cats["momentum"]["score"] is not None and cats["momentum"]["score"] >= 60:
        why_watch.append(f"动量因子分位 {cats['momentum']['score']:.1f}/100（60日收益 {disp.get('ret_60d_pct')}%），中期走势相对靠前。")
    if disp.get("roe_pct") is not None and disp["roe_pct"] >= 15.0:
        why_watch.append(f"经审计财务质量支撑：ROE {disp['roe_pct']}%（来源：{raw_factors['meta']['fundamental_source']}，期间：{raw_factors['meta']['fundamental_period']}）。")
    if disp.get("revenue_growth_pct") is not None and disp["revenue_growth_pct"] >= 12.0 and len(why_watch) < 3:
        why_watch.append(f"营收同比增长 {disp['revenue_growth_pct']}%（真实财报数据支持成长判断）。")
    if disp.get("pe_ttm") is not None and 0 < disp["pe_ttm"] <= 20.0 and len(why_watch) < 3:
        why_watch.append(f"PE(TTM)={disp['pe_ttm']}x，估值处于相对合理区间。")
    if not why_watch:
        why_watch.append("当前尚无同时满足趋势与基本面共振的强多头证据，建议以观察为主。")

    if is_stale:
        key_risks.append(f"行情数据时效过期（最新日期 {provenance['quote_time']}），暂停生成新交易信号。")
    if not fund_ok:
        key_risks.append(f"财务基本面覆盖率仅 {factors['coverage_breakdown']['fundamental_coverage_pct']:.0f}%（缺失：{', '.join(factors['excluded_categories'])}），无法评估真实盈利质量与估值安全边际。")
    if overheated:
        key_risks.append(f"短期过热/高位乖离风险：RSI(14)={trend['indicators']['rsi14']}，距MA20偏离 {trend['price_trend']['dist_ma20_pct']:+.2f}%。")
    if ann_vol_pct >= 38.0:
        key_risks.append(f"个股60日年化波动率达 {ann_vol_pct:.1f}%，统一基准 {ub_code} Beta={stock_beta_ub:.2f}，弹性与回撤风险较大。")
    if disp.get("pe_ttm") is not None and disp["pe_ttm"] > 45.0:
        key_risks.append(f"静态估值偏高（PE={disp['pe_ttm']}x），业绩若不及预期易触发估值压缩。")
    if len(key_risks) < 3:
        key_risks.append(f"个股特质波动率 {disp.get('idio_vol_pct') or '--'}% 无法通过大盘对冲消除，需严守失效位 {trend['key_levels']['invalidation_reference']}。")
    why_watch = why_watch[:3]
    key_risks = key_risks[:3]

    # Signal validation status (P1-05 Screen 1 #6)
    hz_key = f"{horizon_days}d" if f"{horizon_days}d" in forecast["horizons"] else "20d"
    hz_fc = forecast["horizons"][hz_key]
    if is_stale:
        signal_validation_status = "当前无法判断"
    elif hz_fc["selected_model"] in ("INSUFFICIENT_HISTORY", "INSUFFICIENT_OOS"):
        signal_validation_status = "样本不足"
    elif hz_fc["calibrated"]:
        chosen_ic = hz_fc["oos_metrics"]["lgbm_ic"] if "LightGBM" in str(hz_fc["selected_model"]) else hz_fc["oos_metrics"]["linear_ic"]
        signal_validation_status = f"已通过指定样本外验证 ({hz_key}, RankIC={chosen_ic})"
    else:
        signal_validation_status = "尚未通过验证"

    # 11. Build 3 Standardized Comparable Trade Plans (Plan A / B / C) with UNIFIED BENCHMARK Stress Tests!
    ub_bm_info = beta_matrix["benchmarks"].get(ub_code, {})
    w_ub = (ub_bm_info.get("windows") or {}).get(f"{beta_window}d") or (ub_bm_info.get("windows") or {}).get("120d") or {}
    resid_vol_pct = float(w_ub.get("residual_vol_pct") or ann_vol_pct * 0.78)
    corr_ub = float(w_ub.get("correlation") or 0.55)
    oos_vr_ub = float((ub_bm_info.get("oos_hedge_test") or {}).get("oos_var_reduction_pct") or 0.0)

    def _build_plan(
        plan_id: str,
        title: str,
        subtitle: str,
        hedge_mode: str,
        hedge_res: Optional[Dict[str, Any]],
        target_b: float,
    ) -> Dict[str, Any]:
        short_eq_val = 0.0
        short_eq_beta = 1.0
        fut_val = 0.0
        fut_beta = 1.0
        sector_overlap = 0.0
        cost_incomplete = False
        exec_items_to_verify: List[str] = []

        if hedge_mode == "NONE" or hedge_res is None:
            inst_code = "无对冲工具"
            inst_name = "纯多头方向性持仓"
            inst_price = 0.0
            hedge_beta_ub = 0.0
            theo_qty = 0.0
            actual_qty = 0
            action_str = "不建立空头对冲"
            hedge_notional = 0.0
            short_nom_beta = 0.0
            margin_req = 0.0
            hedge_cost = 0.0
            res_nom_beta = total_long_nominal_beta_ub
            res_beta = res_nom_beta / max(1.0, total_capital)
            exp_vol = ann_vol_pct * (total_long_value / max(1.0, total_capital))

            math_ok = sizing["candidate_shares"] > 0
            cap_ok = sizing["candidate_shares"] > 0 and candidate_amt <= total_capital
            if is_stale or (not fund_ok and not math_ok):
                trade_status = "数据不足，无法判断"
            elif not cap_ok:
                trade_status = "数学可行，资金条件不足"
            else:
                trade_status = "数学可行，交易条件待确认"
                exec_items_to_verify.append("确认证券账户可用资金与限价委托价格")
            layers = {
                "math": {"passed": math_ok, "detail": f"纯多头方案，完整保留统一基准 {ub_code} Beta={res_beta:+.4f}"},
                "capital": {"passed": cap_ok, "detail": f"股票资金需求 {currency} {candidate_amt:,.0f} / 总资金 {total_capital:,.0f}"},
                "execution": {"confirmed": False, "detail": "不涉及融券或期货，但未直连实盘账户，需人工下单确认"},
            }
            infeas_reason = "行情过期，暂停生成新交易方案" if is_stale else (None if math_ok and cap_ok else "可用资金不足购买最小交易单位")
            feasible_flag = (not is_stale) and math_ok and cap_ok

        elif market == "CN":
            best = hedge_res.get("best_instrument")
            opt = best["recommended_option"] if best else None
            if best and opt and opt["total_short_lots"] > 0 and opt["feasible"]:
                inst_code = best["dominant_contract_code"]
                inst_name = f"{best['product_name']} ({best['index_name']})"
                inst_price = float(best["futures_price"])
                hedge_beta_ub = float(best["future_beta_to_unified"])
                theo_qty = best["theoretical_short_lots"]
                actual_qty = opt["total_short_lots"]
                action_str = f"卖出 {inst_code} {actual_qty} 手（{opt['action_text']}）"
                hedge_notional = float(opt["hedge_notional"])
                short_nom_beta = float(opt["short_nominal_beta_exposure"])
                margin_req = float(opt["margin_required_broker"])
                hedge_cost = float(opt["total_estimated_cost"])
                res_nom_beta = float(opt["residual_nominal_beta"])
                res_beta = float(opt["residual_nav_beta"])
                fut_val = hedge_notional
                fut_beta = hedge_beta_ub
                layers = opt["feasibility_layers"]
                trade_status = "数据不足，无法判断" if is_stale else opt["trade_status"]
                feasible_flag = (not is_stale) and (sizing["candidate_shares"] > 0) and opt["feasible"]
                infeas_reason = None if feasible_flag else "行情过期或资金不足"
                hedge_ratio_eff = min(1.0, short_nom_beta / max(1.0, total_long_nominal_beta_ub))
                exp_vol = float(np.sqrt(((1.0 - hedge_ratio_eff) * ann_vol_pct) ** 2 + (hedge_ratio_eff * resid_vol_pct) ** 2)) * (total_long_value / max(1.0, total_capital))
                exec_items_to_verify.extend([
                    f"核实中金所 {inst_code} 实际期货公司保证金率与可用保证金",
                    f"确认合约到期日 {best['expiry_date']}（剩 {best['days_to_expiry']} 天）及移仓成本",
                ])
            else:
                inst_code = best["dominant_contract_code"] if best else "IF/IH/IC/IM"
                inst_name = "无可行整数手期货对冲"
                inst_price = float(best["futures_price"]) if best else 0.0
                hedge_beta_ub = float(best["future_beta_to_unified"]) if best else 1.0
                theo_qty = best["theoretical_short_lots"] if best else 0.0
                actual_qty = 0
                action_str = "暂不建议开立期货对冲"
                hedge_notional = 0.0
                short_nom_beta = 0.0
                margin_req = 0.0
                hedge_cost = 0.0
                res_nom_beta = total_long_nominal_beta_ub
                res_beta = res_nom_beta / max(1.0, total_capital)
                exp_vol = ann_vol_pct * (total_long_value / max(1.0, total_capital))
                feasible_flag = False
                infeas_reason = hedge_res.get("infeasible_message") or "当前资金规模下没有合适的整数手对冲方案。"
                trade_status = "数据不足，无法判断" if is_stale else ("数学可行，资金条件不足" if available_margin < 150000 else "无法达到目标Beta")
                layers = {
                    "math": {"passed": False, "detail": infeas_reason},
                    "capital": {"passed": False, "detail": f"可用保证金 ¥{available_margin:,.0f} 不足以安全配平整数手合约"},
                    "execution": {"confirmed": False, "detail": "不可执行；请参见下方资金不足备选方案"},
                }
        else:
            best = hedge_res.get("best_instrument")
            if best and best.get("recommended_short_shares", 0) > 0:
                inst_code = best["instrument"]
                inst_name = f"{best['hedge_type_cn']} ({best['instrument_name']})"
                inst_price = float(best["instrument_price"])
                hedge_beta_ub = float(best["instrument_beta_to_unified"])
                theo_qty = best["theoretical_short_shares"]
                actual_qty = int(best["recommended_short_shares"])
                action_str = f"{best['action_text']}（借券：{best['borrow_status']}）"
                hedge_notional = float(best["short_notional"])
                short_nom_beta = float(best["short_nominal_beta_exposure"])
                margin_req = float(best["margin_estimate_reg_t"])
                hedge_cost = float(best["estimated_total_cost"])
                cost_incomplete = bool(best["cost_incomplete_due_to_unknown_borrow"])
                res_nom_beta = float(best["residual_nominal_beta"])
                res_beta = float(best["residual_nav_beta"])
                short_eq_val = hedge_notional
                short_eq_beta = hedge_beta_ub
                sector_overlap = float(best.get("sector_hedge_overlap", 0.15))
                layers = best["feasibility_layers"]
                trade_status = "数据不足，无法判断" if is_stale else best["trade_status"]
                feasible_flag = (not is_stale) and (sizing["candidate_shares"] > 0) and bool(best["feasible"])
                infeas_reason = None if feasible_flag else ("行情过期" if is_stale else layers["capital"]["detail"])
                oos_hv = best.get("oos_hedged_vol_pct") or resid_vol_pct
                hedge_ratio_eff = min(1.0, short_nom_beta / max(1.0, total_long_nominal_beta_ub))
                exp_vol = float((1.0 - hedge_ratio_eff) * ann_vol_pct + hedge_ratio_eff * oos_hv) * (total_long_value / max(1.0, total_capital))
                exec_items_to_verify.extend([
                    f"向美股券商核实 {inst_code} 实时借券资格（当前：{best['borrow_status']}）与年化借券费率",
                    f"确认Reg-T/组合保证金要求（当前按50%估算：${margin_req:,.0f}）及空头股息补偿",
                ])
            else:
                inst_code = ub_code
                inst_name = "未开启做空或无可交易股数"
                inst_price = 0.0
                hedge_beta_ub = 1.0
                theo_qty = 0.0
                actual_qty = 0
                action_str = "不可执行空头对冲"
                hedge_notional = 0.0
                short_nom_beta = 0.0
                margin_req = 0.0
                hedge_cost = 0.0
                res_nom_beta = total_long_nominal_beta_ub
                res_beta = res_nom_beta / max(1.0, total_capital)
                exp_vol = ann_vol_pct * (total_long_value / max(1.0, total_capital))
                feasible_flag = False
                infeas_reason = hedge_res.get("infeasible_message") or "未满足做空条件"
                trade_status = "数据不足，无法判断" if is_stale else "无法达到目标Beta"
                layers = {
                    "math": {"passed": False, "detail": infeas_reason},
                    "capital": {"passed": True, "detail": "--"},
                    "execution": {"confirmed": False, "detail": infeas_reason},
                }

        total_cost = round(sizing["estimated_entry_cost"] + hedge_cost, 2)
        cost_pct = total_cost / max(1.0, candidate_amt) * 100.0

        # P0-01: UNIFIED-BENCHMARK 3-CLASS STRESS TEST (same benchmark across ALL legs!)
        st = run_stress_tests(
            nav=total_capital,
            long_equity_value=total_long_value,
            equity_beta=effective_long_beta_ub,
            short_etf_or_stock_value=short_eq_val,
            short_beta=short_eq_beta,
            futures_short_notional=fut_val,
            futures_beta=fut_beta,
            available_margin_cash=available_margin,
            market=market,
            unified_benchmark=ub_code,
            currency=currency,
            holding_and_trading_cost=total_cost,
            sector_hedge_overlap=sector_overlap,
        )
        pure_up_10 = next(s for s in st["pure_market_shocks"] if "+10%" in s["scenario"])
        pure_dn_10 = next(s for s in st["pure_market_shocks"] if "-10%" in s["scenario"])
        idio_dn_15 = next(s for s in st["idiosyncratic_sector_shocks"] if "-15%" in s["scenario"])

        gross_leverage = round((total_long_value + hedge_notional) / max(1.0, total_capital), 3)
        cash_reserve = round(max(0.0, total_capital - candidate_amt - margin_req), 2)

        # P0-04 Final Trade Checklist
        checklist = {
            "stock_long": {
                "symbol": symbol, "name": quote.get("name", symbol),
                "shares": sizing["candidate_shares"], "reference_price": price,
                "notional_amount": candidate_amt, "currency": currency,
            },
            "hedge_short": {
                "instrument_code": inst_code, "instrument_name": inst_name,
                "qty": actual_qty, "unit": "手" if (market == "CN" and actual_qty > 0) else "股",
                "reference_price": round(inst_price, 4), "notional_amount": round(hedge_notional, 2),
                "currency": currency,
            },
            "capital_summary": {
                "currency": currency,
                "stock_capital_required": candidate_amt,
                "margin_estimate": round(margin_req, 2),
                "cash_reserve_remaining": cash_reserve,
                "estimated_known_cost": total_cost,
                "cost_incomplete_due_to_unknown_borrow": cost_incomplete,
            },
            "risk_summary": {
                "unified_benchmark": ub_code,
                "beta_window": beta_window,
                "date_range": ub_date_range,
                "pre_hedge_nav_beta": portfolio_beta_impact["after"]["portfolio_nav_beta"],
                "post_hedge_nav_beta": round(res_beta, 4),
                "residual_nominal_beta": round(res_nom_beta, 2),
                "pure_market_up_10pct_pnl": pure_up_10["total_pnl"],
                "pure_market_down_10pct_pnl": pure_dn_10["total_pnl"],
                "stock_idio_down_15pct_pnl": idio_dn_15["total_pnl"],
            },
            "execution_verification": {
                "trade_status": trade_status,
                "data_fresh": not is_stale,
                "no_auto_execution": True,
                "items_user_must_verify": exec_items_to_verify,
            },
        }

        return {
            "plan_id": plan_id,
            "title": title,
            "subtitle": subtitle,
            "feasible": feasible_flag,
            "trade_status": trade_status,
            "feasibility_layers": layers,
            "infeasible_reason": infeas_reason,
            "matches_user_goal_label": None,  # set below without claiming "最佳"
            "unified_benchmark": ub_code,
            "beta_window": beta_window,
            "data_date_range": ub_date_range,
            "target_beta": target_b,
            "capital_required": round(candidate_amt + margin_req, 2),
            "stock_leg": {
                "symbol": symbol,
                "name": quote.get("name", symbol),
                "reference_price": price,
                "stock_beta_to_unified": round(stock_beta_ub, 4),
                "candidate_shares": sizing["candidate_shares"],
                "candidate_amount": candidate_amt,
                "long_nominal_beta_exposure": round(total_long_nominal_beta_ub, 2),
                "weight_pct": sizing["weight_of_total_capital_pct"],
                "entry_zone": [trend["key_levels"]["support_reference"], round(price * 1.015, 2)],
                "invalidation_price": trend["key_levels"]["invalidation_reference"],
                "horizon_days": horizon_days,
            },
            "hedge_leg": {
                "instrument_code": inst_code,
                "instrument_name": inst_name,
                "reference_price": round(inst_price, 4),
                "hedge_beta_to_unified": round(hedge_beta_ub, 4),
                "direction": "SHORT" if actual_qty > 0 else "NONE",
                "theoretical_qty": theo_qty,
                "actual_integer_qty": actual_qty,
                "action_summary": action_str,
                "hedge_notional": round(hedge_notional, 2),
                "short_nominal_beta_exposure": round(short_nom_beta, 2),
                "margin_required": round(margin_req, 2),
                "estimated_hedge_cost": round(hedge_cost, 2),
                "cost_incomplete_due_to_unknown_borrow": cost_incomplete,
            },
            "risk_metrics": {
                "unified_benchmark": ub_code,
                "pre_hedge_nav_beta": portfolio_beta_impact["after"]["portfolio_nav_beta"],
                "post_hedge_nav_beta": round(res_beta, 4),
                "residual_nominal_beta": round(res_nom_beta, 2),
                "residual_vol_pct": round(exp_vol, 2),
                "market_correlation": round(corr_ub, 3),
                "oos_variance_reduction_pct": round(oos_vr_ub, 2) if actual_qty > 0 else 0.0,
                "gross_leverage": gross_leverage,
                "sector_exposure": sector,
                "total_estimated_cost": total_cost,
                "cost_pct_of_trade": round(cost_pct, 3),
                "cost_incomplete_due_to_unknown_borrow": cost_incomplete,
                # Strictly Pure Market ±10% (guaranteed ≈ 0 when post_hedge_nav_beta ≈ 0!)
                "pure_market_up_10pct_pnl": pure_up_10["total_pnl"],
                "pure_market_down_10pct_pnl": pure_dn_10["total_pnl"],
                "pure_market_down_10pct_pct": pure_dn_10["total_pnl_pct_nav"],
                "stock_idio_down_15pct_pnl": idio_dn_15["total_pnl"],
                # Back-compat keys now strictly Pure Market (no more mixed bug!)
                "stress_crash_10pct_pnl": pure_dn_10["total_pnl"],
                "stress_crash_10pct_pct": pure_dn_10["total_pnl_pct_nav"],
                "stress_rally_10pct_pnl": pure_up_10["total_pnl"],
                "stress_rally_10pct_margin_call": pure_up_10["margin_call_risk"],
            },
            "stress_test_full": st,
            "final_trade_checklist": checklist,
        }

    plan_a = _build_plan("PLAN_A", "方案A：不对冲", "保留全部个股方向性收益与统一基准Beta风险", "NONE", None, portfolio_beta_impact["after"]["portfolio_nav_beta"])
    plan_b = _build_plan("PLAN_B", "方案B：部分对冲", f"保留部分方向性敞口（目标组合Beta ≈ {target_beta_partial:.2f}）", "PARTIAL", hedge_partial, target_beta_partial)
    plan_c = _build_plan("PLAN_C", "方案C：接近Beta中性", f"以 {ub_code} 为统一基准剥离系统性市场波动（目标Beta ≈ 0.00）", "NEUTRAL", hedge_neutral, 0.0)

    # Mark "更符合当前设定目标" ONLY if mathematically + capital feasible (never claim unconditionally "最佳")
    if plan_c["feasible"]:
        plan_c["matches_user_goal_label"] = "更符合当前设定目标（Beta中性）"
    elif plan_b["feasible"]:
        plan_b["matches_user_goal_label"] = "更符合当前设定目标（资金可行部分对冲）"
    elif plan_a["feasible"]:
        plan_a["matches_user_goal_label"] = "当前资金/权限下唯一可执行方向方案（注意：非Beta中性）"

    plans = [plan_a, plan_b, plan_c]

    # 12. Strict P0-04 Feasibility Checklist (NEVER mark UNCONFIRMED borrow as passed!)
    near_expiry_flag = bool(market == "CN" and hedge_neutral.get("best_instrument") and hedge_neutral["best_instrument"].get("near_expiry_warning"))
    us_best = hedge_neutral.get("best_instrument") if market == "US" else None
    us_borrow_confirmed = bool(us_best and us_best["feasibility_layers"]["execution"]["confirmed"])

    feasibility_checks = [
        {"item": "行情数据时效性", "passed": not is_stale, "status": "通过" if not is_stale else "未通过",
         "detail": f"最新行情时间 {provenance['quote_time']}（来源：{provenance['source']}）"},
        {"item": "基本面因子覆盖率", "passed": fund_ok, "status": "通过" if fund_ok else "数据不足",
         "detail": f"基本面覆盖率 {factors['coverage_breakdown']['fundamental_coverage_pct']:.0f}%，综合覆盖率 {factors['data_coverage_pct']:.0f}%"},
        {"item": "资金与最小交易单位", "passed": sizing["candidate_shares"] > 0, "status": "通过" if sizing["candidate_shares"] > 0 else "不足",
         "detail": f"候选买入 {sizing['candidate_shares']} 股（{currency} {candidate_amt:,.0f}）"},
        {"item": "停牌 / ST / 涨跌停状态", "passed": not (is_suspended or is_st or is_limit),
         "status": "通过" if not (is_suspended or is_st or is_limit) else "限制",
         "detail": "交易状态正常" if not (is_suspended or is_st or is_limit) else "存在ST、停牌或涨跌停限制"},
        {"item": "对冲数学与资金可行性", "passed": bool(hedge_neutral.get("feasible")),
         "status": "通过" if hedge_neutral.get("feasible") else "不可行",
         "detail": f"统一基准 {ub_code} 下存在满足保证金的对冲工具" if hedge_neutral.get("feasible") else (hedge_neutral.get("infeasible_message") or "未满足对冲条件")},
        {"item": "实际交易条件（借券/期货权限/到期）",
         "passed": (False if market == "US" and not us_borrow_confirmed else (False if market == "CN" else True)),
         "status": ("已确认" if (market == "US" and us_borrow_confirmed) else "待确认"),
         "detail": (
             f"借券状态={us_best['borrow_status']}，费率={us_best['borrow_fee_display']}（未接入实盘券商融券池，不得视为已确认）"
             if (market == "US" and us_best)
             else ("合约距到期≤7天且未连接实盘期货账户，需核实移仓与保证金" if near_expiry_flag else "未连接实盘期货账户，下单前须核实期货公司保证金率与合约流动性")
         )},
    ]

    # 13. Strictly Grounded Plain-Chinese Rationale (P0-03 safe!)
    if fund_ok:
        consistency_text = f"基本面覆盖率 {factors['coverage_breakdown']['fundamental_coverage_pct']:.0f}%，综合因子分 {comp_score}/100，当前技术趋势「{trend['classification']}」。"
    else:
        consistency_text = "当前仅完成技术面分析，暂无足够基本面数据支持综合判断。"

    overheat_risk = (
        "存在显著短期过热/高位乖离风险，切勿追高，建议等待回踩均线或缩量整理。"
        if overheated
        else (f"静态PE={disp['pe_ttm']}x 处于较高区间，需防范估值压缩风险。" if (disp.get("pe_ttm") and disp["pe_ttm"] > 45)
              else ("估值数据缺失，无法评估当前估值高低。" if disp.get("pe_ttm") is None else "当前未见极端短期过热或显著估值泡沫警示。"))
    )

    best_h_name = (
        f"{hedge_neutral['best_instrument']['dominant_contract_code']} ({hedge_neutral['best_instrument']['index_name']})"
        if (market == "CN" and hedge_neutral.get("best_instrument"))
        else (hedge_neutral["best_instrument"]["instrument"] if hedge_neutral.get("best_instrument") else "暂不可用")
    )

    rationale_cn = {
        "why_watch": " ".join(why_watch),
        "why_outperform": f"统一基准 {ub_code}（{beta_window}日窗口）下，个股Beta={stock_beta_ub:.2f}，近60日残差动量={trend['relative_performance'].get('residual_momentum_60d_pct')}%；{consistency_text}",
        "why_this_hedge": (
            f"在锁定统一市场基准 {ub_code} 下，{best_h_name} 综合样本外波动降幅与流动性的匹配度最高（注意：实盘执行前须确认借券/期货交易条件）。"
            if hedge_neutral.get("feasible")
            else f"{str(hedge_neutral.get('infeasible_message') or '当前条件暂不适合强制对冲').rstrip('。')}，请参考方案A或备选组合思路。"
        ),
        "invalidation_conditions": [
            f"价格有效跌破技术失效参考位 {trend['key_levels']['invalidation_reference']}（基于MA60与2×ATR客观计算，不保证止损成交价）。",
            f"统一基准 {ub_code} 滚动Beta偏离超过 ±0.25 或对冲相关性明显下降。",
            f"达到预设观察周期（{horizon_days}个交易日）而相对基准超额收益未兑现，或最新财报/业绩指引证伪原假设。",
        ],
    }

    # P1-05 Structured 5-Screen Decision Payload
    decision_overview = {
        "symbol": symbol,
        "name": quote.get("name", symbol),
        "market": market,
        "sector": sector,
        "currency": currency,
        "price": price,
        "change": quote.get("change"),
        "change_pct": quote.get("change_pct"),
        "quote_time": provenance["quote_time"],
        "data_source": provenance["source"],
        "is_stale": is_stale,
        "verdict_label": verdict,
        "verdict_code": verdict_code,
        "why_watch": why_watch,
        "key_risks": key_risks,
        "suggested_horizon_days": horizon_days,
        "signal_validation_status": signal_validation_status,
        "fundamental_sufficient": fund_ok,
        "technical_only_notice": factors.get("technical_only_notice"),
        "unified_benchmark": ub_code,
        "unified_benchmark_name": ub_name,
    }

    monitoring_and_exit = {
        "original_thesis": why_watch,
        "thesis_still_valid": (not is_stale) and (not trend_bearish) and (not overheated),
        "trend_state": trend["classification"],
        "beta_drift_state": ub_bm_info.get("beta_drift", "稳定"),
        "exit_rules": [
            {"id": "price_invalidation", "label": "价格趋势失效线", "threshold": trend["key_levels"]["invalidation_reference"], "rule": f"收盘价跌破 {currency} {trend['key_levels']['invalidation_reference']}（MA60 / 2×ATR）触发复核"},
            {"id": "beta_drift", "label": "Beta漂移监控", "threshold": round(stock_beta_ub, 2), "rule": f"相对 {ub_code} 的60日Beta相对当前值({stock_beta_ub:.2f})漂移超 ±0.25 时重算对冲"},
            {"id": "time_stop", "label": "持仓周期复核", "threshold": f"{horizon_days}个交易日", "rule": f"持有满 {horizon_days} 个交易日若相对 {ub_code} 超额收益为负则评估退出"},
            {"id": "fundamental_event", "label": "财报/基本面事件", "threshold": "财报窗口", "rule": "财报业绩或指引不及预期时，立即重新拉取财务数据并复核原逻辑"},
        ],
    }

    return {
        "market": market,
        "symbol": symbol,
        "currency": currency,
        "unified_benchmark": ub_code,
        "beta_window": beta_window,
        "quote": quote,
        "fundamentals": fundamentals,
        "provenance": provenance,
        "market_regime": {
            "regime": regime["regime"],
            "risk_appetite_score": regime["risk_appetite_score"],
            "guidance": regime_linkage["guidance"],
            "risk_budget_multiplier": regime_linkage["risk_budget_multiplier"],
        },
        "decision_overview": decision_overview,
        "monitoring_and_exit": monitoring_and_exit,
        "verdict": {
            "label": verdict,
            "code": verdict_code,
            "consistency": consistency_text,
            "overheat_risk": overheat_risk,
            "no_action_recommended": is_stale or (not any(p["feasible"] for p in plans)) or verdict_code in ("NOT_ELIGIBLE", "WAIT_OVERHEATED", "STALE_DATA"),
        },
        "trend": trend,
        "factors": factors,
        "forecast": forecast,
        "beta_matrix": beta_matrix,
        "portfolio_beta_impact": portfolio_beta_impact,
        "sizing": sizing,
        "hedge_analysis_neutral": hedge_neutral,
        "hedge_analysis_partial": hedge_partial,
        "plans": plans,
        "feasibility_checks": feasibility_checks,
        "rationale_cn": rationale_cn,
    }
