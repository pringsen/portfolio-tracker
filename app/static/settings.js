// Settings page: profile and planning assumptions, API keys (with a test), brokers.
const form = $('settings-form');
let saved = {}, me = {};

// ---- Profile & assumptions ----
function fillSettings(values) {
  saved = values;
  for (const input of form.querySelectorAll('input[name]')) {
    if (input.name === 'name') continue;
    const v = values[input.name] ?? '';
    input.value = input.hasAttribute('data-pct') && v !== '' ? +(parseFloat(v) * 100).toFixed(4) : v;
    input.removeAttribute('aria-invalid');
  }
}

form.addEventListener('input', (e) => { e.target.removeAttribute('aria-invalid'); say($('settings-note'), '', ''); });
form.addEventListener('submit', async (e) => {
  e.preventDefault();
  const note = $('settings-note'), btn = $('settings-save');
  const changes = {};
  for (const input of form.querySelectorAll('input[name]')) {
    if (input.name === 'name') continue;
    const raw = input.value.trim(), label = input.closest('label').firstChild.textContent.trim();
    const bad = (msg) => { input.setAttribute('aria-invalid', 'true'); input.focus(); say(note, 'err', msg); };
    if (input.validity.badInput || !isFinite(+raw)) return bad(`${label} must be a number.`);
    if (raw === '' && input.name !== 'pension_start_year') return bad(`${label} can't be empty.`);
    const unit = input.hasAttribute('data-pct') ? '%' : '';
    if ((input.min !== '' && +raw < +input.min) || (input.max !== '' && +raw > +input.max)) return bad(`${label} must be between ${input.min}${unit} and ${input.max}${unit}.`);
    const value = raw === '' ? '' : unit ? String(+(+raw / 100).toFixed(6)) : raw;
    const same = value === '' || saved[input.name] === '' ? value === saved[input.name] : +value === +saved[input.name];
    if (!same) changes[input.name] = value;
  }
  const name = $('s-name').value.trim();
  const nameChanged = name && name !== me.name;
  if (!Object.keys(changes).length && !nameChanged) return say(note, 'ok', 'Nothing changed.');
  btn.disabled = true; say(note, 'busy', 'Saving…');
  try {
    if (Object.keys(changes).length) fillSettings(await api('/api/settings', { method: 'PUT', json: changes }));
    if (nameChanged) { me.name = (await api('/api/me', { method: 'PUT', json: { name } })).name; $('who-name').textContent = me.name; }
    const n = Object.keys(changes).length + (nameChanged ? 1 : 0);
    say(note, 'ok', `Saved ${n} change${n > 1 ? 's' : ''}.`);
  } catch (err) {
    const bad = form.querySelector(`input[name="${(err.message.match(/^(\w+) must/) || [])[1]}"]`);
    if (bad) { bad.setAttribute('aria-invalid', 'true'); bad.focus(); }
    say(note, 'err', 'Not saved: ' + err.message);
  } finally { btn.disabled = false; }
});

// ---- Bitpanda key ----
let bp = {};
function showKeyState(b) {
  bp = b;
  const st = $('bp-state');
  st.textContent = b.own_key ? 'Your key saved' : b.configured ? 'Server key in use' : 'No key';
  st.className = 'chip' + (b.configured ? '' : ' off');
  $('bp-key').placeholder = b.own_key ? 'Key saved · paste a new one to replace it' : 'Paste a Bitpanda API key';
  $('bp-remove').hidden = !b.own_key;
  $('bp-meta').textContent = b.last_sync ? 'Last sync ' + new Date(b.last_sync).toLocaleString('en-GB') : b.configured ? 'Not synced yet' : '';
}

function showChecks(r) {
  const ul = $('bp-checks');
  ul.innerHTML = (r.checks || []).map((c) => `<li><span class="ic ${c.ok ? 'pos' : 'neg'}" aria-hidden="true">${c.ok ? '✓' : '✕'}</span><span><b>${esc(c.name)}</b> · ${esc(c.detail)}</span></li>`).join('');
  ul.hidden = (r.checks || []).length < 2;  // a single failed check is already the message
}

async function testKey() {
  const key = $('bp-key').value.trim(), note = $('bp-note');
  if (!key && !bp.configured) { $('bp-key').focus(); return say(note, 'err', 'Paste a key first. There is no saved key to test.'); }
  const which = key ? 'the pasted key' : bp.own_key ? 'your saved key' : "the server's key";
  $('bp-test').disabled = true; $('bp-checks').hidden = true;
  say(note, 'busy', `Testing ${which} with Bitpanda…`);
  try {
    const r = await api('/api/bitpanda/test', { method: 'POST', json: { api_key: key }, timeout: 45000 });
    say(note, r.ok ? 'ok' : 'err', (r.ok ? '' : 'Test failed: ') + r.message);
    showChecks(r);
    return r;
  } catch (err) { say(note, 'err', 'Test failed: ' + err.message); }
  finally { $('bp-test').disabled = false; }
}

$('bp-test').addEventListener('click', testKey);
$('bp-key').addEventListener('input', () => { say($('bp-note'), '', ''); $('bp-checks').hidden = true; });
$('bp-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const key = $('bp-key').value.trim(), note = $('bp-note');
  if (!key) { $('bp-key').focus(); return say(note, 'err', 'Paste a key into the field, then Save.'); }
  $('bp-save').disabled = true; say(note, 'busy', 'Saving…');
  try {
    showKeyState(await api('/api/bitpanda/key', { method: 'PUT', json: { api_key: key } }));
    $('bp-key').value = '';
    say(note, 'busy', 'Saved. Testing it with Bitpanda…');
    const r = await api('/api/bitpanda/test', { method: 'POST', json: { api_key: '' }, timeout: 45000 });
    say(note, r.ok ? 'ok' : 'err', r.ok ? 'Saved, and the key works. Sync it from the dashboard or wait for the next automatic sync.' : 'Saved, but the test failed: ' + r.message);
    showChecks(r);
  } catch (err) { say(note, 'err', 'Not saved: ' + err.message); }
  finally { $('bp-save').disabled = false; }
});
$('bp-remove').addEventListener('click', async () => {
  const note = $('bp-note');
  say(note, 'busy', 'Removing…'); $('bp-checks').hidden = true;
  try { showKeyState(await api('/api/bitpanda/key', { method: 'PUT', json: { api_key: '' } })); say(note, 'ok', 'Your key was removed.' + (bp.configured ? " The server's key is used instead." : '')); }
  catch (err) { say(note, 'err', 'Not removed: ' + err.message); }
});

// ---- Brokers ----
const SOURCES = { csv: 'CSV import', manual: 'Manual', api: 'API' };
function renderBrokers(list) {
  $('broker-list').innerHTML = list.length ? `<table class="t"><thead><tr><th style="width:30%">Name</th><th style="width:18%">Data from</th><th style="width:14%">Withholds KESt</th><th class="r" style="width:14%">Transactions</th><th class="r" style="width:12%">Value</th><th style="width:12%"></th></tr></thead><tbody>` +
    list.map((b) => `<tr data-id="${b.id}">
      <td><input value="${esc(b.name)}" data-f="name" aria-label="Name of ${esc(b.name)}" maxlength="64"></td>
      <td><select data-f="source" aria-label="Data source of ${esc(b.name)}">${Object.entries(SOURCES).map(([k, l]) => `<option value="${k}"${k === b.source ? ' selected' : ''}>${l}</option>`).join('')}</select></td>
      <td><input type="checkbox" data-f="withholds_kest" aria-label="${esc(b.name)} withholds KESt"${b.withholds_kest ? ' checked' : ''}></td>
      <td class="r">${b.transactions}<div class="mut" style="font-size:11px">${b.last_import ? 'last ' + esc(b.last_import) : 'no import yet'}</div></td>
      <td class="r">${eur(b.value_eur)}</td>
      <td class="act">${b.transactions ? '' : `<button type="button" class="link" data-del>Delete</button>`}</td></tr>`).join('') + '</tbody></table>'
    : '<div class="empty">No brokers yet. Add one below, or import a file and it is created for you.</div>';
}
async function loadBrokers() { renderBrokers(await api('/api/brokers')); }

$('broker-list').addEventListener('change', async (e) => {
  const tr = e.target.closest('tr[data-id]'), f = e.target.dataset.f; if (!tr || !f) return;
  const value = f === 'withholds_kest' ? e.target.checked : e.target.value.trim();
  const note = $('broker-note');
  say(note, 'busy', 'Saving…');
  try {
    const b = await api('/api/brokers/' + tr.dataset.id, { method: 'PATCH', json: { [f]: value } });
    say(note, 'ok', `${b.name} updated.`);
  } catch (err) { say(note, 'err', 'Not saved: ' + err.message); }
  await loadBrokers();
});
$('broker-list').addEventListener('click', async (e) => {
  if (!e.target.matches('[data-del]')) return;
  const tr = e.target.closest('tr'), name = tr.querySelector('[data-f=name]').value, note = $('broker-note');
  say(note, 'busy', `Deleting ${name}…`);
  try { await api('/api/brokers/' + tr.dataset.id, { method: 'DELETE' }); say(note, 'ok', `${name} deleted.`); }
  catch (err) { say(note, 'err', 'Not deleted: ' + err.message); }
  await loadBrokers();
});
$('broker-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const name = $('b-name').value.trim(), note = $('broker-note');
  if (!name) { $('b-name').focus(); return say(note, 'err', 'Give the broker a name.'); }
  say(note, 'busy', 'Adding…');
  try {
    const b = await api('/api/brokers', { method: 'POST', json: { name, source: $('b-source').value, withholds_kest: $('b-kest').checked } });
    $('b-name').value = ''; say(note, 'ok', `${b.name} added. It is now in the broker list of the Import box.`);
    await loadBrokers();
  } catch (err) { say(note, 'err', 'Not added: ' + err.message); }
});

(async function init() {
  form.elements.birth_year.max = new Date().getFullYear();
  try {
    me = await loadMe();
    $('s-name').value = me.name || ''; $('s-email').value = me.email || '';
    const [values, status] = await Promise.all([api('/api/settings'), api('/api/bitpanda'), loadBrokers()]);
    fillSettings(values); showKeyState(status);
  } catch (err) {
    document.querySelector('main').insertAdjacentHTML('afterbegin', `<div class="note err">Could not load your settings: ${esc(err.message)}</div>`);
  }
})();
