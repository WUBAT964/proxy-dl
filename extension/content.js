/* proxy-dl extension - content script: toast notifications */
(function () {
  if (window.__pdToastReady) return;
  window.__pdToastReady = true;

  chrome.runtime.onMessage.addListener((msg, sender, reply) => {
    if (msg && msg.type === 'pd-toast') {
      showToast(msg.text);
      if (reply) reply({ ok: true });
    }
  });

  function showToast(text) {
    let el = document.getElementById('__pd_toast');
    if (!el) {
      el = document.createElement('div');
      el.id = '__pd_toast';
      el.style.cssText = [
        'position:fixed', 'right:20px', 'bottom:20px', 'z-index:2147483647',
        'background:#141b24', 'color:#e6edf3', 'border:1px solid #2a3644',
        'border-radius:10px', 'padding:12px 18px', 'font:13px/1.5 sans-serif',
        'box-shadow:0 8px 24px rgba(0,0,0,.35)', 'max-width:360px',
        'opacity:0', 'transition:opacity .2s'
      ].join(';');
      document.body.appendChild(el);
    }
    el.textContent = 'proxy-dl: ' + text;
    el.style.opacity = '1';
    clearTimeout(el.__pdTimer);
    el.__pdTimer = setTimeout(() => { el.style.opacity = '0'; }, 4000);
  }
})();
