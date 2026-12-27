// Compares the prices of all assets held, in percent since the start of the chosen period.
// Colours that stay apart for colour-blind readers too, in this order. An asset keeps its colour while it is shown.
const COLORS = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647'];
const SHOWN_AT_FIRST = 5;
const PERIODS = [['1m', '1 month'], ['6m', '6 months'], ['1y', '1 year'], ['3y', '3 years'], ['5y', '5 years']];
let days = 365, assets = [], colors = null, request = 0;  // colors: symbol -> colour, for the assets in the chart

async function load() {
  const mine = ++request;
  const list = await api('/api/prices/compare' + (days ? '?days=' + days : ''));
  if (mine !== request) return;  // another period was chosen meanwhile
  assets = list.map((a) => {
    const pts = a.points.map(([d, p]) => [dayMs(d), p]);
    return { ...a, line: pts.map(([t, p]) => [t, p / pts[0][1] - 1]) };
  });
  colors ??= Object.fromEntries(assets.filter((a) => a.line.length > 1).slice(0, SHOWN_AT_FIRST).map((a, i) => [a.symbol, COLORS[i]]));
  render();
}

function render() {
  const full = Object.keys(colors).length >= COLORS.length;
  $('cmp-chips').innerHTML = assets.map((a) => {
    const on = a.symbol in colors, none = a.line.length < 2, end = none ? null : a.line.at(-1)[1];
    const late = days && !a.complete && !none ? ` <span class="mut" style="font-weight:400">since ${dayText(a.line[0][0], { month: 'short', year: 'numeric' })}</span>` : '';
    const why = none ? 'No prices in this period yet' : !on && full ? `At most ${COLORS.length} assets at once` : '';
    return `<button type="button" data-symbol="${esc(a.symbol)}" aria-pressed="${on}"${why && !on ? ` disabled title="${why}"` : ''}><i style="${on ? 'background:' + colors[a.symbol] : ''}"></i>${esc(a.name)}${on && !none ? ` <b class="${end < 0 ? 'neg' : 'pos'}">${changeText(end)}</b>${late}` : ''}</button>`;
  }).join('');
  renderChart(assets.filter((a) => a.symbol in colors && a.line.length > 1));
  renderTable();
}

function renderChart(shown) {
  const el = $('cmp-chart');
  if (!shown.length) {
    el.innerHTML = `<div class="empty">${assets.length ? 'No prices in this period yet. One is added every day; for older ones, import a file.' : 'No positions yet.'}</div>`;
    return;
  }
  const x0 = Math.min(...shown.map((a) => a.line[0][0])), x1 = Math.max(...shown.map((a) => a.line.at(-1)[0]));
  const v = shown.flatMap((a) => a.line.map((p) => p[1]));
  // A coin that rose 500-fold would flatten everything else, so then each line up means ten times as much.
  const steep = Math.max(...v) > 9, scale = steep ? (p) => Math.log10(1 + p) : (p) => p;
  let lo = Math.min(0, ...v.map(scale)), hi = Math.max(0.01, ...v.map(scale));
  const pad = (hi - lo) * 0.06; lo -= pad; hi += pad;
  const X = (t) => ((t - x0) / (x1 - x0 || 1)) * 100, Y = (s) => 100 - ((s - lo) / (hi - lo)) * 100;
  const percent = (t) => (t > 0 ? '+' : t < 0 ? '−' : '') + Math.abs(+(t * 100).toFixed(1)).toLocaleString('en-US') + '%';
  const ticks = steep ? [-2, -1, 0, 1, 2, 3, 4, 5].filter((t) => t >= lo && t <= hi).map((t) => ({ y: Y(t), text: t > 0 ? (10 ** t).toLocaleString('en-US') + '×' : percent(10 ** t - 1), zero: !t }))
    : niceTicks(lo, hi, 5).map((t) => ({ y: Y(t), text: percent(Math.abs(t) < 1e-9 ? 0 : t), zero: Math.abs(t) < 1e-9 }));
  const labels = [0, 0.25, 0.5, 0.75, 1].map((f) => ({ f, text: dayText(x0 + f * (x1 - x0), rangeFormat(x0, x1)) })).filter((l, i, all) => !i || l.text !== all[i - 1].text);
  el.innerHTML = `<div class="pc"><div class="pc-plot">${ticks.map((t) => `<i${t.zero ? ' class="zero"' : ''} style="top:${t.y}%"></i>`).join('')}
    <svg viewBox="0 0 1000 100" preserveAspectRatio="none" role="img" aria-label="Price change since ${dayText(x0)}: ${esc(shown.map((a) => `${a.name} ${changeText(a.line.at(-1)[1])}`).join(', '))}">${shown.map((a) => `<path d="${pricePath(a.line.map(([t, p]) => [t, scale(p)]), x0, x1, lo, hi)}" fill="none" stroke="${colors[a.symbol]}" stroke-width="2" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>`).join('')}</svg>
    <div id="pc-hover" hidden><div class="pc-line"></div><div class="pc-tip"></div></div></div>
    <div class="pc-y">${ticks.map((t) => `<span style="top:${t.y}%">${t.text}</span>`).join('')}</div></div>
    <div class="pc-x">${labels.map((l) => `<span style="left:${l.f * 100}%;transform:translateX(${-l.f * 100}%)">${l.text}</span>`).join('')}</div>${steep ? '<div class="mut" style="font-size:12px;margin-top:10px">Each line up means ten times the price.</div>' : ''}`;
  const plot = el.querySelector('.pc-plot'), hover = $('pc-hover');
  plot.addEventListener('pointermove', (e) => {
    const box = plot.getBoundingClientRect(), t = x0 + Math.min(1, Math.max(0, (e.clientX - box.left) / box.width)) * (x1 - x0), left = X(t);
    const rows = shown.map((a) => ({ a, p: a.line.filter((q) => q[0] <= t).at(-1) })).filter((r) => r.p).sort((r, s) => s.p[1] - r.p[1]);
    hover.hidden = false;
    hover.children[0].style.left = left + '%';
    hover.children[1].style.cssText = left > 60 ? `right:calc(${100 - left}% + 10px)` : `left:calc(${left}% + 10px)`;
    hover.children[1].innerHTML = `<b>${dayText(t)}</b><div class="q">${rows.map((r) => `<i style="background:${colors[r.a.symbol]}"></i><span>${esc(r.a.name)}</span><span>${changeText(r.p[1])}</span>`).join('')}</div>`;
  });
  plot.addEventListener('pointerleave', () => { hover.hidden = true; });
}

function renderTable() {
  const firsts = assets.filter((a) => a.first).map((a) => dayMs(a.first)), from = Math.min(...firsts), now = Date.now();
  const at = (iso) => ((dayMs(iso) - from) / (now - from || 1)) * 100, month = (iso) => dayText(dayMs(iso), { month: 'short', year: 'numeric' });
  $('cmp-table').innerHTML = assets.length ? `<table class="t" style="min-width:860px"><thead><tr><th style="width:23%">Asset</th><th class="r" style="width:10%">Price</th>${PERIODS.map((p) => `<th class="r" style="width:8%">${p[1]}</th>`).join('')}<th style="width:27%;padding-left:28px">Stored${firsts.length ? `, ${dayText(from, { year: 'numeric' })} to today` : ''}</th></tr></thead><tbody>` +
    assets.map((a) => {
      const text = !a.first ? 'No prices yet' : !a.daily_from ? `Since ${dayText(dayMs(a.first))}` : a.daily_from > a.first ? `Weekly from ${month(a.first)}, daily from ${month(a.daily_from)}` : `Daily from ${month(a.first)}`;
      const bar = a.first ? `<div style="left:${at(a.first)}%;background:#8FBFAF"></div>${a.daily_from ? `<div style="left:${at(a.daily_from)}%;background:var(--accent)"></div>` : ''}` : '';
      return `<tr><th scope="row" style="font-weight:500">${esc(a.name)}<div class="mut" style="font-size:12px;font-weight:400">${esc(a.symbol)}</div></th><td class="r">${priceText(a.price_eur)}</td>${PERIODS.map(([k]) => (a.changes[k] == null ? '<td class="r mut">–</td>' : `<td class="r ${a.changes[k] < 0 ? 'neg' : 'pos'}">${changeText(a.changes[k])}</td>`)).join('')}<td style="padding-left:28px"><div class="cover">${bar}</div><div class="mut" style="font-size:12px;margin-top:5px">${text}</div></td></tr>`;
    }).join('') + '</tbody></table>' : '<div class="empty">No positions yet.</div>';
}

$('price-ranges').addEventListener('click', (e) => {
  if (!e.target.dataset.days) return;
  days = +e.target.dataset.days;
  showRanges(days);
  load();
});

$('cmp-chips').addEventListener('click', (e) => {
  const symbol = e.target.closest('button')?.dataset.symbol;
  if (!symbol) return;
  if (symbol in colors) delete colors[symbol];
  else colors[symbol] = COLORS.find((c) => !Object.values(colors).includes(c));
  render();
  [...$('cmp-chips').children].find((b) => b.dataset.symbol === symbol).focus();
});

const priceImport = setupPriceImport({ assets: () => assets.map((a) => [a.symbol, a.name]), selected: () => '', done: load });
document.addEventListener('dragover', (e) => { if (e.dataTransfer.types.includes('Files')) e.preventDefault(); });
document.addEventListener('drop', (e) => {
  if (!e.dataTransfer.files.length) return;
  e.preventDefault();
  if (!$('price-dialog').open) priceImport.open();
  priceImport.files.files = e.dataTransfer.files;
  if (!e.target.closest('dialog')) priceImport.submit();  // dropped into the dialog: the asset may still have to be chosen
});

showRanges(days);
loadMe();
load().catch((err) => { $('cmp-chart').innerHTML = `<div class="empty">${esc(err.message)}</div>`; });
