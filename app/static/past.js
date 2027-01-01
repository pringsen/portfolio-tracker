// Which page is shown, its headline, and the page about performance.
const VIEWS = { '/': 'portfolio', '/performance': 'performance', '/expenses': 'expenses', '/projection': 'projection', '/tax-return': 'tax-return', '/transactions': 'transactions' };
const MOVED = { holdings: '/', overview: '/', import: '/accounts', freedom: '/projection', expenses: '/expenses', tax: '/tax-return', 'tax-cost': '/' };
const view = VIEWS[location.pathname] || 'portfolio';
let past = null, plan = null;  // plan: the projection with the saved assumptions

function showView() {
  const old = MOVED[location.hash.slice(1)];  // links and bookmarks from before the app had pages
  if (old && old !== location.pathname) { location.replace(old + location.hash); return; }
  document.querySelectorAll('.view[data-view]').forEach((v) => { v.hidden = v.dataset.view !== view; });
  document.title = `${view[0].toUpperCase()}${view.slice(1).replace('-', ' ')} · Portfolio Tracker`;
}

const figure = (label, value, sub, cls = '') => `<div><div class="mut" style="font-size:13px">${label}</div><div class="v ${cls}">${value}</div><div class="mut" style="font-size:12px">${sub}</div></div>`;
function independent(r) {
  const [year, chance] = r.range.years[70] ? [r.range.years[70], '7 of 10'] : [r.range.years[50], 'half of all'];
  if (!year) return `not financially independent by ${r.rows.at(-1).year} in most futures`;
  return year === r.rows[0].year ? 'financially independent' : `financially independent by ${year} in ${chance} futures`;
}

function renderHeadline() {
  const s = state.summary, since = past?.since && monthText(past.since), set = (title, text) => { $('headline').innerHTML = title; $('subline').innerHTML = text; };
  if (view === 'transactions') return set('Transactions', 'Pick one to see everything about it and change it.');
  if (view === 'tax-return') return taxReturnHeadline();
  if (view === 'expenses') return costs ? set(...expensesHeadline()) : undefined;
  if (!since) return set('Welcome', 'Import a broker file, connect an account or add a physical asset to begin.');
  if (view === 'portfolio') return set(`${term('networth')} ${eur(s.net_worth_eur)}`, s.loans_eur ? `Total assets of ${eur(totalAssets())} less liabilities of ${eur(s.loans_eur)} (${term('lombard')}).` : 'Total assets at the latest prices. No liabilities.');
  if (view === 'performance') return set(`${past.gain_eur < 0 ? 'Total loss' : 'Total gain'} of ${eur(Math.abs(past.gain_eur))} since inception`, `Net of fees, loan interest and tax paid, before deferred tax. Inception: ${since}.`);
  const text = independent(plan), now = plan.rows[0];
  set(`${text[0].toUpperCase()}${text.slice(1)}, funded ratio ${pct(plan.funded_ratio_today, 0)}`,
    `At a real net return of ${pct(plan.real_net_return)} a year, your capital would pay ${eur(now.monthly_income_net)} a month for good. Your expenses are ${eur(now.monthly_cost)}.${s.monthly_cost_eur ? '' : ' That is a placeholder until you <a href="/expenses">enter your expenses</a>.'}`);
}

function renderLevels() {
  if (!past.since) { $('levels').innerHTML = $('plan-card').innerHTML = ''; return; }
  const [mwr, mwrTone] = periodReturn('money_weighted'), t = tax.if_sold.tax_eur;
  $('levels').innerHTML = figure(`${term('gain')} since inception`, signed(past.gain_eur), `since ${monthText(past.since)}, realised and unrealised`, tone(past.gain_eur)) + figure(term('mwr', 'Money-weighted return'), mwr, 'after costs and tax paid', mwrTone)
    + figure(term('deferred', 'Deferred tax'), eur(Math.max(t, 0)), t < -0.5 ? `selling everything would save ${eur(-t)} of this year’s tax` : 'estimated, if all positions were sold') + figure(term('funded'), pct(plan.funded_ratio_today, 0), independent(plan));
  const c = plan.scenario;
  $('plan-card').innerHTML = kvRow(term('requirement'), 'at the real net return, less the pension', plan.capital_needed_today == null ? 'none is enough' : eur(plan.capital_needed_today)) + kvRow('Investable net worth', plan.left_out_eur ? `without ${eur(plan.left_out_eur)} of physical assets` : '', eur(plan.rows[0].available))
    + kvRow('Expected return', 'nominal, before tax', wholePct(c.expected_return) + ' p.a.') + kvRow(term('realnet'), `not by ${wholePct(c.tax_on_yield)} tax and ${pct(c.inflation, 2)} inflation`, pct(plan.real_net_return) + ' p.a.')
    + `<div class="kv a-sum"><span>${term('independence')}<div class="mut" style="font-size:12px;font-weight:400">middle of all futures</div></span><span>${rangeYear(plan, 50)}</span></div>` + kvRow('Fairly safe', 'enough in 7 of 10 futures', rangeYear(plan, 70));
}

function renderPast() {
  if (view !== 'performance') return;
  if (!past.since) { $('p-figures').innerHTML = ''; ['past-chart', 'past-years', 'past-assets', 'past-periods', 'past-risk'].forEach((id) => { $(id).innerHTML = '<div class="empty">Nothing yet.</div>'; }); return; }
  const unknown = ['arrived', 'left'].some((kind) => tax.open[kind].some((r) => r.value_now_eur >= OPEN_EUR && !r.note)), [twr, twrTone] = periodReturn('time_weighted'), [mwr, mwrTone] = periodReturn('money_weighted');
  $('p-figures').innerHTML = figure(term('contributed'), eur(past.put_in_eur), unknown ? '<a href="#coin-open">some crypto transfers are not reconciled</a>' : 'contributions less withdrawals') + figure(term('networth'), eur(past.net_worth_eur), state.summary.loans_eur ? 'after liabilities' : 'at the latest prices')
    + figure(term('twr', 'Time-weighted return'), twr, 'how good the investments were', twrTone) + figure(term('mwr', 'Money-weighted return (IRR)'), mwr, 'what your own money earned', mwrTone);
  valueChart($('past-chart'), past.points.map(([day, value, put]) => ({ t: dayMs(day), value, put })));
  $('past-gap').textContent = signed(past.gain_eur);
  $('past-periods').innerHTML = periodTable();
  $('past-years').innerHTML = yearBars();
  renderContributions();
  $('past-risk-sub').textContent = riskSpan();
  $('past-risk').innerHTML = riskRows();
}

let thisYear = false;  // what the contributions cover
function renderContributions() {
  $('past-span').innerHTML = [['Since inception', false], ['This year', true]].map(([name, on]) => `<button type="button" class="pill${on === thisYear ? ' on' : ''}" aria-pressed="${on === thisYear}">${name}</button>`).join('');
  $('past-sub').textContent = `${thisYear ? 'Since January' : 'Since ' + monthText(past.since)}, sold positions included`;
  $('past-assets').innerHTML = contributions(thisYear);
}
$('past-span').addEventListener('click', (e) => { const i = [...$('past-span').children].indexOf(e.target); if (i >= 0) { thisYear = i === 1; renderContributions(); $('past-span').children[i].focus(); } });

const spending = () => Math.round(state.summary.monthly_cost_eur) || 3000;  // a placeholder until there are expenses
async function loadPlan() {
  plan = await api('/api/freedom?monthly_spend=' + spending());
}

async function loadFutureChecks() {
  if (view !== 'projection') return;
  const later = await scenarios(), yearly = await scenarios(true), base = plan.scenario.expected_return;
  const pension = (r) => +settings.pension_start_year && +settings.pension_monthly_net && r.freedom_year >= +settings.pension_start_year;
  $('f-sure').innerHTML = `<table class="t"><thead><tr><th>Expected return</th><th class="r">Taxed on sale</th><th class="r">Taxed yearly</th></tr></thead><tbody>${later.map((x, i) => `<tr><th scope="row" style="font-weight:500">${x.name}, ${wholePct(x.rate)}${pension(x.r) ? '<div class="mut" style="font-size:12px;font-weight:400">only once your pension starts</div>' : ''}</th><td class="r">${yearOf(x.r)}</td><td class="r">${yearOf(yearly[i].r)}</td></tr>`).join('')}</tbody></table><p class="mut hint" style="margin:12px 0 0">With the same return every year, so without good and bad years.</p>`;
  const last = past.years?.slice(-2) || [], months = last.length > 1 ? 12 + new Date().getMonth() + 1 : new Date().getMonth() + 1, [twr, twrTone] = past.since ? periodReturn('time_weighted') : [];
  $('f-check').innerHTML = past.since ? kvRow('Expected return in the projection', 'nominal, before tax', wholePct(base) + ' p.a.') + kvRow(term('twr', 'Your time-weighted return'), `since ${monthText(past.since)}`, twr, twrTone) + kvRow(term('mwr', 'Your money-weighted return'), `since ${monthText(past.since)}`, ...periodReturn('money_weighted'))
    + kvRow('Net contributions a month', `on average since January ${last[0].year}. The projection uses ${eur(+settings.monthly_savings)}`, eur(last.reduce((s, y) => s + y.put_in_eur, 0) / months)) : '<div class="empty">Nothing yet.</div>';
  const top = state.summary.largest;
  $('f-moves').innerHTML = (top ? kvRow(esc(top.name), 'largest position, share of total assets', pct(top.weight, 0)) : '') + state.summary.cash_accounts.filter((c) => c.balance_eur < 0).map((c) => kvRow(`${term('lombard')} at ${esc(c.broker)}`, 'deducted from the initial capital', eur(c.balance_eur), 'neg')).join('')
    + state.things.filter((t) => !t.in_plan).map((t) => kvRow(esc(t.name), 'excluded from the projection', eur(t.value_eur))).join('')
    + (+settings.pension_monthly_net && settings.pension_start_year ? kvRow(`Pension from ${settings.pension_start_year}`, 'net a month, in money of that year', eur(+settings.pension_monthly_net)) : '');
}
