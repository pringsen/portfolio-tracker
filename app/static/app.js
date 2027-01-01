const CLASS_COLORS = { STOCKS: '#2F6FD0', METALS: '#C9A227', CRYPTO: '#8E5BD0', 'FIXED ASSET': '#A7ABB3', CASH: '#7FD1B9' };

let settings = {}, state = {};

function lineChart(series, opts = {}) {
  // series: [{values:[...], color, dash}], shared x index. opts.bands: [{low:[...], high:[...], color}], behind the lines. opts.tick: text of a value
  const W = 800, H = opts.height || 220, n = Math.max(...series.map((s) => s.values.length));
  const all = series.flatMap((s) => s.values).filter((v) => v != null && isFinite(v) && v >= 0);
  const max = opts.max || Math.max(...all) * 1.08 || 1, min = opts.min ?? 0;
  const x = (i) => (n <= 1 ? 0 : (i / (n - 1)) * W);
  const y = (v) => H - 4 - ((Math.min(v, max) - min) / (max - min)) * (H - 10);
  const ticks = niceTicks(min, max, 4).filter((v) => v > min && v < max * 0.97), grid = ticks.map((v) => `<line x1="0" x2="${W}" y1="${y(v)}" y2="${y(v)}" stroke="#E6E3DA"/>`).join('');
  const tick = opts.tick || (opts.money && ((v) => eur(v / 1000) + 'k'));
  const yTicks = tick ? ticks.map((v) => `<span style="position:absolute;right:0;top:${y(v) - 18}px;font-size:12px;color:#5B6170">${tick(v)}</span>`).join('') : '';
  const paths = series.map((s) => {
    const d = s.values.map((v, i) => (v == null ? '' : `${x(i).toFixed(1)},${y(v).toFixed(1)}`)).filter(Boolean).join(' L');
    if (!d) return '';  // no capital is enough
    const area = s.fill ? `<path d="M${d} L${W},${H} L0,${H} Z" fill="${s.fill}"/>` : '';
    return `${area}<path d="M${d}" fill="none" stroke="${s.color}" stroke-width="${s.width || 2}" ${s.dash ? 'stroke-dasharray="6 5"' : ''} vector-effect="non-scaling-stroke"/>`;
  }).join('');
  const line = (values) => values.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`);
  const bands = (opts.bands || []).map((b) => `<path d="M${[...line(b.high), ...line(b.low).reverse()].join(' L')} Z" fill="${b.color}"/>`).join('');
  const marks = (opts.marks || []).map((m) => `<line x1="${x(m.i)}" x2="${x(m.i)}" y1="0" y2="${H}" stroke="${m.color}" ${m.dash ? 'stroke-dasharray="3 4"' : ''} vector-effect="non-scaling-stroke"/>`).join('');
  const labels = (opts.labels || []).map((l) => `<span style="position:absolute;left:${(x(l.i) / W) * 100}%;transform:translateX(${l.i === 0 ? '0' : l.i >= n - 1 ? '-100%' : '-50%'});white-space:nowrap;${l.style || ''}">${esc(l.text)}</span>`).join('');
  return `<div style="position:relative">${yTicks}<svg class="chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="height:${H}px" role="img" aria-label="${esc(opts.label || 'chart')}">${bands}${grid}${paths}${marks}</svg></div>
    <div style="position:relative;height:20px;font-size:12px;color:#5B6170;margin-top:6px">${labels}</div>`;
}

async function loadSummary(ready) {
  const s = ready ?? await api('/api/summary');
  state.summary = s;
  renderCash(s);
  const total = Object.values(s.by_class).reduce((a, b) => a + b, 0) || 1;
  const cls = Object.entries(s.by_class).sort((a, b) => b[1] - a[1]);
  $('alloc').innerHTML = cls.length ? `<div class="stack">${cls.map(([c, v]) => `<div style="width:${(v / total) * 100}%;background:${CLASS_COLORS[c] || '#999'}"></div>`).join('')}</div>
    <div class="legend">${cls.map(([c, v]) => `<div><span><span class="sw" style="background:${CLASS_COLORS[c] || '#999'}"></span>${esc(CLASS_NAMES[c] || c)}</span><span>${eur(v / 1000, 1)}k · ${pct(v / total, 0)}</span></div>`).join('')}</div>` : '<div class="empty">No positions yet.</div>';
  const line = (b, sub) => `<div class="kv"><span>${esc(b.name)}${sub ? `<div class="mut" style="font-size:12px">${sub}</div>` : ''}</span><span>${eur(b.value_eur)}</span></div>`;
  $('brokers').innerHTML = s.brokers.filter((b) => b.value_eur >= 0.5).sort((a, b) => b.value_eur - a.value_eur).map((b) => line(b)).join('') || '<div class="empty">No positions yet.</div>';
}

// ---- When a price is from ----
const PRICE_SOURCES = { KRAKEN: 'Kraken', XETRA: 'Xetra', LS: 'Lang & Schwarz', BITPANDA: 'Bitpanda', TRADE: 'last trade', MANUAL: 'by hand', PLAN: 'schedule' };
function priceAge(r) {
  // Coins trade around the clock. Exchanges close for weekends and holidays, so other prices get a few days.
  const at = r.price_at ? new Date(r.price_at) : r.price_date ? new Date(r.price_date + 'T00:00') : null;
  if (!at) return { text: 'no date', old: true };
  const now = new Date(), year = at.getFullYear() === now.getFullYear() ? {} : { year: 'numeric' };
  const day = at.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', ...year });
  const clock = at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  const when = !r.price_at ? day : at.toDateString() === now.toDateString() ? clock : `${day}, ${clock}`;
  const limit = r.price_source === 'KRAKEN' ? 36e5 : 5 * 864e5;
  return { text: [when, PRICE_SOURCES[r.price_source]].filter(Boolean).join(' · '), old: r.asset_class !== 'FIXED ASSET' && now - at > limit };
}
const priceDigits = (v) => (Math.abs(v) >= 1 || !v ? 2 : 4);

// ---- One year in detail ----
async function loadReport(year) {
  if (view !== 'performance') return;
  const r = await api('/api/report/' + year);
  $('r-year').textContent = year;
  const cell = (label, v, cls = '') => `<div><div class="mut" style="font-size:12px">${label}</div><div class="v ${cls}">${v == null ? '–' : v}</div></div>`;
  const y = past.years?.find((x) => x.year === year), before = past.years?.find((x) => x.year === year - 1);
  $('r-summary').innerHTML = cell('Opening net worth', y ? eur(before?.end_value_eur ?? 0) : null) + cell('Net contributions', y ? eur(y.put_in_eur) : null) +
    cell('Gain or loss', y ? signed(y.gain_eur) : null, y?.gain_eur < 0 ? 'neg' : '') + cell(term('twr', 'Time-weighted return'), y?.time_weighted == null ? null : signedPct(y.time_weighted)) + cell(term('mwr', 'Money-weighted return'), y?.return == null ? null : signedPct(y.return)) + cell(term('income'), eur(r.income_eur)) + cell('Fees and loan interest', eur(-r.fees_eur)) + cell(year === new Date().getFullYear() ? 'Net worth now' : 'Closing net worth', y ? eur(y.end_value_eur) : null);
  const returns = past.monthly || {}, years = Object.keys(returns).sort().slice(-6);
  const color = (v) => { const a = Math.min(Math.abs(v) / 0.08, 1) * 0.42 + 0.08; return v >= 0 ? `background:rgba(31,111,92,${a});color:#0E3A2F` : `background:rgba(180,84,31,${a});color:#4A1D05`; };
  $('heatmap').innerHTML = years.length ? `<table class="hm"><thead><tr><th>Year</th>${'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ').map((m) => `<th>${m}</th>`).join('')}</tr></thead><tbody>` +
    years.map((y) => `<tr><th style="text-align:left">${y}</th>${returns[y].map((v) => (v == null ? '<td></td>' : `<td style="${color(v)}">${signedPct(v).slice(0, -1)}</td>`)).join('')}</tr>`).join('') + '</tbody></table>'
    : '<div class="empty">Nothing yet.</div>';
}

// Everything that depends on transactions, prices or notes. The table needs all of it, so it comes last.
async function reload() {
  const all = await api('/api/dashboard');
  ({ settings, past, plan } = all);
  await Promise.all([loadSummary(all.summary), loadTax(all.tax)]);
  await loadHoldings(all);
  renderHeadline();
  renderLevels();
  renderPast();
  await updatePlan();  // before the checks below it: their calculations run side by side and are slow
  await loadGrowth();
  await Promise.all([loadFutureChecks(), renderReport(), loadTaxReturn()]);
}
async function refresh() {
  await reload();
  await Promise.all([loadExpenses(), loadReport(+$('year-select').value)]);
}

// New prices arrive on the server by themselves; show them while the page is open.
const PRICE_REFRESH_MS = 60000;
function keepPricesFresh() {
  const update = () => document.hidden || reload().catch(() => {});  // prices show their time, so a miss is visible
  setInterval(update, PRICE_REFRESH_MS);
  document.addEventListener('visibilitychange', update);
}

(async function init() {
  showView();
  const y = new Date().getFullYear();
  $('year-select').innerHTML = [0, 1, 2, 3, 4, 5].map((n) => `<option>${y - n}</option>`).join('');
  $('year-select').addEventListener('change', (e) => loadReport(+e.target.value));
  loadMe();
  await reload();
  await Promise.all([loadExpenses(), loadReport(y)]);
  if (location.hash) document.querySelector(location.hash)?.scrollIntoView();
  keepPricesFresh();
})();
