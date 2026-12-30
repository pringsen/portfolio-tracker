// Tax basis per position, crypto transfers without a known other side, and the balance of cash accounts.
const TAX_SOURCES = { booked: 'purchased', traced: 'traced', known: 'entered by you', reward: 'staking or reward', assumed: 'assumed' };
const OPEN_EUR = 50;  // open entries of coins worth less than this now are folded
let tax = null, showOpen = false, openKind = null;

const coins = (q) => q.toLocaleString('en-US', { maximumFractionDigits: 6 });
const isoDay = (iso) => dayText(dayMs(iso));

async function loadTax(ready) {
  tax = ready ?? await api('/api/tax');
  renderTax();
}

function lotLine(l) {
  const when = !l.bought_from ? 'date unknown' : l.bought_from === l.bought_until ? isoDay(l.bought_from) : `${isoDay(l.bought_from)} to ${isoDay(l.bought_until)}`;
  return `<div class="lot"><span>${coins(l.quantity)}</span><span class="chip${l.source === 'assumed' ? ' warn' : ''}">${TAX_SOURCES[l.source]}</span>${l.tax_free ? '<span class="chip">tax-exempt</span>' : ''}<span class="mut">${when}, cost ${eur(l.cost_eur)}</span></div>`;
}

function renderTax() {
  const { year: y, if_sold: s, rate } = tax, rows = tax.positions.filter((p) => p.value_eur >= SMALL_EUR), small = tax.positions.length - rows.length;
  const kv = (name, value, cls = '') => `<div class="kv"><span>${name}</span><span class="${cls}">${value}</span></div>`;
  $('tax-now').innerHTML = `<div><h3>Tax year ${y.year}</h3>
      ${kv(term('realised', 'Realised gains'), signed(y.gains_eur))}${kv('Realised losses', eur(y.losses_eur))}${y.income_eur ? kv('Dividends and distributions, gross', eur(y.income_eur)) : ''}${y.deemed_eur ? kv(term('deemed', 'Deemed distributions of funds'), eur(y.deemed_eur)) : ''}${y.bank_interest_eur ? kv('Interest on bank deposits, gross', eur(y.bank_interest_eur)) : ''}${y.tax_free_eur ? kv(`${term('altbestand', 'Tax-exempt gain on legacy holdings')}`, signed(y.tax_free_eur)) : ''}
      ${kv('Tax base', eur(y.taxable_eur))}
      ${kv(term('kest', `KESt at ${pct(rate)}${y.bank_interest_eur ? ', bank interest at 25%' : ''}`), eur(y.tax_eur))}${kv('Withheld at source by brokers', eur(y.withheld_eur))}${y.foreign_credit_eur ? kv(term('foreigntax'), eur(y.foreign_credit_eur)) : ''}
      <div class="kv a-sum"><span>${y.balance_eur < 0 ? 'Tax refundable with the tax return' : 'Tax payable'}</span><span>${eur(Math.abs(y.balance_eur))}</span></div>${y.withheld_unknown.length ? `<p class="mut" style="margin:4px 0 0;font-size:12px">${esc(y.withheld_unknown.join(', '))} doesn’t tell the app what it withheld, so some of this may already be paid.</p>` : ''}<p style="margin:8px 0 0"><a href="/tax-return" style="text-decoration:underline">Numbers for the tax return</a></p></div>
    <div><h3>If you sold everything today</h3>
      ${kv(term('unrealised', 'Taxable unrealised gain or loss'), signed(s.taxable_gain_eur), tone(s.taxable_gain_eur))}${kv(term('altbestand', 'Tax-exempt unrealised gain'), signed(s.tax_free_gain_eur), tone(s.tax_free_gain_eur))}
      <div class="kv a-sum"><span>${s.tax_eur < 0 ? 'Reduction of this year’s tax' : term('deferred')}</span><span>${eur(Math.abs(s.tax_eur))}</span></div></div>`;
  $('tax-table').innerHTML = rows.length ? `<table class="t taxes"><thead><tr><th>Position</th><th class="r">${term('market')}</th><th class="r">${term('cost')}</th><th class="r">${term('taxbasis')}</th><th class="r">Taxable unrealised gain</th></tr></thead><tbody>` +
    rows.map((p) => `<tr><th scope="row" style="font-weight:500">${esc(p.name)}<div class="mut" style="font-size:12px;font-weight:400">${esc(p.broker)}</div>${p.lots.map(lotLine).join('')}</th><td class="r" data-l="Market value">${eur(p.value_eur)}</td><td class="r mut" data-l="Cost basis">${eur(p.performance_cost_eur)}</td><td class="r" data-l="Tax basis">${eur(p.tax_cost_eur)}</td><td class="r ${tone(p.taxable_gain_eur)}" data-l="Taxable unrealised gain">${signed(p.taxable_gain_eur)}${p.tax_free_gain_eur ? `<div class="mut" style="font-size:12px">${signed(p.tax_free_gain_eur)} tax-exempt</div>` : ''}</td></tr>`).join('') + '</tbody></table>'
      + (small ? `<p class="mut hint" style="margin:10px 0 0">${small} position${small > 1 ? 's' : ''} under ${eur(SMALL_EUR)} not shown.</p>` : '')
    : '<div class="empty">No positions yet.</div>';
  renderOpen();
}

// ---- Unreconciled crypto transfers ----
function openRowHtml(kind, r) {
  const n = r.note, what = kind === 'left' ? `${coins(r.quantity)} ${esc(r.symbol)} left ${esc(r.broker)}` : kind === 'linked' ? `${coins(r.quantity)} ${esc(r.symbol)} left ${esc(r.broker)}` : `${coins(r.quantity)} ${esc(r.symbol)} arrived at ${esc(r.broker)}`;
  const state_ = kind === 'linked' ? `arrived at ${esc(r.to.broker)} on ${isoDay(r.to.date)}` : n?.kind === 'LOST' ? 'lost' : n?.kind === 'COST' ? `bought on ${isoDay(n.bought)} for ${eur(n.cost_eur)}`
    : kind === 'left' ? `tax basis ${eur(r.tax_cost_eur)}` : 'counted with a cost basis of €0';
  return `<li><div class="txt"><div class="nm">${what}</div><div class="mut">${isoDay(r.date)} · ${state_} · worth ${eur(r.value_now_eur)} now${n?.text ? ' · ' + esc(n.text) : ''}</div></div>
    <div class="acts">${n || kind === 'linked' ? `<button type="button" class="link" data-undo="${r.id}">Undo</button>` : `<button type="button" class="btn ghost small" data-explain="${r.id}" data-kind="${kind}">${kind === 'left' ? 'Where did they go?' : 'Where are they from?'}</button>`}</div></li>`;
}

function renderOpen() {
  const all = ['arrived', 'left', 'linked'].flatMap((kind) => tax.open[kind].map((r) => [kind, r]));
  const main = all.filter(([kind, r]) => r.value_now_eur >= OPEN_EUR || r.note || kind === 'linked'), rest = all.length - main.length;
  $('coin-open').hidden = !all.length;
  $('coin-list').innerHTML = (showOpen ? all : main).map(([kind, r]) => openRowHtml(kind, r)).join('')
    + (rest ? `<li><button type="button" class="link" data-more>${showOpen ? 'Hide' : 'Show'} ${rest} under ${eur(OPEN_EUR)}</button></li>` : '');
}

function openCoinDialog(kind, r) {
  openKind = [kind, r];
  const later = tax.open.arrived.filter((a) => a.symbol === r.symbol && a.date >= r.date && a.note?.kind !== 'COST');
  $('coin-title').textContent = kind === 'left' ? `Where did ${coins(r.quantity)} ${r.symbol} go?` : `Where are ${coins(r.quantity)} ${r.symbol} from?`;
  $('coin-body').innerHTML = kind === 'left' ? `<div class="picks">
      ${later.map((a, i) => `<label class="check"><input type="radio" name="coin-to" value="${a.id}"${i ? '' : ' checked'}> They arrived at ${esc(a.broker)} on ${isoDay(a.date)} (${coins(a.quantity)} ${esc(a.symbol)})</label>`).join('')}
      <label class="check"><input type="radio" name="coin-to" value="LOST"${later.length ? '' : ' checked'}> They are lost (keys lost, theft, a provider went bankrupt)</label></div>
      <p class="mut" style="margin:0;font-size:12px">Linked coins keep their date and cost. Lost coins lower your return, but usually not your tax.</p>`
    : `<div class="fields"><fieldset><label>Bought on<input type="date" id="coin-bought" max="${r.date}" required></label><label>Cost of all ${coins(r.quantity)} ${esc(r.symbol)}, €<input type="number" id="coin-cost" min="0" step="any" inputmode="decimal" required></label></fieldset></div>
      <p class="mut" style="margin:0;font-size:12px">Only enter what you can prove, for example with an old statement. If they came from one of your accounts here, choose the coins that left there instead. Without an entry, they count as bought for €0 after February 2021.</p>`;
  $('coin-text').value = '';
  say($('coin-note'), 'busy', '');
  $('coin-dialog').showModal();
}

document.body.insertAdjacentHTML('beforeend', `<dialog id="coin-dialog" aria-labelledby="coin-title"><form id="coin-form" novalidate>
  <h2 id="coin-title"></h2><div id="coin-body" style="display:flex;flex-direction:column;gap:12px"></div>
  <div class="fields"><label>Note (optional)<input id="coin-text" maxlength="256"></label></div>
  <div id="coin-note" role="status" hidden></div>
  <div class="actions dlg-actions"><button type="button" class="btn ghost" id="coin-cancel">Cancel</button><button class="btn">Save</button></div></form></dialog>
<dialog id="cash-dialog" aria-labelledby="cash-title"><form id="cash-form" novalidate>
  <h2 id="cash-title"></h2>
  <div class="fields"><fieldset><label>Balance, €<input type="number" id="cash-eur" step="any" inputmode="decimal"></label><label>At the end of<input type="date" id="cash-on"></label></fieldset></div>
  <p class="mut" style="margin:0;font-size:12px">From your account statement. Enter a loan with a minus. Bookings after that day are added. Leave the balance empty to add up all bookings instead.</p>
  <div id="cash-note" role="status" hidden></div>
  <div class="actions dlg-actions"><button type="button" class="btn ghost" id="cash-cancel">Cancel</button><button class="btn">Save</button></div></form></dialog>`);

const afterTax = () => reload();

$('coin-list').addEventListener('click', async (e) => {
  const d = e.target.dataset;
  if ('more' in d) { showOpen = !showOpen; return renderOpen(); }
  if (d.explain) return openCoinDialog(d.kind, tax.open[d.kind].find((r) => r.id === +d.explain));
  if (d.undo) { e.target.disabled = true; await api(`/api/transactions/${d.undo}/note`, { method: 'DELETE' }); await afterTax(); }
});
$('coin-cancel').addEventListener('click', () => $('coin-dialog').close());
$('coin-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const [kind, r] = openKind, to = document.querySelector('[name=coin-to]:checked')?.value, text = $('coin-text').value;
  if (kind === 'arrived' && (!$('coin-bought').value || !$('coin-cost').value || !$('coin-cost').validity.valid)) return say($('coin-note'), 'err', 'Enter the day and the cost.');
  const json = kind === 'arrived' ? { kind: 'COST', bought: $('coin-bought').value, cost_eur: +$('coin-cost').value, text } : to === 'LOST' ? { kind: 'LOST', text } : { kind: 'SENT', to_id: +to, text };
  try {
    await api(`/api/transactions/${r.id}/note`, { method: 'PUT', json });
    $('coin-dialog').close();
    await afterTax();
  } catch (err) { say($('coin-note'), 'err', err.message); }
});

// ---- Cash accounts ----
let cashAccount = null;
$('cash-list').addEventListener('click', (e) => {
  if (!e.target.dataset.cash) return;
  cashAccount = state.summary.cash_accounts.find((c) => c.broker_id === +e.target.dataset.cash);
  $('cash-title').textContent = `Cash account at ${cashAccount.broker}`;
  $('cash-eur').value = cashAccount.balance_eur;
  $('cash-on').value = $('cash-on').max = new Date().toLocaleDateString('sv');
  say($('cash-note'), 'busy', '');
  $('cash-dialog').showModal();
});
$('cash-cancel').addEventListener('click', () => $('cash-dialog').close());
$('cash-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const value = $('cash-eur').value;
  if (!$('cash-eur').validity.valid) return say($('cash-note'), 'err', 'The balance must be a number.');
  try {
    await api('/api/brokers/' + cashAccount.broker_id, { method: 'PATCH', json: { cash_eur: value === '' ? null : +value, cash_on: $('cash-on').value || null } });
    $('cash-dialog').close();
    await afterTax();
  } catch (err) { say($('cash-note'), 'err', err.message); }
});
function renderCash(s) {
  $('cash-list').innerHTML = s.cash_accounts.map((c) => `<div class="kv" style="border:0;padding:6px 0"><span>${c.balance_eur < 0 ? term('lombard') : 'Of this, cash'} at ${esc(c.broker)}<div class="mut" style="font-size:12px">${c.synced ? 'balance from the sync of ' + isoDay(c.statement_date) : `${c.from_statement ? 'statement of ' + isoDay(c.statement_date) + ' plus bookings' : 'sum of all bookings'} · <button type="button" class="link" style="padding:0" data-cash="${c.broker_id}">correct</button>`}</div></span><span class="${c.balance_eur < 0 ? 'neg' : ''}">${eur(c.balance_eur)}</span></div>`).join('');
}
