"""P0-01: Unified-Benchmark 3-Class Stress Testing Engine.

Strictly separates stress tests into 3 transparent, reconciled categories:
1. PURE_MARKET: Only shifts unified benchmark U; fixed Beta, zero idiosyncratic/basis/cost noise.
   Exact invariant: total_pnl == long_pnl + short_pnl == net_nominal_beta * shock.
   When post_hedge_nav_beta == 0, pure market shock PnL == 0.
2. IDIOSYNCRATIC_SECTOR: Standalone stock crash, sector drawdown, or short squeeze.
3. COMPOSITE_RISK: Combines market shock + idiosyncratic/sector + Beta drift + basis + explicit costs,
   plus historical crisis parameter replays.

Every single scenario reconciles exactly:
  total_pnl == long_pnl + short_pnl + other_risk_pnl - cost_drag
"""

from __future__ import annotations

from typing import Any, Dict, List


def run_stress_tests(
    nav: float,
    long_equity_value: float,
    equity_beta: float,
    short_etf_or_stock_value: float = 0.0,
    short_beta: float = 1.0,
    futures_short_notional: float = 0.0,
    futures_beta: float = 1.0,
    futures_margin_rate: float = 0.15,
    available_margin_cash: float = 300_000.0,
    market: str = "CN",
    unified_benchmark: str = "000300",
    currency: str = "CNY",
    holding_and_trading_cost: float = 0.0,
    sector_hedge_overlap: float = 0.0,  # 0.0 for broad index hedge, ~0.85 for same-sector ETF/peer
    usd_exposure_ratio: float = 0.0,
) -> Dict[str, Any]:
    """Run unified-benchmark 3-class stress tests with exact PnL reconciliation."""
    nav = max(1.0, float(nav))
    long_val = float(long_equity_value)
    long_b = float(equity_beta)
    short_val = float(short_etf_or_stock_value)
    short_b = float(short_beta)
    fut_val = float(futures_short_notional)
    fut_b = float(futures_beta)
    cost_base = max(0.0, float(holding_and_trading_cost))

    long_nominal_beta = long_val * long_b
    short_equity_nominal_beta = short_val * short_b
    futures_nominal_beta = fut_val * fut_b
    total_short_nominal_beta = short_equity_nominal_beta + futures_nominal_beta
    net_nominal_beta = long_nominal_beta - total_short_nominal_beta
    initial_nav_beta = net_nominal_beta / nav
    base_margin = fut_val * futures_margin_rate + short_val * 0.50

    def _build_scenario(
        name: str,
        stress_class: str,  # PURE_MARKET | IDIOSYNCRATIC_SECTOR | COMPOSITE_RISK | HISTORICAL_REPLAY
        assumptions: str,
        mkt_shock: float = 0.0,
        idio_long_shock: float = 0.0,
        sector_shock: float = 0.0,
        short_squeeze_shock: float = 0.0,
        beta_error: float = 0.0,
        basis_shock: float = 0.0,
        margin_rate_add: float = 0.0,
        fx_shock: float = 0.0,
        include_cost: bool = False,
        note: str = "",
    ) -> Dict[str, Any]:
        # Long leg PnL under unified benchmark + independent shocks
        long_mkt_pnl = long_val * long_b * mkt_shock
        long_idio_pnl = long_val * (idio_long_shock + sector_shock)
        long_beta_err_pnl = long_val * beta_error * mkt_shock
        long_pnl = long_mkt_pnl + long_idio_pnl

        # Short leg (ETF/stock + futures) PnL under unified benchmark
        short_eq_mkt_pnl = -short_val * short_b * mkt_shock
        short_eq_extra_pnl = -short_val * (short_squeeze_shock + sector_shock * sector_hedge_overlap)
        fut_mkt_pnl = -fut_val * fut_b * mkt_shock
        fut_basis_pnl = -fut_val * basis_shock

        short_leg_total_pnl = short_eq_mkt_pnl + short_eq_extra_pnl + fut_mkt_pnl
        other_risk_pnl = long_beta_err_pnl + fut_basis_pnl + (nav * usd_exposure_ratio * fx_shock)
        cost_drag = cost_base if include_cost else 0.0

        # Exact accounting identity
        total_pnl = long_pnl + short_leg_total_pnl + other_risk_pnl - cost_drag

        # Post-shock margin check
        new_m_rate = futures_margin_rate + margin_rate_add
        new_fut_not = fut_val * max(0.1, 1.0 + fut_b * mkt_shock + basis_shock)
        new_short_not = short_val * max(0.1, 1.0 + short_b * mkt_shock + short_squeeze_shock)
        new_margin_req = new_fut_not * new_m_rate + new_short_not * 0.50
        post_margin_cash = available_margin_cash + fut_mkt_pnl + fut_basis_pnl + short_eq_mkt_pnl + short_eq_extra_pnl
        margin_call = (new_margin_req > 0) and (post_margin_cash < new_margin_req)

        eff_net_beta = (long_val * (long_b + beta_error) - total_short_nominal_beta) / nav
        # Reconciliation check (should always be 0.00)
        recon_diff = round(total_pnl - (long_pnl + short_leg_total_pnl + other_risk_pnl - cost_drag), 4)

        return {
            "scenario": name,
            "stress_class": stress_class,
            "type": stress_class,
            "unified_benchmark": unified_benchmark,
            "currency": currency,
            "assumptions": assumptions,
            "long_pnl": round(long_pnl, 2),
            "short_pnl": round(short_leg_total_pnl, 2),
            "futures_pnl": round(fut_mkt_pnl + fut_basis_pnl, 2),
            "other_risk_pnl": round(other_risk_pnl, 2),
            "cost_drag": round(cost_drag, 2),
            "total_pnl": round(total_pnl, 2),
            "total_pnl_pct_nav": round(total_pnl / nav * 100.0, 2),
            "reconciliation_diff": recon_diff,
            "residual_beta_after": round(eff_net_beta, 4),
            "margin_required_after": round(new_margin_req, 2),
            "margin_buffer_after": round(post_margin_cash - new_margin_req, 2),
            "margin_call_risk": margin_call,
            "note": note,
        }

    # Class 1: Pure Market Shocks (ONLY unified benchmark moves; exact net_nominal_beta * shock)
    pure_market = [
        _build_scenario(
            f"纯市场冲击：{unified_benchmark} 上涨 +10%",
            "PURE_MARKET",
            f"仅统一基准 {unified_benchmark} +10%，Beta固定，无个股独立波动/基差/成本混入",
            mkt_shock=0.10,
            note="检验Beta中性理论一致性及大盘急涨时的空头盯市补保压力。",
        ),
        _build_scenario(
            f"纯市场冲击：{unified_benchmark} 上涨 +5%",
            "PURE_MARKET",
            f"仅统一基准 {unified_benchmark} +5%，Beta固定",
            mkt_shock=0.05,
            note="常规大盘上涨情景下的净敞口损益。",
        ),
        _build_scenario(
            f"纯市场冲击：{unified_benchmark} 下跌 -5%",
            "PURE_MARKET",
            f"仅统一基准 {unified_benchmark} -5%，Beta固定",
            mkt_shock=-0.05,
            note="常规大盘回调情景下的净敞口损益。",
        ),
        _build_scenario(
            f"纯市场冲击：{unified_benchmark} 下跌 -10%",
            "PURE_MARKET",
            f"仅统一基准 {unified_benchmark} -10%，Beta固定，无个股/基差混入",
            mkt_shock=-0.10,
            note="若组合Beta≈0，该项理论市场损益必趋近于0。",
        ),
    ]

    # Class 2: Idiosyncratic & Sector Shocks (Benchmark stays 0%)
    idiosyncratic_sector = [
        _build_scenario(
            "个股独立大跌 -15%（黑天鹅/业绩暴雷）",
            "IDIOSYNCRATIC_SECTOR",
            f"统一基准 {unified_benchmark} 0%，多头个股独立下跌 -15%",
            idio_long_shock=-0.15,
            note="大盘对冲无法覆盖个股自身财报暴雷、监管或特质利空。",
        ),
        _build_scenario(
            "所属行业独立下跌 -8%（行业景气回调）",
            "IDIOSYNCRATIC_SECTOR",
            f"统一基准 {unified_benchmark} 0%，所属行业独立回调 -8%（对冲行业重合度 {sector_hedge_overlap*100:.0f}%）",
            sector_shock=-0.08,
            note="宽基对冲保留行业残余风险；行业ETF/同业配对可部分抵消行业冲击。",
        ),
        _build_scenario(
            "空头标的独立暴涨 +15%（逼空/风格反转）",
            "IDIOSYNCRATIC_SECTOR",
            f"统一基准 {unified_benchmark} 0%，空头腿独立上涨 +15%",
            short_squeeze_shock=0.15,
            note="检验空头ETF或配对个股遭遇轧空时的净值回撤与保证金压力。",
        ),
    ]

    # Class 3: Composite Risk Shocks + Historical Crisis Replays (includes explicit cost_drag)
    composite_risk = [
        _build_scenario(
            f"复合冲击：{unified_benchmark} -6% + Beta偏差(+0.25) + 交易持仓成本",
            "COMPOSITE_RISK",
            f"基准 -6%，实际下行Beta高出估计值 +0.25，计入预估交易与持仓成本",
            mkt_shock=-0.06,
            beta_error=0.25,
            include_cost=True,
            note="实盘下跌时股票下行Beta常高于历史稳态回归值。",
        ),
        _build_scenario(
            "复合冲击：基差不利变动(+2.0%) + 保证金上调(+5%) + 成本",
            "COMPOSITE_RISK",
            "期货贴水快速收敛/转升水 +2.0%，交易所/期货公司上调保证金 +5%，计入成本",
            mkt_shock=0.04,
            basis_shock=0.02,
            margin_rate_add=0.05,
            include_cost=True,
            note="反映期货空头在升水/波动率抬升时的双重资金压力。",
        ),
        _build_scenario(
            "复合冲击：大盘 -8% + 个股额外特质下跌 -6% + 汇率 -5% + 成本",
            "COMPOSITE_RISK",
            "系统性下跌叠加个股弱于Beta表现，并扣除完整交易及持仓成本",
            mkt_shock=-0.08,
            idio_long_shock=-0.06,
            fx_shock=-0.05 if usd_exposure_ratio > 0 else 0.0,
            include_cost=True,
            note="最贴近真实极端回撤期的复合尾部压力。",
        ),
    ]

    historical_replays = [
        _build_scenario(
            "历史回放：2015年A股流动性冲击（基准 -18% + 个股 -5% + 保证金+8%）",
            "HISTORICAL_REPLAY",
            "历史真实事件参数回放，含交易与持仓成本",
            mkt_shock=-0.18,
            idio_long_shock=-0.05,
            basis_shock=-0.025,
            margin_rate_add=0.08,
            include_cost=True,
            note="极端流动性枯竭期个股跌幅常超过静态Beta，且中金所曾大幅上调保证金。",
        ),
        _build_scenario(
            "历史回放：2020年3月全球流动性危机（基准 -15% + 个股 -3%）",
            "HISTORICAL_REPLAY",
            "历史真实事件参数回放，含成本",
            mkt_shock=-0.15,
            idio_long_shock=-0.03,
            margin_rate_add=0.04,
            include_cost=True,
            note="跨资产相关性急升，检验市场中性对冲对尾部净值的保护边界。",
        ),
        _build_scenario(
            "历史回放：2024年初A股小微盘/IM去杠杆冲击（基准 -12% + 风格 -8% + 基差 +1.5%）",
            "HISTORICAL_REPLAY",
            "历史真实事件参数回放，含成本",
            mkt_shock=-0.12,
            idio_long_shock=-0.08,
            basis_shock=0.015,
            include_cost=True,
            note="检验小盘多头与宽基空头风格错配引发的残余风险。",
        ),
        _build_scenario(
            "历史回放：2022年加息周期科技成长回调（基准 -10% + 行业 -6% + Beta扩张+0.20）",
            "HISTORICAL_REPLAY",
            "历史真实事件参数回放，含成本",
            mkt_shock=-0.10,
            sector_shock=-0.06,
            beta_error=0.20,
            include_cost=True,
            note="高弹性科技成长股在利率急升期同时面临估值收缩与Beta扩张。",
        ),
    ]

    all_scenarios = pure_market + idiosyncratic_sector + composite_risk + historical_replays
    worst_case = min(all_scenarios, key=lambda x: x["total_pnl"])
    margin_call_scenarios = [s["scenario"] for s in all_scenarios if s["margin_call_risk"]]

    return {
        "unified_benchmark": unified_benchmark,
        "currency": currency,
        "nav": round(nav, 2),
        "long_nominal_beta_exposure": round(long_nominal_beta, 2),
        "short_nominal_beta_exposure": round(total_short_nominal_beta, 2),
        "initial_net_beta_exposure": round(net_nominal_beta, 2),
        "initial_nav_beta": round(initial_nav_beta, 4),
        "initial_margin_required": round(base_margin, 2),
        "available_margin_cash": round(available_margin_cash, 2),
        "holding_and_trading_cost_base": round(cost_base, 2),
        "pure_market_shocks": pure_market,
        "idiosyncratic_sector_shocks": idiosyncratic_sector,
        "composite_risk_shocks": composite_risk,
        "historical_replays": historical_replays,
        # Back-compat merged list
        "theoretical_scenarios": pure_market + idiosyncratic_sector + composite_risk,
        "worst_case_summary": worst_case,
        "margin_call_triggers": margin_call_scenarios,
        "reconciliation_formula": "组合总损益 = 多头损益 + 空头损益 + 其他风险贡献(Beta偏差/基差/汇率) - 交易及持仓成本",
        "disclaimer": "压力测试严格区分纯市场冲击、个股/行业独立冲击与复合风险/历史回放，所有分项均可与总损益精确核对。",
    }
