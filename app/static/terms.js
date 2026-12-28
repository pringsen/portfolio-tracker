// Official financial terms, explained on tap: term('twr') is a button that opens the panel.
// Each entry: [name, German name, what it means, formula, the user's own figures (optional; null while they aren't known)].
const TERMS = {
  networth: ['Net worth', 'Reinvermögen', 'What would be left if you turned everything into money and paid back your loans. Tax on gains is not taken off.', 'Total assets − liabilities',
    () => `${eur(totalAssets())} − ${eur(state.summary.loans_eur)} = ${eur(state.summary.net_worth_eur)}`],
  lombard: ['Lombard loan', 'Lombardkredit', 'A loan from your broker that is secured by your securities. If they fall too much, the broker can demand money or sell them.', ''],
  gain: ['Total gain or loss', 'Gesamtergebnis', 'Everything your investments earned or lost: price changes, dividends and interest, after costs and the tax already paid. Sold positions count too.', 'Net worth − net contributed capital',
    () => past.since && `${eur(past.net_worth_eur)} − ${eur(past.put_in_eur)} = ${signed(past.gain_eur)}`],
  contributed: ['Net contributed capital', 'Netto-Einzahlungen', 'The money you paid in, minus the money you took out.', 'Contributions − withdrawals', () => past.since && eur(past.put_in_eur)],
  mwr: ['Money-weighted return (IRR)', 'Kapitalgewichtete Rendite', 'What your own money earned a year. It depends on when you paid in: money that came just before a rise lifts it.', 'The yearly rate at which all payments grow into today’s net worth',
    () => past.since && past.return_pa != null && `${signedPct(past.return_pa)} p.a. since ${past.since.slice(0, 4)}`],
  twr: ['Time-weighted return (TWR)', 'Zeitgewichtete Rendite', 'How good the investments were, whatever you paid in and when. This is the one to compare with an index or a fund.', 'Growth between two payments, multiplied over all periods',
    () => { const p = past.periods?.find((x) => x.period === 'all'); return p?.time_weighted != null && `${signedPct(p.time_weighted)}${p.annualised ? ' p.a.' : ''} since ${past.since.slice(0, 4)}`; }],
  market: ['Market value', 'Marktwert', 'What a position is worth at the latest price.', 'Quantity × price', () => `All assets without cash: ${eur(state.summary.assets_eur)}`],
  weight: ['Portfolio weight', 'Portfoliogewicht', 'How much of all your assets is in one position. A high weight means that your result depends on it.', 'Market value ÷ total assets',
    () => state.summary.largest && `${state.summary.largest.name}: ${pct(state.summary.largest.weight)}`],
  cost: ['Cost basis', 'Anschaffungskosten', 'What you paid for the units you still hold.', 'Purchase price of the units still held'],
  unrealised: ['Unrealised gain or loss', 'Unrealisierter Gewinn/Verlust', 'Profit or loss that exists on paper only, because you have not sold.', 'Market value − cost basis'],
  realised: ['Realised gain or loss', 'Realisierter Gewinn/Verlust', 'Profit or loss that became final when you sold. Only this is taxed.', 'Sale proceeds − tax basis', () => `${tax.year.year}: ${signed(tax.year.gains_eur + tax.year.losses_eur)}`],
  taxbasis: ['Tax basis', 'Steuerliche Anschaffungskosten', 'The cost the tax office counts. In Austria, swapping one coin for another is no sale, so the old cost stays. That is why it can differ from the cost basis.', ''],
  deferred: ['Deferred tax (estimated)', 'Latente Steuer', 'The tax that would fall due if you sold today. You don’t owe it yet. For the whole portfolio it can be less than the sum of the positions, because losses lower the tax on gains.', 'Taxable unrealised gain × KESt rate',
    () => `About ${eur(tax.if_sold.tax_eur)} if you sold everything today`],
  altbestand: ['Tax-exempt legacy holdings', 'Altbestand', 'Coins bought until 28 February 2021 and held for over a year. In Austria their gain is free of tax.', ''],
  kest: ['Capital gains tax (KESt)', 'Kapitalertragsteuer', 'The Austrian tax on income from capital. Most is taxed at 27.5%, interest on bank deposits at 25%. Losses can’t be offset against bank interest.', '27.5% × (gains − losses + dividends) + 25% × bank interest'],
  deemed: ['Deemed distributions', 'Ausschüttungsgleiche Erträge', 'Income that a fund earned but kept. You are taxed as if it had been paid to you, once a year. It raises your tax basis, so you don’t pay twice when you sell.', 'Tax withheld ÷ 27.5% + losses already offset'],
  taxreport: ['Tax report of a broker', 'Steuerreporting', 'A yearly statement with your income, losses and the tax withheld, sorted by the field numbers of the tax return. For income since 2025, brokers in Austria must give it to you if you ask.', ''],
  foreigntax: ['Creditable foreign tax', 'Anrechenbare ausländische Quellensteuer', 'Tax another country took from a dividend. Usually up to 15% of the dividend counts towards the Austrian tax.', 'Smaller of tax paid abroad and 15% of the dividend'],
  income: ['Income from capital', 'Einkünfte aus Kapitalvermögen', 'Dividends, fund distributions and interest that you were really paid.', ''],
  period: ['Annualised return (p.a.)', 'Annualisierte Rendite', 'A return per year. Returns of a year or less are shown as they are, because blowing them up to a full year would mislead.', '(1 + return) ^ (1 ÷ years) − 1'],
  contribution: ['Contribution to the result', 'Ergebnisbeitrag', 'How much each position added to or took from your total gain.', 'End value − start value − net purchases + distributions'],
  volatility: ['Volatility', 'Volatilität', 'How strongly the monthly returns vary. The higher it is, the rougher the ride. Roughly two of three years end within one volatility of the average.', 'Standard deviation of monthly returns × √12',
    () => past.risk?.volatility != null && `${pct(past.risk.volatility)} p.a. from ${past.risk.months} months`],
  cagr: ['Compound annual growth rate (CAGR)', 'Durchschnittliche jährliche Wachstumsrate', 'The steady growth a year that leads from the price then to the price now. It hides how rough the way was, and it depends a lot on the day it starts from.', '(Price now ÷ price then) ^ (1 ÷ years) − 1, plus the payouts of an average year'],
  outcomes: ['Range of outcomes (Monte Carlo simulation)', 'Monte-Carlo-Simulation', 'Prices don’t rise evenly. So the app plays through many futures, each with its own good and bad years, and counts in how many your capital is enough in a year. The expected return is what the middle future earns a year over a long time. The years are drawn at random. “Money lasts” also covers bad years after you stop working.', 'Growth in a year = (1 + expected return) × e ^ (volatility × random number)',
    () => plan && `${plan.range.futures.toLocaleString('en-US')} futures with a volatility of ${pct(plan.range.volatility, 0)}. Your capital is enough by ${plan.rows.at(-1).year} in ${pct(plan.range.enough.at(-1), 0)} of them`],
  lasting: ['Money lasts', 'Kapitalverzehr mit Entnahmerisiko', 'In how many of the futures your money lasts until you are 95, if you stop working in the year you chose. You may use it up by then. A bad start after you stop counts, because every future keeps its own good and bad years. The return is taxed every year from then on.', 'Futures with money left at 95 ÷ all futures'],
  coasting: ['You can stop saving', 'Sparende', 'The first year from which your capital reaches your goal by itself, without new savings. It is worked out with the same return every year.', ''],
  drawdown: ['Maximum drawdown', 'Maximaler Wertverlust', 'The largest fall from a high to a later low, with payments taken out. It is measured at month ends, so a short fall within a month doesn’t show.', 'Low ÷ previous high − 1',
    () => past.risk?.max_drawdown != null && signedPct(past.risk.max_drawdown)],
  sharpe: ['Sharpe ratio', 'Sharpe-Ratio', 'How much return you got for the risk you took. Above 0 you beat a safe investment, above 1 is good.', '(Average return p.a. − risk-free rate) ÷ volatility',
    () => past.risk?.sharpe != null && past.risk.sharpe.toFixed(2)],
  allocation: ['Asset allocation', 'Vermögensaufteilung', 'How your assets are split between kinds of investments, such as equities, precious metals and crypto-assets.', ''],
  independence: ['Financial independence', 'Finanzielle Unabhängigkeit', 'The point from which your capital alone can pay your expenses for good, with inflation.', 'Capital after tax ≥ capital requirement', () => plan && independent(plan)],
  requirement: ['Capital requirement', 'Kapitalbedarf', 'The capital that pays all your future expenses and keeps its purchasing power. The pension you will get lowers it.', 'Yearly expenses ÷ real net return − present value of the pension',
    () => plan && (plan.capital_needed_today == null ? 'No capital is enough, because the real net return is not positive' : eur(plan.capital_needed_today))],
  funded: ['Freedom level (funded ratio)', 'Deckungsgrad', 'How much of the capital you need is already there. At 100% you are financially independent.', 'Capital ÷ capital requirement',
    () => plan?.capital_needed_today && `${eur(plan.rows[0].available)} ÷ ${eur(plan.capital_needed_today)} = ${pct(plan.funded_ratio_today, 0)}`],
  coverage: ['Expense coverage ratio', 'Ausgabendeckungsgrad', 'How much of today’s expenses your capital could pay for good, starting now.', 'Sustainable monthly income ÷ monthly expenses',
    () => plan && `${eur(plan.rows[0].monthly_income_net)} ÷ ${eur(plan.rows[0].monthly_cost)} = ${pct(plan.expense_coverage_today, 0)}`],
  shortfall: ['Monthly income shortfall', 'Monatliche Einkommenslücke', 'What is missing each month if you lived off your capital from today.', 'Monthly expenses − sustainable monthly income'],
  owninflation: ['Your own inflation', 'Persönliche Inflation', 'How much more the same expenses cost you than 12 months ago. It also contains what you chose to spend more on. Expenses that began or ended since don’t count.', 'Cost now ÷ cost 12 months ago − 1',
    () => costs?.own_inflation != null && `${signedPct(costs.own_inflation)}, consumer prices ${signedPct(costs.cpi.last_12_months)}`],
  inflationonly: ['Inflation only', 'Nur Inflation', 'What your expenses would cost if each had followed the Austrian consumer price index since its first value. New and ended expenses move both lines.', 'First value × index now ÷ index then',
    () => costs && `${eur(costs.inflation_only_eur)} a month instead of ${eur(costs.monthly_total_eur)}`],
  runway: ['Runway without income', 'Finanzielle Reichweite', 'How long your capital pays your expenses if you earn nothing from today on. The expected return is taxed every year, expenses rise with your assumed inflation, and the pension counts once it starts. Real returns vary, so a bad start would make it shorter. Tax on gains until today is not taken off.', 'Months until the capital is used up'],
  realnet: ['Real net return', 'Reale Nettorendite', 'What is left of the return after tax and inflation. Only this part can be spent without the capital losing purchasing power.', '(1 + return × (1 − tax)) ÷ (1 + inflation) − 1',
    () => plan && `(1 + ${pct(plan.scenario.expected_return)} × (1 − ${pct(plan.scenario.tax_on_yield)})) ÷ (1 + ${pct(plan.scenario.inflation, 2)}) − 1 = ${pct(plan.real_net_return, 2)}`],
  taxrate: ['Effective tax rate on returns', 'Effektiver Steuersatz', 'The share of your return that goes to tax. If it is only taxed when you need the money, the capital grows faster than if it is taxed every year.', ''],
  sensitivity: ['Sensitivity analysis', 'Sensitivitätsanalyse', 'How the result changes if an assumption turns out differently.', ''],
  depreciation: ['Depreciation', 'Abschreibung', 'The planned loss in value of something that wears out or expires.', 'Straight-line: the same amount each year. Declining-balance: the same share of what is left'],
  bid: ['Bid price', 'Ankaufspreis', 'What a dealer would pay you for a coin. It is a little below the gold price.', 'Gold price × (1 − dealer discount)'],
  realassets: ['Physical assets', 'Sachwerte', 'Things you own outside of any broker, such as gold coins or a share in a flat.', ''],
};
const term = (key, text = TERMS[key][0]) => `<button type="button" class="term" data-term="${key}">${text}</button>`;
const totalAssets = () => state.summary.assets_eur + state.summary.cash_eur;

document.body.insertAdjacentHTML('beforeend', '<aside id="term-panel" class="term-panel" aria-labelledby="term-name" tabindex="-1" hidden></aside>');
let termButton = null;

function showTerm(key) {
  const [name, german, text, formula, figures] = TERMS[key];
  let own = null;
  try { own = figures?.(); } catch { /* not loaded yet */ }
  const part = (label, value) => (value ? `<h3>${label}</h3><p>${esc(value)}</p>` : '');
  const others = [...new Set([...document.querySelectorAll('main .term')].filter((b) => b.offsetParent).map((b) => b.dataset.term))];
  $('term-panel').innerHTML = `<button type="button" class="dlg-x" data-close aria-label="Close">×</button><h2 id="term-name">${name}</h2><p class="de" lang="de">${german}</p><p class="what">${text}</p>${part('Formula', formula)}${part('Your figures', own)}
    <details><summary>All terms on this page</summary>${others.map((k) => `<button type="button" data-term="${k}"${k === key ? ' aria-current="true"' : ''}>${TERMS[k][0]}</button>`).join('')}</details>`;
  $('term-panel').hidden = false;
}
function closeTerm() {
  $('term-panel').hidden = true;
  termButton = termButton?.isConnected ? termButton : document.querySelector(`main .term[data-term="${termButton?.dataset.term}"]`);  // the page may have been drawn again
  termButton?.focus({ preventScroll: true });
}
document.addEventListener('click', (e) => {
  const button = e.target.closest('[data-term]');
  if (button) {
    const inside = $('term-panel').contains(button);
    if (!inside) termButton = button;
    showTerm(button.dataset.term);
    return $('term-panel').focus({ preventScroll: true });
  }
  if (e.target.closest('#term-panel [data-close]')) closeTerm();
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('term-panel').hidden) closeTerm(); });
document.querySelectorAll('[data-t]').forEach((el) => { el.innerHTML = term(el.dataset.t, el.textContent); });  // terms in the page itself
