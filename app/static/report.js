// Performance and risk figures, shared by the Performance page and the Report, and the Report itself.
const PERIOD_NAMES = { '1m': '1 month', '3m': '3 months', ytd: 'Year to date (YTD)', '1y': '1 year', '3y': '3 years', all: 'Since inception' };
const kvRow = (name, sub, value, cls = '') => `<div class="kv"><span>${name}${sub ? `<div class="mut" style="font-size:12px">${sub}</div>` : ''}</span><span class="${cls}">${value}</span></div>`;
const monthText = (iso) => new Date(iso + 'T00:00').toLocaleDateString('en-GB', { month: 'short', year: 'numeric' });
const wholePct = (v) => pct(v).replace('.0%', '%');

function periodTable() {
  const value = (v, p) => (v == null ? '<td class="r mut">–</td>' : `<td class="r ${tone(v)}">${signedPct(v)}${p.annualised ? ' p.a.' : ''}</td>`);
  const old = past.periods.some((p) => p.estimated);
  return `<table class="t"><thead><tr><th>Period</th><th class="r">${term('twr', 'Time-weighted')}</th><th class="r">${term('mwr', 'Money-weighted')}</th></tr></thead><tbody>${past.periods.map((p) => `<tr><th scope="row" style="font-weight:500">${PERIOD_NAMES[p.period]}${p.estimated ? '*' : ''}</th>${value(p.time_weighted, p)}${value(p.money_weighted, p)}</tr>`).join('')}</tbody></table>
    <p class="mut hint" style="margin:12px 0 0">Compare the time-weighted return with an index. The money-weighted return also reflects when you paid in.${old ? ' * Some prices of this period are estimated from your trades, because no stored price is near.' : ''}</p>`;
}

function bars(items, label) {  // items: [{ name, value, text, title, sub }]
  const top = Math.max(0, ...items.map((y) => y.value)), low = Math.min(0, ...items.map((y) => y.value)), span = top - low || 1, H = 170, zero = (top / span) * H;
  return `<div class="years" role="group" aria-label="${label}">${items.map((y) => {
    const h = (Math.abs(y.value) / span) * H, up = y.value >= 0;
    return `<div class="yr" title="${esc(y.title)}"><div class="yr-plot" style="height:${H + 44}px"><i style="top:${zero + 22}px"></i>
      <b class="${up ? 'up' : 'down'}" style="top:${(up ? zero - h : zero) + 22}px;height:${Math.max(h, 1)}px"></b><span style="top:${up ? zero - h + 2 : zero + h + 24}px">${y.text}</span></div><div class="mut">${y.name}${y.sub ? `<div>${y.sub}</div>` : ''}</div></div>`;
  }).join('')}</div>`;
}
const shortEur = (v) => (v < 0 ? '−' : '+') + '€' + (Math.abs(v) >= 9950 ? Math.round(Math.abs(v) / 1000) : (Math.abs(v) / 1000).toFixed(1)) + 'k';
function yearBars() {
  const now = String(new Date().getFullYear()), list = past.years.filter((y) => y.time_weighted != null).slice(-8);
  return bars(list.map((y) => ({ name: String(y.year) === now ? 'YTD' : y.year, value: y.time_weighted, text: signedPct(y.time_weighted), sub: shortEur(y.gain_eur),
    title: `${y.year}: time-weighted ${signedPct(y.time_weighted)}${y.return == null ? '' : `, money-weighted ${signedPct(y.return)}`}, gain or loss ${signed(y.gain_eur)}, net contributions ${signed(y.put_in_eur)}` })), 'Time-weighted return and gain or loss per calendar year');
}

const ACCOUNT_COSTS = { fees: 'Account fees and loan interest', tax: 'Tax withheld', interest: 'Interest and dividends of accounts' };
function contributions(ytd) {
  const costs = ytd ? [{ name: 'Account fees, interest and tax', v: past.accounts_ytd_eur, sub: '' }] : Object.entries(past.accounts).map(([k, v]) => ({ name: ACCOUNT_COSTS[k], v, sub: '' }));
  const rows = [...past.assets.map((a) => ({ name: a.name, v: ytd ? a.ytd_eur : a.gain_eur, sub: a.held ? '' : 'sold' })), ...costs].filter((r) => Math.abs(r.v) >= 0.5), total = rows.reduce((s, r) => s + r.v, 0);
  if (!rows.length) return '<div class="empty">Nothing yet.</div>';
  const big = rows.sort((a, b) => Math.abs(b.v) - Math.abs(a.v)).slice(0, 10), rest = rows.slice(10), other = rest.reduce((s, r) => s + r.v, 0);
  if (rest.length) big.push({ name: `${rest.length} others`, v: other, sub: '' });
  big.sort((a, b) => b.v - a.v);
  const lo = Math.min(0, ...big.map((r) => r.v)), hi = Math.max(0, ...big.map((r) => r.v)), span = hi - lo || 1, zero = (-lo / span) * 100;
  return big.map((r) => `<div class="ct"><span>${esc(r.name)}${r.sub ? ` <span class="mut">(${r.sub})</span>` : ''}</span><span class="ct-bar"><i style="left:${zero}%"></i><b class="${r.v < 0 ? 'down' : 'up'}" style="left:${r.v < 0 ? zero + (r.v / span) * 100 : zero}%;width:${(Math.abs(r.v) / span) * 100}%"></b></span><span class="r">${signed(r.v)}</span></div>`).join('')
    + `<div class="ct ct-sum"><span>Total gain or loss</span><span></span><span class="r ${tone(total)}">${signed(total)}</span></div>`;
}

function riskRows() {
  const r = past.risk, s = state.summary, crypto = s.by_class.CRYPTO || 0;
  const measured = r.volatility == null ? `<p class="mut" style="margin:0 0 4px;font-size:13px">${term('volatility')}, ${term('drawdown', 'maximum drawdown')} and ${term('sharpe')} need ${r.months_needed} full months with stored prices for at least 90% of your investments. There ${r.months === 1 ? 'is 1' : `are ${r.months}`} so far. Older values are estimated from your trades and would look calmer than they were. Importing <a href="/charts" style="text-decoration:underline">older prices</a> helps.</p>`
    : kvRow(term('volatility', 'Volatility p.a.'), 'how strongly the monthly returns vary', pct(r.volatility))
      + kvRow(term('drawdown'), r.max_drawdown < 0 ? `from ${monthText(r.drawdown_from)} to ${monthText(r.drawdown_to)}, at month ends` : 'no fall between month ends', r.max_drawdown < 0 ? signedPct(r.max_drawdown) : '0%', r.max_drawdown < 0 ? 'neg' : '')
      + (r.sharpe == null ? '' : kvRow(term('sharpe'), `with a risk-free rate of ${wholePct(r.risk_free_rate)}`, r.sharpe.toFixed(2).replace('-', '−')));
  return measured + (s.largest ? kvRow('Largest position', esc(s.largest.name), pct(s.largest.weight)) : '') + (crypto ? kvRow('Crypto-assets', 'share of total assets', pct(crypto / totalAssets())) : '');
}
const riskSpan = () => (past.risk.volatility == null ? 'Concentration, and how much the value varies' : `From ${past.risk.months} monthly time-weighted returns since ${monthText(past.risk.since)}`);

const periodReturn = (key) => { const p = past.periods.find((x) => x.period === 'all'), v = p?.[key]; return [v == null ? '–' : signedPct(v) + (p.annualised ? ' p.a.' : ''), v < 0 ? 'neg' : 'pos']; };

// The range of outcomes: in which year the capital is enough in so many of the futures the app plays through
const rangeYear = (r, chance) => r.range.years[chance] || `after ${r.rows.at(-1).year}`;
function rangeFigures(r) {
  const cell = (name, chance, sub) => { const y = r.range.years[chance]; return figure(name, rangeYear(r, chance), `${sub}${y ? `, age ${y - r.scenario.birth_year}` : ''}`, y ? 'pos' : ''); };
  return cell('If markets do well', 25, '1 of 4 futures') + cell('Middle', 50, 'half of all futures') + cell('Fairly safe', 70, '7 of 10 futures') + cell('Very safe', 90, '9 of 10 futures');
}

function independenceChart(r, height = 260) {
  const real = r.rows.map((x, t) => (1 + r.scenario.inflation) ** t), now = (key) => r.rows.map((x, t) => (x[key] == null ? null : x[key] / real[t]));
  const band = (p) => r.range.bands[p].map((v, t) => Math.max(v, 0) / real[t]), need = now('capital_needed'), have = band(50), max = (Math.max(...need) || Math.max(...have)) * 1.6, pension = r.rows.findIndex((x) => x.year >= r.scenario.pension_start_year);
  const marks = [], labels = [{ i: 0, text: String(r.rows[0].year) }, { i: r.rows.length - 1, text: String(r.rows.at(-1).year) }];
  const half = r.range.years[50], safe = r.range.years[70], mark = (year, text, color) => { const i = year - r.rows[0].year; marks.push({ i, color }); if (i > 4) labels.push({ i, text, style: `color:${color};font-weight:600` }); };
  if (half) mark(half, String(half), '#15171C');
  if (safe && safe - half > 4) mark(safe, String(safe), '#1F6F5C');
  if (r.rows.at(-1).year - Math.max(half, safe) < 5) labels.splice(1, 1);  // no room for the last year next to a mark
  if (r.scenario.pension_start_year && r.scenario.pension_monthly_net && pension > 0) { marks.push({ i: pension, color: '#8A8F99', dash: true }); labels.push({ i: pension, text: 'pension', style: 'top:14px' }); }
  return `<div class="a-key"><span><i></i>Middle future</span><span><i class="band"></i>Half of all futures</span><span><i class="band wide"></i>8 in 10 futures</span><span><i class="dash"></i>${term('requirement')}</span></div>`
    + lineChart([{ values: need, color: '#6E747F', dash: true }, { values: have.map((v) => (v > max ? null : v)), color: '#1F6F5C', width: 3 }], { max, money: true, height, marks, labels, bands: [{ low: band(10), high: band(90), color: '#E3EDE8' }, { low: band(25), high: band(75), color: '#BBD6CC' }], label: 'Range of the capital after tax against the capital requirement, year by year, in today’s money' });
}

// Pessimistic, base and optimistic: two points around the expected return
const SPREAD = 0.02;
async function scenarios(taxYearly = false) {
  const base = plan.scenario.expected_return, list = [];
  // One after the other: side by side they hold each other up on the server and take several times as long
  for (const [name, rate] of [['Pessimistic', base - SPREAD], ['Base case', base], ['Optimistic', base + SPREAD]]) list.push({ name, rate, r: await api(`/api/freedom?expected_return=${rate}&monthly_spend=${spending()}&tax_yearly=${taxYearly}&with_range=false`) });
  return list;
}
const yearOf = (r) => r.freedom_year || `not by ${r.rows.at(-1).year}`;

function holdingsList() {
  const s = state.summary, list = [...state.assets, ...state.things].filter((a) => a.value_eur >= 0.5).sort((a, b) => b.value_eur - a.value_eur), rest = list.slice(12);
  const row = (name, sub, value, w) => `<tr><th scope="row" style="font-weight:500">${name}<div class="mut" style="font-size:12px;font-weight:400">${sub}</div></th><td class="r">${eur(value)}</td><td class="r">${w}</td></tr>`, sum = rest.reduce((x, a) => x + a.value_eur, 0);
  return `<table class="t"><thead><tr><th>Position</th><th class="r">${term('market')}</th><th class="r">${term('weight', 'Weight')}</th></tr></thead><tbody>${list.slice(0, 12).map((a) => row(esc(a.name), CLASS_NAMES[a.asset_class ?? a.places[0].asset_class] || '', a.value_eur, pct(a.value_eur / totalAssets()))).join('')}
    ${rest.length ? row(`${rest.length} others`, '', sum, pct(sum / totalAssets())) : ''}${s.cash_accounts.filter((c) => Math.abs(c.balance_eur) >= 0.5).map((c) => row(c.balance_eur < 0 ? 'Lombard loan' : 'Cash', esc(c.broker), c.balance_eur, c.balance_eur < 0 ? '' : pct(c.balance_eur / totalAssets()))).join('')}</tbody>
    <tfoot><tr><th scope="row">Net worth</th><td class="r">${eur(s.net_worth_eur)}</td><td></td></tr></tfoot></table>`;
}

let reportHtml = '';
async function renderReport() {
  if (view !== 'report') return;
  if (!past.since) { $('rep').innerHTML = '<div class="card empty">Nothing to report yet.</div>'; return; }
  const s = state.summary, runs = await scenarios(), c = plan.scenario, [twr, twrTone] = periodReturn('time_weighted'), [mwr, mwrTone] = periodReturn('money_weighted'), card = (title, sub, body, grow = '1 1 400px') => `<section class="card" style="flex:${grow}"><h2 style="margin-bottom:2px">${title}</h2><div class="mut" style="font-size:13px;margin-bottom:12px">${sub}</div>${body}</section>`;
  const page = `<section class="summary">${figure(term('networth'), eur(s.net_worth_eur), s.loans_eur ? 'total assets less Lombard loan' : 'total assets, no liabilities')}${figure(term('twr', 'Time-weighted return'), twr, 'how good the investments were', twrTone)}${figure(term('mwr', 'Money-weighted return (IRR)'), mwr, 'what your own money earned', mwrTone)}${figure(term('volatility'), past.risk.volatility == null ? '–' : pct(past.risk.volatility) + ' p.a.', past.risk.volatility == null ? 'not enough stored prices yet' : 'standard deviation of monthly returns')}</section>
    ${card('Net worth and net contributed capital', `The gap between the lines is the total gain or loss: ${signed(past.gain_eur)}`, `<div class="a-key"><span><i></i>${term('networth')}</span><span><i class="dash"></i>${term('contributed')}</span></div><div id="rep-chart"></div>`, 'none')}
    <div class="row">${card('Returns by period', 'Periods over one year are annualised, shorter ones are not', periodTable())}${card('Calendar-year returns', `${term('twr', 'Time-weighted')}, with the gain or loss in euros`, yearBars())}</div>
    <div class="row">${card(`Contribution to the result, ${new Date().getFullYear()} YTD`, 'What each position added, before tax, and what costs and tax took', contributions(true))}${card('Risk', riskSpan(), riskRows())}</div>
    ${card('Positions', 'At the latest prices, weight as a share of total assets', holdingsList(), 'none')}
    <div class="row">${card('Financial independence projection', `In today’s purchasing power, ${plan.range.futures.toLocaleString('en-US')} futures with good and bad years`, independenceChart(plan, 230), '2 1 520px')}
    ${card('Assumptions and scenarios', 'What the projection rests on', kvRow('Expected return', 'nominal, before tax', wholePct(c.expected_return) + ' p.a.') + kvRow(term('realnet'), `after ${wholePct(c.tax_on_yield)} tax and ${pct(c.inflation, 2)} inflation`, pct(plan.real_net_return) + ' p.a.') + kvRow(term('volatility'), 'expected, from today’s mix of assets', pct(plan.range.volatility, 0) + ' p.a.') + kvRow('Savings', '', `${eur(c.monthly_savings)} a month`) + kvRow('Expenses', s.monthly_cost_eur ? '' : 'placeholder, none entered yet', `${eur(c.monthly_spend)} a month`)
      + (c.pension_start_year && c.pension_monthly_net ? kvRow(`Pension from ${c.pension_start_year}`, 'net, in money of that year', `${eur(c.pension_monthly_net)} a month`) : '') + kvRow(term('taxrate', 'Tax on returns'), 'due when you sell', wholePct(c.tax_on_yield)) + kvRow(term('funded', 'Funded ratio today'), '', pct(plan.funded_ratio_today, 0)) + kvRow(term('independence'), 'middle of all futures', rangeYear(plan, 50)) + kvRow('Fairly safe', 'enough in 7 of 10 futures', rangeYear(plan, 70)) + runs.map((x) => kvRow(`${x.name}, ${wholePct(x.rate)} return`, 'the same every year', yearOf(x.r))).join(''), '1 1 300px')}</div>
    <p class="mut hint" style="margin:0">Net of fees, loan interest and tax paid, before deferred tax. Values between stored prices are estimated. Returns are of your whole net worth, loans and physical assets included. Tax figures are estimates, not tax advice.</p>`;
  if (reportHtml === page) return;  // so that an opened explanation or the reader's place isn't lost every minute
  $('rep').innerHTML = reportHtml = page;
  valueChart($('rep-chart'), past.points.map(([day, value, put]) => ({ t: dayMs(day), value, put })));
}
$('rep-print').addEventListener('click', () => window.print());
