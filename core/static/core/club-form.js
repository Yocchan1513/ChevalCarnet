// クラブの登録: 引落月のずれと引落日を、例の日付で見せる。たたんだ中の入力の誤りは、開いて見せる。
(function () {
  function example() {
    const form = document.querySelector('form[data-club-form]');
    if (!form) return;
    const lag = Number(form.elements.debit_lag_months.value || NaN), day = Number(form.elements.debit_day.value || NaN);
    const out = form.querySelector('[data-debit-example]');
    if (!Number.isInteger(lag) || !Number.isInteger(day) || lag < 0 || lag > 24 || day < 1 || day > 31) { out.textContent = ''; return; }
    const index = 8 + lag, month = index % 12 + 1, years = Math.floor(index / 12);
    const last = new Date(2001, month, 0).getDate();
    out.textContent = `例: 9月分は、${['', '翌年', '翌々年'][years]}${month}月${Math.min(day, last)}日に引き落とし`;
  }
  document.addEventListener('input', (e) => { if (e.target.closest('form[data-club-form]')) example(); });
  document.addEventListener('DOMContentLoaded', example);
  document.addEventListener('htmx:afterSettle', example);
  // 閉じた details の中の誤りは、ブラウザが場所を示せず、保存ボタンが効かないように見える
  document.addEventListener('invalid', (e) => { const fold = e.target.closest('details.form-fold'); if (fold) fold.open = true; }, true);
})();
