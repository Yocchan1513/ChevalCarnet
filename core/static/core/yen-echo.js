// 金額の入力欄(data-yen)の下に「¥12,345」の形で値を出す。hx-boost で画面が入れ替わっても効くよう、document で受ける。
(function () {
  function show(input) {
    let echo = input.nextElementSibling;
    if (!echo || !echo.classList.contains('yen-echo')) {
      echo = document.createElement('small');
      echo.className = 'yen-echo';
      input.after(echo);
    }
    const n = Number(input.value);
    echo.textContent = input.value === '' || !Number.isInteger(n) ? ''
      : (n < 0 ? '-¥' : '¥') + Math.abs(n).toLocaleString('en-US');
  }
  const showAll = () => document.querySelectorAll('input[data-yen]').forEach(show);
  document.addEventListener('input', (e) => { if (e.target.matches('input[data-yen]')) show(e.target); });
  document.addEventListener('DOMContentLoaded', showAll);
  document.addEventListener('htmx:afterSettle', showAll);
})();
