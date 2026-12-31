// data-copy-target のボタンで、その欄の文字をクリップボードへ。hx-boost で画面が入れ替わっても効くよう、document で受ける。
document.addEventListener('click', async (e) => {
  const button = e.target.closest('[data-copy-target]');
  if (!button) return;
  const field = document.getElementById(button.dataset.copyTarget);
  const status = document.getElementById(button.dataset.copyStatus);
  if (!field) return;
  let done = false;
  try {
    await navigator.clipboard.writeText(field.value);
    done = true;
  } catch (err) {                    // https でない時など
    field.focus();
    field.select();
    done = document.execCommand('copy');
  }
  if (status) status.textContent = done ? 'コピーしました' : 'コピーできませんでした。欄を選択してコピーしてください';
});
