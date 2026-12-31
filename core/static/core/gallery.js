// 馬の詳細の写真切り替え。hx-boost で画面が入れ替わっても、「戻る」で戻っても効くよう、document で1回だけ受ける
(function () {
  const line = (text) => {
    const span = document.createElement('span');
    span.className = 'cap-line';
    span.textContent = text;
    return span;
  };
  document.addEventListener('click', (e) => {
    const a = e.target.closest('#gallery .thumb');
    if (!a) return;
    e.preventDefault();
    const main = document.getElementById('gallery-main');
    const link = document.getElementById('gallery-link');
    const caption = document.getElementById('gallery-caption');
    main.src = a.dataset.full;
    main.srcset = a.dataset.srcset || '';         // 小・大のどちらを使うかは、ブラウザが画面に合わせて選ぶ
    if (a.dataset.width) { main.width = a.dataset.width; main.height = a.dataset.height; }
    link.href = a.dataset.full;
    link.dataset.index = a.dataset.index;          // メイン写真を押した時に、ライトボックスがこの写真から開く
    caption.replaceChildren();
    const first = (a.dataset.line1 || '').trim();
    if (first) caption.appendChild(line(first));   // 「撮影日 場所 説明」(何も無ければ出さない)
    caption.appendChild(line(a.dataset.line2));    // 「出典」は別の行
    document.querySelectorAll('#gallery .thumb').forEach((x) => x.removeAttribute('aria-current'));
    a.setAttribute('aria-current', 'true');
  });
})();
