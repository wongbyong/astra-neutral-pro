"""P0-02 & P0-03: Fast Factor-Snapshot Cached & Async Progress Multi-Market Scanner.

Features:
- Factor snapshot cache (20-minute TTL): filter/strategy re-ranking returns in <0.5s without re-downloading!
- Background async scan jobs with real-time progress (universe_size, completed, success, failed, stage, elapsed, partial_results) & cancel() support.
- Bounded concurrency + pre-cached OHLCV + SEC EDGAR/CN fundamentals (no missing-data fake 50s!).
"""

from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np

from backend.config import CN_SCAN_UNIVERSE, MARKET_RULES, US_SCAN_UNIVERSE
from backend.data_hub.hub import data_hub
from backend.quant.factor_engine import extract_raw_factors, score_cross_section
from backend.quant.market_regime import evaluate_market_regime
from backend.quant.trend_engine import analyze_stock_trend

STRATEGIES: Dict[str, Dict[str, Any]] = {
    "beta_neutral_alpha": {
        "name": "Beta中性Alpha选股", "name_en": "Beta-Neutral Alpha",
        "desc": "兼顾残差动量、高质量盈利、合理估值与低特质波动，最适配股指期货/ETF对冲。",
        "weights": {"momentum": 0.24, "quality": 0.24, "valuation": 0.16, "growth": 0.12, "volatility": 0.14, "liquidity": 0.05, "sector": 0.03, "event": 0.02},
    },
    "quality_growth": {
        "name": "优质成长", "name_en": "Quality Growth",
        "desc": "侧重高ROE、高利润率与持续营收/盈利增速。",
        "weights": {"momentum": 0.14, "quality": 0.30, "valuation": 0.10, "growth": 0.28, "volatility": 0.08, "liquidity": 0.05, "sector": 0.03, "event": 0.02},
    },
    "strong_momentum": {
        "name": "强势动量", "name_en": "Strong Momentum",
        "desc": "聚焦多周期相对收益、残差动量与趋势稳定性突出的强势股。",
        "weights": {"momentum": 0.38, "quality": 0.12, "valuation": 0.06, "growth": 0.12, "volatility": 0.10, "liquidity": 0.12, "sector": 0.08, "event": 0.02},
    },
    "value_reversion": {
        "name": "低估值修复", "name_en": "Value Reversion",
        "desc": "挖掘PE/PB/现金流收益率具备安全边际且基本面未恶化的修复标的。",
        "weights": {"momentum": 0.08, "quality": 0.22, "valuation": 0.38, "growth": 0.10, "volatility": 0.12, "liquidity": 0.05, "sector": 0.03, "event": 0.02},
    },
    "sector_leader": {
        "name": "行业龙头", "name_en": "Sector Leaders",
        "desc": "筛选行业景气度领先、流动性充裕且盈利质量稳健的核心龙头。",
        "weights": {"momentum": 0.16, "quality": 0.28, "valuation": 0.12, "growth": 0.14, "volatility": 0.10, "liquidity": 0.10, "sector": 0.08, "event": 0.02},
    },
    "defensive_quality": {
        "name": "稳健质量", "name_en": "Defensive Quality",
        "desc": "高盈利质量叠加低波动与低最大回撤，适合高波动或下行市场环境。",
        "weights": {"momentum": 0.08, "quality": 0.32, "valuation": 0.18, "growth": 0.08, "volatility": 0.26, "liquidity": 0.04, "sector": 0.02, "event": 0.02},
    },
    "trend_breakout": {
        "name": "趋势突破", "name_en": "Trend Breakout",
        "desc": "强调量价突破强度、相对成交量放大与均线多头共振。",
        "weights": {"momentum": 0.32, "quality": 0.10, "valuation": 0.06, "growth": 0.10, "volatility": 0.08, "liquidity": 0.24, "sector": 0.08, "event": 0.02},
    },
    "fundamental_momentum": {
        "name": "基本面与动量共振", "name_en": "Fundamental + Momentum",
        "desc": "要求盈利成长/质量与价格残差动量同向确认，过滤纯概念炒作。",
        "weights": {"momentum": 0.28, "quality": 0.24, "valuation": 0.12, "growth": 0.20, "volatility": 0.08, "liquidity": 0.04, "sector": 0.02, "event": 0.02},
    },
}

# Factor snapshot memory cache per market (TTL 1200s = 20 minutes)
_SNAPSHOT_CACHE: Dict[str, Dict[str, Any]] = {}
_SNAPSHOT_TTL = 1200.0
_SCAN_JOBS: Dict[str, Dict[str, Any]] = {}
_LOCK = threading.Lock()


def _format_scan_output(
    snapshot_bundle: Dict[str, Any],
    strategy: str = "beta_neutral_alpha",
    sector_filter: Optional[str] = None,
    cap_tier: str = "all",
    horizon_days: int = 20,
    max_volatility_pct: float = 65.0,
    min_avg_amount: float = 0.0,
    allow_short: bool = False,
    limit: int = 25,
    from_snapshot_cache: bool = False,
    elapsed_sec: float = 0.0,
    scan_complete: bool = True,
) -> Dict[str, Any]:
    mkt = snapshot_bundle["market"]
    strat_cfg = STRATEGIES.get(strategy, STRATEGIES["beta_neutral_alpha"])
    regime = snapshot_bundle["regime"]
    raw_map = snapshot_bundle["raw_map"]
    trend_map = snapshot_bundle["trend_map"]
    meta_map = snapshot_bundle["meta_map"]

    if not raw_map:
        return {
            "market": mkt, "strategy": strategy, "strategy_name": strat_cfg["name"],
            "status": "UNAVAILABLE", "results": [], "scanned_count": 0, "matched_count": 0,
            "message": "股票池行情拉取失败，未生成虚构候选标的。",
        }

    scored = score_cross_section(
        raw_map,
        regime_tilts=regime["linkage"].get("factor_tilts"),
        strategy_weights=strat_cfg["weights"],
    )

    rows: List[Dict[str, Any]] = []
    for sym, sc in scored.items():
        m = meta_map[sym]
        tr = trend_map[sym]
        disp = sc["display_raw"]

        if sector_filter and sector_filter != "all" and sector_filter.lower() not in m["sector"].lower():
            continue
        if cap_tier in ("large", "mid") and m["cap_tier"] != cap_tier:
            continue
        vol_60 = float(disp.get("hist_vol_60d_pct") or 30.0)
        avg_amt = float(disp.get("avg_amount_20d") or 0.0)
        if vol_60 > max_volatility_pct or avg_amt < min_avg_amount:
            continue
        if m.get("is_suspended") or m.get("is_st"):
            continue

        valid_cats = [v for v in sc["categories"].values() if v["score"] is not None]
        top_cat = max(valid_cats, key=lambda x: x["score"]) if valid_cats else None
        weak_cat = min(valid_cats, key=lambda x: x["score"]) if valid_cats else None

        if sc["fundamental_sufficient"] and top_cat:
            opp = f"{top_cat['name']} {top_cat['score']:.0f}分；趋势：{tr['classification']}；60日残差动量 {disp.get('resid_mom_60d_pct')}%。"
        else:
            opp = f"仅技术面有效（基本面覆盖 {sc['coverage_breakdown']['fundamental_coverage_pct']:.0f}%）；趋势：{tr['classification']}。"

        risks = []
        if not sc["fundamental_sufficient"]:
            risks.append("关键财务数据缺失，暂不生成基本面综合结论")
        if vol_60 > 42:
            risks.append(f"60日年化波动偏高({vol_60:.1f}%)")
        if tr["classification_code"] == "OVEREXTENDED_RISK":
            risks.append("短期乖离过大/高位过热")
        if weak_cat and weak_cat["score"] < 35:
            risks.append(f"{weak_cat['name']}偏弱({weak_cat['score']:.0f}分)")
        if not risks:
            risks.append("关注基准Beta稳定性与行业轮动变化")

        rank_val = sc["composite_score"] if sc["composite_score"] is not None else (sc["technical_score"] or 0.0) - 100.0
        rows.append({
            "symbol": sym,
            "name": m["name"],
            "market": mkt,
            "sector": m["sector"],
            "cap_tier": m["cap_tier"],
            "price": m["price"],
            "change_pct": m["change_pct"],
            "composite_score": sc["composite_score"],
            "display_composite_score": sc["display_composite_score"],
            "technical_score": sc["technical_score"],
            "scoring_mode": sc["scoring_mode"],
            "fundamental_sufficient": sc["fundamental_sufficient"],
            "sector_rank": sc["sector_rank"],
            "trend_label": tr["classification"],
            "trend_code": tr["classification_code"],
            "horizon_days": horizon_days,
            "beta_120": round(float(raw_map[sym]["raw"].get("beta_120") or 1.0), 2),
            "vol_60d_pct": round(vol_60, 1),
            "resid_mom_60d_pct": disp.get("resid_mom_60d_pct"),
            "ret_20d_pct": disp.get("ret_20d_pct"),
            "pe_ttm": disp.get("pe_ttm"),
            "pb": disp.get("pb"),
            "roe_pct": disp.get("roe_pct"),
            "avg_amount_20d": avg_amt,
            "data_quality_pct": sc["data_coverage_pct"],
            "fundamental_coverage_pct": sc["coverage_breakdown"]["fundamental_coverage_pct"],
            "excluded_categories": sc["excluded_categories"],
            "category_scores": {k: v["score"] for k, v in sc["categories"].items()},
            "key_opportunity": opp,
            "key_risk": "；".join(risks),
            "side_suggestion": (
                "多头候选" if (sc["composite_score"] is not None and sc["composite_score"] >= 58)
                else ("仅技术面观察" if not sc["fundamental_sufficient"]
                      else ("空头观察" if (allow_short and sc["composite_score"] <= 35) else "中性观察"))
            ),
            "quote_time": m["quote_time"],
            "_sort_key": rank_val,
        })

    rows.sort(key=lambda x: x["_sort_key"], reverse=True)
    for idx, r in enumerate(rows, 1):
        r["rank"] = idx
        del r["_sort_key"]

    return {
        "market": mkt,
        "strategy": strategy,
        "strategy_name": strat_cfg["name"],
        "strategy_desc": strat_cfg["desc"],
        "regime": regime["regime"],
        "regime_guidance": regime["linkage"]["guidance"],
        "universe_size": snapshot_bundle["universe_size"],
        "scanned_count": len(raw_map),
        "matched_count": len(rows),
        "failed_count": snapshot_bundle["failed_count"],
        "from_snapshot_cache": from_snapshot_cache,
        "snapshot_updated_at": snapshot_bundle["updated_at"],
        "elapsed_seconds": round(elapsed_sec, 2),
        "scan_complete": scan_complete,
        "benchmark_provenance": snapshot_bundle["bm_prov"],
        "score_disclaimer": "缺失财务数据的因子严格标注 N/A，不填50分；仅基本面覆盖达标标的参与完整综合排序。",
        "results": rows[:limit],
        "strategies_catalog": {k: {"name": v["name"], "name_en": v["name_en"], "desc": v["desc"]} for k, v in STRATEGIES.items()},
    }


def _build_market_snapshot(
    mkt: str,
    job_ref: Optional[Dict[str, Any]] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Fetch & compute raw factors for the market universe with bounded concurrency & live progress updates."""
    t0 = time.perf_counter()
    universe = list(CN_SCAN_UNIVERSE if mkt == "CN" else US_SCAN_UNIVERSE)
    bm_code = "000300" if mkt == "CN" else "SPY"

    if job_ref is not None:
        job_ref["universe_size"] = len(universe)
        job_ref["stage"] = f"加载 {mkt} 市场环境与基准 {bm_code}"

    regime = evaluate_market_regime(mkt, force_refresh=False)
    bench_df, bm_prov = data_hub.get_ohlcv(bm_code, market_hint=mkt, is_index=(mkt == "CN"), days=300)
    trading_days = MARKET_RULES[mkt]["trading_days_per_year"]

    snapshots: Dict[str, Dict[str, Any]] = {}
    errors: List[str] = []

    if job_ref is not None:
        job_ref["stage"] = f"并发拉取 {len(universe)} 只 {mkt} 标的实时行情与经审计财务"

    def _fetch_one(item: Dict[str, str]) -> Tuple[str, Optional[Dict[str, Any]], Optional[str]]:
        if job_ref is not None and job_ref.get("cancelled"):
            return item["code"], None, "cancelled"
        try:
            # For US: include SEC EDGAR XBRL fundamentals (fast & cached!). For CN: quote includes PE/PB/mcap; fundamentals cached!
            snap = data_hub.get_stock_snapshot(
                item["code"],
                market_hint=mkt,
                include_fundamentals=(mkt == "US"),
                force_refresh=force_refresh,
                fast_scan=True,
            )
            if not snap["quote"].get("sector") or snap["quote"]["sector"] in ("A股综合", "US Equity"):
                snap["quote"]["sector"] = item["sector"]
            if not snap["quote"].get("name") or snap["quote"]["name"] == item["code"]:
                snap["quote"]["name"] = item["name"]
            snap["cap_tier"] = item["cap_tier"]
            return item["code"], snap, None
        except Exception as exc:
            return item["code"], None, str(exc)

    raw_map: Dict[str, Dict[str, Any]] = {}
    trend_map: Dict[str, Dict[str, Any]] = {}
    meta_map: Dict[str, Dict[str, Any]] = {}

    # Bounded concurrency (8 workers) keeps memory low (<512MB Render free) & avoids rate-limit storms
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(_fetch_one, item) for item in universe]
        for fut in as_completed(futs):
            if job_ref is not None and job_ref.get("cancelled"):
                break
            code, snap, err = fut.result()
            if snap is not None:
                sym = snap["symbol"]
                snapshots[sym] = snap
                q = snap["quote"]
                raw_map[sym] = extract_raw_factors(
                    df=snap["ohlcv"],
                    benchmark_df=bench_df,
                    quote=q,
                    fundamentals=snap["fundamentals"] or q,
                    trading_days=trading_days,
                )
                trend_map[sym] = analyze_stock_trend(snap["ohlcv"], benchmark_df=bench_df)
                meta_map[sym] = {
                    "name": q.get("name", sym),
                    "sector": q.get("sector", "综合"),
                    "cap_tier": snap.get("cap_tier", "large"),
                    "price": q["price"],
                    "change_pct": q.get("change_pct", 0.0),
                    "is_suspended": bool(q.get("is_suspended")),
                    "is_st": bool(q.get("is_st")),
                    "quote_time": snap["provenance"]["quote_time"],
                }
                if job_ref is not None:
                    job_ref["success_count"] += 1
            else:
                if err != "cancelled":
                    errors.append(f"{code}: {err}")
                    if job_ref is not None:
                        job_ref["failed_count"] += 1

            if job_ref is not None:
                job_ref["completed_count"] = job_ref["success_count"] + job_ref["failed_count"]
                job_ref["elapsed_seconds"] = round(time.perf_counter() - t0, 2)
                # Stream partial results every 5 completed stocks
                if len(raw_map) >= 4 and (job_ref["completed_count"] % 5 == 0 or job_ref["completed_count"] == len(universe)):
                    partial_bundle = {
                        "market": mkt, "regime": regime, "raw_map": dict(raw_map), "trend_map": dict(trend_map),
                        "meta_map": dict(meta_map), "universe_size": len(universe),
                        "failed_count": len(errors), "bm_prov": bm_prov.to_dict(),
                        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
                    }
                    job_ref["partial_result"] = _format_scan_output(
                        partial_bundle,
                        strategy=job_ref["params"].get("strategy", "beta_neutral_alpha"),
                        sector_filter=job_ref["params"].get("sector_filter"),
                        cap_tier=job_ref["params"].get("cap_tier", "all"),
                        horizon_days=job_ref["params"].get("horizon_days", 20),
                        max_volatility_pct=job_ref["params"].get("max_volatility_pct", 65.0),
                        min_avg_amount=job_ref["params"].get("min_avg_amount", 0.0),
                        allow_short=job_ref["params"].get("allow_short", False),
                        limit=job_ref["params"].get("limit", 25),
                        from_snapshot_cache=False,
                        elapsed_sec=job_ref["elapsed_seconds"],
                        scan_complete=False,
                    )

    # Enrich sector momentum now that cross-section is ready
    sec_rets: Dict[str, List[float]] = {}
    for sym, snap in snapshots.items():
        c = snap["ohlcv"]["close"].astype(float)
        if len(c) >= 21:
            sec_rets.setdefault(meta_map[sym]["sector"], []).append(float((c.iloc[-1] / c.iloc[-21] - 1.0) * 100.0))
    for sym in raw_map:
        sec = meta_map[sym]["sector"]
        if sec_rets.get(sec):
            raw_map[sym]["raw"]["sector_momentum"] = float(np.mean(sec_rets[sec]))

    elapsed = time.perf_counter() - t0
    bundle = {
        "market": mkt,
        "regime": regime,
        "raw_map": raw_map,
        "trend_map": trend_map,
        "meta_map": meta_map,
        "universe_size": len(universe),
        "failed_count": len(errors),
        "bm_prov": bm_prov.to_dict(),
        "built_at": time.time(),
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "build_seconds": round(elapsed, 2),
    }

    if len(raw_map) >= 4 and not (job_ref and job_ref.get("cancelled")):
        with _LOCK:
            _SNAPSHOT_CACHE[mkt] = bundle
        data_hub.health.record(
            "scanner_service",
            "正常" if len(errors) <= 3 else "部分数据可用",
            source=f"scanner:{mkt}({len(raw_map)}/{len(universe)})",
            latency_ms=elapsed * 1000.0,
            detail=f"{mkt} 因子快照已缓存 ({len(raw_map)}只成功, {elapsed:.1f}s)",
            succeeded=True,
        )
    else:
        data_hub.health.record("scanner_service", "暂不可用", source=f"scanner:{mkt}", detail="扫描被取消或有效标的过少", succeeded=False)

    return bundle


def get_cached_snapshot(mkt: str) -> Optional[Dict[str, Any]]:
    with _LOCK:
        snap = _SNAPSHOT_CACHE.get(mkt.upper())
        if snap and (time.time() - snap["built_at"]) < _SNAPSHOT_TTL:
            return snap
    return None


def scan_market_opportunities(
    market: str = "CN",
    strategy: str = "beta_neutral_alpha",
    sector_filter: Optional[str] = None,
    cap_tier: str = "all",
    horizon_days: int = 20,
    max_volatility_pct: float = 65.0,
    min_avg_amount: float = 0.0,
    allow_short: bool = False,
    limit: int = 25,
    force_refresh: bool = False,
    fast_mode: bool = True,
) -> Dict[str, Any]:
    """Synchronous scanner: uses valid factor snapshot cache (<0.2s) or builds fresh snapshot."""
    t0 = time.perf_counter()
    mkt = market.upper()
    cached = None if force_refresh else get_cached_snapshot(mkt)
    if cached is not None:
        return _format_scan_output(
            cached, strategy=strategy, sector_filter=sector_filter, cap_tier=cap_tier,
            horizon_days=horizon_days, max_volatility_pct=max_volatility_pct,
            min_avg_amount=min_avg_amount, allow_short=allow_short, limit=limit,
            from_snapshot_cache=True, elapsed_sec=(time.perf_counter() - t0), scan_complete=True,
        )

    bundle = _build_market_snapshot(mkt, force_refresh=force_refresh)
    return _format_scan_output(
        bundle, strategy=strategy, sector_filter=sector_filter, cap_tier=cap_tier,
        horizon_days=horizon_days, max_volatility_pct=max_volatility_pct,
        min_avg_amount=min_avg_amount, allow_short=allow_short, limit=limit,
        from_snapshot_cache=False, elapsed_sec=(time.perf_counter() - t0), scan_complete=True,
    )


def start_async_scan(params: Dict[str, Any]) -> Dict[str, Any]:
    """Start async scan job; if factor snapshot cache is warm & not force_refresh, returns COMPLETED immediately (<0.2s)!"""
    t0 = time.perf_counter()
    mkt = str(params.get("market", "CN")).upper()
    force = bool(params.get("force_refresh", False))
    job_id = uuid.uuid4().hex[:10]

    cached = None if force else get_cached_snapshot(mkt)
    if cached is not None:
        result = _format_scan_output(
            cached,
            strategy=params.get("strategy", "beta_neutral_alpha"),
            sector_filter=params.get("sector_filter"),
            cap_tier=params.get("cap_tier", "all"),
            horizon_days=int(params.get("horizon_days", 20)),
            max_volatility_pct=float(params.get("max_volatility_pct", 65.0)),
            min_avg_amount=float(params.get("min_avg_amount", 0.0)),
            allow_short=bool(params.get("allow_short", False)),
            limit=int(params.get("limit", 25)),
            from_snapshot_cache=True,
            elapsed_sec=(time.perf_counter() - t0),
            scan_complete=True,
        )
        job = {
            "job_id": job_id,
            "status": "COMPLETED",
            "market": mkt,
            "universe_size": cached["universe_size"],
            "completed_count": cached["universe_size"],
            "success_count": len(cached["raw_map"]),
            "failed_count": cached["failed_count"],
            "stage": "命中因子快照缓存（即时筛选完成）",
            "elapsed_seconds": round(time.perf_counter() - t0, 3),
            "updated_at": cached["updated_at"],
            "cancelled": False,
            "params": params,
            "result": result,
            "partial_result": result,
        }
        with _LOCK:
            _SCAN_JOBS[job_id] = job
        return job

    job = {
        "job_id": job_id,
        "status": "RUNNING",
        "market": mkt,
        "universe_size": len(CN_SCAN_UNIVERSE if mkt == "CN" else US_SCAN_UNIVERSE),
        "completed_count": 0,
        "success_count": 0,
        "failed_count": 0,
        "stage": "初始化扫描任务...",
        "elapsed_seconds": 0.0,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "cancelled": False,
        "params": params,
        "result": None,
        "partial_result": None,
    }
    with _LOCK:
        _SCAN_JOBS[job_id] = job

    def _worker():
        try:
            bundle = _build_market_snapshot(mkt, job_ref=job, force_refresh=force)
            if job["cancelled"]:
                job["status"] = "CANCELLED"
                job["stage"] = "用户已取消扫描"
                return
            job["stage"] = "横截面中性化排序完成"
            job["result"] = _format_scan_output(
                bundle,
                strategy=params.get("strategy", "beta_neutral_alpha"),
                sector_filter=params.get("sector_filter"),
                cap_tier=params.get("cap_tier", "all"),
                horizon_days=int(params.get("horizon_days", 20)),
                max_volatility_pct=float(params.get("max_volatility_pct", 65.0)),
                min_avg_amount=float(params.get("min_avg_amount", 0.0)),
                allow_short=bool(params.get("allow_short", False)),
                limit=int(params.get("limit", 25)),
                from_snapshot_cache=False,
                elapsed_sec=bundle["build_seconds"],
                scan_complete=True,
            )
            job["partial_result"] = job["result"]
            job["elapsed_seconds"] = bundle["build_seconds"]
            job["updated_at"] = bundle["updated_at"]
            job["status"] = "COMPLETED"
        except Exception as exc:
            job["status"] = "FAILED"
            job["stage"] = f"扫描异常：{exc}"

    threading.Thread(target=_worker, daemon=True).start()
    return job


def get_scan_job(job_id: str) -> Optional[Dict[str, Any]]:
    with _LOCK:
        return _SCAN_JOBS.get(job_id)


def cancel_scan_job(job_id: str) -> bool:
    with _LOCK:
        job = _SCAN_JOBS.get(job_id)
        if not job:
            return False
        job["cancelled"] = True
        if job["status"] == "RUNNING":
            job["status"] = "CANCELLED"
            job["stage"] = "用户已请求取消扫描"
        return True
