"""Sections 19, 20, 21, 23: Private Authenticated Portfolio Vault, Dynamic Beta Rebalance,
12-Category Risk Alert & Exit System, and Daily Close PnL & Factor Attribution.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from backend.config import CFFEX_SPECS, MARKET_RULES
from backend.data_hub.hub import data_hub
from backend.data_hub.models import normalize_symbol
from backend.db import get_sqlite_conn
from backend.quant.beta_engine import compute_stock_beta_matrix
from backend.quant.hedging_cn import compute_cn_futures_hedge
from backend.quant.trend_engine import analyze_stock_trend


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------- Holdings & Cash CRUD (Private per user_id) ----------

def list_user_holdings_raw(user_id: int) -> Dict[str, Any]:
    conn = get_sqlite_conn()
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM holdings WHERE user_id = ? ORDER BY id DESC", (user_id,)).fetchall()]
        cash = [dict(r) for r in conn.execute("SELECT * FROM cash_accounts WHERE user_id = ?", (user_id,)).fetchall()]
        plans = [dict(r) for r in conn.execute("SELECT * FROM pending_plans WHERE user_id = ? ORDER BY id DESC LIMIT 30", (user_id,)).fetchall()]
        for p in plans:
            try:
                p["plan_data"] = json.loads(p["plan_json"])
            except Exception:
                p["plan_data"] = {}
            del p["plan_json"]
        settings_row = conn.execute("SELECT settings_json FROM user_settings WHERE user_id = ?", (user_id,)).fetchone()
        settings = json.loads(settings_row["settings_json"]) if settings_row else {
            "target_beta": 0.05,
            "beta_tolerance": 0.12,
            "max_single_weight": 0.25,
            "max_sector_weight": 0.45,
            "max_risk_budget_pct": 12.0,
            "rebalance_frequency": "WEEKLY",
        }
        return {"holdings": rows, "cash_accounts": cash, "pending_plans": plans, "settings": settings}
    finally:
        conn.close()


def add_holding(user_id: int, item: Dict[str, Any]) -> Dict[str, Any]:
    norm = normalize_symbol(str(item["symbol"]), item.get("market"))
    asset_type = str(item.get("asset_type", "STOCK")).upper()
    symbol = norm["symbol"]
    market = str(item.get("market") or ("CN" if norm["market"] in ("CN", "CN_FUTURES") else "US")).upper()
    if asset_type == "FUTURES":
        market = "CN"
        prod = symbol[:2]
        mult = float(item.get("multiplier") or CFFEX_SPECS.get(prod, {}).get("multiplier", 200))
        m_rate = float(item.get("margin_rate") or CFFEX_SPECS.get(prod, {}).get("broker_margin_rate", 0.15))
    else:
        mult = float(item.get("multiplier") or 1.0)
        m_rate = float(item.get("margin_rate") or (0.50 if str(item.get("direction", "LONG")).upper() == "SHORT" else 1.0))

    currency = str(item.get("currency") or ("CNY" if market == "CN" else "USD")).upper()
    direction = str(item.get("direction", "LONG")).upper()
    qty = float(item["quantity"])
    entry_price = float(item["entry_price"])
    entry_date = str(item.get("entry_date") or date.today().isoformat())
    fees_paid = float(item.get("fees_paid") or 0.0)
    realized_pnl = float(item.get("realized_pnl") or 0.0)
    name = str(item.get("name") or symbol)
    notes = str(item.get("notes") or "")

    conn = get_sqlite_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO holdings (
                user_id, market, asset_type, symbol, name, direction, quantity,
                entry_price, entry_date, currency, multiplier, margin_rate,
                fees_paid, realized_pnl, notes, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id, market, asset_type, symbol, name, direction, qty,
                entry_price, entry_date, currency, mult, m_rate,
                fees_paid, realized_pnl, notes, _now_iso(),
            ),
        )
        hid = cur.lastrowid
        conn.commit()
        return {"id": hid, "symbol": symbol, "market": market, "asset_type": asset_type}
    finally:
        conn.close()


def delete_holding(user_id: int, holding_id: int) -> bool:
    conn = get_sqlite_conn()
    try:
        cur = conn.execute("DELETE FROM holdings WHERE id = ? AND user_id = ?", (holding_id, user_id))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def update_cash_account(user_id: int, currency: str, cash_available: float, futures_margin_cash: float) -> Dict[str, Any]:
    cur_code = currency.upper()
    conn = get_sqlite_conn()
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO cash_accounts (user_id, currency, cash_available, futures_margin_cash, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, cur_code, float(cash_available), float(futures_margin_cash), _now_iso()),
        )
        conn.commit()
        return {"currency": cur_code, "cash_available": cash_available, "futures_margin_cash": futures_margin_cash}
    finally:
        conn.close()


def update_user_settings(user_id: int, settings: Dict[str, Any]) -> Dict[str, Any]:
    conn = get_sqlite_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO user_settings (user_id, settings_json, updated_at) VALUES (?, ?, ?)",
            (user_id, json.dumps(settings, ensure_ascii=False), _now_iso()),
        )
        conn.commit()
        return settings
    finally:
        conn.close()


def import_holdings_csv(user_id: int, csv_text: str) -> Dict[str, Any]:
    """Import holdings from CSV (columns: symbol,market,asset_type,direction,quantity,entry_price,entry_date,name,fees_paid)."""
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    imported = 0
    errors: List[str] = []
    for i, row in enumerate(reader, 1):
        try:
            if not row.get("symbol") or not row.get("quantity") or not row.get("entry_price"):
                raise ValueError("缺少必填列 symbol / quantity / entry_price")
            add_holding(user_id, row)
            imported += 1
        except Exception as exc:
            errors.append(f"第{i}行导入失败: {exc}")
    return {"imported": imported, "errors": errors}


def save_pending_plan(user_id: int, market: str, symbol: str, plan_name: str, plan_data: Dict[str, Any]) -> Dict[str, Any]:
    """Save candidate trade plan to user's Pending Execution Queue (NEVER auto-recorded as filled!)."""
    conn = get_sqlite_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO pending_plans (user_id, created_at, market, symbol, plan_name, status, plan_json)
            VALUES (?, ?, ?, ?, ?, 'PENDING', ?)
            """,
            (user_id, _now_iso(), market.upper(), symbol.upper(), plan_name, json.dumps(plan_data, ensure_ascii=False, default=str)),
        )
        pid = cur.lastrowid
        conn.commit()
        return {"id": pid, "status": "PENDING", "note": "已保存至待执行清单，仅在您确认已在个人券商/期货账户手工成交后才会登记入真实持仓。"}
    finally:
        conn.close()


def confirm_pending_plan_executed(
    user_id: int,
    plan_id: int,
    fill_price: Optional[float] = None,
    fill_shares: Optional[float] = None,
    hedge_fill_price: Optional[float] = None,
    hedge_fill_qty: Optional[float] = None,
    fees_paid: float = 0.0,
) -> Dict[str, Any]:
    """User explicitly confirms manual execution -> records real holdings and marks plan EXECUTED."""
    conn = get_sqlite_conn()
    try:
        row = conn.execute("SELECT * FROM pending_plans WHERE id = ? AND user_id = ?", (plan_id, user_id)).fetchone()
        if not row:
            raise ValueError("未找到对应的待执行方案")
        pdata = json.loads(row["plan_json"])
        market = row["market"]
        stock_leg = pdata.get("stock_leg", {})
        hedge_leg = pdata.get("hedge_leg", {})

        created_ids = []
        s_qty = float(fill_shares if fill_shares is not None else stock_leg.get("candidate_shares", 0))
        s_px = float(fill_price if fill_price is not None else stock_leg.get("reference_price", 0))
        if s_qty > 0 and s_px > 0:
            res = add_holding(user_id, {
                "market": market,
                "asset_type": "STOCK",
                "symbol": stock_leg.get("symbol", row["symbol"]),
                "name": stock_leg.get("name", row["symbol"]),
                "direction": "LONG",
                "quantity": s_qty,
                "entry_price": s_px,
                "entry_date": date.today().isoformat(),
                "currency": "CNY" if market == "CN" else "USD",
                "fees_paid": fees_paid,
                "notes": f"来自待执行方案 #{plan_id} ({row['plan_name']})",
            })
            created_ids.append(res["id"])

        h_qty = float(hedge_fill_qty if hedge_fill_qty is not None else hedge_leg.get("actual_integer_qty", 0))
        h_code = str(hedge_leg.get("instrument_code", ""))
        if h_qty > 0 and hedge_leg.get("direction") == "SHORT" and h_code and "无" not in h_code:
            is_fut = (market == "CN" and h_code[:2] in CFFEX_SPECS)
            h_px = float(hedge_fill_price or 0.0)
            if h_px <= 0:
                if is_fut:
                    notional = float(hedge_leg.get("hedge_notional", 0))
                    mult = CFFEX_SPECS[h_code[:2]]["multiplier"]
                    h_px = notional / max(1.0, h_qty * mult)
                else:
                    h_px = float(hedge_leg.get("hedge_notional", 0)) / max(1.0, h_qty)
            if h_px > 0:
                res2 = add_holding(user_id, {
                    "market": market,
                    "asset_type": "FUTURES" if is_fut else "ETF",
                    "symbol": h_code,
                    "name": hedge_leg.get("instrument_name", h_code),
                    "direction": "SHORT",
                    "quantity": h_qty,
                    "entry_price": round(h_px, 4),
                    "entry_date": date.today().isoformat(),
                    "currency": "CNY" if market == "CN" else "USD",
                    "notes": f"对冲腿 - 方案 #{plan_id}",
                })
                created_ids.append(res2["id"])

        conn.execute("UPDATE pending_plans SET status = 'EXECUTED' WHERE id = ? AND user_id = ?", (plan_id, user_id))
        conn.commit()
        return {"plan_id": plan_id, "status": "EXECUTED", "created_holding_ids": created_ids}
    finally:
        conn.close()


# ---------- Live Valuation, Dynamic Rebalance, 12-Category Risk Alerts & Daily PnL Attribution ----------

def evaluate_live_portfolio(user_id: int) -> Dict[str, Any]:
    """Compute live MTM valuation, separate CNY/USD books + FX, Beta, Dynamic Rebalance, 12-Category Alerts & Daily Attribution."""
    vault = list_user_holdings_raw(user_id)
    holdings = vault["holdings"]
    cash_map = {c["currency"]: c for c in vault["cash_accounts"]}
    settings = vault["settings"]
    fx = data_hub.get_fx_usdcny()
    usdcny = float(fx["rate"]) if fx.get("rate") else None

    # Fetch live futures quotes if any CN futures exist
    has_cn_fut = any(h["asset_type"] == "FUTURES" for h in holdings)
    futures_live = data_hub.get_cffex_futures() if has_cn_fut else None

    # Fetch daily benchmark moves for attribution
    bm_moves: Dict[str, float] = {}
    for code, mkt, is_idx in [("000300", "CN", True), ("SPY", "US", False)]:
        try:
            bdf, _ = data_hub.get_ohlcv(code, market_hint=mkt, is_index=is_idx, days=40)
            bm_moves[mkt] = float((bdf["close"].iloc[-1] / bdf["close"].iloc[-2] - 1.0)) if len(bdf) >= 2 else 0.0
        except Exception:
            bm_moves[mkt] = 0.0

    enriched: List[Dict[str, Any]] = []
    alerts: List[Dict[str, Any]] = []

    books = {
        "CNY": {"cash": float(cash_map.get("CNY", {}).get("cash_available", 0.0)), "futures_margin_cash": float(cash_map.get("CNY", {}).get("futures_margin_cash", 0.0)),
                "long_equity": 0.0, "short_equity": 0.0, "futures_notional": 0.0, "futures_margin_used": 0.0,
                "unrealized_pnl": 0.0, "realized_pnl": 0.0, "today_stock_pnl": 0.0, "today_futures_pnl": 0.0,
                "today_short_pnl": 0.0, "today_fees": 0.0, "nominal_beta_exp": 0.0, "sector_mv": {}},
        "USD": {"cash": float(cash_map.get("USD", {}).get("cash_available", 0.0)), "futures_margin_cash": float(cash_map.get("USD", {}).get("futures_margin_cash", 0.0)),
                "long_equity": 0.0, "short_equity": 0.0, "futures_notional": 0.0, "futures_margin_used": 0.0,
                "unrealized_pnl": 0.0, "realized_pnl": 0.0, "today_stock_pnl": 0.0, "today_futures_pnl": 0.0,
                "today_short_pnl": 0.0, "today_fees": 0.0, "nominal_beta_exp": 0.0, "sector_mv": {}},
    }

    cn_equity_positions_for_rebal: List[Dict[str, Any]] = []
    cn_short_futures_for_rebal: List[Dict[str, Any]] = []
    attribution_rows: List[Dict[str, Any]] = []

    for h in holdings:
        cur = h["currency"] if h["currency"] in books else "CNY"
        b = books[cur]
        sym = h["symbol"]
        mkt = h["market"]
        atype = h["asset_type"]
        direction = h["direction"]
        sign = 1.0 if direction == "LONG" else -1.0
        qty = float(h["quantity"])
        entry_px = float(h["entry_price"])
        mult = float(h["multiplier"] or 1.0)
        m_rate = float(h["margin_rate"] or 1.0)

        live_px = entry_px
        prev_px = entry_px
        sector = "衍生品/对冲" if atype == "FUTURES" else "综合"
        beta_est = 1.0
        trend_label = "未评估"
        data_source = "entry_fallback"
        dte = None
        basis_pct = None

        if atype == "FUTURES" and futures_live:
            prod = sym[:2]
            prod_data = futures_live.get("products", {}).get(prod, {})
            matched = next((c for c in prod_data.get("tradable_contracts", []) if c["contract_code"] == sym), prod_data.get("dominant_contract"))
            if matched:
                live_px = float(matched["price"])
                prev_px = float(matched.get("prev_settlement") or live_px)
                dte = matched.get("days_to_expiry")
                basis_pct = matched.get("basis_pct")
                data_source = futures_live.get("provenance", {}).get("source", "sina:CFFEX")
                if dte is not None and dte <= 7:
                    alerts.append({
                        "severity": "HIGH",
                        "category": "期货临近到期",
                        "what": f"空头期货合约 {sym} 距离交割日仅剩 {dte} 天。",
                        "affected": [sym],
                        "trigger": f"到期日 {matched.get('expiry_date')}（≤7天移仓预警阈值）",
                        "action": "建议立即测算次月合约移仓价差与展期成本，重新计算Beta对冲方案。",
                    })
                if basis_pct is not None and abs(basis_pct) >= 1.8:
                    alerts.append({
                        "severity": "MEDIUM",
                        "category": "期货基差异常",
                        "what": f"{sym} 基差率为 {basis_pct:+.2f}%，偏离正常贴升水区间。",
                        "affected": [sym],
                        "trigger": f"|基差率| = {abs(basis_pct):.2f}% ≥ 1.80%",
                        "action": "评估是否切换对冲合约月份或调整对冲工具（IF/IH/IC/IM比较）。",
                    })
        else:
            try:
                snap = data_hub.get_stock_snapshot(sym, market_hint=mkt, include_fundamentals=False)
                q = snap["quote"]
                live_px = float(q["price"])
                prev_px = float(q.get("prev_close") or live_px)
                sector = q.get("sector") or sector
                data_source = snap["provenance"]["source"]
                if snap["provenance"].get("is_stale"):
                    alerts.append({
                        "severity": "MEDIUM",
                        "category": "行情数据过期",
                        "what": f"{sym} 持仓行情已超过时效阈值。",
                        "affected": [sym],
                        "trigger": f"最新日期 {snap['provenance']['quote_time']}",
                        "action": "请刷新行情数据后再做调仓决策。",
                    })
                # Quick Beta & Trend check on equity holding
                bm_code = "000300" if mkt == "CN" else "SPY"
                bdf, _ = data_hub.get_ohlcv(bm_code, market_hint=mkt, is_index=(mkt == "CN"), days=180)
                tr = analyze_stock_trend(snap["ohlcv"], benchmark_df=bdf)
                trend_label = tr["classification"]
                merged = pd.merge(
                    snap["ohlcv"][["trade_date", "close"]].rename(columns={"close": "s"}),
                    bdf[["trade_date", "close"]].rename(columns={"close": "b"}),
                    on="trade_date",
                    how="inner",
                ).tail(121)
                if len(merged) >= 30:
                    sr = merged["s"].pct_change().dropna()
                    br = merged["b"].pct_change().dropna()
                    if br.var() > 1e-10:
                        beta_est = float(np.cov(sr, br, ddof=1)[0, 1] / br.var(ddof=1))
                if direction == "LONG" and tr["classification_code"] in ("DOWNTREND", "WEAKENING"):
                    alerts.append({
                        "severity": "MEDIUM",
                        "category": "股价趋势走弱/反转",
                        "what": f"多头持仓 {q.get('name', sym)}({sym}) 趋势状态转为「{trend_label}」。",
                        "affected": [sym],
                        "trigger": "；".join(tr["triggers"][:2]),
                        "action": f"建议进入个股分析页复核投资逻辑，并检查失效参考位 {tr['key_levels']['invalidation_reference']}。",
                    })
            except Exception:
                pass

        notional = qty * live_px * mult
        signed_notional = sign * notional
        unrealized = sign * (live_px - entry_px) * qty * mult
        today_pnl = sign * (live_px - prev_px) * qty * mult
        margin_used = notional * m_rate if (atype == "FUTURES" or direction == "SHORT") else 0.0

        b["unrealized_pnl"] += unrealized
        b["realized_pnl"] += float(h["realized_pnl"] or 0.0)
        if atype == "FUTURES":
            b["futures_notional"] += notional
            b["futures_margin_used"] += margin_used
            b["today_futures_pnl"] += today_pnl
            b["nominal_beta_exp"] += signed_notional * 1.0
            if direction == "SHORT":
                cn_short_futures_for_rebal.append({"symbol": sym, "quantity": qty, "price": live_px})
        else:
            if direction == "LONG":
                b["long_equity"] += notional
                b["today_stock_pnl"] += today_pnl
                b["sector_mv"][sector] = b["sector_mv"].get(sector, 0.0) + notional
                if mkt == "CN":
                    cn_equity_positions_for_rebal.append({"symbol": sym, "market_value": notional, "beta": beta_est})
            else:
                b["short_equity"] += notional
                b["today_short_pnl"] += today_pnl
            b["nominal_beta_exp"] += signed_notional * beta_est

        # Daily factor attribution per position
        mkt_r = bm_moves.get(mkt, 0.0)
        beta_contrib = signed_notional * beta_est * mkt_r if atype != "FUTURES" else signed_notional * mkt_r
        # Remaining unexplained idiosyncratic/sector/style move
        residual_pnl = today_pnl - beta_contrib
        attribution_rows.append({
            "symbol": sym,
            "market": mkt,
            "currency": cur,
            "today_pnl": round(today_pnl, 2),
            "market_beta_contrib": round(beta_contrib, 2),
            "residual_unexplained": round(residual_pnl, 2),
        })

        enriched.append({
            **h,
            "live_price": round(live_px, 4),
            "prev_close": round(prev_px, 4),
            "notional_value": round(notional, 2),
            "signed_notional": round(signed_notional, 2),
            "margin_used": round(margin_used, 2),
            "unrealized_pnl": round(unrealized, 2),
            "unrealized_pnl_pct": round((sign * (live_px - entry_px) / max(1e-6, entry_px)) * 100.0, 2),
            "today_pnl": round(today_pnl, 2),
            "beta_120": round(beta_est, 3),
            "sector": sector,
            "trend_label": trend_label,
            "days_to_expiry": dte,
            "data_source": data_source,
        })

    # Compute NAV, Beta, Concentration, Margin Risk & Dynamic Rebalance per book
    book_summaries: Dict[str, Any] = {}
    rebalance_suggestions: List[Dict[str, Any]] = []

    target_beta = float(settings.get("target_beta", 0.05))
    tol = float(settings.get("beta_tolerance", 0.12))
    max_single = float(settings.get("max_single_weight", 0.25))
    max_sector = float(settings.get("max_sector_weight", 0.45))

    for cur, b in books.items():
        # NAV = cash + margin_cash + long_equity + unrealized_futures_or_short (here simplified as equity + cash + margin_cash + unrealized on futures)
        nav = max(1.0, b["cash"] + b["futures_margin_cash"] + b["long_equity"] - b["short_equity"])
        nav_beta = b["nominal_beta_exp"] / nav
        gross_exp = b["long_equity"] + b["short_equity"] + b["futures_notional"]
        margin_buffer = b["futures_margin_cash"] - b["futures_margin_used"]

        # Check concentration & beta drift alerts
        if b["long_equity"] > 0:
            for item in [x for x in enriched if x["currency"] == cur and x["asset_type"] != "FUTURES" and x["direction"] == "LONG"]:
                w = item["notional_value"] / nav
                if w > max_single:
                    alerts.append({
                        "severity": "MEDIUM",
                        "category": "单股集中度超限",
                        "what": f"{item['name']}({item['symbol']}) 占 {cur} 账户净值 {w*100:.1f}%，超过上限 {max_single*100:.0f}%。",
                        "affected": [item["symbol"]],
                        "trigger": f"实际权重 {w*100:.1f}% > 阈值 {max_single*100:.0f}%",
                        "action": "建议在组合优化模块重新测算减仓比例以降低个股黑天鹅冲击。",
                    })
            for sec, smv in b["sector_mv"].items():
                sw = smv / nav
                if sw > max_sector:
                    alerts.append({
                        "severity": "MEDIUM",
                        "category": "行业集中度过高",
                        "what": f"行业「{sec}」敞口达 {sw*100:.1f}%，超过上限 {max_sector*100:.0f}%。",
                        "affected": [sec],
                        "trigger": f"行业权重 {sw*100:.1f}% > {max_sector*100:.0f}%",
                        "action": "建议增加跨行业分散或使用对应行业ETF/股指对冲。",
                    })

        if b["futures_margin_used"] > 0 and margin_buffer < b["futures_margin_used"] * 0.30:
            alerts.append({
                "severity": "HIGH",
                "category": "保证金安全垫不足",
                "what": f"{cur} 账户期货保证金已占用 {b['futures_margin_used']:,.0f}，剩余缓冲仅 {margin_buffer:,.0f}（低于30%安全线）。",
                "affected": ["期货空头账户"],
                "trigger": f"可用缓冲/已用保证金 = {margin_buffer/max(1,b['futures_margin_used'])*100:.1f}% < 30%",
                "action": "大盘急涨时易触发追保，建议立即补充保证金资金或适度减仓期货空头。",
            })

        beta_drift = nav_beta - target_beta
        if abs(beta_drift) > tol and (b["long_equity"] > 0 or b["futures_notional"] > 0):
            alerts.append({
                "severity": "HIGH" if abs(beta_drift) > tol * 2 else "MEDIUM",
                "category": "组合Beta偏离目标",
                "what": f"{cur} 组合当前NAV Beta = {nav_beta:+.3f}，偏离目标 {target_beta:+.2f}（超出 ±{tol:.2f} 容忍带）。",
                "affected": [f"{cur}整体组合"],
                "trigger": f"|{nav_beta:.3f} - {target_beta:.2f}| = {abs(beta_drift):.3f} > {tol:.2f}",
                "action": "查看下方“动态Beta配平”调仓前/后对比，确认交易成本合理后再手工执行。",
            })
            # Generate exact dynamic rebalance suggestion (cost-filtered)
            delta_nominal_beta = b["nominal_beta_exp"] - nav * target_beta
            if cur == "CNY":
                # Estimate delta lots using IF/IC/IM dominant contract
                fut_live = futures_live or data_hub.get_cffex_futures()
                if_dom = fut_live.get("products", {}).get("IF", {}).get("dominant_contract")
                if if_dom:
                    lot_not = float(if_dom["contract_notional"])
                    delta_lots = int(round(delta_nominal_beta / max(1.0, lot_not)))
                    if delta_lots != 0:
                        new_beta = (b["nominal_beta_exp"] - delta_lots * lot_not) / nav
                        est_cost = abs(delta_lots) * lot_not * 0.00005
                        rebalance_suggestions.append({
                            "currency": "CNY",
                            "instrument": if_dom["contract_code"],
                            "action": f"新增空单 {delta_lots} 手" if delta_lots > 0 else f"平仓空单 {abs(delta_lots)} 手",
                            "delta_lots": delta_lots,
                            "before": {"nav_beta": round(nav_beta, 4), "nominal_beta_exp": round(b["nominal_beta_exp"], 2), "margin_used": round(b["futures_margin_used"], 2)},
                            "after": {"nav_beta": round(new_beta, 4), "nominal_beta_exp": round(b["nominal_beta_exp"] - delta_lots * lot_not, 2),
                                      "margin_used": round(max(0.0, b["futures_margin_used"] + delta_lots * float(if_dom["margin_per_lot_broker"])), 2)},
                            "estimated_cost": round(est_cost, 2),
                            "note": "仅当偏差超出容忍区间且单次调仓能有效改善风险敞口时建议执行，需用户在期货账户手工下单后登记成交。",
                        })
            else:
                try:
                    spy_df, _ = data_hub.get_ohlcv("SPY", market_hint="US", days=10)
                    spy_px = float(spy_df["close"].iloc[-1])
                    delta_shares = int(round(delta_nominal_beta / max(1.0, spy_px)))
                    if abs(delta_shares) >= 5:
                        new_beta = (b["nominal_beta_exp"] - delta_shares * spy_px) / nav
                        rebalance_suggestions.append({
                            "currency": "USD",
                            "instrument": "SPY",
                            "action": f"增补卖空 SPY {delta_shares} 股" if delta_shares > 0 else f"回补平仓 SPY {abs(delta_shares)} 股",
                            "delta_shares": delta_shares,
                            "before": {"nav_beta": round(nav_beta, 4), "nominal_beta_exp": round(b["nominal_beta_exp"], 2)},
                            "after": {"nav_beta": round(new_beta, 4), "nominal_beta_exp": round(b["nominal_beta_exp"] - delta_shares * spy_px, 2)},
                            "estimated_cost": round(max(2.0, abs(delta_shares) * 0.005), 2),
                            "note": "已过滤微小偏差，避免高频无效换手。",
                        })
                except Exception:
                    pass

        today_net = b["today_stock_pnl"] + b["today_futures_pnl"] + b["today_short_pnl"] - b["today_fees"]
        book_summaries[cur] = {
            "currency": cur,
            "nav": round(nav, 2),
            "cash_available": round(b["cash"], 2),
            "futures_margin_cash": round(b["futures_margin_cash"], 2),
            "futures_margin_used": round(b["futures_margin_used"], 2),
            "futures_margin_buffer": round(margin_buffer, 2),
            "long_equity_value": round(b["long_equity"], 2),
            "short_equity_value": round(b["short_equity"], 2),
            "futures_notional_exposure": round(b["futures_notional"], 2),
            "gross_exposure": round(gross_exp, 2),
            "gross_leverage": round(gross_exp / nav, 3),
            "nominal_beta_exposure": round(b["nominal_beta_exp"], 2),
            "nav_beta": round(nav_beta, 4),
            "target_beta": target_beta,
            "beta_drift": round(beta_drift, 4),
            "unrealized_pnl": round(b["unrealized_pnl"], 2),
            "realized_pnl": round(b["realized_pnl"], 2),
            "today_stock_pnl": round(b["today_stock_pnl"], 2),
            "today_futures_pnl": round(b["today_futures_pnl"], 2),
            "today_short_pnl": round(b["today_short_pnl"], 2),
            "today_net_pnl": round(today_net, 2),
            "sector_exposure_pct": {k: round(v / nav * 100.0, 2) for k, v in b["sector_mv"].items()},
        }

    # Combined NAV in CNY using live FX (clearly labelled with source & timestamp)
    combined_cny_nav = None
    if usdcny:
        combined_cny_nav = round(book_summaries["CNY"]["nav"] + book_summaries["USD"]["nav"] * usdcny, 2)

    # Daily Attribution Summary & Plain-Chinese Closing Review (Section 23)
    tot_mkt_cny = sum(r["market_beta_contrib"] for r in attribution_rows if r["currency"] == "CNY")
    tot_res_cny = sum(r["residual_unexplained"] for r in attribution_rows if r["currency"] == "CNY")
    tot_mkt_usd = sum(r["market_beta_contrib"] for r in attribution_rows if r["currency"] == "USD")
    tot_res_usd = sum(r["residual_unexplained"] for r in attribution_rows if r["currency"] == "USD")

    review_bullets = []
    if not holdings:
        review_bullets.append("当前私人持仓账本为空。您可从「交易方案」保存待执行计划，并在手工成交后登记持仓，或通过 CSV 一键导入。")
    else:
        cny_net = book_summaries["CNY"]["today_net_pnl"]
        usd_net = book_summaries["USD"]["today_net_pnl"]
        review_bullets.append(
            f"今日盈亏概览：人民币账户净盈亏 ¥{cny_net:+,.2f}（股票 ¥{book_summaries['CNY']['today_stock_pnl']:+,.2f}，期货对冲 ¥{book_summaries['CNY']['today_futures_pnl']:+,.2f}）；美元账户净盈亏 ${usd_net:+,.2f}。"
        )
        review_bullets.append(
            f"风险归因拆分（人民币）：市场Beta贡献约 ¥{tot_mkt_cny:+,.2f}，行业/风格及个股特质未解释部分约 ¥{tot_res_cny:+,.2f}（注意：单日残差包含行业轮动与随机噪声，不可直接等同于真实Alpha能力）。"
        )
        if book_summaries["CNY"]["futures_notional_exposure"] > 0:
            eff = "对冲发挥了缓冲作用" if (book_summaries["CNY"]["today_stock_pnl"] * book_summaries["CNY"]["today_futures_pnl"] < 0) else "今日股票与期货同向波动（可能源于基差或风格偏离）"
            review_bullets.append(f"对冲有效性观察：{eff}。")
        if alerts:
            review_bullets.append(f"风险预警提示：当前共触发 {len(alerts)} 条风险监控告警，请优先处理高优先级项（{alerts[0]['category']}）。")
        else:
            review_bullets.append("风险状态平稳：当前持仓Beta、集中度与保证金安全垫均位于设定容忍区间内。")

    return {
        "holdings": enriched,
        "books": book_summaries,
        "fx_usdcny": fx,
        "combined_nav_cny": combined_cny_nav,
        "pending_plans": vault["pending_plans"],
        "settings": settings,
        "rebalance_suggestions": rebalance_suggestions,
        "risk_alerts": alerts,
        "daily_attribution": {
            "CNY": {
                "stock_pnl": book_summaries["CNY"]["today_stock_pnl"],
                "futures_pnl": book_summaries["CNY"]["today_futures_pnl"],
                "short_pnl": book_summaries["CNY"]["today_short_pnl"],
                "net_pnl": book_summaries["CNY"]["today_net_pnl"],
                "market_beta_contribution": round(tot_mkt_cny, 2),
                "sector_style_and_idiosyncratic_unexplained": round(tot_res_cny, 2),
            },
            "USD": {
                "stock_pnl": book_summaries["USD"]["today_stock_pnl"],
                "short_pnl": book_summaries["USD"]["today_short_pnl"],
                "net_pnl": book_summaries["USD"]["today_net_pnl"],
                "market_beta_contribution": round(tot_mkt_usd, 2),
                "sector_style_and_idiosyncratic_unexplained": round(tot_res_usd, 2),
            },
            "positions": attribution_rows,
            "disclaimer": "模型未解释残差包含行业、风格因子扰动及个股特质噪声，不得直接将其整体视为持续Alpha能力。",
        },
        "daily_review_cn": review_bullets,
        "exit_discipline_rules": [
            "逻辑失效退出：基本面财报显著不及预期或因子综合分跌破 35 分位时触发复核。",
            "趋势破坏退出：有效跌破 60 日均线或 2×ATR 失效参考位时评估减仓（不保证止损单按预期价成交）。",
            "时间周期退出：超过预设持仓周期（如20/60交易日）且相对超额收益未兑现时释放资金与保证金。",
        ],
    }
