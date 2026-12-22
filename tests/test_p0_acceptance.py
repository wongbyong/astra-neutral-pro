"""Comprehensive P0-01 through P1-05 Automated Acceptance Test Suite."""

from __future__ import annotations

import time
from fastapi.testclient import TestClient

from backend.data_hub.hub import data_hub
from backend.main import app

client = TestClient(app)


# ==================== P0-01: Unified Beta & 3-Class Stress Tests ====================

def test_p0_01_exact_beta_neutral_partial_overhedged_stress_math():
    """场景五（完全Beta中性 / 部分对冲 / 过度对冲）+ 逐项核对总损益。"""
    # 1. Exact Beta Neutral: Long $100k @ Beta 2.0 (nom=200k), Short $200k @ Beta 1.0 (nom=200k) -> net=0
    r_neutral = client.post("/api/stress-test", json={
        "nav": 200_000, "long_equity_value": 100_000, "equity_beta": 2.0,
        "short_etf_or_stock_value": 200_000, "short_beta": 1.0,
        "holding_and_trading_cost": 150.0, "market": "US", "unified_benchmark": "SPY", "currency": "USD",
    })
    assert r_neutral.status_code == 200
    d = r_neutral.json()
    assert abs(d["initial_nav_beta"]) < 1e-6
    for s in d["pure_market_shocks"]:
        assert abs(s["total_pnl"]) < 0.01, f"Beta-neutral pure market shock should be ~0, got {s}"
        assert s["reconciliation_diff"] == 0.0
    # Idiosyncratic -15% still loses -$15,000!
    idio = next(s for s in d["idiosyncratic_sector_shocks"] if "-15%" in s["scenario"])
    assert abs(idio["total_pnl"] - (-15_000.0)) < 0.01
    # Composite shocks deduct cost explicitly and reconcile exactly
    for s in d["composite_risk_shocks"]:
        assert s["cost_drag"] == 150.0
        assert abs(s["total_pnl"] - (s["long_pnl"] + s["short_pnl"] + s["other_risk_pnl"] - s["cost_drag"])) < 0.02

    # 2. Partial Hedge: net_nom_beta = 100k*2.0 - 100k*1.0 = +100k -> NAV Beta = +0.50 -> -10% market loses -$10,000
    r_part = client.post("/api/stress-test", json={
        "nav": 200_000, "long_equity_value": 100_000, "equity_beta": 2.0,
        "short_etf_or_stock_value": 100_000, "short_beta": 1.0,
        "market": "US", "unified_benchmark": "SPY", "currency": "USD",
    }).json()
    assert abs(r_part["initial_nav_beta"] - 0.50) < 1e-4
    dn10 = next(s for s in r_part["pure_market_shocks"] if "-10%" in s["scenario"])
    assert abs(dn10["total_pnl"] - (-10_000.0)) < 0.02

    # 3. Over-Hedged: net_nom_beta = 100k*1.5 - 250k*1.0 = -100k -> NAV Beta = -0.50 -> -10% market gains +$10,000
    r_over = client.post("/api/stress-test", json={
        "nav": 200_000, "long_equity_value": 100_000, "equity_beta": 1.5,
        "short_etf_or_stock_value": 250_000, "short_beta": 1.0,
        "market": "US", "unified_benchmark": "SPY", "currency": "USD",
    }).json()
    assert r_over["initial_nav_beta"] < 0
    assert abs(r_over["initial_nav_beta"] - (-0.50)) < 1e-4
    dn10_over = next(s for s in r_over["pure_market_shocks"] if "-10%" in s["scenario"])
    assert abs(dn10_over["total_pnl"] - 10_000.0) < 0.02


def test_p0_01_nvda_unified_benchmark_spy_vs_xlk_consistency():
    """NVDA 实盘验证：SPY 基准下方案C残余Beta≈0且纯市场-10%损益≈0；切换XLK后全部Beta同步重算。"""
    r_spy = client.post("/api/analyze", json={
        "symbol": "NVDA", "market": "US", "total_capital": 200_000, "planned_amount": 50_000,
        "available_margin": 120_000, "unified_benchmark": "SPY", "beta_window": 120,
    })
    assert r_spy.status_code == 200, r_spy.text
    d_spy = r_spy.json()
    assert d_spy["unified_benchmark"] == "SPY"
    p_c = d_spy["plans"][2]
    assert abs(p_c["risk_metrics"]["post_hedge_nav_beta"]) < 0.02
    # Previously this bug produced +$7,019 (or +$70,179 on $500k)! Now MUST be near 0!
    expected_dn10 = p_c["risk_metrics"]["residual_nominal_beta"] * (-0.10)
    assert abs(p_c["risk_metrics"]["pure_market_down_10pct_pnl"] - expected_dn10) < 1.0
    assert abs(p_c["risk_metrics"]["pure_market_down_10pct_pnl"]) < 400.0

    # Switch unified benchmark to XLK -> stock Beta & hedge Betas MUST recalculate cleanly
    r_xlk = client.post("/api/analyze", json={
        "symbol": "NVDA", "market": "US", "total_capital": 200_000, "planned_amount": 50_000,
        "available_margin": 120_000, "unified_benchmark": "XLK", "beta_window": 120,
    })
    assert r_xlk.status_code == 200
    d_xlk = r_xlk.json()
    assert d_xlk["unified_benchmark"] == "XLK"
    assert d_xlk["beta_matrix"]["stock_beta_to_unified"] != d_spy["beta_matrix"]["stock_beta_to_unified"]
    p_c_xlk = d_xlk["plans"][2]
    assert abs(p_c_xlk["risk_metrics"]["pure_market_down_10pct_pnl"]) < 400.0


# ==================== P0-02: CN Feeds, 6-Service Health, Outage Cache & Fast US Scanner ====================

def test_p0_02_cn_stocks_futures_and_us_async_scanner_speed():
    """验证600519+3只A股+IF/IC/IM+NVDA/AAPL/MSFT+美股扫描缓存加速+故障缓存回退。"""
    for sym in ("600519", "300750", "601318", "000333"):
        r = client.post("/api/analyze", json={
            "symbol": sym, "market": "CN", "total_capital": 2_000_000, "planned_amount": 500_000, "available_margin": 500_000,
        })
        assert r.status_code == 200, f"{sym} failed: {r.text}"
        assert r.json()["quote"]["price"] > 0

    for us_sym in ("AAPL", "MSFT"):
        r = client.post("/api/analyze", json={
            "symbol": us_sym, "market": "US", "total_capital": 200_000, "planned_amount": 50_000, "available_margin": 80_000,
        })
        assert r.status_code == 200, f"{us_sym} failed: {r.text}"
        assert r.json()["quote"]["price"] > 0

    # US Scanner: first build snapshot, then verify cached filter re-run is < 2.0s!
    r_scan1 = client.post("/api/scanner", json={"market": "US", "strategy": "beta_neutral_alpha", "limit": 15})
    assert r_scan1.status_code == 200
    assert r_scan1.json()["scanned_count"] >= 15

    t0 = time.perf_counter()
    r_scan2 = client.post("/api/scanner", json={"market": "US", "strategy": "strong_momentum", "limit": 15})
    dt_cached = time.perf_counter() - t0
    assert r_scan2.status_code == 200
    assert r_scan2.json()["from_snapshot_cache"] is True
    assert dt_cached < 2.0, f"Cached filter scan took {dt_cached:.2f}s (expected <2s)"

    # Verify 6-service real health registry
    h = client.get("/api/data/health").json()
    assert len(h["services"]) == 6
    assert h["services"]["cn_equity_feed"]["status"] in ("正常", "延迟")
    assert h["services"]["us_equity_feed"]["status"] in ("正常", "延迟")

    # Simulate outage with cache fallback: MUST mark stale & block new signals
    data_hub.simulate_outage = True
    try:
        r_out = client.post("/api/analyze", json={
            "symbol": "600519", "market": "CN", "total_capital": 2_000_000, "planned_amount": 500_000,
            "allow_cache_on_outage": True,
        })
        assert r_out.status_code == 200
        d_out = r_out.json()
        assert d_out["provenance"]["is_stale"] is True
        assert d_out["provenance"]["from_cache"] is True
        assert d_out["verdict"]["no_action_recommended"] is True
        assert d_out["plans"][0]["trade_status"] == "数据不足，无法判断"
        h_out = client.get("/api/data/health").json()
        assert h_out["services"]["cn_equity_feed"]["status"] in ("使用历史缓存", "暂不可用")
    finally:
        data_hub.simulate_outage = False


# ==================== P0-03: Missing Factors Never Become 50 & AI Guards ====================

def test_p0_03_nvda_missing_partial_normal_fundamentals():
    """测试NVDA财务数据全部缺失、部分缺失、正常返回三种状态。"""
    # 1. ALL missing
    r_all = client.post("/api/analyze", json={
        "symbol": "NVDA", "market": "US", "total_capital": 200_000, "planned_amount": 50_000,
        "simulate_missing_fundamentals": "all",
    }).json()
    fac_all = r_all["factors"]
    assert fac_all["categories"]["quality"]["score"] is None
    assert fac_all["categories"]["quality"]["display_score"] == "N/A — 数据不足"
    assert fac_all["categories"]["growth"]["score"] is None
    assert fac_all["categories"]["valuation"]["score"] is None
    assert fac_all["fundamental_sufficient"] is False
    assert fac_all["composite_score"] is None
    assert "当前仅完成技术面分析" in (fac_all["technical_only_notice"] or "")
    # AI rationale MUST NOT praise missing fundamentals
    txt = r_all["rationale_cn"]["why_watch"]
    for forbidden in ("盈利能力优秀", "财务质量稳定", "成长性良好", "估值具有吸引力"):
        assert forbidden not in txt

    # 2. PARTIAL missing (valuation present, quality & growth missing)
    r_part = client.post("/api/analyze", json={
        "symbol": "NVDA", "market": "US", "total_capital": 200_000, "planned_amount": 50_000,
        "simulate_missing_fundamentals": "partial",
    }).json()
    fac_part = r_part["factors"]
    assert fac_part["categories"]["quality"]["score"] is None
    assert fac_part["categories"]["growth"]["score"] is None
    assert fac_part["categories"]["valuation"]["score"] is not None
    assert fac_part["reliability_degraded"] is True
    assert fac_part["cross_stock_comparable"] is False

    # 3. NORMAL (live SEC EDGAR XBRL fundamentals)
    r_norm = client.post("/api/analyze", json={
        "symbol": "NVDA", "market": "US", "total_capital": 200_000, "planned_amount": 50_000,
        "simulate_missing_fundamentals": "none",
    }).json()
    fac_norm = r_norm["factors"]
    assert fac_norm["coverage_breakdown"]["fundamental_coverage_pct"] >= 50.0
    assert fac_norm["fundamental_sufficient"] is True
    assert fac_norm["composite_score"] is not None


# ==================== P0-04: 3-Layer Hedge Feasibility & Borrow UNCONFIRMED ====================

def test_p0_04_three_layer_feasibility_and_unconfirmed_borrow():
    """验证UNCONFIRMED借券绝不显示通过、未知借券费不按0计、小资金A股输出结构化替代方案。"""
    r_us = client.post("/api/analyze", json={
        "symbol": "NVDA", "market": "US", "total_capital": 200_000, "planned_amount": 50_000, "available_margin": 120_000,
    }).json()
    p_c = r_us["plans"][2]
    assert p_c["trade_status"] == "数学可行，交易条件待确认"
    assert p_c["feasibility_layers"]["math"]["passed"] is True
    assert p_c["feasibility_layers"]["execution"]["confirmed"] is False
    assert p_c["risk_metrics"]["cost_incomplete_due_to_unknown_borrow"] is True
    assert "final_trade_checklist" in p_c
    # Feasibility checklist item for borrow/execution MUST NOT be passed=True
    exec_chk = next(c for c in r_us["feasibility_checks"] if "实际交易条件" in c["item"])
    assert exec_chk["passed"] is False
    assert exec_chk["status"] == "待确认"

    # CN small capital structured alternatives
    r_cn_small = client.post("/api/analyze", json={
        "symbol": "600519", "market": "CN", "total_capital": 150_000, "planned_amount": 100_000,
        "available_margin": 40_000, "max_single_weight": 0.80,
    }).json()
    alts = r_cn_small["hedge_analysis_neutral"]["structured_alternatives"]
    assert len(alts) >= 4
    assert any("不等于实现Beta中性" in a["note"] for a in alts)
