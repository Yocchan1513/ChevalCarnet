// 請求書の明細の「行を追加」。ひな形(<template>)の __prefix__ を次の番号にして足す。hx-boost で画面が入れ替わっても効くよう、document で受ける。
document.addEventListener('click', (e) => {
  const button = e.target.closest('[data-add-line]');
  if (!button) return;
  const total = document.getElementById('id_lines-TOTAL_FORMS');
  const template = document.getElementById('line-row-template');
  const body = document.querySelector('table.lines tbody');
  if (!total || !template || !body) return;
  const box = document.createElement('tbody');
  box.innerHTML = template.innerHTML.replaceAll('__prefix__', total.value);
  const row = box.firstElementChild;
  body.appendChild(row);
  total.value = Number(total.value) + 1;
  row.querySelector('select')?.focus();
});
