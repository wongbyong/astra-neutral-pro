"""Additional tests: Private Vault Auth Isolation, Manual Execution Confirmation, Daily Attribution & Historical Validation."""

from __future__ import annotations

import secrets
from fastapi.testclient import TestClient

from backend.main import app

client = TestClient(app)


def test_private_vault_auth_isolation_and_manual_confirmation():
    # Unauthenticated request MUST be rejected (HTTP 401)
    r_unauth = client.get("/api/vault/portfolio")
    assert r_unauth.status_code == 401

    uname = f"trader_{secrets.token_hex(4)}"
    reg = client.post("/api/auth/register", json={"username": uname, "password": "StrongPassword123"})
    assert reg.status_code == 200, reg.text
    token = reg.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Save pending plan (must NOT automatically enter holdings)
    save = client.post("/api/vault/pending-plans", headers=headers, json={
        "market": "CN",
        "symbol": "600519",
        "plan_name": "方案C：接近Beta中性",
        "plan_data": {
            "stock_leg": {"symbol": "600519", "name": "贵州茅台", "reference_price": 1500.0, "candidate_shares": 300},
            "hedge_leg": {"instrument_code": "IF2701", "instrument_name": "沪深300股指期货", "direction": "SHORT", "actual_integer_qty": 1, "hedge_notional": 1200000.0},
        },
    })
    assert save.status_code == 200
    pid = save.json()["id"]

    # Before confirmation, holdings must still be empty
    pf_before = client.get("/api/vault/portfolio", headers=headers).json()
    assert len(pf_before["holdings"]) == 0
    assert len(pf_before["pending_plans"]) == 1

    # User manually confirms execution -> records stock + short future into holdings
    conf = client.post(f"/api/vault/pending-plans/{pid}/confirm", headers=headers, json={"fill_price": 1505.0, "fill_shares": 300})
    assert conf.status_code == 200
    assert len(conf.json()["created_holding_ids"]) == 2

    # Evaluate live portfolio + attribution + risk alerts
    pf_after = client.get("/api/vault/portfolio", headers=headers).json()
    assert len(pf_after["holdings"]) == 2
    assert pf_after["books"]["CNY"]["futures_notional_exposure"] > 0
    assert pf_after["books"]["CNY"]["futures_margin_used"] > 0
    assert pf_after["books"]["CNY"]["futures_notional_exposure"] > pf_after["books"]["CNY"]["futures_margin_used"]
    assert "daily_attribution" in pf_after
    assert len(pf_after["daily_review_cn"]) >= 1


def test_historical_walk_forward_validation_cn():
    resp = client.get("/api/validation/backtest?market=CN&rebalance_days=20")
    assert resp.status_code == 200, resp.text
    d = resp.json()
    assert d["status"] == "OK"
    assert d["periods_tested"] >= 4
    assert "beta_hedged_top_tier" in d["metrics"]
    assert "failed_samples" in d
