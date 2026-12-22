"""ASTRA NEUTRAL PRO — FastAPI Production Server (Upgraded for P0-01 to P1-05)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.config import BASE_DIR, CN_SCAN_UNIVERSE, US_SCAN_UNIVERSE
from backend.data_hub.hub import data_hub
from backend.data_hub.models import MarketDataUnavailableError
from backend.db import create_session, delete_session, init_databases, register_user, verify_token
from backend.quant.ai_copilot import run_ai_copilot
from backend.quant.backtest_validation import run_historical_validation
from backend.quant.market_regime import evaluate_market_regime
from backend.quant.portfolio_tracker import (
    add_holding,
    confirm_pending_plan_executed,
    delete_holding,
    evaluate_live_portfolio,
    import_holdings_csv,
    save_pending_plan,
    update_cash_account,
    update_user_settings,
)
from backend.quant.scanner import (
    STRATEGIES,
    cancel_scan_job,
    get_scan_job,
    scan_market_opportunities,
    start_async_scan,
)
from backend.quant.sizing_optimizer import optimize_multi_stock_portfolio
from backend.quant.stress_test import run_stress_tests
from backend.quant.trade_plan import generate_full_stock_decision_and_plans

init_databases()

app = FastAPI(
    title="ASTRA NEUTRAL PRO",
    description="AI-Powered Multi-Market Trading & Beta-Neutral Hedging Terminal",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(MarketDataUnavailableError)
async def _market_data_unavailable_handler(_request, exc: MarketDataUnavailableError):
    return JSONResponse(status_code=503, content=exc.to_dict())


def get_optional_user(authorization: Optional[str] = Header(default=None)) -> Optional[Dict[str, Any]]:
    return verify_token(authorization)


def require_user(authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    user = verify_token(authorization)
    if not user:
        raise HTTPException(status_code=401, detail="个人持仓与交易账本受私人账户保护，请先登录。")
    return user


# ---------- Request Schemas ----------

class AuthPayload(BaseModel):
    username: str
    password: str


class AnalyzeStockRequest(BaseModel):
    symbol: str
    market: Optional[str] = None
    total_capital: float = Field(default=1_000_000.0, gt=0)
    planned_amount: Optional[float] = Field(default=250_000.0, gt=0)
    horizon_days: int = Field(default=20, ge=1, le=252)
    target_beta_partial: float = Field(default=0.35, ge=-1.0, le=2.0)
    available_margin: float = Field(default=300_000.0, ge=0)
    max_single_weight: float = Field(default=0.25, gt=0.01, le=1.0)
    max_risk_budget_pct: float = Field(default=12.0, gt=1.0, le=50.0)
    allow_futures_or_short: bool = True
    unified_benchmark: Optional[str] = None
    beta_window: int = Field(default=120)
    custom_borrow_rate_pct: Optional[float] = None
    existing_positions: List[Dict[str, Any]] = Field(default_factory=list)
    existing_short_futures: List[Dict[str, Any]] = Field(default_factory=list)
    existing_short_positions: List[Dict[str, Any]] = Field(default_factory=list)
    force_refresh: bool = False
    allow_cache_on_outage: bool = False
    simulate_missing_fundamentals: str = "none"


class ScannerRequest(BaseModel):
    market: str = "CN"
    strategy: str = "beta_neutral_alpha"
    sector_filter: Optional[str] = None
    cap_tier: str = "all"
    horizon_days: int = 20
    max_volatility_pct: float = 65.0
    min_avg_amount: float = 0.0
    allow_short: bool = False
    limit: int = 25
    force_refresh: bool = False


class PortfolioOptimizeRequest(BaseModel):
    market: str = "CN"
    symbols: List[str]
    total_capital: float = Field(default=2_000_000.0, gt=0)
    method: str = "mean_var"
    max_single_weight: float = 0.30
    max_sector_weight: float = 0.50
    max_gross_exposure: float = 1.0
    futures_margin_reserve_ratio: float = 0.20
    risk_aversion: float = 4.0
    target_beta: float = 0.0
    available_margin: float = 500_000.0


class StressTestRequest(BaseModel):
    nav: float = Field(default=1_000_000.0, gt=0)
    long_equity_value: float = Field(default=600_000.0, ge=0)
    equity_beta: float = 1.05
    short_etf_or_stock_value: float = 0.0
    short_beta: float = 1.0
    futures_short_notional: float = 0.0
    futures_beta: float = 1.0
    futures_margin_rate: float = 0.15
    available_margin_cash: float = 300_000.0
    market: str = "CN"
    unified_benchmark: Optional[str] = None
    currency: Optional[str] = None
    holding_and_trading_cost: float = 0.0
    sector_hedge_overlap: float = 0.0
    usd_exposure_ratio: float = 0.0


class HoldingCreate(BaseModel):
    symbol: str
    market: Optional[str] = None
    asset_type: str = "STOCK"
    name: Optional[str] = None
    direction: str = "LONG"
    quantity: float = Field(gt=0)
    entry_price: float = Field(gt=0)
    entry_date: Optional[str] = None
    currency: Optional[str] = None
    multiplier: Optional[float] = None
    margin_rate: Optional[float] = None
    fees_paid: float = 0.0
    realized_pnl: float = 0.0
    notes: str = ""


class CashUpdate(BaseModel):
    currency: str
    cash_available: float = Field(ge=0)
    futures_margin_cash: float = Field(ge=0)


class CsvImportRequest(BaseModel):
    csv_text: str


class SavePlanRequest(BaseModel):
    market: str
    symbol: str
    plan_name: str
    plan_data: Dict[str, Any]


class ConfirmPlanRequest(BaseModel):
    fill_price: Optional[float] = None
    fill_shares: Optional[float] = None
    hedge_fill_price: Optional[float] = None
    hedge_fill_qty: Optional[float] = None
    fees_paid: float = 0.0


class CopilotRequest(BaseModel):
    message: str
    context: Optional[Dict[str, Any]] = None


# ---------- Core System & Per-Service Real Health Endpoints (P0-02) ----------

@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "service": "ASTRA NEUTRAL PRO",
        "version": "2.0.0",
        "no_auto_execution": True,
        "service_health": data_hub.health.snapshot(),
        "data_sources": data_hub.get_data_sources_status(),
    }


@app.get("/api/data/health")
def get_service_health():
    return data_hub.health.snapshot()


@app.get("/api/meta/universe")
def get_universe_catalog():
    return {
        "CN": CN_SCAN_UNIVERSE,
        "US": US_SCAN_UNIVERSE,
        "strategies": {k: {"name": v["name"], "name_en": v["name_en"], "desc": v["desc"]} for k, v in STRATEGIES.items()},
    }


@app.get("/api/data/sources")
def get_data_sources():
    audit_path = BASE_DIR / "OPEN_SOURCE_AUDIT.md"
    audit_md = audit_path.read_text(encoding="utf-8") if audit_path.exists() else ""
    return {"sources": data_hub.get_data_sources_status(), "open_source_audit_md": audit_md}


@app.get("/api/data/futures/cn")
def get_cn_futures(force_refresh: bool = False):
    return data_hub.get_cffex_futures(force_refresh=force_refresh)


@app.get("/api/data/fx")
def get_fx(force_refresh: bool = False):
    return data_hub.get_fx_usdcny(force_refresh=force_refresh)


@app.get("/api/regime")
def get_market_regime(market: str = Query(default="ALL"), force_refresh: bool = False):
    m = market.upper()
    if m == "ALL":
        res: Dict[str, Any] = {}
        for mk in ("CN", "US"):
            try:
                res[mk] = evaluate_market_regime(mk, force_refresh=force_refresh)
            except MarketDataUnavailableError as exc:
                res[mk] = exc.to_dict()
        return res
    return evaluate_market_regime(m, force_refresh=force_refresh)


# ---------- Mode A & Mode B Quant Endpoints ----------

@app.post("/api/analyze")
def analyze_stock_and_plans(req: AnalyzeStockRequest):
    return generate_full_stock_decision_and_plans(
        raw_symbol=req.symbol,
        market_hint=req.market,
        total_capital=req.total_capital,
        planned_amount=req.planned_amount,
        horizon_days=req.horizon_days,
        target_beta_partial=req.target_beta_partial,
        available_margin=req.available_margin,
        max_single_weight=req.max_single_weight,
        max_risk_budget_pct=req.max_risk_budget_pct,
        allow_futures_or_short=req.allow_futures_or_short,
        unified_benchmark=req.unified_benchmark,
        beta_window=req.beta_window,
        custom_borrow_rate_pct=req.custom_borrow_rate_pct,
        existing_positions=req.existing_positions,
        existing_short_futures=req.existing_short_futures,
        existing_short_positions=req.existing_short_positions,
        force_refresh=req.force_refresh,
        allow_cache_on_outage=req.allow_cache_on_outage,
        simulate_missing_fundamentals=req.simulate_missing_fundamentals,
    )


@app.post("/api/scanner")
def run_scanner(req: ScannerRequest):
    return scan_market_opportunities(
        market=req.market,
        strategy=req.strategy,
        sector_filter=req.sector_filter,
        cap_tier=req.cap_tier,
        horizon_days=req.horizon_days,
        max_volatility_pct=req.max_volatility_pct,
        min_avg_amount=req.min_avg_amount,
        allow_short=req.allow_short,
        limit=req.limit,
        force_refresh=req.force_refresh,
    )


@app.post("/api/scanner/async")
def start_scanner_async(req: ScannerRequest):
    return start_async_scan(req.model_dump())


@app.get("/api/scanner/jobs/{job_id}")
def poll_scanner_job(job_id: str):
    job = get_scan_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="未找到该扫描任务")
    return job


@app.post("/api/scanner/jobs/{job_id}/cancel")
def cancel_scanner_job_endpoint(job_id: str):
    ok = cancel_scan_job(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="未找到该扫描任务")
    return {"cancelled": True, "job_id": job_id}


@app.post("/api/portfolio/optimize")
def optimize_portfolio(req: PortfolioOptimizeRequest):
    mkt = req.market.upper()
    bm_code = "000300" if mkt == "CN" else "SPY"
    bench_df, _ = data_hub.get_ohlcv(bm_code, market_hint=mkt, is_index=(mkt == "CN"), days=260)
    bm_ret = bench_df.set_index("trade_date")["close"].pct_change().dropna()

    assets = []
    ret_map = {}
    for raw_s in req.symbols:
        snap = data_hub.get_stock_snapshot(raw_s, market_hint=mkt, include_fundamentals=False)
        sym = snap["symbol"]
        q = snap["quote"]
        df = snap["ohlcv"]
        s_ret = df.set_index("trade_date")["close"].pct_change().dropna()
        ret_map[sym] = s_ret
        al = pd.concat([s_ret.rename("s"), bm_ret.rename("b")], axis=1).dropna().tail(120)
        beta = float(al["s"].cov(al["b"]) / max(1e-10, al["b"].var())) if len(al) >= 25 else 1.0
        c = df["close"].astype(float)
        r60 = float((c.iloc[-1] / c.iloc[-61] - 1.0) * 100.0) if len(c) >= 61 else 0.0
        vol = float(s_ret.tail(60).std() * (242 ** 0.5) * 100.0) if len(s_ret) >= 20 else 28.0
        f_score = max(15.0, min(92.0, 50.0 + r60 * 0.8 - (vol - 25.0) * 0.4))
        assets.append({
            "symbol": sym, "name": q.get("name", sym), "sector": q.get("sector", "综合"),
            "price": float(q["price"]), "factor_score": round(f_score, 1), "beta": round(beta, 3),
        })

    returns_df = pd.DataFrame(ret_map).dropna(how="all")
    opt = optimize_multi_stock_portfolio(
        assets=assets, returns_df=returns_df, total_capital=req.total_capital, market=mkt,
        method=req.method, max_single_weight=req.max_single_weight,
        max_sector_weight=req.max_sector_weight, max_gross_exposure=req.max_gross_exposure,
        futures_margin_reserve_ratio=req.futures_margin_reserve_ratio, risk_aversion=req.risk_aversion,
    )

    if opt.get("feasible") and opt.get("total_equity_invested", 0) > 0:
        nominal_beta = float(opt["portfolio_nominal_beta_exposure"])
        offset_needed = max(0.0, nominal_beta - req.total_capital * req.target_beta)
        if mkt == "CN":
            fut = data_hub.get_cffex_futures()
            hedge_recs = []
            for prod in ("IF", "IC"):
                dom = fut["products"].get(prod, {}).get("dominant_contract")
                if not dom:
                    continue
                lot_not = float(dom["contract_notional"])
                theo = offset_needed / max(1.0, lot_not)
                lots = int(round(theo))
                m_req = lots * float(dom["margin_per_lot_broker"])
                res_b = (nominal_beta - lots * lot_not) / req.total_capital
                hedge_recs.append({
                    "product": prod, "contract_code": dom["contract_code"],
                    "theoretical_lots": round(theo, 2), "integer_lots": lots,
                    "margin_required": round(m_req, 2), "residual_nav_beta": round(res_b, 4),
                    "feasible": lots > 0 and m_req <= req.available_margin and res_b >= req.target_beta - 0.35,
                })
            opt["portfolio_hedge_recommendations"] = hedge_recs
        else:
            spy_px = float(bench_df["close"].iloc[-1])
            shares = int(round(offset_needed / max(1.0, spy_px)))
            opt["portfolio_hedge_recommendations"] = [{
                "instrument": "SPY", "short_shares": shares, "short_notional": round(shares * spy_px, 2),
                "residual_nav_beta": round((nominal_beta - shares * spy_px) / req.total_capital, 4),
                "feasible": shares > 0,
            }]
    return opt


@app.post("/api/stress-test")
def api_stress_test(req: StressTestRequest):
    ub = req.unified_benchmark or ("000300" if req.market.upper() == "CN" else "SPY")
    cur = req.currency or ("CNY" if req.market.upper() == "CN" else "USD")
    return run_stress_tests(
        nav=req.nav,
        long_equity_value=req.long_equity_value,
        equity_beta=req.equity_beta,
        short_etf_or_stock_value=req.short_etf_or_stock_value,
        short_beta=req.short_beta,
        futures_short_notional=req.futures_short_notional,
        futures_beta=req.futures_beta,
        futures_margin_rate=req.futures_margin_rate,
        available_margin_cash=req.available_margin_cash,
        market=req.market,
        unified_benchmark=ub,
        currency=cur,
        holding_and_trading_cost=req.holding_and_trading_cost,
        sector_hedge_overlap=req.sector_hedge_overlap,
        usd_exposure_ratio=req.usd_exposure_ratio,
    )


@app.get("/api/validation/backtest")
def api_backtest(market: str = "CN", rebalance_days: int = 20):
    return run_historical_validation(market=market, rebalance_days=rebalance_days)


@app.post("/api/copilot")
def api_copilot(req: CopilotRequest, user: Optional[Dict[str, Any]] = Depends(get_optional_user)):
    return run_ai_copilot(req.message, user_id=(user["user_id"] if user else None), context=req.context)


# ---------- Private Vault Endpoints ----------

@app.post("/api/auth/register")
def api_register(payload: AuthPayload):
    try:
        return register_user(payload.username, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/auth/login")
def api_login(payload: AuthPayload):
    try:
        return create_session(payload.username, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc))


@app.post("/api/auth/logout")
def api_logout(authorization: Optional[str] = Header(default=None)):
    if authorization:
        delete_session(authorization)
    return {"status": "logged_out"}


@app.get("/api/auth/me")
def api_me(user: Optional[Dict[str, Any]] = Depends(get_optional_user)):
    return {"authenticated": True, **user} if user else {"authenticated": False}


@app.get("/api/vault/portfolio")
def api_vault_portfolio(user: Dict[str, Any] = Depends(require_user)):
    return evaluate_live_portfolio(user["user_id"])


@app.post("/api/vault/holdings")
def api_vault_add_holding(item: HoldingCreate, user: Dict[str, Any] = Depends(require_user)):
    return add_holding(user["user_id"], item.model_dump())


@app.delete("/api/vault/holdings/{holding_id}")
def api_vault_delete_holding(holding_id: int, user: Dict[str, Any] = Depends(require_user)):
    if not delete_holding(user["user_id"], holding_id):
        raise HTTPException(status_code=404, detail="持仓记录不存在")
    return {"deleted": True, "id": holding_id}


@app.post("/api/vault/holdings/import-csv")
def api_vault_import_csv(req: CsvImportRequest, user: Dict[str, Any] = Depends(require_user)):
    return import_holdings_csv(user["user_id"], req.csv_text)


@app.put("/api/vault/cash")
def api_vault_cash(req: CashUpdate, user: Dict[str, Any] = Depends(require_user)):
    return update_cash_account(user["user_id"], req.currency, req.cash_available, req.futures_margin_cash)


@app.put("/api/vault/settings")
def api_vault_settings(settings: Dict[str, Any], user: Dict[str, Any] = Depends(require_user)):
    return update_user_settings(user["user_id"], settings)


@app.post("/api/vault/pending-plans")
def api_vault_save_plan(req: SavePlanRequest, user: Dict[str, Any] = Depends(require_user)):
    return save_pending_plan(user["user_id"], req.market, req.symbol, req.plan_name, req.plan_data)


@app.post("/api/vault/pending-plans/{plan_id}/confirm")
def api_vault_confirm_plan(plan_id: int, req: ConfirmPlanRequest, user: Dict[str, Any] = Depends(require_user)):
    try:
        return confirm_pending_plan_executed(
            user_id=user["user_id"], plan_id=plan_id,
            fill_price=req.fill_price, fill_shares=req.fill_shares,
            hedge_fill_price=req.hedge_fill_price, hedge_fill_qty=req.hedge_fill_qty,
            fees_paid=req.fees_paid,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


FRONTEND_DIR = BASE_DIR / "frontend"
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
def serve_index():
    index_file = FRONTEND_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"message": "ASTRA NEUTRAL PRO API Running."}
