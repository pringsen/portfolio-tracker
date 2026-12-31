// Indicators for the Charts page. Each takes closing prices and returns one value per price, null where there are too few before it.
function movingAverage(v, n) {
  let sum = 0;
  return v.map((x, i) => { sum += x - (i >= n ? v[i - n] : 0); return i >= n - 1 ? sum / n : null; });
}

function exponentialAverage(v, n) {
  let sum = 0, last = null;
  return v.map((x, i) => {
    if (i < n) { sum += x; return i === n - 1 ? (last = sum / n) : null; }
    return (last += ((x - last) * 2) / (n + 1));
  });
}

// Relative strength index as Wilder defined it: 100 if prices only rose, 0 if they only fell
function strengthIndex(v, n = 14) {
  let up = 0, down = 0;
  return v.map((x, i) => {
    if (!i) return null;
    const change = x - v[i - 1], rise = Math.max(change, 0), fall = Math.max(-change, 0);
    if (i <= n) { up += rise / n; down += fall / n; if (i < n) return null; }
    else { up = (up * (n - 1) + rise) / n; down = (down * (n - 1) + fall) / n; }
    return down ? 100 - 100 / (1 + up / down) : up ? 100 : 50;
  });
}

// Average of 20 and two standard deviations above and below
function bollinger(v, n = 20) {
  const middle = movingAverage(v, n);
  const width = middle.map((m, i) => (m == null ? null : 2 * Math.sqrt(v.slice(i - n + 1, i + 1).reduce((s, x) => s + (x - m) ** 2, 0) / n)));
  return { upper: middle.map((m, i) => (m == null ? null : m + width[i])), middle, lower: middle.map((m, i) => (m == null ? null : m - width[i])) };
}

function macd(v) {
  const fast = exponentialAverage(v, 12), slow = exponentialAverage(v, 26), line = v.map((_, i) => (slow[i] == null ? null : fast[i] - slow[i]));
  const from = line.findIndex((x) => x != null);
  const signal = from < 0 ? line : [...Array(from).fill(null), ...exponentialAverage(line.slice(from), 9)];
  return { line, signal, difference: line.map((x, i) => (signal[i] == null ? null : x - signal[i])) };
}
