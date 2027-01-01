// The calculator of the Projection page. My scenario: the steps to a paid life and the freedom level over the years.
// Stress test: how long the money lasts without income. Both use the same cuts.
const MARKETS = [['Pessimistic', -2, 0], ['Base case', 0, 0], ['Optimistic', 2, 0], ['Crash first', 0, 0.3]];  // points of return, fall right now
const PLAN_STEPS = { need: ['Needs paid', '#5FB79C'], want: ['Needs and wants', '#E0A85C'], all: ['Everything paid', '#9AABEF'] };
const PLAN_SLIDERS = ['goal', 'vol', 'need', 'want', 'fun', 'ret', 'inf', 'sav'], PLAN_CHECKS = { invest: 'c-invest', until: 'c-until', yearly: 'c-tax' };
const DAYS_OF_MONTH = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31], GOAL_KEY = 'goal-year';
const CUT_PRESETS = [['Life as today', {}], ['No fun', { fun: 100 }], ['Needs only', { want: 100, fun: 100 }], ['Lost job in a crash', { want: 50, fun: 100, drop: 30 }]], CUTS = ['need', 'want', 'fun', 'drop'];
let planMode = location.hash === '#stress' ? 'stress' : 'plan';
let calc = null, planRun = 0, planTimer;

const keepGoal = (year) => { try { localStorage.setItem(GOAL_KEY, year); } catch { /* not allowed: the goal is forgotten */ } };
const keptGoal = () => { try { return +localStorage.getItem(GOAL_KEY) || null; } catch { return null; } };
// What isn't changed yet (null) comes from the settings and the portfolio
const startCalc = () => ({ goal: keptGoal(), market: 1, need: 0, want: 0, fun: 0, drop: 0, invest: true, until: false, ret: null, vol: null, inf: null, sav: null, yearly: false, picks: {} });
const baseReturn = () => averageReturn();  // with what is chosen for each asset, see returns.js
const returnOf = (c) => c.ret ?? Math.min(Math.max(baseReturn() + MARKETS[c.market][1], -50), 100);
const shockOf = (c) => (c.market == null ? 0 : MARKETS[c.market][2]);

const count = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const monthsText = (m) => (m == null ? 'not reached' : m <= 0 ? 'no change' : [m >= 12 && count(Math.floor(m / 12), 'year'), m % 12 && count(m % 12, 'month')].filter(Boolean).join(' '));
const in100 = (share) => `${Math.round(share * 100)} in 100`;

function renderPlanControls(r) {
  const c = calc, start = plan.scenario.start_year, value = { goal: c.goal ?? r?.goal_year ?? start + 1, vol: c.vol ?? plan.range.volatility * 100, need: c.need, want: c.want, fun: c.fun, ret: returnOf(c), inf: c.inf ?? +settings.inflation * 100, sav: c.sav ?? +settings.monthly_savings };
  $('c-goal').min = start + 1; $('c-goal').max = plan.rows.at(-1).year;
  $('c-sav').max = Math.max(3000, value.sav);
  $('c-ret').min = Math.min(2, Math.floor(value.ret)); $('c-ret').max = Math.max(14, Math.ceil(value.ret));
  PLAN_SLIDERS.forEach((k) => ($('c-' + k).value = value[k]));
  Object.entries(PLAN_CHECKS).forEach(([k, id]) => ($(id).checked = c[k]));
  $('presets').innerHTML = MARKETS.map(([name, points, fall], i) => `<button type="button" data-market="${i}" aria-pressed="${i === c.market}" class="${i === c.market ? 'on' : ''}">${name}<br><small>${fall ? `−${fall * 100}% now, then ` : ''}${wholePct((baseReturn() + points) / 100)}${fall ? '' : ' a year'}</small></button>`).join('');
  const show = (k, text) => { $('v-' + k).textContent = text; $('c-' + k).setAttribute('aria-valuetext', text); };
  show('goal', `${value.goal}, age ${value.goal - plan.scenario.birth_year}`);
  show('vol', '±' + Math.round(value.vol) + '%'); show('ret', value.ret.toFixed(1) + '%'); show('inf', value.inf.toFixed(2) + '%'); show('sav', eur(value.sav) + ' a month');
  updateReturns();
  if (!r) return;
  for (const [stage, x] of Object.entries(r.by_stage)) showCut(stage, x.today);
  $('c-empty').hidden = !r.placeholder;
  const own = Math.abs(state.summary.expected_return - settings.expected_return) > 1e-9;
  $('calc-note').textContent = `${own && !changedPicks() ? `Your assets are expected to return ${pct(state.summary.expected_return)} on average · ` : ''}Effective tax rate ${pct(+settings.tax_on_yield)}${+settings.pension_monthly_net && settings.pension_start_year ? ` · pension ${eur(+settings.pension_monthly_net)} net a month from ${settings.pension_start_year}` : ''}${r.left_out_eur ? ` · ${eur(r.left_out_eur)} of physical assets left out` : ''}`;
}

function showCut(stage, today) {
  const k = stage.toLowerCase(), by = calc[k], text = by ? `−${by}%, ${eur(today * (1 - by / 100))}` : `as today, ${eur(today)}`;
  $('c-' + k).parentElement.hidden = !today;
  $('v-' + k).textContent = text; $('c-' + k).setAttribute('aria-valuetext', text);
}

async function updatePlan() {
  if (view !== 'projection') return;
  calc ??= startCalc();
  document.querySelector('[data-view=projection]').dataset.mode = planMode;
  document.querySelectorAll('#plan-mode button').forEach((b) => { const on = b.dataset.mode === planMode; b.classList.toggle('on', on); b.setAttribute('aria-pressed', on); });
  await (planMode === 'stress' ? runStress() : runPlan());
}

async function runPlan() {
  const c = calc, run = ++planRun, q = new URLSearchParams({ need: c.need / 100, want: c.want / 100, fun: c.fun / 100, invest: c.invest, until_independent: c.until, expected_return: returnOf(c) / 100, shock: shockOf(c), tax_yearly: c.yearly });
  if (c.goal) q.set('goal_year', c.goal);
  if (c.vol != null) q.set('volatility', c.vol / 100);
  if (c.inf != null) q.set('inflation', c.inf / 100);
  if (c.sav != null) q.set('monthly_savings', c.sav);
  const r = await api('/api/scenario?' + q);
  if (run !== planRun) return;  // a slider moved on
  renderPlanControls(r);
  renderPaidDays(r);
  renderMilestones(r);
  renderTiles(r);
  renderLevel(r);
}

// The part of the year that the capital already pays, from 1 January on
function renderPaidDays({ test, today: now }) {
  const daysOf = (x) => Math.min(Math.floor(x.funded_ratio_today * 365), 365), days = daysOf(test), before = daysOf(now), names = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ');
  const until = new Date(2025, 0, Math.max(days, 1)).toLocaleDateString('en-GB', { day: 'numeric', month: 'long' }), same = days === before ? '' : ` Living as today it is ${count(before, 'day')}.`;
  $('ms-days').textContent = days >= 365 ? 'Your capital pays for the whole year' : `Your capital pays for ${count(days, 'day')} a year`;
  $('ms-days-sub').textContent = (days >= 365 ? 'You are financially independent.' : days ? `From 1 January to ${until} your life would be paid for, for good.` : 'Not a full day yet.') + same;
  let left = days;
  $('ms-year').innerHTML = DAYS_OF_MONTH.map((n, i) => { const on = Math.max(0, Math.min(left, n)); left -= n; return `<div><i><b style="width:${(on / n) * 100}%"></b></i>${names[i]}</div>`; }).join('');
}

function renderMilestones(r) {
  const start = r.scenario.start_year, span = r.last_year - start, at = (year) => ((year - start) / span) * 100, goal = r.goal_year - start;
  const row = (name, sub, color, [from, middle, to], old, chance) => `<div class="ms-row"><div><b>${name}</b><span>${sub}</span></div>
    <div class="ms-line"><i class="base"></i>${from ? `<i class="bar" style="left:${at(from)}%;width:${at(to || r.last_year) - at(from)}%;background:${color}"></i>` : ''}${old ? `<i class="old" style="left:${at(old)}%"></i>` : ''}${middle ? `<i class="mid" style="left:${at(middle)}%"></i>` : ''}<i class="goal" style="left:${at(r.goal_year)}%"></i></div>
    <div class="r"><b>${middle || `after ${r.last_year}`}</b><span>${chance}</span></div></div>`;
  const all = r.test.steps.all.years, ticks = [0, 1, 2, 3, 4].map((i) => Math.round(start + (span * i) / 4));
  $('ms-steps').innerHTML = `<div class="a-key"><span><i class="band"></i>From “markets do well” to “fairly safe”</span><span><i style="border-color:var(--ink)"></i>Middle future</span><span><i class="dash"></i>Middle, life as today</span><span><i style="border-color:#C2571A"></i>Your goal</span></div>`
    + Object.entries(r.test.steps).map(([k, s]) => row(PLAN_STEPS[k][0], `${eur(s.monthly_cost)} a month`, PLAN_STEPS[k][1], [s.years[25], s.years[50], s.years[70]], r.today.steps[k].years[50], in100(s.enough[goal]))).join('')
    + row('Very safe', 'Everything, in 9 of 10 futures', '#C9CCD3', [all[70], all[90], all[90]], r.today.steps.all.years[90], '')
    + `<div class="ms-row ms-axis" aria-hidden="true"><div></div><div>${ticks.map((y) => `<span>${y}</span>`).join('')}</div><div></div></div>
    <p class="mut hint" style="margin:10px 0 0">Under each year: the chance that this step is reached in ${r.goal_year}.${+settings.pension_monthly_net && settings.pension_start_year ? ` Your pension counts from ${settings.pension_start_year}.` : ''}</p>`;
}

function renderTiles(r) {
  const { test, today: now } = r, tile = (name, value, before, text) => `<div class="card"><div>${name}</div><div class="ms-v">${value}</div><div class="mut">${before} as today</div><p class="mut">${text}</p></div>`;
  const stop = (x) => (!x.monthly_savings ? 'no savings yet' : x.stop_saving == null ? `not by ${r.goal_year}` : x.stop_saving <= r.scenario.start_year ? 'now' : x.stop_saving);
  $('ms-tiles').innerHTML = tile(term('lasting', `Money lasts to ${r.last_age}`), in100(test.lasts_at_goal), in100(now.lasts_at_goal), `If you stop working in ${r.goal_year}, bad years included.`)
    + tile(term('coasting', 'You can stop saving'), stop(test), stop(now), `And still be free in ${r.goal_year}, with the same return every year.`)
    + tile('What €100 less a month buys', monthsText(test.hundred_months), monthsText(now.hundred_months), 'How much earlier you are free, if you invest them.')
    + tile('What a crash costs', monthsText(test.crash_months), monthsText(now.crash_months), 'How much later you are free if markets fall 30% now.');
}

function renderLevel(r) {
  const { test, today: now } = r, years = test.levels[50].length, top = 1.75, below = (v) => v.map((x, i) => (x > top && v[i - 1] > top ? null : x)), start = r.scenario.start_year, goal = r.goal_year - start;
  const pension = r.scenario.pension_monthly_net && r.scenario.pension_start_year ? r.scenario.pension_start_year - start : -1, labels = [{ i: 0, text: String(start) }, { i: years - 1, text: String(r.last_year) }], marks = [{ i: goal, color: '#C2571A' }];
  if (goal > 4 && goal < years - 5) labels.push({ i: goal, text: String(r.goal_year), style: 'color:#C2571A;font-weight:600' });
  if (pension > 0 && pension < years) { marks.push({ i: pension, color: '#8A8F99', dash: true }); labels.push({ i: pension, text: 'pension', style: 'top:14px' }); }
  $('f-chart').innerHTML = `<div class="a-key"><span><i></i>Middle future</span><span><i class="band"></i>Half of all futures</span><span><i class="band wide"></i>8 in 10 futures</span><span><i class="dash"></i>Middle, life as today</span><span><i style="border-color:#C2571A"></i>Your goal</span></div>`
    + lineChart([{ values: Array(years).fill(1), color: '#15171C', width: 1 }, { values: below(now.levels[50]), color: '#5B6170', dash: true }, { values: below(test.levels[50]), color: '#1F6F5C', width: 3 }],
      { max: top, tick: (v) => pct(v, 0), height: 300, marks, labels, bands: [{ low: test.levels[10], high: test.levels[90], color: '#E3EDE8' }, { low: test.levels[25], high: test.levels[75], color: '#BBD6CC' }], label: 'Freedom level year by year: the middle future, half of all futures and 8 in 10 futures. 100% is financial independence' });
  const year = (x, chance) => x.steps.all.years[chance] || `after ${r.last_year}`, cell = (name, chance) => figure(name, year(test, chance), `${year(now, chance)} as today`);
  $('f-range').innerHTML = cell('If markets do well', 25) + cell('Middle', 50) + cell('Fairly safe', 70) + cell('Very safe', 90);
  $('f-figures').innerHTML = figure(term('funded', 'Freedom level today'), pct(test.funded_ratio_today, 0), `${pct(now.funded_ratio_today, 0)} as today`) + figure(term('requirement'), test.capital_needed_today == null ? 'none is enough' : eur(test.capital_needed_today), `you have ${eur(test.available_eur)}`)
    + figure(term('shortfall'), eur(test.monthly_gap_today), 'after tax and inflation') + figure('Goes into investments', `${eur(test.monthly_savings)} a month`, `${eur(now.monthly_savings)} as today`) + figure(term('realnet'), pct(test.real_net_return), `from ${wholePct(r.scenario.expected_return)} before tax and inflation`);
}

// ---- Stress test ----
const lastsText = (months, horizon) => (months == null ? `Over ${horizon} years` : months < 24 ? `${months} month${months === 1 ? '' : 's'}` : `${(months / 12).toFixed(1)} years`);

function renderStressControls() {
  $('cut-presets').innerHTML = CUT_PRESETS.map(([name, set], i) => { const on = CUTS.every((k) => calc[k] === (set[k] || 0)); return `<button type="button" data-i="${i}" aria-pressed="${on}" class="${on ? 'on' : ''}">${name}</button>`; }).join('');
  CUTS.forEach((k) => { $('c-' + k).value = calc[k]; });
  $('c-invest').checked = calc.invest;
  $('v-drop').textContent = calc.drop + '%';
}

async function runStress() {
  const c = calc, none = !state.summary.monthly_cost_eur;
  renderStressControls();
  $('stress-left').hidden = none;
  if (none) { $('stress-title').textContent = 'Enter your expenses first'; $('stress-sub').innerHTML = 'The test needs to know <a href="/expenses" style="text-decoration:underline">what your life costs</a>.'; return; }
  const run = ++planRun, r = await api('/api/stress?' + new URLSearchParams({ need: c.need / 100, want: c.want / 100, fun: c.fun / 100, drop: c.drop / 100, invest: c.invest }));
  if (run !== planRun) return;  // a slider moved on
  const { today: now, test } = r, lasts = (x) => lastsText(x.lasts_months, r.horizon_years), year = (x) => x.freedom_year || `not by ${x.last_year}`, need = (x) => (x.capital_needed_eur == null ? 'none is enough' : eur(Math.round(x.capital_needed_eur / 1000) * 1000));
  Object.entries(now.by_stage).forEach(([stage, today]) => showCut(stage, today));
  $('stress-title').textContent = `Without income, your money would last ${lasts(test).replace('Over', 'over')}`;
  $('stress-sub').textContent = `On ${eur(test.monthly_eur)} a month instead of ${eur(now.monthly_eur)}${c.drop ? `, after your portfolio falls by ${c.drop}%` : ''}.`;
  const most = Math.max(now.monthly_eur, 1), bar = (name, x) => `<div class="ex-bar"><div><span>${name}</span><b>${eur(x.monthly_eur)}</b></div><div>${Object.entries(x.by_stage).filter(([, v]) => v > 0).map(([k, v]) => `<i style="width:${(v / most) * 100}%;background:${STAGES[k][1]}"></i>`).join('')}</div></div>`;
  $('stress-bars').innerHTML = bar('Today', now) + bar('Stress test', test) + `<div class="ex-legend">${Object.keys(STAGES).map((k) => `<span>${swatch(k)}${STAGES[k][0]}: ${eur(now.by_stage[k])} today, ${eur(test.by_stage[k])} in the test</span>`).join('')}</div>`;
  $('stress-figures').innerHTML = figure(term('runway', 'Without income, money lasts'), lasts(test), `today ${lasts(now).toLowerCase()}`) + figure(term('independence', 'With income, independent in'), year(test), `today ${year(now)}`) + figure(term('requirement'), need(test), `today ${need(now)}`);
  // 15 years, or longer if the money lasts longer. The server sends a point per quarter and stops when nothing is left.
  const longest = Math.max(now.left.length, test.left.length) - 1, years = Math.min(Math.max(15, Math.ceil(longest / 20) * 5), 30), line = (x) => Array.from({ length: years * 4 + 1 }, (_, i) => x.left[i] ?? 0);
  $('stress-chart').innerHTML = lineChart([{ values: line(now), color: '#5B6170', dash: true }, { values: line(test), color: '#15171C', width: 2.5 }], { height: 130, money: true, label: `Money left without income: ${lasts(test)} in the stress test, ${lasts(now)} with life as today`, labels: [0, 1, 2, 3].map((k) => ({ i: Math.round((k / 3) * years * 4), text: k ? `${Math.round((k / 3) * years)} years` : 'Today' })) });
}

// ---- Controls ----
const planSoon = () => { if (planMode === 'stress') renderStressControls(); else renderPlanControls(); clearTimeout(planTimer); planTimer = setTimeout(updatePlan, 120); };
[...PLAN_SLIDERS, 'drop'].forEach((k) => $('c-' + k).addEventListener('input', (e) => {
  if (!calc) return;  // still loading
  calc[k] = +e.target.value;
  if (k === 'goal') keepGoal(calc.goal);
  if (k === 'ret') calc.market = null;
  planSoon();
}));
Object.entries(PLAN_CHECKS).forEach(([k, id]) => $(id).addEventListener('change', (e) => { if (!calc) return; calc[k] = e.target.checked; updatePlan(); }));
$('presets').addEventListener('click', (e) => {
  const b = e.target.closest('[data-market]'); if (!b || !calc) return;
  Object.assign(calc, { market: +b.dataset.market, ret: null });
  runPlan().then(() => $('presets').querySelector('.on')?.focus());
});
$('c-reset').addEventListener('click', () => { if (!calc) return; calc = startCalc(); runPlan(); });
$('cut-presets').addEventListener('click', (e) => {
  const p = CUT_PRESETS[e.target.dataset.i]; if (!p || !calc) return;
  Object.assign(calc, { need: 0, want: 0, fun: 0, drop: 0, ...p[1] });
  updatePlan().then(() => $('cut-presets').querySelector('.on')?.focus());
});
$('plan-mode').addEventListener('click', (e) => { const mode = e.target.dataset.mode; if (!mode || !calc) return; planMode = mode; history.replaceState(null, '', mode === 'stress' ? '#stress' : location.pathname); updatePlan(); });
