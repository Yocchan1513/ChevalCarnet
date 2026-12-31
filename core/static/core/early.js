// 画面を描く前に動かすもの(base.html の先頭で、defer を付けずに読む)。
// サイドバーをたたんだ状態(sidebar.js)を先に付けて、幅が動いて見えないようにする
try { if (localStorage.getItem('side-mini') === '1') document.documentElement.classList.add('side-mini'); } catch (e) { /* 読めない設定なら、広いまま */ }
