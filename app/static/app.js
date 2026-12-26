const CLASS_COLORS = { STOCKS: '#2F6FD0', METALS: '#C9A227', CRYPTO: '#8E5BD0', 'FIXED ASSET': '#A7ABB3', CASH: '#7FD1B9' };

let settings = {}, state = {};

function lineChart(series, opts = {}) {
  // series: [{values:[...], color, dash}], shared x index
  const W = 800, H = opts.height || 220, n = Math.max(...series.map((s) => s.values.length));
  const all = series.flatMap((s) => s.values).filter((v) => v != null && isFinite(v) && v >= 0);
  const max = opts.max || Math.max(...all) * 1.08 || 1, min = opts.min ?? 0;
  const x = (i) => (n <= 1 ? 0 : (i / (n - 1)) * W);
  const yTicks = opts.money ? [0.25, 0.5, 0.75].map((f) => `<span style="position:absolute;left:0;top:${H * f - 17}px;font-size:12px;color:#5B6170">${eur(Math.round((max * (1 - f)) / 1000))}k</span>`).join('') : '';
  const y = (v) => H - 4 - ((Math.min(v, max) - min) / (max - min)) * (H - 10);
  const grid = [0.25, 0.5, 0.75].map((f) => `<line x1="0" x2="${W}" y1="${H * f}" y2="${H * f}" stroke="#E6E3DA"/>`).join('');
  const paths = series.map((s) => {
    const d = s.values.map((v, i) => (v == null ? '' : `${x(i).toFixed(1)},${y(v).toFixed(1)}`)).filter(Boolean).join(' L');
    const area = s.fill ? `<path d="M${d} L${W},${H} L0,${H} Z" fill="${s.fill}"/>` : '';
    return `${area}<path d="M${d}" fill="none" stroke="${s.color}" stroke-width="${s.width || 2}" ${s.dash ? 'stroke-dasharray="6 5"' : ''} vector-effect="non-scaling-stroke"/>`;
  }).join('');
  const marks = (opts.marks || []).map((m) => `<line x1="${x(m.i)}" x2="${x(m.i)}" y1="0" y2="${H}" stroke="${m.color}" ${m.dash ? 'stroke-dasharray="3 4"' : ''} vector-effect="non-scaling-stroke"/>`).join('');
  const labels = (opts.labels || []).map((l) => `<span style="position:absolute;left:${(x(l.i) / W) * 100}%;transform:translateX(${l.i === 0 ? '0' : l.i >= n - 1 ? '-100%' : '-50%'});white-space:nowrap;${l.style || ''}">${esc(l.text)}</span>`).join('');
  return `<div style="position:relative">${yTicks}<svg class="chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="height:${H}px" role="img" aria-label="${esc(opts.label || 'chart')}">${grid}${paths}${marks}</svg></div>
    <div style="position:relative;height:20px;font-size:12px;color:#5B6170;margin-top:6px">${labels}</div>`;
}

async function loadSummary() {
  const s = await api('/api/summary');
  state.summary = s;
  renderCash(s);
  const total = Object.values(s.by_class).reduce((a, b) => a + b, 0) || 1;
  const cls = Object.entries(s.by_class).sort((a, b) => b[1] - a[1]);
  $('alloc').innerHTML = cls.length ? `<div class="stack">${cls.map(([c, v]) => `<div style="width:${(v / total) * 100}%;background:${CLASS_COLORS[c] || '#999'}"></div>`).join('')}</div>
    <div class="legend">${cls.map(([c, v]) => `<div><span><span class="sw" style="background:${CLASS_COLORS[c] || '#999'}"></span>${esc(c.toLowerCase())}</span><span>${eur(v / 1000, 1)}k · ${pct(v / total, 0)}</span></div>`).join('')}</div>` : '<div class="empty">No holdings yet.</div>';
  const line = (b, sub) => `<div class="kv"><span>${esc(b.name)}${sub ? `<div class="mut" style="font-size:12px">${sub}</div>` : ''}</span><span>${eur(b.value_eur)}</span></div>`;
  $('brokers').innerHTML = s.brokers.filter((b) => b.value_eur >= 0.5).sort((a, b) => b.value_eur - a.value_eur).map((b) => line(b)).join('') || '<div class="empty">No holdings yet.</div>';
  $('account-list').innerHTML = s.brokers.map((b) => line(b, `${esc(b.source.toUpperCase())} · ${b.last_import ? 'new data on ' + isoDay(b.last_import) : 'no import yet'}`)).join('') || '<div class="empty">Import a file to add a broker.</div>';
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

// ---- Freedom calculator ----
const PRESETS = [
  { id: 'base', label: 'Base', set: {} },
  { id: 'cons', label: 'Conservative 6%', set: { ret: 6 } },
  { id: 'save', label: 'Save €500/mo', set: { sav: 500 } },
  { id: 'crash', label: 'Crash −30%', set: { shock: 0.3 } },
];
let calc = {}, preset = 'base', timer;

function baseCalc() {
  return { ret: state.summary.expected_return * 100, inf: +settings.inflation * 100, sav: +settings.monthly_savings, spd: spending(), shock: 0 };
}
// The expected return of an asset was changed
function restartCalc() {
  if (preset !== 'custom') calc = { ...baseCalc(), ...PRESETS.find((p) => p.id === preset).set };
  return runCalc();
}
function renderCalcControls() {
  $('presets').innerHTML = PRESETS.map((p) => `<button type="button" class="${p.id === preset ? 'on' : ''}" data-p="${p.id}">${esc(p.label)}</button>`).join('');
  [['ret', 'c-ret'], ['inf', 'c-inf'], ['sav', 'c-sav'], ['spd', 'c-spd']].forEach(([k, id]) => ($(id).value = calc[k]));
  $('v-ret').textContent = calc.ret.toFixed(1) + '%';
  $('v-inf').textContent = calc.inf.toFixed(2) + '%';
  $('v-sav').textContent = eur(calc.sav) + '/mo';
  $('v-spd').textContent = eur(calc.spd) + '/mo';
  const own = Math.abs(state.summary.expected_return - settings.expected_return) > 1e-9;
  $('calc-note').textContent = `${own ? `Your assets are expected to return ${pct(state.summary.expected_return)} · ` : ''}Yield taxed at ${pct(+settings.tax_on_yield)} · pension ${eur(+settings.pension_monthly_net)} net/mo from ${settings.pension_start_year}` + (calc.shock ? ` · start value −${calc.shock * 100}%` : '') + (plan.left_out_eur ? ` · ${eur(plan.left_out_eur)} of things you own left out` : '');
}
async function runCalc() {
  renderCalcControls();
  const q = new URLSearchParams({ expected_return: calc.ret / 100, inflation: calc.inf / 100, monthly_savings: calc.sav, monthly_spend: calc.spd, shock: calc.shock });
  const r = await api('/api/freedom?' + q);
  const real = r.rows.map((x, t) => (1 + r.scenario.inflation) ** t), today = (key) => r.rows.map((x, t) => (x[key] == null ? null : x[key] / real[t]));
  $('f-figures').innerHTML = figure('Free in', r.freedom_year || `not by ${r.rows.at(-1).year}`, r.freedom_year ? `in ${r.years_to_freedom} years, age ${r.freedom_age}` : 'in this scenario', 'pos') + figure('Covered today', pct(r.freedom_level_today, 0), 'of your living costs')
    + figure('Missing a month', r.monthly_gap_today > 0 ? eur(r.monthly_gap_today) : 'nothing', 'after tax') + figure('Needed today', eur(r.capital_needed_today), `you have ${eur(r.rows[0].assets)}`);
  const need = today('capital_needed'), max = Math.max(...need) * 1.6, pIdx = r.rows.findIndex((x) => x.year >= +settings.pension_start_year);
  const marks = [], labels = [{ i: 0, text: String(r.rows[0].year) }, { i: r.rows.length - 1, text: String(r.rows.at(-1).year) }];
  if (r.years_to_freedom != null) { marks.push({ i: r.years_to_freedom, color: '#15171C' }); if (r.years_to_freedom > 1) labels.push({ i: r.years_to_freedom, text: `free in ${r.freedom_year}`, style: 'color:#15171C;font-weight:600' }); }
  if (settings.pension_start_year && pIdx > 0) { marks.push({ i: pIdx, color: '#8A8F99', dash: true }); labels.push({ i: pIdx, text: 'pension', style: 'top:14px' }); }
  $('f-chart').innerHTML = `<div class="a-key"><span><i></i>Your money</span><span><i class="dash"></i>What you need</span></div>` +
    lineChart([{ values: need, color: '#6E747F', dash: true }, { values: today('assets').map((v) => (v > max ? null : v)), color: '#1F6F5C', width: 3 }], { max, money: true, height: 260, marks, labels, label: 'Your money against the money you need, year by year' });
}
function initCalc() {
  calc = baseCalc();
  $('presets').addEventListener('click', (e) => {
    const p = PRESETS.find((x) => x.id === e.target.dataset.p); if (!p) return;
    preset = p.id; calc = { ...baseCalc(), ...p.set }; runCalc();
  });
  [['ret', 'c-ret'], ['inf', 'c-inf'], ['sav', 'c-sav'], ['spd', 'c-spd']].forEach(([k, id]) => $(id).addEventListener('input', (e) => {
    calc[k] = +e.target.value; preset = 'custom'; renderCalcControls(); clearTimeout(timer); timer = setTimeout(runCalc, 120);
  }));
  return runCalc();
}

// ---- Report ----
// Month end to month end, with the money put in during the month taken out of the gain, but counted as if it had been there from the start. { year: [12 values in percent] }
function monthlyReturns(points) {
  const out = {};
  points.slice(1).forEach(([day, value, put], i) => {
    const [, v0, p0] = points[i], [y, m] = day.split('-').map(Number);
    const paidIn = put - p0, atWork = v0 + Math.max(paidIn, 0);
    if (v0 > 0) (out[y] ??= Array(12).fill(null))[m - 1] = ((value - v0 - paidIn) / atWork) * 100;
  });
  return out;
}
async function loadReport(year) {
  const r = await api('/api/report/' + year);
  $('r-year').textContent = year;
  const cell = (label, v, cls = '') => `<div><div class="mut" style="font-size:12px">${label}</div><div class="v ${cls}">${v == null ? '–' : v}</div></div>`;
  const y = past.years?.find((x) => x.year === year), before = past.years?.find((x) => x.year === year - 1);
  $('r-summary').innerHTML = cell('Start of year', y ? eur(before?.end_value_eur ?? 0) : null) + cell('Money put in', y ? eur(y.put_in_eur) : null) +
    cell('Gain', y ? signed(y.gain_eur) : null, y?.gain_eur < 0 ? 'neg' : '') + cell('Return on your money', y?.return == null ? null : signedPct(y.return)) + cell('of that dividends and interest', eur(r.income_eur)) + cell('Fees and loan interest', eur(-r.fees_eur)) + cell(year === new Date().getFullYear() ? 'Now' : 'End of year', y ? eur(y.end_value_eur) : null);
  const returns = monthlyReturns(past.points || []), years = Object.keys(returns).sort().slice(-6);
  const color = (v) => { const a = Math.min(Math.abs(v) / 8, 1) * 0.42 + 0.08; return v >= 0 ? `background:rgba(31,111,92,${a});color:#0E3A2F` : `background:rgba(180,84,31,${a});color:#4A1D05`; };
  $('heatmap').innerHTML = years.length ? `<table class="hm"><thead><tr><th>Year</th>${'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ').map((m) => `<th>${m}</th>`).join('')}</tr></thead><tbody>` +
    years.map((y) => `<tr><th style="text-align:left">${y}</th>${returns[y].map((v) => (v == null ? '<td></td>' : `<td style="${color(v)}">${v > 0 ? '+' : ''}${v.toFixed(1)}</td>`)).join('')}</tr>`).join('') + '</tbody></table>'
    : '<div class="empty">Nothing yet.</div>';
  const t = r.tax;
  $('tax-lines').innerHTML = [['Realised gains', t.realized_gains_eur], ['Realised losses', t.realized_losses_eur], ['Dividends & interest', t.dividends_eur], ['Foreign withholding credit', t.foreign_withholding_eur], ['KESt withheld by brokers', t.kest_withheld_eur]]
    .map(([l, v]) => `<div class="kv"><span>${l}</span><span>${eur(v)}</span></div>`).join('') +
    `<div class="kv" style="font-weight:600;border:0"><span>Left to declare</span><span>${eur(t.to_declare_eur)}</span></div><div class="mut" style="font-size:12px">Estimated KESt due: ${eur(t.estimated_kest_due_eur)}</div>` +
    (t.estimated_split_sales ? `<div class="mut" style="font-size:12px;margin-top:8px"><span class="chip warn">Estimate</span> For ${t.estimated_split_sales} Flatex sale${t.estimated_split_sales > 1 ? 's' : ''}, Flatex reports the order fee and KESt as one amount. The split between them is estimated.</div>` : '');
}

async function loadExpenses() {
  const rows = await api('/api/expenses');
  const inf = +settings.inflation, y0 = new Date().getFullYear();
  const yrs = [0, 4, 11];
  const total = rows.reduce((a, r) => a + r.monthly_share_eur, 0);
  $('expenses-table').innerHTML = rows.length ? `<table class="t"><thead><tr><th style="width:34%">Position, your share</th><th style="width:18%">Stage</th>${yrs.map((n) => `<th class="r" style="width:16%">${n ? y0 + n : 'Today'}</th>`).join('')}</tr></thead><tbody>` +
    rows.map((r) => `<tr><th scope="row" style="font-weight:500">${esc(r.position)}<div class="mut" style="font-size:12px;font-weight:400">${esc(r.category)}</div></th><td class="mut">${esc(r.stage)}</td>${yrs.map((n) => `<td class="r">${eur(r.monthly_share_eur * (1 + inf) ** n)}</td>`).join('')}</tr>`).join('') +
    `</tbody><tfoot><tr><th style="border-top:1px solid #15171C">Monthly total</th><td style="border-top:1px solid #15171C"></td>${yrs.map((n) => `<td class="r" style="border-top:1px solid #15171C;font-weight:600">${eur(total * (1 + inf) ** n)}</td>`).join('')}</tr></tfoot></table>`
    : '<div class="empty">No expenses yet. Add them via the API (POST /api/expenses) for now.</div>';
}

$('import-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const f = $('import-file').files[0]; if (!f) return;
  const fd = new FormData(); fd.append('file', f);
  $('import-result').textContent = 'Importing…';
  try {
    const r = await api('/api/import?broker=' + encodeURIComponent($('import-broker').value || 'Manual'), { method: 'POST', body: fd, timeout: 120000 });
    $('import-result').innerHTML = `<span class="chip">${esc(r.format)}</span> ${r.added} new, ${r.duplicates} already imported${esc(skippedText(r))}${importNotes(r).map((n) => `<div class="mut" style="margin-top:6px">${esc(n)}.</div>`).join('')}`;
    await refresh();
  } catch (err) { $('import-result').innerHTML = `<span class="chip warn">Failed</span> ${esc(err.message)}`; }
});

async function loadImportBrokers() {
  const list = await api('/api/brokers');
  const keep = $('import-broker').value;
  $('import-broker').innerHTML = (list.some((b) => b.name === 'Manual') ? '' : '<option>Manual</option>') +
    list.map((b) => `<option${b.name === keep ? ' selected' : ''}>${esc(b.name)}</option>`).join('');
}

async function loadBitpanda() {
  showBitpanda(await api('/api/bitpanda'));
}
function showBitpanda(b) {
  $('bp-sync').disabled = !b.configured;
  $('bp-status').innerHTML = !b.configured ? 'Not connected. <a href="/settings#integrations" style="text-decoration:underline">Add integration</a>'
    : (b.last_sync ? 'Last sync ' + esc(new Date(b.last_sync).toLocaleString('en-GB')) + ' · syncs every few hours' : 'Not synced yet') +
      ' · <a href="/settings#integrations" style="text-decoration:underline">manage</a>';
}

$('bp-sync').addEventListener('click', async () => {
  $('bp-sync').disabled = true;
  $('bp-result').textContent = 'Syncing…';
  try {
    const r = await api('/api/bitpanda/sync', { method: 'POST', timeout: 180000 });
    const off = r.mismatches.length ? ` · <span class="chip warn">${r.mismatches.length} balance mismatch${r.mismatches.length > 1 ? 'es' : ''}</span> ${r.mismatches.map((m) => esc(m.symbol)).join(', ')}` : '';
    $('bp-result').innerHTML = `<span class="chip">bitpanda</span> ${r.added} new, ${r.duplicates} known, ${r.prices_updated} prices${off}`;
    await refresh();
  } catch (err) { $('bp-result').innerHTML = `<span class="chip warn">Failed</span> ${esc(err.message)}`; }
  await loadBitpanda();
});

// Everything that depends on transactions, prices or notes. The table needs all of it, so it comes last.
async function reload() {
  await Promise.all([loadSummary(), loadTax(), loadPast()]);
  await Promise.all([loadPlan(), loadHoldings()]);
  renderHeadline();
  renderLevels();
  renderPast();
  await loadFutureChecks();
  if (calc.ret != null) await restartCalc();
}
async function refresh() {
  await reload();
  await Promise.all([loadExpenses(), loadReport(+$('year-select').value), loadImportBrokers()]);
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
  settings = await api('/api/settings');
  await reload();
  await Promise.all([loadExpenses(), initCalc(), loadReport(y), loadBitpanda(), loadImportBrokers()]);
  if (location.hash) document.querySelector(location.hash)?.scrollIntoView();
  keepPricesFresh();
})();
