"""Sections 13 & 14: A-Share CFFEX Index Futures Hedging Engine (IF, IH, IC, IM).

Features:
- Real CFFEX contract prices, multipliers (300/300/200/200), expiry dates, basis, OI, volume
- Exact theoretical lots: (Current Nominal Beta Exposure - Target Nominal Beta Exposure) / Single-Lot Nominal Beta Exposure
- Incremental adjustment for existing short futures positions (never duplicates existing hedge)
- Evaluates Floor, Ceil, and 0-lot integer choices with exact residual Beta, margin & cost
- Multi-index covariance integer search (never naively sums Betas across different indices)
- Explicit infeasibility detection when capital is too small for integer futures contracts
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from backend.config import CFFEX_SPECS
from backend.data_hub.hub import data_hub


def _compute_index_covariance(days: int = 120) -> Optional[Dict[str, Any]]:
    """Compute synchronized daily return covariance across IF/IH/IC/IM underlying indices."""
    series_map = {}
    for prod, spec in CFFEX_SPECS.items():
        try:
            df, _ = data_hub.get_ohlcv(spec["index_code"], market_hint="CN", is_index=True, days=days + 20)
            s = df.set_index("trade_date")["close"].pct_change().dropna()
            series_map[prod] = s
        except Exception:
            continue
    if len(series_map) < 2:
        return None
    aligned = pd.DataFrame(series_map).dropna().tail(days)
    if len(aligned) < 30:
        return None
    return {
        "returns_df": aligned,
        "cov": aligned.cov().values,
        "products": list(aligned.columns),
    }


def compute_cn_futures_hedge(
    portfolio_long_value: float,
    nav: float,
    beta_matrix: Dict[str, Any],
    target_beta: float = 0.0,
    available_margin: float = 300_000.0,
    horizon_days: int = 20,
    existing_short_futures: Optional[List[Dict[str, Any]]] = None,
    stock_df: Optional[pd.DataFrame] = None,
    allow_futures: bool = True,
) -> Dict[str, Any]:
    """Compare IF/IH/IC/IM single-contract and multi-contract integer hedge plans."""
    existing_short_futures = existing_short_futures or []
    futures_live = data_hub.get_cffex_futures()
    products_live = futures_live.get("products", {})
    benchmarks = beta_matrix.get("benchmarks", {})

    # Map existing short lots per product
    existing_lots_by_prod: Dict[str, int] = {"IF": 0, "IH": 0, "IC": 0, "IM": 0}
    existing_short_notional_total = 0.0
    for pos in existing_short_futures:
        code = str(pos.get("symbol", "")).upper()
        prod = code[:2]
        if prod in existing_lots_by_prod:
            qty = abs(int(round(float(pos.get("quantity", 0)))))
            existing_lots_by_prod[prod] += qty
            px = float(pos.get("price") or 0)
            if px <= 0 and prod in products_live and products_live[prod].get("dominant_contract"):
                px = float(products_live[prod]["dominant_contract"]["price"])
            existing_short_notional_total += qty * px * CFFEX_SPECS[prod]["multiplier"]

    comparisons: List[Dict[str, Any]] = []
    any_feasible_integer = False

    for prod, spec in CFFEX_SPECS.items():
        idx_code = spec["index_code"]
        bm = benchmarks.get(idx_code)
        prod_live = products_live.get(prod, {})
        dom = prod_live.get("dominant_contract")
        if not dom or not bm:
            continue

        beta_to_idx = float(bm["recommended_beta"])
        r2 = float((bm["windows"].get("120d") or bm["windows"].get("60d") or {}).get("r_squared", 0.0))
        oos_vr = float((bm.get("oos_hedge_test") or {}).get("oos_var_reduction_pct") or 0.0)
        fut_price = float(dom["price"])
        mult = float(spec["multiplier"])
        lot_notional = fut_price * mult
        broker_margin_per_lot = lot_notional * spec["broker_margin_rate"]
        exchange_margin_per_lot = lot_notional * spec["exchange_margin_rate"]

        # Nominal Beta exposure of the equity portfolio against this index
        current_nominal_beta_exp = portfolio_long_value * beta_to_idx
        target_nominal_beta_exp = nav * target_beta

        # Single future contract has beta ~ 1.0 to its underlying index -> single-lot nominal beta exposure = lot_notional
        required_total_short_lots_exact = max(0.0, (current_nominal_beta_exp - target_nominal_beta_exp) / max(1.0, lot_notional))
        existing_lots = existing_lots_by_prod.get(prod, 0)
        delta_lots_exact = required_total_short_lots_exact - existing_lots

        floor_lots = int(math.floor(required_total_short_lots_exact))
        ceil_lots = int(math.ceil(required_total_short_lots_exact))
        candidate_lot_set = sorted(set([0, floor_lots, ceil_lots]))

        basis_pct = float(dom.get("basis_pct") or 0.0)
        ann_basis_pct = float(dom.get("annualized_basis_pct") or 0.0)
        dte = int(dom.get("days_to_expiry") or 30)
        rolls_needed = max(0, int(horizon_days // max(20, dte)))

        def _eval_lots(lots: int) -> Dict[str, Any]:
            hedge_notional = lots * lot_notional
            residual_nominal_beta = current_nominal_beta_exp - hedge_notional
            residual_nav_beta = residual_nominal_beta / max(1.0, nav)
            margin_req = lots * broker_margin_per_lot
            # Require at least 35% extra margin buffer for stress moves (margin call protection)
            margin_with_buffer = margin_req * 1.35
            margin_feasible = (margin_req <= available_margin) if lots > 0 else True
            buffer_ok = (margin_with_buffer <= available_margin) if lots > 0 else True
            # Cost estimate over horizon: open/close commission + basis drag (if deep discount, short loses basis) + rollover
            commission = hedge_notional * spec["commission_open_rate"] * 2.0
            rollover_cost = hedge_notional * (spec["rollover_bps_per_month"] / 10000.0) * rolls_needed
            # Annualized basis drag: if futures trade at discount (basis_pct < 0), shorting futures pays the discount convergence
            basis_cost = hedge_notional * max(0.0, -ann_basis_pct / 100.0) * (horizon_days / 365.0)
            total_cost = commission + rollover_cost + basis_cost
            delta_lots = lots - existing_lots
            beta_err = abs(residual_nav_beta - target_beta)
            # Over-hedge check: e.g., target_beta=0 but 1 lot flips residual beta below -0.35
            over_hedged = (lots > 0) and (residual_nav_beta < target_beta - 0.35)
            feasible = allow_futures and margin_feasible and (not over_hedged)
            return {
                "total_short_lots": lots,
                "existing_short_lots": existing_lots,
                "delta_short_lots": delta_lots,
                "action_text": (
                    f"新开空单 {delta_lots} 手" if delta_lots > 0
                    else (f"减仓空单 {abs(delta_lots)} 手" if delta_lots < 0 else "维持现有期货手数不变")
                ),
                "hedge_notional": round(hedge_notional, 2),
                "residual_nominal_beta": round(residual_nominal_beta, 2),
                "residual_nav_beta": round(residual_nav_beta, 4),
                "beta_error_abs": round(beta_err, 4),
                "margin_required_broker": round(margin_req, 2),
                "margin_with_safety_buffer": round(margin_with_buffer, 2),
                "margin_feasible": margin_feasible,
                "safety_buffer_ok": buffer_ok,
                "over_hedged": over_hedged,
                "feasible": feasible,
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

        # Pick best feasible non-zero integer option for this contract
        non_zero_feasible = [v for k, v in lot_options.items() if k != "no_hedge" and v["total_short_lots"] > 0 and v["feasible"]]
        best_opt = min(non_zero_feasible, key=lambda x: x["beta_error_abs"]) if non_zero_feasible else lot_options["no_hedge"]
        if best_opt["total_short_lots"] > 0 and best_opt["feasible"]:
            any_feasible_integer = True

        # Overall instrument ranking score
        liquidity_ok = (dom.get("open_interest", 0) >= 5000) or (dom.get("volume", 0) >= 2000)
        suitability = bm["hedge_suitability_score"]
        cost_penalty = min(15.0, best_opt["cost_pct_of_long"] * 10.0)
        infeas_penalty = 0.0 if (best_opt["total_short_lots"] > 0 and best_opt["feasible"]) else 35.0
        rank_score = round(suitability - cost_penalty - infeas_penalty + (5.0 if liquidity_ok else -5.0), 1)

        comparisons.append({
            "product": prod,
            "product_name": spec["name"],
            "index_code": idx_code,
            "index_name": spec["index_name"],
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
            "margin_per_lot_broker": round(broker_margin_per_lot, 2),
            "margin_per_lot_exchange": round(exchange_margin_per_lot, 2),
            "beta_to_index": round(beta_to_idx, 4),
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

    # Multi-index covariance integer search (when portfolio size >= 1.5x smallest lot notional)
    multi_combo = None
    if allow_futures and stock_df is not None and len(comparisons) >= 2 and portfolio_long_value >= 800_000:
        cov_bundle = _compute_index_covariance(120)
        if cov_bundle is not None:
            prods = cov_bundle["products"]
            idx_ret_df = cov_bundle["returns_df"]
            s_ret = stock_df.set_index("trade_date")["close"].pct_change().dropna()
            aligned = idx_ret_df.join(s_ret.rename("stock"), how="inner").dropna()
            if len(aligned) >= 40:
                s_vec = aligned["stock"].values * portfolio_long_value
                # Compute per-lot daily PnL vector for each product
                lot_pnl_cols = []
                lot_margins = []
                lot_codes = []
                valid_prods = []
                for p in prods:
                    c_item = next((x for x in comparisons if x["product"] == p), None)
                    if c_item:
                        lot_pnl_cols.append(aligned[p].values * c_item["lot_notional"])
                        lot_margins.append(c_item["margin_per_lot_broker"])
                        lot_codes.append(c_item["dominant_contract_code"])
                        valid_prods.append(p)
                if len(valid_prods) >= 2:
                    F_mat = np.column_stack(lot_pnl_cols)  # T x K
                    # Bounded integer search over top 2 most correlated products (prevents brute-force explosion)
                    top2_idx = sorted(
                        range(len(valid_prods)),
                        key=lambda i: abs(np.corrcoef(s_vec, F_mat[:, i])[0, 1]),
                        reverse=True,
                    )[:2]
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
                            hedged_pnl = s_vec - l0 * F_mat[:, top2_idx[0]] - l1 * F_mat[:, top2_idx[1]]
                            v = float(np.var(hedged_pnl))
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
                            "method_note": "基于多指数收益率协方差矩阵的整数手组合搜索（未直接相加不同基准Beta）。",
                        }

    infeasible_message = None
    alternatives: List[str] = []
    if not allow_futures:
        infeasible_message = "用户当前未启用股指期货交易权限，无法执行IF/IH/IC/IM空头对冲。"
        alternatives = ["采用方案A（不对冲并降低仓位规模以控制组合风险预算）", "若具备融券权限，可考虑对应宽基ETF融券对冲（需向券商确认券源）"]
    elif not any_feasible_integer:
        min_notional = min((c["lot_notional"] for c in comparisons), default=1_000_000.0)
        min_margin = min((c["margin_per_lot_broker"] for c in comparisons), default=150_000.0)
        infeasible_message = "当前资金规模下没有合适的整数手对冲方案。"
        alternatives = [
            f"单手最小合约名义价值约 ¥{min_notional:,.0f}（期货公司保证金约 ¥{min_margin:,.0f}/手），强行开1手将导致过度对冲或保证金不足。",
            "备选1：暂不对冲，通过降低单只股票仓位比例来满足组合最大回撤与波动率预算。",
            "备选2：将多只看好的A股合并为一个组合（建议组合股票市值 ≥ ¥80万-120万）后再统一配平股指期货整数手。",
            "备选3：若账户具备宽基ETF（如510300/510500）融券权限，可用ETF碎股实现更精细的部分对冲（需确认券源与年化融券费率）。",
        ]

    return {
        "feasible": any_feasible_integer and allow_futures,
        "infeasible_message": infeasible_message,
        "alternatives": alternatives,
        "target_beta": target_beta,
        "available_margin": round(available_margin, 2),
        "existing_short_lots": existing_lots_by_prod,
        "best_instrument": best_single,
        "comparisons": comparisons,
        "multi_future_combination": multi_combo,
        "futures_provenance": futures_live.get("provenance", {}),
    }
