// Which page is shown, its headline, and the page about the past.
const VIEWS = { '/': 'today', '/past': 'past', '/future': 'future', '/transactions': 'transactions', '/accounts': 'accounts' };
const MOVED = { holdings: '/', overview: '/', import: '/accounts', freedom: '/future', expenses: '/future', report: '/past', tax: '/past', 'tax-cost': '/' };
const view = VIEWS[location.pathname] || 'today';
let past = null, plan = null;  // plan: the freedom calculator with the saved assumptions

function showView() {
  const old = MOVED[location.hash.slice(1)];  // links and bookmarks from before the app had pages
  if (old && old !== location.pathname) { location.replace(old + location.hash); return; }
  document.querySelectorAll('.view').forEach((v) => { v.hidden = v.dataset.view !== view; });
  document.querySelectorAll('.top nav a').forEach((a) => { if (a.pathname === location.pathname) { a.classList.add('active'); a.setAttribute('aria-current', 'page'); } });
  document.title = `${view[0].toUpperCase()}${view.slice(1)} · Portfolio Tracker`;
}

const figure = (label, value, sub, cls = '') => `<div><div class="mut" style="font-size:13px">${label}</div><div class="v ${cls}">${value}</div><div class="mut" style="font-size:12px">${sub}</div></div>`;
const signedPa = (v) => (v == null ? '–' : signedPct(v));
const freeIn = (r) => (r.freedom_year ? (r.years_to_freedom ? `free in ${r.freedom_year}` : 'free now') : `not free by ${r.rows.at(-1).year}`);

function renderHeadline() {
  const s = state.summary, since = past?.since?.slice(0, 4), set = (title, text) => { $('headline').textContent = title; $('subline').textContent = text; };
  const owned = state.things.reduce((sum, t) => sum + t.value_eur, 0), parts = [[s.assets_eur - owned, 'in investments'], [owned, 'in things you own'], [s.cash_eur, 'cash']].filter(([v]) => v > 0.5).map(([v, what]) => `${eur(v)} ${what}`);
  const worth = owned || s.cash_eur || s.loans_eur ? `${parts.length > 1 ? parts.slice(0, -1).join(', ') + ' and ' + parts.at(-1) : parts[0] || eur(0)}${s.loans_eur ? ` minus ${eur(s.loans_eur)} in loans` : ''}.` : '';
  if (view === 'transactions') return set('Transactions', 'Pick one to see everything about it and change it.');
  if (view === 'accounts') return set('Accounts', 'Where your data comes from.');
  if (!since) return set('Welcome', 'Import a broker file, connect an account or add a thing you own to begin.');
  if (view === 'today') {
    const t = tax.if_sold.tax_eur;
    return set(`You own ${eur(s.net_worth_eur)}, and selling it all today would ${t > 0.5 ? `cost ${eur(t)} in tax` : 'cost no tax'}`, worth || 'All your investments together, at the latest prices.');
  }
  if (view === 'past') {
    const share = past.put_in_eur > 0 ? past.gain_eur / past.put_in_eur : 0;
    const best = [...past.years].sort((a, b) => b.gain_eur - a.gain_eur)[0], worst = [...past.years].sort((a, b) => a.gain_eur - b.gain_eur)[0];
    return set(Math.abs(share) < 0.03 ? `Since ${since} you are about where you started` : `Since ${since} you have ${share > 0 ? 'gained' : 'lost'} ${eur(Math.abs(past.gain_eur))}`,
      `You put in ${eur(past.put_in_eur)} and have ${eur(past.net_worth_eur)}. ${best.gain_eur > 0 ? `Your best year was ${best.year} with ${signed(best.gain_eur)}` : ''}${best.gain_eur > 0 && worst.gain_eur < 0 ? `, your worst ${worst.year} with ${signed(worst.gain_eur)}.` : best.gain_eur > 0 ? '.' : ''}`);
  }
  const now = plan.rows[0];
  set(`${pct(plan.freedom_level_today, 0)} of the way, ${freeIn(plan)}${plan.years_to_freedom ? ` if you earn ${pct(plan.scenario.expected_return, 1).replace('.0%', '%')} a year` : ''}`,
    `Today your money would pay ${eur(Math.max(now.monthly_yield_net, 0))} a month after tax. You need ${eur(now.monthly_cost)}.${state.summary.monthly_cost_eur ? '' : ' That is a placeholder until your expenses are entered.'}`);
}

function renderLevels() {
  const s = state.summary;
  if (!past.since) { $('levels').innerHTML = ''; return; }
  $('levels').innerHTML = figure('<a href="/past">Past</a>', signed(past.gain_eur), `since ${past.since.slice(0, 4)}, sold positions included`, tone(past.gain_eur))
    + figure('Today', eur(s.net_worth_eur), s.loans_eur ? `after ${eur(s.loans_eur)} in loans` : 'at the latest prices')
    + figure('<a href="/future">Future</a>', pct(plan.freedom_level_today, 0), `of ${eur(plan.scenario.monthly_spend)} a month, ${freeIn(plan)}`);
}

function yearBars(years) {
  const top = Math.max(0, ...years.map((y) => y.gain_eur)), low = Math.min(0, ...years.map((y) => y.gain_eur)), span = top - low || 1;
  const short = (v) => (v < 0 ? '−' : '+') + (Math.abs(v) >= 9950 ? Math.round(Math.abs(v) / 1000) : (Math.abs(v) / 1000).toFixed(1)) + 'k';
  const H = 190, zero = (top / span) * H;
  return `<div class="years">${years.map((y) => {
    const h = (Math.abs(y.gain_eur) / span) * H, up = y.gain_eur >= 0;
    return `<div class="yr" title="${y.year}: ${signed(y.gain_eur)}${y.return == null ? '' : `, ${signedPct(y.return)} on your money`}, ${y.put_in_eur < 0 ? 'taken out' : 'put in'} ${eur(Math.abs(y.put_in_eur))}"><div class="yr-plot" style="height:${H + 44}px"><i style="top:${zero + 22}px"></i>
      <b class="${up ? 'up' : 'down'}" style="top:${(up ? zero - h : zero) + 22}px;height:${Math.max(h, 1)}px"></b><span style="top:${up ? zero - h + 2 : zero + h + 24}px">${short(y.gain_eur)}</span></div><div class="mut">${y.year}</div></div>`;
  }).join('')}</div>`;
}

const ACCOUNT_COSTS = { fees: 'Account fees and interest paid', tax: 'Tax withheld', interest: 'Interest earned' };
function contributions() {
  const rows = [...past.assets.map((a) => ({ name: a.name, v: a.gain_eur, sub: a.held ? '' : 'sold' })), ...Object.entries(past.accounts).map(([k, v]) => ({ name: ACCOUNT_COSTS[k], v, sub: '' }))];
  const big = rows.sort((a, b) => Math.abs(b.v) - Math.abs(a.v)).slice(0, 10), rest = rows.slice(10), other = rest.reduce((s, r) => s + r.v, 0);
  if (rest.length) big.push({ name: `${rest.length} others`, v: other, sub: '' });
  big.sort((a, b) => b.v - a.v);
  const lo = Math.min(0, ...big.map((r) => r.v)), hi = Math.max(0, ...big.map((r) => r.v)), span = hi - lo || 1, zero = (-lo / span) * 100;
  return big.map((r) => `<div class="ct"><span>${esc(r.name)}${r.sub ? ` <span class="mut">(${r.sub})</span>` : ''}</span><span class="ct-bar"><i style="left:${zero}%"></i><b class="${r.v < 0 ? 'down' : 'up'}" style="left:${r.v < 0 ? zero + (r.v / span) * 100 : zero}%;width:${(Math.abs(r.v) / span) * 100}%"></b></span><span class="r">${signed(r.v)}</span></div>`).join('')
    + `<div class="ct ct-sum"><span>Together</span><span></span><span class="r ${tone(past.gain_eur)}">${signed(past.gain_eur)}</span></div>`;
}

function renderPast() {
  if (view !== 'past') return;
  if (!past.since) { $('p-figures').innerHTML = ''; ['past-chart', 'past-years', 'past-assets'].forEach((id) => { $(id).innerHTML = '<div class="empty">Nothing yet.</div>'; }); return; }
  const since = past.since.slice(0, 4), unknown = tax.open.arrived.some((r) => r.value_now_eur >= OPEN_EUR && !r.note) || tax.open.left.some((r) => r.value_now_eur >= OPEN_EUR && !r.note);
  $('p-figures').innerHTML = figure('Put in', eur(past.put_in_eur), unknown ? '<a href="#coin-open">some coins have no known other side</a>' : 'what you paid in, minus what you took out') + figure('Worth now', eur(past.net_worth_eur), state.summary.loans_eur ? 'after loans' : 'at the latest prices')
    + figure(`Gain since ${since}`, signed(past.gain_eur), 'after fees, before tax not yet paid', tone(past.gain_eur)) + figure('Return a year', signedPa(past.return_pa), 'depends on when you paid in', past.return_pa < 0 ? 'neg' : '');
  valueChart($('past-chart'), past.points.map(([day, value, put]) => ({ t: dayMs(day), value, put })));
  $('past-sub').textContent = `Since ${since}, sold positions included`;
  $('past-years').innerHTML = yearBars(past.years);
  $('past-assets').innerHTML = contributions();
}

async function loadPast() { past = await api('/api/past'); }

const spending = () => Math.round(state.summary.monthly_cost_eur) || 3000;  // a placeholder until there are expenses
async function loadPlan() {
  plan = await api('/api/freedom?monthly_spend=' + spending());
}

async function loadFutureChecks() {
  if (view !== 'future') return;
  const base = plan.scenario.expected_return, rates = [...new Set([base, 0.07, 0.04])].sort((a, b) => b - a);
  const runs = await Promise.all(rates.map((r) => api(`/api/freedom?expected_return=${r}&monthly_spend=${spending()}`)));
  const row = (name, sub, value, cls = '') => `<div class="kv"><span>${name}${sub ? `<div class="mut" style="font-size:12px">${sub}</div>` : ''}</span><b class="${cls}">${value}</b></div>`;
  $('f-sure').innerHTML = rates.map((r, i) => row(`${pct(r).replace('.0%', '%')} a year`, r === base ? 'your setting' : +settings.pension_start_year && runs[i].freedom_year >= +settings.pension_start_year ? 'only once your pension starts' : '', runs[i].freedom_year || `not by ${runs[i].rows.at(-1).year}`)).join('');
  const best = past.since && [...past.assets].filter((a) => a.held)[0], last = past.years?.slice(-2) || [], months = last.length > 1 ? 12 + new Date().getMonth() + 1 : new Date().getMonth() + 1;
  $('f-check').innerHTML = past.since ? row('What the plan assumes', 'a year', pct(base).replace('.0%', '%')) + row(`What you earned since ${past.since.slice(0, 4)}`, 'a year', signedPa(past.return_pa), past.return_pa < 0 ? 'neg' : '')
    + (best ? row(`What ${esc(best.name)} gained`, 'your best holding', signed(best.gain_eur), tone(best.gain_eur)) : '')
    + row('What you put in a month', `on average since January ${last[0].year}. The plan uses ${eur(+settings.monthly_savings)}`, eur(last.reduce((s, y) => s + y.put_in_eur, 0) / months)) : '<div class="empty">Nothing yet.</div>';
  const top = state.assets[0];
  $('f-moves').innerHTML = (top ? row(`${esc(top.name)}`, 'share of your investments', pct(top.weight, 0)) : '') + state.summary.cash_accounts.filter((c) => c.balance_eur < 0).map((c) => row(`Loan at ${esc(c.broker)}`, 'taken off your start value', eur(c.balance_eur), 'neg')).join('')
    + state.things.filter((t) => !t.in_plan).map((t) => row(esc(t.name), 'left out of the plan', eur(t.value_eur))).join('')
    + (+settings.pension_monthly_net && settings.pension_start_year ? row(`Pension from ${settings.pension_start_year}`, 'net a month, in that year', eur(+settings.pension_monthly_net)) : '');
}
