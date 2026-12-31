// どの画面でも使う小さな動き。CSP で HTML の中のスクリプト(onsubmit= など)は動かないので、属性で書いてここで受ける。
//   form[data-confirm="文"]  送る前に確かめる        form[data-busy]  送ったらボタンを押せなくする(値があれば、ボタンの文字を変える)
//   select[data-autosubmit]  選んだらすぐ送る        a[data-back]     前の画面に戻る
(function () {
  const sw = document.currentScript.dataset.sw;
  if (sw && 'serviceWorker' in navigator) navigator.serviceWorker.register(sw).catch(() => {});
  // 前の版の htmx が残した画面の控え(近況やお金の画面の中身)を消す。今は残さない(base.html の htmx-config)
  try { localStorage.removeItem('htmx-history-cache'); } catch (e) { /* 使えない設定なら、残ってもいない */ }

  // 「戻る」で読み直した時に、前に見ていた位置へ戻す。覚えるのは画面のパスと位置の数字だけ(このタブを閉じると消える)。
  // 「戻る」を押した時は、知らせ(popstate)が来る前に URL も位置も変わっているので、今の画面のパスと最後の位置を自分で持っておく
  const KEY = 'scroll-positions', BACK = 'scroll-back';
  const here = () => location.pathname + location.search;
  let page = here(), lastY = window.scrollY, leaving = false;
  const positions = () => JSON.parse(sessionStorage.getItem(KEY) || '{}');
  const remember = () => {
    if (!leaving) sessionStorage.setItem(KEY, JSON.stringify({ ...positions(), [page]: Math.round(lastY) }));
  };
  try {
    window.addEventListener('scroll', () => { lastY = window.scrollY; }, { passive: true });
    document.addEventListener('htmx:beforeHistorySave', remember);
    document.addEventListener('htmx:pushedIntoHistory', () => { page = here(); });
    window.addEventListener('popstate', (e) => {
      if (!e.state?.htmx) return;                       // htmx が読み直す時だけ(同じ画面の中の移動では何もしない)
      remember();
      leaving = true;
      sessionStorage.setItem(BACK, here());
      window.history.scrollRestoration = 'manual';     // 読み直しの時に、離れた画面の位置をブラウザが当てはめないように
    }, true);
    if (sessionStorage.getItem(BACK) === here()) {
      const y = positions()[here()] || 0;
      const restore = () => window.scrollTo({ top: y, behavior: 'instant' });
      restore();
      window.addEventListener('load', () => {      // 画像などで高さが変わったあとに、もう一度
        restore();
        setTimeout(() => { window.history.scrollRestoration = 'auto'; }, 300);      // すぐ戻すと、ブラウザが上書きする
      }, { once: true });
    } else {
      window.history.scrollRestoration = 'auto';
    }
    sessionStorage.removeItem(BACK);
  } catch (e) { /* 使えない設定なら、先頭から */ }

  // htmx より先に見る(キャプチャ)。やめた時は、送信がほかの処理にも届かないようにする
  document.addEventListener('submit', (e) => {
    const form = e.target;
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
      e.preventDefault();
      e.stopImmediatePropagation();
      return;
    }
    if (form.dataset.busy === undefined) return;
    const button = form.querySelector('button');
    button.disabled = true;
    if (form.dataset.busy) button.textContent = form.dataset.busy;
  }, true);
  document.addEventListener('change', (e) => { if (e.target.matches('select[data-autosubmit]')) e.target.form.submit(); });
  document.addEventListener('click', (e) => {
    if (!e.target.closest('a[data-back]')) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    window.history.back();
  }, true);
})();
