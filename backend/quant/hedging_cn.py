"""P0-01 & P0-04: Unified-Benchmark A-Share CFFEX Futures Hedging Engine (IF, IH, IC, IM).

Enforces:
- Unified Market Benchmark (e.g., 000300) across stock leg, existing positions & every CFFEX contract
- Exact integer-lot rounding (floor / ceil / 0) with post-rounding residual Beta recalculation
- 3-Layer Feasibility (Math / Capital / Execution) + unified 5-class trade status
- Rich structured alternatives when capital is insufficient (explicitly noting position reduction != Beta-neutral)
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from backend.config import CFFEX_SPECS
from backend.data_hub.hub import data_hub


def _compute_index_covariance(days: int = 120) -> Optional[Dict[str, Any]]:
    series_map = {}
    for prod, spec in CFFEX_SPECS.items():
        try:
            df, _ = data_hub.get_ohlcv(spec["index_code"], market_hint="CN", is_index=True, days=days + 20)
            series_map[prod] = df.set_index("trade_date")["close"].pct_change().dropna()
        except Exception:
            continue
    if len(series_map) < 2:
        return None
    aligned = pd.DataFrame(series_map).dropna().tail(days)
    if len(aligned) < 30:
        return None
    return {"returns_df": aligned, "cov": aligned.cov().values, "products": list(aligned.columns)}


def compute_cn_futures_hedge(
    portfolio_long_value: float,
    long_nominal_beta_unified: float,
    nav: float,
    beta_matrix: Dict[str, Any],
    target_beta: float = 0.0,
    available_margin: float = 300_000.0,
    horizon_days: int = 20,
    existing_short_futures: Optional[List[Dict[str, Any]]] = None,
    stock_df: Optional[pd.DataFrame] = None,
    allow_futures: bool = True,
) -> Dict[str, Any]:
    """Compare IF/IH/IC/IM under ONE unified benchmark with 3-layer feasibility."""
    existing_short_futures = existing_short_futures or []
    futures_live = data_hub.get_cffex_futures()
    futures_stale = bool(futures_live.get("provenance", {}).get("is_stale"))
    products_live = futures_live.get("products", {})
    benchmarks = beta_matrix.get("benchmarks", {})
    bm_betas_to_ub = beta_matrix.get("benchmark_betas_to_unified", {})
    ub_code = beta_matrix.get("unified_benchmark", "000300")
    beta_window = beta_matrix.get("beta_window", 120)

    existing_lots_by_prod: Dict[str, int] = {"IF": 0, "IH": 0, "IC": 0, "IM": 0}
    for pos in existing_short_futures:
        code = str(pos.get("symbol", "")).upper()
        prod = code[:2]
        if prod in existing_lots_by_prod:
            existing_lots_by_prod[prod] += abs(int(round(float(pos.get("quantity", 0)))))

    comparisons: List[Dict[str, Any]] = []
    any_math_and_capital_ok = False

    for prod, spec in CFFEX_SPECS.items():
        idx_code = spec["index_code"]
        bm = benchmarks.get(idx_code)
        prod_live = products_live.get(prod, {})
        dom = prod_live.get("dominant_contract")
        if not dom or not bm:
            continue

        # Instrument's Beta relative to the LOCKED unified benchmark!
        fut_beta_to_ub = float((bm_betas_to_ub.get(idx_code) or {}).get("beta") or 1.0)
        stock_beta_to_this_idx = float(bm["recommended_beta"])
        r2 = float((bm["windows"].get(f"{beta_window}d") or bm["windows"].get("120d") or bm["windows"].get("60d") or {}).get("r_squared", 0.0))
        oos_vr = float((bm.get("oos_hedge_test") or {}).get("oos_var_reduction_pct") or 0.0)

        fut_price = float(dom["price"])
        mult = float(spec["multiplier"])
        lot_notional = fut_price * mult
        lot_nominal_beta_ub = lot_notional * fut_beta_to_ub
        broker_margin_per_lot = lot_notional * spec["broker_margin_rate"]
        exchange_margin_per_lot = lot_notional * spec["exchange_margin_rate"]

        # Exact unified-benchmark formula:
        # required_total_lots = (current_nominal_beta - target_beta * NAV) / (lot_notional * fut_beta_to_ub)
        target_nominal_beta = nav * target_beta
        required_total_short_lots_exact = max(0.0, (long_nominal_beta_unified - target_nominal_beta) / max(1.0, lot_nominal_beta_ub))
        existing_lots = existing_lots_by_prod.get(prod, 0)
        delta_lots_exact = required_total_short_lots_exact - existing_lots

        floor_lots = int(math.floor(required_total_short_lots_exact))
        ceil_lots = int(math.ceil(required_total_short_lots_exact))

        basis_pct = float(dom.get("basis_pct") or 0.0)
        ann_basis_pct = float(dom.get("annualized_basis_pct") or 0.0)
        dte = int(dom.get("days_to_expiry") or 30)
        rolls_needed = max(0, int(horizon_days // max(20, dte)))
        liquidity_ok = (dom.get("open_interest", 0) >= 3000) or (dom.get("volume", 0) >= 1000)

        def _eval_lots(lots: int) -> Dict[str, Any]:
            hedge_notional = lots * lot_notional
            short_nominal_beta = hedge_notional * fut_beta_to_ub
            residual_nominal_beta = long_nominal_beta_unified - short_nominal_beta
            residual_nav_beta = residual_nominal_beta / max(1.0, nav)
            beta_err = abs(residual_nav_beta - target_beta)

            margin_req = lots * broker_margin_per_lot
            margin_with_buffer = margin_req * 1.35
            margin_call_risk_10pct = (lots > 0) and ((available_margin - hedge_notional * 0.10) < margin_req)

            commission = hedge_notional * spec["commission_open_rate"] * 2.0
            rollover_cost = hedge_notional * (spec["rollover_bps_per_month"] / 10000.0) * rolls_needed
            basis_cost = hedge_notional * max(0.0, -ann_basis_pct / 100.0) * (horizon_days / 365.0)
            total_cost = commission + rollover_cost + basis_cost
            delta_lots = lots - existing_lots

            # Layer 1: Mathematical Feasibility — reject if 1+ lots makes Beta error WORSE than doing nothing (0 lots)!
            unhedged_beta_err = abs((long_nominal_beta_unified / max(1.0, nav)) - target_beta)
            worse_than_no_hedge = (lots > 0) and (beta_err >= unhedged_beta_err - 1e-4)
            severe_over_hedge = (lots > 0) and ((residual_nav_beta < target_beta - 0.35) or worse_than_no_hedge)
            math_ok = (lots > 0) and (not severe_over_hedge)
            math_reason = (
                f"单手名义价值 ¥{lot_notional:,.0f} 过大，开 {lots} 手后残余Beta={residual_nav_beta:+.3f}（偏离目标反而不如不对冲）"
                if severe_over_hedge else ("未开立对冲手数" if lots == 0 else f"整数手取整后残余NAV Beta={residual_nav_beta:+.4f}（偏差 {beta_err:.4f}）")
            )

            # Layer 2: Capital Feasibility
            capital_ok = (margin_req <= available_margin) if lots > 0 else True
            buffer_ok = (margin_with_buffer <= available_margin) if lots > 0 else True
            capital_reason = (
                f"保证金不足：需 ¥{margin_req:,.0f} > 可用保证金 ¥{available_margin:,.0f}"
                if not capital_ok else (
                    f"保证金达标（需 ¥{margin_req:,.0f}），但35%波动缓冲略紧" if (lots > 0 and not buffer_ok)
                    else f"保证金与缓冲充足（需 ¥{margin_req:,.0f} / 可用 ¥{available_margin:,.0f}）"
                )
            )

            # Layer 3: Actual Execution Feasibility (never claim confirmed without linked broker account!)
            exec_issues: List[str] = []
            if not allow_futures:
                exec_issues.append("未启用股指期货交易权限")
            if futures_stale:
                exec_issues.append("期货行情为过期缓存，暂不可执行")
            if dte <= 3:
                exec_issues.append(f"合约距到期仅 {dte} 天，需切换次月合约")
            if not liquidity_ok:
                exec_issues.append("合约持仓量/成交量偏低")
            exec_issues.append("未连接实盘期货账户，需人工向期货公司核实保证金加收比例与可开仓额度")

            # Unified 5-class Trade Status (P0-04)
            if futures_stale:
                trade_status = "数据不足，无法判断"
            elif not math_ok:
                trade_status = "无法达到目标Beta"
            elif not capital_ok:
                trade_status = "数学可行，资金条件不足"
            elif not allow_futures or dte <= 3:
                trade_status = "数学可行，交易条件待确认"
            else:
                trade_status = "数学可行，交易条件待确认"

            feasible_math_cap = math_ok and capital_ok and allow_futures and (not futures_stale)
            return {
                "total_short_lots": lots,
                "existing_short_lots": existing_lots,
                "delta_short_lots": delta_lots,
                "action_text": (
                    f"新开空单 {delta_lots} 手" if delta_lots > 0
                    else (f"减仓空单 {abs(delta_lots)} 手" if delta_lots < 0 else "维持现有期货手数不变")
                ),
                "hedge_notional": round(hedge_notional, 2),
                "hedge_beta_to_unified": round(fut_beta_to_ub, 4),
                "short_nominal_beta_exposure": round(short_nominal_beta, 2),
                "residual_nominal_beta": round(residual_nominal_beta, 2),
                "residual_nav_beta": round(residual_nav_beta, 4),
                "beta_error_abs": round(beta_err, 4),
                "margin_required_broker": round(margin_req, 2),
                "margin_with_safety_buffer": round(margin_with_buffer, 2),
                "margin_feasible": capital_ok,
                "safety_buffer_ok": buffer_ok,
                "margin_call_risk_10pct": margin_call_risk_10pct,
                "over_hedged": severe_over_hedge,
                "feasible": feasible_math_cap,
                "trade_status": trade_status,
                "feasibility_layers": {
                    "math": {"passed": math_ok, "detail": math_reason},
                    "capital": {"passed": capital_ok, "buffer_ok": buffer_ok, "detail": capital_reason},
                    "execution": {"confirmed": False, "detail": "；".join(exec_issues)},
                },
                "estimated_commission": round(commission, 2),
                "estimated_rollover_cost": round(rollover_cost, 2),
                "estimated_basis_cost": round(basis_cost, 2),
                "total_estimated_cost": round(total_cost, 2),
                "cost_pct_of_long": round(total_cost / max(1.0, portfolio_long_value) * 100.0, 3),
            }

        lot_options = {
            "no_hedge": _eval_lots(0),
            "floor": _eval_lots(floor_lots),
            "ceil": _eval_lots(ceil_lots),
        }

        non_zero_ok = [v for k, v in lot_options.items() if k != "no_hedge" and v["total_short_lots"] > 0 and v["feasible"]]
        best_opt = min(non_zero_ok, key=lambda x: x["beta_error_abs"]) if non_zero_ok else lot_options["no_hedge"]
        if best_opt["total_short_lots"] > 0 and best_opt["feasible"]:
            any_math_and_capital_ok = True

        suitability = bm["hedge_suitability_score"]
        cost_penalty = min(15.0, best_opt["cost_pct_of_long"] * 10.0)
        infeas_penalty = 0.0 if (best_opt["total_short_lots"] > 0 and best_opt["feasible"]) else 35.0
        rank_score = round(suitability - cost_penalty - infeas_penalty + (5.0 if liquidity_ok else -5.0), 1)

        comparisons.append({
            "product": prod,
            "product_name": spec["name"],
            "index_code": idx_code,
            "index_name": spec["index_name"],
            "unified_benchmark": ub_code,
            "dominant_contract_code": dom["contract_code"],
            "expiry_date": dom["expiry_date"],
            "days_to_expiry": dte,
            "near_expiry_warning": dte <= 7,
            "futures_price": fut_price,
            "spot_price": dom.get("spot_price"),
            "basis": dom.get("basis"),
            "basis_pct": basis_pct,
            "annualized_basis_pct": ann_basis_pct,
            "open_interest": dom.get("open_interest"),
            "volume": dom.get("volume"),
            "multiplier": int(mult),
            "lot_notional": round(lot_notional, 2),
            "future_beta_to_unified": round(fut_beta_to_ub, 4),
            "margin_per_lot_broker": round(broker_margin_per_lot, 2),
            "margin_per_lot_exchange": round(exchange_margin_per_lot, 2),
            "beta_to_index": round(stock_beta_to_this_idx, 4),
            "r_squared": round(r2, 4),
            "oos_var_reduction_pct": round(oos_vr, 2),
            "theoretical_short_lots": round(required_total_short_lots_exact, 3),
            "existing_short_lots": existing_lots,
            "theoretical_delta_lots": round(delta_lots_exact, 3),
            "lot_options": lot_options,
            "recommended_option": best_opt,
            "rank_score": rank_score,
            "all_tradable_contracts": prod_live.get("tradable_contracts", []),
            "continuous_reference": prod_live.get("continuous_reference"),
        })

    comparisons.sort(key=lambda x: x["rank_score"], reverse=True)
    best_single = comparisons[0] if comparisons else None

    # Structured insufficient-capital / infeasible alternatives (P0-04)
    infeasible_message = None
    alternatives: List[str] = []
    structured_alternatives: List[Dict[str, Any]] = []
    unhedged_beta = round(long_nominal_beta_unified / max(1.0, nav), 4)

    if not allow_futures:
        infeasible_message = "用户未启用股指期货交易权限，无法执行IF/IH/IC/IM空头对冲。"
    elif futures_stale:
        infeasible_message = "中金所期货实时行情暂不可用（当前为历史缓存），已暂停生成新的期货对冲指令。"
    elif not any_math_and_capital_ok:
        min_notional = min((c["lot_notional"] for c in comparisons), default=1_000_000.0)
        min_margin = min((c["margin_per_lot_broker"] for c in comparisons), default=150_000.0)
        infeasible_message = "当前资金规模下没有合适的整数手对冲方案。"
        alternatives = [
            f"单手最小合约名义价值约 ¥{min_notional:,.0f}（期货公司参考保证金约 ¥{min_margin:,.0f}/手），强行开1手将导致严重过度对冲或保证金不足。",
            "备选1（不对冲）：保留方向性持仓，明确承担全部市场Beta风险。",
            "备选2（降低股票仓位）：将单股投入缩减50%以压缩绝对波动风险（注意：降低股票仓位本身不等于实现Beta中性，市场下跌时仍同向亏损）。",
            "备选3（组合合并/延后对冲）：将多只A股合并至市值 ≥ ¥100万后再统一配平1手以上股指期货，或使用具备融券资格的宽基ETF碎股对冲。",
            "备选4（暂不操作）：当预期超额收益不足以覆盖风险或资金规模不匹配时选择观望。",
        ]
        structured_alternatives = [
            {"type": "NO_HEDGE", "title": "不对冲（保留全部方向敞口）", "post_nav_beta": unhedged_beta, "note": "不占用期货保证金，完整承担大盘涨跌风险。"},
            {"type": "REDUCE_EQUITY_50", "title": "股票仓位减半（控绝对风险）", "post_nav_beta": round(unhedged_beta * 0.5, 4), "note": "仅降低绝对波动，明确提示：降低股票仓位本身不等于实现Beta中性。"},
            {"type": "DEFER_UNTIL_BASKET", "title": "延后建立对冲（多股合并至≥¥100万）", "post_nav_beta": unhedged_beta, "note": "待组合名义Beta敞口接近1手合约价值后再配平。"},
            {"type": "ETF_SHORT_ALT", "title": "其他符合条件工具（宽基ETF融券）", "post_nav_beta": 0.0, "note": "如510300/510500融券（需向券商核实券源与年化融券费率，门槛低于期货1手）。"},
            {"type": "NO_ACTION", "title": "暂不操作（保持现金观望）", "post_nav_beta": 0.0, "note": "不强迫交易，等待更优资金匹配或高确定性机会。"},
        ]

    # Multi-index covariance integer search when large enough
    multi_combo = None
    if allow_futures and not futures_stale and stock_df is not None and len(comparisons) >= 2 and portfolio_long_value >= 800_000:
        cov_bundle = _compute_index_covariance(120)
        if cov_bundle is not None:
            prods = cov_bundle["products"]
            idx_ret_df = cov_bundle["returns_df"]
            s_ret = stock_df.set_index("trade_date")["close"].pct_change().dropna()
            aligned = idx_ret_df.join(s_ret.rename("stock"), how="inner").dropna()
            if len(aligned) >= 40:
                s_vec = aligned["stock"].values * portfolio_long_value
                lot_pnl_cols, lot_margins, lot_codes, valid_prods = [], [], [], []
                for p in prods:
                    c_item = next((x for x in comparisons if x["product"] == p), None)
                    if c_item:
                        lot_pnl_cols.append(aligned[p].values * c_item["lot_notional"])
                        lot_margins.append(c_item["margin_per_lot_broker"])
                        lot_codes.append(c_item["dominant_contract_code"])
                        valid_prods.append(p)
                if len(valid_prods) >= 2:
                    F_mat = np.column_stack(lot_pnl_cols)
                    top2_idx = sorted(range(len(valid_prods)), key=lambda i: abs(np.corrcoef(s_vec, F_mat[:, i])[0, 1]), reverse=True)[:2]
                    best_combo_var = float(np.var(s_vec))
                    best_pair = None
                    max_l0 = min(15, int(available_margin // max(1.0, lot_margins[top2_idx[0]])))
                    max_l1 = min(15, int(available_margin // max(1.0, lot_margins[top2_idx[1]])))
                    for l0 in range(0, max_l0 + 1):
                        for l1 in range(0, max_l1 + 1):
                            if l0 == 0 and l1 == 0:
                                continue
                            m_need = l0 * lot_margins[top2_idx[0]] + l1 * lot_margins[top2_idx[1]]
                            if m_need > available_margin:
                                continue
                            v = float(np.var(s_vec - l0 * F_mat[:, top2_idx[0]] - l1 * F_mat[:, top2_idx[1]]))
                            if v < best_combo_var:
                                best_combo_var = v
                                best_pair = (l0, l1, m_need, v)
                    if best_pair and best_pair[0] > 0 and best_pair[1] > 0:
                        l0, l1, m_need, v = best_pair
                        vr = (1.0 - v / max(1e-8, float(np.var(s_vec)))) * 100.0
                        multi_combo = {
                            "legs": [
                                {"product": valid_prods[top2_idx[0]], "contract_code": lot_codes[top2_idx[0]], "short_lots": l0},
                                {"product": valid_prods[top2_idx[1]], "contract_code": lot_codes[top2_idx[1]], "short_lots": l1},
                            ],
                            "total_margin_required": round(m_need, 2),
                            "variance_reduction_pct": round(vr, 2),
                            "method_note": "基于多指数协方差矩阵的整数手组合搜索（严禁跨基准直接相加Beta）。",
                        }

    return {
        "unified_benchmark": ub_code,
        "feasible": any_math_and_capital_ok and allow_futures and (not futures_stale),
        "infeasible_message": infeasible_message,
        "alternatives": alternatives,
        "structured_alternatives": structured_alternatives,
        "target_beta": target_beta,
        "available_margin": round(available_margin, 2),
        "existing_short_lots": existing_lots_by_prod,
        "best_instrument": best_single,
        "comparisons": comparisons,
        "multi_future_combination": multi_combo,
        "futures_provenance": futures_live.get("provenance", {}),
    }
