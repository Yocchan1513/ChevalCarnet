(function () {
  const el = document.getElementById('chart-data');
  if (!el || !window.Chart) return;
  const d = JSON.parse(el.textContent);
  const css = getComputedStyle(document.documentElement);
  const text = css.getPropertyValue('--pico-color').trim() || '#888';
  const grid = css.getPropertyValue('--pico-muted-border-color').trim() || '#8884';
  const fmt = (v) => '¥' + Number(v).toLocaleString('ja-JP');
  new Chart(document.getElementById('chart'), {
    data: {
      labels: d.labels.map((m) => String(m).replace('-', '/')),
      datasets: [
        { type: 'bar', label: '出資金', data: d.invest, backgroundColor: '#5b9ee8', stack: 's', yAxisID: 'y' },
        { type: 'bar', label: '維持費等', data: d.maint, backgroundColor: '#a9b4c6', stack: 's', yAxisID: 'y' },
        { type: 'bar', label: '回収', data: d.prize, backgroundColor: '#d8ba80', stack: 'p', yAxisID: 'y' },
        { type: 'line', label: '累計回収率(出資金込み)', data: d.rate, borderColor: '#f08a84', backgroundColor: '#f08a84',
          yAxisID: 'y2', tension: 0.2, spanGaps: true },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { labels: { color: text } },
        tooltip: { callbacks: { label: (c) => c.dataset.yAxisID === 'y2' ? `${c.dataset.label}: ${c.parsed.y}%` : `${c.dataset.label}: ${fmt(c.parsed.y)}` } },
      },
      scales: {
        x: { ticks: { color: text }, grid: { color: grid }, stacked: true },
        y: { stacked: true, ticks: { color: text, callback: fmt }, grid: { color: grid } },
        y2: { position: 'right', ticks: { color: text, callback: (v) => v + '%' }, grid: { drawOnChartArea: false } },
      },
    },
  });
})();
