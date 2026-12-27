// The original documents behind a tax year: imported files and what the user adds.
let docs = null;
const docSize = (n) => (n < 1000 ? n + ' B' : n < 1e6 ? Math.round(n / 1000) + ' KB' : (n / 1e6).toFixed(1) + ' MB');
const docKind = (d) => docs.kinds[d.kind] || 'Imported file';
const docYears = (d) => (d.first_year == null ? 'several years' : d.first_year === d.last_year ? d.first_year : `${d.first_year}–${d.last_year}`);

async function loadDocuments() {
  docs = await api('/api/documents?year=' + ret.year);
  renderDocuments();
}
function renderDocuments() {
  const { documents: list } = docs;
  const missing = ret.reports_by ? ret.brokers.filter((b) => b.withholds_kest && !list.some((d) => d.kind === 'REPORT' && d.broker_id === b.id)) : [];
  $('tr-docs').innerHTML = `<div class="h-head"><div><h2 style="margin-bottom:2px">Original documents</h2><p class="mut" style="margin:0;font-size:13px">Your evidence if the tax office asks. Imported files are added automatically.</p></div><button type="button" class="btn" id="doc-add">Add documents</button></div>
    <div class="note" id="doc-error" role="status" hidden></div>
    ${missing.map((b) => `<div class="tr-line"><div><b>Tax report of ${esc(b.name)}</b><div class="mut">Ask for it once: the broker sends it by ${isoDay(ret.reports_by)}. Then add the PDF here</div></div><span class="chip warn">missing</span></div>`).join('')}
    ${list.map((d) => `<div class="tr-line doc"><div><a href="/api/documents/${d.id}/file" download>${esc(d.name)}</a><div class="mut">${[docKind(d), d.broker && esc(d.broker), docYears(d), docSize(d.size), 'added ' + isoDay(d.added_on)].filter(Boolean).join(' · ')}</div></div><button type="button" class="link" data-doc="${d.id}" aria-label="Delete ${esc(d.name)}">Delete</button></div>`).join('')}
    ${list.length ? '' : `<div class="empty">No documents for ${ret.year} yet.</div>`}`;
}

document.body.insertAdjacentHTML('beforeend', `<dialog id="doc-dialog" aria-labelledby="doc-title"><form id="doc-form" novalidate>
  <h2 id="doc-title">Add documents</h2><p class="mut" style="margin:0;font-size:13px">They are stored unchanged. The app doesn’t read numbers from them.</p>
  <div class="fields"><fieldset><label class="wide">Files<input type="file" id="doc-files" multiple accept=".pdf,.csv,.txt,.png,.jpg,.jpeg,.xlsx,.eml,.zip"></label>
  <label>Kind<select id="doc-kind"></select></label><label>Broker<select id="doc-broker"></select></label><label>Tax year<select id="doc-year"></select></label></fieldset></div>
  <div id="doc-note" role="status" hidden></div>
  <div class="actions dlg-actions"><button type="button" class="btn ghost" id="doc-cancel">Cancel</button><button class="btn" id="doc-save">Add</button></div></form></dialog>`);

$('tr-docs').addEventListener('click', async (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  if (b.id === 'doc-add') {
    const option = (value, text, on) => `<option value="${value}"${on ? ' selected' : ''}>${esc(text)}</option>`;
    $('doc-form').reset();
    $('doc-kind').innerHTML = Object.entries(docs.kinds).map(([k, text]) => option(k, text)).join('');
    $('doc-broker').innerHTML = option('', 'None') + docs.brokers.map((x) => option(x.id, x.name)).join('');
    $('doc-year').innerHTML = option('', 'Several years') + ret.years.map((y) => option(y, y, y === ret.year)).join('');
    say($('doc-note'), 'busy', '');
    $('doc-dialog').showModal();
    return;
  }
  const d = docs.documents.find((x) => x.id === +b.dataset.doc);
  if (!confirm(`Delete ${d.name}? The app keeps no copy.${d.kind === 'IMPORT' ? ' The transactions from it stay.' : ''}`)) return;
  try { await api('/api/documents/' + d.id, { method: 'DELETE' }); await loadDocuments(); } catch (err) { say($('doc-error'), 'err', err.message); }
});
$('doc-cancel').addEventListener('click', () => $('doc-dialog').close());
$('doc-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const files = [...$('doc-files').files], failed = [];
  if (!files.length) return say($('doc-note'), 'err', 'Choose at least one file.');
  $('doc-save').disabled = true;
  for (const f of files) {
    say($('doc-note'), 'busy', `Storing ${f.name}…`);
    const body = new FormData();
    body.append('file', f); body.append('kind', $('doc-kind').value);
    if ($('doc-broker').value) body.append('broker_id', $('doc-broker').value);
    if ($('doc-year').value) body.append('year', $('doc-year').value);
    try { await api('/api/documents', { method: 'POST', body, timeout: 120000 }); } catch (err) { failed.push(err.message); }
  }
  $('doc-save').disabled = false;
  try { await loadDocuments(); } catch (err) { failed.push(err.message); }
  if (failed.length) say($('doc-note'), 'err', failed.join(' ')); else $('doc-dialog').close();
});
