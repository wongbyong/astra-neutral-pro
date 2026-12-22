// Financial Charts Engine: TradingView Lightweight Charts (Candlestick + Volume + MA) + Apache ECharts

const activeCharts = [];

export function disposeAllCharts() {
  while (activeCharts.length) {
    const c = activeCharts.pop();
    try {
      if (c.remove) c.remove();
      if (c.dispose) c.dispose();
    } catch {}
  }
}

export function renderCandlestickChart(containerId, klineSeries, keyLevels = null) {
  const el = document.getElementById(containerId);
  if (!el || !window.LightweightCharts || !klineSeries?.length) return;
  el.innerHTML = "";

  const chart = window.LightweightCharts.createChart(el, {
    width: el.clientWidth || 720,
    height: el.clientHeight || 340,
    layout: {
      background: { color: "#091120" },
      textColor: "#94a3b8",
      fontSize: 11,
      fontFamily: "JetBrains Mono, monospace",
    },
    grid: {
      vertLines: { color: "rgba(30,45,71,0.45)" },
      horzLines: { color: "rgba(30,45,71,0.45)" },
    },
    rightPriceScale: { borderColor: "#1e2d47" },
    timeScale: { borderColor: "#1e2d47", timeVisible: true },
    crosshair: { mode: 1 },
  });

  const candleSeries = chart.addCandlestickSeries({
    upColor: "#10b981",
    downColor: "#ef4444",
    borderUpColor: "#10b981",
    borderDownColor: "#ef4444",
    wickUpColor: "#10b981",
    wickDownColor: "#ef4444",
  });
  candleSeries.setData(
    klineSeries.map((d) => ({
      time: d.time,
      open: d.open,
      high: d.high,
      low: d.low,
      close: d.close,
    }))
  );

  // Volume histogram
  const volSeries = chart.addHistogramSeries({
    priceFormat: { type: "volume" },
    priceScaleId: "",
  });
  volSeries.priceScale().applyOptions({ scaleMargins: { top: 0.80, bottom: 0 } });
  volSeries.setData(
    klineSeries.map((d) => ({
      time: d.time,
      value: d.volume,
      color: d.close >= d.open ? "rgba(16,185,129,0.28)" : "rgba(239,68,68,0.28)",
    }))
  );

  // MA lines
  const maSpecs = [
    { key: "ma5", color: "#38bdf8", width: 1 },
    { key: "ma20", color: "#f59e0b", width: 1.5 },
    { key: "ma60", color: "#a855f7", width: 1.5 },
    { key: "ma120", color: "#64748b", width: 1 },
  ];
  for (const ms of maSpecs) {
    const pts = klineSeries
      .filter((d) => d[ms.key] !== null && d[ms.key] !== undefined)
      .map((d) => ({ time: d.time, value: d[ms.key] }));
    if (pts.length > 2) {
      const ls = chart.addLineSeries({
        color: ms.color,
        lineWidth: ms.width,
        priceLineVisible: false,
        lastValueVisible: false,
      });
      ls.setData(pts);
    }
  }

  // Reference support / invalidation lines
  if (keyLevels?.invalidation_reference) {
    candleSeries.createPriceLine({
      price: keyLevels.invalidation_reference,
      color: "#ef4444",
      lineWidth: 1,
      lineStyle: 2,
      axisLabelVisible: true,
      title: "失效参考",
    });
  }
  if (keyLevels?.resistance_reference) {
    candleSeries.createPriceLine({
      price: keyLevels.resistance_reference,
      color: "#38bdf8",
      lineWidth: 1,
      lineStyle: 2,
      axisLabelVisible: true,
      title: "压力参考",
    });
  }

  chart.timeScale().fitContent();
  const ro = new ResizeObserver(() => {
    if (el.clientWidth > 0) chart.applyOptions({ width: el.clientWidth });
  });
  ro.observe(el);
  activeCharts.push({ remove: () => { ro.disconnect(); chart.remove(); } });
}

export function renderEChart(containerId, option) {
  const el = document.getElementById(containerId);
  if (!el || !window.echarts) return;
  const chart = window.echarts.init(el, null, { renderer: "canvas" });
  chart.setOption({
    backgroundColor: "transparent",
    textStyle: { color: "#94a3b8", fontFamily: "Inter, sans-serif" },
    ...option,
  });
  const ro = new ResizeObserver(() => chart.resize());
  ro.observe(el);
  activeCharts.push({ dispose: () => { ro.disconnect(); chart.dispose(); } });
  return chart;
}
