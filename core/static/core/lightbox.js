// 写真の拡大表示(ライトボックス)。<dialog id="lightbox">(base.html)を使う。
// 写真のリンクに data-lightbox="グループ名" を付けると、クリックでここに開く(JSが動かなければ、リンクどおり画像ファイルが開く)。
// 表示するのは data-full(表示用の大)、「元の画像を開く」は data-original。
// 前後に送る写真は、同じグループで data-lb-item の付いた要素。data-lb-item の無いリンクは data-index で何枚目かを指す。
// hx-boost で画面が入れ替わっても「戻る」のあとでも効くよう、document で受ける(イベント委譲)。
(function () {
  let items = [];
  let index = 0;
  let lastFocus = null;
  let touch = null;
  const dialog = () => document.getElementById('lightbox');

  function line(text) {
    const span = document.createElement('span');
    span.className = 'cap-line';
    span.textContent = text;
    return span;
  }

  function preload(i) {
    const item = items[(i + items.length) % items.length];
    if (item) new Image().src = item.dataset.full || item.href;
  }

  function show(i) {
    const d = dialog();
    index = (i + items.length) % items.length;      // 端まで行ったら反対側へ
    const item = items[index];
    const src = item.dataset.full || item.href;
    const img = d.querySelector('.lb-img');
    img.src = src;
    const caption = d.querySelector('.lb-caption');
    caption.replaceChildren();
    const first = (item.dataset.line1 || '').trim();
    if (first) caption.appendChild(line(first));     // 撮影日・場所・説明
    if (item.dataset.line2) caption.appendChild(line(item.dataset.line2));   // 出典
    img.alt = first || '写真';
    d.querySelector('.lb-original').href = item.dataset.original || src;   // 元の画像(長辺3200pxのJPEG)
    const many = items.length > 1;
    d.querySelector('.lb-count').textContent = many ? `${index + 1} / ${items.length}` : '';
    d.querySelectorAll('.lb-prev, .lb-next').forEach((b) => { b.hidden = !many; });
    if (many) { preload(index + 1); preload(index - 1); }   // 前後を先に読み込んでおく
  }

  function open(trigger) {
    const d = dialog();
    if (!d) return false;
    const group = trigger.dataset.lightbox;
    items = Array.from(document.querySelectorAll('[data-lb-item]')).filter((el) => el.dataset.lightbox === group);
    if (!items.length) items = [trigger];
    const start = trigger.hasAttribute('data-lb-item') ? items.indexOf(trigger) : Number(trigger.dataset.index || 0);
    lastFocus = document.activeElement;
    document.documentElement.classList.add('lb-open');   // 開いているあいだはページをスクロールさせない
    show(start < 0 ? 0 : start);
    d.showModal();
    d.querySelector('.lb-close').focus();
    return true;
  }

  function close() {
    const d = dialog();
    if (d && d.open) d.close();
  }

  // 閉じた時(×・Esc・背景・画面の移動)は、スクロールを戻し、開く前のリンクにフォーカスを返す
  document.addEventListener('close', (e) => {
    if (e.target.id !== 'lightbox') return;
    document.documentElement.classList.remove('lb-open');
    if (lastFocus && document.contains(lastFocus)) lastFocus.focus({ preventScroll: true });
    lastFocus = null;
  }, true);

  document.addEventListener('click', (e) => {
    const trigger = e.target.closest('a[data-lightbox]');
    if (trigger && !trigger.closest('#lightbox')) {
      // Ctrl/⌘/Shift/中クリックは、ブラウザの動き(新しいタブなど)のまま
      if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
      if (open(trigger)) e.preventDefault();
      return;
    }
    const d = dialog();
    if (!d || !d.open) return;
    const button = e.target.closest('[data-lb]');
    if (button) {
      const action = button.dataset.lb;
      if (action === 'close') close();
      else show(index + (action === 'next' ? 1 : -1));
    } else if (e.target === d || e.target.classList.contains('lb-stage')) {
      close();   // 写真の外(暗い背景)を押したら閉じる
    }
  });

  document.addEventListener('keydown', (e) => {
    const d = dialog();
    if (!d || !d.open || items.length < 2) return;
    if (e.key === 'ArrowRight') { e.preventDefault(); show(index + 1); }
    if (e.key === 'ArrowLeft') { e.preventDefault(); show(index - 1); }
  });

  // スマホ: 左右のスワイプで前後へ(縦の動きが大きい時は無視)
  document.addEventListener('touchstart', (e) => {
    const d = dialog();
    touch = d && d.open && e.touches.length === 1 ? { x: e.touches[0].clientX, y: e.touches[0].clientY } : null;
  }, { passive: true });
  document.addEventListener('touchend', (e) => {
    if (!touch || items.length < 2) return;
    const dx = e.changedTouches[0].clientX - touch.x;
    const dy = e.changedTouches[0].clientY - touch.y;
    touch = null;
    if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.5) show(index + (dx < 0 ? 1 : -1));
  }, { passive: true });

  // hx-boost で別の画面へ移る前に閉じる(開いたままの状態が「戻る」用の履歴に残らないように)
  document.addEventListener('htmx:beforeHistorySave', close);
})();
