// The Portfolio page with nothing picked: one line from the first year, over today, to the plan, and a sentence for each year on it.
let tlAt = 0;  // which stop is shown, counted from today: -1 is the end of the last year, 1 is a year from now

// Every stop has the time it stands for. Values ahead are after tax and without inflation, so they compare with today's.
function timelineStops() {
  const [day] = past.points.at(-1), thisYear = +day.slice(0, 4), { bands, enough, years } = plan.range, out = [];
  let put = 0, before = 0;
  for (const y of past.years) {
    put += y.put_in_eur;
    if (y.year < thisYear) out.push({ at: y.year - thisYear, t: dayMs(`${y.year}-12-31`), year: y.year, value: y.end_value_eur, put, before, y });
    before = y.end_value_eur;
  }
  out.push({ at: 0, t: dayMs(day), year: thisYear, value: past.net_worth_eur });
  const goal = years[70] ?? years[50], last = Math.min(plan.rows.length - 1, Math.max(10, goal ? goal - thisYear + 3 : 25));
  for (let i = 1; i <= last; i++) {
    const real = (v) => v / (1 + plan.scenario.inflation) ** i, t = new Date(dayMs(day));
    t.setUTCFullYear(thisYear + i);
    const needed = plan.rows[i].capital_needed;
    out.push({ at: i, t: +t, year: thisYear + i, value: real(bands[50][i]), low: real(bands[25][i]), high: real(bands[75][i]), needed: needed == null ? null : real(needed), chance: enough[i] });
  }
  return out;
}

const short = (v) => (Math.abs(v) >= 1e6 ? `${eur(v / 1e6, 1)}M` : v ? `${eur(v / 1000)}k` : '€0');
const rounded = (v) => eur(Math.round(v / 1000) * 1000);
function timelineText(s) {
  const level = (v, needed) => (needed == null ? '–' : needed <= 0 ? '100%' : pct(Math.max(v, 0) / needed, 0)), sum = state.summary;
  if (!s.at) {
    const [mwr] = periodReturn('money_weighted'), t = tax.if_sold.tax_eur;
    return { title: `You have ${eur(s.value)}`, sub: sum.loans_eur ? `Today. Total assets of ${eur(totalAssets())}, less liabilities of ${eur(sum.loans_eur)} (${term('lombard')}).` : 'Today, at the latest prices. You have no liabilities.',
      facts: [[term('gain'), signed(past.gain_eur), `${mwr} on your money since ${monthText(past.since)}`, tone(past.gain_eur)], [term('contributed', 'Paid in'), eur(past.put_in_eur), 'contributions less withdrawals'],
        [term('deferred', 'Deferred tax'), eur(Math.max(t, 0)), t < -0.5 ? `selling everything would save ${eur(-t)} of this year’s tax` : 'if you sold everything today'],
        [term('funded', 'Freedom level'), pct(plan.funded_ratio_today, 0), sum.monthly_cost_eur ? independent(plan) : 'with €3,000 a month, until you <a href="/expenses">enter your expenses</a>']] };
  }
  if (s.at < 0) {
    const gain = s.value - s.put;
    return { title: `${s.year}: you had ${eur(s.value)}`, sub: `At the end of the year, loans taken off. ${s.y.gain_eur < 0 ? `Your investments lost ${eur(-s.y.gain_eur)} that year.` : `Your investments earned ${eur(s.y.gain_eur)} that year.`}`,
      facts: [[`${term('gain')} until then`, signed(gain), '', tone(gain)], [term('contributed', 'Paid in until then'), eur(s.put), ''], [`Change in ${s.year}`, signed(s.value - s.before), `of this, ${signed(s.y.put_in_eur)} paid in`, tone(s.value - s.before)],
        [`${term('twr', 'Return')} in ${s.year}`, s.y.time_weighted == null ? '–' : signedPct(s.y.time_weighted), 'time-weighted', tone(s.y.time_weighted ?? 0)]] };
  }
  const grown = s.value - plan.rows[0].available;
  return { title: `${s.year}: you would have ${rounded(s.value)}`, sub: `In the middle of ${plan.range.futures.toLocaleString('en-US')} ${term('outcomes', 'possible futures')}, after tax and in today’s money. Half of them end between ${rounded(s.low)} and ${rounded(s.high)}.${plan.left_out_eur ? ` Without ${eur(plan.left_out_eur)} of physical assets that are not in the projection.` : ''}`,
    facts: [['Chance to be independent', pct(s.chance, 0), `enough capital in ${s.year}`], [term('funded', 'Freedom level'), level(s.value, s.needed), 'in the middle of all futures'], [term('requirement', 'Needed to be independent'), s.needed == null ? 'none is enough' : rounded(s.needed), 'in today’s money'],
      ['Growth from today', signed(Math.round(grown / 1000) * 1000), 'after tax and inflation', tone(grown)]] };
}

function timelineChart(stops, s) {
  const line = past.points.map(([day, value]) => [dayMs(day), value]), ahead = stops.filter((x) => x.at > 0), now = stops.find((x) => !x.at), start = plan.rows[0].available;
  const from = { t: now.t, value: start, low: start, high: start, needed: plan.capital_needed_today }, plans = [from, ...ahead], need = plans.filter((x) => x.needed != null).map((x) => [x.t, x.needed]);
  const x0 = line[0][0], x1 = stops.at(-1).t, all = [...line.map((p) => p[1]), ...plans.flatMap((x) => [x.high, x.needed ?? 0])], lo = Math.min(0, ...all), hi = (Math.max(...all) || 1) * 1.04;
  const X = (t) => ((t - x0) / (x1 - x0)) * 100, Y = (v) => 100 - ((v - lo) / (hi - lo)) * 100, path = (pts) => pricePath(pts, x0, x1, lo, hi), ticks = niceTicks(lo, hi, 4);
  const stroke = (pts, color, more) => (pts.length > 1 ? `<path d="${path(pts)}" fill="none" stroke="${color}" vector-effect="non-scaling-stroke" ${more}/>` : '');
  $('tl-chart').innerHTML = `<div class="pc"><div class="pc-plot" id="tl-plot">${ticks.map((t) => `<i style="top:${Y(t)}%"></i>`).join('')}
    <svg viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true"><path d="${path([...plans.map((x) => [x.t, x.high]), ...plans.map((x) => [x.t, x.low]).reverse()])}Z" fill="#BBD6CC" fill-opacity=".55"/>
      <path d="${path([...line, [now.t, 0], [x0, 0]])}Z" fill="#1F6F5C" fill-opacity=".12"/>${stroke(need, '#B4541F', 'stroke-width="2" stroke-dasharray="7 5"')}${stroke(plans.map((x) => [x.t, x.value]), '#1F6F5C', 'stroke-width="2.5" stroke-dasharray="2 5"')}${stroke(line, '#1F6F5C', 'stroke-width="3" stroke-linejoin="round"')}</svg>
    <div class="pc-line" style="left:${X(s.t)}%"></div><div class="pc-dot" style="left:${X(s.t)}%;top:${Y(s.value)}%"></div></div>
    <div class="pc-y">${ticks.map((t) => `<span style="top:${Y(t)}%">${short(t)}</span>`).join('')}</div></div>`;
  const labels = [0, 0.25, 0.5, 0.75, 1].map((f) => ({ f, text: new Date(x0 + f * (x1 - x0) + 2 * DAY_MS).getUTCFullYear() })).filter((l, i, list) => !i || l.text !== list[i - 1].text);
  $('tl-x').innerHTML = labels.map((l) => `<span style="left:${l.f * 100}%;transform:translateX(${-l.f * 100}%)">${l.text}</span>`).join('');
  Object.assign($('tl-range'), { min: x0, max: x1, value: s.t });
}

function renderTimeline() {
  if (view !== 'portfolio' || !past.since) return;
  const stops = timelineStops(), s = stops.find((x) => x.at === tlAt) ?? stops.find((x) => !x.at), { title, sub, facts } = timelineText(s);
  tlAt = s.at;
  $('tl-title').textContent = title;
  $('tl-sub').innerHTML = sub;
  $('tl-range').setAttribute('aria-valuetext', title);
  $('tl-facts').innerHTML = facts.map(([label, value, small, cls]) => figure(label, value, small, cls)).join('');
  timelineChart(stops, s);
  const at = (year) => stops.find((x) => x.year === year && x.at > 0), { 50: half, 70: safe } = plan.range.years, last = stops.find((x) => x.at === -1);
  const jumps = [stops[0].at < -1 && [String(stops[0].year), stops[0]], last && [`End of ${last.year}`, last], ['Today', stops.find((x) => !x.at)], at(half) && [`Independent, ${half}`, at(half)], safe !== half && at(safe) && [`Fairly safe, ${safe}`, at(safe)]].filter(Boolean);
  $('tl-jumps').innerHTML = jumps.map(([text, x]) => `<button type="button" class="pill${x.at === s.at ? ' on' : ''}" aria-pressed="${x.at === s.at}" data-at="${x.at}">${text}</button>`).join('');
}

// ---- Events ----
const goTo = (at) => { if (at === tlAt) return; tlAt = at; renderTimeline(); };
const nearest = (t) => timelineStops().reduce((best, x) => (Math.abs(x.t - t) < Math.abs(best.t - t) ? x : best)).at;
$('tl-jumps').addEventListener('click', (e) => { const { at } = e.target.dataset; if (at) { goTo(+at); $('tl-jumps').querySelector('.on')?.focus(); } });
$('tl-range').addEventListener('input', (e) => { const at = nearest(+e.target.value); if (at === tlAt) renderTimeline(); else goTo(at); });
$('tl-range').addEventListener('keydown', (e) => {  // from year to year. By itself it would move by a day
  const stops = timelineStops(), i = stops.findIndex((x) => x.at === tlAt), to = { ArrowLeft: i - 1, ArrowDown: i - 1, ArrowRight: i + 1, ArrowUp: i + 1, PageDown: i - 5, PageUp: i + 5, Home: 0, End: stops.length - 1 }[e.key];
  if (to === undefined) return;
  e.preventDefault();
  goTo(stops[Math.max(0, Math.min(stops.length - 1, to))].at);
});
let tlDrag = false;
const fromPointer = (e) => { const box = $('tl-plot').getBoundingClientRect(), r = $('tl-range'); goTo(nearest(+r.min + ((e.clientX - box.left) / box.width) * (r.max - r.min))); };
$('tl-chart').addEventListener('pointerdown', (e) => { if (e.target.closest('.pc-plot')) { tlDrag = true; fromPointer(e); } });
window.addEventListener('pointermove', (e) => { if (tlDrag) fromPointer(e); });
['pointerup', 'pointercancel'].forEach((name) => window.addEventListener(name, () => { tlDrag = false; }));
