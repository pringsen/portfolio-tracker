// Settings page: profile, planning assumptions and the connection to Claude.
if (['#integrations', '#brokers'].includes(location.hash)) location.replace('/accounts' + location.hash);  // where they were before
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
    const [values] = await Promise.all([api('/api/settings'), loadMcp()]);
    fillSettings(values);
    if (location.hash) document.querySelector(location.hash)?.scrollIntoView();
  } catch (err) {
    document.querySelector('main').insertAdjacentHTML('afterbegin', `<div class="note err">Could not load your settings: ${esc(err.message)}</div>`);
  }
})();
