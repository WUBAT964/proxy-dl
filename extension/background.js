/* proxy-dl browser extension - background service worker (MV3) */

// IDM-style features (auto-capture, media sniffing, extended context menu,
// queue) live in a separate file. importScripts must be the first statement.
try { importScripts('idm.js'); } catch (e) { console.warn('idm.js load failed', e); }

const DEFAULT_PORT = 8765;
const STATE_KEY = 'proxydl_state';

// ---- helpers ----
async function getSettings() {
  const s = await chrome.storage.sync.get({
    port: DEFAULT_PORT,
    downloadDir: '',
    workers: 6,
    autoStart: true,
    extract: false,
  });
  return s;
}

function apiBase(port) {
  return `http://127.0.0.1:${port}`;
}

// Get every cookie for the current tab's host from the browser's own cookie
// store. This happens INSIDE the browser, so app-bound encryption is a
// non-issue - the browser itself hands us the plaintext via the cookies API.
async function getCookieHeader(tabUrl) {
  // Query by URL, not domain: chrome.cookies.getAll({domain}) does an exact
  // domain match and misses cookies stored on parent domains (.baidu.com).
  // getAll({url}) returns every cookie the browser would send to that URL.
  const cookies = await chrome.cookies.getAll({ url: tabUrl });
  const seen = new Set();
  const pairs = [];
  for (const c of cookies) {
    if (seen.has(c.name)) continue;
    seen.add(c.name);
    pairs.push(`${c.name}=${c.value}`);
  }
  return pairs.join('; ');
}

// Ask the content script for candidate download links on the current page.
async function collectLinks(tabId) {
  try {
    const res = await chrome.scripting.executeScript({
      target: { tabId },
      func: () => {
        const out = [];
        // direct <a> download links
        document.querySelectorAll('a[href]').forEach(a => {
          const h = a.href;
          if (/^https?:/.test(h) && /\.(iso|zip|rar|7z|tar|gz|mp4|mkv|pdf|exe|msi|dmg|bin|img)(\?|$)/i.test(h)) {
            out.push({ url: h, name: a.download || decodeURIComponent(h.split('/').pop().split('?')[0]) });
          }
        });
        // JSON-LD / inline data with file-ish URLs
        const html = document.documentElement.outerHTML;
        const re = /https?:\/\/[^\s"'<>\\]+\.(?:iso|zip|rar|7z|mp4|mkv|pdf|exe|dmg|bin)(\?[^\s"'<>]*)?/gi;
        let m;
        while ((m = re.exec(html)) && out.length < 40) {
          const u = m[0].replace(/&amp;/g, '&');
          if (!out.some(x => x.url === u)) out.push({ url: u, name: decodeURIComponent(u.split('/').pop().split('?')[0]) });
        }
        const seen = new Set();
        return out.filter(x => { if (seen.has(x.url)) return false; seen.add(x.url); return true; });
      },
    });
    return (res && res[0] && res[0].result) || [];
  } catch (e) {
    console.warn('content collect failed', e);
    return [];
  }
}

async function checkService(port) {
  try {
    // AbortSignal.timeout isn't available in older Chromium - fall back.
    const opts = typeof AbortSignal !== 'undefined' && AbortSignal.timeout
      ? { signal: AbortSignal.timeout(2500) } : {};
    const r = await fetch(apiBase(port) + '/api/health', opts);
    return r.ok;
  } catch (e) {
    return false;
  }
}

// ---- context menu ----
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: 'pd-download-link',
    title: '用 proxy-dl 下载此链接',
    contexts: ['link'],
  });
  chrome.contextMenus.create({
    id: 'pd-scan-page',
    title: '用 proxy-dl 扫描本页下载链接',
    contexts: ['page', 'selection'],
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  const settings = await getSettings();
  const ok = await checkService(settings.port);
  if (!ok) {
    chrome.tabs.sendMessage(tab.id, { type: 'pd-toast', text: '本地 proxy-dl 服务未启动，请先运行 proxy-dl.exe' }).catch(() => {});
    return;
  }
  let items = [];
  if (info.menuItemId === 'pd-download-link' && info.linkUrl) {
    items = [{ url: info.linkUrl, name: decodeURIComponent(info.linkUrl.split('/').pop().split('?')[0]) || 'download' }];
  } else {
    items = await collectLinks(tab.id);
  }
  if (!items.length) {
    chrome.tabs.sendMessage(tab.id, { type: 'pd-toast', text: '页面上没找到可下载的直链' }).catch(() => {});
    return;
  }
  await startDownloads(items, tab.url, settings, tab.id);
});

// ---- start downloads via local proxy-dl service ----
function safeName(name) {
  // names come from page DOM - strip path components to prevent traversal
  return String(name || 'download')
    .replace(/\\/g, '/').split('/').pop().split(':').pop()
    .replace(/[<>|"?*\x00-\x1f]/g, '').trim().slice(0, 200) || 'download';
}

async function startDownloads(items, pageUrl, settings, tabId) {
  const cookie = await getCookieHeader(pageUrl);
  const headers = {};
  if (cookie) headers.Cookie = cookie;
  try {
    // Full page URL is the correct Referer for drive download endpoints.
    headers.Referer = pageUrl;
  } catch (e) {}

  for (const item of items) {
    const payload = {
      url: item.url,
      mode: 'download',
      output: settings.downloadDir ? settings.downloadDir + '/' + safeName(item.name) : safeName(item.name),
      workers: settings.workers,
      chunk: '8m',
      timeout: 60,
      retries: 5,
      resume: true,
      headers,
      extract: !!settings.extract,
    };
    try {
      await fetch(apiBase(settings.port) + '/api/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
    } catch (e) {
      console.warn('start failed', e);
    }
  }
  const targetTab = tabId || (await chrome.tabs.query({ active: true, currentWindow: true }))[0].id;
  chrome.tabs.sendMessage(targetTab,
    { type: 'pd-toast', text: `已提交 ${items.length} 个下载任务` }).catch(() => {});
}

// ---- messages from popup / content ----
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (msg.type === 'pd-settings') {
    getSettings().then(reply);
    return true;
  }
  if (msg.type === 'pd-check') {
    getSettings().then(s => checkService(s.port)).then(reply);
    return true;
  }
  if (msg.type === 'pd-scan') {
    (async () => {
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      const links = await collectLinks(tab.id);
      reply({ links, url: tab.url });
    })();
    return true;
  }
  if (msg.type === 'pd-download') {
    (async () => {
      const s = await getSettings();
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      await startDownloads(msg.items || [], tab.url, s, tab.id);
      reply({ ok: true, count: (msg.items || []).length });
    })();
    return true;
  }
  if (msg.type === 'pd-cookie') {
    (async () => {
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      reply({ cookie: await getCookieHeader(tab.url) });
    })();
    return true;
  }
});
