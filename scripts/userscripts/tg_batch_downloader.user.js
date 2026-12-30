// ==UserScript==
// @name         TG 批量下载器（贴链接自动下载）
// @name:en      TG Batch Downloader (paste links)
// @namespace    https://github.com/neet-nestor/telegram-media-downloader
// @version      1.6
// @description  在 web.telegram.org 右上角加面板：粘贴多条 t.me 消息链接，自动逐条打开并下载视频/图片。基于 Web A（/a/），与 TMD 并存。
// @author       local
// @match        https://web.telegram.org/*
// @grant        unsafeWindow
// @run-at       document-idle
// ==/UserScript==
(function () {
  'use strict';
  if (window.__tgBatch) return;
  window.__tgBatch = true;

  const Q = 'tgbatch_queue';     // [{peer, mid}]
  const CUR = 'tgbatch_cur';     // 当前处理的 {peer, mid, phase}
  const DONE = 'tgbatch_done';   // 完成列表
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const ls = {
    get: (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch (e) { return d; } },
    set: (k, v) => localStorage.setItem(k, JSON.stringify(v)),
  };

  // ---------- UI ----------
  const panel = document.createElement('div');
  panel.style.cssText = 'position:fixed;z-index:2147483646;right:16px;top:120px;width:300px;'
    + 'background:#1f2c38;color:#e9eef4;border-radius:10px;padding:10px;font-size:12px;'
    + 'box-shadow:0 4px 16px rgba(0,0,0,.4);display:none';
  panel.innerHTML = `
    <div style="font-weight:700;margin-bottom:6px">📦 批量下载器</div>
    <textarea id="tgba_links" rows="4" style="width:100%;box-sizing:border-box;background:#15202b;color:#e9eef4;border:1px solid #3a4a5a;border-radius:6px;padding:6px;font-size:12px" placeholder="每行一条消息链接&#10;https://t.me/c/3996887967/13800"></textarea>
    <div style="display:flex;gap:6px;margin-top:6px">
      <button id="tgba_start" style="flex:1;background:#3390ec;color:#fff;border:none;border-radius:6px;padding:6px;cursor:pointer;font-weight:600">开始批量</button>
      <button id="tgba_stop" style="background:#e74c3c;color:#fff;border:none;border-radius:6px;padding:6px;cursor:pointer">停止</button>
    </div>
    <div id="tgba_status" style="margin-top:6px;max-height:120px;overflow:auto;line-height:1.5;white-space:pre-wrap"></div>
    <div style="margin-top:4px;color:#8aa">已完成: <span id="tgba_done">0</span> 个（刷新页面自动续跑）</div>`;
  document.body.appendChild(panel);

  const toggle = document.createElement('div');
  toggle.textContent = '📦';
  toggle.title = '批量下载器';
  toggle.style.cssText = 'position:fixed;z-index:2147483646;right:16px;top:76px;width:34px;height:34px;'
    + 'background:#242f3d;border-radius:50%;text-align:center;line-height:34px;cursor:pointer;'
    + 'font-size:16px;box-shadow:0 2px 8px rgba(0,0,0,.35)';
  toggle.onclick = () => panel.style.display = panel.style.display === 'none' ? 'block' : 'none';
  document.body.appendChild(toggle);

  const status = (s) => { document.getElementById('tgba_status').textContent = s; };
  const refreshDone = () => { document.getElementById('tgba_done').textContent = ls.get(DONE, []).length; };
  refreshDone();

  // ---------- 网络 ----------
  // Firefox 上 Tampermonkey 沙箱里的 fetch 不经过页面的 Service Worker，
  // WebA 的 /a/progressive/... 依赖页面 SW 才有响应，直连服务器会 302。
  // 沙箱对象直接传给 unsafeWindow.fetch 会触发跨 compartment 权限错误，
  // 需要 cloneInto 克隆到页面 realm。
  const pageFetch = (url, init) => {
    try {
      const w = typeof unsafeWindow === 'undefined' ? window : unsafeWindow;
      if (w && typeof w.fetch === 'function') {
        if (typeof cloneInto === 'function') {
          const cloned = cloneInto({ headers: init.headers, redirect: init.redirect, credentials: init.credentials }, w);
          return w.fetch(cloneInto(url, w), cloned);
        }
        return w.fetch(url, init);
      }
    } catch {}
    return fetch(url, init);
  };

  // WebA 的 progressive 地址由页面 Service Worker 按 Range 分块提供，
  // 不带 Range 会直接 NetworkError，必须分块循环拉取。
  const saveBlob = async (url, name, mime) => {
    const CHUNK = 4 * 1024 * 1024;
    const parts = [];
    let offset = 0;
    let total = null;
    for (;;) {
      const r = await pageFetch(url, {
        headers: { Range: `bytes=${offset}-${offset + CHUNK - 1}` },
        redirect: 'follow',
      });
      if (r.status !== 200 && r.status !== 206) throw new Error(`HTTP ${r.status}`);
      const ct = (r.headers.get('Content-Type') || '').toLowerCase();
      if (ct.includes('text/html')) throw new Error(`收到 HTML 页（HTTP ${r.status}），可能被代理/跳转拦截`);
      const buf = await r.arrayBuffer();
      if (!buf.byteLength) throw new Error('响应为空');
      parts.push(new Uint8Array(buf));
      offset += buf.byteLength;
      const cr = r.headers.get('Content-Range');
      if (cr) {
        const m = /\/(\d+)$/.exec(cr);
        if (m) total = Number(m[1]);
      }
      if (r.status === 200) break;                    // 服务器不支持 Range，一次给全
      if (total !== null && offset >= total) break;   // 分块取完
      if (total === null && buf.byteLength < CHUNK) break; // 无总大小时短响应视为结束
    }
    const size = parts.reduce((s, p) => s + p.byteLength, 0);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob(parts, { type: mime }));
    a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    return size;
  };

  // ---------- 核心流程（WebA）----------
  const parseLinks = (text) => {
    const out = [];
    for (const line of text.split('\n')) {
      const m = line.match(/t\.me\/c\/(\d+)\/(\d+)/);
      if (m) out.push({ peer: '-100' + m[1], mid: m[2] });
    }
    return out;
  };

  const findMessage = (mid) => document.querySelector(`.Message[data-message-id="${mid}"]`);

  const clickMedia = async (msg) => {
    msg.scrollIntoView({ block: 'center' });
    // 图片懒加载：等待 img.full-media 出现（canvas 缩略图点击无效）
    const t0 = Date.now();
    while (!msg.querySelector('video, img.full-media') && Date.now() - t0 < 15000) {
      await sleep(500);
    }
    const video = msg.querySelector('video');
    if (video) { video.click(); return true; }
    const img = msg.querySelector('img.full-media');
    if (img) { img.click(); return true; }
    const inner = msg.querySelector('.media-inner');
    if (inner) { inner.click(); return true; }
    return false;
  };

  const waitViewer = async (maxMs = 60000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < maxMs) {
      const slide = document.querySelector('#MediaViewer .MediaViewerSlide--active');
      if (slide) {
        const v = slide.querySelector('.VideoPlayer video, video');
        if (v && v.duration > 0 && (v.src || v.currentSrc)) {
          return { kind: 'video', src: v.src || v.currentSrc, dur: v.duration };
        }
        const img = slide.querySelector('.MediaViewerContent > div > img, img');
        if (img && img.src) return { kind: 'image', src: img.src };
      }
      await sleep(1000);
    }
    return null;
  };

  const closeViewer = () => {
    // 只在查看器打开时关闭；Escape 会把整个聊天关掉，不能盲发
    if (!document.querySelector('#MediaViewer')) return;
    document.dispatchEvent(new KeyboardEvent('keydown', {
      key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true,
    }));
  };

  let busy = false;

  // WebA 只在初始加载时读取 hash（不支持 #peer/mid），用时间戳查询串强制整页刷新
  const navigateTo = (item) => {
    const target = `https://web.telegram.org/a/?_=${Date.now()}#${item.peer}`;
    if (location.href === target) location.reload();
    else location.href = target;
  };

  // 目标消息不在 DOM 时，向上滚动加载更早历史
  const scrollToLoad = async (mid, maxAttempts = 40) => {
    let lastHeight = -1;
    for (let i = 0; i < maxAttempts; i++) {
      if (findMessage(mid)) return true;
      const any = document.querySelector('.Message');
      let sc = document.querySelector('.MessageList');
      if (!sc && any) {
        sc = any.parentElement;
        while (sc && sc !== document.body) {
          const st = getComputedStyle(sc);
          if ((st.overflowY === 'auto' || st.overflowY === 'scroll') && sc.scrollHeight > sc.clientHeight + 10) break;
          sc = sc.parentElement;
        }
      }
      if (!sc || sc === document.body) return !!findMessage(mid);
      sc.scrollTop = 0;
      await sleep(1500);
      if (findMessage(mid)) return true;
      // 历史加载完毕（高度不再增长）则停止
      if (sc.scrollHeight === lastHeight) {
        await sleep(1500);
        if (sc.scrollHeight === lastHeight) break;
      }
      lastHeight = sc.scrollHeight;
    }
    return !!findMessage(mid);
  };

  const finishItem = (note) => {
    const q = ls.get(Q, []);
    const rest = q.slice(1);
    ls.set(Q, rest); ls.set(CUR, null);
    if (note) status(note);
    return rest.length > 0;
  };

  const runItem = async (item) => {
    const cur = ls.get(CUR, null);
    const inDom = !!findMessage(item.mid);
    if (!cur || cur.mid !== item.mid) {
      if (!inDom) {
        ls.set(CUR, { ...item, phase: 'nav' });
        status(`打开消息 ${item.mid}…（页面将刷新）`);
        navigateTo(item);
        return false; // 整页刷新后自动续跑
      }
      ls.set(CUR, { ...item, phase: 'viewer' });
    }
    // 刚整页刷新时消息列表需要时间加载
    const t0 = Date.now();
    while (!document.querySelector('.Message') && Date.now() - t0 < 30000) await sleep(1000);
    let msg = findMessage(item.mid);
    if (!msg) {
      status(`消息 ${item.mid} 不在当前视图，滚动加载历史中…`);
      await scrollToLoad(item.mid);
      msg = findMessage(item.mid);
    }
    if (!msg) return finishItem(`❌ ${item.mid}: 未找到目标消息，跳过；`);
    if (!(await clickMedia(msg))) return finishItem(`❌ ${item.mid}: 消息内无媒体，跳过；`);
    ls.set(CUR, { ...item, phase: 'viewer' });
    status(`消息 ${item.mid} 查看器打开中…`);
    const res = await waitViewer();
    if (!res) { closeViewer(); return finishItem(`❌ ${item.mid}: 查看器未就绪，跳过；`); }
    const isVideo = res.kind === 'video';
    status(`消息 ${item.mid} 下载中（${isVideo ? Math.round(res.dur) + 's' : '图片'}）…`);
    try {
      const bytes = await saveBlob(res.src, `tgbatch_${item.mid}.${isVideo ? 'mp4' : 'jpg'}`,
        isVideo ? 'video/mp4' : 'image/jpeg');
      const d = ls.get(DONE, []); d.push(item.mid); ls.set(DONE, d); refreshDone();
      closeViewer();
      return finishItem(`✅ ${item.mid}: ${(bytes / 1048576).toFixed(1)} MB 已保存；`);
    } catch (err) {
      closeViewer();
      return finishItem(`❌ ${item.mid}: 保存失败（${err && err.message || err}）；`);
    }
  };

  const processNext = async () => {
    if (busy) return;
    busy = true;
    try {
      for (;;) {
        const q = ls.get(Q, []);
        if (!q.length) return;
        const cont = await runItem(q[0]);
        if (!cont) return;
        await sleep(1500);
      }
    } catch (e) {
      status('出错：' + (e && e.message || e));
    } finally {
      busy = false;
    }
  };

  document.getElementById('tgba_start').onclick = () => {
    const links = parseLinks(document.getElementById('tgba_links').value);
    if (!links.length) { status('没有可解析的链接'); return; }
    ls.set(Q, links); ls.set(CUR, null);
    status(`队列 ${links.length} 条，开始…`);
    setTimeout(() => processNext(), 500);
  };
  document.getElementById('tgba_stop').onclick = () => {
    ls.set(Q, []); ls.set(CUR, null); status('已清空队列');
  };

  // 页面加载后自动续跑
  if (ls.get(Q, []).length) {
    setTimeout(() => { status('自动续跑…'); processNext(); }, 3000);
  }
})();
