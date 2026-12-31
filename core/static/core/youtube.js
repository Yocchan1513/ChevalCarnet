// 近況の YouTube: サムネイル(.yt-play)を押した時だけ youtube-nocookie.com の埋め込みに差し替える。
// referrerpolicy が無いと(このサイトは Referrer-Policy: same-origin)リファラーが送られず、再生エラーになることがある。
document.addEventListener('click', (e) => {
  const button = e.target.closest('.yt-play[data-yt]');
  if (!button) return;
  const id = button.dataset.yt;
  if (!/^[A-Za-z0-9_-]{11}$/.test(id)) return;
  const frame = document.createElement('iframe');
  frame.src = `https://www.youtube-nocookie.com/embed/${id}?autoplay=1&playsinline=1&rel=0`;
  frame.title = 'YouTube の動画';
  frame.allow = 'autoplay; encrypted-media; picture-in-picture; fullscreen';
  frame.allowFullscreen = true;
  frame.referrerPolicy = 'strict-origin-when-cross-origin';
  frame.className = 'yt-frame';
  button.replaceWith(frame);
});
