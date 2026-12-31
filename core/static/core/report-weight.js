// 近況の登録画面(1頭ずつ・まとめて): 本文に馬体重の書き方があれば、馬体重の欄に入れる(判定はサーバーの horses/weights.py の1か所)。
// まとめて登録では、貼る欄の間違いや在厩場所の違い(horses/batch.py の notes)も出す。
// 手で入れた後は上書きしない。hx-boost で画面が入れ替わっても効くよう、document で受ける。1頭ぶんの欄は [data-report]。
(function () {
  const timers = new WeakMap();
  document.addEventListener('input', (e) => {
    const box = e.target.closest && e.target.closest('[data-report]');
    if (!box) return;
    if (e.target.matches('input[name$="weight_kg"]')) { e.target.dataset.touched = '1'; return; }
    if (!e.target.matches('textarea[name$="body"]')) return;
    clearTimeout(timers.get(box));
    timers.set(box, setTimeout(() => guess(box, e.target), 400));
  });

  async function guess(box, body) {
    const form = body.form;
    const field = box.querySelector('input[name$="weight_kg"]');
    const hint = box.querySelector('.weight-hint');
    if (!form || !field) return;
    const asked = body.value;
    const data = new FormData();
    data.append('body', asked);
    if (box.dataset.horse) {
      data.append('horse', box.dataset.horse);
      data.append('location', box.querySelector('input[name$="location"]').value);
    }
    data.append('csrfmiddlewaretoken', form.querySelector('[name=csrfmiddlewaretoken]').value);
    let res;
    try {
      res = await (await fetch(form.dataset.weightGuess, { method: 'POST', body: data })).json();
    } catch (err) {
      return;                       // 拾えなくても、手で入れられる
    }
    if (body.value !== asked) return;         // 待つ間に本文が変わった(次の答えを使う)
    if (hint) hint.textContent = res.candidates.length > 1 ? `本文に ${res.candidates.join('kg・')}kg があります。正しい方を入れてください。` : '';
    const list = box.querySelector('.batch-notes');
    if (list) list.replaceChildren(...res.notes.map(note));
    if (field.dataset.touched || (field.value && !field.dataset.auto)) return;
    field.value = res.kg || '';
    field.dataset.auto = res.kg ? '1' : '';
  }

  function note(n) {
    const li = document.createElement('li');
    li.textContent = n.text;
    if (n.place) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'secondary outline';
      button.dataset.place = n.place;
      button.textContent = 'この場所にする';
      li.append(' ', button);
    }
    return li;
  }
})();
