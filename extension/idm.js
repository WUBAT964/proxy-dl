/* proxy-dl IDM-style features - loaded by background.js
 * 1. Auto-capture browser downloads -> hand to local segmented engine
 * 2. Video/audio stream sniffing via webRequest response headers
 * 3. Right-click download (link / image / video / selection)
 * 4. Queue: batch submit + per-task speed/slot settings via /api/config
 *
 * All download data still flows through the local proxy-dl service; the
 * browser extension only forwards URLs + cookies. It never reads file bytes.
 */

const IDM_DEFAULTS = {
  autoCapture: false,      // opt-in: take over normal browser downloads
  minCaptureBytes: 4 * 1024 * 1024,  // only take over files >= 4 MB
  sniffMedia: true,
  rateLimit: 0,            // bytes/s, 0 = unlimited
  slots: 4,
};

function idmSettings() {
  return chrome.storage.sync.get(IDM_DEFAULTS);
}

async function idmApiBase() {
  const s = await getSettings();
  return apiBase(s.port);
}

function isLocalDownload(url) {
  // Never capture our own engine's traffic or local pages.
  return /^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?\//.test(url || '');
}

// --- 1. AUTO CAPTURE ------------------------------------------------------
// chrome.downloads.onCreated fires for every browser download. If enabled and
// the file is large enough, cancel the native download and re-submit it to
// proxy-dl with full segmented acceleration + resume.
chrome.downloads.onCreated.addListener(async (item) => {
  const s = await idmSettings();
  if (!s.autoCapture || !item.url || isLocalDownload(item.url)) return;
  if (!/^https?:/.test(item.url)) return;  // skip blob:, data:, extension:
  // Wait briefly for the final filename / size to be known.
  setTimeout(async () => {
    try {
      const d = await new Promise((resolve) =>
        chrome.downloads.search({ id: item.id }, (r) => resolve(r && r[0])));
      if (!d) return;
      if (d.totalBytes && d.totalBytes < s.minCaptureBytes) {
        // Small file: let the browser handle it natively.
        return;
      }
      const base = await idmApiBase();
      const ok = await fetch(base + '/api/health', { signal: AbortSignal.timeout?.(2500) }).then(r => r.ok).catch(() => false);
      if (!ok) return;  // service not running -> keep native download
      const name = safeName(d.filename?.split(/[\\/]/).pop() || 'download');
      // Cancel native download before handing off, to avoid duplicates.
      chrome.downloads.cancel(item.id);
      const payload = {
        url: d.url,
        mode: 'download',
        output: name,
        workers: s.workers || 0,
        resume: true,
        timeout: 60,
        retries: 5,
      };
      await fetch(base + '/api/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      chrome.notifications.create({
        type: 'basic',
        iconUrl: 'icon48.png',
        title: 'proxy-dl 已接管下载',
        message: name,
      });
    } catch (e) {
      console.warn('auto-capture failed', e);
    }
  }, 400);
});

// --- 2. VIDEO / AUDIO SNIFFING -------------------------------------------
// Observe response headers only (no body access) for media content types and
// Content-Disposition attachments. Store unique URLs for the popup.
const MEDIA_RE = /^(video|audio)\//i;
const sniffed = new Map();  // url -> {name, type, size, ts}

chrome.webRequest.onHeadersReceived.addListener(
  (details) => {
    if (details.tabId < 0) return;  // skip background requests
    let type = '';
    let disposition = '';
    let len = 0;
    for (const h of details.responseHeaders || []) {
      const n = h.name.toLowerCase();
      if (n === 'content-type') type = h.value || '';
      if (n === 'content-disposition') disposition = h.value || '';
      if (n === 'content-length') len = parseInt(h.value || '0', 10) || 0;
    }
    const isMedia = MEDIA_RE.test(type) || /\.(m3u8|mp4|mkv|webm|flv|ts|mp3|m4a)(\?|$)/i.test(details.url);
    const isAttachment = /attachment/i.test(disposition);
    if (!isMedia && !isAttachment) return;
    if (isLocalDownload(details.url)) return;
    if (!/^https?:/.test(details.url)) return;
    let name = '';
    const m = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(disposition);
    if (m) { try { name = decodeURIComponent(m[1]); } catch (e) { name = m[1]; } }
    if (!name) name = decodeURIComponent(details.url.split('/').pop().split('?')[0]) || 'media';
    sniffed.set(details.url, { name: safeName(name), type, size: len, ts: Date.now(), url: details.url, tabId: details.tabId });
    // Keep the list bounded.
    if (sniffed.size > 100) sniffed.delete(sniffed.keys().next().value);
  },
  { urls: ['<all_urls>'] },
  ['responseHeaders']
);

// --- 3. RIGHT-CLICK MENU (extended) ---------------------------------------
chrome.runtime.onInstalled.addListener(() => {
  // background.js creates pd-download-link and pd-scan-page. Here we only
  // add the new IDs; creating an existing ID twice throws, so guard with
  // try/catch (idempotent across extension reloads).
  const add = (id, title, contexts) => {
    try { chrome.contextMenus.create({ id, title, contexts }); } catch (e) { /* already exists */ }
  };
  add('pd-download-image', '用 proxy-dl 下载图片/媒体', ['image', 'video', 'audio']);
  add('pd-download-selection', '用 proxy-dl 下载选中的链接', ['selection']);
  add('pd-show-media', '用 proxy-dl 查看嗅探到的媒体', ['page']);
});

// --- 4. MESSAGE HANDLERS --------------------------------------------------
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (msg.type === 'pd-idm-settings') {
    idmSettings().then(reply);
    return true;
  }
  if (msg.type === 'pd-idm-set') {
    (async () => {
      await chrome.storage.sync.set(msg.values || {});
      // Push rate limit + slots to the local service.
      try {
        const base = await idmApiBase();
        const s = await idmSettings();
        await fetch(base + '/api/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            rate: parseInt(s.rateLimit || 0, 10),
            slots: parseInt(s.slots || 4, 10),
          }),
        });
      } catch (e) {}
      reply({ ok: true });
    })();
    return true;
  }
  if (msg.type === 'pd-idm-media') {
    // Return sniffed media, optionally filtered to the current tab.
    const tabId = msg.tabId || sender.tab?.id;
    let list = Array.from(sniffed.values());
    if (msg.onlyCurrentTab && tabId) list = list.filter(x => x.tabId === tabId);
    list.sort((a, b) => b.ts - a.ts);
    reply({ media: list.slice(0, 50) });
    return true;
  }
  if (msg.type === 'pd-idm-batch') {
    (async () => {
      const s = await idmSettings();
      const base = await idmApiBase();
      const items = (msg.items || []).map(x => ({ url: x.url, output: safeName(x.name || 'download') }));
      const cookie = await getCookieHeader(sender.tab?.url || '');
      const headers = {};
      if (cookie) headers.Cookie = cookie;
      const res = await fetch(base + '/api/queue/batch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ items, headers, mode: 'download', resume: true, timeout: 60, retries: 5 }),
      }).then(r => r.json()).catch(() => ({ count: 0 }));
      reply(res);
    })();
    return true;
  }
});

// Extend the existing context-menu handler for the new menu items.
// The original handler in background.js still handles pd-download-link and
// pd-scan-page; here we intercept the NEW ids and stop propagation.
chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (!['pd-download-image', 'pd-download-selection', 'pd-show-media'].includes(info.menuItemId)) return;
  if (info.menuItemId === 'pd-download-image') {
    const url = info.mediaType === 'video' ? info.videoUrl
              : info.mediaType === 'audio' ? info.audioUrl : info.srcUrl;
    if (url) await startDownloads([{ url, name: decodeURIComponent(url.split('/').pop().split('?')[0]) || 'media' }], tab.url, await getSettings(), tab.id);
  } else if (info.menuItemId === 'pd-download-selection') {
    const text = (info.selectionText || '').trim();
    const m = text.match(/https?:\/\/\S+/);
    if (m) await startDownloads([{ url: m[0], name: decodeURIComponent(m[0].split('/').pop().split('?')[0]) || 'download' }], tab.url, await getSettings(), tab.id);
    else chrome.tabs.sendMessage(tab.id, { type: 'pd-toast', text: '选中的文本里没有链接' }).catch(() => {});
  } else if (info.menuItemId === 'pd-show-media') {
    chrome.tabs.sendMessage(tab.id, { type: 'pd-toast', text: '请在 proxy-dl 面板查看嗅探到的媒体' }).catch(() => {});
  }
});
