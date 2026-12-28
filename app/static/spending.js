// Real spending on the Expenses page: bank files, planned against real, and which booking belongs to which expense.
let spend = null, spendAll = false, spendOff = new Set(), spendUndo = null, spendRun = 0;
const OPEN_SHOWN = 8;
const gapTone = (d) => (Math.abs(d) < 0.5 ? 'mut' : d > 0 ? 'neg' : 'pos');
const realRows = () => spend.rows.filter((r) => r.real_eur != null);
const differs = (r) => r.real_eur > 0 && Math.abs(r.real_eur - r.planned_eur) >= 0.5;

async function loadSpending(ready) {
  if (view !== 'expenses') return;
  spend = ready ?? await api('/api/spending');
  renderSpending();
}

const spendPeriod = () => { const p = spend.period; return p.months === 1 ? monthText(p.first) : `${monthText(p.first)} to ${monthText(p.last)}`; };

function renderSpending() {
  const any = spend.accounts.length > 0, el = $('spend');
  $('spend-import').open = $('spend-import').open || !any;
  $('spend-accounts').innerHTML = spend.accounts.map((a) => `<div class="kv"><span>${esc(a.bank)}${a.iban_end ? ` …${esc(a.iban_end)}` : ''}<span class="mut tr-sub">${isoDay(a.first_on)} to ${isoDay(a.last_on)}</span></span><button type="button" class="link" data-bank="${a.id}">Remove</button></div>`).join('');
  $('spend-body').hidden = !any;
  const gap = spend.real_total_eur - spend.planned_total_eur, open = spend.merchants.filter((m) => !m.target);
  $('spend-title').textContent = !any ? 'What you really spend' : !spend.period ? 'No full month yet' : Math.abs(gap) < 1 ? 'You spend as much as you planned' : `You spend ${eur(Math.abs(gap))} a month ${gap > 0 ? 'more' : 'less'} than you planned`;
  $('spend-sub').textContent = !any ? 'Import the bookings of your bank account, and the app compares them with your expenses.' : !spend.period ? 'The comparison needs at least one full month that all your accounts cover. Import a longer period.'
    : `Average per month, ${spendPeriod()}, your own share.${spend.period.months < 12 ? ' With less than 12 months, bills that come once a year can be missing.' : ''}`;
  if (!any) return;
  renderSpendTable(gap);
  renderSpendOpen(open);
  el.querySelector('#spend-count').textContent = `${spend.bookings.toLocaleString('en-US')} bookings, ${open.length ? `${open.length} ${open.length > 1 ? 'names' : 'name'} left for you` : 'all sorted'}`;
}

function renderSpendTable(gap) {
  const diff = (d) => `<span class="${gapTone(d)}">${Math.abs(d) < 0.5 ? '€0' : signed(d)}</span>`, can = realRows().filter(differs);
  const line = (r) => {
    const sub = r.real_eur == null ? 'no booking found, counts as planned' : r.share < 1 ? `${r.paid_whole ? `your ${trimmed(r.share * 100)}% of what was paid` : 'all of it counts as your share'}. <button type="button" class="link" data-whole="${r.expense_id}" data-now="${r.paid_whole}">${r.paid_whole ? 'I only pay my share' : 'I pay the whole amount'}</button>` : '';
    return `<tr><th scope="row"><label class="sp-name">${differs(r) ? `<input type="checkbox" data-take="${r.expense_id}" ${spendOff.has(r.expense_id) ? '' : 'checked'} aria-label="Use the real amount of ${esc(r.position)}">` : '<i></i>'}<span>${swatch(r.stage)} ${esc(r.position)}</span></label>${sub ? `<span class="mut tr-sub sp-sub">${sub}</span>` : ''}</th>
      <td class="r">${eur(r.planned_eur)}</td><td class="r">${r.real_eur == null ? '–' : eur(r.real_eur)}</td><td class="r">${r.real_eur == null ? '' : diff(r.real_eur - r.planned_eur)}</td></tr>`;
  };
  const more = (name, v, sub, box = '<i></i>') => (Math.abs(v) >= 0.5 ? `<tr><th scope="row"><label class="sp-name">${box}<span>${name}</span></label><span class="mut tr-sub sp-sub">${sub}</span></th><td class="r">–</td><td class="r">${eur(v)}</td><td class="r">${diff(v)}</td></tr>` : '');
  const other = spend.other_eur >= 0.5;
  $('spend-table').innerHTML = !spend.period ? '' : `<table class="t sp-t"><thead><tr><th>Expense</th><th class="r">Planned</th><th class="r">Real</th><th class="r">Difference</th></tr></thead><tbody>${spend.rows.map(line).join('')}
    ${more('Everything else', spend.other_eur, 'spent on what you didn’t plan', `<input type="checkbox" data-take="other" ${spendOff.has('other') ? '' : 'checked'} aria-label="Add an expense for everything else">`)}${more('Not sorted yet', spend.unsorted_eur, 'choose an expense in the list')}</tbody>
    <tfoot><tr><th scope="row"><span class="sp-name"><i></i>Total</span></th><td class="r">${eur(spend.planned_total_eur)}</td><td class="r">${eur(spend.real_total_eur)}</td><td class="r">${diff(gap)}</td></tr></tfoot></table>`;
  $('spend-use').hidden = !spend.period || (!can.length && !other && !spendUndo);
  $('spend-take').hidden = !can.length && !other;
  $('spend-take').disabled = ![...can.map((r) => r.expense_id), ...(other ? ['other'] : [])].some((id) => !spendOff.has(id));
  $('spend-undo').hidden = !spendUndo;
  spendEffect();
}

// What the real numbers would do to the projection
async function spendEffect() {
  const run = ++spendRun, el = $('spend-effect');
  el.textContent = '';
  if (!spend.period || Math.abs(spend.real_total_eur - spend.planned_total_eur) < 1 || !spend.planned_total_eur) return;
  const [now, real] = await Promise.all([spend.planned_total_eur, spend.real_total_eur].map((v) => api('/api/freedom?monthly_spend=' + v)));
  if (run !== spendRun) return;
  const a = rangeYear(now, 50), b = rangeYear(real, 50);
  el.textContent = a === b ? `Your independence stays the same: ${a} in half of all futures.` : `With what you really spend, you are independent in ${b} instead of ${a}, in half of all futures.`;
}

const spendOptions = (m) => {
  const value = m.target === 'EXPENSE' ? String(m.expense_id) : m.target || '', option = (v, name) => `<option value="${v}"${v === value ? ' selected' : ''}>${name}</option>`;
  return `${m.target ? '' : option('', 'Choose…')}${Object.entries(STAGES).map(([stage, [name]]) => { const list = costs.expenses.filter((e) => e.stage === stage); return list.length ? `<optgroup label="${name}">${list.map((e) => option(String(e.id), esc(e.position))).join('')}</optgroup>` : ''; }).join('')}
    <optgroup label="Other">${option('OTHER', 'Everything else')}${option('IGNORE', 'Not spending')}</optgroup>${m.chosen ? '<option value="AUTO">Let the app decide</option>' : ''}`;
};
const spendRow = (m) => `<div class="sp-row"><span><b>${esc(m.partner || m.merchant)}</b><span class="mut tr-sub">${m.bookings} booking${m.bookings > 1 ? 's' : ''}, last ${isoDay(m.last_on)}${m.text && m.text !== m.partner ? ` · ${esc(m.text.slice(0, 60))}` : ''}</span></span><span class="r">${m.total_eur < 0 ? '+' : ''}${eur(Math.abs(m.total_eur))}</span>
  <select data-merchant="${esc(m.merchant)}" aria-label="Expense for ${esc(m.partner || m.merchant)}">${spendOptions(m)}</select></div>`;

function renderSpendOpen(open) {
  const sorted = spend.merchants.filter((m) => m.target), shown = spendAll ? open : open.slice(0, OPEN_SHOWN);
  $('spend-open').innerHTML = open.length ? shown.map(spendRow).join('') + (open.length > shown.length ? `<button type="button" class="link" id="spend-more">Show all ${open.length}</button>` : '') : '<p class="mut hint" style="margin:0">Nothing left to sort.</p>';
  $('spend-sorted').innerHTML = sorted.map(spendRow).join('') || '<p class="mut hint">Nothing yet.</p>';
}

$('spend').addEventListener('change', async (e) => {
  const { merchant, take } = e.target.dataset;
  if (take) {
    const id = take === 'other' ? take : +take;
    e.target.checked ? spendOff.delete(id) : spendOff.add(id);
    renderSpendTable(spend.real_total_eur - spend.planned_total_eur);
    document.querySelector(`#spend [data-take="${take}"]`)?.focus();
  } else if (merchant) {
    const v = e.target.value, id = +v;
    try { await loadSpending(await api('/api/spending/merchant', { method: 'PUT', json: { merchant, target: id ? 'EXPENSE' : v === 'AUTO' ? null : v || null, expense_id: id || null } })); say($('spend-note'), 'ok', ''); }
    catch (err) { say($('spend-note'), 'err', err.message); renderSpending(); }
  }
});

$('spend').addEventListener('click', async (e) => {
  const b = e.target.closest('button'); if (!b) return;
  const note = $('spend-note');
  try {
    if (b.id === 'spend-more') { spendAll = true; renderSpending(); }
    else if (b.dataset.whole) await loadSpending(await api('/api/spending/expenses/' + b.dataset.whole, { method: 'PUT', json: { paid_whole: b.dataset.now !== 'true' } }));
    else if (b.dataset.bank) {
      if (!b.classList.contains('sure')) { b.classList.add('sure'); b.textContent = 'Remove its bookings?'; return; }
      await api('/api/spending/accounts/' + b.dataset.bank, { method: 'DELETE' });
      await loadSpending();
    } else if (b.id === 'spend-take') {
      const r = await api('/api/spending/use', { method: 'POST', json: { expense_ids: realRows().filter((x) => differs(x) && !spendOff.has(x.expense_id)).map((x) => x.expense_id), other: spend.other_eur >= 0.5 && !spendOff.has('other') } });
      spendUndo = r.changes;
      await afterSpendChange();
      say(note, 'ok', `${r.changes.length} expense${r.changes.length > 1 ? 's' : ''} now ha${r.changes.length > 1 ? 've' : 's'} the real amount, from this month on.`);
    } else if (b.id === 'spend-undo') {
      for (const c of spendUndo) {
        if (c.new) await api('/api/expenses/' + c.expense_id, { method: 'DELETE' });
        else if (c.before) await api(`/api/expenses/${c.expense_id}/values`, { method: 'POST', json: c.before });
        else await api(`/api/expenses/${c.expense_id}/values/${c.value_id}`, { method: 'DELETE' });
      }
      spendUndo = null;
      await afterSpendChange();
      say(note, 'ok', 'Your planned amounts are back.');
    }
  } catch (err) { say(note, 'err', err.message); }
});
async function afterSpendChange() { await Promise.all([loadExpenses(), loadSummary()]); await loadPlan(); }

$('spend-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const files = [...$('spend-file').files], note = $('spend-file-note');
  if (!files.length) return say(note, 'err', 'Choose a file first.');
  say(note, 'busy', 'Reading…');
  const done = [];
  try {
    for (const f of files) {
      const fd = new FormData(); fd.append('file', f);
      const r = await api('/api/spending/import', { method: 'POST', body: fd, timeout: 120000 });
      done.push(`${r.bank}: ${r.added} new, ${r.duplicates} already there${r.skipped ? `, ${r.skipped} not in euros left out` : ''}.${r.gap_days ? ` There are ${r.gap_days} days without bookings between this file and the ones before. Import that period, too.` : ''}`);
    }
    $('spend-file').value = '';
    say(note, 'ok', done.join(' '));
  } catch (err) { say(note, 'err', [...done, err.message].join(' ')); }
  await loadSpending();
});
