"""Automated End-to-End Business Scenario Test Suite (Section 29 — All 7 Scenarios)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.data_hub.hub import data_hub
from backend.main import app

client = TestClient(app)


def test_scenario_1_cn_stock_and_cffex_futures():
    """场景一：输入真实A股股票与计划投资金额 -> 真实行情、走势、因子、Beta、IF/IH/IC/IM比较与整数手对冲方案。"""
    resp = client.post("/api/analyze", json={
        "symbol": "600519",
        "market": "CN",
        "total_capital": 3_000_000,
        "planned_amount": 1_200_000,
        "horizon_days": 20,
        "available_margin": 600_000,
        "max_single_weight": 0.50,
    })
    assert resp.status_code == 200, resp.text
    d = resp.json()
    assert d["symbol"] == "600519"
    assert d["market"] == "CN"
    assert d["quote"]["price"] > 0
    assert d["provenance"]["sync_status"] in ("OK", "DEGRADED_CACHE")
    assert d["trend"]["classification"] in (
        "上升趋势较强", "突破观察", "回调观察", "高位风险", "趋势减弱", "下降趋势", "走势不明确"
    )
    assert 0 <= d["factors"]["composite_score"] <= 100
    assert len(d["beta_matrix"]["benchmarks"]) >= 3
    hedge = d["hedge_analysis_neutral"]
    assert len(hedge["comparisons"]) >= 3  # IF, IH, IC, IM compared
    assert len(d["plans"]) == 3  # Plan A, B, C
    # Check actual tradable contract code (not continuous IF0)
    dom_code = hedge["best_instrument"]["dominant_contract_code"]
    assert not dom_code.endswith("0"), f"Expected tradable month contract, got {dom_code}"


def test_scenario_2_mode_b_scanner_to_trade_plan():
    """场景二：模式B扫描股票池 -> 真实因子排名 -> 选择榜首生成交易计划。"""
    resp = client.post("/api/scanner", json={
        "market": "CN",
        "strategy": "beta_neutral_alpha",
        "horizon_days": 20,
        "limit": 10,
    })
    assert resp.status_code == 200, resp.text
    d = resp.json()
    assert d["scanned_count"] >= 10
    assert len(d["results"]) >= 5
    top_sym = d["results"][0]["symbol"]
    assert d["results"][0]["rank"] == 1
    # Chain directly into trade plan
    resp2 = client.post("/api/analyze", json={
        "symbol": top_sym,
        "market": "CN",
        "total_capital": 2_000_000,
        "planned_amount": 500_000,
    })
    assert resp2.status_code == 200
    assert resp2.json()["symbol"] == top_sym


def test_scenario_3_incremental_portfolio_beta_and_existing_short_futures():
    """场景三：已有A股持仓与空头期货，再加入新股票 -> 计算前后Beta变化及增量期货手数（不重复开仓）。"""
    resp = client.post("/api/analyze", json={
        "symbol": "300750",
        "market": "CN",
        "total_capital": 4_000_000,
        "planned_amount": 800_000,
        "available_margin": 800_000,
        "existing_positions": [
            {"symbol": "600519", "market_value": 900_000, "beta": 0.90},
            {"symbol": "601318", "market_value": 700_000, "beta": 1.15},
        ],
        "existing_short_futures": [
            {"symbol": "IF2606", "quantity": 1},
        ],
    })
    assert resp.status_code == 200, resp.text
    d = resp.json()
    pbi = d["portfolio_beta_impact"]
    assert pbi["after"]["gross_long"] > pbi["before"]["gross_long"]
    assert pbi["delta_nominal_beta_exposure"] > 0
    # Verify existing 1 lot IF is tracked so delta_short_lots = total - 1
    if_comp = next((c for c in d["hedge_analysis_neutral"]["comparisons"] if c["product"] == "IF"), None)
    assert if_comp is not None
    assert if_comp["existing_short_lots"] == 1
    opt = if_comp["recommended_option"]
    assert opt["delta_short_lots"] == opt["total_short_lots"] - 1


def test_scenario_4_us_stock_etf_and_pairs_hedge():
    """场景四：美股标的 -> 比较指数ETF、行业ETF及同行业股票配对（协整检验与借券免责声明）。"""
    resp = client.post("/api/analyze", json={
        "symbol": "NVDA",
        "market": "US",
        "total_capital": 200_000,
        "planned_amount": 50_000,
        "horizon_days": 20,
        "available_margin": 80_000,
    })
    assert resp.status_code == 200, resp.text
    d = resp.json()
    assert d["market"] == "US"
    assert d["quote"]["price"] > 0
    hedge = d["hedge_analysis_neutral"]
    types_found = {c["hedge_type"] for c in hedge["comparisons"]}
    assert "INDEX_ETF" in types_found
    assert "SECTOR_ETF" in types_found
    assert "STOCK_PAIR" in types_found
    assert len(hedge["pair_analyses"]) >= 1
    assert "cointegration_pvalue" in hedge["pair_analyses"][0]


def test_scenario_5_small_capital_futures_infeasible():
    """场景五：资金不足以做合理整数手股指期货对冲 -> 明确识别不可行并提供替代方案，不强迫对冲。"""
    resp = client.post("/api/analyze", json={
        "symbol": "600519",
        "market": "CN",
        "total_capital": 150_000,
        "planned_amount": 100_000,
        "available_margin": 40_000,
        "max_single_weight": 0.80,
    })
    assert resp.status_code == 200, resp.text
    d = resp.json()
    hedge = d["hedge_analysis_neutral"]
    assert hedge["feasible"] is False
    assert "当前资金规模下没有合适的整数手对冲方案" in (hedge["infeasible_message"] or "")
    assert len(hedge["alternatives"]) >= 2
    plan_c = d["plans"][2]
    assert plan_c["feasible"] is False


def test_scenario_6_extreme_stress_test_and_margin_risk():
    """场景六：组合受极端市场冲击 -> 正确计算多头/期货/总损益、残余Beta与追加保证金预警。"""
    resp = client.post("/api/stress-test", json={
        "nav": 2_000_000,
        "long_equity_value": 1_500_000,
        "equity_beta": 1.10,
        "futures_short_notional": 1_500_000,
        "futures_margin_rate": 0.15,
        "available_margin_cash": 260_000,
        "market": "CN",
    })
    assert resp.status_code == 200, resp.text
    d = resp.json()
    assert len(d["theoretical_scenarios"]) >= 10
    assert len(d["historical_replays"]) >= 3
    # +10% rally on 1.5M short futures loses 150k -> margin cash drops to 110k < margin req -> MUST trigger margin call
    rally_10 = next(s for s in d["theoretical_scenarios"] if "+10%" in s["scenario"])
    assert rally_10["futures_pnl"] < 0
    assert rally_10["margin_call_risk"] is True


def test_scenario_7_data_outage_no_fabrication():
    """场景七：行情接口故障 -> 拒绝生成虚构价格与交易结论（HTTP 503 + fabricated_fallback=False）。"""
    data_hub.simulate_outage = True
    try:
        resp = client.post("/api/analyze", json={
            "symbol": "600519",
            "market": "CN",
            "total_capital": 1_000_000,
            "planned_amount": 200_000,
        })
        assert resp.status_code == 503
        body = resp.json()
        assert body["error"] == "MARKET_DATA_UNAVAILABLE"
        assert body["fabricated_fallback"] is False
    finally:
        data_hub.simulate_outage = False


def test_cvxpy_infeasibility_and_copilot():
    """补充验证：CVXPY 约束冲突明确报错不伪造权重 + AI操盘助手真实调用后端引擎。"""
    resp = client.post("/api/portfolio/optimize", json={
        "market": "CN",
        "symbols": ["600519", "000858"],
        "total_capital": 1_000_000,
        "method": "mean_var",
        "max_single_weight": 0.20,  # 2 stocks * 20% = 40% < 80% target -> impossible!
        "futures_margin_reserve_ratio": 0.20,
    })
    assert resp.status_code == 200
    assert resp.json()["feasible"] is False
    assert len(resp.json()["conflicts"]) >= 1

    # AI Copilot IC vs IM test
    c_resp = client.post("/api/copilot", json={"message": "我的股票组合有较多小盘股，帮我比较IC和IM"})
    assert c_resp.status_code == 200
    assert "IC" in c_resp.json()["reply"] and "IM" in c_resp.json()["reply"]
    assert len(c_resp.json()["tools_called"]) >= 1
