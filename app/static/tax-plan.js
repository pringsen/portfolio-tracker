// The year-end tax planner on the Tax return page: what selling a position before 31 December does to this year's tax.
let taxPlan = null, planPick = null, planShown = '';
const planSell = {};  // position -> EUR, what the user tries out. Nothing is saved
const planKey = (p) => `${p.broker} ${p.symbol}`;
const planSold = (p) => Math.min(planSell[planKey(p)] ?? p.sell_eur, p.value_eur);
const planGain = (p, sold = planSold(p)) => Math.max(sold - p.tax_free_first_eur, 0) * p.gain_per_eur;  // negative: a loss
// As tax() in app/tax_plan.py
const planTax = (result) => { const due = Math.max(result, 0) * taxPlan.rate; return due - Math.min(taxPlan.foreign_tax_eur, due); };

async function loadTaxPlan() {
  const busy = document.activeElement?.id === 'tp-amount' && ret.year === taxPlan?.year && !ret.filed_on;
  if (view !== 'tax-return' || busy) return;  // new prices must not pull the slider away
  try { taxPlan = await api('/api/tax-plan'); } catch (err) { if (!taxPlan) { $('tax-plan').hidden = true; } return; }
  const now = JSON.stringify([taxPlan, ret.year, ret.filed_on]);
  if (now !== planShown) { planShown = now; renderTaxPlan(); }
}

function planTotals() {
  const p = taxPlan, sum = p.positions.reduce((s, x) => s + planGain(x), 0), gains = p.mode === 'GAINS';
  const free = gains ? Math.min(sum, p.useful_eur) : 0, after = p.result_eur + sum;
  return { sum, after, saved: gains ? free * p.rate : planTax(p.result_eur) - planTax(after), over: Math.abs(sum) - p.useful_eur };
}

function renderTaxPlan() {
  const p = taxPlan, box = $('tax-plan'), gains = p.mode === 'GAINS';
  box.hidden = ret.year !== p.year || p.filed;
  if (box.hidden) return;
  const day = isoDay(p.sell_by);
  const head = (title, text) => `<h2 style="margin-bottom:2px">${title}</h2><p class="mut" style="margin:0;font-size:13px">${text}</p>`;
  if (!p.positions.length) {
    box.innerHTML = head('Year-end tax planner', p.useful_eur < 1 ? `There is no tax left to save for ${p.year} by selling something.`
      : gains ? `You have ${eur(p.useful_eur)} of losses left, but no position with a taxable gain to use them for. They expire on ${day}.` : `None of your positions is at a loss that would lower the tax for ${p.year}.`);
    return;
  }
  if (!p.positions.some((x) => planKey(x) === planPick)) planPick = planKey(p.positions[0]);
  box.innerHTML = head(gains ? `You can still take gains of ${eur(p.useful_eur)} without tax` : `You can still save ${eur(p.can_save_eur)} of tax for ${p.year}`,
    gains ? `Your losses are higher than your income this year. What is left of them expires on ${day}.` : `Losses only count if you sell by ${day}. What you don’t use this year expires.`)
    + `<div class="tp-two"><div><table class="t tp-t"><thead><tr><th>${gains ? 'Positions with a gain' : 'Positions at a loss'}</th><th class="r">Value</th><th class="r">${gains ? 'Gain' : 'Loss'} if sold</th><th class="r">You sell</th></tr></thead><tbody>${p.positions.map((x) => `<tr data-plan="${esc(planKey(x))}" class="${planKey(x) === planPick ? 'on' : ''}">
      <th scope="row"><button type="button" class="tr-pick" data-plan="${esc(planKey(x))}" aria-pressed="${planKey(x) === planPick}">${esc(x.name)}</button><span class="mut tr-sub">${esc(x.broker)}${x.price_date ? ` · price of ${isoDay(x.price_date)}` : ''}</span></th>
      <td class="r" data-l="Value">${eur(x.value_eur)}</td><td class="r ${gains ? 'pos' : 'neg'}" data-l="${gains ? 'Gain' : 'Loss'} if sold">${eur(x.gain_eur)}</td><td class="r" data-l="You sell"><b data-sold="${esc(planKey(x))}"></b></td></tr>`).join('')}</tbody></table>
      <div id="tp-try"></div></div><div><h3>Your tax for ${p.year}</h3><div id="tp-sum" aria-live="polite"></div></div></div>
      <div class="tp-note"><b>Before you sell</b><ul>
        <li>Buying the same thing back right away only to save tax can be questioned by the tax office.</li>
        ${p.positions.some((x) => !x.coin) ? `<li>Shares and funds take two trading days to settle. To be safe, sell them by ${isoDay(p.settled_by)}.</li>` : ''}
        ${p.open.length ? '<li>There are open points below. They can change these numbers.</li>' : ''}
        <li>An estimate without order fees, not tax advice.</li></ul></div>`;
  renderPlanTry();
  renderPlanSum();
}

function renderPlanTry() {
  const x = taxPlan.positions.find((q) => planKey(q) === planPick), sold = planSold(x);
  const hints = [x.tax_free_first_eur ? `The first ${eur(x.tax_free_first_eur)} are coins bought until February 2021. They leave first and are tax-free, so they change nothing.` : '',
    x.cost_assumed ? 'The cost of some of these coins is not known. They count as bought for €0.' : '',
    x.wallet ? 'These coins are in your own wallet. If you move them to a broker to sell, they mix with the coins there and the result changes.' : ''].filter(Boolean);
  $('tp-try').innerHTML = `<div class="tp-lr"><label for="tp-amount">Sell ${esc(x.name)} for</label><output for="tp-amount" id="tp-out"></output></div>
    <input id="tp-amount" type="range" min="0" max="${Math.ceil(x.value_eur)}" step="1" value="${Math.round(sold)}">
    <div class="tp-lr mut"><span>€0</span><span>${eur(x.value_eur)}</span></div><p class="hint" id="tp-hint"></p>${hints.map((h) => `<p class="mut hint">${h}</p>`).join('')}`;
}

function renderPlanSum() {
  const p = taxPlan, gains = p.mode === 'GAINS', t = planTotals(), x = p.positions.find((q) => planKey(q) === planPick);
  document.querySelectorAll('[data-sold]').forEach((el) => { el.textContent = eur(planSold(p.positions.find((q) => planKey(q) === el.dataset.sold))); });
  $('tp-out').textContent = eur(planSold(x));
  $('tp-amount').setAttribute('aria-valuetext', eur(planSold(x)));
  $('tp-hint').textContent = t.over > Math.max(5, p.useful_eur * 0.005) ? (gains ? `That is ${eur(t.over)} more gain than your losses cover, so it costs ${eur(planTax(t.after))} of tax.` : 'That is more than you need. Selling less saves the same tax.')
    : t.over > -1 ? (gains ? 'This uses all of your losses.' : 'This is enough. Selling more saves no more tax this year.') : (gains ? `You could take ${eur(-t.over)} more gain without tax.` : `Another ${eur(-t.over)} of losses would still save tax.`);
  const row = (label, sub, value, cls = '') => `<div class="kv"><span>${label}${sub ? `<span class="mut tr-sub">${sub}</span>` : ''}</span><span class="${cls}">${value}</span></div>`;
  const sold = p.positions.filter((q) => planSold(q) > 0), before = planTax(p.result_eur), after = planTax(t.after);
  $('tp-sum').innerHTML = row(gains ? 'Losses left so far' : 'Taxable income so far', 'gains and income less losses already taken', eur(p.result_eur))
    + row(`${gains ? 'Gain' : 'Loss'} from ${sold.length > 1 ? 'these sales' : 'this sale'}`, '', eur(t.sum), gains ? 'pos' : 'neg') + row(t.after <= -0.5 ? 'Losses left after' : 'Taxable income after', '', eur(Math.abs(t.after) < 0.5 ? 0 : t.after))
    + row(term('kest', `Tax at ${pct(p.rate)}`), p.foreign_tax_eur ? 'less credited foreign tax' : '', Math.abs(before - after) >= 0.5 ? `<s class="mut">${eur(before)}</s> ${eur(after)}` : eur(after))
    + `<div class="kv a-sum"><span>${gains ? 'Tax these gains would cost otherwise' : 'You save'}<span class="mut tr-sub">${gains ? 'A broker may withhold it first. It comes back with the tax return' : planWay(sold)}</span></span><span class="tp-saved pos">${eur(t.saved)}</span></div>`;
}
// Brokers offset losses by themselves, but only within one broker, and coins apart from securities
const planWay = (sold) => (!sold.length ? 'Choose how much to sell' : sold.every((x) => x.coin) ? 'Comes back with the tax return, not by itself' : 'What your broker doesn’t pay back comes with the tax return');

$('tax-plan').addEventListener('input', (e) => {
  if (e.target.id !== 'tp-amount') return;
  planSell[planPick] = +e.target.value;
  renderPlanSum();
});
$('tax-plan').addEventListener('click', (e) => {
  const key = e.target.closest('[data-plan]')?.dataset.plan;
  if (!key || key === planPick) return;
  planPick = key;
  document.querySelectorAll('tr[data-plan]').forEach((tr) => { const on = tr.dataset.plan === key; tr.classList.toggle('on', on); tr.querySelector('button').setAttribute('aria-pressed', on); });
  renderPlanTry();
  renderPlanSum();
});
