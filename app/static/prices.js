// Price history: the small lines in the holdings table, the large chart of an opened row, and the import of price files.
const PRICE_RANGES = [['1M', 31], ['6M', 183], ['1Y', 365], ['3Y', 1096], ['5Y', 1826], ['Max', 0]];
let priceDays = 365, openRow = null, priceOverview = {}, priceDetail = null;

const DAY_MS = 864e5;
const dayMs = (iso) => Date.parse(iso + 'T00:00Z');
const dayText = (ms, opts = { day: 'numeric', month: 'short', year: 'numeric' }) => new Date(ms).toLocaleDateString('en-GB', { timeZone: 'UTC', ...opts });
const priceText = (v) => eur(v, v >= 1000 || !v ? 0 : v >= 1 ? 2 : 4);
const changeText = (v) => v >= 10 ? Math.round(v + 1).toLocaleString('en-US') + '×' : (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v * 100).toFixed(1) + '%';
const openSymbol = () => openRow && openRow.slice(openRow.indexOf('|') + 1);  // the key is broker|symbol; symbols have no |

// SVG path through [time, price] points in a box of 1000 x 100
const pricePath = (pts, x0, x1, lo, hi) => 'M' + pts.map(([t, p]) => `${(((t - x0) / (x1 - x0 || 1)) * 1000).toFixed(1)},${(100 - ((p - lo) / (hi - lo || 1)) * 100).toFixed(2)}`).join('L');

async function loadPriceOverview() {
  const list = await api('/api/prices' + (priceDays ? '?days=' + priceDays : ''));
  priceOverview = Object.fromEntries(list.map((a) => [a.symbol, a]));
}

function sparkCell(symbol) {
  const a = priceOverview[symbol], pts = ((a && a.points) || []).map(([d, p]) => [dayMs(d), p]);
  if (pts.length < 2) return '<span class="mut" style="font-size:12px">builds up daily</span>';
  const v = pts.map((p) => p[1]), lo = Math.min(...v), hi = Math.max(...v);
  const d = lo === hi ? 'M0,50L1000,50' : pricePath(pts, pts[0][0], pts.at(-1)[0], lo, hi);
  const change = a.change == null ? `<span class="mut" title="The history doesn't go back that far">–</span>` : `<span class="${a.change < 0 ? 'neg' : 'pos'}">${changeText(a.change)}</span>`;
  return `<div class="sparkc"><svg viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true"><path d="${d}" fill="none" stroke="#5B6170" stroke-width="1.5" stroke-linejoin="round" vector-effect="non-scaling-stroke"/></svg>${change}</div>`;
}

async function loadPriceDetail() {
  const symbol = openSymbol();
  const d = await api('/api/prices/' + encodeURIComponent(symbol));
  if (openSymbol() !== symbol) return;  // another row was opened meanwhile
  priceDetail = { ...d, points: d.points.map(([day, p]) => [dayMs(day), p]) };
  renderPriceDetail();
}

function niceTicks(lo, hi, n) {
  const raw = (hi - lo) / n, mag = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 2.5, 5, 10].find((k) => k * mag >= raw) * mag;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) out.push(v);
  return out;
}

function pointsInRange(points) {
  const start = priceDays ? Date.now() - priceDays * DAY_MS : 0, inside = points.filter((p) => p[0] >= start);
  const before = points.filter((p) => p[0] < start).at(-1);
  return before && priceDays ? [[start, before[1]], ...inside] : inside;
}

function renderPriceDetail() {
  const el = $('price-detail'), d = priceDetail;
  if (!el) return;
  if (!d || d.symbol !== openSymbol()) { el.innerHTML = '<div class="empty">Loading…</div>'; return; }
  const pts = pointsInRange(d.points);
  const undo = d.imported ? ` · ${d.imported.toLocaleString('en-US')} imported <button type="button" id="price-undo">remove these</button>` : '';
  const stored = d.points.length ? `Stored since ${dayText(d.points[0][0])}${undo}` : '';
  if (pts.length < 2) {
    el.innerHTML = `<div class="empty">Not enough prices in this period yet. One is added every day; for older ones, import a file.</div><div class="pc-foot"><span></span><span>${stored}</span></div>`;
    return;
  }
  const x0 = pts[0][0], x1 = pts.at(-1)[0], v = pts.map((p) => p[1]), avg = d.average_cost_eur;
  let lo = Math.min(...v), hi = Math.max(...v);
  const near = avg && avg > lo - (hi - lo) * 0.6 && avg < hi + (hi - lo) * 0.6;  // a cost far away would flatten the line
  if (near) { lo = Math.min(lo, avg); hi = Math.max(hi, avg); }
  const pad = (hi - lo) * 0.08 || hi * 0.05;
  lo = Math.max(0, lo - pad); hi += pad;
  const X = (t) => ((t - x0) / (x1 - x0)) * 100, Y = (p) => 100 - ((p - lo) / (hi - lo)) * 100;
  const ticks = niceTicks(lo, hi, 4), line = pricePath(pts, x0, x1, lo, hi), span = (x1 - x0) / DAY_MS;
  const fmt = span > 1100 ? { year: 'numeric' } : span > 150 ? { month: 'short', year: '2-digit' } : { day: 'numeric', month: 'short' };
  const labels = [0, 0.25, 0.5, 0.75, 1].map((f) => ({ f, text: dayText(x0 + f * (x1 - x0), fmt) })).filter((l, i, all) => !i || l.text !== all[i - 1].text);
  const trades = d.trades.map((t) => ({ ...t, x: X(dayMs(t.date)), y: Y(t.price_eur) })).filter((t) => t.x >= 0 && t.x <= 100 && t.y >= 0 && t.y <= 100);
  el.innerHTML = `<div class="pc"><div class="pc-plot">${ticks.map((t) => `<i style="top:${Y(t)}%"></i>`).join('')}
    <svg viewBox="0 0 1000 100" preserveAspectRatio="none" role="img" aria-label="${esc(d.name)}: ${priceText(v[0])} on ${dayText(x0)}, ${priceText(v.at(-1))} on ${dayText(x1)}"><path d="${line}L1000,100L0,100Z" fill="#1F6F5C" fill-opacity=".1"/><path d="${line}" fill="none" stroke="#1F6F5C" stroke-width="2" stroke-linejoin="round" vector-effect="non-scaling-stroke"/></svg>
    ${near ? `<div class="pc-avg" style="top:${Y(avg)}%">Your average cost ${priceText(avg)}</div>` : ''}
    ${trades.map((t) => `<span class="pc-dot${t.type === 'SELL' ? ' sell' : ''}" style="left:${t.x}%;top:${t.y}%" title="${t.type === 'SELL' ? 'Sold' : 'Bought'} ${eur(t.amount_eur)} at ${priceText(t.price_eur)}, ${dayText(dayMs(t.date))}"></span>`).join('')}
    <div id="pc-hover" hidden><div class="pc-line"></div><div class="pc-tip"></div></div></div>
    <div class="pc-y">${ticks.map((t) => `<span style="top:${Y(t)}%">${priceText(t)}</span>`).join('')}</div></div>
    <div class="pc-x">${labels.map((l) => `<span style="left:${l.f * 100}%;transform:translateX(${-l.f * 100}%)">${l.text}</span>`).join('')}</div>
    <div class="pc-foot"><span>${trades.length ? '<span class="pc-dot"></span>You bought &nbsp; <span class="pc-dot sell"></span>You sold' : ''}</span><span>${stored}</span></div>`;
  const plot = el.querySelector('.pc-plot'), hover = $('pc-hover');
  plot.addEventListener('pointermove', (e) => {
    const box = plot.getBoundingClientRect(), t = x0 + ((e.clientX - box.left) / box.width) * (x1 - x0);
    const p = pts.reduce((best, q) => (Math.abs(q[0] - t) < Math.abs(best[0] - t) ? q : best)), left = X(p[0]);
    hover.hidden = false;
    hover.children[0].style.left = left + '%';
    hover.children[1].style.cssText = left > 60 ? `right:calc(${100 - left}% + 10px)` : `left:calc(${left}% + 10px)`;
    hover.children[1].innerHTML = `<b>${priceText(p[1])}</b>${dayText(p[0])}`;
  });
  plot.addEventListener('pointerleave', () => { hover.hidden = true; });
}

function renderRanges() {
  $('price-ranges').innerHTML = PRICE_RANGES.map(([label, days]) => `<button type="button" class="pill${days === priceDays ? ' on' : ''}" aria-pressed="${days === priceDays}" data-days="${days}">${label}</button>`).join('');
}

$('price-ranges').addEventListener('click', async (e) => {
  if (!e.target.dataset.days) return;
  priceDays = +e.target.dataset.days;
  renderRanges();
  await loadPriceOverview();
  renderHoldings();
});

$('holdings-table').addEventListener('click', async (e) => {
  if (e.target.id === 'price-undo') {
    if (!confirm(`Remove the ${priceDetail.imported.toLocaleString('en-US')} imported prices of ${priceDetail.name}?`)) return;
    await api(`/api/prices/${encodeURIComponent(priceDetail.symbol)}/imported`, { method: 'DELETE' });
    return loadHoldings();
  }
  const row = e.target.closest('tr.hold');
  if (!row) return;
  const byKeyboard = document.activeElement.classList.contains('h-name');
  openRow = openRow === row.dataset.key ? null : row.dataset.key;
  renderHoldings();
  if (byKeyboard) [...document.querySelectorAll('tr.hold')].find((r) => r.dataset.key === row.dataset.key).querySelector('.h-name').focus();
  if (openRow) await loadPriceDetail();
});

// ---- Import ----
$('price-import').addEventListener('click', () => {
  const names = new Map((state.holdings || []).map((h) => [h.symbol, h.name]));
  $('price-asset').innerHTML = '<option value="">As named in the file</option>' + [...names].map(([s, n]) => `<option value="${esc(s)}">${esc(n)} (${esc(s)})</option>`).join('');
  $('price-asset').value = openSymbol() || '';
  $('price-files').value = '';
  $('price-result').innerHTML = '';
  $('price-dialog').showModal();
});
$('price-close').addEventListener('click', () => $('price-dialog').close());

async function importPriceFile(file, symbol, line, force) {
  const fd = new FormData(); fd.append('file', file);
  const q = new URLSearchParams({ ...(symbol && { symbol }), ...(force && { force }) });
  say(line, 'busy', `${file.name}…`);
  try {
    const r = await api('/api/prices/import?' + q, { method: 'POST', body: fd, timeout: 120000 });
    say(line, 'ok', r.assets.map((a) => `${a.name}: ${a.added.toLocaleString('en-US')} new days, file covers ${dayText(dayMs(a.first))} to ${dayText(dayMs(a.last))}`).join('; '));
  } catch (err) {
    say(line, 'err', `${file.name}: ${err.message}`);
    if (err.status === 409 && !force) {
      const b = document.createElement('button');
      b.type = 'button'; b.className = 'link'; b.textContent = 'Import anyway'; b.style.marginLeft = '8px';
      b.addEventListener('click', async () => { await importPriceFile(file, symbol, line, true); await loadHoldings(); });
      line.append(b);
    }
  }
}

$('price-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('price-submit').disabled = true;
  $('price-result').innerHTML = '';
  for (const file of $('price-files').files) {
    const line = document.createElement('div');
    $('price-result').append(line);
    await importPriceFile(file, $('price-asset').value, line);
  }
  $('price-submit').disabled = false;
  await loadHoldings();
});

renderRanges();
