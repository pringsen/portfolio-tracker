// Physical assets: gold coins, and things that are depreciated. A second table on the Portfolio page, with its dialogs.
const THING_COLORS = { GOLD: '#B08A1E', WEAR: '#3F6FA8' };
const WEAR_METHODS = {
  LINE: ['Straight-line depreciation', 'The same amount each year, for example the contribution to a cooperative flat'],
  REST: ['Declining-balance depreciation', 'A share of what is left each year. Fast at first, then slower, like a car'],
  DATE: ['Straight-line to a residual value', 'Down to a set value by a day, for example a lease or a machine'],
};
let openThing = null, thingLine = null, thingForm = null, goldNow = null;

const today = () => new Date().toLocaleDateString('sv');
const thingUrl = (t, more = '') => `/api/things/${encodeURIComponent(t.symbol)}${more}`;
const trimmed = (v, d = 2) => +(+v).toFixed(d);
const coinCount = (t) => t.bookings.reduce((s, b) => s + (b.type === 'BUY' ? b.quantity : -b.quantity), 0);

function schedule(t) {
  if (t.method === 'LINE') return t.rate ? `straight-line, ${trimmed(t.rate * 100)}% of ${eur(t.start_eur)} a year` : 'no depreciation';
  if (t.method === 'REST') return `declining-balance, ${trimmed(t.rate * 100)}% a year`;
  return `straight-line to a residual value of ${eur(t.end_eur)} on ${isoDay(t.end_on)}`;
}

function thingPrice(t) {
  if (!t.places.length) return { text: 'Sold', sub: '' };
  if (t.kind === 'WEAR') return { text: 'Depreciation', sub: schedule(t) };
  const age = priceAge(t.places[0]);
  return t.gold_eur == null ? { text: 'Cost basis', sub: 'no gold price yet', old: true }
    : { text: 'Bid price', sub: `gold price ${age.text}${t.cut ? `, less ${trimmed(t.cut * 100)}% dealer discount` : ''}`, old: age.old };
}

function thingRow(t) {
  const open = t.symbol === openThing, p = thingPrice(t), gain = t.periods.all.gain_eur;
  const sub = t.kind === 'GOLD' ? `${coins(coinCount(t))} × 1 oz` : `since ${isoDay(t.start_on)}`;
  return `<tr class="hold${open ? ' open' : ''}" data-thing="${esc(t.symbol)}"><th scope="row" style="font-weight:500"><button type="button" class="h-name" aria-expanded="${open}">${esc(t.name)}</button><div class="mut" style="font-size:12px;font-weight:400">${sub}</div></th>
    ${cell('Total gain / loss', signed(gain), tone(gain))}${cell('Market value', eur(t.value_eur))}${cell('Weight', pct(t.value_eur / totalAssets()))}${cell('Valuation', `${p.text}<div class="${p.old ? 'neg' : 'mut'}" style="font-size:12px">${esc(p.sub)}</div>`)}</tr>
    ${open ? '<tr class="hist"><td colspan="5"><div id="thing-detail"></div></td></tr>' : ''}`;
}

function renderThings() {
  const list = state.things, sum = (f) => list.reduce((s, t) => s + f(t), 0);
  if (openThing && !list.some((t) => t.symbol === openThing)) openThing = null;
  $('things-table').innerHTML = !list.length ? '<div class="empty">Gold coins at home, or something that is depreciated each year? Add it, and it counts in your net worth.</div>'
    : `<table class="t levels-t things-t"><thead><tr><th>Asset</th><th class="r">${term('gain', 'Total gain / loss')}</th><th class="r">${term('market')}</th><th class="r">${term('weight', 'Weight')}</th><th class="r">Valuation method</th></tr></thead><tbody>${list.map(thingRow).join('')}</tbody>
      ${list.length > 1 ? `<tfoot><tr><th scope="row">Total</th>${cell('Total gain / loss', signed(sum((t) => t.periods.all.gain_eur)), tone(sum((t) => t.periods.all.gain_eur)))}${cell('Market value', eur(sum((t) => t.value_eur)))}${cell('Weight', pct(sum((t) => t.value_eur) / totalAssets()))}<td class="r"></td></tr></tfoot>` : ''}</table>`;
  renderThing();
}

function renderThing() {
  const t = state.things.find((x) => x.symbol === openThing), el = $('thing-detail');
  if (!t || !el) return;
  const kv = (name, value, cls = '') => `<div class="kv"><span class="mut">${name}</span><span class="${cls}" style="text-align:right">${value}</span></div>`;
  const all = t.periods.all, ytd = t.periods.ytd, plan = kv('Projection', t.in_plan ? 'Included' : 'Excluded');
  const year = ytd ? kv(`${ytd.gain_eur < 0 ? 'Loss' : 'Gain'} in ${new Date().getFullYear()}`, signed(ytd.gain_eur), tone(ytd.gain_eur)) : '';
  const button = (act, text, ghost = true) => `<button type="button" class="btn small${ghost ? ' ghost' : ''}" data-act="${act}">${text}</button>`;
  let figures, below = '', key, buttons;
  if (t.kind === 'GOLD') {
    key = '<span><i style="border-color:#B08A1E"></i>Value at the bid price</span><span><i class="dash"></i>Net purchases</span>';
    figures = (t.gold_eur == null ? '' : kv('Gold price, one ounce', eur(t.gold_eur, 2))) + kv(t.gold_eur == null ? 'Value of a coin' : term('bid', 'Bid price of a coin'), `${eur(t.price_eur, 2)}`) + kv('Total gain or loss', signed(all.gain_eur), tone(all.gain_eur)) + year
      + kv(term('deferred', 'Deferred tax'), Math.abs(t.short_gain_eur) < 0.5 ? '€0, held for over a year' : t.short_gain_eur > 0 ? `Income tax on ${eur(t.short_gain_eur)}, the gain on coins bought within a year` : '€0, no gain on coins bought within a year') + plan;
    buttons = button('buy', 'Add coins', false) + button('sell', 'Sell coins') + button('edit', 'Edit') + button('remove', 'Remove');
    below = `<h3>Purchases and sales</h3>${t.bookings.map((b) => `<div class="kv"><span>${b.type === 'BUY' ? 'Bought' : 'Sold'} ${coins(b.quantity)}<div class="mut" style="font-size:12px">${isoDay(b.date)}</div></span><span style="text-align:right">${eur(b.each_eur, 2)} each<div><button type="button" class="link" style="padding:4px 0" data-act="booking" data-id="${b.id}">Change</button></div></span></div>`).join('')}`;
  } else {
    key = '<span><i style="border-color:#3F6FA8"></i>Book value so far</span><span><i style="border-top:3px dotted #3F6FA8"></i>Planned</span>';
    figures = kv('Initial value', `${eur(t.start_eur)} on ${isoDay(t.start_on)}`) + (t.fixed_on ? kv('Revalued', `${eur(t.fixed_eur)} on ${isoDay(t.fixed_on)}`) : '') + kv(term('depreciation', 'Accumulated depreciation'), signed(all.gain_eur), tone(all.gain_eur)) + year
      + kv('Depreciation, next 12 months', signed(-t.next_year_eur), tone(-t.next_year_eur)) + kv('Book value in 10 years', eur(t.ahead[9][1])) + plan;
    buttons = button('correct', 'Revalue', false) + button('edit', 'Change the depreciation') + button('remove', 'Remove');
  }
  el.innerHTML = `<div class="a-two"><div><div class="a-key">${key}</div><div id="thing-chart"></div>${below}</div><div>${figures}<div class="actions" style="gap:8px;margin-top:16px">${buttons}</div></div></div>`;
  const points = thingLine?.symbol === t.symbol ? thingLine.points : null;
  if (!points) $('thing-chart').innerHTML = '<div class="empty">Loading…</div>';
  else if (points.length < 2 && t.places.length) $('thing-chart').innerHTML = '<div class="empty">Past prices are on their way. That takes about 10 minutes after you add coins.</div>';
  else valueChart($('thing-chart'), points, { color: THING_COLORS[t.kind], ahead: (t.ahead || []).map(([day, value]) => ({ t: dayMs(day), value })), putIn: t.kind === 'GOLD' });
}

async function loadThingLine() {
  const symbol = openThing;
  if (!symbol) return;
  const d = await api(`/api/performance/${encodeURIComponent(symbol)}?period=all`).catch(() => ({ points: [] }));  // sold completely
  if (openThing !== symbol) return;
  // The line starts on the day before the purchase, with nothing
  thingLine = { symbol, points: d.points.filter(([, value]) => value > 0).map(([day, value, put]) => ({ t: dayMs(day), value, put })) };
  renderThing();
}

// ---- Dialog: one form for everything that can be entered ----
document.body.insertAdjacentHTML('beforeend', `<dialog id="thing-dialog" aria-labelledby="thing-title"><form id="thing-form" novalidate>
  <h2 id="thing-title"></h2><div id="thing-body" class="thing-body"></div><div id="thing-note" role="status" hidden></div>
  <div class="actions dlg-actions"><button type="button" class="link" id="thing-delete" style="margin-right:auto" hidden>Remove this entry</button><button type="button" class="btn ghost" id="thing-cancel">Cancel</button><button class="btn" id="thing-save">Save</button></div></form></dialog>`);

const field = (id, label, type, value, more = '') => `<label>${label}<input id="t-${id}" type="${type}" value="${esc(value ?? '')}" ${type === 'number' ? 'step="any" inputmode="decimal" min="0"' : ''} ${more}></label>`;
const choice = (name, value, on, [title, sub]) => `<label class="pick"><input type="radio" name="t-${name}" value="${value}"${on ? ' checked' : ''}><span><b>${title}</b><span class="mut">${sub}</span></span></label>`;
const chosen = (name) => document.querySelector(`[name="t-${name}"]:checked`)?.value;
const num = (id) => { const el = $('t-' + id); return el && el.value !== '' && el.validity.valid ? +el.value : null; };
const inPlan = (on) => `<label class="check" style="white-space:normal"><input type="checkbox" id="t-plan"${on ? ' checked' : ''}> Include it in the projection</label>`;

function goldFields(t) {
  return `<div class="fields"><fieldset>${field('name', 'Name', 'text', t?.name ?? 'Gold coins', 'maxlength="128"')}${t ? '' : field('count', 'Number of coins, 1 oz each', 'number', '')
    + field('each', 'Paid for each, €', 'number', '') + field('date', 'Bought on', 'date', '', `max="${today()}"`)}${field('cut', 'Dealer discount on the gold price, %', 'number', trimmed((t?.cut ?? 0.01) * 100), 'max="99"')}</fieldset></div>${inPlan(t?.in_plan ?? true)}`;
}
function wearFields(t) {
  return `<div class="fields"><fieldset>${field('name', 'Name', 'text', t?.name, 'maxlength="128"')}${field('start', 'Initial value, €', 'number', t?.start_eur)}${field('from', 'Start', 'date', t?.start_on, `max="${today()}"`)}</fieldset></div>
    <div role="radiogroup" aria-label="Depreciation method" class="picks">${Object.entries(WEAR_METHODS).map(([m, text]) => choice('method', m, m === (t?.method ?? 'LINE'), text)).join('')}</div>
    <div class="fields" data-for="rate"><fieldset>${field('rate', 'Depreciation rate a year, %', 'number', t ? trimmed(t.rate * 100, 4) : '', 'max="100"')}</fieldset></div>
    <div class="fields" data-for="date"><fieldset>${field('end', 'Residual value, €', 'number', t?.end_eur)}${field('until', 'On', 'date', t?.end_on)}</fieldset></div>${inPlan(t?.in_plan ?? false)}`;
}
const PREVIEW = '<div class="thing-preview" id="thing-preview" aria-live="polite"></div>';

function openThingDialog(form) {
  thingForm = form;
  const { act, thing: t, booking: b } = form, body = $('thing-body');
  $('thing-title').textContent = { add: 'Add a physical asset', edit: t?.name, correct: `What is ${t?.name} worth?`, buy: 'Add coins', sell: 'Sell coins', booking: b?.type === 'SELL' ? 'Change the sale' : 'Change the purchase' }[act];
  $('thing-delete').hidden = act !== 'booking';
  if (act === 'add') {
    body.innerHTML = `<div role="radiogroup" aria-label="Kind" class="picks two">${choice('kind', 'GOLD', true, ['Gold coins', 'Follow the gold price'])}${choice('kind', 'WEAR', false, ['Depreciating asset', 'Follows a schedule'])}</div><div id="thing-fields" class="thing-body">${goldFields()}</div>${PREVIEW}`;
    api('/api/gold').then((r) => { goldNow = r.price_eur; preview(); }).catch(() => {});
  } else if (act === 'edit') body.innerHTML = t.kind === 'GOLD' ? goldFields(t) : wearFields(t) + PREVIEW;
  else if (act === 'correct') body.innerHTML = `<div class="fields"><fieldset>${field('value', 'Value, €', 'number', t.fixed_eur ?? '')}${field('date', 'On', 'date', t.fixed_on ?? today(), `max="${today()}"`)}</fieldset></div><p class="mut" style="margin:0;font-size:12px">From that day on, the schedule continues from this value. Leave the value empty to go back to the schedule alone.</p>`;
  else {
    const kind = b?.type ?? (act === 'sell' ? 'SELL' : 'BUY');
    body.innerHTML = `<div class="fields"><fieldset>${field('count', 'Number of coins', 'number', b?.quantity)}${field('each', kind === 'BUY' ? 'Paid for each, €' : 'Received for each, €', 'number', b ? trimmed(b.each_eur, 4) : '')}${field('date', kind === 'BUY' ? 'Bought on' : 'Sold on', 'date', b?.date ?? today(), `max="${today()}"`)}</fieldset></div>
      ${kind === 'SELL' ? '<p class="mut" style="margin:0;font-size:12px">If you sell within a year of buying, the gain is taxed as income. The app doesn’t add that to your tax figures.</p>' : ''}`;
  }
  say($('thing-note'), 'busy', '');
  $('thing-save').disabled = $('thing-delete').disabled = false;
  $('thing-save').textContent = act === 'add' ? 'Add' : 'Save';
  preview();
  $('thing-dialog').showModal();
}

// The same schedule as in app/things.py, to show what the entries lead to before they are saved
function worthOn(s, t) {
  const fixed = s.fixed && t >= s.fixed.t, [value, since] = fixed ? [s.fixed.value, s.fixed.t] : [s.start, s.from], years = Math.max(t - since, 0) / 315576e5;
  if (s.method === 'LINE') return Math.max(value - s.start * s.rate * years, 0);
  if (s.method === 'REST') return value * (1 - s.rate) ** years;
  return t >= s.until ? s.end : value + (s.end - value) * Math.max(t - since, 0) / (s.until - since);
}

function preview() {
  const el = $('thing-preview'), method = chosen('method');
  document.querySelectorAll('#thing-body [data-for]').forEach((x) => { x.hidden = (x.dataset.for === 'date') !== (method === 'DATE'); });
  if (!el) return;
  const kind = thingForm.thing?.kind ?? chosen('kind'), show = (value, text, chart = '') => { el.innerHTML = `<div class="kv" style="border:0;padding:0;align-items:baseline"><b>Market value today</b><span class="h" style="font-size:26px;font-weight:600">${value}</span></div><div class="mut">${text}</div>${chart}`; };
  if (kind === 'GOLD') {
    const n = num('count'), each = num('each'), cut = num('cut') ?? 0;
    if (goldNow == null) return show('–', 'The gold price can’t be read right now. Until it can, the coins count at what you paid.');
    const coin = goldNow * (1 - cut / 100), gain = n * (coin - each);
    return show(n ? eur(n * coin) : '–', n ? `${coins(n)} × ${eur(coin, 2)}${each == null ? '' : `, a ${gain < 0 ? 'loss' : 'gain'} of ${eur(Math.abs(gain))}`}` : `A dealer would pay ${eur(coin, 2)} for a coin`);
  }
  const t = thingForm.thing, s = { method, start: num('start'), from: dayMs($('t-from').value), rate: (num('rate') ?? NaN) / 100, end: num('end'), until: dayMs($('t-until').value), fixed: t?.fixed_on ? { t: dayMs(t.fixed_on), value: t.fixed_eur } : null };
  if (!s.start || !$('t-from').value || (method === 'DATE' ? s.end == null || !(s.until > s.from) : isNaN(s.rate))) return show('–', 'Enter the initial value, the start and the depreciation.');
  const now = dayMs(today()), last = Math.max(now + 20 * 315576e5, method === 'DATE' ? s.until : 0), value = worthOn(s, now), next = value - worthOn(s, now + 365 * 864e5);
  const X = (t) => ((t - s.from) / (last - s.from)) * 560, top = Math.max(s.start, s.fixed?.value ?? 0), Y = (v) => 98 - (v / top) * 90;
  const line = Array.from({ length: 101 }, (_, i) => s.from + (i / 100) * (last - s.from)).map((t) => `${X(t).toFixed(1)},${Y(worthOn(s, t)).toFixed(1)}`).join('L');
  show(eur(value), `${eur(Math.abs(s.start - value))} ${value > s.start ? 'more' : 'less'} than at the start. Depreciation in the next 12 months: ${eur(next)}.`,
    `<svg viewBox="0 0 560 100" aria-hidden="true" style="width:100%;display:block;margin-top:10px"><path d="M0,98H560" stroke="#8A8F99"/><path d="M${line}" fill="none" stroke="${THING_COLORS.WEAR}" stroke-width="2.5"/><circle cx="${X(now).toFixed(1)}" cy="${Y(value).toFixed(1)}" r="5" fill="${THING_COLORS.WEAR}" stroke="#F1EFE7" stroke-width="2"/></svg>
     <div class="kv mut" style="border:0;padding:2px 0 0;font-size:12px"><span>${new Date(s.from).getUTCFullYear()}</span><span>${new Date(last).getUTCFullYear()}</span></div>`);
}

// What to send, or the reason why it can't be sent yet
function thingRequest() {
  const { act, thing: t, booking: b } = thingForm, need = (value, text) => { if (value == null || value === '') throw new Error(text); return value; };
  if (act === 'correct') {
    if (!$('t-value').validity.valid) throw new Error('The value must be a number of 0 or more.');
    const value = num('value');
    return [thingUrl(t, '/value'), 'PUT', { value_eur: value, on: value == null ? null : need($('t-date').value, 'Enter the day of this value.') }];
  }
  const booking = () => ({ quantity: need(num('count') || null, 'Enter the number of coins.'), each_eur: need(num('each'), 'Enter the price of one coin.'), date: need($('t-date').value, 'Enter the day.') });
  if (act === 'buy' || act === 'sell' || act === 'booking') return [thingUrl(t, '/bookings' + (b ? '/' + b.id : '')), b ? 'PUT' : 'POST', { type: b?.type ?? (act === 'sell' ? 'SELL' : 'BUY'), ...booking() }];
  const kind = t?.kind ?? chosen('kind'), json = { kind, name: need($('t-name').value.trim(), 'Enter a name.'), in_plan: $('t-plan').checked }, where = t ? [thingUrl(t), 'PUT'] : ['/api/things', 'POST'];
  if (kind === 'GOLD') {
    json.cut = need(num('cut'), 'Enter the dealer discount, or 0.') / 100;
    if (!t) { const { date, ...rest } = booking(); Object.assign(json, rest, { bought: date }); }
    return [...where, json];
  }
  Object.assign(json, { method: chosen('method'), start_eur: need(num('start') || null, 'Enter the initial value.'), start_on: need($('t-from').value, 'Enter when it starts.') });
  if (json.method === 'DATE') Object.assign(json, { end_eur: need(num('end'), 'Enter the residual value.'), end_on: need($('t-until').value, 'Enter the day of the end.') });
  else json.rate = need(num('rate'), 'Enter the depreciation rate, from 0 to 100.') / 100;
  return [...where, json];
}

async function sendThing(path, method, json) {
  $('thing-save').disabled = $('thing-delete').disabled = true;
  say($('thing-note'), 'busy', 'Saving…');
  try {
    const r = await api(path, { method, json });
    if (r.symbol) openThing = r.symbol;
    $('thing-dialog').close();
    thingLine = null;
    await reload();
  } catch (err) {
    say($('thing-note'), 'err', err.message);
    $('thing-save').disabled = $('thing-delete').disabled = false;
  }
}

$('thing-form').addEventListener('input', (e) => {
  say($('thing-note'), 'busy', '');
  if (e.target.name === 't-kind') $('thing-fields').innerHTML = e.target.value === 'GOLD' ? goldFields() : wearFields();
  preview();
});
$('thing-form').addEventListener('submit', (e) => {
  e.preventDefault();
  let request;
  try { request = thingRequest(); } catch (err) { return say($('thing-note'), 'err', err.message); }
  sendThing(...request);
});
$('thing-cancel').addEventListener('click', () => $('thing-dialog').close());
$('thing-delete').addEventListener('click', () => sendThing(thingUrl(thingForm.thing, '/bookings/' + thingForm.booking.id), 'DELETE'));
$('thing-add').addEventListener('click', () => openThingDialog({ act: 'add' }));
$('things-table').addEventListener('click', async (e) => {
  const button = e.target.closest('[data-act]'), thing = state.things.find((t) => t.symbol === openThing);
  if (button) {
    const act = button.dataset.act;
    if (act !== 'remove') return openThingDialog({ act, thing, booking: thing.bookings?.find((b) => b.id === +button.dataset.id) });
    if (!confirm(`Remove ${thing.name} with its whole history? It will look as if you never had it.`)) return;
    button.disabled = true;
    try { await api(thingUrl(thing), { method: 'DELETE' }); } catch (err) { button.disabled = false; return alert(err.message); }
    return reload();
  }
  const row = e.target.closest('tr.hold');
  if (!row) return;
  const byKeyboard = document.activeElement.classList.contains('h-name');
  openThing = openThing === row.dataset.thing ? null : row.dataset.thing;
  renderThings();
  if (byKeyboard) [...document.querySelectorAll('[data-thing]')].find((r) => r.dataset.thing === row.dataset.thing).querySelector('.h-name').focus();
  await loadThingLine();
});
