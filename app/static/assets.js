// Positions in folded groups, one row per asset wherever it is held. What is picked opens beside them, with tabs: performance, price, tax and settings.
const PERF_PERIODS = [['1m', '1M'], ['3m', '3M'], ['ytd', 'YTD'], ['1y', '1Y'], ['all', 'Since inception']];
const ASSET_TABS = [['performance', 'Performance'], ['price', 'Price'], ['tax', 'Tax'], ['settings', 'Settings']];
const CLASS_NAMES = { STOCKS: 'Equities', METALS: 'Precious metals', CRYPTO: 'Crypto-assets', CASH: 'Cash and cash equivalents', 'FIXED ASSET': 'Real assets' };
const SMALL_EUR = 50;  // positions below this share one row
let openAsset = null, member = null, assetTab = 'performance', perfPeriod = 'ytd', perfLine = null, assetSettings = null;

const openRow = () => state.assets.find((a) => a.symbol === openAsset);
const members = (a) => [...new Map(a.places.map((p) => [p.symbol, p.name])).entries()].sort((x, y) => (y[0] === a.symbol) - (x[0] === a.symbol));
const openMember = () => openAsset && member;  // the one whose price and settings are shown; a row can hold several assets
const signed = (v) => (Math.abs(v) < 0.5 ? '' : v < 0 ? '−' : '+') + eur(Math.abs(v));
const signedPct = (v) => (v <= -0.0005 ? '−' : '+') + (Math.abs(v) * 100).toFixed(1) + '%';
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
  state.holdings = state.assets.flatMap((a) => a.places);
  if (openAsset && assetTab === 'settings' && $('asset-form')) return;  // would throw away what is being typed
  if (wanted) { choose(wanted); wanted = null; }
  if ((openAsset && !openRow()) || (openThing && !picked())) { openAsset = openThing = null; history.replaceState(null, '', location.pathname); }
  renderHoldings();
  loadThingLine().catch(() => {});
  await loadTab();
}

// ---- List ----
const SHOWS = [['gain', 'Total gain or loss'], ['weight', 'Share of assets'], ['cost', 'Cost basis'], ['tax', 'Deferred tax'],
  ...PERF_PERIODS.map(([p, t]) => ['r:' + p, p === 'all' ? 'Return since inception' : `Return, ${t}`]), ...PERF_PERIODS.slice(0, -1).map(([p, t]) => ['g:' + p, `Gain or loss, ${t}`])];
const stored = (key, otherwise) => { try { return JSON.parse(localStorage.getItem(key)) ?? otherwise; } catch { return otherwise; } };
const keep = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* then it is only kept until the page closes */ } };
let listShows = stored('pf-shows', 'gain'), openGroups = new Set(stored('pf-groups', [])), smallShown = new Set(), listAt = 0;
if (!SHOWS.some(([k]) => k === listShows)) listShows = 'gain';
let wanted = location.pathname === '/' ? new URLSearchParams(location.search).get('asset') : null;  // what the address asks for

const taxOf = (a) => a.places.map((p) => tax.positions.find((t) => t.symbol === p.symbol && t.broker === p.broker)).filter(Boolean);
const total = (list, f) => list.reduce((x, a) => x + f(a), 0);
const gainOf = (a) => (a.kind ? a.periods.all?.gain_eur : past.assets.find((p) => p.symbol === a.symbol)?.gain_eur) ?? 0;
const costOf = (a) => total(a.places, (p) => p.cost_eur);
const deferredOf = (a) => Math.max(total(taxOf(a), (p) => p.taxable_gain_eur), 0) * tax.rate;
const classOf = (a) => a.asset_class || (a.kind === 'GOLD' ? 'METALS' : 'FIXED ASSET');  // coins that were all sold have none
const picked = () => (openThing ? state.things.find((t) => t.symbol === openThing) : openAsset && openRow());

// What the list shows under the value: a number, or null if there is none
function shownOf(a) {
  const [what, period] = listShows.split(':'), p = a.periods?.[period];
  if (what === 'gain') return gainOf(a);
  if (what === 'weight') return a.value_eur / totalAssets();
  if (what === 'cost') return a.places.length ? costOf(a) : null;
  if (what === 'tax') return a.kind ? null : deferredOf(a);  // physical assets: see their details
  return (what === 'g' ? p?.gain_eur : p?.return_pa ?? p?.return) ?? null;
}
function shownText(v, unsure = false) {
  const what = listShows.split(':')[0];
  if (v == null) return '<small>–</small>';
  if (what === 'weight' || what === 'cost' || what === 'tax') return `<small>${what === 'weight' ? pct(v) : eur(v)}</small>`;
  return `<small class="${tone(v)}">${what === 'r' ? signedPct(v) : signed(v)}${unsure ? '*' : ''}</small>`;
}
const unsureOf = (a) => !!a.periods?.[listShows === 'gain' ? 'all' : listShows.split(':')[1]]?.unlinked;

function listGroups() {
  const by = {}, put = (c, item) => (by[c] ??= []).push(item);
  [...state.assets, ...state.things].forEach((a) => put(classOf(a), a));
  state.summary.cash_accounts.filter((c) => c.balance_eur >= 0.5).forEach((c) => put('CASH', { account: true, name: 'Account balance', where: c.broker, value_eur: c.balance_eur, places: [], periods: {} }));
  return Object.entries(by).map(([key, items]) => ({ key, items: items.sort((a, b) => b.value_eur - a.value_eur), value: total(items, (a) => a.value_eur) })).sort((a, b) => b.value - a.value);
}

const whereOf = (a) => (a.kind === 'GOLD' ? `${coins(coinCount(a))} × 1 oz` : a.kind ? 'Depreciation' : a.places.map((p) => (p.symbol === a.symbol ? p.broker : p.name)).join(', '));
const twoLines = (name, sub, value, shown) => `<span class="pf-n"><b>${name}</b><small>${sub}</small></span><span class="pf-v"><b>${value}</b>${shown}</span>`;
function listRow(a) {
  if (a.account) return `<div class="pf-row">${twoLines(a.name, esc(a.where), eur(a.value_eur), listShows === 'weight' ? shownText(shownOf(a)) : '<small>–</small>')}</div>`;
  return `<button type="button" class="pf-row" data-symbol="${esc(a.symbol)}"${a === picked() ? ' aria-current="true"' : ''}>${twoLines(esc(a.name), esc(whereOf(a)), eur(a.value_eur), shownText(shownOf(a), unsureOf(a)))}</button>`;
}
function groupHtml(g) {
  const open = openGroups.has(g.key), known = g.items.map(shownOf).filter((v) => v != null), shown = listShows.startsWith('r:') ? '<small>&nbsp;</small>' : shownText(known.length ? total(known, (v) => v) : null);
  const small = g.items.filter((a) => a.value_eur < SMALL_EUR && !a.account), fold = small.length > 1 && small.length < g.items.length, all = smallShown.has(g.key) || small.includes(picked());
  const rows = fold && !all ? g.items.filter((a) => !small.includes(a)) : g.items, name = CLASS_NAMES[g.key] || esc(g.key);
  return `<div class="pf-g"><button type="button" class="pf-row pf-head" data-group="${esc(g.key)}" aria-expanded="${open}"><i class="pf-sw" style="background:${CLASS_COLORS[g.key] || '#999'}"></i>${twoLines(name, `${g.items.length} position${g.items.length > 1 ? 's' : ''} · ${pct(g.value / totalAssets(), 0)}`, eur(g.value), shown)}</button>
    ${open ? `<div class="pf-kids">${rows.map(listRow).join('')}${fold ? `<button type="button" class="link" data-small="${esc(g.key)}">${all ? 'Hide' : 'Show'} ${small.length} under ${eur(SMALL_EUR)}</button>` : ''}</div>` : ''}</div>`;
}

// Draws again what has the focus, for example when new prices arrive, and gives the focus back
function redraw(el, html) {
  const at = el.contains(document.activeElement) && Object.entries(document.activeElement.dataset)[0];
  el.innerHTML = html;
  if (at) el.querySelector(`button[data-${at[0]}="${CSS.escape(at[1])}"]`)?.focus({ preventScroll: true });
}

function renderHoldings() { renderList(); renderPicked(); }
function renderList() {
  const groups = listGroups(), s = state.summary, any = groups.length > 0, [what, period] = listShows.split(':'), whole = state.performance.total[period];
  $('pf-shows').innerHTML = SHOWS.map(([k, t]) => `<option value="${k}"${k === listShows ? ' selected' : ''}>${t}</option>`).join('');
  $('pf-tools').hidden = $('pf-bar').hidden = !any;
  $('pf-bar').innerHTML = groups.map((g) => `<div data-group="${esc(g.key)}" title="${esc(CLASS_NAMES[g.key] || g.key)}" style="flex:${Math.max(g.value, 0)} 1 0;background:${CLASS_COLORS[g.key] || '#999'}"></div>`).join('');
  const all = { gain: past.gain_eur, cost: total([...state.assets, ...state.things], costOf), tax: Math.max(tax.if_sold.tax_eur, 0), r: whole?.return_pa ?? whole?.return, g: whole?.gain_eur }[what];
  const sold = (past.assets || []).filter((p) => ![...state.assets, ...state.things].some((a) => a.symbol === p.symbol)), costs = total(Object.values(past.accounts || {}), (v) => v);
  const line = (name, sub, value, gain) => `<div class="pf-row pf-line">${twoLines(name, sub, value == null ? '' : eur(value), gain == null ? '' : shownText(gain))}</div>`;
  const names = [...sold].sort((a, b) => Math.abs(b.gain_eur) - Math.abs(a.gain_eur)).slice(0, 2).map((p) => `${esc(p.name)} ${signed(p.gain_eur)}`).join(', ');
  redraw($('pf-list'), !any ? '<div class="empty">No positions yet. <a href="/accounts" style="text-decoration:underline">Import a broker file</a>, or add gold or another physical asset.</div>'
    : `<button type="button" class="pf-row pf-all" data-symbol=""${picked() ? '' : ' aria-current="true"'}>${twoLines('Everything', s.loans_eur ? 'net of loans' : 'net worth', eur(s.net_worth_eur), what === 'weight' ? '<small>&nbsp;</small>' : shownText(all))}</button>${groups.map(groupHtml).join('')}`
    + s.cash_accounts.filter((c) => c.balance_eur <= -0.5).map((c) => line('Lombard loan', esc(c.broker), c.balance_eur)).join('')
    + (what === 'gain' && sold.length ? line('Closed positions', names + (sold.length > 2 ? ` and ${sold.length - 2} more` : ''), null, total(sold, (p) => p.gain_eur)) : '') + (what === 'gain' && Math.abs(costs) >= 0.5 ? line('Account income and costs', 'interest, fees and tax not tied to a position', null, costs) : ''));
  const unsure = groups.some((g) => openGroups.has(g.key) && g.items.some(unsureOf)), missing = period && state.performance.missing[period]?.length;
  $('holdings-note').innerHTML = [what === 'tax' && 'For each position alone. The total can be lower, because losses are offset against gains of the same year.', (what === 'r' || what === 'g') && `Before tax, for the positions you hold now.${what === 'r' ? ' Money-weighted, and a year for positions held for more than a year.' : ''}`,
    missing && '–: there is no price from the start of this period.', unsure && '* Not reliable: see <a href="/performance#coin-open" style="text-decoration:underline">unreconciled crypto transfers</a>.'].filter(Boolean).join(' ');
}

// ---- Beside the list: everything, or the one that is picked ----
function renderPicked() {
  const a = picked();
  $('pf').classList.toggle('one', !!a);
  $('pf-one').hidden = !a;
  $('timeline').hidden = !!a || !past.since;
  if (!a) { $('asset-detail').innerHTML = $('thing-detail').innerHTML = ''; return renderTimeline(); }
  const gain = gainOf(a), lead = a.places.find((p) => p.symbol === a.symbol) || a.places[0], age = !a.kind && lead && priceAge(lead);
  const says = Math.abs(gain) < 0.5 ? '' : `${a.value_eur ? 'It has' : 'It'} ${gain < 0 ? 'cost' : 'earned'} you <b class="${tone(gain)}">${eur(Math.abs(gain))}</b>${a.value_eur ? ' so far' : ''}${a.periods.all?.unlinked ? '*' : ''}. `;
  $('pf-head').innerHTML = `<div class="mut">${CLASS_NAMES[classOf(a)] || esc(classOf(a))} · ${esc(whereOf(a))}</div><h1>${esc(a.name)}</h1><p class="pf-big">${a.value_eur || a.places.length ? `You have ${eur(a.value_eur)}` : 'Sold'}</p>
    <p class="lead">${says}${a.value_eur ? `That is ${pct(a.value_eur / totalAssets())} of your assets.`.replace('That is', says ? 'It is' : 'That is') : ''}</p>
    ${age ? `<div class="${age.old ? 'neg' : 'mut'}" style="font-size:13px;margin-top:6px">${esc(lead.name)}: ${eur(lead.price_eur, priceDigits(lead.price_eur))}, ${esc(age.text)}${age.old ? '. This price is old' : ''}</div>` : ''}`;
  if (openThing) { $('asset-detail').innerHTML = ''; return renderThing(); }
  $('thing-detail').innerHTML = '';
  renderDetail();
}

function choose(symbol) {
  openThing = state.things.some((t) => t.symbol === symbol) ? symbol : null;
  openAsset = !openThing && state.assets.some((a) => a.symbol === symbol) ? symbol : null;
  if (openAsset) member = members(openRow())[0][0];
  const a = picked();
  if (a) openGroups.add(classOf(a));
}

const narrow = matchMedia('(max-width:900px)');  // the list and what is picked take turns, as in styles.css
// What was picked starts at its top, also if the page was scrolled down
function showTop() {
  const top = $('pf').getBoundingClientRect().top;
  if (top < 0) scrollBy(0, top);
}

async function pick(symbol, { push = true } = {}) {
  const before = picked();
  $('asset-form')?.remove();
  choose(symbol);
  const a = picked();
  if (push && a !== before) history.pushState(null, '', a ? '?asset=' + encodeURIComponent(symbol) : location.pathname);
  if (narrow.matches && !before) listAt = scrollY;
  renderHoldings();
  if (narrow.matches && a !== before) { scrollTo(0, a ? 0 : listAt); if (a) $('pf-back').focus({ preventScroll: true }); }
  else showTop();
  await Promise.all([loadTab(), loadThingLine()]);
}

// ---- Opened asset ----
function renderDetail() {
  const el = $('asset-detail');
  if (!openAsset) return;
  const list = members(openRow());
  const which = ['price', 'settings'].includes(assetTab) && list.length > 1 ? `<div class="ranges" role="group" aria-label="Asset">${pills(list, member, 'member')}</div>` : '';
  el.innerHTML = `<div class="a-head"><div class="ranges" role="group" aria-label="View">${pills(ASSET_TABS, assetTab, 'tab')}</div>${which}</div><div id="asset-body"></div>`;
  if (assetTab === 'performance') renderPerformance();
  if (assetTab === 'price') {
    $('asset-body').innerHTML = `<div class="a-head"><div class="ranges" id="price-ranges" role="group" aria-label="Time range of the price history"></div><a class="btn ghost small" style="align-self:center" href="/charts?symbol=${encodeURIComponent(openMember())}">Open in charts</a></div><div id="price-detail"></div>`;
    renderPriceDetail();
  }
  if (assetTab === 'tax') $('asset-body').innerHTML = taxDetail(openRow());
  if (assetTab === 'settings') renderSettings();
}

async function loadTab() {
  if (!openAsset) return;
  if (assetTab === 'performance') return loadPerfLine();
  if (assetTab === 'price') return loadPriceDetail(member);
  if (assetTab === 'settings') return loadSettings();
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
$('pf-shows').addEventListener('change', (e) => { listShows = e.target.value; keep('pf-shows', listShows); renderList(); });
$('pf-side').addEventListener('click', (e) => {
  const el = e.target.closest('[data-symbol],[data-group],[data-small]'), d = el?.dataset;
  if (!d) return;
  if ('symbol' in d) return pick(d.symbol);
  const set = 'group' in d ? openGroups : smallShown, key = d.group ?? d.small;
  if (!set.delete(key)) set.add(key);
  if ('group' in d) keep('pf-groups', [...openGroups]);
  renderList();
});
$('pf-side').addEventListener('keydown', (e) => {  // up and down through the list
  const step = { ArrowDown: 1, ArrowUp: -1 }[e.key], rows = [...$('pf-list').querySelectorAll('button')], i = rows.indexOf(document.activeElement);
  if (!step || i < 0) return;
  e.preventDefault();
  rows[i + step]?.focus();
});
$('pf-back').addEventListener('click', () => pick(''));
window.addEventListener('popstate', () => { if (view === 'portfolio' && state.assets) pick(new URLSearchParams(location.search).get('asset') ?? '', { push: false }); });

$('asset-detail').addEventListener('click', async (e) => {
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
});
$('asset-detail').addEventListener('submit', (e) => { e.preventDefault(); saveSettings(); });

const afterPrices = async () => { $('asset-form')?.remove(); await reload(); };
const openFeedDialog = setupFeedDialog({ done: afterPrices });
const priceImport = setupPriceImport({
  assets: () => (state.holdings || []).map((h) => [h.symbol, h.name]),
  selected: openMember,
  done: afterPrices,
});
