"""Sections 10, 16, 17: Complete Decision Workbench & Trade Plan Generator.

Produces unified analysis + Plan A (Unhedged), Plan B (Partial Hedge), Plan C (Near Beta-Neutral)
under identical symbol, quote timestamp, and risk metrics, with explicit feasibility checks
and plain-Chinese rationale.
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
    existing_positions: Optional[List[Dict[str, Any]]] = None,
    existing_short_futures: Optional[List[Dict[str, Any]]] = None,
    cross_section_factor_override: Optional[Dict[str, Any]] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Mode A End-to-End Orchestrator: from real quote to 3 comparable hedged trade plans."""
    existing_positions = existing_positions or []
    existing_short_futures = existing_short_futures or []

    # 1. Unified real market snapshot (raises MarketDataUnavailableError if live data unavailable)
    snap = data_hub.get_stock_snapshot(raw_symbol, market_hint=market_hint, include_fundamentals=True, force_refresh=force_refresh)
    market = snap["market"]
    symbol = snap["symbol"]
    quote = snap["quote"]
    fundamentals = snap["fundamentals"]
    df = snap["ohlcv"]
    provenance = snap["provenance"]
    price = float(quote["price"])
    currency = quote.get("currency", "CNY" if market == "CN" else "USD")
    sector = quote.get("sector") or fundamentals.get("sector") or "综合"

    # 2. Market Regime Engine (linked to factor weights & risk budget)
    regime = evaluate_market_regime(market, force_refresh=False)
    regime_linkage = regime["linkage"]

    # Primary benchmark series for trend / factors / forecast
    primary_bm_code = "000300" if market == "CN" else "SPY"
    bench_df, _ = data_hub.get_ohlcv(primary_bm_code, market_hint=market, is_index=(market == "CN"), days=320)

    # 3. Trend Analysis Engine
    trend = analyze_stock_trend(df, benchmark_df=bench_df)

    # 4. Multi-Factor Engine
    raw_factors = extract_raw_factors(
        df=df,
        benchmark_df=bench_df,
        quote=quote,
        fundamentals=fundamentals,
        trading_days=MARKET_RULES[market]["trading_days_per_year"],
    )
    if cross_section_factor_override:
        factors = cross_section_factor_override
    else:
        factors = score_single_stock_standalone(raw_factors, regime_tilts=regime_linkage.get("factor_tilts"))

    # 5. Forecast Engine (5d / 20d / 60d Purged Walk-Forward + LightGBM OOS gate)
    forecast = forecast_excess_returns(df, bench_df, market=market)

    # 6. Core Beta Engine (60/120/252d OLS across all benchmarks)
    beta_matrix = compute_stock_beta_matrix(symbol, market, df, sector=sector)
    primary_beta = float(beta_matrix["primary_beta"])

    # 7. Position Sizing Engine
    ann_vol_pct = float(factors["display_raw"].get("hist_vol_60d_pct") or 28.0)
    # Reserve margin only if futures/shorting enabled
    margin_reserve = min(available_margin, total_capital * 0.20) if allow_futures_or_short else 0.0
    sizing = calculate_single_stock_sizing(
        market=market,
        price=price,
        total_capital=total_capital,
        planned_amount=planned_amount,
        annual_vol_pct=ann_vol_pct,
        factor_score=factors["composite_score"],
        max_single_weight=max_single_weight,
        max_risk_budget_pct=max_risk_budget_pct,
        regime_risk_multiplier=float(regime_linkage["risk_budget_multiplier"]),
        futures_margin_reserve=margin_reserve,
    )
    candidate_amt = float(sizing["candidate_amount"])

    # 8. Portfolio Beta Impact (existing holdings + this new stock)
    new_pos_entry = {"symbol": symbol, "market_value": candidate_amt, "beta": primary_beta}
    portfolio_beta_impact = compute_portfolio_beta_impact(
        nav=total_capital,
        existing_positions=existing_positions,
        new_position=new_pos_entry,
    )
    total_long_for_hedge = portfolio_beta_impact["after"]["gross_long"]

    # 9. Hedging Calculation for Plan B (Partial Hedge) & Plan C (Near Beta-Neutral)
    if market == "CN":
        hedge_neutral = compute_cn_futures_hedge(
            portfolio_long_value=total_long_for_hedge,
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
            portfolio_long_value=total_long_for_hedge,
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
            portfolio_long_value=total_long_for_hedge,
            nav=total_capital,
            stock_df=df,
            beta_matrix=beta_matrix,
            target_beta=0.0,
            horizon_days=horizon_days,
            allow_short=allow_futures_or_short,
        )
        hedge_partial = compute_us_hedge_options(
            symbol=symbol,
            sector=sector,
            portfolio_long_value=total_long_for_hedge,
            nav=total_capital,
            stock_df=df,
            beta_matrix=beta_matrix,
            target_beta=target_beta_partial,
            horizon_days=horizon_days,
            allow_short=allow_futures_or_short,
        )

    # 10. Overall Verdict & Consistency Check (Section 10 & 16)
    comp_score = factors["composite_score"]
    trend_code = trend["classification_code"]
    is_stale = bool(provenance.get("is_stale"))
    is_suspended = bool(quote.get("is_suspended"))
    is_st = bool(quote.get("is_st"))
    is_limit = bool(quote.get("is_limit_up") or quote.get("is_limit_down"))

    fundamental_avg = float(np.mean([
        factors["categories"]["quality"]["score"],
        factors["categories"]["valuation"]["score"],
        factors["categories"]["growth"]["score"],
    ]))
    trend_bullish = trend_code in ("STRONG_UPTREND", "BREAKOUT_WATCH", "PULLBACK_WATCH")
    trend_bearish = trend_code in ("DOWNTREND", "WEAKENING")
    overheated = trend_code == "OVEREXTENDED_RISK"

    if is_stale or is_suspended or is_st:
        verdict = "不满足条件"
        verdict_code = "NOT_ELIGIBLE"
    elif overheated and fundamental_avg < 45:
        verdict = "暂时观察"
        verdict_code = "WAIT_OVERHEATED"
    elif (comp_score >= 62 and trend_bullish) or (comp_score >= 68 and not trend_bearish):
        verdict = "多头候选"
        verdict_code = "LONG_CANDIDATE"
    elif comp_score <= 35 and trend_bearish:
        verdict = "空头候选" if market == "US" else "暂时观察"
        verdict_code = "SHORT_CANDIDATE" if market == "US" else "WAIT_WEAK"
    elif (comp_score >= 60 and trend_bearish) or (comp_score <= 42 and trend_bullish):
        verdict = "信号冲突"
        verdict_code = "SIGNAL_CONFLICT"
    else:
        verdict = "暂时观察"
        verdict_code = "WATCH"

    consistency_text = (
        "基本面与价格趋势形成共振（基本面均分 %.1f，趋势状态：%s）。" % (fundamental_avg, trend["classification"])
        if ((fundamental_avg >= 55 and trend_bullish) or (fundamental_avg < 45 and trend_bearish))
        else "基本面与技术趋势存在分歧（基本面均分 %.1f，趋势状态：%s），建议降低初始仓位或等待回踩确认。" % (fundamental_avg, trend["classification"])
    )
    overheat_risk = (
        "存在显著短期过热/高位乖离风险，切勿追高，建议等待回踩均线或缩量整理。"
        if overheated
        else ("估值处于偏高区间，需严防业绩不及预期导致的估值压缩。" if factors["categories"]["valuation"]["score"] < 30 else "当前未见极端过热或估值泡沫警示。")
    )

    # 11. Build 3 Standardized Comparable Trade Plans (Plan A / B / C)
    bm_info_primary = beta_matrix["benchmarks"].get(beta_matrix["primary_benchmark"] or "", {})
    w120 = (bm_info_primary.get("windows") or {}).get("120d") or (bm_info_primary.get("windows") or {}).get("60d") or {}
    resid_vol_pct = float(w120.get("residual_vol_pct") or ann_vol_pct * 0.78)
    corr_primary = float(w120.get("correlation") or 0.55)
    oos_vr_primary = float((bm_info_primary.get("oos_hedge_test") or {}).get("oos_var_reduction_pct") or 0.0)

    def _build_plan_card(
        plan_id: str,
        title: str,
        subtitle: str,
        hedge_mode: str,
        hedge_res: Optional[Dict[str, Any]],
        target_b: float,
    ) -> Dict[str, Any]:
        if hedge_mode == "NONE" or hedge_res is None:
            hedge_notional = 0.0
            margin_req = 0.0
            hedge_cost = 0.0
            res_beta = portfolio_beta_impact["after"]["portfolio_nav_beta"]
            exp_vol = ann_vol_pct * (total_long_for_hedge / max(1.0, total_capital))
            inst_code = "无对冲工具"
            inst_name = "纯多头方向性持仓"
            theo_qty = 0.0
            actual_qty = 0
            action_str = "不建立空头对冲"
            feasible = (not is_stale) and (not is_suspended) and (sizing["candidate_shares"] > 0)
            infeas_reason = "数据过期或停牌，暂不建议操作" if not feasible else None
            fut_notional_for_stress = 0.0
            short_eq_for_stress = 0.0
            short_b_stress = 1.0
        elif market == "CN":
            best = hedge_res.get("best_instrument")
            opt = best["recommended_option"] if best else None
            if best and opt and opt["total_short_lots"] > 0 and opt["feasible"]:
                inst_code = best["dominant_contract_code"]
                inst_name = f"{best['product_name']} ({best['index_name']})"
                theo_qty = best["theoretical_short_lots"]
                actual_qty = opt["total_short_lots"]
                action_str = f"卖出 {inst_code} {actual_qty} 手（{opt['action_text']}）"
                hedge_notional = opt["hedge_notional"]
                margin_req = opt["margin_required_broker"]
                hedge_cost = opt["total_estimated_cost"]
                res_beta = opt["residual_nav_beta"]
                # Blended hedged vol approximation
                hedge_ratio_eff = min(1.0, hedge_notional / max(1.0, total_long_for_hedge * primary_beta))
                exp_vol = float(np.sqrt(
                    ((1.0 - hedge_ratio_eff) * ann_vol_pct) ** 2 + (hedge_ratio_eff * resid_vol_pct) ** 2
                )) * (total_long_for_hedge / max(1.0, total_capital))
                feasible = (not is_stale) and (not is_suspended) and (sizing["candidate_shares"] > 0)
                infeas_reason = None
                fut_notional_for_stress = hedge_notional
                short_eq_for_stress = 0.0
                short_b_stress = 1.0
            else:
                inst_code = best["dominant_contract_code"] if best else "IF/IH/IC/IM"
                inst_name = "无可行整数手期货对冲"
                theo_qty = best["theoretical_short_lots"] if best else 0.0
                actual_qty = 0
                action_str = "暂不建议开立期货对冲"
                hedge_notional = 0.0
                margin_req = 0.0
                hedge_cost = 0.0
                res_beta = portfolio_beta_impact["after"]["portfolio_nav_beta"]
                exp_vol = ann_vol_pct * (total_long_for_hedge / max(1.0, total_capital))
                feasible = False
                infeas_reason = hedge_res.get("infeasible_message") or "当前资金规模下没有合适的整数手对冲方案。"
                fut_notional_for_stress = 0.0
                short_eq_for_stress = 0.0
                short_b_stress = 1.0
        else:
            best = hedge_res.get("best_instrument")
            if best and best.get("feasible") and best["recommended_short_shares"] > 0:
                inst_code = best["instrument"]
                inst_name = f"{best['hedge_type_cn']} ({best['instrument_name']})"
                theo_qty = round(best["short_notional"] / max(0.01, best["instrument_price"]), 2)
                actual_qty = best["recommended_short_shares"]
                action_str = f"卖空 {inst_code} {actual_qty} 股（借券状态：{best['borrow_status']}）"
                hedge_notional = best["short_notional"]
                margin_req = best["margin_estimate_reg_t"]
                hedge_cost = best["estimated_total_cost"]
                res_beta = best["residual_nav_beta"]
                oos_hv = best.get("oos_hedged_vol_pct") or resid_vol_pct
                hedge_ratio_eff = min(1.0, hedge_notional * best["instrument_beta_to_spy"] / max(1.0, total_long_for_hedge * primary_beta))
                exp_vol = float((1.0 - hedge_ratio_eff) * ann_vol_pct + hedge_ratio_eff * oos_hv) * (total_long_for_hedge / max(1.0, total_capital))
                feasible = (not is_stale) and (sizing["candidate_shares"] > 0)
                infeas_reason = None
                fut_notional_for_stress = 0.0
                short_eq_for_stress = hedge_notional
                short_b_stress = float(best["instrument_beta_to_spy"])
            else:
                inst_code = "SPY/Sector ETF"
                inst_name = "未开启做空或无可交易股数"
                theo_qty = 0.0
                actual_qty = 0
                action_str = "不可执行空头对冲"
                hedge_notional = 0.0
                margin_req = 0.0
                hedge_cost = 0.0
                res_beta = portfolio_beta_impact["after"]["portfolio_nav_beta"]
                exp_vol = ann_vol_pct * (total_long_for_hedge / max(1.0, total_capital))
                feasible = False
                infeas_reason = hedge_res.get("infeasible_message") or "未满足做空条件"
                fut_notional_for_stress = 0.0
                short_eq_for_stress = 0.0
                short_b_stress = 1.0

        # Quick stress test snapshot for -10% market crash & +10% rally
        st = run_stress_tests(
            nav=total_capital,
            long_equity_value=total_long_for_hedge,
            equity_beta=primary_beta,
            short_etf_or_stock_value=short_eq_for_stress,
            short_beta=short_b_stress,
            futures_short_notional=fut_notional_for_stress,
            available_margin_cash=available_margin,
            market=market,
        )
        crash_10 = next((s for s in st["theoretical_scenarios"] if "-10%" in s["scenario"]), st["worst_case_summary"])
        rally_10 = next((s for s in st["theoretical_scenarios"] if "+10%" in s["scenario"]), st["theoretical_scenarios"][0])
        total_cost = round(sizing["estimated_entry_cost"] + hedge_cost, 2)
        gross_leverage = round((total_long_for_hedge + hedge_notional) / max(1.0, total_capital), 3)

        # Cost vs potential alpha check (never claim an edge if cost exceeds plausible relative edge)
        hz_fc = forecast["horizons"].get(f"{horizon_days}d") or forecast["horizons"].get("20d")
        est_alpha_pct = hz_fc.get("expected_excess_return_pct")
        cost_pct = total_cost / max(1.0, candidate_amt) * 100.0
        cost_warning = None
        if est_alpha_pct is not None and est_alpha_pct < cost_pct:
            cost_warning = f"样本外预期超额收益({est_alpha_pct:+.2f}%)不足以覆盖预估交易与对冲成本({cost_pct:.2f}%)，建议暂不操作。"

        return {
            "plan_id": plan_id,
            "title": title,
            "subtitle": subtitle,
            "feasible": feasible and (cost_warning is None),
            "infeasible_reason": infeas_reason or cost_warning,
            "target_beta": target_b,
            "capital_required": round(candidate_amt + margin_req, 2),
            "stock_leg": {
                "symbol": symbol,
                "name": quote.get("name", symbol),
                "reference_price": price,
                "candidate_shares": sizing["candidate_shares"],
                "candidate_amount": candidate_amt,
                "weight_pct": sizing["weight_of_total_capital_pct"],
                "entry_zone": [trend["key_levels"]["support_reference"], round(price * 1.015, 2)],
                "invalidation_price": trend["key_levels"]["invalidation_reference"],
                "horizon_days": horizon_days,
            },
            "hedge_leg": {
                "instrument_code": inst_code,
                "instrument_name": inst_name,
                "direction": "SHORT" if actual_qty > 0 else "NONE",
                "theoretical_qty": theo_qty,
                "actual_integer_qty": actual_qty,
                "action_summary": action_str,
                "hedge_notional": round(hedge_notional, 2),
                "margin_required": round(margin_req, 2),
                "estimated_hedge_cost": round(hedge_cost, 2),
            },
            "risk_metrics": {
                "pre_hedge_nav_beta": portfolio_beta_impact["after"]["portfolio_nav_beta"],
                "post_hedge_nav_beta": round(res_beta, 4),
                "residual_vol_pct": round(exp_vol, 2),
                "market_correlation": round(corr_primary, 3),
                "oos_variance_reduction_pct": round(oos_vr_primary, 2) if actual_qty > 0 else 0.0,
                "gross_leverage": gross_leverage,
                "sector_exposure": sector,
                "total_estimated_cost": total_cost,
                "cost_pct_of_trade": round(cost_pct, 3),
                "stress_crash_10pct_pnl": crash_10["total_pnl"],
                "stress_crash_10pct_pct": crash_10["total_pnl_pct_nav"],
                "stress_rally_10pct_pnl": rally_10["total_pnl"],
                "stress_rally_10pct_margin_call": rally_10["margin_call_risk"],
            },
        }

    plan_a = _build_plan_card("PLAN_A", "方案A：不对冲", "保留全部个股方向性收益与大盘Beta风险", "NONE", None, portfolio_beta_impact["after"]["portfolio_nav_beta"])
    plan_b = _build_plan_card("PLAN_B", "方案B：部分对冲", f"保留部分方向性敞口（目标组合Beta ≈ {target_beta_partial:.2f}）", "PARTIAL", hedge_partial, target_beta_partial)
    plan_c = _build_plan_card("PLAN_C", "方案C：接近Beta中性", "尽量剥离大盘系统性波动，聚焦个股相对超额收益（目标Beta ≈ 0.00）", "NEUTRAL", hedge_neutral, 0.0)

    plans = [plan_a, plan_b, plan_c]

    # 12. Feasibility Checklist (Section 16.6)
    near_expiry_flag = False
    if market == "CN" and hedge_neutral.get("best_instrument"):
        near_expiry_flag = bool(hedge_neutral["best_instrument"].get("near_expiry_warning"))

    feasibility_checks = [
        {"item": "行情数据时效性", "passed": not is_stale, "detail": f"最新行情时间 {provenance['quote_time']}（来源：{provenance['source']}）"},
        {"item": "资金与最小交易单位", "passed": sizing["candidate_shares"] > 0, "detail": f"候选买入 {sizing['candidate_shares']} 股（{currency} {candidate_amt:,.0f}）"},
        {"item": "单股风险与仓位上限", "passed": len(sizing["warnings"]) == 0, "detail": "符合单股上限与波动预算" if not sizing["warnings"] else "；".join(sizing["warnings"])},
        {"item": "停牌 / ST / 涨跌停状态", "passed": not (is_suspended or is_st or is_limit), "detail": "交易状态正常" if not (is_suspended or is_st or is_limit) else "存在ST、停牌或涨跌停限制"},
        {"item": "对冲工具可行性", "passed": bool(hedge_neutral.get("feasible")), "detail": "存在可行对冲合约/ETF" if hedge_neutral.get("feasible") else (hedge_neutral.get("infeasible_message") or "未满足对冲条件")},
        {"item": "期货临近到期/借券确认", "passed": (not near_expiry_flag) if market == "CN" else (quote.get("borrow_info", {}).get("borrow_status") != "NOT_SHORTABLE"),
         "detail": ("主力合约距交割日较近，需防移仓风险" if near_expiry_flag else "合约交割周期充足") if market == "CN" else quote.get("borrow_info", {}).get("note", "美股做空前需向券商确认借券资格与费率")},
    ]

    # 13. Plain-Chinese Decision Narrative (Section 16.5)
    top_cats = sorted(factors["categories"].values(), key=lambda x: x["score"], reverse=True)
    weak_cats = sorted(factors["categories"].values(), key=lambda x: x["score"])
    best_hedge_name = (
        hedge_neutral["best_instrument"]["dominant_contract_code"] + " (" + hedge_neutral["best_instrument"]["index_name"] + ")"
        if (market == "CN" and hedge_neutral.get("best_instrument"))
        else (hedge_neutral["best_instrument"]["instrument"] if hedge_neutral.get("best_instrument") else "暂不可用")
    )

    rationale_cn = {
        "why_watch": f"{quote.get('name', symbol)}({symbol}) 综合多因子分位评分 {comp_score:.1f}/100，强项集中在【{top_cats[0]['name']}({top_cats[0]['score']:.0f}分)】与【{top_cats[1]['name']}({top_cats[1]['score']:.0f}分)】，当前走势归类为「{trend['classification']}」。",
        "why_outperform": f"近60日剔除市场Beta后的残差动量为 {trend['relative_performance'].get('residual_momentum_60d_pct')}%，当前市场处于「{regime['regime']}」环境；{consistency_text}",
        "why_this_hedge": (
            f"在所有备选基准中，{best_hedge_name} 在样本外历史方差缩减（{oos_vr_primary:.1f}%）、回归R²与流动性的综合匹配度最高（120日OLS Beta = {primary_beta:.2f}）。"
            if hedge_neutral.get("feasible")
            else f"{str(hedge_neutral.get('infeasible_message') or '当前条件暂不适合强制对冲').rstrip('。')}，请参考方案A或备选组合思路。"
        ),
        "invalidation_conditions": [
            f"价格有效跌破技术失效参考位 {trend['key_levels']['invalidation_reference']}（基于MA60与2×ATR客观计算，不保证止损成交价）。",
            f"核心弱项【{weak_cats[0]['name']}({weak_cats[0]['score']:.0f}分)】进一步恶化或最新财报/业绩指引低于预期。",
            f"120日滚动Beta发生显著漂移或对冲相关性大幅下滑，导致对冲失效。",
        ],
    }

    return {
        "market": market,
        "symbol": symbol,
        "currency": currency,
        "quote": quote,
        "fundamentals": fundamentals,
        "provenance": provenance,
        "market_regime": {
            "regime": regime["regime"],
            "risk_appetite_score": regime["risk_appetite_score"],
            "guidance": regime_linkage["guidance"],
            "risk_budget_multiplier": regime_linkage["risk_budget_multiplier"],
        },
        "verdict": {
            "label": verdict,
            "code": verdict_code,
            "consistency": consistency_text,
            "overheat_risk": overheat_risk,
            "no_action_recommended": (not any(p["feasible"] for p in plans)) or verdict_code in ("NOT_ELIGIBLE", "WAIT_OVERHEATED"),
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
