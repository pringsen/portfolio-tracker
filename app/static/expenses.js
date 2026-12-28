// The Expenses page: what life costs against inflation, the three boxes, one expense in detail, and the stress test.
const STAGES = { Need: ['Needs', '#0B7A5E'], Want: ['Wants', '#C77F1E'], Fun: ['Fun', '#5B74D6'] };
const EVERY = { M: 'month', Q: 'quarter', H: 'half-year', Y: 'year' };
const CUT_PRESETS = [['Life as today', {}], ['No fun', { fun: 100 }], ['Needs only', { want: 100, fun: 100 }], ['Lost job in a crash', { want: 50, fun: 100, drop: 30 }]];
let costs = null, costFilter = '', openCost = null, addingTo = null, editingCost = false, removing = '';
let cut = { need: 0, want: 0, fun: 0, drop: 0, invest: true, ...CUT_PRESETS[3][1] }, stressTimer, stressRun = 0;

const swatch = (stage) => `<i class="ex-sw" style="background:${STAGES[stage][1]}"></i>`;
const thisMonth = () => new Date().toLocaleDateString('sv').slice(0, 7);
const costTone = (v) => (Math.abs(v) < 0.5 ? 'mut' : v > 0 ? 'neg' : 'pos');  // more than inflation is bad news
const amountOf = (text) => { const t = text.replace(/[€\s]/g, ''); return t === '' ? NaN : +(t.includes(',') ? t.replace(/\./g, '').replace(',', '.') : t); };
const exact = (v) => eur(v, Number.isInteger(v) ? 0 : 2);
const adds = (lists) => (lists.length ? lists[0].map((_, i) => lists.reduce((s, l) => s + l[i], 0)) : []);
const against = (d) => (Math.abs(d) < 0.5 ? 'In line with inflation' : `${eur(Math.abs(d))} a month ${d > 0 ? 'above' : 'below'} inflation`);
const EX_KEY = '<div class="a-key ex-key"><span><i></i>What you spend</span><span><i class="dash"></i>If it had only followed inflation</span></div>';

// Two lines by month: steps for what was spent, dashes for inflation. Months before the first cost stay empty.
function costChart(el, items, height, tickCount) {
  const from = items.length ? Math.min(...items.map((e) => e.spent.findIndex((v) => v > 0)).filter((i) => i >= 0)) : Infinity;
  const months = costs.months.slice(from).map(dayMs), spent = adds(items.map((e) => e.spent.slice(from))), model = adds(items.map((e) => e.model.slice(from)));
  if (months.length < 2) { el.innerHTML = '<div class="empty">The line starts when there are two months. Add earlier values to see the past.</div>'; return; }
  const all = [...spent, ...model], min = Math.min(...all), max = Math.max(...all), room = Math.max(max - min, max * 0.02, 1) * 0.12;
  const lo = Math.max(min - room, 0), hi = max + room, n = months.length - 1, X = (i) => (i / n) * 100, Y = (v) => 100 - ((v - lo) / (hi - lo)) * 100;
  const steps = spent.map((v, i) => (i ? `H${X(i) * 10}V${Y(v)}` : `M0,${Y(v)}`)).join(''), line = 'M' + model.map((v, i) => `${X(i) * 10},${Y(v)}`).join('L');
  const month = (i, opts = { month: 'short', year: 'numeric' }) => dayText(months[i], opts), marks = [...new Set((n < 4 ? [0, 1] : tickCount < 3 ? [0, 0.5, 1] : [0, 1 / 3, 2 / 3, 1]).map((f) => Math.round(f * n)))];
  const ticks = niceTicks(lo, hi, tickCount), digits = ticks.length > 1 && ticks[1] - ticks[0] < 1 ? 2 : 0;
  el.innerHTML = `<div class="pc"><div class="pc-plot" style="height:${height}px">${ticks.map((t) => `<i style="top:${Y(t)}%"></i>`).join('')}
    <svg viewBox="0 0 1000 100" preserveAspectRatio="none" role="img" aria-label="${month(0)}: ${eur(spent[0])} a month. Now: ${eur(spent[n])}, with inflation only ${eur(model[n])}."><path d="${line}" fill="none" stroke="#5B6170" stroke-width="2" stroke-dasharray="6 5" vector-effect="non-scaling-stroke"/><path d="${steps}" fill="none" stroke="#15171C" stroke-width="2.5" vector-effect="non-scaling-stroke"/></svg>
    <div class="pc-hover" hidden><div class="pc-line"></div><div class="pc-tip"></div></div></div>
    <div class="pc-y">${ticks.map((t) => `<span style="top:${Y(t)}%">${eur(t, digits)}</span>`).join('')}</div></div>
    <div class="pc-x">${marks.map((i) => `<span style="left:${X(i)}%;transform:translateX(${-X(i)}%)">${month(i)}</span>`).join('')}</div>`;
  const plot = el.querySelector('.pc-plot'), hover = el.querySelector('.pc-hover');
  plot.addEventListener('pointermove', (e) => {
    const box = plot.getBoundingClientRect(), i = Math.max(0, Math.min(n, Math.round(((e.clientX - box.left) / box.width) * n))), left = X(i);
    hover.hidden = false;
    hover.children[0].style.left = left + '%';
    hover.children[1].style.cssText = left > 50 ? `right:calc(${100 - left}% + 10px)` : `left:calc(${left}% + 10px)`;
    hover.children[1].innerHTML = `<b>${eur(spent[i])}</b>${eur(model[i])} with inflation only<br>${signed(spent[i] - model[i])}, ${month(i)}`;
  });
  plot.addEventListener('pointerleave', () => { hover.hidden = true; });
}

function expensesHeadline() {
  if (!costs?.expenses.length) return ['Expenses', 'Enter what your life costs. The app keeps the history and compares it with inflation.'];
  const gap = costs.monthly_total_eur - costs.inflation_only_eur;
  return [`You spend ${eur(costs.monthly_total_eur)} a month`, Math.abs(gap) < 0.5 ? 'As much as if every expense had only followed inflation.' : `That is ${eur(Math.abs(gap))} a month ${gap > 0 ? 'more' : 'less'} than if every expense had only followed inflation.`];
}

async function loadExpenses() {
  if (view !== 'expenses') return;
  costs = await api('/api/expenses/overview');
  if (!costs.expenses.some((e) => e.id === openCost)) openCost = null;
  renderHeadline();
  renderExpenses();
  await Promise.all([runStress(), loadSpending()]);
}

function renderExpenses() {
  const list = costs.expenses, any = list.length > 0, c = costs.cpi;
  ['ex-figures', 'ex-chart-card', 'ex-stress'].forEach((id) => { $(id).hidden = !any; });
  $('ex-import').open = !any;
  if (any) {
    const need = list.filter((e) => e.stage === 'Need').reduce((s, e) => s + e.monthly_share_eur, 0), total = costs.monthly_total_eur;
    $('ex-figures').innerHTML = figure(term('owninflation', 'Your own inflation'), costs.own_inflation == null ? '–' : signedPct(costs.own_inflation), costs.own_inflation == null ? 'needs values from 12 months ago' : 'same expenses, last 12 months', costs.own_inflation > c.last_12_months + 0.0005 ? 'neg' : '')
      + figure('Austrian inflation', signedPct(c.last_12_months), `CPI, last 12 months to ${monthText(c.last_month)}`)
      + figure('Needs only', eur(need), total ? `per month, ${pct(need / total, 0)} of what you spend` : 'per month')
      + figure(`In a year at ${pct(c.assumed, 2)} inflation`, eur(total * (1 + c.assumed)), 'per month, your assumption in <a href="/settings">Settings</a>');
    renderCostChart();
  }
  renderBoxes();
  renderCost();
}

function renderCostChart() {
  const c = costs.cpi, late = costs.months.at(-1) > c.last_month;
  $('ex-filter').innerHTML = [['', 'All'], ...Object.entries(STAGES).map(([k, [name]]) => [k, name])].map(([k, name]) => `<button type="button" data-stage="${k}" aria-pressed="${k === costFilter}">${k ? swatch(k) : ''}${name}</button>`).join('');
  costChart($('ex-chart'), costs.expenses.filter((e) => !costFilter || e.stage === costFilter), 240, 4);
  $('ex-cpi').textContent = `Inflation: consumer price index of Statistik Austria${late ? ` until ${monthText(c.last_month)}, then your assumption of ${pct(c.assumed, 2)} a year` : ''}. All amounts are your own share, per month.`;
}

function costRow(e) {
  const d = e.monthly_share_eur - e.inflation_only_eur, open = e.id === openCost;
  const sub = e.cost_eur ? `${exact(e.cost_eur)} / ${EVERY[e.frequency]}${e.share < 1 ? `, your share ${trimmed(e.share * 100)}%` : ''}, ${e.since > today() ? 'from' : 'since'} ${monthText(e.since)}` : `ended in ${monthText(e.since)}`;
  return `<button type="button" class="ex-row" data-cost="${e.id}" aria-expanded="${open}"><span><b>${esc(e.position)}</b><span class="mut">${sub}</span></span><span class="r">${eur(e.monthly_share_eur)}${e.monthly_share_eur ? `<span class="${costTone(d)}">${signed(d)}</span>` : ''}</span></button>`;
}

function renderBoxes() {
  $('ex-boxes').innerHTML = Object.entries(STAGES).map(([stage, [name]]) => {
    const list = costs.expenses.filter((e) => e.stage === stage), now = list.reduce((s, e) => s + e.monthly_share_eur, 0), model = list.reduce((s, e) => s + e.inflation_only_eur, 0);
    return `<section class="card ex-box"><div class="ex-top"><h2>${swatch(stage)}${name}</h2><span class="ex-sum">${eur(now)}</span></div><p class="mut">${list.length ? against(now - model) : { Need: 'What you can’t do without, such as rent and groceries', Want: 'Useful, but you could live without it', Fun: 'What you would cut first' }[stage]}</p>
      ${list.length ? `<div data-chart="${stage}"></div>` : ''}<div>${list.map(costRow).join('')}</div><button type="button" class="btn ghost" data-add="${stage}">Add to ${name.toLowerCase()}</button></section>`;
  }).join('');
  document.querySelectorAll('#ex-boxes [data-chart]').forEach((el) => costChart(el, costs.expenses.filter((e) => e.stage === el.dataset.chart), 92, 2));
}

// ---- One expense, or a new one ----
const everySelect = (on) => `<label>Every<select id="x-every">${Object.entries(EVERY).map(([k, name]) => `<option value="${k}"${k === on ? ' selected' : ''}>${name[0].toUpperCase()}${name.slice(1)}</option>`).join('')}</select></label>`;
const stageSelect = (on) => `<label>Priority<select id="x-stage">${Object.entries(STAGES).map(([k, [name]]) => `<option value="${k}"${k === on ? ' selected' : ''}>${name}</option>`).join('')}</select></label>`;
const monthField = () => `<label>Valid from<input id="x-month" type="month" min="${costs.cpi.first_month.slice(0, 7)}" value="${thisMonth()}" placeholder="YYYY-MM" pattern="\\d{4}-\\d{2}"></label>`;
const textField = (id, label, value, more = '') => `<label>${label}<input id="x-${id}" type="text" value="${esc(value)}" ${more}></label>`;
const nameFields = (e, stage) => `${textField('name', 'Name', e?.position ?? '', 'maxlength="64" required')}<div class="ex-two">${stageSelect(stage)}${textField('share', 'Your share, %', trimmed((e?.share ?? 1) * 100), 'inputmode="decimal"')}</div>`;

function historyRows(e) {
  return [...e.values].reverse().map((v, i, all) => {
    const first = i === all.length - 1, why = !v.cost_eur ? 'Ended' : first ? 'First value' : { CHOICE: 'My choice', BANK: 'From your bank' }[v.reason] || 'Price changed';
    return `<div class="kv"><span>${monthText(v.start_on)}${v.start_on > today() ? ' <span class="chip">planned</span>' : ''}<span class="mut">${why}</span></span><span class="r">${v.cost_eur ? `${exact(v.cost_eur)} / ${EVERY[v.frequency]}` : '–'}${v.change == null ? '' : `<span class="mut">${signedPct(v.change)}, inflation ${signedPct(v.inflation)}</span>`}${all.length > 1 ? `<span><button type="button" class="link" data-value="${v.id}">Remove</button></span>` : ''}</span></div>`;
  }).join('');
}

function renderCost() {
  const el = $('ex-detail'), e = costs.expenses.find((x) => x.id === openCost);
  el.hidden = !e && !addingTo;
  removing = '';
  if (addingTo) {
    el.innerHTML = `<h2>Add an expense</h2><p class="mut hint">Enter it the way you pay it. If you know what it used to cost, start with the earliest value and add the later ones afterwards.</p>
      <form id="ex-form" class="ex-form" data-kind="add" novalidate>${nameFields(null, addingTo)}<div class="ex-two">${textField('cost', 'Amount in €, in total', '', 'inputmode="decimal"')}${everySelect('M')}</div>${monthField()}
      <div id="ex-note" role="status" hidden></div><div class="actions"><button class="btn">Add expense</button><button type="button" class="link" data-close-cost>Cancel</button></div></form>`;
    return;
  }
  if (!e) { el.innerHTML = ''; return; }
  const last = [...e.values].reverse().find((v) => v.cost_eur);
  el.innerHTML = `<div class="ex-three"><div><div class="ex-top"><h2>${esc(e.position)}</h2><button type="button" class="dlg-x" data-close-cost aria-label="Close">×</button></div>
      <p class="mut hint">${STAGES[e.stage][0]}. ${e.monthly_share_eur ? against(e.monthly_share_eur - e.inflation_only_eur) : 'Costs nothing now'}</p><div id="ex-line"></div>${EX_KEY}
      ${editingCost ? `<form id="ex-form-edit" class="ex-form" data-kind="edit" novalidate>${nameFields(e, e.stage)}<p class="mut hint" style="margin:0">These count for the whole history.</p><div id="ex-note-edit" role="status" hidden></div><div class="actions"><button class="btn small">Save</button><button type="button" class="link" data-edit>Cancel</button></div></form>`
        : '<div class="actions"><button type="button" class="link" data-edit>Change name, priority or share</button><button type="button" class="link" data-remove>Remove this expense</button></div>'}</div>
    <div><h3>History</h3>${historyRows(e)}</div>
    <div><h3>Enter a new or earlier value</h3><form id="ex-form" class="ex-form" data-kind="value" novalidate><div class="ex-two">${textField('cost', 'Amount in €, in total', '', `inputmode="decimal" placeholder="${last.cost_eur}"`)}${everySelect(last.frequency)}</div>${monthField()}
      <fieldset class="ex-why"><legend>Why did it change?</legend><label><input type="radio" name="x-why" value="PRICE" checked> The price changed</label><label><input type="radio" name="x-why" value="CHOICE"> My choice</label></fieldset>
      <div id="ex-note" role="status" hidden></div><div class="actions"><button class="btn">Save value</button><button type="button" class="link" data-end>It ends in this month</button></div></form></div></div>`;
  costChart($('ex-line'), [e], 100, 2);
}

function showCost() { renderBoxes(); renderCost(); }

// Send a change, then show everything anew: the projection depends on the expenses, too
async function changeCost(path, method, json, note = $('ex-note')) {
  try {
    const r = await api('/api/expenses' + path, { method, ...(json && { json }) });
    if (json && !path) openCost = r.id;
    addingTo = null; editingCost = false;
    await Promise.all([loadExpenses(), loadSummary()]);
    await loadPlan();
  } catch (err) { if (note?.isConnected) say(note, 'err', err.message); else throw err; }
}

$('ex-boxes').addEventListener('click', (e) => {
  const row = e.target.closest('[data-cost]'), add = e.target.closest('[data-add]');
  if (row) { openCost = +row.dataset.cost === openCost ? null : +row.dataset.cost; addingTo = null; } else if (add) { addingTo = add.dataset.add; openCost = null; } else return;
  editingCost = false;
  showCost();
  if (!$('ex-detail').hidden) $('ex-detail').scrollIntoView({ block: 'nearest', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  if (add) $('x-name').focus({ preventScroll: true });
  if (row) document.querySelector(`#ex-boxes [data-cost="${row.dataset.cost}"]`)?.focus({ preventScroll: true });
});

$('ex-detail').addEventListener('click', (e) => {
  const b = e.target.closest('button'); if (!b) return;
  if ('closeCost' in b.dataset) { openCost = addingTo = null; showCost(); }
  else if ('edit' in b.dataset) { editingCost = !editingCost; renderCost(); }
  else if ('end' in b.dataset) changeCost(`/${openCost}/values`, 'POST', { cost_eur: 0, start_on: $('x-month').value, reason: 'CHOICE' });
  else if ('remove' in b.dataset || b.dataset.value) {
    const what = b.dataset.value ? `/${openCost}/values/${b.dataset.value}` : `/${openCost}`;
    if (removing !== what) { renderRemoveButtons(b, what); return; }
    changeCost(what, 'DELETE');
  }
});
// The first tap asks, the second one removes
function renderRemoveButtons(button, what) {
  document.querySelectorAll('#ex-detail .sure').forEach((b) => { b.classList.remove('sure'); b.textContent = b.dataset.before; });
  button.dataset.before = button.textContent; button.classList.add('sure');
  button.textContent = button.dataset.value ? 'Really remove?' : 'Really remove it and its history?';
  removing = what;
}

$('ex-detail').addEventListener('submit', (e) => {
  e.preventDefault();
  const form = e.target, kind = form.dataset.kind, get = (id) => form.querySelector('#x-' + id)?.value.trim(), note = kind === 'edit' ? $('ex-note-edit') : $('ex-note');
  const cost = kind === 'edit' ? null : amountOf(get('cost')), share = kind === 'value' ? null : amountOf(get('share')) / 100;
  if (kind !== 'value' && !get('name')) return say(note, 'err', 'Give the expense a name.');
  if (kind !== 'value' && !(share > 0 && share <= 1)) return say(note, 'err', 'Your share must be above 0% and at most 100%.');
  if (kind !== 'edit' && !(cost > 0)) return say(note, 'err', 'Enter an amount above 0.');
  if (kind !== 'edit' && !get('month')) return say(note, 'err', 'Choose the month from which this is valid.');
  const about = { position: get('name'), stage: get('stage'), share }, value = { cost_eur: cost, frequency: get('every'), start_on: get('month') };
  if (kind === 'add') return changeCost('', 'POST', { ...about, ...value }, note);
  if (kind === 'value') return changeCost(`/${openCost}/values`, 'POST', { ...value, reason: form.querySelector('[name="x-why"]:checked').value }, note);
  return changeCost(`/${openCost}`, 'PUT', { ...about, category: costs.expenses.find((x) => x.id === openCost).category }, note);
});

$('ex-filter').addEventListener('click', (e) => { const b = e.target.closest('[data-stage]'); if (b) { costFilter = b.dataset.stage; renderCostChart(); } });

$('ex-import-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const file = $('ex-file').files[0], note = $('ex-import-note'); if (!file) return say(note, 'err', 'Choose a file.');
  const fd = new FormData(); fd.append('file', file);
  say(note, 'busy', 'Importing…');
  try {
    const r = await api('/api/expenses/import?' + new URLSearchParams({ start_on: $('ex-from').value }), { method: 'POST', body: fd });
    await Promise.all([loadExpenses(), loadSummary()]);
    await loadPlan();
    $('ex-import').open = true;
    say(note, 'ok', `${r.added} added${r.already_there ? `, ${r.already_there} left out because an expense with that name is already there` : ''}.`);
  } catch (err) { say(note, 'err', err.message); }
});

// ---- Stress test ----
const lastsText = (months, horizon) => (months == null ? `Over ${horizon} years` : months < 24 ? `${months} month${months === 1 ? '' : 's'}` : `${(months / 12).toFixed(1)} years`);

function renderCutControls() {
  $('cut-presets').innerHTML = CUT_PRESETS.map(([name, set], i) => `<button type="button" data-i="${i}" class="${['need', 'want', 'fun', 'drop'].every((k) => cut[k] === (set[k] || 0)) ? 'on' : ''}">${name}</button>`).join('');
  ['fun', 'want', 'need', 'drop'].forEach((k) => { $('cut-' + k).value = cut[k]; $('cut-v-' + k).textContent = cut[k] + '%'; });
}

async function runStress() {
  if (!costs?.expenses.length) return;
  renderCutControls();
  const run = ++stressRun, r = await api('/api/stress?' + new URLSearchParams({ need: cut.need / 100, want: cut.want / 100, fun: cut.fun / 100, drop: cut.drop / 100, invest: cut.invest }));
  if (run !== stressRun) return;  // a slider moved on
  const { today: now, test } = r, lasts = (x) => lastsText(x.lasts_months, r.horizon_years), year = (x) => x.freedom_year || `not by ${x.last_year}`, need = (x) => (x.capital_needed_eur == null ? 'none is enough' : eur(Math.round(x.capital_needed_eur / 1000) * 1000));
  $('stress-title').textContent = `Without income, your money would last ${lasts(test).replace('Over', 'over')}`;
  $('stress-sub').textContent = `On ${eur(test.monthly_eur)} a month instead of ${eur(now.monthly_eur)}${cut.drop ? `, after your portfolio falls by ${cut.drop}%` : ''}.`;
  const most = Math.max(now.monthly_eur, 1), bar = (name, x) => `<div class="ex-bar"><div><span>${name}</span><b>${eur(x.monthly_eur)}</b></div><div>${Object.entries(x.by_stage).filter(([, v]) => v > 0).map(([k, v]) => `<i style="width:${(v / most) * 100}%;background:${STAGES[k][1]}"></i>`).join('')}</div></div>`;
  $('stress-bars').innerHTML = bar('Today', now) + bar('Stress test', test) + `<div class="ex-legend">${Object.keys(STAGES).map((k) => `<span>${swatch(k)}${STAGES[k][0]}: ${eur(now.by_stage[k])} today, ${eur(test.by_stage[k])} in the test</span>`).join('')}</div>`;
  $('stress-figures').innerHTML = figure(term('runway', 'Without income, money lasts'), lasts(test), `today ${lasts(now).toLowerCase()}`) + figure(term('independence', 'With income, independent in'), year(test), `today ${year(now)}`) + figure(term('requirement'), need(test), `today ${need(now)}`);
  // 15 years, or longer if the money lasts longer. The server sends a point per quarter and stops when nothing is left.
  const longest = Math.max(now.left.length, test.left.length) - 1, years = Math.min(Math.max(15, Math.ceil(longest / 20) * 5), 30), line = (x) => Array.from({ length: years * 4 + 1 }, (_, i) => x.left[i] ?? 0);
  $('stress-chart').innerHTML = lineChart([{ values: line(now), color: '#5B6170', dash: true }, { values: line(test), color: '#15171C', width: 2.5 }], { height: 130, money: true, label: `Money left without income: ${lasts(test)} in the stress test, ${lasts(now)} with life as today`, labels: [0, 1, 2, 3].map((k) => ({ i: Math.round((k / 3) * years * 4), text: k ? `${Math.round((k / 3) * years)} years` : 'Today' })) });
}

$('cut-presets').addEventListener('click', (e) => {
  const p = CUT_PRESETS[e.target.dataset.i]; if (!p) return;
  cut = { need: 0, want: 0, fun: 0, drop: 0, invest: cut.invest, ...p[1] };
  runStress();
});
['need', 'want', 'fun', 'drop'].forEach((k) => $('cut-' + k).addEventListener('input', (e) => { cut[k] = +e.target.value; renderCutControls(); clearTimeout(stressTimer); stressTimer = setTimeout(runStress, 120); }));
$('cut-invest').addEventListener('change', (e) => { cut.invest = e.target.checked; runStress(); });
$('ex-from').value = thisMonth();
