(function () {
  const box = document.getElementById('push');
  if (!box) return;
  const status = document.getElementById('push-status');
  const enable = document.getElementById('push-enable');
  const disable = document.getElementById('push-disable');
  const csrf = box.dataset.csrf;

  const b64ToBytes = (s) => {
    const pad = '='.repeat((4 - (s.length % 4)) % 4);
    const raw = atob((s + pad).replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  };
  const post = (url, body) => fetch(url, {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
    body: JSON.stringify(body), credentials: 'same-origin',
  });

  if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) {
    status.textContent = 'このブラウザ(または開き方)は、Web Pushに対応していません。';
    enable.disabled = true;
    return;
  }

  async function refresh() {
    const reg = await navigator.serviceWorker.ready;
    const sub = await reg.pushManager.getSubscription();
    enable.hidden = !!sub;
    disable.hidden = !sub;
    status.textContent = sub ? 'この端末は登録済みです。' : (Notification.permission === 'denied' ? '通知がブロックされています。ブラウザの設定で許可してください。' : '');
  }

  enable.addEventListener('click', async () => {
    try {
      const perm = await Notification.requestPermission();
      if (perm !== 'granted') { status.textContent = '通知が許可されませんでした。'; return; }
      const reg = await navigator.serviceWorker.ready;
      const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(box.dataset.vapidKey) });
      const res = await post('/push/subscribe/', sub.toJSON());
      if (!res.ok) throw new Error('サーバーへの登録に失敗しました');
      location.reload();
    } catch (e) {
      status.textContent = '登録できませんでした: ' + e.message;
    }
  });

  disable.addEventListener('click', async () => {
    const reg = await navigator.serviceWorker.ready;
    const sub = await reg.pushManager.getSubscription();
    if (sub) { await post('/push/unsubscribe/', { endpoint: sub.endpoint }); await sub.unsubscribe(); }
    location.reload();
  });

  refresh();
})();
