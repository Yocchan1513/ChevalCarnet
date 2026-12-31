// 馬体重と調教時計のグラフ(馬の詳細「推移」タブと「馬体重の比べ」)。Chart.js はグラフのある画面でだけ読み込む(自前で配信)。
// hx-boost で画面が入れ替わっても「戻る」のあとでも描けるよう、画面が変わるたびに確かめる。
(function () {
  const STYLES = { report: { shape: 'circle', color: '#8fbaf2', label: '近況' },
                   race: { shape: 'triangle', color: '#d8ba80', label: 'レース' },
                   manual: { shape: 'rect', color: '#94cba6', label: '手入力' } };
  const DASHES = [[], [6, 4], [2, 3]];      // 9頭目からは色を繰り返し、線の形で見分ける

  const css = (name, fallback) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
  const day = (ms) => new Date(ms).toLocaleDateString('ja-JP', { year: 'numeric', month: '2-digit', day: '2-digit' });
  const ageText = (m) => `${Math.round(m)}か月`;

  // ステータスが変わった日の縦線
  const statusLines = {
    id: 'statusLines',
    afterDatasetsDraw(chart) {
      const lines = chart.$statuses || [];
      const { ctx, chartArea: area, scales: { x } } = chart;
      ctx.save();
      ctx.font = '11px sans-serif';
      ctx.textBaseline = 'top';
      const rows = [];          // 段ごとの、書いた文字の右端。重なる段を避け、どの段にも入らなければ文字は省く(全文は年表にある)
      lines.forEach((line) => {
        const px = x.getPixelForValue(line.x);
        if (px < area.left || px > area.right) return;
        ctx.strokeStyle = css('--pico-muted-color', '#888');
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(px, area.top);
        ctx.lineTo(px, area.bottom);
        ctx.stroke();
        ctx.setLineDash([]);
        const width = ctx.measureText(line.label).width;
        const left = px + 3 + width > area.right ? px - 3 - width : px + 3;
        let row = rows.findIndex((end) => end + 4 <= left);
        if (row < 0 && rows.length < 3) row = rows.length;
        if (row < 0) return;
        rows[row] = left + width;
        ctx.fillStyle = css('--pico-color', '#ccc');
        ctx.fillText(line.label, left, area.top + 2 + row * 13);
      });
      ctx.restore();
    },
  };

  // 4頭までは、線の端に馬名を直接書く
  const endLabels = {
    id: 'endLabels',
    afterDatasetsDraw(chart) {
      const visible = chart.data.datasets.map((d, i) => i).filter((i) => chart.isDatasetVisible(i));
      if (visible.length > 4) return;
      const { ctx, chartArea: area } = chart;
      ctx.save();
      ctx.font = '12px sans-serif';
      ctx.fillStyle = css('--pico-color', '#ccc');
      ctx.textBaseline = 'bottom';
      visible.forEach((i) => {
        const last = chart.getDatasetMeta(i).data.at(-1);
        if (!last) return;
        const label = chart.data.datasets[i].label;
        const width = ctx.measureText(label).width;
        ctx.fillText(label, Math.min(last.x - width / 2, area.right - width), last.y - 8);
      });
      ctx.restore();
    },
  };

  const baseOptions = (xTick, min, max) => ({
    responsive: true, maintainAspectRatio: false,
    scales: {
      x: { type: 'linear', min, max, ticks: { color: css('--pico-color', '#888'), maxTicksLimit: 6, callback: xTick }, grid: { color: css('--pico-muted-border-color', '#8884') } },
      y: { ticks: { color: css('--pico-color', '#888'), callback: (v) => v + 'kg' }, grid: { color: css('--pico-muted-border-color', '#8884') }, grace: '10%' },
    },
  });
  const pad = (values) => {
    const low = Math.min(...values), high = Math.max(...values), room = (high - low) * 0.05 || 1;
    return [low - room, high + room];
  };

  function renderTrend(canvas) {
    const data = JSON.parse(document.getElementById('trend-data').textContent);
    const axis = document.querySelector('input[name="trend-axis"]:checked')?.value === 'age' ? 'age' : 't';
    const smoothOn = document.getElementById('trend-smooth')?.checked;
    const warn = css('--warn', '#ffb4a8');
    const text = css('--pico-color', '#888');
    const points = data.points;
    const colorOf = (p) => (p.flags.length ? warn : STYLES[p.source].color);
    const used = Object.keys(STYLES).filter((k) => points.some((p) => p.source === k));
    const statuses = data.statuses.filter((s) => s[axis] !== null).map((s) => ({ x: s[axis], label: s.label }));
    const [min, max] = pad([...points.map((p) => p[axis]), ...statuses.map((s) => s.x)]);
    const datasets = [{
      label: '馬体重', data: points.map((p) => ({ x: p[axis], y: p.kg, p })), borderColor: '#7f93b3', borderWidth: 2, tension: 0,
      pointStyle: points.map((p) => STYLES[p.source].shape), pointBackgroundColor: points.map(colorOf),
      pointBorderColor: points.map(colorOf), pointRadius: points.map((p) => (p.flags.length ? 8 : 6)), pointHoverRadius: 9, pointHitRadius: 12,
    }];
    if (smoothOn) {
      datasets.push({ label: 'ならした線', data: data.smooth.map((s) => ({ x: s[axis], y: s.kg, smooth: s })), borderColor: text, borderWidth: 2, borderDash: [6, 4],
                      pointRadius: 2, pointBackgroundColor: text, pointBorderColor: text, tension: 0 });
    }
    const legend = used.map((k) => ({ text: STYLES[k].label, pointStyle: STYLES[k].shape, fillStyle: STYLES[k].color, strokeStyle: STYLES[k].color, fontColor: text }));
    if (points.some((p) => p.flags.length)) legend.push({ text: '要確認', pointStyle: 'circle', fillStyle: warn, strokeStyle: warn, fontColor: text });
    if (smoothOn) legend.push({ text: 'ならした線', pointStyle: 'line', fillStyle: text, strokeStyle: text, fontColor: text });
    const options = baseOptions(axis === 'age' ? ageText : day, min, max);
    options.plugins = {
      legend: { labels: { color: text, usePointStyle: true, generateLabels: () => legend }, onClick: () => {} },
      tooltip: { callbacks: {
        title: (items) => { const r = items[0].raw.p || items[0].raw.smooth; return r.age === null ? day(r.t) : `${day(r.t)}(${ageText(r.age)})`; },
        label: (c) => (c.raw.p ? `${c.parsed.y}kg(${STYLES[c.raw.p.source].label}${c.raw.p.note ? ' ' + c.raw.p.note : ''})` : `ならした線 ${c.parsed.y}kg`),
        afterLabel: (c) => (c.raw.p ? [...c.raw.p.flags.map((f) => `要確認: ${f}`), ...(c.raw.p.rate ? [c.raw.p.rate] : [])] : []),
      } },
    };
    window.Chart.getChart(canvas)?.destroy();
    const chart = new window.Chart(canvas, { type: 'line', data: { datasets }, options, plugins: [statusLines] });
    chart.$statuses = statuses;
    chart.draw();
  }

  function renderCompare(canvas) {
    const series = JSON.parse(document.getElementById('compare-data').textContent);
    const smoothOn = document.getElementById('compare-smooth')?.checked;
    const text = css('--pico-color', '#888');
    const previous = window.Chart.getChart(canvas);
    const hidden = new Set(previous ? previous.data.datasets.filter((d, i) => !previous.isDatasetVisible(i)).map((d) => d.label) : []);
    const datasets = series.map((s) => {
      const color = css(`--series-${(s.slot % 8) + 1}`, '#888');
      const rows = smoothOn ? s.smooth.map((r) => ({ x: r.age, y: r.kg, smooth: r, name: s.name }))
                            : s.points.map((p) => ({ x: p.age, y: p.kg, p, name: s.name }));
      return { label: s.name, data: rows, borderColor: color, backgroundColor: color, borderWidth: 2, borderDash: DASHES[Math.floor(s.slot / 8) % DASHES.length], tension: 0,
               pointRadius: 4, pointHoverRadius: 7, pointHitRadius: 12, hidden: hidden.has(s.name),
               pointStyle: smoothOn ? 'circle' : s.points.map((p) => STYLES[p.source].shape) };
    });
    const [min, max] = pad(datasets.flatMap((d) => d.data.map((r) => r.x)));
    const options = baseOptions(ageText, min, max);
    options.plugins = {
      legend: { labels: { color: text, boxHeight: 2 } },
      tooltip: { callbacks: {
        title: (items) => { const r = items[0].raw.p || items[0].raw.smooth; return `${ageText(r.age)}(${day(r.t)})`; },
        label: (c) => (c.raw.p ? `${c.raw.name} ${c.parsed.y}kg(${STYLES[c.raw.p.source].label})` : `${c.raw.name} ならした線 ${c.parsed.y}kg`),
        afterLabel: (c) => (c.raw.p && c.raw.p.rate ? c.raw.p.rate : ''),
      } },
    };
    previous?.destroy();
    new window.Chart(canvas, { type: 'line', data: { datasets }, options, plugins: [endLabels] });
  }

  // 調教時計(推移タブ)。コースごとの線(全体時計はハロン数でも分ける)。既定は追い切りだけで、乗り込みは切り替えで足す。
  // 塗りの印は追い切り、白抜きは乗り込み。値は秒で、小さいほど速い
  function renderTraining(canvas) {
    const data = JSON.parse(document.getElementById('training-data').textContent);
    const metric = document.querySelector('input[name="training-metric"]:checked')?.value === 'total' ? 'total' : 'last1f';
    const light = document.getElementById('training-light')?.checked;
    const text = css('--pico-color', '#888');
    const points = data.points.filter((p) => light || p.workout);
    const groups = {};
    points.forEach((p) => {
      const key = metric === 'total' ? `${p.course} ${p.f}F` : p.course;
      (groups[key] = groups[key] || []).push(p);
    });
    const datasets = Object.entries(groups).map(([label, rows], i) => {
      const color = css(`--series-${(i % 8) + 1}`, '#888');
      return { label, data: rows.sort((a, b) => a.t - b.t).map((p) => ({ x: p.t, y: p[metric], p })), borderColor: color, borderWidth: 2, tension: 0,
               pointStyle: 'circle', pointRadius: 5, pointHoverRadius: 8, pointHitRadius: 12, pointBorderColor: color,
               pointBackgroundColor: rows.map((p) => (p.workout ? color : 'transparent')) };
    });
    const xs = points.map((p) => p.t);
    const [min, max] = xs.length ? pad(xs) : [0, 1];
    const options = baseOptions(day, min, max);
    options.scales.y.ticks.callback = (v) => `${Number(v).toFixed(1)}秒`;
    options.plugins = {
      legend: { labels: { color: text, usePointStyle: true } },
      tooltip: { callbacks: {
        title: (items) => day(items[0].raw.p.t),
        label: (c) => `${c.dataset.label} ${c.parsed.y.toFixed(1)}秒(${c.raw.p.workout ? '追い切り' : '乗り込み'})`,
        afterLabel: (c) => [c.raw.p.splits, [c.raw.p.rider, c.raw.p.strength].filter((x) => x).join(' '), c.raw.p.partner].filter((x) => x),
      } },
    };
    window.Chart.getChart(canvas)?.destroy();
    new window.Chart(canvas, { type: 'line', data: { datasets }, options });
  }

  function withChart(canvas, render) {
    if (window.Chart) { render(canvas); return; }
    if (!document.getElementById('chart-lib')) {
      const script = document.createElement('script');
      script.id = 'chart-lib';
      script.src = canvas.dataset.lib;
      script.onload = draw;
      document.head.appendChild(script);
    }
  }

  function draw() {
    const trend = document.getElementById('trend-chart');
    if (trend && !window.Chart?.getChart(trend)) withChart(trend, renderTrend);
    const compare = document.getElementById('compare-chart');
    if (compare && !window.Chart?.getChart(compare)) withChart(compare, renderCompare);
    const training = document.getElementById('training-chart');
    if (training && !window.Chart?.getChart(training)) withChart(training, renderTraining);
  }

  document.addEventListener('change', (e) => {
    if (e.target.name === 'trend-axis' || e.target.id === 'trend-smooth') withChart(document.getElementById('trend-chart'), renderTrend);
    if (e.target.id === 'compare-smooth') withChart(document.getElementById('compare-chart'), renderCompare);
    if (e.target.name === 'training-metric' || e.target.id === 'training-light') withChart(document.getElementById('training-chart'), renderTraining);
  });
  document.addEventListener('DOMContentLoaded', draw);
  document.addEventListener('htmx:afterSettle', draw);
  document.addEventListener('htmx:historyRestore', draw);
})();
