// Shared by the holdings table and the page that compares prices: ranges, formats, chart helpers and the import dialog.
const PRICE_RANGES = [['1M', 31], ['6M', 183], ['1Y', 365], ['3Y', 1096], ['5Y', 1826], ['Max', 0]];

const DAY_MS = 864e5;
const dayMs = (iso) => Date.parse(iso + 'T00:00Z');
const dayText = (ms, opts = { day: 'numeric', month: 'short', year: 'numeric' }) => new Date(ms).toLocaleDateString('en-GB', { timeZone: 'UTC', ...opts });
const priceText = (v) => eur(v, v >= 1000 || !v ? 0 : v >= 1 ? 2 : 4);
const changeText = (v) => v >= 10 ? Math.round(v + 1).toLocaleString('en-US') + '×' : (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v * 100).toFixed(1) + '%';

// Labels of a time axis: days, months or years, depending on its length
function rangeFormat(x0, x1) {
  const span = (x1 - x0) / DAY_MS;
  return span > 1100 ? { year: 'numeric' } : span > 150 ? { month: 'short', year: '2-digit' } : { day: 'numeric', month: 'short' };
}

// SVG path through [time, price] points in a box of 1000 x 100
const pricePath = (pts, x0, x1, lo, hi) => 'M' + pts.map(([t, p]) => `${(((t - x0) / (x1 - x0 || 1)) * 1000).toFixed(1)},${(100 - ((p - lo) / (hi - lo || 1)) * 100).toFixed(2)}`).join('L');

function niceTicks(lo, hi, n) {
  const raw = (hi - lo) / n, mag = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 2.5, 5, 10].find((k) => k * mag >= raw) * mag;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) out.push(v);
  return out;
}

function showRanges(selected) {
  $('price-ranges').innerHTML = PRICE_RANGES.map(([label, days]) => `<button type="button" class="pill${days === selected ? ' on' : ''}" aria-pressed="${days === selected}" data-days="${days}">${label}</button>`).join('');
}

// ---- Import ----
const IMPORT_DIALOG = `<dialog id="price-dialog" aria-labelledby="price-dlg-title">
  <form id="price-form">
    <div style="display:flex;justify-content:space-between;align-items:center"><h2 id="price-dlg-title">Import prices</h2><button type="button" class="dlg-x" id="price-close" aria-label="Close">×</button></div>
    <p class="mut" style="margin:0;font-size:13px">Price history from Lang &amp; Schwarz (JSON), Kraken's daily price download, or any CSV with a date and a price in EUR. Days you already have stay as they are.</p>
    <div class="fields">
      <label>Files<input type="file" id="price-files" multiple required accept=".csv,.json,.txt,text/csv,application/json"></label>
      <label>Asset<select id="price-asset"></select></label>
    </div>
    <div id="price-result" aria-live="polite" style="display:flex;flex-direction:column;gap:8px"></div>
    <div style="display:flex;justify-content:flex-end"><button class="btn" type="submit" id="price-submit">Import</button></div>
  </form>
</dialog>`;

// assets: () => [[symbol, name]] to choose from; selected: () => the symbol to start with; done: called after an import
function setupPriceImport({ assets, selected, done }) {
  document.body.insertAdjacentHTML('beforeend', IMPORT_DIALOG);
  const dialog = $('price-dialog'), files = $('price-files');

  function open(symbol) {
    $('price-asset').innerHTML = '<option value="">As named in the file</option>' + [...new Map(assets())].map(([s, n]) => `<option value="${esc(s)}">${esc(n)} (${esc(s)})</option>`).join('');
    $('price-asset').value = symbol || '';
    files.value = '';
    $('price-result').innerHTML = '';
    if (!dialog.open) dialog.showModal();
  }

  async function importFile(file, symbol, line, force) {
    const fd = new FormData(); fd.append('file', file);
    const q = new URLSearchParams({ ...(symbol && { symbol }), ...(force && { force }) });
    say(line, 'busy', `${file.name}…`);
    try {
      const r = await api('/api/prices/import?' + q, { method: 'POST', body: fd, timeout: 120000 });
      say(line, 'ok', r.assets.map((a) => `${a.name}: ${a.added.toLocaleString('en-US')} new days, file covers ${dayText(dayMs(a.first))} to ${dayText(dayMs(a.last))}`).join('; '));
    } catch (err) {
      say(line, 'err', `${file.name}: ${err.message}`);
      if (err.status === 409 && !force) {
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'link'; b.textContent = 'Import anyway'; b.style.marginLeft = '8px';
        b.addEventListener('click', async () => { await importFile(file, symbol, line, true); await done(); });
        line.append(b);
      }
    }
  }

  $('price-import')?.addEventListener('click', () => open(selected()));
  $('price-close').addEventListener('click', () => dialog.close());
  $('price-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    $('price-submit').disabled = true;
    $('price-result').innerHTML = '';
    for (const file of files.files) {
      const line = document.createElement('div');
      $('price-result').append(line);
      await importFile(file, $('price-asset').value, line);
    }
    $('price-submit').disabled = false;
    await done();
  });
  return { open, files, submit: () => $('price-form').requestSubmit() };
}
