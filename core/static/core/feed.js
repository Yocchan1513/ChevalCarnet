// 近況フィードの「すべて開く/閉じる」。hx-boost で画面が入れ替わっても効くよう、document で1回だけ受ける
(function () {
  document.addEventListener('click', (e) => {
    const btn = e.target.closest('#toggle-all');
    if (!btn) return;
    const cards = Array.from(document.querySelectorAll('details.feed-card'));
    const open = cards.some((d) => !d.open);   // 1つでも閉じていれば、すべて開く
    cards.forEach((d) => { d.open = open; });
    btn.textContent = open ? 'すべて閉じる' : 'すべて開く';
  });
})();
