// 近況のまとめて登録: 貼った頭数を出し、貼った本文が残っているのに別の画面へ移ろうとした時に確かめる。
// hx-boost で画面が入れ替わっても効くよう、document で受ける。
(function () {
  const filled = (form) => [...form.querySelectorAll('textarea[name$="-body"]')].filter((t) => t.value.trim()).length;
  const current = () => document.querySelector('form[data-batch]');
  let leaving = false;

  document.addEventListener('input', (e) => {
    const form = e.target.closest && e.target.closest('form[data-batch]');
    if (!form) return;
    leaving = false;
    const n = filled(form);
    form.querySelector('#batch-count').textContent = n ? `${n}頭分の本文があります` : '';
  });
  document.addEventListener('submit', (e) => { if (e.target.matches('form[data-batch]')) leaving = true; });
  // hx-boost のリンクでは beforeunload が起きないので、押した時に確かめる
  document.addEventListener('click', (e) => {
    const link = e.target.closest('a[href]');
    const form = current();
    if (!link || link.target === '_blank' || e.ctrlKey || e.metaKey || e.shiftKey || !form || !filled(form)) return;
    if (window.confirm('貼り付けた本文は、まだ保存していません。移動しますか?')) { leaving = true; return; }
    e.preventDefault();
    e.stopImmediatePropagation();
  }, true);
  window.addEventListener('beforeunload', (e) => {
    const form = current();
    if (form && filled(form) && !leaving) e.preventDefault();
  });
  // 「この場所にする」
  document.addEventListener('click', (e) => {
    const button = e.target.closest('button[data-place]');
    if (!button) return;
    button.closest('[data-report]').querySelector('input[name$="location"]').value = button.dataset.place;
    button.closest('li').remove();
  });
})();
