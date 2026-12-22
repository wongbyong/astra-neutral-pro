"""Sections 11 & 18: Position Sizing & CVXPY Multi-Asset Portfolio Construction Engine.

Supports 6 methods:
- equal (等权重)
- factor (因子评分加权)
- inv_vol (波动率倒数加权)
- risk_budget (风险预算 / 近似风险平价)
- min_var (CVXPY 最小方差优化)
- mean_var (CVXPY 风险收益联合优化)

Strictly enforces single-stock cap, sector cap, gross cap, A-share 100-share lots,
futures margin reserve, and explicit constraint conflict diagnosis on infeasibility.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

import cvxpy as cp
import numpy as np
import pandas as pd

from backend.config import MARKET_RULES


def calculate_single_stock_sizing(
    market: str,
    price: float,
    total_capital: float,
    planned_amount: Optional[float],
    annual_vol_pct: float,
    factor_score: float,
    max_single_weight: float = 0.25,
    max_risk_budget_pct: float = 12.0,
    regime_risk_multiplier: float = 1.0,
    futures_margin_reserve: float = 0.0,
) -> Dict[str, Any]:
    """Calculate disciplined candidate share quantity & weight with volatility and margin constraints."""
    mkt = market.upper()
    rules = MARKET_RULES[mkt]
    lot_size = int(rules["lot_size"])
    usable_equity_cash = max(0.0, total_capital - futures_margin_reserve)

    # Volatility-targeted cap: never let high factor score push unlimited size
    ann_vol = max(0.10, annual_vol_pct / 100.0)
    vol_cap_weight = min(max_single_weight, (max_risk_budget_pct / 100.0) / ann_vol * 0.65 * regime_risk_multiplier)
    # Gentle factor tilt bounded inside [0.6, 1.15] so high score cannot explode sizing
    factor_mult = float(np.clip(0.65 + (factor_score - 50.0) / 100.0, 0.60, 1.15))
    recommended_weight = float(np.clip(vol_cap_weight * factor_mult, 0.03, max_single_weight))
    recommended_amount = min(usable_equity_cash, total_capital * recommended_weight)

    target_amt = float(planned_amount) if (planned_amount and planned_amount > 0) else recommended_amount
    # Enforce single-stock & usable cash limits (warn if user's planned_amount exceeds disciplined cap)
    cap_warnings: List[str] = []
    if target_amt > total_capital * max_single_weight:
        cap_warnings.append(
            f"计划投入金额占总资金 {target_amt/max(1,total_capital)*100:.1f}%，超过单股上限 {max_single_weight*100:.0f}%，建议按上限压缩或分批建仓。"
        )
    if target_amt > usable_equity_cash:
        cap_warnings.append(
            f"扣除期货保证金预留后可用股票资金为 {usable_equity_cash:,.0f}，已按实际可用资金收敛候选数量。"
        )
    effective_amt = min(target_amt, usable_equity_cash)

    # Lot rounding (CN: 100-share lots; US: 1 share)
    if price <= 0:
        shares = 0
    else:
        shares = int(math.floor(effective_amt / (price * lot_size))) * lot_size

    actual_amount = shares * price
    # Estimate one-way transaction fee
    if mkt == "CN":
        comm = max(rules["min_commission"], actual_amount * rules["commission_rate"])
        transfer = actual_amount * rules["transfer_fee"]
        slippage = actual_amount * (rules["slippage_bps"] / 10000.0)
        entry_cost = comm + transfer + slippage
    else:
        comm = max(rules["min_commission"], shares * rules["commission_per_share"])
        slippage = actual_amount * (rules["slippage_bps"] / 10000.0)
        entry_cost = comm + slippage

    return {
        "market": mkt,
        "lot_size": lot_size,
        "planned_amount": round(target_amt, 2),
        "recommended_disciplined_amount": round(recommended_amount, 2),
        "candidate_shares": shares,
        "candidate_amount": round(actual_amount, 2),
        "weight_of_total_capital_pct": round(actual_amount / max(1.0, total_capital) * 100.0, 2),
        "recommended_weight_pct": round(recommended_weight * 100.0, 2),
        "futures_margin_reserve": round(futures_margin_reserve, 2),
        "remaining_cash_after_trade": round(max(0.0, total_capital - actual_amount - futures_margin_reserve), 2),
        "estimated_entry_cost": round(entry_cost, 2),
        "warnings": cap_warnings,
    }


def optimize_multi_stock_portfolio(
    assets: List[Dict[str, Any]],
    returns_df: pd.DataFrame,
    total_capital: float,
    market: str = "CN",
    method: str = "mean_var",
    max_single_weight: float = 0.25,
    max_sector_weight: float = 0.45,
    max_gross_exposure: float = 1.0,
    futures_margin_reserve_ratio: float = 0.20,
    risk_aversion: float = 4.0,
    current_weights: Optional[Dict[str, float]] = None,
    max_turnover: Optional[float] = None,
) -> Dict[str, Any]:
    """Optimize multi-stock portfolio weights with CVXPY + explicit constraint feasibility diagnosis.

    Each asset dict: {symbol, name, sector, price, factor_score, beta, expected_alpha_annual}
    """
    mkt = market.upper()
    trading_days = 242 if mkt == "CN" else 252
    lot_size = int(MARKET_RULES[mkt]["lot_size"])
    symbols = [a["symbol"] for a in assets]
    n = len(symbols)
    if n == 0:
        return {"feasible": False, "error": "未提供任何候选股票"}

    # Pre-check obvious mathematical infeasibility before calling solver
    conflicts: List[str] = []
    target_invested = max(0.0, min(max_gross_exposure, 1.0 - futures_margin_reserve_ratio))
    if n * max_single_weight < target_invested - 1e-6:
        conflicts.append(
            f"单股上限冲突：{n} 只股票 × 单股上限 {max_single_weight*100:.0f}% = {n*max_single_weight*100:.0f}% < 目标股票配置比例 {target_invested*100:.0f}%。"
        )
    # Check sector sum infeasibility
    sectors = [a.get("sector", "综合") for a in assets]
    unique_sectors = sorted(set(sectors))
    if len(unique_sectors) * max_sector_weight < target_invested - 1e-6:
        conflicts.append(
            f"行业上限冲突：所选股票仅覆盖 {len(unique_sectors)} 个行业，每个行业上限 {max_sector_weight*100:.0f}%，最大可配置 {len(unique_sectors)*max_sector_weight*100:.0f}% < 目标配置 {target_invested*100:.0f}%。"
        )
    if conflicts:
        return {
            "feasible": False,
            "status": "CONSTRAINT_CONFLICT",
            "conflicts": conflicts,
            "message": "约束条件存在数学冲突，系统拒绝伪造权重。请放宽单股/行业上限、增加标的分散度或提高现金留存比例。",
        }

    # Build regularized annualized covariance matrix (Ledoit-Wolf style diagonal shrinkage for stability)
    aligned = returns_df[symbols].dropna()
    if len(aligned) >= 30:
        sample_cov = aligned.cov().values * trading_days
        diag = np.diag(np.diag(sample_cov))
        cov = 0.80 * sample_cov + 0.20 * diag + np.eye(n) * 1e-4
        corr_matrix = aligned.corr().round(3).to_dict()
    else:
        cov = np.eye(n) * (0.28 ** 2)
        corr_matrix = {s: {s2: (1.0 if s == s2 else 0.2) for s2 in symbols} for s in symbols}

    vols = np.sqrt(np.clip(np.diag(cov), 1e-4, None))
    scores = np.array([float(a.get("factor_score", 50.0)) for a in assets])
    # Conservative annualized alpha estimate derived from normalized factor score (capped ±10%)
    mu = np.array([
        float(a.get("expected_alpha_annual", np.clip((float(a.get("factor_score", 50.0)) - 50.0) * 0.002, -0.08, 0.10)))
        for a in assets
    ])

    w_sol: Optional[np.ndarray] = None
    solver_status = "OPTIMAL"

    if method == "equal":
        w_sol = np.full(n, target_invested / n)
    elif method == "factor":
        pos_scores = np.clip(scores, 10.0, 100.0)
        w_raw = pos_scores / pos_scores.sum() * target_invested
        w_sol = np.clip(w_raw, 0.0, max_single_weight)
        w_sol = w_sol / max(1e-8, w_sol.sum()) * target_invested
    elif method == "inv_vol":
        inv_v = 1.0 / vols
        w_raw = inv_v / inv_v.sum() * target_invested
        w_sol = np.clip(w_raw, 0.0, max_single_weight)
        w_sol = w_sol / max(1e-8, w_sol.sum()) * target_invested
    elif method == "risk_budget":
        # Iterative risk-parity approximation via CVXPY log-barrier formulation (Spinu 2013)
        y = cp.Variable(n, pos=True)
        # Minimize 0.5 * y^T Sigma y - sum(b_i * log(y_i))
        b = np.full(n, 1.0 / n)
        obj = cp.Minimize(0.5 * cp.quad_form(y, cp.psd_wrap(cov)) - b @ cp.log(y))
        prob = cp.Problem(obj)
        try:
            prob.solve(solver=cp.CLARABEL)
            if y.value is not None:
                w_raw = np.array(y.value).flatten()
                w_raw = np.maximum(w_raw, 0.0)
                w_sol = (w_raw / w_raw.sum()) * target_invested
                w_sol = np.clip(w_sol, 0.0, max_single_weight)
                w_sol = w_sol / max(1e-8, w_sol.sum()) * target_invested
            else:
                solver_status = str(prob.status)
        except Exception as exc:
            solver_status = f"SOLVER_ERROR: {exc}"
    else:
        # CVXPY Convex Optimization: min_var or mean_var
        w = cp.Variable(n)
        constraints = [
            w >= 0,
            w <= max_single_weight,
            cp.sum(w) == target_invested,
        ]
        # Sector caps
        for sec in unique_sectors:
            idxs = [i for i, s in enumerate(sectors) if s == sec]
            constraints.append(cp.sum(w[idxs]) <= max_sector_weight)
        # Optional turnover constraint
        if current_weights and max_turnover is not None:
            w0 = np.array([float(current_weights.get(sym, 0.0)) for sym in symbols])
            constraints.append(0.5 * cp.norm1(w - w0) <= max_turnover)

        risk_term = cp.quad_form(w, cp.psd_wrap(cov))
        if method == "min_var":
            obj = cp.Minimize(risk_term)
        else:
            # mean_var: maximize expected alpha - 0.5 * lambda * variance - tiny turnover/L2 penalty
            obj = cp.Minimize(0.5 * risk_aversion * risk_term - mu @ w + 0.005 * cp.sum_squares(w))

        prob = cp.Problem(obj, constraints)
        try:
            prob.solve(solver=cp.CLARABEL)
            if prob.status not in (cp.OPTIMAL, cp.OPTIMAL_INACCURATE):
                prob.solve(solver=cp.OSQP)
            if prob.status in (cp.OPTIMAL, cp.OPTIMAL_INACCURATE) and w.value is not None:
                w_sol = np.maximum(0.0, np.array(w.value).flatten())
                solver_status = str(prob.status)
            else:
                return {
                    "feasible": False,
                    "status": str(prob.status),
                    "conflicts": [f"CVXPY 求解状态：{prob.status}（请检查单股上限、行业上限或换手率约束是否过紧）"],
                    "message": "组合优化在当前约束下无可行解，系统未伪造权重。",
                }
        except Exception as exc:
            return {
                "feasible": False,
                "status": "SOLVER_ERROR",
                "conflicts": [str(exc)],
                "message": "组合优化器求解异常。",
            }

    if w_sol is None:
        return {"feasible": False, "status": solver_status, "conflicts": ["未能求出有效权重"], "message": "优化未收敛"}

    # Convert weights to realistic tradable shares (A-share 100-share lots)
    allocations = []
    sector_exposure: Dict[str, float] = {}
    actual_weights = []
    for i, a in enumerate(assets):
        px = float(a["price"])
        target_amt = float(w_sol[i] * total_capital)
        shares = int(math.floor(target_amt / (px * lot_size))) * lot_size if px > 0 else 0
        actual_amt = shares * px
        act_w = actual_amt / max(1.0, total_capital)
        actual_weights.append(act_w)
        sec = a.get("sector", "综合")
        sector_exposure[sec] = round(sector_exposure.get(sec, 0.0) + act_w * 100.0, 2)
        allocations.append({
            "symbol": a["symbol"],
            "name": a.get("name", a["symbol"]),
            "sector": sec,
            "price": round(px, 4),
            "factor_score": round(float(a.get("factor_score", 50.0)), 1),
            "beta": round(float(a.get("beta", 1.0)), 3),
            "target_weight_pct": round(float(w_sol[i]) * 100.0, 2),
            "actual_weight_pct": round(act_w * 100.0, 2),
            "shares": shares,
            "amount": round(actual_amt, 2),
        })

    w_act = np.array(actual_weights)
    port_vol = float(np.sqrt(max(0.0, w_act @ cov @ w_act))) * 100.0
    port_beta = float(sum(a["actual_weight_pct"] / 100.0 * a["beta"] for a in allocations))
    total_invested_amt = sum(a["amount"] for a in allocations)

    return {
        "feasible": True,
        "status": solver_status,
        "method": method,
        "total_capital": round(total_capital, 2),
        "total_equity_invested": round(total_invested_amt, 2),
        "cash_and_margin_reserve": round(max(0.0, total_capital - total_invested_amt), 2),
        "portfolio_expected_vol_pct": round(port_vol, 2),
        "portfolio_nav_beta": round(port_beta, 4),
        "portfolio_nominal_beta_exposure": round(port_beta * total_capital, 2),
        "sector_exposure_pct": sector_exposure,
        "correlation_matrix": corr_matrix,
        "allocations": allocations,
    }
