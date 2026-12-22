"""P0-03: Strict Explainable Multi-Factor Engine (Zero Fake 50-Point Defaults for Missing Data).

Rules enforced:
- Missing values (None/NaN/empty) NEVER convert to 50 or 0. They remain None ("N/A — 数据不足").
- Every category exposes full raw metric evidence (name, raw value, period, source, sector percentile, status).
- Computes 7 explicit importance-weighted data coverage metrics (trend, momentum, fundamental, quality, valuation, growth, composite).
- If fundamental coverage < 25% or composite coverage < 55%, stops generating a composite fundamental verdict
  and marks TECHNICAL_ONLY: "当前仅完成技术面分析，暂无足够基本面数据支持综合判断。"
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import statsmodels.api as sm

from backend.data_hub.hub import data_hub
from backend.quant.trend_engine import compute_atr

POSITIVE_WORDS = [
    "增长", "预增", "超预期", "回购", "增持", "分红", "突破", "创新高", "中标", "盈利", "上调", "扩张",
    "beat", "beats", "surge", "record", "upgrade", "raises", "buyback", "growth", "strong", "outperform", "profit",
]
NEGATIVE_WORDS = [
    "亏损", "预减", "下调", "减持", "处罚", "立案", "违约", "诉讼", "暴跌", "风险", "下滑", "不及预期", "质押",
    "miss", "misses", "downgrade", "cuts", "lawsuit", "probe", "decline", "loss", "weak", "warning", "investigation",
]

METRIC_META: Dict[str, Dict[str, Any]] = {
    # A. Momentum
    "ret_20d": {"name": "20日收益率", "unit": "%", "scale": 100.0, "range": (-0.18, 0.22), "weight": 0.14},
    "ret_60d": {"name": "60日收益率", "unit": "%", "scale": 100.0, "range": (-0.28, 0.38), "weight": 0.16},
    "ret_120d": {"name": "120日收益率", "unit": "%", "scale": 100.0, "range": (-0.35, 0.55), "weight": 0.14},
    "mom_12_1": {"name": "12M剔除近1M动量", "unit": "%", "scale": 100.0, "range": (-0.35, 0.65), "weight": 0.14},
    "rel_idx_60d": {"name": "60日相对基准超额", "unit": "%", "scale": 100.0, "range": (-0.22, 0.28), "weight": 0.14},
    "resid_mom_60d": {"name": "60日残差动量(剔除Beta)", "unit": "%", "scale": 100.0, "range": (-0.22, 0.28), "weight": 0.18},
    "trend_stability": {"name": "60日趋势稳定性(带符号R²)", "unit": "", "scale": 1.0, "range": (-0.85, 0.85), "weight": 0.10},
    # B. Valuation (raw display stored separately; scoring uses yield / inverted multiple)
    "ep_yield": {"name": "PE (TTM) 盈利收益率倒数", "unit": "x", "raw_disp_key": "pe_ttm", "range": (0.01, 0.10), "weight": 0.32},
    "bp_yield": {"name": "PB 市净率倒数", "unit": "x", "raw_disp_key": "pb", "range": (0.06, 0.70), "weight": 0.24},
    "sp_yield": {"name": "PS 市销率倒数", "unit": "x", "raw_disp_key": "ps", "range": (0.04, 0.60), "weight": 0.16},
    "ebitda_yield": {"name": "EV/EBITDA 倒数", "unit": "x", "raw_disp_key": "ev_ebitda", "range": (0.02, 0.14), "weight": 0.12},
    "fcf_yield": {"name": "自由现金流收益率", "unit": "%", "scale": 1.0, "range": (-2.0, 8.0), "weight": 0.16},
    # C. Quality
    "roe": {"name": "净资产收益率 ROE", "unit": "%", "scale": 1.0, "range": (0.0, 32.0), "weight": 0.28},
    "roa": {"name": "总资产净利率 ROA", "unit": "%", "scale": 1.0, "range": (0.0, 16.0), "weight": 0.14},
    "gross_margin": {"name": "销售毛利率", "unit": "%", "scale": 1.0, "range": (10.0, 72.0), "weight": 0.20},
    "net_margin": {"name": "销售净利率", "unit": "%", "scale": 1.0, "range": (0.0, 35.0), "weight": 0.18},
    "neg_debt_ratio": {"name": "资产负债率(越低越稳健)", "unit": "%", "raw_disp_key": "debt_to_asset_pct", "range": (-82.0, -15.0), "weight": 0.10},
    "ocf_ratio": {"name": "经营现金流/净利润", "unit": "%", "scale": 1.0, "range": (20.0, 140.0), "weight": 0.10},
    # D. Growth
    "rev_growth": {"name": "营业收入同比增长", "unit": "%", "scale": 1.0, "range": (-15.0, 45.0), "weight": 0.35},
    "np_growth": {"name": "净利润同比增长", "unit": "%", "scale": 1.0, "range": (-25.0, 55.0), "weight": 0.35},
    "eps_growth": {"name": "EPS 同比增长", "unit": "%", "scale": 1.0, "range": (-25.0, 55.0), "weight": 0.20},
    "cf_growth": {"name": "经营现金流增长", "unit": "%", "scale": 1.0, "range": (-25.0, 50.0), "weight": 0.10},
    # E. Volatility
    "neg_hist_vol": {"name": "60日年化波动率(越低分越高)", "unit": "%", "raw_disp_key": "hist_vol_60d_pct", "range": (-0.65, -0.15), "weight": 0.30},
    "neg_downside_vol": {"name": "60日下行波动率", "unit": "%", "raw_disp_key": "downside_vol_60d_pct", "range": (-0.55, -0.10), "weight": 0.20},
    "neg_atr_pct": {"name": "ATR(14)波幅占比", "unit": "%", "raw_disp_key": "atr_pct", "range": (-0.06, -0.01), "weight": 0.15},
    "max_dd_252": {"name": "近一年最大回撤", "unit": "%", "scale": 100.0, "range": (-0.48, -0.06), "weight": 0.20},
    "neg_idio_vol": {"name": "特质波动率(剔除Beta)", "unit": "%", "raw_disp_key": "idio_vol_pct", "range": (-0.55, -0.12), "weight": 0.15},
    # F. Volume-Price & Liquidity
    "rel_vol_5d": {"name": "5日相对成交量", "unit": "x", "scale": 1.0, "range": (0.5, 2.0), "weight": 0.20},
    "log_amount_20d": {"name": "20日均成交额对数", "unit": "", "scale": 1.0, "range": (16.0, 23.0), "weight": 0.30},
    "breakout_strength": {"name": "60日区间突破位置", "unit": "", "scale": 1.0, "range": (0.0, 1.0), "weight": 0.25},
    "money_flow_10d": {"name": "10日资金流向代理", "unit": "", "scale": 1.0, "range": (-0.5, 0.5), "weight": 0.25},
    # G. Sector
    "sector_momentum": {"name": "行业20日动量", "unit": "%", "scale": 1.0, "range": (-8.0, 10.0), "weight": 1.0},
    # H. Event
    "event_sentiment": {"name": "公开新闻/公告情绪", "unit": "", "scale": 1.0, "range": (-0.8, 0.8), "weight": 1.0},
}

FACTOR_CATEGORIES: Dict[str, Dict[str, Any]] = {
    "momentum": {
        "name": "动量因子", "name_en": "Momentum", "group": "technical",
        "cols": ["ret_20d", "ret_60d", "ret_120d", "mom_12_1", "rel_idx_60d", "resid_mom_60d", "trend_stability"],
        "base_weight": 0.22,
    },
    "valuation": {
        "name": "估值因子", "name_en": "Valuation", "group": "fundamental",
        "cols": ["ep_yield", "bp_yield", "sp_yield", "ebitda_yield", "fcf_yield"],
        "base_weight": 0.16,
    },
    "quality": {
        "name": "质量因子", "name_en": "Quality", "group": "fundamental",
        "cols": ["roe", "roa", "gross_margin", "net_margin", "neg_debt_ratio", "ocf_ratio"],
        "base_weight": 0.20,
    },
    "growth": {
        "name": "成长因子", "name_en": "Growth", "group": "fundamental",
        "cols": ["rev_growth", "np_growth", "eps_growth", "cf_growth"],
        "base_weight": 0.16,
    },
    "volatility": {
        "name": "低波风控因子", "name_en": "Low Volatility", "group": "technical",
        "cols": ["neg_hist_vol", "neg_downside_vol", "neg_atr_pct", "max_dd_252", "neg_idio_vol"],
        "base_weight": 0.12,
    },
    "liquidity": {
        "name": "量价与流动性", "name_en": "Volume & Liquidity", "group": "technical",
        "cols": ["rel_vol_5d", "log_amount_20d", "breakout_strength", "money_flow_10d"],
        "base_weight": 0.08,
    },
    "sector": {
        "name": "行业景气因子", "name_en": "Sector Strength", "group": "market",
        "cols": ["sector_momentum"],
        "base_weight": 0.04,
    },
    "event": {
        "name": "事件与文本情绪", "name_en": "Event & AI Text", "group": "event",
        "cols": ["event_sentiment"],
        "base_weight": 0.02,
    },
}


def _score_news_sentiment(news_items: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not news_items:
        return {"score": None, "headline_count": 0, "label": "无近期公开新闻/公告样本", "evidence": []}
    scores = []
    evidence = []
    for item in news_items[:6]:
        title = str(item.get("title", ""))
        low = title.lower()
        pos = sum(1 for w in POSITIVE_WORDS if w in low)
        neg = sum(1 for w in NEGATIVE_WORDS if w in low)
        s = (pos - neg) / max(1, pos + neg) if (pos + neg) > 0 else 0.0
        scores.append(s)
        evidence.append({
            "title": title,
            "published_at": item.get("published_at", ""),
            "source": item.get("source", ""),
            "polarity": "偏正面" if s > 0 else ("偏负面" if s < 0 else "中性"),
        })
    avg = float(np.mean(scores))
    label = "事件情绪偏正面" if avg > 0.15 else ("事件情绪偏负面" if avg < -0.15 else "事件情绪中性")
    return {"score": round(avg, 3), "headline_count": len(scores), "label": label, "evidence": evidence}


def extract_raw_factors(
    df: pd.DataFrame,
    benchmark_df: pd.DataFrame,
    quote: Dict[str, Any],
    fundamentals: Dict[str, Any],
    sector_momentum_20d: Optional[float] = None,
    sector_pe_median: Optional[float] = None,
    trading_days: int = 242,
) -> Dict[str, Any]:
    """Extract all 8 categories of real factor inputs with explicit period & source provenance."""
    work = df.sort_values("trade_date").reset_index(drop=True)
    close = work["close"].astype(float)
    vol = work["volume"].astype(float)
    amt = work["amount"].astype(float)
    ret = close.pct_change().dropna()
    n = len(close)
    last = float(close.iloc[-1])
    last_date_str = pd.to_datetime(work["trade_date"].iloc[-1]).strftime("%Y-%m-%d")

    merged = pd.merge(
        work[["trade_date", "close"]].rename(columns={"close": "s"}),
        benchmark_df[["trade_date", "close"]].rename(columns={"close": "b"}),
        on="trade_date",
        how="inner",
    ).sort_values("trade_date")

    # A. Momentum
    ret_20d = float(close.iloc[-1] / close.iloc[-21] - 1.0) if n >= 21 else None
    ret_60d = float(close.iloc[-1] / close.iloc[-61] - 1.0) if n >= 61 else None
    ret_120d = float(close.iloc[-1] / close.iloc[-121] - 1.0) if n >= 121 else None
    mom_12_1 = float(close.iloc[-22] / close.iloc[-min(n, 252)] - 1.0) if n >= 90 else None

    rel_idx_60d = None
    beta_120 = None
    resid_mom_60d = None
    idio_vol = None
    if len(merged) >= 65:
        b_ret_60 = float(merged["b"].iloc[-1] / merged["b"].iloc[-61] - 1.0)
        s_ret_60 = float(merged["s"].iloc[-1] / merged["s"].iloc[-61] - 1.0)
        rel_idx_60d = s_ret_60 - b_ret_60
        sub = merged.tail(125).copy()
        sub["sr"] = sub["s"].pct_change()
        sub["br"] = sub["b"].pct_change()
        sub = sub.dropna()
        if len(sub) >= 40 and sub["br"].var() > 1e-10:
            X = sm.add_constant(sub["br"].values)
            ols = sm.OLS(sub["sr"].values, X).fit()
            beta_120 = float(ols.params[1])
            resid = sub["sr"].values - beta_120 * sub["br"].values
            resid_mom_60d = float(np.prod(1.0 + resid[-min(60, len(resid)):]) - 1.0)
            idio_vol = float(np.std(resid, ddof=1) * np.sqrt(trading_days))

    trend_stability = None
    if n >= 60:
        y = np.log(close.tail(60).values)
        x = np.arange(len(y), dtype=float)
        corr = float(np.corrcoef(x, y)[0, 1])
        trend_stability = float((1.0 if corr >= 0 else -1.0) * (corr ** 2))

    # B. Valuation (STRICT: only real numbers; NO price-range fake valuation substitute!)
    pe = fundamentals.get("pe_ttm") if fundamentals.get("pe_ttm") is not None else quote.get("pe_ttm")
    pb = fundamentals.get("pb") if fundamentals.get("pb") is not None else quote.get("pb")
    ps = fundamentals.get("ps")
    ev_ebitda = fundamentals.get("ev_ebitda")
    fcf_yield = fundamentals.get("fcf_yield")

    ep_yield = (1.0 / float(pe)) if (pe is not None and float(pe) > 0) else None
    bp_yield = (1.0 / float(pb)) if (pb is not None and float(pb) > 0) else None
    sp_yield = (1.0 / float(ps)) if (ps is not None and float(ps) > 0) else None
    ebitda_yield = (1.0 / float(ev_ebitda)) if (ev_ebitda is not None and float(ev_ebitda) > 0) else None

    # C. Quality
    roe = fundamentals.get("roe")
    roa = fundamentals.get("roa")
    gross_margin = fundamentals.get("gross_margin")
    net_margin = fundamentals.get("net_margin")
    debt_to_asset = fundamentals.get("debt_to_asset")
    ocf_ratio = fundamentals.get("operating_cashflow_ratio")
    neg_debt = (-float(debt_to_asset)) if debt_to_asset is not None else None

    # D. Growth
    rev_growth = fundamentals.get("revenue_growth")
    np_growth = fundamentals.get("net_profit_growth")
    eps_growth = fundamentals.get("eps_growth")
    cf_growth = fundamentals.get("cashflow_growth")

    # E. Volatility
    hist_vol_60 = float(ret.tail(60).std() * np.sqrt(trading_days)) if len(ret) >= 20 else None
    downside = ret.tail(60)[ret.tail(60) < 0]
    downside_vol = float(downside.std() * np.sqrt(trading_days)) if len(downside) >= 5 else hist_vol_60
    atr_pct = float(compute_atr(work, 14).iloc[-1] / last) if last > 0 and n >= 15 else None
    roll_max = close.tail(252).cummax()
    max_dd_252 = float(((close.tail(252) / roll_max) - 1.0).min()) if n >= 20 else None

    # F. Volume-Price & Liquidity
    vol_ma20 = float(vol.tail(20).mean()) if n >= 20 else float(vol.mean() or 0.0)
    rel_vol_5d = float(vol.tail(5).mean() / vol_ma20) if vol_ma20 > 0 else None
    avg_amount_20d = float(amt.tail(20).mean()) if n >= 20 else float(amt.mean() or 0.0)
    log_amount_20d = float(np.log1p(avg_amount_20d)) if avg_amount_20d > 0 else None
    breakout_strength = float((last - close.tail(60).min()) / max(1e-6, close.tail(60).max() - close.tail(60).min())) if n >= 20 else None
    mf_10d = float((np.sign(close.diff().tail(10)) * amt.tail(10)).sum() / max(1.0, amt.tail(10).sum())) if n >= 12 and amt.tail(10).sum() > 0 else None

    # H. Event/Text
    news_info = _score_news_sentiment(fundamentals.get("news") or quote.get("news") or [])

    mcap = fundamentals.get("total_market_cap") or quote.get("total_market_cap") or (avg_amount_20d * 35.0)
    log_mcap = float(np.log1p(max(1.0, float(mcap))))

    fund_src = str(fundamentals.get("source") or quote.get("fundamental_source") or "unavailable")
    fund_period = str(fundamentals.get("fiscal_period") or quote.get("fiscal_period") or "N/A")
    px_src = str(quote.get("source") or "ohlcv_history")

    display_raw = {
        "pe_ttm": round(float(pe), 2) if pe is not None else None,
        "pb": round(float(pb), 2) if pb is not None else None,
        "ps": round(float(ps), 2) if ps is not None else None,
        "ev_ebitda": round(float(ev_ebitda), 2) if ev_ebitda is not None else None,
        "fcf_yield_pct": round(float(fcf_yield), 2) if fcf_yield is not None else None,
        "roe_pct": round(float(roe), 2) if roe is not None else None,
        "roa_pct": round(float(roa), 2) if roa is not None else None,
        "gross_margin_pct": round(float(gross_margin), 2) if gross_margin is not None else None,
        "net_margin_pct": round(float(net_margin), 2) if net_margin is not None else None,
        "debt_to_asset_pct": round(float(debt_to_asset), 2) if debt_to_asset is not None else None,
        "operating_cashflow_ratio_pct": round(float(ocf_ratio), 2) if ocf_ratio is not None else None,
        "revenue_growth_pct": round(float(rev_growth), 2) if rev_growth is not None else None,
        "net_profit_growth_pct": round(float(np_growth), 2) if np_growth is not None else None,
        "eps_growth_pct": round(float(eps_growth), 2) if eps_growth is not None else None,
        "cashflow_growth_pct": round(float(cf_growth), 2) if cf_growth is not None else None,
        "hist_vol_60d_pct": round(hist_vol_60 * 100.0, 2) if hist_vol_60 is not None else None,
        "downside_vol_60d_pct": round(downside_vol * 100.0, 2) if downside_vol is not None else None,
        "atr_pct": round(atr_pct * 100.0, 2) if atr_pct is not None else None,
        "max_dd_252d_pct": round(max_dd_252 * 100.0, 2) if max_dd_252 is not None else None,
        "idio_vol_pct": round(idio_vol * 100.0, 2) if idio_vol is not None else None,
        "resid_mom_60d_pct": round(resid_mom_60d * 100.0, 2) if resid_mom_60d is not None else None,
        "ret_20d_pct": round(ret_20d * 100.0, 2) if ret_20d is not None else None,
        "ret_60d_pct": round(ret_60d * 100.0, 2) if ret_60d is not None else None,
        "ret_120d_pct": round(ret_120d * 100.0, 2) if ret_120d is not None else None,
        "mom_12_1_pct": round(mom_12_1 * 100.0, 2) if mom_12_1 is not None else None,
        "avg_amount_20d": round(avg_amount_20d, 2),
        "turnover_pct": round(float(quote["turnover_rate"]), 2) if quote.get("turnover_rate") is not None else None,
    }

    return {
        "meta": {
            "sector": fundamentals.get("sector") or quote.get("sector") or "综合",
            "log_mcap": log_mcap,
            "avg_amount_20d": avg_amount_20d,
            "news_evidence": news_info["evidence"],
            "news_label": news_info["label"],
            "price_source": px_src,
            "price_date": last_date_str,
            "fundamental_source": fund_src,
            "fundamental_period": fund_period,
        },
        "raw": {
            "ret_20d": ret_20d, "ret_60d": ret_60d, "ret_120d": ret_120d, "mom_12_1": mom_12_1,
            "rel_idx_60d": rel_idx_60d, "resid_mom_60d": resid_mom_60d, "trend_stability": trend_stability,
            "ep_yield": ep_yield, "bp_yield": bp_yield, "sp_yield": sp_yield, "ebitda_yield": ebitda_yield,
            "fcf_yield": float(fcf_yield) if fcf_yield is not None else None,
            "roe": float(roe) if roe is not None else None,
            "roa": float(roa) if roa is not None else None,
            "gross_margin": float(gross_margin) if gross_margin is not None else None,
            "net_margin": float(net_margin) if net_margin is not None else None,
            "neg_debt_ratio": neg_debt,
            "ocf_ratio": float(ocf_ratio) if ocf_ratio is not None else None,
            "rev_growth": float(rev_growth) if rev_growth is not None else None,
            "np_growth": float(np_growth) if np_growth is not None else None,
            "eps_growth": float(eps_growth) if eps_growth is not None else None,
            "cf_growth": float(cf_growth) if cf_growth is not None else None,
            "neg_hist_vol": -hist_vol_60 if hist_vol_60 is not None else None,
            "neg_downside_vol": -downside_vol if downside_vol is not None else None,
            "neg_atr_pct": -atr_pct if atr_pct is not None else None,
            "max_dd_252": max_dd_252,
            "neg_idio_vol": -idio_vol if idio_vol is not None else None,
            "beta_120": beta_120,
            "rel_vol_5d": rel_vol_5d, "log_amount_20d": log_amount_20d,
            "breakout_strength": breakout_strength, "money_flow_10d": mf_10d,
            "sector_momentum": float(sector_momentum_20d) if sector_momentum_20d is not None else None,
            "event_sentiment": news_info["score"],
        },
        "display_raw": display_raw,
    }


def _build_metric_evidence_list(
    cat_key: str,
    raw: Dict[str, Any],
    display_raw: Dict[str, Any],
    meta: Dict[str, Any],
    metric_scores: Dict[str, Optional[float]],
    sector_pcts: Optional[Dict[str, Optional[float]]] = None,
) -> Tuple[List[Dict[str, Any]], float]:
    """Build detailed evidence array + importance-weighted coverage % for one category."""
    cfg = FACTOR_CATEGORIES[cat_key]
    is_fund = cfg["group"] == "fundamental"
    src = meta["fundamental_source"] if is_fund else (meta["price_source"] if cfg["group"] != "event" else "公开新闻聚合")
    period = meta["fundamental_period"] if is_fund else f"截至 {meta['price_date']}"

    items: List[Dict[str, Any]] = []
    tot_w = 0.0
    avail_w = 0.0
    for col in cfg["cols"]:
        mm = METRIC_META.get(col, {"name": col, "unit": "", "scale": 1.0, "weight": 1.0})
        w = float(mm.get("weight", 1.0))
        tot_w += w
        val = raw.get(col)
        valid = (val is not None) and (not pd.isna(val))
        if valid:
            avail_w += w
            if mm.get("raw_disp_key") and display_raw.get(mm["raw_disp_key"]) is not None:
                disp_num = display_raw[mm["raw_disp_key"]]
            else:
                disp_num = round(float(val) * float(mm.get("scale", 1.0)), 2)
            disp_str = f"{disp_num}{mm.get('unit', '')}"
            status = "OK"
        else:
            disp_num = None
            disp_str = "N/A — 数据不足"
            status = "DATA_MISSING"

        sc = metric_scores.get(col)
        sp = (sector_pcts or {}).get(col)
        items.append({
            "metric_key": col,
            "metric_name": mm["name"],
            "raw_value": disp_num,
            "display_value": disp_str,
            "period": period if valid else "N/A",
            "source": src if valid else "未获取",
            "sector_percentile": round(sp, 1) if sp is not None else None,
            "metric_score": round(sc, 1) if sc is not None else None,
            "status": status,
        })

    cov_pct = round(avail_w / max(1e-6, tot_w) * 100.0, 1)
    return items, cov_pct


def _compute_coverage_breakdown(cat_cov: Dict[str, float]) -> Dict[str, float]:
    """Compute the 7 explicit importance-weighted coverage metrics required by P0-03."""
    fund_w_sum = FACTOR_CATEGORIES["valuation"]["base_weight"] + FACTOR_CATEGORIES["quality"]["base_weight"] + FACTOR_CATEGORIES["growth"]["base_weight"]
    fund_cov = (
        cat_cov.get("valuation", 0.0) * FACTOR_CATEGORIES["valuation"]["base_weight"]
        + cat_cov.get("quality", 0.0) * FACTOR_CATEGORIES["quality"]["base_weight"]
        + cat_cov.get("growth", 0.0) * FACTOR_CATEGORIES["growth"]["base_weight"]
    ) / fund_w_sum

    comp_w = sum(cfg["base_weight"] for cfg in FACTOR_CATEGORIES.values())
    comp_cov = sum(cat_cov.get(k, 0.0) * cfg["base_weight"] for k, cfg in FACTOR_CATEGORIES.items()) / comp_w

    trend_cov = 0.6 * cat_cov.get("momentum", 0.0) + 0.4 * cat_cov.get("volatility", 0.0)
    return {
        "trend_coverage_pct": round(trend_cov, 1),
        "momentum_coverage_pct": round(cat_cov.get("momentum", 0.0), 1),
        "fundamental_coverage_pct": round(fund_cov, 1),
        "quality_coverage_pct": round(cat_cov.get("quality", 0.0), 1),
        "valuation_coverage_pct": round(cat_cov.get("valuation", 0.0), 1),
        "growth_coverage_pct": round(cat_cov.get("growth", 0.0), 1),
        "composite_coverage_pct": round(comp_cov, 1),
    }


def _finalize_composite(
    cat_scores: Dict[str, Optional[float]],
    cat_z: Dict[str, Optional[float]],
    cat_cov: Dict[str, float],
    cat_evidence: Dict[str, List[Dict[str, Any]]],
    base_weights: Dict[str, float],
    raw_bundle: Dict[str, Any],
    sector_rank: str = "单股基准评估",
) -> Dict[str, Any]:
    """Combine valid categories with strict missing-data gating & transparent re-weighting disclosure."""
    coverage = _compute_coverage_breakdown(cat_cov)
    fund_cov = coverage["fundamental_coverage_pct"]
    comp_cov = coverage["composite_coverage_pct"]

    excluded = [k for k, sc in cat_scores.items() if sc is None]
    valid_cats = [k for k, sc in cat_scores.items() if sc is not None]

    # Minimum validity gate: require >= 25% fundamental coverage AND >= 55% composite coverage
    fundamental_sufficient = (fund_cov >= 25.0) and (comp_cov >= 55.0) and (len(valid_cats) >= 3)

    # Calculate adjusted weights ONLY over valid categories
    orig_total = sum(base_weights.values()) or 1.0
    orig_norm = {k: v / orig_total for k, v in base_weights.items()}
    valid_w_sum = sum(orig_norm[k] for k in valid_cats) or 1.0
    eff_weights = {k: (orig_norm[k] / valid_w_sum if k in valid_cats else 0.0) for k in FACTOR_CATEGORIES}

    weight_adjustments = []
    for k in FACTOR_CATEGORIES:
        if k in excluded:
            weight_adjustments.append(f"{FACTOR_CATEGORIES[k]['name']}: 原权重 {orig_norm[k]*100:.1f}% → 0% (数据缺失，未参与评分)")
        elif excluded:
            weight_adjustments.append(f"{FACTOR_CATEGORIES[k]['name']}: {orig_norm[k]*100:.1f}% → {eff_weights[k]*100:.1f}%")

    if fundamental_sufficient:
        comp_score = round(sum(float(cat_scores[k]) * eff_weights[k] for k in valid_cats), 1)
        comp_z = round(sum(float(cat_z[k] or 0.0) * eff_weights[k] for k in valid_cats), 2)
        scoring_mode = "FULL_COMPOSITE" if not excluded else "PARTIAL_REWEIGHTED"
        tech_notice = None
    else:
        comp_score = None
        comp_z = None
        scoring_mode = "TECHNICAL_ONLY"
        tech_notice = "当前仅完成技术面分析，暂无足够基本面数据支持综合判断。"

    # Technical-only score (purely from momentum + volatility + liquidity when available)
    tech_keys = [k for k in ("momentum", "volatility", "liquidity") if cat_scores.get(k) is not None]
    tech_score = (
        round(float(np.mean([cat_scores[k] for k in tech_keys])), 1)
        if tech_keys else None
    )

    cat_breakdown = {}
    for k, cfg in FACTOR_CATEGORIES.items():
        sc = cat_scores.get(k)
        cat_breakdown[k] = {
            "name": cfg["name"],
            "name_en": cfg["name_en"],
            "group": cfg["group"],
            "score": round(float(sc), 1) if sc is not None else None,
            "display_score": f"{sc:.1f}" if sc is not None else "N/A — 数据不足",
            "status": "OK" if sc is not None else "DATA_MISSING",
            "z_score": round(float(cat_z[k]), 2) if (sc is not None and cat_z.get(k) is not None) else None,
            "original_weight_pct": round(orig_norm[k] * 100.0, 1),
            "weight_pct": round(eff_weights[k] * 100.0, 1),
            "coverage_pct": cat_cov.get(k, 0.0),
            "active_subfactors": sum(1 for e in cat_evidence[k] if e["status"] == "OK"),
            "total_subfactors": len(cat_evidence[k]),
            "direction": ("偏强" if sc >= 65 else ("偏弱" if sc <= 35 else "中性")) if sc is not None else "数据不足",
            "evidence": cat_evidence[k],
        }

    major_missing = [k for k in ("valuation", "quality", "growth") if k in excluded]
    data_hub.health.record(
        "factor_engine",
        "正常" if not major_missing else "部分数据可用",
        source="astra:factor_engine_v2",
        detail=f"综合覆盖率 {comp_cov:.0f}%，基本面覆盖率 {fund_cov:.0f}% ({scoring_mode})",
        succeeded=True,
    )

    return {
        "composite_score": comp_score,
        "display_composite_score": f"{comp_score:.1f}" if comp_score is not None else "N/A — 数据不足",
        "technical_score": tech_score,
        "composite_z": comp_z,
        "scoring_mode": scoring_mode,  # FULL_COMPOSITE | PARTIAL_REWEIGHTED | TECHNICAL_ONLY
        "fundamental_sufficient": fundamental_sufficient,
        "technical_only_notice": tech_notice,
        "sector_rank": sector_rank,
        "data_coverage_pct": comp_cov,
        "coverage_breakdown": coverage,
        "excluded_categories": [FACTOR_CATEGORIES[k]["name"] for k in excluded],
        "excluded_category_keys": excluded,
        "weight_adjustments": weight_adjustments,
        "cross_stock_comparable": len(major_missing) == 0 and fundamental_sufficient,
        "reliability_degraded": len(excluded) > 0 or (not fundamental_sufficient),
        "score_disclaimer": "0-100分为有效因子的相对分位评分，不代表上涨概率；缺失指标严格标记为 N/A — 数据不足，绝不默认填50分。",
        "categories": cat_breakdown,
        "display_raw": raw_bundle["display_raw"],
        "news_label": raw_bundle["meta"]["news_label"],
        "news_evidence": raw_bundle["meta"]["news_evidence"],
    }


def _mad_winsorize(series: pd.Series, n_mad: float = 3.5) -> pd.Series:
    valid = series.dropna()
    if len(valid) < 4:
        return series
    med = float(valid.median())
    mad = float(np.median(np.abs(valid - med)))
    if mad < 1e-10:
        return series
    return series.clip(lower=med - n_mad * 1.4826 * mad, upper=med + n_mad * 1.4826 * mad)


def _neutralize_series(series: pd.Series, sectors: pd.Series, log_mcap: pd.Series) -> pd.Series:
    s = series.copy()
    valid_idx = s.dropna().index
    if len(valid_idx) < 6:
        return s
    sec_counts = sectors.loc[valid_idx].value_counts()
    for sec, cnt in sec_counts.items():
        if cnt >= 2:
            mask = (sectors == sec) & s.notna()
            s.loc[mask] = s.loc[mask] - s.loc[mask].mean()
    sub = pd.DataFrame({"y": s, "size": log_mcap}).dropna()
    if len(sub) >= 8 and sub["size"].std() > 1e-8:
        resid = sm.OLS(sub["y"].values, sm.add_constant(sub["size"].values)).fit().resid
        s.loc[sub.index] = resid
    return s


def score_cross_section(
    universe_factors: Dict[str, Dict[str, Any]],
    regime_tilts: Optional[Dict[str, float]] = None,
    strategy_weights: Optional[Dict[str, float]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Cross-sectionally winsorize, neutralize, and score WITHOUT turning NaNs into 50."""
    symbols = list(universe_factors.keys())
    if not symbols:
        return {}

    raw_df = pd.DataFrame({sym: universe_factors[sym]["raw"] for sym in symbols}).T
    sectors = pd.Series({sym: universe_factors[sym]["meta"]["sector"] for sym in symbols})
    log_mcap = pd.Series({sym: universe_factors[sym]["meta"]["log_mcap"] for sym in symbols}, dtype=float)

    # Cross-sectional z-score preserving NaN (NEVER fillna(0.0)!)
    z_df = pd.DataFrame(np.nan, index=raw_df.index, columns=raw_df.columns, dtype=float)
    pct_df = pd.DataFrame(np.nan, index=raw_df.index, columns=raw_df.columns, dtype=float)

    for col in raw_df.columns:
        s = pd.to_numeric(raw_df[col], errors="coerce")
        if s.notna().sum() < 2:
            continue
        s_clean = _mad_winsorize(s)
        if col not in ("sector_momentum", "event_sentiment"):
            s_clean = _neutralize_series(s_clean, sectors, log_mcap)
        std = float(s_clean.std(ddof=0))
        if std > 1e-9:
            z = ((s_clean - float(s_clean.mean())) / std).clip(-3.0, 3.0)
            z_df[col] = z
            rank_p = z.rank(pct=True) * 100.0
            smooth_p = 100.0 / (1.0 + np.exp(-1.15 * z))
            pct_df[col] = (0.65 * rank_p + 0.35 * smooth_p).clip(1.0, 99.0)

    # Compute weights
    base_weights: Dict[str, float] = {}
    for k, cfg in FACTOR_CATEGORIES.items():
        w = float(strategy_weights[k]) if (strategy_weights and k in strategy_weights) else float(cfg["base_weight"])
        if regime_tilts and k in regime_tilts:
            w *= float(regime_tilts[k])
        base_weights[k] = w

    # Score each stock strictly from its OWN non-null metrics (NO NaN -> 50!)
    prelim: Dict[str, Dict[str, Any]] = {}
    for sym in symbols:
        bundle = universe_factors[sym]
        cat_scores: Dict[str, Optional[float]] = {}
        cat_z: Dict[str, Optional[float]] = {}
        cat_cov: Dict[str, float] = {}
        cat_evidence: Dict[str, List[Dict[str, Any]]] = {}

        for cat_key, cfg in FACTOR_CATEGORIES.items():
            cols = [c for c in cfg["cols"] if c in z_df.columns]
            metric_scores = {}
            sector_pcts = {}
            valid_vals = []
            valid_zs = []
            for c in cols:
                p_val = pct_df.loc[sym, c]
                z_val = z_df.loc[sym, c]
                if pd.notna(p_val):
                    metric_scores[c] = float(p_val)
                    sector_pcts[c] = float(p_val)
                    valid_vals.append(float(p_val))
                    valid_zs.append(float(z_val))
                else:
                    metric_scores[c] = None
                    sector_pcts[c] = None

            ev, cov_pct = _build_metric_evidence_list(cat_key, bundle["raw"], bundle["display_raw"], bundle["meta"], metric_scores, sector_pcts)
            cat_evidence[cat_key] = ev
            cat_cov[cat_key] = cov_pct
            if valid_vals:
                cat_scores[cat_key] = round(float(np.mean(valid_vals)), 1)
                cat_z[cat_key] = round(float(np.mean(valid_zs)), 2)
            else:
                cat_scores[cat_key] = None
                cat_z[cat_key] = None

        prelim[sym] = _finalize_composite(cat_scores, cat_z, cat_cov, cat_evidence, base_weights, bundle)

    # Sector ranks (only across stocks with valid composite or technical score)
    for sec in sectors.unique():
        members = [sym for sym in symbols if sectors[sym] == sec]
        members_sorted = sorted(
            members,
            key=lambda x: (prelim[x]["composite_score"] if prelim[x]["composite_score"] is not None else -1.0),
            reverse=True,
        )
        for idx, sym in enumerate(members_sorted, 1):
            prelim[sym]["sector_rank"] = f"{idx}/{len(members_sorted)}" if prelim[sym]["composite_score"] is not None else "N/A"

    return prelim


def score_single_stock_standalone(
    raw_factor_bundle: Dict[str, Any],
    regime_tilts: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Standalone single-stock scoring with strict missing-value preservation (NEVER fills 50 for None)."""
    raw = raw_factor_bundle["raw"]
    disp = raw_factor_bundle["display_raw"]
    meta = raw_factor_bundle["meta"]

    def _score_metric(col: str) -> Optional[float]:
        val = raw.get(col)
        if val is None or pd.isna(val):
            return None
        mm = METRIC_META.get(col)
        if not mm or "range" not in mm:
            return None
        lo, hi = mm["range"]
        return float(np.clip((float(val) - lo) / max(1e-6, hi - lo) * 100.0, 5.0, 95.0))

    cat_scores: Dict[str, Optional[float]] = {}
    cat_z: Dict[str, Optional[float]] = {}
    cat_cov: Dict[str, float] = {}
    cat_evidence: Dict[str, List[Dict[str, Any]]] = {}

    for cat_key, cfg in FACTOR_CATEGORIES.items():
        metric_scores: Dict[str, Optional[float]] = {}
        w_sum = 0.0
        s_sum = 0.0
        for col in cfg["cols"]:
            sc = _score_metric(col)
            metric_scores[col] = sc
            if sc is not None:
                mw = float(METRIC_META.get(col, {}).get("weight", 1.0))
                s_sum += sc * mw
                w_sum += mw
        ev, cov_pct = _build_metric_evidence_list(cat_key, raw, disp, meta, metric_scores)
        cat_evidence[cat_key] = ev
        cat_cov[cat_key] = cov_pct
        if w_sum > 0:
            avg_s = s_sum / w_sum
            cat_scores[cat_key] = round(avg_s, 1)
            cat_z[cat_key] = round((avg_s - 50.0) / 18.0, 2)
        else:
            cat_scores[cat_key] = None
            cat_z[cat_key] = None

    base_weights = {}
    for k, cfg in FACTOR_CATEGORIES.items():
        w = float(cfg["base_weight"])
        if regime_tilts and k in regime_tilts:
            w *= float(regime_tilts[k])
        base_weights[k] = w

    return _finalize_composite(cat_scores, cat_z, cat_cov, cat_evidence, base_weights, raw_factor_bundle)
