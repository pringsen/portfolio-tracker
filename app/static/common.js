// Helpers shared by the dashboard and the settings page.
const $ = (id) => document.getElementById(id);
const eur = (v, d = 0) => (v < 0 ? '−' : '') + '€' + Math.abs(v).toLocaleString('en-US', { maximumFractionDigits: d, minimumFractionDigits: d });
const pct = (v, d = 1) => (v * 100).toFixed(d) + '%';
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

// fetch + JSON with readable errors: the server's "detail", or what went wrong on the way (proxy page, network, timeout).
async function api(path, opts = {}) {
  const { timeout = 30000, ...rest } = opts;
  if (rest.json !== undefined) {
    rest.body = JSON.stringify(rest.json); delete rest.json;
    rest.headers = { 'content-type': 'application/json', ...(rest.headers || {}) };
  }
  let r;
  try { r = await fetch(path, { ...rest, signal: AbortSignal.timeout(timeout) }); }
  catch (err) {
    throw new Error(err.name === 'TimeoutError' ? `No answer from the server after ${timeout / 1000} s` : 'Could not reach the server: ' + err.message);
  }
  if (r.status === 401) { location.href = '/login'; throw new Error('Signed out'); }
  const body = await r.text();
  let data;
  try { data = body ? JSON.parse(body) : {}; } catch { data = null; }
  if (!r.ok) {
    let detail = data && data.detail;
    if (Array.isArray(detail)) detail = detail.map((d) => `${(d.loc || []).slice(1).join('.')}: ${d.msg}`).join('; ');
    throw Object.assign(new Error(detail || `Server error ${r.status} ${r.statusText}`.trim()), { status: r.status });
  }
  if (data === null) throw new Error('The server sent an unexpected answer (not JSON)');
  return data;
}

// Short status line next to a button: kind is 'busy', 'ok' or 'err'.
function say(el, kind, text) {
  el.className = 'note ' + kind;
  el.textContent = text;
  el.hidden = !text;
}

// Rows an import left out because it doesn't know their type, e.g. " · 2 rows not imported (SPLIT)".
function skippedText(r) {
  const kinds = Object.keys(r.skipped || {}), n = Object.values(r.skipped || {}).reduce((a, b) => a + b, 0);
  return n ? ` · ${n} row${n > 1 ? 's' : ''} not imported (${kinds.join(', ')})` : '';
}

// What an import should tell besides its counts: how rows were read, and what is still missing.
const importNotes = (r) => [...(r.warnings || []), ...(r.notes || [])];

async function loadMe() {
  const me = await api('/api/me');
  const who = $('who'); who.hidden = false;
  if (me.picture && me.picture.startsWith('https://')) { const img = document.createElement('img'); img.src = me.picture; img.alt = ''; img.referrerPolicy = 'no-referrer'; who.prepend(img); }
  $('me').textContent = (me.name || me.email)[0].toUpperCase();
  $('who-name').textContent = me.name || me.email; $('who-email').textContent = me.email;
  $('sign-out').addEventListener('click', async () => { await fetch('/auth/logout', { method: 'POST' }); location.href = '/login'; });
  return me;
}

// The menu behind More, on phones
document.addEventListener('click', (e) => { const more = document.querySelector('.more[open]'); if (more && !more.contains(e.target)) more.open = false; });
