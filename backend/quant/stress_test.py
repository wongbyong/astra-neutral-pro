"""Section 22: Stress Testing & Historical Crisis Replay Engine."""

from __future__ import annotations

from typing import Any, Dict, List


def run_stress_tests(
    nav: float,
    long_equity_value: float,
    equity_beta: float,
    short_etf_or_stock_value: float = 0.0,
    short_beta: float = 1.0,
    futures_short_notional: float = 0.0,
    futures_margin_rate: float = 0.15,
    available_margin_cash: float = 300_000.0,
    market: str = "CN",
    usd_exposure_ratio: float = 0.0,
) -> Dict[str, Any]:
    """Run one-click theoretical stress scenarios + distinct historical crisis replays."""
    nav = max(1.0, float(nav))
    net_beta_exp = long_equity_value * equity_beta - short_etf_or_stock_value * short_beta - futures_short_notional
    base_margin = futures_short_notional * futures_margin_rate + short_etf_or_stock_value * 0.50

    def _calc(
        name: str,
        category: str,
        mkt_shock: float = 0.0,
        idio_long_shock: float = 0.0,
        short_squeeze_shock: float = 0.0,
        beta_error: float = 0.0,
        basis_widening: float = 0.0,
        margin_rate_add: float = 0.0,
        fx_shock: float = 0.0,
        note: str = "",
    ) -> Dict[str, Any]:
        eff_beta = equity_beta + beta_error
        long_pnl = long_equity_value * (eff_beta * mkt_shock + idio_long_shock)
        short_pnl = -short_etf_or_stock_value * (short_beta * mkt_shock + short_squeeze_shock)
        # Basis widening (futures discount deepens -> futures drop MORE than index -> short futures gains,
        # whereas basis narrowing / futures premium spike hurts short futures; test adverse basis spike +basis_widening)
        fut_pnl = -futures_short_notional * (mkt_shock + basis_widening)
        fx_pnl = nav * usd_exposure_ratio * fx_shock
        total_pnl = long_pnl + short_pnl + fut_pnl + fx_pnl
        new_margin_rate = futures_margin_rate + margin_rate_add
        new_futures_notional = futures_short_notional * (1.0 + mkt_shock + basis_widening)
        new_margin_req = new_futures_notional * new_margin_rate + short_etf_or_stock_value * (1.0 + mkt_shock + short_squeeze_shock) * 0.50
        # Account cash available for margin after futures MTM loss
        post_margin_cash = available_margin_cash + fut_pnl + short_pnl
        margin_call = (new_margin_req > 0) and (post_margin_cash < new_margin_req)
        return {
            "scenario": name,
            "type": category,  # THEORETICAL | HISTORICAL_REPLAY
            "long_pnl": round(long_pnl, 2),
            "short_pnl": round(short_pnl, 2),
            "futures_pnl": round(fut_pnl, 2),
            "fx_pnl": round(fx_pnl, 2),
            "total_pnl": round(total_pnl, 2),
            "total_pnl_pct_nav": round(total_pnl / nav * 100.0, 2),
            "residual_beta_after": round((long_equity_value * eff_beta - short_etf_or_stock_value * short_beta - futures_short_notional) / nav, 3),
            "margin_required_after": round(new_margin_req, 2),
            "margin_buffer_after": round(post_margin_cash - new_margin_req, 2),
            "margin_call_risk": margin_call,
            "note": note,
        }

    theoretical = [
        _calc("大盘上涨 +5%", "THEORETICAL", mkt_shock=0.05, note="检验期货空头保证金盯市补足压力"),
        _calc("大盘上涨 +10%", "THEORETICAL", mkt_shock=0.10, note="极端轧空行情下期货/空头追加保证金压力"),
        _calc("大盘下跌 -5%", "THEORETICAL", mkt_shock=-0.05, note="常规系统性回调下的对冲保护效果"),
        _calc("大盘下跌 -10%", "THEORETICAL", mkt_shock=-0.10, note="系统性暴跌（千股跌停/熔断级别）压力测试"),
        _calc("个股单独暴跌 -15%（黑天鹅）", "THEORETICAL", idio_long_shock=-0.15, note="财报暴雷/监管立案等特质风险，指数对冲无法覆盖"),
        _calc("所属行业突发下跌 -8%", "THEORETICAL", mkt_shock=-0.02, idio_long_shock=-0.06, note="行业政策冲击导致的残余行业风险"),
        _calc("空头标的暴涨 +15%（逼空）", "THEORETICAL", short_squeeze_shock=0.15, note="美股配对空头或单票空头遭遇轧空"),
        _calc("Beta估计偏差 (+0.25) 叠加下跌 -6%", "THEORETICAL", mkt_shock=-0.06, beta_error=0.25, note="实际下行Beta高于历史回归估计值导致对冲不足"),
        _calc("股指期货基差不利变动 (+2.0%升水冲击)", "THEORETICAL", basis_widening=0.02, note="贴水快速收敛或转升水导致期货空头基差亏损"),
        _calc("波动率飙升 + 保证金上调 +5%", "THEORETICAL", mkt_shock=0.04, margin_rate_add=0.05, note="交易所/期货公司临时提高保证金比例"),
        _calc("人民币/美元汇率波动 ±5%", "THEORETICAL", fx_shock=-0.05 if usd_exposure_ratio > 0 else 0.0, note="跨市场组合统一币种折算时的汇率冲击"),
    ]

    historical = [
        _calc(
            "历史回放：2015年A股流动性冲击（两周指数-18%、贴水剧烈波动）",
            "HISTORICAL_REPLAY",
            mkt_shock=-0.18,
            idio_long_shock=-0.05,
            basis_widening=-0.025,
            margin_rate_add=0.08,
            note="历史真实事件参数回放：极端流动性枯竭时个股跌幅常大于静态Beta，且中金所曾上调保证金。",
        ),
        _calc(
            "历史回放：2020年3月全球流动性危机（SPY/沪深单月急跌-15%）",
            "HISTORICAL_REPLAY",
            mkt_shock=-0.15,
            idio_long_shock=-0.03,
            margin_rate_add=0.04,
            note="历史真实事件参数回放：跨资产相关性趋近1，对冲仓位显著缓解净值回撤。",
        ),
        _calc(
            "历史回放：2024年1-2月A股小微盘/IM量化去杠杆冲击",
            "HISTORICAL_REPLAY",
            mkt_shock=-0.12,
            idio_long_shock=-0.08,
            basis_widening=0.015,
            note="历史真实事件参数回放：小盘多头与大盘/IM基差同时承压，验证风格错配与残余风险。",
        ),
        _calc(
            "历史回放：2022年美联储激进加息周期科技成长股回调",
            "HISTORICAL_REPLAY",
            mkt_shock=-0.10,
            idio_long_shock=-0.06,
            beta_error=0.20,
            note="历史真实事件参数回放：高估值成长股下行Beta扩张，需警惕风格因子回撤。",
        ),
    ]

    worst_case = min(theoretical + historical, key=lambda x: x["total_pnl"])
    margin_call_scenarios = [s["scenario"] for s in theoretical + historical if s["margin_call_risk"]]

    return {
        "nav": round(nav, 2),
        "initial_net_beta_exposure": round(net_beta_exp, 2),
        "initial_nav_beta": round(net_beta_exp / nav, 4),
        "initial_margin_required": round(base_margin, 2),
        "available_margin_cash": round(available_margin_cash, 2),
        "theoretical_scenarios": theoretical,
        "historical_replays": historical,
        "worst_case_summary": worst_case,
        "margin_call_triggers": margin_call_scenarios,
        "disclaimer": "压力测试区分“理论情景”与“历史真实事件参数回放”，不构成未来收益或成交价格保证。",
    }
