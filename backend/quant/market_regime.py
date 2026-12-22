"""Section 05: Market Regime Engine for CN (A-Share) and US markets."""

from __future__ import annotations

from typing import Any, Dict, List

import numpy as np
import pandas as pd

from backend.config import CN_BENCHMARKS, US_BENCHMARKS
from backend.data_hub.hub import data_hub


def _analyze_index_series(df: pd.DataFrame, trading_days: int = 242) -> Dict[str, Any]:
    close = df["close"].astype(float)
    ret = close.pct_change().dropna()
    last = float(close.iloc[-1])
    ma20 = float(close.rolling(20).mean().iloc[-1]) if len(close) >= 20 else last
    ma60 = float(close.rolling(60).mean().iloc[-1]) if len(close) >= 60 else last
    ma120 = float(close.rolling(120).mean().iloc[-1]) if len(close) >= 120 else last

    ret_5d = float((last / close.iloc[-6] - 1) * 100) if len(close) >= 6 else 0.0
    ret_20d = float((last / close.iloc[-21] - 1) * 100) if len(close) >= 21 else 0.0
    ret_60d = float((last / close.iloc[-61] - 1) * 100) if len(close) >= 61 else 0.0

    vol_20d = float(ret.tail(20).std() * np.sqrt(trading_days) * 100) if len(ret) >= 20 else 18.0
    vol_60d = float(ret.tail(60).std() * np.sqrt(trading_days) * 100) if len(ret) >= 60 else vol_20d
    rolling_vol = ret.rolling(20).std() * np.sqrt(trading_days) * 100
    vol_pctile = float((rolling_vol.dropna() < vol_20d).mean() * 100) if len(rolling_vol.dropna()) >= 20 else 50.0

    # MA20 slope over last 10 days (% per 10 days)
    ma20_series = close.rolling(20).mean().dropna()
    ma20_slope = float((ma20_series.iloc[-1] / ma20_series.iloc[-10] - 1) * 100) if len(ma20_series) >= 11 else 0.0

    trend_score = 50.0
    trend_score += 15.0 if last > ma20 else -15.0
    trend_score += 15.0 if last > ma60 else -15.0
    trend_score += 10.0 if ma20 > ma60 else -10.0
    trend_score += float(np.clip(ma20_slope * 4.0, -10.0, 10.0))

    return {
        "last": round(last, 2),
        "ma20": round(ma20, 2),
        "ma60": round(ma60, 2),
        "ma120": round(ma120, 2),
        "ret_5d": round(ret_5d, 2),
        "ret_20d": round(ret_20d, 2),
        "ret_60d": round(ret_60d, 2),
        "vol_20d": round(vol_20d, 2),
        "vol_60d": round(vol_60d, 2),
        "vol_percentile": round(vol_pctile, 1),
        "ma20_slope_10d_pct": round(ma20_slope, 2),
        "trend_score": round(float(np.clip(trend_score, 0, 100)), 1),
    }


def _classify_regime(
    primary: Dict[str, Any],
    breadth_ratio: float,
    sector_spread: float,
    style_spread: float,
) -> Dict[str, Any]:
    vol_20d = primary["vol_20d"]
    vol_pct = primary["vol_percentile"]
    t_score = primary["trend_score"]
    ret_20d = primary["ret_20d"]

    reasons: List[str] = []
    if vol_20d >= 26.0 or vol_pct >= 82.0:
        regime = "高波动行情"
        regime_en = "High Volatility"
        reasons.append(f"基准20日年化波动率达 {vol_20d:.1f}%（历史分位 {vol_pct:.0f}%），风险定价剧烈。")
        linkage = {
            "risk_budget_multiplier": 0.70,
            "suggested_target_beta": 0.0,
            "factor_tilts": {"quality": 1.30, "volatility": 1.35, "momentum": 0.75, "valuation": 1.05},
            "guidance": "高波环境下优先收缩总风险预算，加强低波/高质量因子权重，推荐采用接近Beta中性对冲方案。",
        }
    elif sector_spread >= 4.2 and 35 <= t_score <= 68:
        regime = "行业分化行情"
        regime_en = "Sector Dispersion"
        reasons.append(f"行业强弱日/近期分化显著（领涨与领跌板块差达 {sector_spread:.1f}%），指数中枢震荡但结构性机会突出。")
        linkage = {
            "risk_budget_multiplier": 0.90,
            "suggested_target_beta": 0.10,
            "factor_tilts": {"sector": 1.35, "momentum": 1.20, "quality": 1.10, "volatility": 1.0},
            "guidance": "结构性分化行情下，选股与行业中性/残差动量尤为关键，可配合对应风格指数或行业ETF对冲系统性风险。",
        }
    elif t_score >= 66 and ret_20d > 1.5 and breadth_ratio >= 0.45:
        regime = "上升趋势"
        regime_en = "Uptrend"
        reasons.append(f"主基准站稳20/60日均线（趋势分 {t_score:.0f}），近20日收益 {ret_20d:+.2f}%，市场宽度 {breadth_ratio*100:.0f}%。")
        linkage = {
            "risk_budget_multiplier": 1.05,
            "suggested_target_beta": 0.30,
            "factor_tilts": {"momentum": 1.25, "growth": 1.15, "quality": 1.05, "valuation": 0.90},
            "guidance": "上升趋势中不盲目追高，可适度保留部分净多头Beta（方案B），但仍需防范高位拥挤与波动率抬头。",
        }
    elif t_score <= 34 and ret_20d < -1.5:
        regime = "下降趋势"
        regime_en = "Downtrend"
        reasons.append(f"主基准位于20/60日均线下方（趋势分 {t_score:.0f}），近20日回撤 {ret_20d:+.2f}%，市场情绪偏弱。")
        linkage = {
            "risk_budget_multiplier": 0.65,
            "suggested_target_beta": 0.0,
            "factor_tilts": {"quality": 1.35, "valuation": 1.25, "volatility": 1.30, "momentum": 0.70},
            "guidance": "下行趋势下严控方向性暴露，优先考察高质量低估标的并搭配高比例Beta对冲或暂观望。",
        }
    else:
        regime = "震荡行情"
        regime_en = "Range-Bound"
        reasons.append(f"基准趋势得分 {t_score:.0f}，20日涨跌 {ret_20d:+.2f}%，方向尚不明确，风格差 {style_spread:+.2f}%。")
        linkage = {
            "risk_budget_multiplier": 0.85,
            "suggested_target_beta": 0.05,
            "factor_tilts": {"quality": 1.20, "valuation": 1.15, "momentum": 0.95, "volatility": 1.15},
            "guidance": "震荡市最适合市场中性/低Beta策略，赚取基本面与残差Alpha，避免追涨杀跌。",
        }

    # Risk appetite 0-100
    risk_appetite = float(np.clip(
        0.45 * t_score + 0.25 * (breadth_ratio * 100) + 0.30 * (100 - vol_pct),
        5, 95,
    ))

    return {
        "regime": regime,
        "regime_en": regime_en,
        "risk_appetite_score": round(risk_appetite, 1),
        "reasons": reasons,
        "linkage": linkage,
    }


def evaluate_market_regime(market: str, force_refresh: bool = False, allow_cache_on_outage: bool = False) -> Dict[str, Any]:
    """Evaluate full market regime for CN or US with real index, breadth, volatility & style data."""
    mkt = market.upper()
    if mkt == "CN":
        indices: Dict[str, Any] = {}
        prov_list = []
        for code, meta in CN_BENCHMARKS.items():
            df, prov = data_hub.get_ohlcv(code, market_hint="CN", is_index=True, days=260, force_refresh=force_refresh, allow_cache_on_outage=allow_cache_on_outage)
            stats = _analyze_index_series(df, trading_days=242)
            stats["name"] = meta["name"]
            stats["code"] = code
            stats["future_product"] = meta["future"]
            indices[code] = stats
            prov_list.append(prov.to_dict())

        breadth = data_hub.get_cn_breadth(force_refresh=force_refresh)
        adv_ratio = breadth.get("advance_ratio")
        if adv_ratio is None:
            adv_ratio = 0.50

        top_s = breadth.get("top_sectors") or []
        bot_s = breadth.get("bottom_sectors") or []
        sector_spread = (top_s[0]["change_pct"] - bot_s[0]["change_pct"]) if (top_s and bot_s) else 2.5

        # Large vs Small style spread (SSE50 vs CSI1000 20d return)
        style_spread = indices["000016"]["ret_20d"] - indices["000852"]["ret_20d"]
        style_label = "大盘价值占优(上证50强于中证1000)" if style_spread > 1.5 else (
            "中小盘成长占优(中证1000强于上证50)" if style_spread < -1.5 else "大小盘风格均衡"
        )

        primary = indices["000300"]
        classified = _classify_regime(primary, float(adv_ratio), float(sector_spread), float(style_spread))

        return {
            "market": "CN",
            "market_name": "中国A股市场",
            "primary_benchmark": "000300 (沪深300)",
            **classified,
            "indices": indices,
            "breadth": breadth,
            "style_analysis": {
                "large_vs_small_20d_spread_pct": round(style_spread, 2),
                "label": style_label,
            },
            "sector_rotation": {
                "leaders": top_s,
                "laggards": bot_s,
                "dispersion_pct": round(sector_spread, 2),
            },
            "macro_watch": [
                "关注中金所IF/IH/IC/IM贴水与升水变化及移仓换月窗口",
                "关注A股两市成交额变化与北向/主力资金风格切换",
                "关注国内社融、CPI/PMI及美联储利率预期对风险偏好的扰动",
            ],
            "provenance": prov_list[0] if prov_list else {},
        }

    # US Market
    indices = {}
    prov_list = []
    for sym, meta in US_BENCHMARKS.items():
        df, prov = data_hub.get_ohlcv(sym, market_hint="US", is_index=False, days=260, force_refresh=force_refresh)
        stats = _analyze_index_series(df, trading_days=252)
        stats["name"] = meta["name"]
        stats["code"] = sym
        indices[sym] = stats
        prov_list.append(prov.to_dict())

    # Sector ETFs rotation (real live daily history)
    sector_etfs = [("XLK", "科技"), ("XLF", "金融"), ("XLV", "医疗"), ("XLE", "能源"), ("XLI", "工业"), ("XLP", "必选消费")]
    sector_perf = []
    adv = 0
    for etf, cn_name in sector_etfs:
        try:
            sdf, _ = data_hub.get_ohlcv(etf, market_hint="US", days=90, force_refresh=False)
            c = sdf["close"].astype(float)
            r1 = float((c.iloc[-1] / c.iloc[-2] - 1) * 100) if len(c) >= 2 else 0.0
            r20 = float((c.iloc[-1] / c.iloc[-21] - 1) * 100) if len(c) >= 21 else 0.0
            if r1 > 0:
                adv += 1
            sector_perf.append({"code": etf, "name": f"{etf} {cn_name}", "change_pct": round(r1, 2), "ret_20d": round(r20, 2)})
        except Exception:
            continue

    sector_perf_sorted = sorted(sector_perf, key=lambda x: x["ret_20d"], reverse=True)
    sector_spread = (sector_perf_sorted[0]["ret_20d"] - sector_perf_sorted[-1]["ret_20d"]) / 2.0 if len(sector_perf_sorted) >= 2 else 2.0
    adv_ratio = adv / len(sector_perf) if sector_perf else 0.5
    style_spread = indices["QQQ"]["ret_20d"] - indices["IWM"]["ret_20d"]
    style_label = "大盘科技成长占优(QQQ强于IWM)" if style_spread > 1.5 else (
        "小盘风格占优(IWM强于QQQ)" if style_spread < -1.5 else "美股大小盘风格均衡"
    )

    primary = indices["SPY"]
    classified = _classify_regime(primary, float(adv_ratio), float(sector_spread), float(style_spread))

    return {
        "market": "US",
        "market_name": "美国股票与ETF市场",
        "primary_benchmark": "SPY (S&P 500)",
        **classified,
        "indices": indices,
        "breadth": {
            "advancers": adv,
            "decliners": max(0, len(sector_perf) - adv),
            "advance_ratio": round(adv_ratio, 3),
            "sample_note": "基于美股6大核心行业ETF日度宽度统计",
        },
        "style_analysis": {
            "growth_vs_smallcap_20d_spread_pct": round(style_spread, 2),
            "label": style_label,
        },
        "sector_rotation": {
            "leaders": sector_perf_sorted[:3],
            "laggards": sector_perf_sorted[-3:][::-1],
            "dispersion_pct": round(sector_spread, 2),
        },
        "macro_watch": [
            "关注FOMC利率路径、美债10Y收益率与美元指数对成长股估值的影响",
            "关注财报季业绩指引与个股隐含波动率跳升风险",
            "关注做空ETF/个股融券费率与逼空风险",
        ],
        "provenance": prov_list[0] if prov_list else {},
    }
