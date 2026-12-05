/* proxy-dl extension - popup UI */
(function () {
  const $ = id => document.getElementById(id);
  let links = [];

  chrome.runtime.sendMessage({ type: 'pd-settings' }, s => {
    $('port').value = s.port || 8765;
    $('dir').value = s.downloadDir || '';
    $('extract').checked = !!s.extract;
    checkService();
  });

  function checkService() {
    chrome.runtime.sendMessage({ type: 'pd-check' }, ok => {
      $('dot').className = 'dot ' + (ok ? 'on' : 'off');
      $('svc').textContent = ok ? '服务已连接' : '服务未启动';
    });
  }

  $('port').addEventListener('change', () => {
    chrome.storage.sync.set({ port: +$('port').value || 8765 }, checkService);
  });
  $('dir').addEventListener('input', () => {
    chrome.storage.sync.set({ downloadDir: $('dir').value.trim() });
  });
  $('extract').addEventListener('change', () => {
    chrome.storage.sync.set({ extract: $('extract').checked });
  });

  $('scan').onclick = () => {
    $('status').textContent = '扫描中…';
    $('list').innerHTML = '';
    links = [];
    chrome.runtime.sendMessage({ type: 'pd-scan' }, res => {
      if (!res || !res.links || !res.links.length) {
        $('status').textContent = '未找到可下载的直链';
        $('download').disabled = true;
        return;
      }
      links = res.links;
      renderList();
      $('status').textContent = `找到 ${links.length} 个链接`;
      $('download').disabled = false;
    });
  };

  function renderList() {
    let h = '';
    links.forEach((l, i) => {
      h += `<label class="item"><input type="checkbox" class="pick" data-i="${i}" checked>`
        + `<span class="nm" title="${escapeHtml(l.url)}">${escapeHtml(l.name)}</span></label>`;
    });
    $('list').innerHTML = h;
  }

  function escapeHtml(s) {
    return String(s || '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  $('download').onclick = () => {
    const picks = [...document.querySelectorAll('.pick:checked')].map(c => links[+c.dataset.i]);
    if (!picks.length) return;
    $('download').disabled = true;
    $('status').textContent = '提交中…';
    chrome.runtime.sendMessage({ type: 'pd-download', items: picks }, res => {
      $('status').textContent = res && res.ok ? `已提交 ${res.count} 个下载任务` : '提交失败';
      $('download').disabled = false;
    });
  };
})();
