// The list of all transactions, with a panel to change the one that is picked.
const TX_TYPES = { BUY: 'Buy', SELL: 'Sell', DIVIDEND: 'Dividend', INTEREST: 'Interest', DEPOSIT: 'Deposit', WITHDRAWAL: 'Withdrawal', FEE: 'Fee', TAX: 'Tax', REBOOKING: 'Rebooking' };
const TX_CHIPS = { BUY: '', SELL: ' warn' };
const TX_SOURCES = { csv: 'From a file', api: 'From a sync', manual: 'Entered by hand', wallet: 'From the blockchain' };
const TX_LABELS = { date: 'Date', type: 'Type', asset_id: 'Asset', broker_id: 'Broker', quantity: 'Quantity', amount_eur: 'Amount', fee_eur: 'Fee', tax_withheld_eur: 'Tax withheld', foreign_tax_eur: 'Foreign tax', realized_pnl_eur: 'Realised gain' };
const TX_PAGE = 100;
let txOptions = null, txRows = [], txTotal = 0, txPicked = null, txAsked = 0, txPreview = 0, txTimer;

const units = (v) => v.toLocaleString('en-US', { maximumFractionDigits: 8 });
const cents = (v) => (v == null ? '–' : eur(v, 2));
const plusCents = (v) => (v > 0 ? '+' : '') + eur(v, 2);
const txKey = (t) => (t.deleted_id ? 'd' + t.deleted_id : 't' + t.id);
const txName = (t) => t.asset || { DEPOSIT: 'Cash paid in', WITHDRAWAL: 'Cash taken out' }[t.type] || 'Cash';
const isEdited = (t) => Object.keys(t.before || {}).length > 0;

// ---- The list ----
async function loadTxOptions() {
  txOptions = await api('/api/transactions/options');
  const fill = (id, all, list) => { const keep = $(id).value; $(id).innerHTML = `<option value="">${all}</option>` + list.map(([v, text]) => `<option value="${v}">${esc(text)}</option>`).join(''); $(id).value = keep; };
  fill('tx-type', 'All types', Object.entries(TX_TYPES));
  fill('tx-broker', 'All brokers', txOptions.brokers.map((b) => [b.id, b.name]));
  fill('tx-year', 'All years', txOptions.years.map((y) => [y, y]));
}

// `count`: how many rows to have afterwards. `more`: keep those that are there.
async function loadTxs({ more = false, count = TX_PAGE } = {}) {
  const asked = ++txAsked, show = $('tx-show').value, q = $('tx-q').value.trim(), type = $('tx-type').value, broker = +$('tx-broker').value, year = $('tx-year').value;
  let rows, total;
  if (show === 'deleted') {
    const has = (t) => `${t.asset || ''} ${t.broker}`.toLowerCase().includes(q.toLowerCase());
    rows = (await api('/api/transactions/deleted')).filter((t) => has(t) && (!type || t.type === type) && (!broker || t.broker_id === broker) && (!year || t.date.startsWith(year)));
    total = rows.length;
  } else {
    rows = more ? txRows : [];
    do {
      const query = new URLSearchParams({ q, limit: Math.min(more ? TX_PAGE : count - rows.length, 500), offset: rows.length, ...(type && { type }), ...(broker && { broker_id: broker }), ...(year && { year }), ...(show && { edited: true }) });
      const r = await api('/api/transactions?' + query);
      rows = rows.concat(r.transactions); total = r.total;
      if (!r.transactions.length) break;
    } while (!more && rows.length < Math.min(count, total));
  }
  if (asked !== txAsked) return;  // the filters changed meanwhile
  txRows = rows; txTotal = total;
  renderTxs();
}

function renderTxs() {
  const filtered = ['tx-q', 'tx-type', 'tx-broker', 'tx-year', 'tx-show'].some((id) => $(id).value);
  $('tx-table').innerHTML = !txRows.length ? `<div class="empty">${filtered ? 'No transactions match this.' : 'No transactions yet. Import a file or connect an account under Accounts.'}</div>`
    : `<table class="t"><thead><tr><th>Date</th><th>Type</th><th>Asset</th><th class="r qty">Quantity</th><th class="r">Amount</th></tr></thead><tbody>${txRows.map((t) => {
      const on = txPicked && txKey(txPicked) === txKey(t);
      return `<tr data-tx="${txKey(t)}" class="${on ? 'on' : ''}"><td>${esc(isoDay(t.date))}</td><td><span class="chip${TX_CHIPS[t.type] ?? ' plain'}">${TX_TYPES[t.type] || esc(t.type)}</span></td>
        <td class="what"><button type="button" class="tx-pick" aria-pressed="${!!on}">${esc(txName(t))}</button><div class="mut" style="font-size:12px">${esc(t.broker)}${isEdited(t) ? ' · edited' : ''}</div></td>
        <td class="r qty">${t.quantity ? units(t.quantity) : ''}</td><td class="r" style="font-weight:500">${t.amount_eur ? plusCents(t.amount_eur) : '–'}</td></tr>`;
    }).join('')}</tbody></table>`;
  const left = txTotal - txRows.length;
  $('tx-more').innerHTML = !txRows.length ? '' : left > 0 ? `<button type="button" class="btn ghost">Show ${Math.min(left, TX_PAGE)} more of ${left.toLocaleString('en-US')}</button>`
    : `<p class="mut" style="font-size:12px">${txTotal.toLocaleString('en-US')} transaction${txTotal === 1 ? '' : 's'}</p>`;
}

// ---- The panel ----
function txField(t, name, input) {
  return `<label>${TX_LABELS[name]}${name.endsWith('_eur') ? ', €' : ''}${input}</label>`;
}

function renderTxPanel() {
  const t = txPicked, el = $('tx-panel');
  el.classList.toggle('open', !!t);
  if (!t) { el.innerHTML = '<div class="empty">Pick a transaction from the list.</div>'; return; }
  const head = (title, sub) => `<div class="keyhead"><div><h2>${title}</h2><div class="mut" style="font-size:13px">${esc(sub)}</div></div><button type="button" class="dlg-x" data-do="close" aria-label="Close">×</button></div>`;
  const facts = `<div>${Object.keys(TX_LABELS).map((f) => [f, txValue(t, f)]).filter(([f, v]) => v !== '–' && (t[f] || ['date', 'type', 'broker_id'].includes(f))).map(([f, v]) => `<div class="kv"><span class="mut">${TX_LABELS[f]}</span><span style="text-align:right">${esc(v)}</span></div>`).join('')}</div>`;
  if (t.deleted_id) {
    el.innerHTML = `<form>${head('Deleted transaction', 'It counts nowhere, and imports don’t bring it back')}${facts}<div class="note" id="tx-say" role="status" hidden></div><div class="actions"><button type="button" class="btn" data-do="bring-back">Bring it back</button></div></form>`;
    return;
  }
  if (t.fixed) { el.innerHTML = `<form>${head('Transaction', TX_SOURCES[t.source] || '')}${facts}<p class="mut" style="margin:0;font-size:13px">${esc(t.fixed)}</p></form>`; return; }
  const off = (f) => (t.locked.includes(f) ? ' disabled' : ''), pick = (list, value) => list.map(([v, text]) => `<option value="${v}"${String(v) === String(value ?? '') ? ' selected' : ''}>${esc(text)}</option>`).join('');
  const number = (f) => txField(t, f, `<input type="number" step="any" inputmode="decimal" name="${f}" value="${t[f] ?? ''}"${f === 'realized_pnl_eur' ? '' : ' required'}${off(f)}>`);
  const select = (f, list) => txField(t, f, `<select name="${f}"${off(f)}>${pick(list, t[f])}</select>`);
  const brokers = txOptions.brokers.filter((b) => !b.wallet || b.id === t.broker_id).map((b) => [b.id, b.name]);
  el.innerHTML = `<form id="tx-form">${head('Edit transaction', TX_SOURCES[t.source] || '')}
    <div class="fields"><fieldset>${txField(t, 'date', `<input type="date" name="date" value="${t.date}" max="${today()}" required${off('date')}>`)}
      ${select('type', Object.entries(TX_TYPES).filter(([k]) => k !== 'REBOOKING'))}
      <div class="wide">${select('asset_id', [['', 'None (cash)'], ...txOptions.assets.map((a) => [a.id, a.name])])}</div>
      <div class="wide">${select('broker_id', brokers)}</div>
      ${number('quantity')}${number('amount_eur')}${number('fee_eur')}${number('tax_withheld_eur')}
      ${t.foreign_tax_eur || 'foreign_tax_eur' in t.before || ['DIVIDEND', 'INTEREST'].includes(t.type) ? number('foreign_tax_eur') : ''}${t.type === 'SELL' || t.realized_pnl_eur != null ? number('realized_pnl_eur') : ''}</fieldset></div>
    ${t.locked_why ? `<p class="mut" style="margin:0;font-size:12px">${esc(t.locked_why)}</p>` : ''}
    ${t.tax_estimated ? '<p class="mut" style="margin:0;font-size:12px"><span class="chip warn">Estimate</span> Flatex reports fee and tax of a sale as one amount. If you know them, enter them here.</p>' : ''}
    ${isEdited(t) ? `<div class="tx-before"><div style="font-weight:600">Before your edits</div>${Object.keys(t.before).map((f) => `<div class="kv" style="border:0;padding:3px 0"><span class="mut">${TX_LABELS[f]}</span><span>${esc(txValue({ ...t, ...t.before, broker: t.before_broker, asset: t.before_asset }, f))}</span></div>`).join('')}<button type="button" class="link" data-do="undo">Put these values back</button></div>` : ''}
    <div class="tx-foot"><div id="tx-effect" class="tx-effect" aria-live="polite" hidden></div><div class="note" id="tx-say" role="status" hidden></div>
    <div class="actions" id="tx-actions"><button type="submit" class="btn" disabled>Save</button><button type="button" class="btn ghost" data-do="cancel" disabled>Cancel</button><button type="button" class="link neg" data-do="delete" style="margin-left:auto">Delete</button></div></div></form>`;
}

function txValue(t, f) {
  if (f === 'date') return isoDay(t.date);
  if (f === 'type') return TX_TYPES[t.type] || t.type;
  if (f === 'broker_id') return t.broker || '–';
  if (f === 'asset_id') return t.asset || '–';
  return f === 'quantity' ? units(t.quantity) : cents(t[f]);
}

// What the form says, as the server wants it; null if a field is empty or not a number.
function txFormValues() {
  const form = $('tx-form'), out = {};
  for (const f of Object.keys(TX_LABELS)) {
    const input = form.elements[f];
    if (!input) { out[f] = txPicked[f]; continue; }
    if (f === 'date' || f === 'type') out[f] = input.value;
    else if (f === 'broker_id' || f === 'asset_id') out[f] = input.value ? +input.value : null;
    else if (input.value === '' && f === 'realized_pnl_eur' && !input.validity.badInput) out[f] = null;
    else out[f] = input.value === '' ? NaN : +input.value;
    if (Number.isNaN(out[f]) || out[f] === '') return null;
  }
  return out;
}
function txDirty() {
  if (!$('tx-form')) return false;
  const now = txFormValues();
  return !now || Object.keys(TX_LABELS).some((f) => now[f] !== txPicked[f]);
}

function effectHtml(changes, lead) {
  const show = { cash: ['Cash at ', cents], units: ['Units of ', units], cost: ['Cost of ', cents], net_worth: ['Net worth', cents] };
  return `<div style="font-weight:600">${lead}</div>` + (changes.length ? changes.map((c) => `<div class="kv"><span class="mut">${show[c.what][0]}${esc(c.name)}</span><span>${show[c.what][1](c.before)} → ${show[c.what][1](c.after)}</span></div>`).join('')
    : '<div class="mut">Cash, positions and net worth stay the same.</div>');
}

// After each input: what saving would do, worked out by the server.
function txChanged() {
  const dirty = txDirty(), asked = ++txPreview, values = txFormValues(), url = `/api/transactions/${txPicked.id}/preview`;
  document.querySelectorAll('#tx-actions .btn').forEach((b) => { b.disabled = !dirty || (b.type === 'submit' && !values); });
  say($('tx-say'), '', '');
  clearTimeout(txTimer);
  if (!dirty || !values) { $('tx-effect').hidden = true; return; }
  txTimer = setTimeout(async () => {
    let html;
    try { html = effectHtml((await api(url, { method: 'POST', json: values })).changes, 'After saving'); }
    catch (err) { html = `<div class="neg">${esc(err.message)}</div>`; }
    if (asked === txPreview && $('tx-effect')) { $('tx-effect').innerHTML = html; $('tx-effect').hidden = false; }
  }, 350);
}

const leaveTx = () => !txDirty() || confirm('Discard what you changed in this transaction?');
function pickTx(t) {
  ++txPreview; clearTimeout(txTimer);
  txPicked = t;
  renderTxs(); renderTxPanel();
  if (t) $('tx-panel').scrollTop = 0;
}

// Runs a change, then shows the list as it is now. `done` returns the transaction to keep open.
async function txDo(work, done) {
  ++txPreview; clearTimeout(txTimer);
  const buttons = [...document.querySelectorAll('#tx-panel button')], were = buttons.map((b) => b.disabled);
  buttons.forEach((b) => { b.disabled = true; });
  let r;
  try { r = await work(); }
  catch (err) { buttons.forEach((b, i) => { b.disabled = were[i]; }); say($('tx-say'), 'err', err.message); return; }
  const next = done(r);
  pickTx(matchMedia('(max-width:980px)').matches ? null : next);  // there the panel covers the list
  await Promise.all([loadTxOptions(), loadTxs({ count: Math.max(txRows.length, TX_PAGE) })]).catch((err) => say($('tx-note'), 'err', `Saved, but the list could not be loaded again: ${err.message}`));
}
function txNote(text, undo) {
  say($('tx-note'), 'ok', text);
  if (!undo) return;
  const b = Object.assign(document.createElement('button'), { type: 'button', className: 'link', textContent: 'Undo' });
  b.style.marginLeft = '8px';
  b.addEventListener('click', async () => {
    b.disabled = true;
    try { await undo(); } catch (err) { say($('tx-note'), 'err', err.message); }
  });
  $('tx-note').append(b);
}

function askDeleteTx() {
  const t = txPicked, asked = ++txPreview;
  clearTimeout(txTimer);
  $('tx-effect').hidden = false;
  $('tx-effect').innerHTML = '<div class="mut">Working out what this changes…</div>';
  $('tx-actions').innerHTML = '<button type="button" class="btn" data-do="delete-now" style="background:var(--neg)">Delete it</button><button type="button" class="btn ghost" data-do="cancel">Keep it</button>';
  api(`/api/transactions/${t.id}/preview`, { method: 'POST' }).then((r) => effectHtml(r.changes, 'After deleting'), (err) => `<div class="neg">${esc(err.message)}</div>`)
    .then((html) => { if (asked === txPreview && $('tx-effect')) $('tx-effect').innerHTML = html; });
}

const bringBack = (id) => api(`/api/transactions/deleted/${id}/restore`, { method: 'POST' });
const TX_ACTIONS = {
  close: () => leaveTx() && pickTx(null),
  cancel: () => pickTx(txPicked),
  undo: () => txDo(() => api(`/api/transactions/${txPicked.id}/undo`, { method: 'POST' }), (t) => { txNote('The values from before your edits are back.'); return t; }),
  delete: askDeleteTx,
  'delete-now': () => { const name = txName(txPicked), day = isoDay(txPicked.date); return txDo(() => api(`/api/transactions/${txPicked.id}`, { method: 'DELETE' }), (r) => {
    txNote(`Deleted: ${name}, ${day}.`, async () => { const t = await bringBack(r.deleted_id); txNote('It is back.'); pickTx(t); await loadTxs({ count: Math.max(txRows.length, TX_PAGE) }); });
    return null;
  }); },
  'bring-back': () => txDo(() => bringBack(txPicked.deleted_id), () => { txNote('It is back in your transactions.'); return null; }),
};

function initTxs() {
  const failed = (err) => say($('tx-note'), 'err', err.message);
  let typing;
  $('tx-filters').addEventListener('input', (e) => { clearTimeout(typing); typing = setTimeout(() => loadTxs().catch(failed), e.target.id === 'tx-q' ? 250 : 0); });
  $('tx-table').addEventListener('click', (e) => {
    const key = e.target.closest('tr[data-tx]')?.dataset.tx; if (!key || (txPicked && txKey(txPicked) === key) || !leaveTx()) return;
    say($('tx-note'), '', '');
    pickTx(txRows.find((t) => txKey(t) === key));
  });
  $('tx-more').addEventListener('click', (e) => { if (e.target.closest('button')) { e.target.disabled = true; loadTxs({ more: true }).catch(failed); } });
  $('tx-panel').addEventListener('input', () => $('tx-form') && txChanged());
  $('tx-panel').addEventListener('click', (e) => TX_ACTIONS[e.target.closest('[data-do]')?.dataset.do]?.());
  $('tx-panel').addEventListener('submit', (e) => {
    e.preventDefault();
    const values = txFormValues(); if (!values || !txDirty()) return;
    txDo(() => api(`/api/transactions/${txPicked.id}`, { method: 'PUT', json: values }), (t) => { txNote('Saved.'); return t; });
  });
  window.addEventListener('beforeunload', (e) => { if (txDirty()) e.preventDefault(); });
  renderTxPanel();
  loadTxOptions().then(() => loadTxs()).catch(failed);
}
if (view === 'transactions') initTxs();
