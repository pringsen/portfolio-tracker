// Dialog that compares what each price feed has for an asset, and saves which one to use.
const FEED_NAMES = { LS: 'Lang & Schwarz', KRAKEN: 'Kraken', XETRA: 'Xetra', BITPANDA: 'Bitpanda', MANUAL: 'By hand' };
const FEED_ABOUT = {
  KRAKEN: 'Every minute, with daily prices of about two years', XETRA: 'Found by its ISIN, 15 minutes late',
  BITPANDA: 'With each sync, every few hours', MANUAL: 'Stays until you change it',
};
const FEED_DIALOG = `<dialog id="feed-dialog" aria-labelledby="feed-title">
  <form id="feed-form">
    <div><div style="display:flex;justify-content:space-between;align-items:center"><h2 id="feed-title">Choose a price feed</h2><button type="button" class="dlg-x" id="feed-close" aria-label="Close">×</button></div>
      <p class="mut" id="feed-asset" style="margin:6px 0 0"></p></div>
    <div id="feed-body" style="display:flex;flex-direction:column;gap:16px"></div>
    <div id="feed-note" role="status" aria-live="polite" hidden></div>
    <div class="actions dlg-actions"><button type="button" class="btn ghost" id="feed-cancel">Cancel</button><button type="submit" class="btn" id="feed-save">Save</button></div>
  </form>
</dialog>`;

// done: called after a change. Returns a function that opens the dialog for a symbol.
function setupFeedDialog({ done }) {
  document.body.insertAdjacentHTML('beforeend', FEED_DIALOG);
  const dialog = $('feed-dialog'), note = $('feed-note');
  let info, feed, found, chosen, run = 0, searchRun = 0, chartRun = 0, timer;  // chosen: the instrument's chart data, or null

  const offer = (f) => info.offers.find((o) => o.feed === f);
  const when = (o) => {
    if (!o.price_at && !o.price_date) return '';
    const at = o.price_at ? new Date(o.price_at) : new Date(o.price_date + 'T00:00');
    const year = at.getFullYear() === new Date().getFullYear() ? {} : { year: 'numeric' };
    return at.toLocaleString('en-GB', { day: 'numeric', month: 'short', ...year, ...(o.price_at && { hour: '2-digit', minute: '2-digit' }) });
  };
  const price = (o) => eur(o.price_eur, priceDigits(o.price_eur));
  const right = (o) => (o.price_eur ? `<b>${price(o)}</b><span class="mut">${esc(when(o))}</span>` : `<b>No price yet</b><span class="mut">${o.feed === 'LS' ? 'choose an instrument' : 'for this asset'}</span>`);
  const instrumentText = (c) => (c.days ? `${c.days.toLocaleString('en-US')} daily prices since ${dayText(dayMs(c.since))}` : 'No daily prices yet');

  function card(o) {
    const more = o.feed === 'LS' ? `<div class="offer-more" id="feed-ls"><label>Search by name, ISIN or WKN<input type="search" id="feed-q" maxlength="80" autocomplete="off" spellcheck="false"></label><div class="found" id="feed-found" aria-live="polite"></div></div>`
      : o.feed === 'MANUAL' ? `<div class="offer-more" id="feed-hand"><label>Price in EUR<input type="number" id="feed-price" min="0" step="any" inputmode="decimal"></label></div>` : '';
    return `<div class="offer"><label><input type="radio" name="feed" value="${o.feed}"><span><b>${esc(FEED_NAMES[o.feed])}</b><span class="mut" data-about="${o.feed}"></span></span><span data-right="${o.feed}"></span></label>${more}</div>`;
  }

  function render() {
    for (const o of info.offers) {
      const shown = o.feed === 'LS' ? { feed: 'LS', ...chosen } : o;
      dialog.querySelector(`[data-right=${o.feed}]`).innerHTML = right(shown);
      dialog.querySelector(`[data-about=${o.feed}]`).textContent = o.feed !== 'LS' ? FEED_ABOUT[o.feed] : chosen ? instrumentText(chosen) : o.problem || 'Search for the instrument';
    }
    if ($('feed-ls')) $('feed-ls').hidden = feed !== 'LS' && $('feed-backup').value !== 'LS';
    $('feed-hand').hidden = feed !== 'MANUAL';
    renderBackups();
    $('feed-save').textContent = feed === 'MANUAL' ? 'Use this price' : feed ? 'Use ' + FEED_NAMES[feed] : 'Save';
    $('feed-save').disabled = !feed || (feed === 'LS' && !chosen);
  }

  function renderBackups() {
    const select = $('feed-backup'), keep = select.value;
    const usable = info.offers.map((o) => o.feed).filter((f) => f !== feed && f !== 'MANUAL' && (f !== 'LS' || chosen || keep === 'LS'));
    select.innerHTML = '<option value="">Nothing, keep the last price</option>' + usable.map((f) => `<option value="${f}">${esc(FEED_NAMES[f])}</option>`).join('');
    select.value = usable.includes(keep) ? keep : '';
    $('feed-backup-row').hidden = feed === 'MANUAL' || !usable.length;
  }

  function renderFound(text) {
    $('feed-found').innerHTML = text ? `<div class="mut">${esc(text)}</div>` : found.map((i) => `<button type="button" data-id="${esc(i.id)}" aria-pressed="${!!chosen && chosen.instrument.id === i.id}"><span><b>${esc(i.name || 'Instrument ' + i.id)}</b><span class="mut">${esc([i.kind, i.isin, i.wkn && 'WKN ' + i.wkn].filter(Boolean).join(' · '))}</span></span>${i.isin && i.isin === info.symbol ? '<span class="chip">Same ISIN</span>' : ''}</button>`).join('');
  }

  async function search(text) {
    const mine = ++searchRun;
    if (text.length < 2) { found = chosen ? [chosen.instrument] : []; return renderFound(); }
    renderFound('Searching…');
    try {
      const list = await api('/api/feeds/ls/search?q=' + encodeURIComponent(text));
      if (mine !== searchRun) return;
      found = list;
      renderFound(found.length ? '' : 'Lang & Schwarz has nothing under that. The ISIN finds most instruments.');
    } catch (err) { if (mine === searchRun) renderFound(err.message); }
  }

  async function pick(id) {
    const mine = ++chartRun;
    say(note, 'busy', 'Reading its prices…');
    chosen = null;
    render();
    try {
      const c = await api('/api/feeds/ls/' + id);
      if (mine !== chartRun) return;
      chosen = { ...c, instrument: found.find((i) => i.id === id) || c.instrument };
      say(note, '', '');
    } catch (err) { if (mine === chartRun) say(note, 'err', err.message); }
    if (mine === chartRun) { renderFound(); render(); }
  }

  async function open(symbol) {
    const mine = ++run;
    searchRun++; chartRun++;
    info = null; feed = ''; found = []; chosen = null;
    $('feed-asset').textContent = '';
    $('feed-body').innerHTML = '<div class="empty">Asking the feeds…</div>';
    $('feed-save').disabled = true;
    say(note, '', '');
    if (!dialog.open) dialog.showModal();
    try {
      const got = await api(`/api/assets/${encodeURIComponent(symbol)}/feeds`, { timeout: 90000 });
      if (mine !== run) return;
      info = got;
    } catch (err) {
      if (mine === run) { $('feed-body').innerHTML = ''; say(note, 'err', err.message); }
      return;
    }
    $('feed-asset').textContent = [info.name, info.name !== info.symbol && info.symbol].filter(Boolean).join(' · ');
    $('feed-body').innerHTML = `<fieldset class="offers" aria-label="Price feeds">${info.offers.map(card).join('')}</fieldset>
      ${info.missing.length ? `<div><b style="font-weight:600;font-size:13px">No price for this asset</b><ul class="missing">${info.missing.map((m) => `<li><span>${esc(FEED_NAMES[m.feed])}</span><span class="mut">${esc(m.why)}</span></li>`).join('')}</ul></div>` : ''}
      <label id="feed-backup-row" style="font-size:13px;font-weight:500">If it has no new price for more than a day, use<select id="feed-backup"><option value="${esc(info.backup)}"></option></select></label>`;
    const ls = offer('LS');
    if (ls && ls.instrument) { chosen = ls; found = [ls.instrument]; }
    // Nothing chosen yet: start with the source that set the price last
    feed = info.feed || (offer(info.price_source) ? info.price_source : '');
    const radio = dialog.querySelector(`input[name=feed][value="${feed}"]`);
    if (radio) radio.checked = true; else feed = '';
    $('feed-price').value = info.price_eur || '';
    if (ls) renderFound();
    render();
  }

  async function save(force) {
    $('feed-save').disabled = true;
    say(note, 'busy', 'Saving…');
    const mine = run, backup = feed === 'MANUAL' ? '' : $('feed-backup').value;
    try {
      await api(`/api/assets/${encodeURIComponent(info.symbol)}/feed`, { method: 'PUT', timeout: 90000, json: {
        feed, backup, force, instrument: chosen && [feed, backup].includes('LS') ? chosen.instrument.id : '', price_eur: feed === 'MANUAL' ? +$('feed-price').value : null } });
      if (mine === run) dialog.close();
      await done();
    } catch (err) {
      if (mine !== run) return;
      say(note, 'err', err.message);
      $('feed-save').disabled = false;
      if (err.status === 409 && !force && feed !== 'MANUAL') {
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'link'; b.textContent = 'Use it anyway'; b.style.marginLeft = '8px';
        b.addEventListener('click', () => save(true));
        note.append(b);
      }
    }
  }

  dialog.addEventListener('input', (e) => {
    if (e.target.id !== 'feed-q') return;
    clearTimeout(timer);
    timer = setTimeout(() => search(e.target.value.trim()), 350);
  });
  dialog.addEventListener('change', (e) => {
    if (e.target.name === 'feed') feed = e.target.value;
    if (e.target.name === 'feed' || e.target.id === 'feed-backup') { say(note, '', ''); render(); }
  });
  dialog.addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target.id === 'feed-q') e.preventDefault(); });  // would save
  dialog.addEventListener('click', (e) => {
    const b = e.target.closest('#feed-found button');
    if (b) pick(b.dataset.id);
  });
  dialog.addEventListener('close', () => { run++; searchRun++; chartRun++; clearTimeout(timer); });
  $('feed-close').addEventListener('click', () => dialog.close());
  $('feed-cancel').addEventListener('click', () => dialog.close());
  $('feed-form').addEventListener('submit', (e) => { e.preventDefault(); save(false); });
  return open;
}
