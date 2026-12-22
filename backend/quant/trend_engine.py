"""Section 06: Stock Trend Analysis Engine.

Exact mathematical implementations of MAs (5/20/60/120), slopes, breakout/pullback,
volume-price behavior, Wilder RSI, EMA MACD, ATR, Bollinger Bands, relative strength,
and Beta-stripped residual momentum.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd


def compute_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100.0 - (100.0 / (1.0 + rs))


def compute_macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> Dict[str, pd.Series]:
    ema_fast = close.ewm(span=fast, adjust=False).mean()
    ema_slow = close.ewm(span=slow, adjust=False).mean()
    dif = ema_fast - ema_slow
    dea = dif.ewm(span=signal, adjust=False).mean()
    hist = (dif - dea) * 2.0
    return {"dif": dif, "dea": dea, "hist": hist}


def compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    prev_close = close.shift(1)
    tr = pd.concat([
        (high - low),
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()


def compute_bollinger(close: pd.Series, period: int = 20, num_std: float = 2.0) -> Dict[str, pd.Series]:
    mid = close.rolling(period).mean()
    std = close.rolling(period).std()
    upper = mid + num_std * std
    lower = mid - num_std * std
    pct_b = (close - lower) / (upper - lower).replace(0, np.nan)
    bandwidth = (upper - lower) / mid.replace(0, np.nan) * 100.0
    return {"upper": upper, "mid": mid, "lower": lower, "pct_b": pct_b, "bandwidth": bandwidth}


def analyze_stock_trend(
    df: pd.DataFrame,
    benchmark_df: Optional[pd.DataFrame] = None,
    sector_ret_20d: Optional[float] = None,
    sector_ret_60d: Optional[float] = None,
) -> Dict[str, Any]:
    """Run full 4-part trend diagnostics and return explicit classification + numerical triggers."""
    work = df.copy().sort_values("trade_date").reset_index(drop=True)
    close = work["close"].astype(float)
    high = work["high"].astype(float)
    low = work["low"].astype(float)
    vol = work["volume"].astype(float)
    last = float(close.iloc[-1])

    # 1. Price Trend & Moving Averages
    mas: Dict[str, float] = {}
    ma_dist: Dict[str, float] = {}
    ma_slopes: Dict[str, float] = {}
    for w in (5, 20, 60, 120):
        s = close.rolling(w).mean()
        val = float(s.iloc[-1]) if len(close) >= w and pd.notna(s.iloc[-1]) else last
        mas[f"ma{w}"] = round(val, 4)
        ma_dist[f"dist_ma{w}_pct"] = round((last / val - 1.0) * 100.0, 2) if val > 0 else 0.0
        if len(s.dropna()) >= 6:
            prev_val = float(s.dropna().iloc[-6])
            ma_slopes[f"slope_ma{w}_5d_pct"] = round((val / prev_val - 1.0) * 100.0, 2) if prev_val > 0 else 0.0
        else:
            ma_slopes[f"slope_ma{w}_5d_pct"] = 0.0

    # High/Low structure & breakout / pullback
    hi_20 = float(high.tail(20).max())
    lo_20 = float(low.tail(20).min())
    hi_60 = float(high.tail(60).max())
    lo_60 = float(low.tail(60).min())
    hi_252 = float(high.tail(252).max())
    lo_252 = float(low.tail(252).min())

    prev_hi_20 = float(high.iloc[-21:-1].max()) if len(high) >= 22 else hi_20
    prev_hi_60 = float(high.iloc[-61:-1].max()) if len(high) >= 62 else hi_60

    is_breakout_20 = last >= prev_hi_20 * 0.995
    is_breakout_60 = last >= prev_hi_60 * 0.995
    near_ma20_pullback = (-2.5 <= ma_dist["dist_ma20_pct"] <= 2.5) and (mas["ma20"] > mas["ma60"])
    near_ma60_pullback = (-3.0 <= ma_dist["dist_ma60_pct"] <= 3.0) and (ma_slopes["slope_ma60_5d_pct"] >= -0.2)

    # Higher highs / higher lows check
    if len(high) >= 40:
        recent_hi = float(high.tail(20).max())
        prior_hi = float(high.iloc[-40:-20].max())
        recent_lo = float(low.tail(20).min())
        prior_lo = float(low.iloc[-40:-20].min())
        hh_hl = (recent_hi > prior_hi) and (recent_lo > prior_lo)
        lh_ll = (recent_hi < prior_hi) and (recent_lo < prior_lo)
    else:
        hh_hl = False
        lh_ll = False

    # 2. Volume-Price Analysis
    vol_ma20 = float(vol.tail(20).mean()) if len(vol) >= 20 else float(vol.mean() or 1.0)
    vol_ma5 = float(vol.tail(5).mean()) if len(vol) >= 5 else vol_ma20
    rel_vol_1d = float(vol.iloc[-1] / vol_ma20) if vol_ma20 > 0 else 1.0
    rel_vol_5d = float(vol_ma5 / vol_ma20) if vol_ma20 > 0 else 1.0
    ret_1d = float((close.iloc[-1] / close.iloc[-2] - 1.0) * 100.0) if len(close) >= 2 else 0.0
    ret_5d = float((close.iloc[-1] / close.iloc[-6] - 1.0) * 100.0) if len(close) >= 6 else 0.0
    ret_20d = float((close.iloc[-1] / close.iloc[-21] - 1.0) * 100.0) if len(close) >= 21 else 0.0
    ret_60d = float((close.iloc[-1] / close.iloc[-61] - 1.0) * 100.0) if len(close) >= 61 else 0.0

    # OBV divergence check (price making 20d high while OBV lagging)
    obv = (np.sign(close.diff().fillna(0.0)) * vol).cumsum()
    price_vol_divergence = False
    if len(close) >= 25:
        if close.iloc[-1] >= close.tail(20).max() * 0.99 and obv.iloc[-1] < obv.tail(20).max() * 0.96:
            price_vol_divergence = True

    if ret_5d > 1.5 and rel_vol_5d >= 1.25:
        vp_state = "放量上涨"
    elif -6.0 <= ret_5d <= 0.0 and rel_vol_5d <= 0.85 and mas["ma20"] >= mas["ma60"]:
        vp_state = "缩量回调"
    elif ret_5d < -2.0 and rel_vol_5d >= 1.25:
        vp_state = "放量下跌"
    elif price_vol_divergence:
        vp_state = "价量顶背离警示"
    else:
        vp_state = "量价中性平稳"

    # 3. Technical Indicators
    rsi14 = float(compute_rsi(close, 14).iloc[-1])
    macd = compute_macd(close)
    macd_dif = float(macd["dif"].iloc[-1])
    macd_dea = float(macd["dea"].iloc[-1])
    macd_hist = float(macd["hist"].iloc[-1])
    macd_prev_hist = float(macd["hist"].iloc[-2]) if len(close) >= 2 else macd_hist
    atr14 = float(compute_atr(work, 14).iloc[-1])
    atr_pct = (atr14 / last * 100.0) if last > 0 else 0.0
    bb = compute_bollinger(close, 20, 2.0)
    bb_upper = float(bb["upper"].iloc[-1])
    bb_mid = float(bb["mid"].iloc[-1])
    bb_lower = float(bb["lower"].iloc[-1])
    bb_pct_b = float(bb["pct_b"].iloc[-1]) if pd.notna(bb["pct_b"].iloc[-1]) else 0.5
    bb_bw = float(bb["bandwidth"].iloc[-1]) if pd.notna(bb["bandwidth"].iloc[-1]) else 0.0

    # 4. Relative Strength & Beta-Stripped Residual Momentum
    rel_mkt_20d = None
    rel_mkt_60d = None
    residual_mom_60d = None
    rs_line_change_20d = None
    if benchmark_df is not None and not benchmark_df.empty:
        merged = pd.merge(
            work[["trade_date", "close"]].rename(columns={"close": "s_close"}),
            benchmark_df[["trade_date", "close"]].rename(columns={"close": "b_close"}),
            on="trade_date",
            how="inner",
        ).sort_values("trade_date")
        if len(merged) >= 25:
            m_ret_20 = float((merged["b_close"].iloc[-1] / merged["b_close"].iloc[-21] - 1.0) * 100.0)
            s_ret_20 = float((merged["s_close"].iloc[-1] / merged["s_close"].iloc[-21] - 1.0) * 100.0)
            rel_mkt_20d = round(s_ret_20 - m_ret_20, 2)
            rs_ratio = merged["s_close"] / merged["b_close"]
            rs_line_change_20d = round(float((rs_ratio.iloc[-1] / rs_ratio.iloc[-21] - 1.0) * 100.0), 2)
        if len(merged) >= 65:
            m_ret_60 = float((merged["b_close"].iloc[-1] / merged["b_close"].iloc[-61] - 1.0) * 100.0)
            s_ret_60 = float((merged["s_close"].iloc[-1] / merged["s_close"].iloc[-61] - 1.0) * 100.0)
            rel_mkt_60d = round(s_ret_60 - m_ret_60, 2)
            # Strip market beta via OLS over last 120d (or available) to get residual momentum over last 60d
            sub = merged.tail(125).copy()
            sub["sr"] = sub["s_close"].pct_change()
            sub["br"] = sub["b_close"].pct_change()
            sub = sub.dropna()
            if len(sub) >= 40 and sub["br"].var() > 1e-10:
                beta_est = float(np.cov(sub["sr"], sub["br"], ddof=1)[0, 1] / sub["br"].var(ddof=1))
                resid = sub["sr"] - beta_est * sub["br"]
                residual_mom_60d = round(float((np.prod(1.0 + resid.tail(60)) - 1.0) * 100.0), 2)

    rel_sector_20d = round(ret_20d - sector_ret_20d, 2) if sector_ret_20d is not None else None
    rel_sector_60d = round(ret_60d - sector_ret_60d, 2) if sector_ret_60d is not None else None

    # 5. Deterministic 7-class Trend Classification with Explicit Triggers
    triggers: List[str] = []
    bull_align = (last > mas["ma20"] > mas["ma60"]) and (ma_slopes["slope_ma20_5d_pct"] > 0)
    bear_align = (last < mas["ma20"] < mas["ma60"]) and (ma_slopes["slope_ma20_5d_pct"] < 0)

    if (rsi14 >= 74 or ma_dist["dist_ma20_pct"] >= 14.0 or (bb_pct_b > 1.02 and price_vol_divergence)):
        trend_label = "高位风险"
        trend_code = "OVEREXTENDED_RISK"
        triggers.append(f"RSI(14)={rsi14:.1f}，价格偏离20日均线 {ma_dist['dist_ma20_pct']:+.2f}%，短期乖离过大。")
        if price_vol_divergence:
            triggers.append("价格创近期新高但OBV量能未同步确认，存在价量背离。")
    elif is_breakout_20 and rel_vol_1d >= 1.15 and last > mas["ma20"]:
        trend_label = "突破观察"
        trend_code = "BREAKOUT_WATCH"
        triggers.append(f"收盘价 {last:.2f} 突破近20日高点({prev_hi_20:.2f})，相对成交量 {rel_vol_1d:.2f}x。")
        if is_breakout_60:
            triggers.append(f"同步突破60日压力位({prev_hi_60:.2f})。")
    elif (near_ma20_pullback or near_ma60_pullback) and mas["ma20"] > mas["ma60"] and rsi14 >= 40:
        trend_label = "回调观察"
        trend_code = "PULLBACK_WATCH"
        triggers.append(f"多头排列背景下回踩均线支撑（距MA20 {ma_dist['dist_ma20_pct']:+.2f}%，距MA60 {ma_dist['dist_ma60_pct']:+.2f}%）。")
        triggers.append(f"量价状态：{vp_state}，RSI(14)={rsi14:.1f}。")
    elif bull_align and (hh_hl or macd_dif > macd_dea):
        trend_label = "上升趋势较强"
        trend_code = "STRONG_UPTREND"
        triggers.append(f"均线多头排列（现价 {last:.2f} > MA20 {mas['ma20']:.2f} > MA60 {mas['ma60']:.2f}），MA20斜率 {ma_slopes['slope_ma20_5d_pct']:+.2f}%。")
        if macd_dif > macd_dea:
            triggers.append(f"MACD位于多头区间（DIF {macd_dif:.3f} > DEA {macd_dea:.3f}）。")
        if residual_mom_60d is not None and residual_mom_60d > 0:
            triggers.append(f"剔除市场Beta后60日残差动量为 {residual_mom_60d:+.2f}%。")
    elif bear_align and (lh_ll or macd_dif < macd_dea):
        trend_label = "下降趋势"
        trend_code = "DOWNTREND"
        triggers.append(f"均线空头排列（现价 {last:.2f} < MA20 {mas['ma20']:.2f} < MA60 {mas['ma60']:.2f}），MA20斜率 {ma_slopes['slope_ma20_5d_pct']:+.2f}%。")
        if vp_state == "放量下跌":
            triggers.append(f"近5日放量下跌（相对成交量 {rel_vol_5d:.2f}x）。")
    elif last < mas["ma20"] and mas["ma20"] >= mas["ma60"] and macd_hist < macd_prev_hist:
        trend_label = "趋势减弱"
        trend_code = "WEAKENING"
        triggers.append(f"跌破MA20支撑（偏离 {ma_dist['dist_ma20_pct']:+.2f}%），MACD动能柱走弱。")
    else:
        trend_label = "走势不明确"
        trend_code = "UNCLEAR"
        triggers.append(f"均线交织震荡（距MA20 {ma_dist['dist_ma20_pct']:+.2f}%，距MA60 {ma_dist['dist_ma60_pct']:+.2f}%），RSI={rsi14:.1f}，尚未形成明确方向突破。")

    # Reference key levels strictly derived from real OHLCV & ATR
    support_level = round(max(lo_20, mas["ma20"] - 0.5 * atr14), 2)
    resistance_level = round(max(hi_20, bb_upper), 2)
    invalidation_level = round(min(mas["ma60"], last - 2.0 * atr14), 2)

    # Chart series (last 180 bars for Lightweight Charts)
    tail_df = work.tail(180).copy()
    tail_df["ma5"] = close.rolling(5).mean().tail(180)
    tail_df["ma20"] = close.rolling(20).mean().tail(180)
    tail_df["ma60"] = close.rolling(60).mean().tail(180)
    tail_df["ma120"] = close.rolling(120).mean().tail(180)
    kline_series = []
    for _, r in tail_df.iterrows():
        kline_series.append({
            "time": pd.to_datetime(r["trade_date"]).strftime("%Y-%m-%d"),
            "open": round(float(r["open"]), 4),
            "high": round(float(r["high"]), 4),
            "low": round(float(r["low"]), 4),
            "close": round(float(r["close"]), 4),
            "volume": round(float(r["volume"]), 2),
            "ma5": round(float(r["ma5"]), 4) if pd.notna(r["ma5"]) else None,
            "ma20": round(float(r["ma20"]), 4) if pd.notna(r["ma20"]) else None,
            "ma60": round(float(r["ma60"]), 4) if pd.notna(r["ma60"]) else None,
            "ma120": round(float(r["ma120"]), 4) if pd.notna(r["ma120"]) else None,
        })

    return {
        "classification": trend_label,
        "classification_code": trend_code,
        "triggers": triggers,
        "price_trend": {
            **mas,
            **ma_dist,
            **ma_slopes,
            "high_20d": round(hi_20, 4),
            "low_20d": round(lo_20, 4),
            "high_60d": round(hi_60, 4),
            "low_60d": round(lo_60, 4),
            "high_252d": round(hi_252, 4),
            "low_252d": round(lo_252, 4),
            "is_breakout_20d": is_breakout_20,
            "is_breakout_60d": is_breakout_60,
            "near_ma20_pullback": near_ma20_pullback,
            "higher_highs_higher_lows": hh_hl,
        },
        "volume_price": {
            "state": vp_state,
            "rel_vol_1d": round(rel_vol_1d, 2),
            "rel_vol_5d": round(rel_vol_5d, 2),
            "price_vol_divergence": price_vol_divergence,
            "ret_1d_pct": round(ret_1d, 2),
            "ret_5d_pct": round(ret_5d, 2),
            "ret_20d_pct": round(ret_20d, 2),
            "ret_60d_pct": round(ret_60d, 2),
        },
        "indicators": {
            "rsi14": round(rsi14, 2) if pd.notna(rsi14) else None,
            "macd_dif": round(macd_dif, 4),
            "macd_dea": round(macd_dea, 4),
            "macd_hist": round(macd_hist, 4),
            "atr14": round(atr14, 4),
            "atr_pct": round(atr_pct, 2),
            "bb_upper": round(bb_upper, 4),
            "bb_mid": round(bb_mid, 4),
            "bb_lower": round(bb_lower, 4),
            "bb_pct_b": round(bb_pct_b, 3),
            "bb_bandwidth_pct": round(bb_bw, 2),
        },
        "relative_performance": {
            "vs_market_20d_pct": rel_mkt_20d,
            "vs_market_60d_pct": rel_mkt_60d,
            "rs_line_change_20d_pct": rs_line_change_20d,
            "vs_sector_20d_pct": rel_sector_20d,
            "vs_sector_60d_pct": rel_sector_60d,
            "residual_momentum_60d_pct": residual_mom_60d,
        },
        "key_levels": {
            "support_reference": support_level,
            "resistance_reference": resistance_level,
            "invalidation_reference": invalidation_level,
            "rule_note": "基于真实20/60日高低点、均线及14日ATR客观计算，不作为成交保证。",
        },
        "kline_series": kline_series,
    }
