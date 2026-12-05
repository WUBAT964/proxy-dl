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

  // ---- IDM panel ----
  $('tab-basic').onclick = () => {
    $('tab-basic').classList.add('active'); $('tab-idm').classList.remove('active');
    $('pane-basic').classList.add('active'); $('pane-idm').classList.remove('active');
  };
  $('tab-idm').onclick = () => {
    $('tab-idm').classList.add('active'); $('tab-basic').classList.remove('active');
    $('pane-idm').classList.add('active'); $('pane-basic').classList.remove('active');
  };

  let media = [];
  chrome.runtime.sendMessage({ type: 'pd-idm-settings' }, s => {
    if (!s) return;
    $('autoCapture').checked = !!s.autoCapture;
    $('sniffMedia').checked = s.sniffMedia !== false;
    $('slots').value = s.slots || 4;
    $('rate').value = s.rateLimit ? Math.round(s.rateLimit / 1048576) : 0;
  });

  $('saveIdm').onclick = () => {
    const values = {
      autoCapture: $('autoCapture').checked,
      sniffMedia: $('sniffMedia').checked,
      slots: Math.max(1, Math.min(16, +$('slots').value || 4)),
      rateLimit: Math.max(0, (+$('rate').value || 0)) * 1048576,
    };
    chrome.runtime.sendMessage({ type: 'pd-idm-set', values }, () => {
      $('idmStatus').textContent = '设置已保存';
    });
  };

  function renderMedia() {
    let h = '';
    media.forEach((m, i) => {
      const sz = m.size ? ' · ' + (m.size / 1048576).toFixed(1) + ' MB' : '';
      h += `<label class="item"><input type="checkbox" class="mpick" data-i="${i}" checked>`
        + `<span class="nm" title="${escapeHtml(m.url)}">${escapeHtml(m.name)}${sz}</span></label>`;
    });
    $('mediaList').innerHTML = h || '<div class="hint">未嗅探到媒体。播放页面视频后再点嗅探。</div>';
  }

  function loadMedia(onlyCurrent) {
    chrome.runtime.sendMessage({ type: 'pd-idm-media', onlyCurrentTab: onlyCurrent }, res => {
      media = (res && res.media) || [];
      renderMedia();
      $('idmStatus').textContent = `嗅探到 ${media.length} 个媒体`;
    });
  }
  $('sniffNow').onclick = () => loadMedia(true);
  $('dlAllMedia').onclick = () => {
    const picks = [...document.querySelectorAll('.mpick:checked')].map(c => media[+c.dataset.i]);
    if (!picks.length) { $('idmStatus').textContent = '请先勾选媒体'; return; }
    $('idmStatus').textContent = '提交中…';
    chrome.runtime.sendMessage({ type: 'pd-idm-batch', items: picks }, res => {
      $('idmStatus').textContent = res && res.count ? `已提交 ${res.count} 个任务` : '提交失败（服务未启动？）';
    });
  };
})();
