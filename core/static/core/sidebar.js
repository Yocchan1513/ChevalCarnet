// PC の左サイドバーをアイコンだけの幅にたたむ。状態は localStorage(キー side-mini)。
// <html> の side-mini は base.html の先頭で付ける(読み込み時に幅が動いて見えないように)。
// hx-boost で <body> が入れ替わるたびに、ボタンの表示とツールチップを合わせ直す。
(function () {
  const root = document.documentElement;

  function sync() {
    const mini = root.classList.contains('side-mini');
    const button = document.querySelector('.side-toggle');
    if (!button) return;
    const label = mini ? 'メニューを広げる' : 'メニューをたたむ';
    button.setAttribute('aria-expanded', String(!mini));
    button.querySelector('span').textContent = label;
    // 広い時は文字が見えているので、ツールチップはたたんだ時だけ
    document.querySelectorAll('nav.tabs > a, .side-toggle, .tabs .logout').forEach((el) => {
      if (mini) el.title = el.textContent.trim();
      else el.removeAttribute('title');
    });
  }

  document.addEventListener('click', (e) => {
    if (!e.target.closest('.side-toggle')) return;
    const mini = root.classList.toggle('side-mini');
    try { localStorage.setItem('side-mini', mini ? '1' : '0'); } catch (err) { /* 保存できない設定でも、この画面では効く */ }
    sync();
  });
  document.addEventListener('htmx:afterSettle', sync);
  document.addEventListener('htmx:historyRestore', sync);
  sync();
})();
