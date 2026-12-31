// The Charts page: one asset with indicators, trades and drawings, or several compared in percent.
// Drawn with TradingView's Lightweight Charts (Apache 2.0). Its logo in the chart is the link that the licence asks for.
const LW = window.LightweightCharts, UP = '#1F6F5C', DOWN = '#B4541F', GREY = '#5B6170', INK = '#15171C';
const COMPARE_COLORS = ['#257de0', '#f47230', '#6a4ce2', '#f2a600', '#ee7fac', '#ec4647', '#008a17'];
const DAY_S = 86400;
const RANGES = { '1W': [7, 'H'], '1M': [31, 'D'], '6M': [183, 'D'], '1Y': [365, 'D'], '3Y': [1096, 'W'], '5Y': [1826, 'W'], Max: [0, 'W'] };  // days, bars
const STEPS = { H: ['1h', '1 hour'], D: ['Day', '1 day'], W: ['Week', '1 week'], M: ['Month', '1 month'] };
const INDICATORS = { ma50: ['MA 50', '#257de0'], ma200: ['MA 200', '#f47230'], bands: ['Bollinger', '#8A8F99'], volume: ['Volume'], rsi: ['RSI', '#6a4ce2'], macd: ['MACD', '#257de0'] };
const TOOLS = { LEVEL: 'Level', TREND: 'Trend line', MEASURE: 'Measure' };
const PERIODS = [['1m', '1 month'], ['6m', '6 months'], ['1y', '1 year'], ['3y', '3 years'], ['5y', '5 years']];
const TRADE_TEXTS = 12;  // with more trades in sight, only arrows
const VIEW_KEY = 'charts-view';

// What is kept in this browser
const view = { symbol: '', range: '1Y', step: 'D', candles: true, ind: { ma50: true, volume: true }, trades: true, cost: true, log: false };
try { Object.assign(view, JSON.parse(localStorage.getItem(VIEW_KEY))); } catch { /* the defaults do */ }
if (!RANGES[view.range] || !STEPS[view.step]) Object.assign(view, { range: '1Y', step: 'D' });

let assets = [], compared = [], loaded = {}, request = 0;  // loaded: symbol -> what the server sent for view.step
let chart = null, main = null, bars = [], lines = [], fills = [], drawn = [];
let tool = '', draft = null, problem = '';

const asset = (symbol = view.symbol) => assets.find((a) => a.symbol === symbol);
const current = () => loaded[view.symbol];
const comparing = () => compared.length > 0;
const money = (v) => { const a = Math.abs(v); return eur(v, a >= 10000 || !a ? 0 : a >= 1 ? 2 : Math.min(8, 3 - Math.floor(Math.log10(a)))); };
const timeText = (t) => (view.step === 'H' ? new Date(t * 1000).toLocaleString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' }) : dayText(t * 1000));

// ---- Data ----
const readBars = (rows) => rows.map(([time, ...p]) => (p.length > 1 ? { time, open: p[0], high: p[1], low: p[2], close: p[3], volume: p[4], candle: true } : { time, close: p[0] }));

async function fetchCharts() {
  const step = view.step, symbols = [view.symbol, ...compared];
  const got = await Promise.all(symbols.map((s) => api(`/api/charts/${encodeURIComponent(s)}?step=${step}`)));
  return Object.fromEntries(got.map((d) => [d.symbol, { ...d, bars: readBars(d.bars) }]));
}

// Load what the view asks for and draw it. With `keep` the visible period stays.
async function show(keep = false) {
  const mine = ++request;
  controls();
  try {
    const got = await fetchCharts();
    if (mine !== request) return;  // something else was chosen meanwhile
    loaded = got; problem = '';
  } catch (err) {
    if (mine !== request) return;
    problem = err.message;
  }
  controls();
  if (!problem) build(keep);
}

// New prices, without touching what the user is looking at
async function refresh() {
  if (document.hidden || !chart || draft) return;
  const mine = request;
  const got = await fetchCharts().catch(() => null);  // the next one may work
  if (!got || mine !== request || draft) return;
  const same = got[view.symbol].bars.length && got[view.symbol].bars.some((b) => b.candle) === bars.some((b) => b.candle);
  loaded = got;
  if (!same) return build(true);
  readCurrent();
  fills.forEach((fill) => fill());
  legend();
}

function remember() {
  try { localStorage.setItem(VIEW_KEY, JSON.stringify(view)); } catch { /* not kept then */ }
  history.replaceState(null, '', '?symbol=' + encodeURIComponent(view.symbol));
}

// The last item of a list sorted by time that isn't after t; its index, or 0
function indexAt(list, t) {
  let lo = 0, hi = list.length - 1;
  while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (list[mid].time <= t) lo = mid; else hi = mid - 1; }
  return lo;
}

// ---- Drawings: kept as time and price, so that they stay in place with other bars ----
class Shape {
  constructor(d) {
    this.d = d;
    this.views = [{ renderer: () => ({ draw: (target) => target.useMediaCoordinateSpace(({ context, mediaSize }) => this.paint(context, mediaSize)) }) }];
  }

  attached(parts) { this.parts = parts; }

  paneViews() { return this.views; }

  paint(g, size) {
    const { a, b, kind } = this.d, x = ([t]) => this.parts.chart.timeScale().logicalToCoordinate(indexAt(bars, t)), y = ([, p]) => this.parts.series.priceToCoordinate(p);
    const x1 = x(a), y1 = y(a), x2 = x(b), y2 = y(b);
    if ([x1, y1, x2, y2].includes(null)) return;
    g.save();
    if (kind === 'MEASURE') this.measure(g, size, x1, y1, x2, y2);
    else {
      g.strokeStyle = g.fillStyle = INK; g.lineWidth = 1.8;
      const endX = x2 === x1 ? x2 : x2 > x1 ? size.width : 0, endY = x2 === x1 ? y2 : y1 + ((y2 - y1) / (x2 - x1)) * (endX - x1);
      g.beginPath(); g.moveTo(x1, y1); g.lineTo(endX, endY); g.stroke();
      for (const [px, py] of [[x1, y1], [x2, y2]]) { g.beginPath(); g.arc(px, py, 3.5, 0, 7); g.fill(); }
    }
    g.restore();
  }

  measure(g, size, x1, y1, x2, y2) {
    const { a, b } = this.d, change = b[1] / a[1] - 1, days = Math.abs(b[0] - a[0]) / DAY_S;
    const text = `${changeText(change)}, ${days < 2 ? `${Math.round(days * 24)} h` : `${Math.round(days)} days`}`;
    g.strokeStyle = g.fillStyle = change < 0 ? DOWN : UP; g.lineWidth = 1.5;
    g.globalAlpha = 0.14; g.fillRect(x1, y1, x2 - x1, y2 - y1); g.globalAlpha = 1; g.strokeRect(x1, y1, x2 - x1, y2 - y1);
    if (Math.max(x1, x2) < 0 || Math.min(x1, x2) > size.width) return;
    g.font = '600 13px Inter, sans-serif';
    const w = g.measureText(text).width + 16, left = Math.max(2, Math.min(size.width - w - 2, (x1 + x2 - w) / 2)), top = Math.max(2, Math.min(y1, y2) - 30);
    g.fillRect(left, top, w, 24); g.fillStyle = '#fff'; g.fillText(text, left + 8, top + 17);
  }
}

function showDrawings() {
  drawn.forEach((remove) => remove());
  drawn = [];
  if (!main || comparing()) return;
  for (const d of [...current().drawings, ...(draft?.b ? [draft] : [])]) {
    if (d.kind === 'LEVEL') {
      const line = main.createPriceLine({ price: d.a[1], color: INK, lineWidth: 1, lineStyle: 0, title: '' });
      drawn.push(() => main.removePriceLine(line));
    } else {
      const shape = new Shape(d);
      main.attachPrimitive(shape);
      drawn.push(() => main.detachPrimitive(shape));
    }
  }
}

function pointAt(p) {
  const price = main.coordinateToPrice(p.point.y), i = Math.max(0, Math.min(bars.length - 1, Math.round(p.logical)));
  return price > 0 ? [bars[i].time, price] : null;
}

async function clicked(p) {
  if (!tool || !p.point || p.logical == null || p.paneIndex > 0) return;
  const at = pointAt(p);
  if (!at) return;
  if (tool !== 'LEVEL' && !draft) { draft = { kind: tool, a: at }; return hint(); }
  const d = tool === 'LEVEL' ? { kind: tool, a: at } : { ...draft, b: at }, home = current();
  stopDrawing();
  try {
    home.drawings.push(await api(`/api/charts/${encodeURIComponent(home.symbol)}/drawings`, { method: 'POST', json: d }));
    problem = '';
  } catch (err) { problem = 'Not saved: ' + err.message; }
  showDrawings();
  controls();
}

function stopDrawing() { tool = ''; draft = null; }

async function removeDrawing(id) {
  const home = current();
  try {
    await api(`/api/charts/${encodeURIComponent(home.symbol)}/drawings/${id}`, { method: 'DELETE' });
    home.drawings = home.drawings.filter((d) => d.id !== id); problem = '';
  } catch (err) { problem = 'Not removed: ' + err.message; }
  showDrawings();
  controls();
}

// ---- Chart ----
const readCurrent = () => { bars = current().bars; };
const smallest = () => { const p = bars.at(-1).close; return p >= 1 ? 0.01 : 10 ** Math.max(-8, Math.floor(Math.log10(p)) - 3); };

function build(keep) {
  const range = keep && chart && !comparing() ? chart.timeScale().getVisibleLogicalRange() : null;
  chart?.remove();
  chart = main = null; lines = []; fills = []; drawn = [];
  readCurrent();
  $('ch-legend').innerHTML = '';
  $('ch-empty').hidden = bars.length > 1;
  $('ch-empty').textContent = 'Not enough prices yet. One is added every day; for older ones, import a file.';
  if (bars.length < 2) return;
  chart = LW.createChart($('ch-chart'), {
    autoSize: true,
    layout: { background: { color: '#FBFAF7' }, textColor: GREY, fontFamily: 'Inter, sans-serif', fontSize: 12, panes: { separatorColor: '#E6E3DA' } },
    grid: { vertLines: { visible: false }, horzLines: { color: '#EEEBE3' } },
    rightPriceScale: { borderVisible: false, mode: comparing() ? 2 : view.log ? 1 : 0, scaleMargins: { top: 0.16, bottom: showsVolume() ? 0.2 : 0.06 } },
    timeScale: { borderColor: '#E6E3DA', timeVisible: view.step === 'H', secondsVisible: false, ...(view.step === 'H' && { tickMarkFormatter: hourTick }) },
    crosshair: { mode: 0 }, handleScroll: { vertTouchDrag: false }, localization: { locale: 'en-GB', timeFormatter: timeText },
  });
  $('ch-chart').setAttribute('role', 'img');
  $('ch-chart').setAttribute('aria-label', `${asset().name}: ${money(bars[0].close)} on ${timeText(bars[0].time)}, ${money(bars.at(-1).close)} on ${timeText(bars.at(-1).time)}`);
  if (comparing()) buildComparison(); else buildAsset();
  fills.forEach((fill) => fill());
  chart.subscribeCrosshairMove((p) => {
    legend(p);
    if (draft && p.point && p.logical != null && !p.paneIndex) { draft.b = pointAt(p) || draft.b; showDrawings(); }
  });
  chart.subscribeClick(clicked);
  showDrawings();
  if (range) chart.timeScale().setVisibleLogicalRange(range); else zoom();
  legend();
  // The library works out what is visible a moment later
  chart.timeScale().subscribeVisibleLogicalRangeChange(() => setTimeout(rangeChanged, 60));
  setTimeout(rangeChanged, 150);
}

// Times are UTC; hours are shown in the local time of the browser
function hourTick(t, kind) {
  const at = new Date(t * 1000);
  return kind >= 3 ? at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }) : at.toLocaleDateString('en-GB', kind === 0 ? { year: 'numeric' } : kind === 1 ? { month: 'short' } : { day: 'numeric', month: 'short' });
}

const priceFormat = () => ({ type: 'custom', minMove: smallest(), formatter: money });
const pointsOf = (values) => bars.map((b, i) => (values[i] == null ? { time: b.time } : { time: b.time, value: values[i] }));

// `values` is called again when new prices arrive
function addLine(name, color, values, { pane = 0, raw = false, ...options } = {}) {
  const series = chart.addSeries(LW.LineSeries, { color, lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, priceFormat: priceFormat(), ...options }, pane);
  const line = { series, name, color, raw, data: [] };
  fills.push(() => { line.data = values(); series.setData(line.data); });
  lines.push(line);
  return series;
}

function buildComparison() {
  main = addLine('', UP, () => bars.map((b) => ({ time: b.time, value: b.close })), { lastValueVisible: true });
  lines = [];
  compared.forEach((s, i) => addLine(asset(s).name, COMPARE_COLORS[i], () => loaded[s].bars.map((b) => ({ time: b.time, value: b.close })), { lastValueVisible: true }));
  addTrades([[main, () => true]]);
}

const hasCandles = () => bars.some((b) => b.candle);
const hasVolume = () => bars.some((b) => b.volume != null);
const showsVolume = () => view.ind.volume && !comparing() && hasVolume();

function buildAsset() {
  const closes = () => bars.map((b) => b.close);
  if (view.candles && hasCandles()) {
    // The line carries everything that belongs to the price. It is only visible where there are no candles.
    main = chart.addSeries(LW.LineSeries, { color: UP, lineWidth: 2, priceLineVisible: false, lastValueVisible: !bars.at(-1).candle, crosshairMarkerVisible: false, priceFormat: priceFormat() });
    const candles = chart.addSeries(LW.CandlestickSeries, { upColor: UP, downColor: DOWN, wickUpColor: UP, wickDownColor: DOWN, borderVisible: false, lastValueVisible: !!bars.at(-1).candle, priceLineVisible: !!bars.at(-1).candle, priceFormat: priceFormat() });
    fills.push(() => {
      main.setData(bars.map((b) => ({ time: b.time, value: b.close, ...(b.candle && { color: 'transparent' }) })));
      candles.setData(bars.map((b) => (b.candle ? { time: b.time, open: b.open, high: b.high, low: b.low, close: b.close } : { time: b.time })));
    });
    addTrades([[main, (b) => !b.candle], [candles, (b) => b.candle]]);
  } else {
    main = chart.addSeries(LW.AreaSeries, { lineColor: UP, lineWidth: 2, topColor: '#1F6F5C33', bottomColor: '#1F6F5C05', priceFormat: priceFormat() });
    fills.push(() => main.setData(bars.map((b) => ({ time: b.time, value: b.close }))));
    addTrades([[main, () => true]]);
  }
  const [ma50, ma200, bands] = [INDICATORS.ma50, INDICATORS.ma200, INDICATORS.bands];
  if (view.ind.ma50) addLine(...ma50, () => pointsOf(movingAverage(closes(), 50)), { lineWidth: 1.5 });
  if (view.ind.ma200) addLine(...ma200, () => pointsOf(movingAverage(closes(), 200)), { lineWidth: 1.5 });
  // A lower band below zero has no place on a log scale
  if (view.ind.bands) for (const [key, name] of [['upper', 'Upper band'], ['middle', 'Middle'], ['lower', 'Lower band']]) addLine(name, bands[1], () => pointsOf(bollinger(closes())[key].map((v) => (v > 0 ? v : null))), { lineWidth: 1 });
  if (showsVolume()) {
    const volume = chart.addSeries(LW.HistogramSeries, { priceScaleId: 'volume', priceFormat: { type: 'volume' }, priceLineVisible: false, lastValueVisible: false });
    fills.push(() => volume.setData(bars.map((b) => (b.volume == null ? { time: b.time } : { time: b.time, value: b.volume, color: b.close < b.open ? '#B4541F55' : '#1F6F5C55' }))));
    chart.priceScale('volume').applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
  }
  let pane = 1;
  if (view.ind.rsi) {
    const rsi = addLine(...INDICATORS.rsi, () => pointsOf(strengthIndex(closes())), { pane: pane++, raw: true, lineWidth: 1.5, lastValueVisible: true, priceFormat: { type: 'price', precision: 0, minMove: 1 }, autoscaleInfoProvider: () => ({ priceRange: { minValue: 10, maxValue: 90 } }) });
    for (const price of [30, 70]) rsi.createPriceLine({ price, color: '#8A8F99', lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
  }
  if (view.ind.macd) {
    const digits = Math.max(0, Math.min(8, 3 - Math.floor(Math.log10(bars.at(-1).close)))), format = { type: 'price', precision: digits, minMove: 10 ** -digits };
    const columns = chart.addSeries(LW.HistogramSeries, { priceLineVisible: false, lastValueVisible: false, priceFormat: format }, pane);
    fills.push(() => { const d = macd(closes()).difference; columns.setData(bars.map((b, i) => (d[i] == null ? { time: b.time } : { time: b.time, value: d[i], color: d[i] < 0 ? '#B4541F66' : '#1F6F5C66' }))); });
    addLine('MACD', INDICATORS.macd[1], () => pointsOf(macd(closes()).line), { pane, raw: digits, lineWidth: 1.5, priceFormat: format });
    addLine('Signal', '#f47230', () => pointsOf(macd(closes()).signal), { pane, raw: digits, lineWidth: 1.5, priceFormat: format });
  }
  chart.panes().forEach((p, i) => {
    p.setStretchFactor(i ? 1 : 3.6);
    if (i) p.priceScale('right').applyOptions({ mode: 0, scaleMargins: { top: 0.1, bottom: 0.1 } });
  });
  if (view.cost && current().average_cost_eur) main.createPriceLine({ price: current().average_cost_eur, color: GREY, lineWidth: 1, lineStyle: 2, title: 'My average cost' });
}

// ---- Trades ----
let trades = [], tradeText = null, tradeMarks = [];  // trades: per bar and direction { time, sold, eur }

function addTrades(targets) {  // [series, which bars it draws]
  trades = []; tradeMarks = []; tradeText = null;
  fills.push(() => {
    const sums = {};
    for (const t of current().trades) {
      const at = dayMs(t.date) / 1000 + (view.step === 'H' ? DAY_S / 2 : 0);  // only the day of a trade is known
      if (at < bars[0].time - (view.step === 'D' ? 0 : 31 * DAY_S)) continue;
      const time = bars[indexAt(bars, at)].time, key = `${time} ${t.type}`;
      if (at >= bars[0].time) (sums[key] ??= { time, sold: t.type === 'SELL', eur: 0 }).eur += t.amount_eur;
    }
    trades = Object.values(sums).sort((a, b) => a.time - b.time);
    if (tradeMarks.length) markTrades(true);
  });
  if (view.trades) tradeMarks = targets.map(([series, draws]) => ({ marks: LW.createSeriesMarkers(series, []), draws }));
}

const tradeLabel = (t) => `${t.sold ? 'Sold' : 'Bought'} ${eur(t.eur)}`;

function markTrades(always = false) {
  const { from = 0, to = Infinity } = chart.timeScale().getVisibleRange() || {};
  const text = trades.filter((t) => t.time >= from && t.time <= to).length <= TRADE_TEXTS;
  if (!always && text === tradeText) return;
  tradeText = text;
  for (const { marks, draws } of tradeMarks) {
    marks.setMarkers(trades.filter((t) => draws(bars[indexAt(bars, t.time)])).map((t) => ({ time: t.time, position: t.sold ? 'aboveBar' : 'belowBar', shape: t.sold ? 'arrowDown' : 'arrowUp', color: INK, ...(text && { text: tradeLabel(t) }) })));
  }
}

function rangeChanged() {
  if (!chart) return;
  if (tradeMarks.length) markTrades();
  if (comparing()) legend();
}

// ---- Period and legend ----
function zoom() {
  const days = RANGES[view.range][0], scale = chart.timeScale(), end = bars.at(-1).time;
  if (comparing()) {
    const last = Math.max(end, ...lines.map((l) => l.data.at(-1)?.time || 0));
    return scale.setVisibleRange({ from: days ? Math.max(bars[0].time, last - days * DAY_S) : bars[0].time, to: last });
  }
  const first = days ? indexAt(bars, end - days * DAY_S) : 0;
  scale.setVisibleLogicalRange({ from: first - 0.5, to: bars.length + Math.max(1, (bars.length - first) * 0.03) });
}

function legend(p) {
  if (!chart) return;
  const seen = comparing() ? chart.timeScale().getVisibleRange() : null, t = p?.time ?? seen?.to ?? bars.at(-1).time;
  const i = indexAt(bars, t), b = bars[i];
  const upTo = (data) => { const j = data.length ? indexAt(data, t) : 0; return data[j]?.time <= t ? data[j].value : undefined; };
  const since = (data, last) => { const first = data.find((q) => q.time >= (seen?.from ?? 0)); return first && last != null ? last / first.value - 1 : null; };
  const change = comparing() ? since(bars.map((q) => ({ time: q.time, value: q.close })), b.close) : i ? b.close / bars[i - 1].close - 1 : null;
  const tinted = (v) => (v == null ? '' : `<span class="${v < 0 ? 'neg' : 'pos'}">${changeText(v)}</span>`);
  const candle = b.candle && view.candles && !comparing();
  const values = lines.map((l) => {
    const v = upTo(l.data);
    const text = v == null ? '–' : comparing() ? changeText(since(l.data, v) ?? 0) : l.raw === false ? money(v) : v.toFixed(l.raw === true ? 0 : l.raw);
    return `<span style="color:${l.color}">${esc(l.name)} ${text}</span>`;
  });
  const own = p?.time && view.trades ? trades.filter((q) => q.time === b.time).map((q) => `<span><b>${tradeLabel(q)}</b></span>`) : [];
  $('ch-legend').innerHTML = `<h2>${esc(asset().name)} <span class="mut">${STEPS[view.step][1]}</span></h2>
    <div><span class="mut">${timeText(b.time)}</span> ${candle ? `<span>O ${money(b.open)}</span> <span>H ${money(b.high)}</span> <span>L ${money(b.low)}</span> <span>C <b>${money(b.close)}</b></span>` : `<span><b>${money(b.close)}</b></span>`} ${tinted(change)}</div>
    <div>${[...values, ...own].join(' ')}</div>`;
}

// ---- Controls ----
// items: [key, text, chosen, why it can't be used]
function buttons(id, items, label = '') {
  $(id).innerHTML = (label && `<span class="mut">${label}</span>`) + items.map(([key, text, on, why]) => `<button type="button" data-key="${key}" aria-pressed="${!!on && !why}"${why ? ` disabled title="${esc(why)}"` : ''}>${text}</button>`).join('');
}

function controls() {
  const d = current(), rows = d?.bars || [], busy = comparing() ? 'Not while comparing' : '';
  const candles = !d || rows.some((b) => b.candle), volume = !d || rows.some((b) => b.volume != null);
  const noHours = [view.symbol, ...compared].every((s) => asset(s)?.hours) ? '' : 'No hourly prices yet';
  $('ch-list').innerHTML = assets.map((a) => `<button type="button" data-key="${esc(a.symbol)}" aria-pressed="${a.symbol === view.symbol}"><b>${esc(a.name)}</b><span>${money(a.price_eur)}</span><small>${esc(a.symbol)}</small>${a.changes['1d'] == null ? '<span></span>' : `<span class="${a.changes['1d'] < 0 ? 'neg' : 'pos'}">${changeText(a.changes['1d'])}</span>`}</button>`).join('');
  buttons('ch-range', Object.entries(RANGES).map(([k, [, step]]) => [k, k, k === view.range, step === 'H' && noHours]));
  buttons('ch-step', Object.entries(STEPS).map(([k, [text]]) => [k, text, k === view.step, k === 'H' && noHours]), 'Bars');
  buttons('ch-type', [['candles', 'Candles', view.candles, busy || (candles ? '' : 'Only closing prices are known')], ['line', 'Line', !view.candles || busy || !candles]]);
  buttons('ch-ind', Object.entries(INDICATORS).map(([k, [text]]) => [k, text, view.ind[k], busy || (k === 'volume' && !volume ? 'The volume isn’t known' : '')]));
  buttons('ch-own', [['trades', 'My trades', view.trades], ['cost', 'My cost', view.cost, busy], ['log', 'Log scale', view.log, busy]]);
  buttons('ch-draw', Object.entries(TOOLS).map(([k, text]) => [k, text, k === tool, busy]), 'Draw');
  const left = compared.length < COMPARE_COLORS.length ? assets.filter((a) => a.symbol !== view.symbol && !compared.includes(a.symbol) && (view.step !== 'H' || a.hours)) : [];
  $('ch-compare').innerHTML = '<option value="">Compare with…</option>' + left.map((a) => `<option value="${esc(a.symbol)}">${esc(a.name)}</option>`).join('');
  $('ch-compare').disabled = !left.length;
  hint();
}

function hint() {
  const chip = (attribute, text, label) => `<button type="button" class="ch-chip" ${attribute} aria-label="${esc(label)}">${esc(text)}</button>`, d = current();
  let html = problem ? `<span class="neg">${esc(problem)}</span>` : '';
  if (tool) html += `<span>${tool === 'LEVEL' ? 'Click the price that you want to mark.' : draft ? 'Now click the end point.' : 'Click the start point.'}</span>${chip('data-cancel', 'Cancel', 'Cancel drawing')}`;
  else if (comparing()) html += `<span>In percent since the left edge of the chart. Drag or zoom to move it.</span>${compared.map((s) => chip(`data-compared="${esc(s)}"`, `${asset(s).name} ×`, `Remove ${asset(s).name} from the comparison`)).join('')}`;
  else if (d) {
    const first = d.bars.find((b) => b.candle), text = (q) => (q.kind === 'LEVEL' ? `Level ${money(q.a[1])}` : q.kind === 'TREND' ? 'Trend line' : 'Measurement');
    html += d.drawings.map((q) => chip(`data-drawing="${q.id}"`, `${text(q)} ×`, `Remove ${text(q).toLowerCase()}`)).join('');
    html += `<span>${!first ? 'Only closing prices are known so far. Candles come from Kraken, or from Lang &amp; Schwarz if you choose it as the price feed of the asset.' : d.bars.indexOf(first) > 5 ? `Candles since ${timeText(first.time)}, before that closing prices.` : 'Scroll or pinch to zoom, drag to move.'}</span>`;
  }
  $('ch-hint').innerHTML = html;
}

function onButton(id, act) {
  $(id).addEventListener('click', (e) => {
    const key = e.target.closest('button')?.dataset.key;
    if (key === undefined) return;
    act(key);
    remember();
    [...$(id).querySelectorAll('button')].find((b) => b.dataset.key === key)?.focus({ preventScroll: true });
  });
}

// The same data, drawn differently
function redraw() { controls(); if (current() && !problem) build(true); }

function withoutHours() { if (view.step === 'H' && ![view.symbol, ...compared].every((s) => asset(s).hours)) Object.assign(view, { range: '1M', step: 'D' }); }

onButton('ch-list', (symbol) => { stopDrawing(); view.symbol = symbol; compared = compared.filter((s) => s !== symbol); withoutHours(); show(); });
onButton('ch-range', (range) => {
  const same = view.step === RANGES[range][1] && current();
  Object.assign(view, { range, step: RANGES[range][1] });
  if (same && chart) { controls(); zoom(); } else show();
});
onButton('ch-step', (step) => { if (step === 'H') view.range = '1W'; else if (view.step === 'H') view.range = '6M'; view.step = step; show(); });
onButton('ch-type', (type) => { view.candles = type === 'candles'; redraw(); });
onButton('ch-ind', (key) => { view.ind[key] = !view.ind[key]; redraw(); });
onButton('ch-own', (key) => { view[key] = !view[key]; redraw(); });
onButton('ch-draw', (key) => { const same = tool === key; stopDrawing(); if (!same) tool = key; showDrawings(); controls(); });
$('ch-compare').addEventListener('change', (e) => { if (!e.target.value) return; stopDrawing(); compared.push(e.target.value); show(); });
$('ch-hint').addEventListener('click', (e) => {
  const d = e.target.closest('button')?.dataset;
  if (!d) return;
  if ('cancel' in d) { stopDrawing(); showDrawings(); controls(); }
  if (d.compared) { compared = compared.filter((s) => s !== d.compared); show(); }
  if (d.drawing) removeDrawing(+d.drawing);
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && tool) { stopDrawing(); showDrawings(); controls(); } });

// ---- Table ----
function renderTable() {
  const firsts = assets.filter((a) => a.first).map((a) => dayMs(a.first)), from = Math.min(...firsts), now = Date.now();
  const at = (iso) => ((dayMs(iso) - from) / (now - from || 1)) * 100, month = (iso) => dayText(dayMs(iso), { month: 'short', year: 'numeric' });
  $('ch-table').innerHTML = assets.length ? `<table class="t" style="min-width:860px"><thead><tr><th style="width:23%">Asset</th><th class="r" style="width:10%">Price</th>${PERIODS.map((p) => `<th class="r" style="width:8%">${p[1]}</th>`).join('')}<th style="width:27%;padding-left:28px">Stored${firsts.length ? `, ${dayText(from, { year: 'numeric' })} to today` : ''}</th></tr></thead><tbody>` +
    assets.map((a) => {
      const text = !a.first ? 'No prices yet' : !a.daily_from ? `Since ${dayText(dayMs(a.first))}` : a.daily_from > a.first ? `Weekly from ${month(a.first)}, daily from ${month(a.daily_from)}` : `Daily from ${month(a.first)}`;
      const bar = a.first ? `<div style="left:${at(a.first)}%;background:#8FBFAF"></div>${a.daily_from ? `<div style="left:${at(a.daily_from)}%;background:var(--accent)"></div>` : ''}` : '';
      return `<tr><th scope="row" style="font-weight:500">${esc(a.name)}<div class="mut" style="font-size:12px;font-weight:400">${esc(a.symbol)}</div></th><td class="r">${priceText(a.price_eur)}</td>${PERIODS.map(([k]) => (a.changes[k] == null ? '<td class="r mut">–</td>' : `<td class="r ${a.changes[k] < 0 ? 'neg' : 'pos'}">${changeText(a.changes[k])}</td>`)).join('')}<td style="padding-left:28px"><div class="cover">${bar}</div><div class="mut" style="font-size:12px;margin-top:5px">${text}</div></td></tr>`;
    }).join('') + '</tbody></table>' : '<div class="empty">No positions yet.</div>';
}

async function loadAssets() {
  assets = await api('/api/charts');
  renderTable();
}

async function start() {
  await loadAssets();
  if (!assets.length) {
    document.querySelector('.ch').innerHTML = '<div class="empty">No positions with a market price yet.</div>';
    return;
  }
  const asked = new URLSearchParams(location.search).get('symbol');
  view.symbol = (asset(asked) || asset() || assets[0]).symbol;
  withoutHours();
  await show();
  setInterval(async () => { if (document.hidden) return; await loadAssets().catch(() => {}); if (!tool) controls(); await refresh(); }, 60000);
}

const priceImport = setupPriceImport({ assets: () => assets.map((a) => [a.symbol, a.name]), selected: () => view.symbol, done: async () => { await loadAssets(); await show(true); } });
document.addEventListener('dragover', (e) => { if (e.dataTransfer.types.includes('Files')) e.preventDefault(); });
document.addEventListener('drop', (e) => {
  if (!e.dataTransfer.files.length) return;
  e.preventDefault();
  if (!$('price-dialog').open) { priceImport.open(); $('price-asset').value = ''; }
  priceImport.files.files = e.dataTransfer.files;
  if (!e.target.closest('dialog')) priceImport.submit();  // dropped into the dialog: the asset may still have to be chosen
});

loadMe();
start().catch((err) => { $('ch-empty').hidden = false; $('ch-empty').textContent = err.message; });
