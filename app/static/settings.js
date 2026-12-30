// Settings page: profile and planning assumptions, integrations, brokers.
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

// ---- Integrations ----
const HOWTO = {
  bitpanda: { sub: 'API key · syncs by itself', html: `<ol><li>In Bitpanda, open Account settings → API Keys.</li><li>Create a key with the scopes <b>transaction</b> and <b>balance</b> only.</li><li>Paste it below. It is tested before it is saved.</li></ol>` },
  'trade-republic': { sub: 'CSV upload · no API for private customers', html: `<ol><li>In the Trade Republic app, tap your profile → Account statements → <b>Transaction export</b>.</li><li>Choose the period since account opening and save the CSV.</li><li>Upload it as it is. Opening and saving it in Excel can change the numbers.</li></ol><p>For new trades, export again and upload. Transactions you already have are skipped.</p>` },
  flatex: { sub: 'CSV upload · no API for private customers', html: `<ol><li>In flatex, export your <b>Depotumsätze</b> (trades) as CSV.</li><li>Export your <b>Kontoumsätze</b> (deposits, dividends, taxes) as CSV.</li><li>Upload both files.</li></ol><p>A long Depotumsätze export can stop at 100 rows. If yours does, export a later period as well and upload both; overlaps are fine.</p><p>For new trades, export again and upload. Transactions you already have are skipped.</p>` },
  bitcoin: { sub: 'Public address or xpub · syncs by itself', html: `<ol><li>In your wallet app, copy the <b>extended public key</b> (xpub, ypub or zpub) of the account. Ledger Live, Trezor Suite, Sparrow and others show it in the account's details.</li><li>If your wallet only has a single address, paste that.</li></ol><p>Never enter a private key or recovery phrase, here or anywhere else. Your addresses are looked up at mempool.space, unless the server is set up with your own Bitcoin server. The extended key itself stays in this app.</p>` },
  ethereum: { sub: 'Public address and a free Etherscan key · syncs by itself', html: `<ol><li>Copy your public address from your wallet app. It starts with 0x.</li><li>Create a free API key at <a href="https://etherscan.io/apidashboard" target="_blank" rel="noopener" style="text-decoration:underline">etherscan.io</a> and paste it below. One key is enough for all your Ethereum wallets.</li></ol><p>Counts ETH on Ethereum itself. Tokens (such as USDC or stETH) and other networks (such as Base or Arbitrum) are not included. Your address is looked up at Etherscan. Never enter a private key or recovery phrase.</p>` },
};
// Same check as on the server, so that a secret never even leaves the browser.
const looksSecret = (s) => (s.split(/\s+/).length >= 12 && /^[\p{L}\s]+$/u.test(s)) || /^([xyzYZtuv]prv\w+|[5KL][1-9A-HJ-NP-Za-km-z]{50,51}|6P[1-9A-HJ-NP-Za-km-z]{56}|(0x)?[0-9a-fA-F]{64})$/.test(s);
const SECRET_WARNING = 'This looks like a private key or recovery phrase. It was not sent or saved. Never enter it in any app or website: whoever has it can take your coins. Paste a public address instead.';
const STATUS = { active: ['Active', ''], error: ['Not working', ' warn'], unchecked: ['Not tested yet', ' off'], empty: ['Waiting for first file', ' off'] };
const initials = (name) => name.split(' ').map((w) => w[0]).join('').slice(0, 2).toUpperCase();
const plural = (n, word) => `${n.toLocaleString('en-US')} ${word}${n === 1 ? '' : 's'}`;
let ints = [], providers = [];

function showIntegrations(data) {
  ints = data.integrations; providers = data.providers;
  $('int-list').innerHTML = ints.map((i) => {
    const [label, cls] = STATUS[i.status];
    const synced = i.last_sync ? 'last sync ' + new Date(i.last_sync).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' }) : 'not synced yet';
    const about = i.kind === 'wallet' ? [i.symbol, i.address, synced] : i.kind === 'api'
      ? [i.own_key ? `API key${i.key_hint ? ' ending in ' + i.key_hint : ''}` : 'API key set on the server', synced]
      : ['CSV upload', i.last_import ? 'last new data ' + new Date(i.last_import).toLocaleDateString('en-GB', { dateStyle: 'medium' }) : 'nothing imported yet'];
    if (i.transactions) about.push(plural(i.transactions, 'transaction'));
    const acts = i.kind === 'wallet'
      ? `<button type="button" class="btn ghost small" data-act="sync">Sync now</button><button type="button" class="link" data-act="edit">Edit</button><button type="button" class="link" data-act="remove">Remove</button>`
      : i.kind === 'api'
      ? `<button type="button" class="btn ghost small" data-act="sync">Sync now</button><button type="button" class="link" data-act="test">Test</button><button type="button" class="link" data-act="edit">${i.own_key ? 'Replace key' : 'Use my own key'}</button>${i.own_key ? '<button type="button" class="link" data-act="remove">Remove</button>' : ''}`
      : `<button type="button" class="btn ghost small" data-act="upload">Upload CSV</button><button type="button" class="link" data-act="edit">Edit</button><button type="button" class="link" data-act="remove">Remove</button>`;
    return `<li data-id="${i.id}" aria-label="${esc(i.name)}"><span class="logo-i" aria-hidden="true">${esc(initials(i.name))}</span>
      <div class="txt"><div class="nm">${esc(i.name)} <span class="chip${cls}">${label}</span></div><div class="mut">${esc(about.join(' · '))}</div>${i.problem ? `<div class="prob">${esc(i.problem)}</div>` : ''}${i.mismatches?.length ? `<div class="prob">Balance differs from ${esc(i.name)} for ${esc(i.mismatches.join(', '))}</div>` : ''}${i.differs ? `<div class="prob">The balance on the blockchain differs from what its transactions add up to</div>` : ''}${(i.warnings || []).map((w) => `<div class="prob">${esc(w)}</div>`).join('')}</div>
      <div class="acts">${acts}</div></li>`;
  }).join('') || '<li class="empty" style="justify-content:center">Nothing connected yet. Add a broker or a wallet to bring in your transactions.</li>';
  $('int-add').disabled = false;
}
const reloadIntegrations = async () => showIntegrations(await api('/api/integrations'));

// Uploads files one after the other; throws with the file's name, after telling what did get in.
async function uploadFiles(id, files, note) {
  let added = 0, dupes = 0, skipped = {}, warnings = [];
  const notes = new Set();
  for (const f of files) {
    say(note, 'busy', `Importing ${f.name}…`);
    const fd = new FormData(); fd.append('file', f);
    try {
      const r = await api(`/api/integrations/${id}/import`, { method: 'POST', body: fd, timeout: 120000 });
      added += r.added; dupes += r.duplicates;
      warnings = r.warnings || []; (r.notes || []).forEach((n) => notes.add(n)); // warnings describe the state after the last file
      for (const [k, n] of Object.entries(r.skipped)) skipped[k] = (skipped[k] || 0) + n;
    } catch (err) { throw new Error(`${f.name}: ${err.message}${added ? ` (${plural(added, 'transaction')} from the files before it were imported)` : ''}`); }
  }
  return `${plural(added, 'new transaction')}, ${dupes} already imported${skippedText({ skipped })}.${importNotes({ warnings, notes: [...notes] }).map((n) => ` ${n}.`).join('')}`;
}

async function syncWallet(id, name, note, lead = '') {
  say(note, 'busy', `${lead}Reading ${name} from the blockchain. This can take a few minutes the first time.`);
  const r = await api(`/api/wallets/${id}/sync`, { method: 'POST', timeout: 600000 });
  say(note, 'ok', `${lead}${name} synced: ${r.balance.toLocaleString('en-US', { maximumFractionDigits: 8 })} ${r.symbol}, ${plural(r.added, 'new transaction')}.`);
}

let uploadTo = null;
const intActions = {
  async sync(i, note) {
    if (i.kind === 'wallet') return syncWallet(i.wallet_id, i.name, note);
    say(note, 'busy', `Syncing ${i.name}…`);
    const r = await api('/api/bitpanda/sync', { method: 'POST', timeout: 180000 });
    const off = r.mismatches.length ? ` The balance differs from ${i.name} for ${r.mismatches.map((m) => m.symbol).join(', ')}.` : '';
    const cash = r.cash_eur === undefined ? '' : r.cash_eur === null ? ` ${i.name} reported no EUR balance.` : ` Cash: €${r.cash_eur.toLocaleString('en', { minimumFractionDigits: 2 })}.`;
    say(note, 'ok', `${i.name} synced: ${plural(r.added, 'new transaction')}, ${plural(r.prices_updated, 'price')} updated.${cash}${off}`);
  },
  async test(i, note) {
    say(note, 'busy', `Testing the ${i.name} key…`);
    const r = await api('/api/bitpanda/test', { method: 'POST', json: {}, timeout: 45000 });
    say(note, r.ok ? 'ok' : 'err', r.ok ? r.message : 'Test failed: ' + r.checks.filter((c) => !c.ok).map((c) => c.detail).join(' '));
  },
  edit(i) { openDialog(i.provider || i.id, i.kind === 'wallet' ? i : null); },
  upload(i) { uploadTo = i; $('int-file').value = ''; $('int-file').click(); },
  remove(i, note, li) {  // asks in the row itself; "Yes" is the second click
    li.querySelector('.acts').innerHTML = `<span style="font-size:13px">Remove ${esc(i.name)}? ${i.kind === 'wallet' ? 'Its coins leave your portfolio here; the wallet itself is not touched.' : 'Imported transactions stay.'}</span><button type="button" class="btn small" data-act="removeYes">Remove</button><button type="button" class="link" data-act="cancel">Cancel</button>`;
    li.querySelector('[data-act=cancel]').focus();
  },
  cancel() { showIntegrations({ integrations: ints, providers }); },
  async removeYes(i, note) {
    showIntegrations(await api(i.kind === 'wallet' ? '/api/wallets/' + i.wallet_id : '/api/integrations/' + i.id, { method: 'DELETE' }));
    say(note, 'ok', `${i.name} removed.${ints.some((x) => x.id === i.id) ? " The server's key is used instead." : ''}`);
  },
};
$('int-list').addEventListener('click', async (e) => {
  const act = e.target.dataset.act, li = e.target.closest('li[data-id]'); if (!act || !li) return;
  const i = ints.find((x) => x.id === li.dataset.id), note = $('int-note');
  say(note, '', '');
  const pending = intActions[act](i, note, li);
  if (!pending) return;
  li.querySelectorAll('button').forEach((b) => { b.disabled = true; });
  try { await pending; } catch (err) { say(note, 'err', `${i.name}: ${err.message}`); }
  await Promise.all([reloadIntegrations(), loadBrokers()]).catch((err) => say(note, 'err', err.message));
});
$('int-file').addEventListener('change', async (e) => {
  const i = uploadTo, note = $('int-note'), files = [...e.target.files]; if (!i || !files.length) return;
  try { say(note, 'ok', `${i.name}: ` + await uploadFiles(i.id, files, note)); } catch (err) { say(note, 'err', err.message); }
  await Promise.all([reloadIntegrations(), loadBrokers()]).catch((err) => say(note, 'err', err.message));
});

// The dialog: pick a broker, then fill in what that broker needs. Editing starts at the second step.
const dlg = $('int-dialog');
let picked = null, editing = false, wallet = null;  // wallet: the one being edited
function openDialog(id, w = null) {
  editing = !!id; wallet = w;
  $('dlg-pick').innerHTML = providers.map((p) => {
    const there = ints.some((i) => i.id === p.id);
    return `<button type="button" class="pick" data-pick="${p.id}"${there ? ' disabled' : ''}><span class="logo-i" aria-hidden="true">${esc(initials(p.name))}</span><span><b>${esc(p.name)}</b><span class="mut">${esc(HOWTO[p.id].sub)}</span></span>${there ? '<span class="chip">Added</span>' : ''}</button>`;
  }).join('');
  step(id || null);
  dlg.showModal();
}
function step(id) {
  picked = providers.find((p) => p.id === id) || null;
  const there = ints.find((i) => i.id === id), isApi = picked?.kind === 'api', isWallet = picked?.kind === 'wallet';
  $('dlg-title').textContent = !picked ? 'Add integration' : editing ? (isApi ? `${picked.name}: replace key` : `Edit ${wallet ? wallet.name : picked.name}`) : `Add ${picked.name}`;
  $('dlg-pick').hidden = !!picked; $('dlg-fields').hidden = !picked;
  document.querySelector('.dlg-actions').hidden = !picked; $('dlg-back').hidden = !picked || editing;
  $('dlg-save').textContent = isApi ? 'Test and save' : editing ? 'Save' : 'Add';
  clearResult();
  if (!picked) return;
  $('dlg-how').innerHTML = HOWTO[id].html;
  const needsKey = isApi || id === 'ethereum';
  $('dlg-key-row').hidden = !needsKey; $('dlg-file-row').hidden = $('dlg-kest-row').hidden = isApi || isWallet;
  $('dlg-addr-row').hidden = !isWallet || editing; $('dlg-name-row').hidden = !isWallet;
  $('dlg-addr-label').textContent = id === 'bitcoin' ? 'Extended public key or address' : 'Address';
  $('dlg-addr').value = ''; $('dlg-name').value = wallet ? wallet.name : '';
  $('dlg-name').placeholder = isWallet ? `e.g. ${id === 'bitcoin' ? 'Ledger Bitcoin' : 'MetaMask'}` : '';
  $('dlg-key-label').textContent = isWallet ? 'Etherscan API key' : 'API key';
  $('dlg-key').placeholder = isWallet && picked.has_key ? 'Saved. Leave empty to keep it' : '';
  $('dlg-key').value = ''; $('dlg-file').value = '';
  $('dlg-kest').checked = there ? there.withholds_kest : true;
  if (dlg.open && isApi) $('dlg-key').focus();
  if (dlg.open && isWallet) $('dlg-addr').focus();
}
function clearResult() { say($('dlg-note'), '', ''); $('dlg-checks').hidden = true; $('dlg-anyway').hidden = true; }
function busy(on) { for (const id of ['dlg-save', 'dlg-back', 'dlg-anyway']) $(id).disabled = on; }

async function saveKey(key, tested) {
  const { id, name } = picked;
  showIntegrations(await api('/api/integrations/' + id, { method: 'PUT', json: { api_key: key } }));
  await api('/api/bitpanda/test', { method: 'POST', json: {}, timeout: 45000 });  // records the saved key's state for the list
  await reloadIntegrations();
  dlg.close();
  say($('int-note'), tested ? 'ok' : 'err', tested ? `${name} is connected. Press Sync now to bring in your transactions, or wait for the next automatic sync.` : `${name} was saved, but its key doesn't work yet.`);
}
async function saveWallet(note) {
  const p = picked, name = $('dlg-name').value.trim(), key = $('dlg-key').value.trim(), address = $('dlg-addr').value.trim();
  if ([address, key, name].some(looksSecret)) {
    $('dlg-addr').value = $('dlg-key').value = '';
    return say(note, 'err', SECRET_WARNING);
  }
  if (wallet) {
    if (!name) { $('dlg-name').focus(); return say(note, 'err', 'Give the wallet a name.'); }
    say(note, 'busy', 'Saving…');
    showIntegrations(await api('/api/wallets/' + wallet.wallet_id, { method: 'PATCH', json: { name, api_key: key || null }, timeout: 90000 }));
    dlg.close();
    return say($('int-note'), 'ok', `${name} saved.`);
  }
  if (!address) { $('dlg-addr').focus(); return say(note, 'err', 'Paste an address first.'); }
  if (p.id === 'ethereum' && !key && !p.has_key) { $('dlg-key').focus(); return say(note, 'err', 'Paste your Etherscan API key too.'); }
  say(note, 'busy', 'Checking the address…');
  const { id } = await api('/api/wallets', { method: 'POST', json: { chain: p.id, address, name, api_key: key }, timeout: 90000 });
  dlg.close();
  await reloadIntegrations();
  const added = ints.find((i) => i.wallet_id === id);
  // Not awaited by the dialog: the first sync takes a while and reports in the list.
  syncWallet(id, added.name, $('int-note'), 'Added. ')
    .catch((err) => say($('int-note'), 'err', `${added.name} was added, but the first sync did not finish: ${err.message} It is tried again every few hours, or press Sync now.`))
    .then(() => Promise.all([reloadIntegrations(), loadBrokers()])).catch(() => {});
}
async function saveDialog(anyway) {
  const note = $('dlg-note'), p = picked;
  clearResult(); busy(true);
  try {
    if (p.kind === 'wallet') return await saveWallet(note);
    if (p.kind === 'api') {
      const key = $('dlg-key').value.trim();
      if (!key) { $('dlg-key').focus(); return say(note, 'err', 'Paste an API key first.'); }
      if (!anyway) {
        say(note, 'busy', `Testing the key with ${p.name}…`);
        const r = await api('/api/bitpanda/test', { method: 'POST', json: { api_key: key }, timeout: 45000 });
        if (!r.ok) {
          say(note, 'err', 'Not saved: ' + r.message);
          $('dlg-checks').innerHTML = r.checks.map((c) => `<li><span class="ic ${c.ok ? 'pos' : 'neg'}" aria-hidden="true">${c.ok ? '✓' : '✕'}</span><span><b>${esc(c.name)}</b> · ${esc(c.detail)}</span></li>`).join('');
          $('dlg-checks').hidden = r.checks.length < 2;  // a single failed check is already the message
          $('dlg-anyway').hidden = false;
          return;
        }
      }
      say(note, 'busy', 'Saving…');
      return await saveKey(key, !anyway);
    }
    say(note, 'busy', 'Saving…');
    const files = [...$('dlg-file').files];
    let result = '';
    // Files first: if one is refused, nothing has been added yet and the dialog stays open to pick another.
    if (files.length) result = ' ' + await uploadFiles(p.id, files, note);
    showIntegrations(await api('/api/integrations/' + p.id, { method: 'PUT', json: { withholds_kest: $('dlg-kest').checked } }));
    dlg.close();
    say($('int-note'), 'ok', `${p.name} ${editing ? 'saved' : 'added'}.${result}`);
  } catch (err) { say(note, 'err', err.message); }
  finally { busy(false); loadBrokers().catch(() => {}); }
}
$('int-add').addEventListener('click', () => { say($('int-note'), '', ''); openDialog(); });
$('dlg-pick').addEventListener('click', (e) => { const b = e.target.closest('[data-pick]'); if (b) step(b.dataset.pick); });
$('dlg-back').addEventListener('click', () => step(null));
$('dlg-close').addEventListener('click', () => dlg.close());
for (const id of ['dlg-key', 'dlg-addr', 'dlg-name']) $(id).addEventListener('input', clearResult);
$('dlg-file').addEventListener('change', clearResult);
$('dlg-anyway').addEventListener('click', () => saveDialog(true));
$('dlg-form').addEventListener('submit', (e) => { e.preventDefault(); if (picked) saveDialog(false); });
dlg.addEventListener('close', () => { $('dlg-key').value = $('dlg-addr').value = ''; reloadIntegrations().catch(() => {}); });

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

// ---- Claude (MCP) ----
const when = (iso) => new Date(iso).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' });
async function loadMcp() {
  const { url, connections } = await api('/api/mcp');
  $('mcp-on').hidden = !url; $('mcp-off').hidden = !!url;
  $('mcp-url').value = url || '';
  $('mcp-cmd').textContent = `claude mcp add --transport http portfolio ${url}`;
  $('mcp-list').innerHTML = connections.map((c) => `<li data-id="${c.id}"><div class="txt"><div class="nm">${esc(c.name)} <span class="chip">Connected</span></div>
    <div class="mut">since ${esc(when(c.created_at))} · ${c.last_used ? 'last used ' + esc(when(c.last_used)) : 'not used yet'}</div></div>
    <div class="acts"><button type="button" class="link" data-disconnect>Disconnect</button></div></li>`).join('');
}
$('mcp-copy').addEventListener('click', async () => {
  try { await navigator.clipboard.writeText($('mcp-url').value); say($('mcp-note'), 'ok', 'Address copied.'); }
  catch { $('mcp-url').select(); say($('mcp-note'), 'err', 'Could not copy. The address is selected, press Ctrl+C.'); }
});
$('mcp-list').addEventListener('click', async (e) => {
  if (!e.target.matches('[data-disconnect]')) return;
  const note = $('mcp-note');
  e.target.disabled = true;
  try {
    await api('/api/mcp/connections/' + e.target.closest('li').dataset.id, { method: 'DELETE' });
    say(note, 'ok', 'Disconnected. To use it again, connect again in Claude.');
  } catch (err) { say(note, 'err', 'Not disconnected: ' + err.message); }
  await loadMcp().catch((err) => say(note, 'err', err.message));
});

(async function init() {
  form.elements.birth_year.max = new Date().getFullYear();
  try {
    me = await loadMe();
    $('s-name').value = me.name || ''; $('s-email').value = me.email || '';
    const [values, ints] = await Promise.all([api('/api/settings'), api('/api/integrations'), loadBrokers(), loadMcp()]);
    fillSettings(values); showIntegrations(ints);
    if (location.hash) document.querySelector(location.hash)?.scrollIntoView();  // the list above has only now got its height
  } catch (err) {
    document.querySelector('main').insertAdjacentHTML('afterbegin', `<div class="note err">Could not load your settings: ${esc(err.message)}</div>`);
  }
})();
