// The tax return for income from capital (form E 1kv): steps on the left, the number for each field on the right.
const WHERE_REPORT = { Flatex: 'In the online banking mailbox', Bitpanda: 'Ask for the tax report in your account' };
const TAX_KINDS = { SHARE: 'share or bond', FUND: 'fund or ETF', DERIVATIVE: 'derivative (certificate, ETC, ETP)' };
const FIELD_TERMS = { 899: 'kest', 936: 'deemed', 937: 'deemed', 984: 'foreigntax', 998: 'foreigntax' };
const REPORT_GROUPS = [['Shares, funds and derivatives', [862, 981, 891, 982, 895, 897, 936]], ['Crypto', [171, 173, 175]], ['Tax', [899, 984]], ['Interest on bank deposits', [860]]];
const NO_KEST_GROUPS = [['Shares, funds and derivatives', [863, 994, 892, 995, 896, 898, 937]], ['Crypto', [172, 174, 176]], ['Tax', [998]], ['Interest on bank deposits', [861]]];
let ret = null, retField = null, retForm = null, retShown = '';

const money = (v) => (v < 0 ? '−' : '') + Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const formMoney = (v) => v.toFixed(2).replace('.', ',');  // the way FinanzOnline takes it
const plural = (n, one, many = one + 's') => `${n} ${n === 1 ? one : many}`;

// "1.234,56", "1,234.56", "1234.56" or "1.234". A single separator with three digits after it groups thousands.
function parseMoney(text) {
  let s = text.replace(/[\s€]/g, '').replace('−', '-');
  if (!s) return null;
  const last = Math.max(s.lastIndexOf(','), s.lastIndexOf('.')), both = s.includes(',') && s.includes('.'), decimals = s.length - last - 1;
  if (last >= 0) s = both || decimals !== 3 ? s.slice(0, last).replace(/[.,]/g, '') + '.' + s.slice(last + 1) : s.replace(/[.,]/g, '');
  return /^-?\d+(\.\d{0,2})?$/.test(s) || /^-?\.\d{1,2}$/.test(s) ? +s : NaN;
}

async function loadTaxReturn(year) {
  if (view !== 'tax-return') return;
  const now = new Date(), asked = year ?? ret?.year ?? (+new URLSearchParams(location.search).get('year') || 0);
  // Until the end of June, the return to work on is the one of the year before
  const usual = now.getMonth() < 6 ? now.getFullYear() - 1 : now.getFullYear();
  let r = await api('/api/tax-return/' + (asked >= 2022 && asked <= now.getFullYear() ? asked : usual));
  if (!r.years.includes(r.year)) r = await api('/api/tax-return/' + r.years[0]);
  showTaxReturn(r);
  await Promise.all([loadTaxPlan(), loadDocuments()]);
}
function showTaxReturn(r) {
  const state_ = JSON.stringify([r, retField]);
  if (state_ === retShown) return;  // so that nothing jumps when prices are refreshed
  ret = r;
  if (!r.fields.some((f) => f.field === retField)) retField = r.fields[0]?.field ?? null;
  retShown = JSON.stringify([r, retField]);
  renderTaxReturn();
}

function taxReturnHeadline() {
  if (!ret) return;
  const { year, totals: t, fields, filed_on, must_file, open } = ret, b = t.balance_eur;
  const about = open.some((o) => ['payment', 'kest', 'gain'].includes(o.kind)) || ret.brokers.some((x) => x.withholds_kest && !x.report?.complete) ? 'about ' : '';
  $('headline').textContent = `${year}: ` + (!fields.length ? 'nothing to declare' : b <= -1 ? `${about}${eur(-b)} back` : b >= 1 ? `${about}${eur(b)} to pay` : 'nothing to pay or get back');
  $('subline').innerHTML = !fields.length ? 'The app knows of no income from capital in this year.' : filed_on ? `Filed on ${isoDay(filed_on)}. The numbers below still change if your data does.`
    : must_file ? `You have income without ${term('kest', 'KESt')}, so you have to file, in FinanzOnline by ${isoDay(ret.file_by)}.`
    : b <= -1 ? `Filing is voluntary, but it is how you get the money. You have until ${isoDay(ret.file_by)}.` : b < 1 ? 'Your brokers have settled the tax. You don’t have to file for this income.' : `Check the open points first: usually brokers withhold all of the tax.`;
}

const step = (n, title, body) => `<section class="tr-step"><div class="tr-h"><span aria-hidden="true">${n}</span><h2>${title}</h2></div>${body}</section>`;
function question(key, title, sub) {
  const v = ret.answers[key];
  return `<fieldset class="tr-q"><legend>${title}<span class="mut">${sub}</span></legend><div class="tr-yn">${[[true, 'Yes'], [false, 'No']].map(([value, text]) => `<label><input type="radio" name="${key}" value="${value}"${v === value ? ' checked' : ''}>${text}</label>`).join('')}</div></fieldset>`;
}
function renderSteps() {
  const { year, brokers } = ret, need = brokers.filter((b) => b.withholds_kest || b.report?.complete);
  const reports = need.map((b) => { const done = b.report?.complete; return `<div class="tr-line"><div><b>${esc(b.name)}</b><div class="mut">${done ? `Added on ${isoDay(b.report.on)}` : WHERE_REPORT[b.name] || 'Ask your broker for it'}</div></div><button type="button" class="btn ${done ? 'ghost' : ''}" data-report="${b.id}" aria-label="${done ? 'Change' : 'Add'} the tax report of ${esc(b.name)}">${done ? 'Change' : 'Add'}</button></div>`; }).join('');
  $('tr-steps').innerHTML = step(1, 'Add the broker reports', `<p class="mut">${ret.reports_by ? `The ${term('taxreport', 'tax report')} has the same field numbers. Ask for it once: brokers send it by ${isoDay(ret.reports_by)}.` : `Reports with field numbers exist for income since 2025. For ${year}, use the yearly tax statement of your broker if you have one.`}</p>${reports || '<p class="mut">No broker withheld tax in this year.</p>'}`)
    + step(2, 'Answer two questions', question('sold_elsewhere', 'Did you sell shares or coins anywhere that isn’t in this app?', 'Income without Austrian KESt over €22 a year must be declared.')
      + question('family_allowance', `Did anyone receive family allowance (Familienbeihilfe) for you in ${year}?`, 'For you, not for your children. The form asks for it in section 3.'))
    + step(3, 'Copy the numbers', `<p>Copy them from the table into form E&nbsp;1kv in FinanzOnline, by ${isoDay(ret.file_by)}.</p>${ret.over ? '' : `<p class="mut">${year} isn’t over yet, so the numbers can still change.</p>`}${ret.filed_on ? `<p><span class="chip">Filed on ${isoDay(ret.filed_on)}</span></p>` : ''}<button type="button" class="btn ghost" data-filed="${!ret.filed_on}">${ret.filed_on ? 'Not filed after all' : 'Mark as filed'}</button>`);
}

function whatIs(f) {
  const n = f.items.length;
  if (!n) return 'from the report';
  return f.items.every((i) => i.what === 'sale') ? plural(n, 'sale') : f.items.every((i) => i.what === 'payment') ? plural(n, 'payment') : plural(n, 'tax booking');
}
const brokerCell = (f, b) => {
  const c = f.brokers.find((x) => x.broker_id === b.id);
  if (!c) return '<span class="mut">0.00</span>';
  if (c.by_hand || c.derived) return `${money(c.final_eur)}<span class="mut tr-sub">${c.by_hand ? 'by hand' : 'worked out'}</span>`;
  if (c.missing) return `<span class="chip warn">${c.app_eur ? money(c.app_eur) + ' + ?' : f.field === '899' ? 'unknown' : 'missing'}</span>`;
  return c.app_eur ? money(c.app_eur) : '<span class="mut">0.00</span>';
};
const differing = (f) => f.brokers.filter((c) => c.report_eur != null && c.app_eur != null && Math.abs(c.report_eur - c.app_eur) >= 1);
const reported = (f) => f.brokers.filter((c) => c.report_eur != null);
function renderTable() {
  const { fields, brokers } = ret;
  if (!fields.length) { $('tr-table').innerHTML = '<div class="empty">Nothing to declare.</div>'; return; }
  const anyReport = brokers.some((b) => b.report?.complete);
  const report = (f) => (!anyReport ? '<span class="mut">not in yet</span>' : money(reported(f).reduce((s, c) => s + c.report_eur, 0)) + (differing(f).length ? '<span class="chip warn tr-sub">differs</span>' : ''));
  $('tr-table').innerHTML = `<table class="t tr-t"><thead><tr><th>Field</th><th>What it is</th>${brokers.map((b) => `<th class="r">${esc(b.name)}</th>`).join('')}<th class="r">Broker reports</th><th class="r">Enter in form</th><th></th></tr></thead><tbody>${fields.map((f) => `<tr class="${f.field === retField ? 'on' : ''}">
    <th scope="row"><span class="tr-no">${f.field}</span></th><td class="what"><button type="button" class="tr-pick" data-field="${f.field}" aria-pressed="${f.field === retField}">${esc(f.name)}</button><span class="mut tr-sub">${whatIs(f)}</span></td>
    ${brokers.map((b) => `<td class="r" data-l="${esc(b.name)}">${brokerCell(f, b)}</td>`).join('')}<td class="r" data-l="Broker reports">${report(f)}</td>
    <td class="r enter" data-l="Enter in form">${f.enter_eur == null ? '<span class="chip warn">open</span>' : `<b>${money(f.enter_eur)}</b>${f.open ? '<span class="chip warn tr-sub">incomplete</span>' : ''}`}</td><td class="r copy">${!f.enter_eur ? '' : `<button type="button" class="btn ghost small" data-copy="${f.field}" aria-label="Copy the number for field ${f.field}">Copy</button>`}</td></tr>`).join('')}</tbody></table>`;
}

const BEHIND = {
  981: 'Sales with a gain.', 891: 'Sales with a loss. Enter it without a minus.', 895: 'Certificates and exchange-traded products (ETP, ETC) are derivatives for the tax office. Enter the loss without a minus.', 982: 'Certificates and exchange-traded products (ETP, ETC) are derivatives for the tax office.',
  897: 'The taxed part of what your funds paid out, before tax. It can be less than the payment.', 936: 'Worked back from the tax your broker booked. Losses it had already offset are added back.', 173: 'Sales for euros, after order fees. Swaps between coins don’t count.', 175: 'Sales for euros, after order fees. Brokers keep these losses apart from shares and funds, so only the tax return offsets them.',
  899: 'What your brokers withheld, less what they paid back after losses.', 984: 'At most 15% of the payment counts.', 860: 'Taxed at 25%. Losses can’t be offset against it.',
};
function renderBehind() {
  const f = ret.fields.find((x) => x.field === retField), box = $('tr-behind');
  box.hidden = !f;
  if (!f) return;
  const sale = f.items.some((i) => i.what === 'sale'), loss = ret.loss_fields.includes(f.field), pair = Object.keys(BEHIND).find((k) => ret.names[f.field].startsWith(ret.names[k]));
  const more = (i) => (i.net_eur != null ? `${money(i.net_eur)} after tax` : i.tax_eur != null ? `from ${money(i.tax_eur)} of tax${i.offset_eur ? `, plus ${money(i.offset_eur)} of losses` : ''}` : i.paid_eur != null ? `${money(i.paid_eur)} paid` : '');
  const amount = (i) => (i.amount_eur == null ? (f.open ? '<span class="chip warn">missing</span>' : '<span class="mut">in the total</span>') : sale ? `<span class="${loss ? 'neg' : 'pos'}">${loss ? '−' : '+'}${money(i.amount_eur)}</span>` : money(i.amount_eur));
  const units = (q) => q.toLocaleString('en-US', { maximumFractionDigits: 6 }), what = (i) => (f.field === '899' ? { sell: 'Sale', tax: 'Tax booking', dividend: 'Payment', interest: 'Interest' }[i.what] || '' : sale ? `${units(i.quantity)} units` : more(i));
  const kinds = [...new Map(f.items.filter((i) => ret.kinds[i.symbol]).map((i) => [i.symbol, i.name]))];
  box.innerHTML = `<h2 style="margin-bottom:2px">Behind field ${f.field}</h2><p class="mut" style="margin:0 0 12px;font-size:13px">${FIELD_TERMS[f.field] ? term(FIELD_TERMS[f.field], f.name) : esc(f.name)}. ${BEHIND[pair] || ''}</p>
    ${differing(f).map((c) => `<p class="note err" style="margin:0 0 10px">${esc(ret.brokers.find((b) => b.id === c.broker_id).name)}: the report says ${money(c.report_eur)}, the app worked out ${money(c.app_eur)}. The report counts.</p>`).join('')}
    ${f.brokers.filter((c) => c.by_hand || c.derived).map((c) => { const b = ret.brokers.find((x) => x.id === c.broker_id); return `<div class="tr-line"><div><b>${esc(b.name)}: ${money(c.final_eur)}</b><div class="mut">${c.by_hand ? 'Entered by you' : 'Worked out from what you entered'}</div></div><button type="button" class="btn ghost" data-amount="899" data-broker="${b.id}">Change KESt</button></div>`; }).join('')}
    ${f.items.length ? `<table class="t tr-b"><thead><tr><th>Date</th><th>${sale ? 'Sale' : 'What'}</th>${sale ? `<th class="r">Received</th><th class="r">${term('taxbasis')}</th>` : ''}<th class="r">${sale ? 'Gain or loss' : 'Amount'}</th></tr></thead><tbody>${f.items.map((i) => `<tr><td>${isoDay(i.date)}</td><td class="what">${esc(i.name)}<span class="mut tr-sub">${[esc(i.broker), what(i)].filter(Boolean).join(' · ')}</span></td>${sale ? `<td class="r" data-l="Received">${money(i.received_eur)}</td><td class="r" data-l="Tax basis">${money(i.cost_eur)}</td>` : ''}<td class="r" data-l="${sale ? 'Gain or loss' : 'Amount'}">${amount(i)}</td></tr>`).join('')}</tbody></table>` : '<div class="empty">The app has no bookings for this. The number is from the report.</div>'}
    ${!['899', '936'].includes(f.field) && kinds.length ? `<div class="tr-kinds">${kinds.map(([symbol, name]) => `<label><span>${esc(name)} counts as</span><select data-kind="${esc(symbol)}">${Object.entries(TAX_KINDS).map(([k, text]) => `<option value="${k}"${ret.kinds[symbol] === k ? ' selected' : ''}>${text}</option>`).join('')}</select></label>`).join('')}</div>` : ''}`;
}

function renderStillOpen() {
  const line = (title, sub, action = '') => `<div class="tr-line"><div><b>${title}</b><div class="mut">${sub}</div></div>${action}</div>`;
  const amount = (o, text) => `<button type="button" class="btn ghost" data-amount="899" data-broker="${o.broker_id}">${text}</button>`;
  const texts = {
    payment: (o) => line(`Taxed part of ${plural(o.count, 'payment')} at ${esc(o.broker)}`, `Field ${o.field}. You got ${eur(o.net_eur, 2)} after tax. Enter the KESt ${esc(o.broker)} withheld this year, and the app works out the rest`, amount(o, 'Enter KESt')),
    kest: (o) => line(`KESt withheld by ${esc(o.broker)}`, `Field 899. ${esc(o.broker)} doesn’t tell the app. Without it, the refund looks too small`, amount(o, 'Enter KESt')),
    gain: (o) => line(`Gain of ${plural(o.count, 'sale')} unknown`, 'More units were sold than the app knows were bought. Add the missing purchases', '<a class="btn ghost" href="/transactions">Transactions</a>'),
    coins: (o) => line('Coins of unknown origin', `${plural(o.count, 'transfer')}. They count as bought for €0, which can make gains too high`, '<a class="btn ghost" href="/performance#coin-open">Review coins</a>'),
    elsewhere: () => line('Sales that aren’t in the app', 'Import them, or add the broker under Accounts and enter its trades. Then they show up here', '<a class="btn ghost" href="/accounts">Import</a>'),
    family: () => line('Family allowance', 'Enter the months in section 3 of the form. Only KESt above the child tax credit (Kinderabsetzbetrag) comes back, so the refund can be smaller than shown'),
  };
  $('tr-open').hidden = !ret.open.length;
  $('tr-open').innerHTML = `<h2>Still open</h2>${ret.open.map((o) => texts[o.kind](o)).join('')}`;
}

function renderTaxReturn() {
  const { totals: t, years, year } = ret, b = t.balance_eur;
  taxReturnHeadline();
  $('tr-year').innerHTML = years.map((y) => `<option${y === year ? ' selected' : ''}>${y}</option>`).join('');
  $('tr-figures').innerHTML = figure('Taxable', eur(t.taxable_eur, 2), t.result_eur < 0 ? `losses of ${eur(-t.result_eur, 2)} are left and expire` : 'gains and income less losses')
    + figure(term('kest', `Tax at ${pct(ret.rate)}`), eur(t.tax_eur, 2), t.bank_interest_eur ? 'bank interest at 25%' : 'before what was withheld') + figure('Already withheld', eur(t.withheld_eur + t.foreign_credit_eur, 2), t.foreign_credit_eur ? `${eur(t.foreign_credit_eur, 2)} of it abroad` : 'by your brokers')
    + figure(b > 0 ? 'Likely to pay' : 'Likely refund', eur(Math.abs(b), 2), ret.open.some((o) => ['payment', 'kest', 'gain'].includes(o.kind)) ? 'with open points, see below' : 'with the tax return', b < 0 ? 'pos' : b > 0 ? 'neg' : '');
  renderSteps(); renderTable(); renderBehind(); renderStillOpen();
}

// ---- Entering amounts ----
document.body.insertAdjacentHTML('beforeend', `<dialog id="tr-dialog" aria-labelledby="tr-title"><form id="tr-form" novalidate>
  <h2 id="tr-title"></h2><p class="mut" id="tr-hint" style="margin:0;font-size:13px"></p><div class="fields" id="tr-fields"></div><div id="tr-note" role="status" hidden></div>
  <div class="actions dlg-actions"><button type="button" class="link" id="tr-remove" style="margin-right:auto">Remove</button><button type="button" class="btn ghost" id="tr-cancel">Cancel</button><button class="btn">Save</button></div></form></dialog>`);

function openTaxDialog(brokerId, only) {
  const b = ret.brokers.find((x) => x.id === brokerId), old = b.report?.figures || {};
  retForm = { broker: b, only };
  const input = (field) => {
    const app = ret.fields.find((f) => f.field === String(field))?.brokers.find((c) => c.broker_id === brokerId)?.app_eur;
    return `<label><span><span class="tr-no small">${field}</span> ${esc(ret.names[field])}</span><input inputmode="decimal" autocomplete="off" data-f="${field}" value="${old[field] == null ? '' : formMoney(old[field])}">${app ? `<span class="mut" style="font-weight:400;font-size:12px">the app: ${formMoney(app)}</span>` : ''}</label>`;
  };
  const groups = (list) => list.map(([name, fields]) => `<fieldset><legend>${name}</legend>${fields.map(input).join('')}</fieldset>`).join('');
  $('tr-title').textContent = only ? `KESt withheld by ${b.name} in ${ret.year}` : `Tax report of ${b.name} for ${ret.year}`;
  $('tr-hint').textContent = only ? `The total of the whole year, less what was paid back. ${b.name === 'Flatex' ? 'Flatex shows it under Steuerbuchungen: add “Vermögenszuwachssteuer” and “KESt aus Krypto”, without the minus. ' : ''}Enter it again if ${b.name} books more tax later. From it, the app works out how much of your payments is taxed.` : 'Copy the totals from the report. The numbers there are those of the form. Leave out what isn’t in the report: it counts as zero. The report replaces what the app worked out for this broker.';
  $('tr-fields').innerHTML = only ? `<fieldset>${input(only)}</fieldset>` : groups(REPORT_GROUPS) + `<details${NO_KEST_GROUPS.some(([, fs]) => fs.some((f) => old[f])) || !b.withholds_kest ? ' open' : ''}><summary>Income without KESt withheld</summary><div class="fields">${groups(NO_KEST_GROUPS)}</div></details>`;
  $('tr-remove').hidden = !b.report;
  $('tr-remove').textContent = b.report?.complete ? 'Remove the report' : 'Remove what I entered';
  say($('tr-note'), 'busy', '');
  $('tr-dialog').showModal();
}
async function saveTaxReturn(call) {  // the figures on the other pages depend on it as well
  showTaxReturn(await call);
  await loadTaxPlan();
}
$('tr-cancel').addEventListener('click', () => $('tr-dialog').close());
$('tr-remove').addEventListener('click', async () => {
  try { await saveTaxReturn(api(`/api/tax-return/${ret.year}/brokers/${retForm.broker.id}`, { method: 'DELETE' })); $('tr-dialog').close(); } catch (err) { say($('tr-note'), 'err', err.message); }
});
$('tr-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const figures = {}, inputs = [...$('tr-fields').querySelectorAll('input')];
  let bad = null;
  for (const i of inputs) {
    const v = parseMoney(i.value);
    i.setAttribute('aria-invalid', Number.isNaN(v));
    if (Number.isNaN(v)) bad ??= i; else if (v != null) figures[i.dataset.f] = v;
  }
  if (bad) { bad.focus(); return say($('tr-note'), 'err', `The amount for field ${bad.dataset.f} must be a number like 1.234,56.`); }
  if (!Object.keys(figures).length) return say($('tr-note'), 'err', 'Enter at least one amount.');
  try {
    await saveTaxReturn(api(`/api/tax-return/${ret.year}/brokers/${retForm.broker.id}`, { method: 'PUT', json: { figures, complete: !retForm.only } }));
    $('tr-dialog').close();
  } catch (err) { say($('tr-note'), 'err', err.message); }
});

document.querySelector('[data-view="tax-return"]').addEventListener('click', async (e) => {
  const b = e.target.closest('button'), d = b?.dataset;
  if (!b) return;
  if (d.report) openTaxDialog(+d.report);
  else if (d.amount) openTaxDialog(+d.broker, d.amount);
  else if (d.field) { retField = d.field; renderTable(); renderBehind(); document.querySelector(`[data-field="${retField}"]`).focus({ preventScroll: true }); if (matchMedia('(max-width:760px)').matches) $('tr-behind').scrollIntoView({ behavior: 'smooth' }); }
  else if (d.copy) {
    try { await navigator.clipboard.writeText(formMoney(ret.fields.find((f) => f.field === d.copy).enter_eur)); b.textContent = 'Copied'; } catch { b.textContent = 'Not allowed'; }
    setTimeout(() => { b.textContent = 'Copy'; }, 1800);
  } else if (d.filed) saveTaxReturn(api('/api/tax-return/' + ret.year, { method: 'PUT', json: { filed: d.filed === 'true' } })).catch((err) => say($('tr-error'), 'err', err.message));
});
document.querySelector('[data-view="tax-return"]').addEventListener('change', async (e) => {
  const t = e.target;
  try {
    say($('tr-error'), 'busy', '');
    if (t.id === 'tr-year') { history.replaceState(null, '', '/tax-return?year=' + t.value); await loadTaxReturn(+t.value); }
    else if (t.type === 'radio') await saveTaxReturn(api('/api/tax-return/' + ret.year, { method: 'PUT', json: { [t.name]: t.value === 'true' } }));
    else if (t.dataset.kind) { await api(`/api/assets/${encodeURIComponent(t.dataset.kind)}/tax-kind`, { method: 'PUT', json: { kind: t.value } }); await loadTaxReturn(); }
  } catch (err) { say($('tr-error'), 'err', err.message); retShown = ''; if (ret) showTaxReturn(ret); }
});
