// "Which return do I expect from each asset?" on the Projection page: what past periods brought as marks on a slider per asset.
// A choice is tried in the scenario at once (calc.picks) and only counts everywhere once it is saved.
const PAST_COLORS = { 1: '#C2571A', 3: '#D9A441', 5: '#5B74D6', 10: '#7A5AA6' }, SMALL_WEIGHT = 0.005;
let growth = null;

const yearsText = (n) => count(+n, 'year');
const limited = (rate) => Math.min(Math.max(rate, -0.5), 1);
const pickOf = (a) => calc?.picks[a.symbol];
function rateOf(a) {
  const p = pickOf(a);
  return !p ? a.rate : p.years ? limited(a.past[p.years].rate) : p.rate ?? a.general;
}
const growthTotal = () => growth.assets.reduce((t, a) => t + a.value_eur, growth.cash.value_eur);  // cash accounts are assets too, a loan isn't
const chosenYears = (a) => (pickOf(a) ? pickOf(a).years : a.years);
const chosenOwn = (a) => (pickOf(a) ? pickOf(a).rate : a.own);
const bySettings = (a) => !chosenYears(a) && chosenOwn(a) == null && (pickOf(a) || !a.mixed);
const changedPicks = () => Object.keys(calc?.picks || {}).length > 0;
// The average of all assets by value, in percent
function averageReturn() {
  if (!growth || !changedPicks()) return state.summary.expected_return * 100;
  const total = growthTotal();
  return (growth.assets.reduce((t, a) => t + a.value_eur * rateOf(a), growth.cash.value_eur * growth.cash.rate) / total) * 100;
}

async function loadGrowth() {
  if (view !== 'projection') return;
  const latest = await api('/api/growth');
  if (growth && $('ms-returns').contains(document.activeElement)) return;  // in use: prices come every minute and must not take a slider away
  growth = latest;
  Object.entries(calc.picks).forEach(([symbol, p]) => { const a = growth.assets.find((x) => x.symbol === symbol); if (!a || (p.years && !a.past[p.years])) delete calc.picks[symbol]; });
  drawReturns();
}

function drawReturns() {
  const el = $('ms-returns');
  el.hidden = !growth.assets.length;
  if (el.hidden) return;
  const open = el.querySelector('details')?.open, total = growthTotal(), tooNew = growth.assets.some((a) => a.market && a.past[1] && !a.past[3]);
  const row = (a, i) => {
    const past = Object.entries(a.past), rates = past.map(([, p]) => limited(p.rate) * 100).concat(a.rate * 100);
    const low = Math.min(0, Math.floor(Math.min(...rates) / 5) * 5), high = Math.max(20, Math.ceil(Math.max(...rates) / 5) * 5), at = (rate) => ((limited(rate) * 100 - low) / (high - low)) * 100;
    const chip = ([n, p]) => `<button type="button" data-years="${n}"><i style="background:${PAST_COLORS[n]}"></i>${yearsText(n)}: <b>${pct(p.rate)}</b></button>`, without = growth.periods.filter((n) => !a.past[n]);
    return `<div class="gr" data-asset="${i}"><label for="gr-${i}"><b>${esc(a.name)}</b> <span class="mut">${eur(a.value_eur)}</span></label><b class="gr-v"></b>
      <div class="gr-line"><div aria-hidden="true">${past.map(([n, p]) => `<i style="left:${at(p.rate)}%;background:${PAST_COLORS[n]}"></i>`).join('')}</div><input id="gr-${i}" type="range" min="${low}" max="${high}" step="0.5"></div>
      <div class="gr-chips">${past.map(chip).join('')}${without.length ? `<span class="mut">${a.market ? `No prices from ${without.join(', ')} ${without.at(-1) === 1 ? 'year' : 'years'} ago` : 'No market price'}</span>` : ''}</div>
      <div class="gr-from"><span class="mut"></span> <button type="button" class="link" data-settings>Use ${wholePct(a.general)} from my settings</button></div></div>`;
  };
  const cash = growth.cash.value_eur >= 1 ? `<div class="gr"><div><b>Cash accounts</b> <span class="mut" style="font-size:13px">${eur(growth.cash.value_eur)}</span></div><b class="gr-v">${pct(growth.cash.rate)}</b><div class="gr-from"><span class="mut">The return on cash in your settings</span> <a href="/settings#profile" style="text-decoration:underline">Change</a></div></div>` : '';
  const rows = growth.assets.map((a, i) => [a, row(a, i)]), small = rows.filter(([a]) => a.value_eur < total * SMALL_WEIGHT);
  el.innerHTML = `<div class="gr-head"><div><h2>Which return do I expect from each asset?</h2><p class="mut">The marks show what each period really brought a year (${term('cagr', 'CAGR')}). Tap a period, or drag to your own number.</p></div>
    <div class="gr-chips" role="group" aria-label="For all assets"><span class="mut">For all:</span>${growth.periods.map((n) => `<button type="button" data-all="${n}">${yearsText(n)}</button>`).join('')}<button type="button" data-all="0">Settings: ${wholePct(growth.general)}</button></div></div>
    <div class="gr-list">${rows.filter((r) => !small.includes(r)).map((r) => r[1]).join('')}${cash}</div>
    ${small.length ? `<details${open ? ' open' : ''}><summary>${count(small.length, 'small position')}, ${eur(small.reduce((t, [a]) => t + a.value_eur, 0))} together</summary><div class="gr-list">${small.map((r) => r[1]).join('')}</div></details>` : ''}
    <div class="gr-foot"><div id="gr-sum" aria-live="polite"></div><div class="actions"><button type="button" class="btn ghost" id="gr-undo">Undo</button><button type="button" class="btn" id="gr-save">Save</button></div></div><div id="gr-note" role="status" hidden></div>
    <p class="mut hint">Payouts are included as far as the app knows them. The past is no promise, and a short period depends more on luck.${tooNew ? ' An asset without a long history can use that of another one: open it on the Portfolio page and choose “Show under” in its settings, for example a Bitcoin ETP under Bitcoin.' : ''}</p>`;
  updateReturns();
}

// Only what depends on the choices, so that a slider can be dragged
function updateReturns() {
  if (!growth || !calc || $('ms-returns').hidden || !$('gr-sum')) return;
  document.querySelectorAll('#ms-returns .gr[data-asset]').forEach((el) => {
    const a = growth.assets[el.dataset.asset], rate = rateOf(a), years = chosenYears(a), own = chosenOwn(a), input = el.querySelector('input'), paid = years && a.past[years].payouts;
    el.querySelector('.gr-v').textContent = pct(rate);
    if (document.activeElement !== input || Math.abs(input.value - rate * 100) > 0.5) input.value = rate * 100;
    input.setAttribute('aria-valuetext', `${pct(rate)} a year`);
    el.querySelectorAll('[data-years]').forEach((b) => press(b, +b.dataset.years === years));
    el.querySelector('[data-settings]').hidden = bySettings(a);
    el.querySelector('.gr-from span').textContent = years ? `What the last ${yearsText(years)} brought a year${paid >= 0.0005 ? `, including ${pct(paid)} in payouts` : ''}${limited(a.past[years].rate) === a.past[years].rate ? '' : `. The projection counts ${pct(rate, 0)} at most`}`
      : own != null ? 'My own number' : bySettings(a) ? 'The return in your settings' : 'Average of different numbers for the positions shown under it';
  });
  document.querySelectorAll('#ms-returns [data-all]').forEach((b) => { const n = +b.dataset.all; press(b, growth.assets.every((a) => (n && a.past[n] ? chosenYears(a) === n : bySettings(a))) && (!n || growth.assets.some((a) => a.past[n]))); });
  const total = growthTotal(), average = averageReturn(), saved = state.summary.expected_return * 100, points = (v) => v.toFixed(1);
  const parts = growth.assets.map((a) => ({ a, weight: a.value_eur / total, points: ((a.value_eur * rateOf(a)) / total) * 100 })), top = [...parts].sort((x, y) => y.points - x.points)[0], worst = [...parts].sort((x, y) => x.points - y.points)[0];
  const note = worst.points <= -0.5 ? `${esc(worst.a.name)} costs ${points(-worst.points)} points.` : growth.assets.length > 1 && average > 0 && top.points > average * 0.4 && top.points / average > top.weight * 1.3 ? `${esc(top.a.name)} alone brings ${points(top.points)} of these ${points(average)} points, with ${pct(top.weight, 0)} of the value.` : '';
  $('gr-sum').innerHTML = `<b>${pct(average / 100)} a year</b> for all assets together, by their value${changedPicks() ? `. The saved choice gives ${pct(saved / 100)}` : ''}.${note ? ` ${note}` : ''}${calc.ret == null ? '' : ` <span class="mut">Now the slider under “More assumptions” counts instead, with ${pct(calc.ret / 100)}.</span>`}`;
  $('gr-save').hidden = $('gr-undo').hidden = !changedPicks();
}
const press = (button, on) => { button.classList.toggle('on', on); button.setAttribute('aria-pressed', on); };

function pickReturn(a, pick) {
  const same = pick.years ? pick.years === a.years : !a.years && !a.mixed && (pick.rate ?? null) === a.own;
  if (same) delete calc.picks[a.symbol]; else calc.picks[a.symbol] = { years: pick.years || null, rate: pick.rate ?? null };
  calc.ret = null;  // the choice counts again
  calc.market ??= 1;
}

$('ms-returns').addEventListener('input', (e) => {
  const el = e.target.closest('.gr');
  if (!el || !calc || !growth) return;
  pickReturn(growth.assets[el.dataset.asset], { rate: +e.target.value / 100 });
  planSoon();
});
$('ms-returns').addEventListener('click', async (e) => {
  const b = e.target.closest('button');
  if (!b || !calc || !growth || b.dataset.term) return;
  if (b.id === 'gr-save') return saveReturns();
  if (b.id === 'gr-undo') calc.picks = {};
  else if (b.dataset.all) growth.assets.forEach((a) => pickReturn(a, { years: a.past[b.dataset.all] ? +b.dataset.all : null }));
  else if (b.closest('.gr')) pickReturn(growth.assets[b.closest('.gr').dataset.asset], { years: +b.dataset.years || null });
  else return;
  say($('gr-note'), 'ok', '');
  planSoon();
});

async function saveReturns() {
  const body = Object.entries(calc.picks).map(([symbol, p]) => ({ symbol, ...p }));
  $('gr-save').disabled = true;
  say($('gr-note'), 'busy', 'Saving…');
  try {
    await api('/api/growth', { method: 'PUT', json: body });
    calc.picks = {};
    growth = null;  // so that it is drawn again
    await reload();
    say($('gr-note'), 'ok', 'Saved');
  } catch (err) {
    say($('gr-note'), 'err', err.message);
    if ($('gr-save')) $('gr-save').disabled = false;
  }
}
