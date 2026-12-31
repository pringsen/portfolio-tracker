// Positions, one row per asset wherever it is held, with its performance. An opened row has tabs: performance, price and settings.
const PERF_PERIODS = [['1m', '1M'], ['3m', '3M'], ['ytd', 'YTD'], ['1y', '1Y'], ['all', 'Since inception']];
const ASSET_TABS = [['performance', 'Performance'], ['price', 'Price'], ['settings', 'Settings']];
const CLASS_NAMES = { STOCKS: 'Equities', METALS: 'Precious metals', CRYPTO: 'Crypto-assets', CASH: 'Cash and cash equivalents', 'FIXED ASSET': 'Real assets' };
const SMALL_EUR = 50;  // positions below this share one row
let openAsset = null, member = null, assetTab = 'performance', perfPeriod = 'ytd', perfUnit = 'levels', showSmall = false, perfLine = null, assetSettings = null;

const openRow = () => state.assets.find((a) => a.symbol === openAsset);
const members = (a) => [...new Map(a.places.map((p) => [p.symbol, p.name])).entries()].sort((x, y) => (y[0] === a.symbol) - (x[0] === a.symbol));
const openMember = () => openAsset && member;  // the one whose price and settings are shown; a row can hold several assets
const signed = (v) => (Math.abs(v) < 0.5 ? '' : v < 0 ? '−' : '+') + eur(Math.abs(v));
const signedPct = (v) => (v < 0 ? '−' : '+') + (Math.abs(v) * 100).toFixed(1) + '%';
const tone = (v) => (v < 0 ? 'neg' : 'pos');
const pills = (list, on, attr) => list.map(([v, text]) => `<button type="button" class="pill${v === on ? ' on' : ''}" aria-pressed="${v === on}" data-${attr}="${esc(v)}">${esc(text)}</button>`).join('');

async function loadHoldings(ready) {
  const { performance: p, things: entered } = ready ?? await api('/api/dashboard');
  state.performance = p;
  state.assets = p.assets.filter((a) => !a.thing);
  state.things = entered.map((t) => {  // see things.js. Coins that were all sold are not among the assets, but can still be corrected
    const none = { value_eur: 0, weight: 0, places: [], periods: { all: { gain_eur: past.assets.find((a) => a.symbol === t.symbol)?.gain_eur ?? 0 } } };
    return { ...(p.assets.find((a) => a.symbol === t.symbol) || none), ...t };
  }).sort((a, b) => b.value_eur - a.value_eur);
  renderThings();
  loadThingLine().catch(() => {});
  state.holdings = state.assets.flatMap((a) => a.places);
  if (openAsset && assetTab === 'settings' && $('asset-form')) return;  // would throw away what is being typed
  if (openAsset && !openRow()) openAsset = null;
  renderHoldings();
  await loadTab();
}

// ---- Table ----
function perfCell(r, bold) {
  if (!r) return '<td class="r mut" title="No price from the start of this period">–</td>';
  const v = perfUnit === '€' ? r.gain_eur : r.return_pa ?? r.return;
  if (v == null) return '<td class="r mut">–</td>';
  const title = r.unlinked ? ' title="Not reliable: there are unreconciled crypto transfers"' : '';
  return `<td class="r ${tone(v)}"${bold ? ' style="font-weight:600"' : ''}${title}>${perfUnit === '€' ? signed(v) : signedPct(v) + (r.return_pa != null ? ' p.a.' : '')}${r.unlinked ? '*' : ''}</td>`;
}

const taxOf = (a) => a.places.map((p) => tax.positions.find((t) => t.symbol === p.symbol && t.broker === p.broker)).filter(Boolean);
const cell = (label, html, cls = '') => `<td class="r ${cls}" data-l="${label}">${html}</td>`;
const blank = '<td class="r"></td>', total = (list, f) => list.reduce((x, a) => x + f(a), 0);
const gainOf = (a) => past.assets.find((p) => p.symbol === a.symbol)?.gain_eur ?? 0;
const costOf = (a) => total(a.places, (p) => p.cost_eur), unrealisedOf = (a) => total(a.places, (p) => p.unrealized_eur);
const deferredOf = (a) => Math.max(total(taxOf(a), (p) => p.taxable_gain_eur), 0) * tax.rate;
const nameCell = (name, sub) => `<th scope="row" style="font-weight:500">${name}<div class="mut" style="font-size:12px;font-weight:400">${sub}</div></th>`;
const valueCells = (value, cost, unrealised, deferred, gain, mark = '') => cell('Market value', eur(value)) + cell('Weight', pct(value / totalAssets())) + cell('Cost basis', eur(cost)) + cell('Unrealised gain / loss', signed(unrealised), tone(unrealised)) + cell('Deferred tax', deferred) + cell('Total gain / loss', signed(gain) + mark, tone(gain));
function levelRow(a) {
  const open = a.symbol === openAsset, t = taxOf(a), free = total(t, (p) => p.tax_free_gain_eur), assumed = t.some((p) => p.lots.some((l) => l.source === 'assumed'));
  const where = a.places.map((p) => (p.symbol === a.symbol ? p.broker : p.name)).join(', ');
  const deferred = eur(deferredOf(a)) + (assumed ? '†' : '') + (Math.abs(free) >= 0.5 ? `<div class="mut" style="font-size:12px">${signed(free)} tax-exempt</div>` : '');
  return `<tr class="hold${open ? ' open' : ''}" data-symbol="${esc(a.symbol)}">${nameCell(`<button type="button" class="h-name" aria-expanded="${open}">${esc(a.name)}</button>`, `${CLASS_NAMES[a.asset_class] || esc(a.asset_class)} · ${esc(where)}`)}`
    + valueCells(a.value_eur, costOf(a), unrealisedOf(a), deferred, gainOf(a), a.periods.all?.unlinked ? '*' : '') + `</tr>${open ? detailRow.replace('9', '7') : ''}`;
}
function levelTable(rows, small) {
  const s = state.summary, all = state.assets, sold = past.assets.filter((p) => ![...all, ...state.things].some((a) => a.symbol === p.symbol)), soldGain = total(sold, (p) => p.gain_eur), costs = total(Object.values(past.accounts), (v) => v);
  const extra = (name, sub, value, gain) => `<tr>${nameCell(name, sub)}${value == null ? blank : cell('Market value', eur(value), value < 0 ? 'neg' : '')}${value > 0 ? cell('Weight', pct(value / totalAssets())) : blank}${blank}${blank}${blank}${gain == null ? blank : cell('Total gain / loss', signed(gain), tone(gain))}</tr>`;
  const fold = small.length ? `<tr class="hold" data-small>${nameCell(`<button type="button" class="h-name" aria-expanded="${showSmall}">${small.length} small positions</button>`, `under ${eur(SMALL_EUR)} each`)}${valueCells(total(small, (a) => a.value_eur), total(small, costOf), total(small, unrealisedOf), eur(total(small, deferredOf)), total(small, gainOf))}</tr>${showSmall ? small.map(levelRow).join('') : ''}` : '';
  const names = [...sold].sort((a, b) => Math.abs(b.gain_eur) - Math.abs(a.gain_eur)).slice(0, 2).map((p) => `${esc(p.name)} ${signed(p.gain_eur)}`).join(', ');
  const worth = s.net_worth_eur - total(state.things, (t) => t.value_eur), gain = past.gain_eur - total(state.things, gainOf), unrealised = total(all, unrealisedOf);
  return `<table class="t levels-t"><thead><tr><th>Position</th><th class="r">${term('market')}</th><th class="r">${term('weight', 'Weight')}</th><th class="r">${term('cost')}</th><th class="r">${term('unrealised', 'Unrealised gain / loss')}</th><th class="r">${term('deferred', 'Deferred tax')}</th><th class="r">${term('gain', 'Total gain / loss')}</th></tr></thead><tbody>${rows.map(levelRow).join('')}${fold}`
    + s.cash_accounts.filter((c) => Math.abs(c.balance_eur) >= 0.5).map((c) => extra(c.balance_eur < 0 ? 'Lombard loan' : 'Cash', esc(c.broker) + (c.balance_eur < 0 ? ', liability' : ''), c.balance_eur)).join('')
    + (sold.length ? extra('Closed positions', names + (sold.length > 2 ? ` and ${sold.length - 2} more` : ''), null, soldGain) : '') + (Math.abs(costs) >= 0.5 ? extra('Account income and costs', 'interest, fees and tax not tied to a position', null, costs) : '')
    + `</tbody><tfoot><tr><th scope="row">Total${s.loans_eur ? ', net of loans' : ''}</th>${cell('Market value', eur(worth))}${blank}${cell('Cost basis', eur(total(all, costOf)))}${cell('Unrealised gain / loss', signed(unrealised), tone(unrealised))}${cell('Deferred tax', eur(Math.max(tax.if_sold.tax_eur, 0)))}${cell('Total gain / loss', signed(gain), tone(gain))}</tr></tfoot></table>`;
}

function assetRow(a) {
  const open = a.symbol === openAsset, lead = a.places.find((p) => p.symbol === a.symbol) || a.places[0], age = priceAge(lead);
  const where = a.places.map((p) => (p.symbol === a.symbol ? p.broker : p.name)).join(', ');
  return `<tr class="hold${open ? ' open' : ''}" data-symbol="${esc(a.symbol)}"><th scope="row" style="font-weight:500"><button type="button" class="h-name" aria-expanded="${open}">${esc(a.name)}</button><div class="mut" style="font-size:12px;font-weight:400">${esc(where)}</div></th>
    <td class="r">${eur(a.value_eur)}</td><td class="r">${pct(a.value_eur / totalAssets())}</td><td class="r">${eur(lead.price_eur, priceDigits(lead.price_eur))}<div class="${age.old ? 'neg' : 'mut'}" style="font-size:12px"${age.old ? ' title="This price is old"' : ''}>${esc(age.text)}</div></td>
    ${PERF_PERIODS.map(([p]) => perfCell(a.periods[p])).join('')}</tr>${open ? detailRow : ''}`;
}
const detailRow = '<tr class="hist"><td colspan="9"><div id="asset-detail"></div></td></tr>';


function renderHoldings() {
  const { assets, performance: perf } = state, whole = assets.reduce((s, a) => s + a.value_eur, 0);
  $('perf-unit').innerHTML = pills([['levels', 'Valuation'], ['%', 'Return, %'], ['€', 'Gain or loss, €']], perfUnit, 'unit');
  $('holdings-sub').textContent = perfUnit === 'levels' ? 'Tap a position for its performance, price history and settings' : 'What each position did in a period';
  if (!assets.length) {
    $('holdings-table').innerHTML = '<div class="empty">No positions yet. <a href="/accounts" style="text-decoration:underline">Import a broker file</a>.</div>';
    $('holdings-note').textContent = '';
    return;
  }
  const small = assets.filter((a) => a.value_eur < SMALL_EUR), fold = small.length > 1 && small.length < assets.length;
  const rows = fold ? assets.filter((a) => a.value_eur >= SMALL_EUR) : assets;
  const sum = small.reduce((s, a) => s + a.value_eur, 0);
  if (perfUnit === 'levels') {
    $('holdings-table').innerHTML = levelTable(rows, fold ? small : []);
    const anyUnsure = assets.some((a) => a.periods.all?.unlinked), anyAssumed = tax.positions.some((p) => p.value_eur >= SMALL_EUR && p.lots.some((l) => l.source === 'assumed'));
    $('holdings-note').innerHTML = 'Deferred tax is for each position alone. The total can be lower, because losses are offset against gains of the same year.'
      + (anyUnsure ? ' * See <a href="/performance#coin-open" style="text-decoration:underline">unreconciled crypto transfers</a>.' : '') + (anyAssumed ? ' † Some coins of unknown origin have a tax basis of €0.' : '');
    if (openAsset) renderDetail();
    return;
  }
  const foldRow = fold ? `<tr class="hold" data-small><th scope="row" style="font-weight:500"><button type="button" class="h-name" aria-expanded="${showSmall}">${small.length} small positions</button><div class="mut" style="font-size:12px;font-weight:400">under ${eur(SMALL_EUR)} each</div></th><td class="r">${eur(sum)}</td><td class="r">${pct(sum / totalAssets())}</td><td colspan="6"></td></tr>${showSmall ? small.map(assetRow).join('') : ''}` : '';
  $('holdings-table').innerHTML = `<table class="t perf"><thead><tr><th>Position</th><th class="r">${term('market')}</th><th class="r">${term('weight', 'Weight')}</th><th class="r">Price</th>${PERF_PERIODS.map(([, t]) => `<th class="r">${t}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(assetRow).join('')}${foldRow}</tbody>
    <tfoot><tr><th scope="row">Total</th><td class="r">${eur(whole)}</td><td></td><td></td>${PERF_PERIODS.map(([p]) => perfCell(perf.total[p], true)).join('')}</tr></tfoot></table>`;
  const without = [...new Set(PERF_PERIODS.flatMap(([p]) => perf.missing[p]))];
  $('holdings-note').textContent = `${perfUnit === '€' ? 'Gains' : 'Returns'} take your purchases, sales and distributions into account, before tax.${perfUnit === '%' ? ' Money-weighted, and annualised (p.a.) for positions held for more than a year.' : ''} The total is for current positions, without those you closed`
    + (without.length ? `, and without ${without.length > 3 ? without.length + ' assets' : without.join(', ')} where a price from the start of the period is missing.` : '.')
    + (assets.some((a) => PERF_PERIODS.some(([p]) => a.periods[p]?.unlinked)) ? ' * Not reliable, open the asset to see why.' : '');
  if (openAsset) renderDetail();
}

// ---- Opened asset ----
function renderDetail() {
  const el = $('asset-detail');
  if (!el) return;
  const list = members(openRow());
  const which = assetTab !== 'performance' && list.length > 1 ? `<div class="ranges" role="group" aria-label="Asset">${pills(list, member, 'member')}</div>` : '';
  el.innerHTML = `<div class="a-head"><div class="ranges" role="group" aria-label="View">${pills(ASSET_TABS, assetTab, 'tab')}</div>${which}</div><div id="asset-body"></div>`;
  if (assetTab === 'performance') renderPerformance();
  if (assetTab === 'price') {
    $('asset-body').innerHTML = `<div class="a-head"><div class="ranges" id="price-ranges" role="group" aria-label="Time range of the price history"></div><a class="btn ghost small" style="align-self:center" href="/charts?symbol=${encodeURIComponent(openMember())}">Open in charts</a></div><div id="price-detail"></div>`;
    renderPriceDetail();
  }
  if (assetTab === 'settings') renderSettings();
}

async function loadTab() {
  if (!openAsset) return;
  if (assetTab === 'performance') return loadPerfLine();
  if (assetTab === 'price') return loadPriceDetail(member);
  return loadSettings();
}

async function loadPerfLine() {
  const symbol = openAsset, period = perfPeriod;
  const d = await api(`/api/performance/${encodeURIComponent(symbol)}?period=${period}`);
  if (openAsset !== symbol || perfPeriod !== period || assetTab !== 'performance') return;
  perfLine = { symbol, period, points: d.points.map(([day, value, put]) => ({ t: dayMs(day), value, put })) };
  renderPerfChart();
}

function renderPerformance() {
  const a = openRow(), r = a.periods[perfPeriod], label = PERF_PERIODS.find(([p]) => p === perfPeriod)[1];
  const kv = (name, value, cls = '') => `<div class="kv"><span>${name}</span><span class="${cls}">${value}</span></div>`;
  const minus = (v) => (Math.abs(v) < 0.5 ? eur(0) : signed(-v));  // what lowers the gain
  const figures = r ? `<div class="mut" style="font-size:13px">Total gain or loss ${label === 'Since inception' ? 'since inception' : label}</div><div class="h a-gain ${tone(r.gain_eur)}">${signed(r.gain_eur)}</div>
      ${r.return == null ? '' : kv(term('mwr', r.return_pa == null ? 'Money-weighted return' : 'Money-weighted return p.a.'), signedPct(r.return_pa ?? r.return), tone(r.return))}
      ${r.price_change == null ? '' : kv(a.places.some((p) => p.symbol !== a.symbol) ? `Price return of ${esc(a.name)}` : 'Price return', signedPct(r.price_change), tone(r.price_change))}
      <h3>Composition of the result</h3>
      ${kv('Closing market value', eur(r.end_value_eur))}${kv('Opening market value', minus(r.start_value_eur))}${kv(r.net_purchases_eur < 0 ? 'Net sale proceeds' : 'Net purchases', minus(r.net_purchases_eur))}
      ${r.distributions_eur ? kv('Distributions', signed(r.distributions_eur)) : ''}<div class="kv a-sum"><span>Total gain or loss</span><span class="${tone(r.gain_eur)}">${signed(r.gain_eur)}</span></div>`
    : '<div class="empty">The app has no price from the start of this period. Import older prices, or choose a shorter period.</div>';
  $('asset-body').innerHTML = `<div class="a-head"><div class="ranges" role="group" aria-label="Period">${pills(PERF_PERIODS, perfPeriod, 'period')}</div></div>
    <div class="a-two"><div><div class="a-key"><span><i></i>Market value</span><span><i class="dash"></i>Opening value plus net purchases</span></div><div id="perf-chart"></div>
      ${r?.unlinked ? '<div class="note err" style="margin-top:14px">Not reliable: this period has unreconciled crypto transfers. They count as withdrawals or contributions at the market price of that day. If they are the same coins, the gain is wrong.</div>' : ''}
      <h3>Custody</h3>${a.places.map((p) => `<div class="kv"><span>${esc(p.symbol === a.symbol ? p.broker : `${p.name}, ${p.broker}`)}<div class="mut" style="font-size:12px">${p.quantity.toLocaleString('en-US', { maximumFractionDigits: 6 })} · cost basis ${eur(p.cost_eur)}</div></span><span style="text-align:right">${eur(p.value_eur)}<div class="${tone(p.unrealized_eur)}" style="font-size:12px">${signed(p.unrealized_eur)} unrealised</div></span></div>`).join('')}</div>
      <div>${figures}</div></div>`;
  renderPerfChart();
}

function renderPerfChart() {
  const el = $('perf-chart');
  if (!el) return;
  if (!perfLine || perfLine.symbol !== openAsset || perfLine.period !== perfPeriod) { el.innerHTML = '<div class="empty">Loading…</div>'; return; }
  valueChart(el, perfLine.points);
}

// Value against net contributed capital; pts: [{ t, value, put }]
// `ahead` continues it into the future, dotted; without `putIn` only the value is drawn
function valueChart(el, pts, { color = '#1F6F5C', ahead = [], putIn = true } = {}) {
  if (pts.length < 2) { el.innerHTML = '<div class="empty">Not enough prices in this period yet.</div>'; return; }
  const x0 = pts[0].t, now = pts.at(-1), planned = ahead.filter((p) => p.t > now.t), every = [...pts, ...planned], x1 = every.at(-1).t, all = every.flatMap((p) => (putIn ? [p.value, p.put] : [p.value]));
  const lo = Math.min(0, ...all), hi = (Math.max(...all) || 1) * 1.06;
  const X = (t) => ((t - x0) / (x1 - x0)) * 100, Y = (v) => 100 - ((v - lo) / (hi - lo)) * 100;
  const path = (key) => pricePath(pts.map((p) => [p.t, p[key]]), x0, x1, lo, hi), ticks = niceTicks(lo, hi, 4);
  const labels = [0, 0.25, 0.5, 0.75, 1].map((f) => ({ f, text: dayText(x0 + f * (x1 - x0), rangeFormat(x0, x1)) })).filter((l, i, list) => !i || l.text !== list[i - 1].text);
  el.innerHTML = `<div class="pc"><div class="pc-plot">${ticks.map((t) => `<i style="top:${Y(t)}%"></i>`).join('')}
    <svg viewBox="0 0 1000 100" preserveAspectRatio="none" role="img" aria-label="Value ${eur(pts[0].value)} on ${dayText(x0)}, ${eur(now.value)} on ${dayText(now.t)}">${putIn ? `<path d="${path('put')}" fill="none" stroke="#6E747F" stroke-width="2" stroke-dasharray="6 5" vector-effect="non-scaling-stroke"/>` : ''}${planned.length ? `<path d="${pricePath([now, ...planned].map((p) => [p.t, p.value]), x0, x1, lo, hi)}" fill="none" stroke="${color}" stroke-width="2.5" stroke-dasharray="2 5" vector-effect="non-scaling-stroke"/>` : ''}<path d="${path('value')}" fill="none" stroke="${color}" stroke-width="2.5" stroke-linejoin="round" vector-effect="non-scaling-stroke"/></svg>${planned.length ? `<div class="pc-dot" style="left:${X(now.t)}%;top:${Y(now.value)}%;background:${color}"></div>` : ''}
    <div class="pc-hover" hidden><div class="pc-line"></div><div class="pc-tip"></div></div></div>
    <div class="pc-y">${ticks.map((t) => `<span style="top:${Y(t)}%">${eur(t)}</span>`).join('')}</div></div>
    <div class="pc-x">${labels.map((l) => `<span style="left:${l.f * 100}%;transform:translateX(${-l.f * 100}%)">${l.text}</span>`).join('')}</div>`;
  const plot = el.querySelector('.pc-plot'), hover = el.querySelector('.pc-hover');
  plot.addEventListener('pointermove', (e) => {
    const box = plot.getBoundingClientRect(), t = x0 + ((e.clientX - box.left) / box.width) * (x1 - x0);
    const p = every.reduce((best, q) => (Math.abs(q.t - t) < Math.abs(best.t - t) ? q : best)), left = X(p.t);
    hover.hidden = false;
    hover.children[0].style.left = left + '%';
    hover.children[1].style.cssText = left > 55 ? `right:calc(${100 - left}% + 10px)` : `left:calc(${left}% + 10px)`;
    hover.children[1].innerHTML = `<b>${eur(p.value)}</b>${putIn ? `${signed(p.value - p.put)} gain or loss<br>` : ''}${dayText(p.t)}${p.t > now.t ? ', planned' : ''}`;
  });
  plot.addEventListener('pointerleave', () => { hover.hidden = true; });
}

// ---- Settings of an asset ----
async function loadSettings() {
  const symbol = member;
  const s = await api(`/api/assets/${encodeURIComponent(symbol)}/settings`);
  if (openMember() !== symbol || assetTab !== 'settings') return;
  assetSettings = s;
  renderSettings();
}

function renderSettings() {
  const s = assetSettings, el = $('asset-body');
  if (!el) return;
  if (!s || s.symbol !== member) { el.innerHTML = '<div class="empty">Loading…</div>'; return; }
  const feed = s.price_feed ? FEED_NAMES[s.price_feed] + (s.backup_feed ? `, backup ${FEED_NAMES[s.backup_feed]}` : '')
    : 'Not chosen, the latest price counts' + (PRICE_SOURCES[s.price_source] ? ` (now: ${PRICE_SOURCES[s.price_source]})` : '');
  const percent = (v) => (v == null ? '' : +(v * 100).toFixed(2));
  el.innerHTML = `<form id="asset-form" class="a-set" novalidate>
    <label for="as-name">Name</label><div><input id="as-name" maxlength="128" value="${esc(s.name)}"><p>${esc(s.symbol)}. Imports don’t change the name you enter.</p></div>
    <label for="as-class">Asset class</label><div><select id="as-class">${s.classes.map((c) => `<option value="${esc(c)}"${c === s.asset_class ? ' selected' : ''}>${esc(CLASS_NAMES[c] || c)}</option>`).join('')}</select><p>Used for the allocation. Doesn’t change prices or tax.</p></div>
    <label for="as-part">Show under</label><div>${s.members.length ? `<div class="a-text">On its own, with ${s.members.map((m) => esc(m.name)).join(', ')}</div>`
      : `<select id="as-part"><option value="">On its own</option>${s.part_of_choices.map((c) => `<option value="${esc(c.symbol)}"${c.symbol === s.part_of ? ' selected' : ''}>${esc(c.name)}</option>`).join('')}</select><p>For example a Bitcoin ETP under Bitcoin. Their values and results are added up.</p>`}</div>
    <span class="a-l">Price feed</span><div><div class="a-text">${esc(feed)}</div><button type="button" class="btn ghost small" id="price-feed">Change price feed</button></div>
    <span class="a-l">Price history</span><div><div class="a-text">${s.price_days ? `${s.price_days.toLocaleString('en-US')} prices since ${dayText(dayMs(s.prices_since))}` : 'None yet'}</div><button type="button" class="btn ghost small" id="as-import">Import prices</button></div>
    <label for="as-return">Expected return per year, %</label><div><input id="as-return" type="number" step="any" min="-50" max="100" inputmode="decimal" value="${percent(s.expected_return)}" placeholder="${s.return_years ? `last ${count(s.return_years, 'year')}` : percent(s.general_return)}"><p>${s.return_years ? `Now it is what the last ${s.return_years === 1 ? 'year' : `${s.return_years} years`} brought, as you chose on the <a href="/projection">Projection page</a>. A number here replaces that.` : `Empty: ${percent(s.general_return)}%, as in your settings. The <a href="/projection">Projection page</a> shows what past years brought.`}</p></div>
    <span></span><div class="actions"><button class="btn" id="as-save">Save</button><div id="as-note" role="status" aria-live="polite" hidden></div></div></form>`;
}

async function saveSettings() {
  const symbol = member, note = $('as-note'), text = $('as-return').value.trim();
  if (!$('as-return').validity.valid) return say(note, 'err', 'The expected return must be a number between -50 and 100.');
  $('as-save').disabled = true;
  say(note, 'busy', 'Saving…');
  try {
    const part_of = $('as-part') ? $('as-part').value : '';
    assetSettings = await api(`/api/assets/${encodeURIComponent(symbol)}/settings`, { method: 'PUT', json: { name: $('as-name').value, asset_class: $('as-class').value, part_of, expected_return: text === '' ? null : +text / 100 } });
    if (openMember() === symbol) openAsset = part_of || symbol;  // the row it is in now
    $('asset-form')?.remove();  // so that the table is drawn again
    await reload();
    if ($('as-note')) say($('as-note'), 'ok', 'Saved');
  } catch (err) {
    if (!$('as-note')) return;
    say($('as-note'), 'err', err.message);
    $('as-save').disabled = false;
  }
}

// ---- Events ----
$('perf-unit').addEventListener('click', (e) => {
  if (!e.target.dataset.unit) return;
  perfUnit = e.target.dataset.unit;
  if ($('asset-form')) $('asset-form').remove();
  renderHoldings();
  loadTab();
  $('perf-unit').querySelector('.on').focus();
});

$('holdings-table').addEventListener('click', async (e) => {
  const button = e.target.closest('button'), d = button?.dataset || {};
  const again = async (selector) => { renderDetail(); document.querySelector(selector)?.focus({ preventScroll: true }); await loadTab(); };
  if (d.tab) { assetTab = d.tab; return again(`[data-tab=${d.tab}]`); }
  if (d.period) { perfPeriod = d.period; return again(`[data-period="${d.period}"]`); }
  if (d.member) { member = d.member; return again('[data-member].on'); }
  if (d.days && button.closest('#price-ranges')) { priceDays = +d.days; renderPriceDetail(); return $('price-ranges').querySelector('.on').focus(); }
  if (button?.id === 'price-feed') return openFeedDialog(member);
  if (button?.id === 'as-import') return priceImport.open(member);
  if (button?.id === 'price-undo') {
    if (!confirm(`Remove the ${priceDetail.imported.toLocaleString('en-US')} imported prices of ${priceDetail.name}?`)) return;
    await api(`/api/prices/${encodeURIComponent(priceDetail.symbol)}/imported`, { method: 'DELETE' });
    return loadHoldings();
  }
  const row = e.target.closest('tr.hold');
  if (!row) return;
  const byKeyboard = document.activeElement.classList.contains('h-name');
  if ('small' in row.dataset) {
    showSmall = !showSmall;
    if (!showSmall && openAsset && openRow().value_eur < SMALL_EUR) openAsset = null;
  } else {
    openAsset = openAsset === row.dataset.symbol ? null : row.dataset.symbol;
    if (openAsset) member = members(openRow())[0][0];
  }
  renderHoldings();
  if (byKeyboard) [...document.querySelectorAll('tr.hold')].find((r) => r.dataset.symbol === row.dataset.symbol).querySelector('.h-name').focus();
  await loadTab();
});
$('holdings-table').addEventListener('submit', (e) => { e.preventDefault(); saveSettings(); });

const afterPrices = async () => { $('asset-form')?.remove(); await reload(); };
const openFeedDialog = setupFeedDialog({ done: afterPrices });
const priceImport = setupPriceImport({
  assets: () => (state.holdings || []).map((h) => [h.symbol, h.name]),
  selected: openMember,
  done: afterPrices,
});
