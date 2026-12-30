// ==UserScript==
// @name         TG 批量下载器（贴链接自动下载）
// @name:en      TG Batch Downloader (paste links)
// @namespace    https://github.com/neet-nestor/telegram-media-downloader
// @version      1.1
// @description  在 web.telegram.org 右上角加面板：粘贴多条 t.me 消息链接，自动逐条打开、等流加载完整、保存到下载目录。与 TMD 并存。
// @author       local
// @match        https://web.telegram.org/*
// @grant        none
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

  // ---------- 核心流程 ----------
  // WebK 加载锚点消息后，视口顶部的 bubble 即目标
  const targetBubble = (ts) => {
    const bubbles = [...document.querySelectorAll('.bubble')];
    let best = null, bestDiff = 1e18;
    for (const b of bubbles) {
      const t = parseInt(b.dataset.timestamp || '0');
      const diff = Math.abs(t - ts);
      if (diff < bestDiff) { bestDiff = diff; best = b; }
    }
    return bestDiff < 3600 ? best : null; // 1 小时容差
  };

  const waitViewerComplete = async (maxMs = 300000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < maxMs) {
      const v = document.querySelector('.media-viewer video, .media-viewer-whole video, .VideoPlayer video')
        || document.querySelector('video');
      if (v && v.duration > 0) {
        let b = 0;
        try { if (v.buffered.length) b = v.buffered.end(v.buffered.length - 1); } catch (e) {}
        if (b >= v.duration - 1) return { src: v.src || v.querySelector('source')?.src || '', dur: v.duration };
      }
      await sleep(2000);
    }
    return null;
  };

  // Telegram 媒体地址会 302 跳到 CDN；显式 follow，且不带 credentials，
  // 避免跨域跳转时 CDN 返回 ACAO:* 导致带凭据请求被浏览器拒绝。
  const saveBlob = async (url, name) => {
    const r = await fetch(url, { credentials: 'omit', redirect: 'follow' });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const ct = (r.headers.get('Content-Type') || '').toLowerCase();
    if (ct.includes('text/html')) throw new Error(`收到 HTML 页（HTTP ${r.status}），可能被代理/跳转拦截`);
    const buf = await r.arrayBuffer();
    if (!buf.byteLength) throw new Error('响应为空');
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([buf], { type: 'video/mp4' }));
    a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    return buf.byteLength;
  };

  const parseLinks = (text) => {
    const out = [];
    for (const line of text.split('\n')) {
      const m = line.match(/t\.me\/c\/(\d+)\/(\d+)/);
      if (m) out.push({ peer: '-100' + m[1], mid: m[2] });
    }
    return out;
  };

  const processNext = async () => {
    const q = ls.get(Q, []);
    if (!q.length) { ls.set(CUR, null); status('队列空'); return; }
    const item = q[0];
    const cur = ls.get(CUR, null);
    if (!cur || cur.mid !== item.mid) {
      ls.set(CUR, { ...item, phase: 'nav' });
      status(`导航到消息 ${item.mid}…（页面将刷新）`);
      location.href = `https://web.telegram.org/k/#${item.peer}/${item.mid}`;
      return; // 页面刷新，脚本重新注入后从 phase 继续
    }
    // 已在消息页（含刷新后重入）：打开媒体查看器并等流完整
    const tsMeta = cur.ts;
    const b = tsMeta ? targetBubble(tsMeta) : null;
    if (!b) {
      // 兜底：点开视口第一个带媒体的 bubble
      const media = document.querySelector('.bubble .attachment, .bubble .media-video, .bubble .album-item');
      if (!media) { status('未找到媒体，3s 后重试'); await sleep(3000); return processNext(); }
      media.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    } else {
      const media = b.querySelector('.attachment, .media-container, .album-item, .media-video, .album-item-media');
      (media || b).dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    }
    ls.set(CUR, { ...item, phase: 'stream' });
    status(`消息 ${item.mid} 流加载中…（最多 5 分钟）`);
    const res = await waitViewerComplete();
    if (!res) {
      status('流超时，跳过该条');
    } else {
      status(`流完整 ${res.dur.toFixed(0)}s，保存中…`);
      try {
        const bytes = await saveBlob(res.src, `tgbatch_${item.mid}.mp4`);
        status(`✅ ${item.mid}: ${(bytes / 1048576).toFixed(1)} MB 已保存`);
        const d = ls.get(DONE, []); d.push(item.mid); ls.set(DONE, d); refreshDone();
      } catch (err) {
        status(`❌ ${item.mid}: 保存失败（${err && err.message || err}）`);
      }
    }
    // 下一条
    const rest = q.slice(1); ls.set(Q, rest); ls.set(CUR, null);
    if (rest.length) { status('3s 后处理下一条…（页面刷新）'); await sleep(3000); location.reload(); }
    else { status('🎉 队列全部完成'); ls.set(CUR, null); }
  };

  document.getElementById('tgba_start').onclick = () => {
    const links = parseLinks(document.getElementById('tgba_links').value);
    if (!links.length) { status('没有可解析的链接'); return; }
    ls.set(Q, links); ls.set(CUR, null);
    status(`队列 ${links.length} 条，开始…（页面将刷新）`);
    setTimeout(() => processNext(), 500);
  };
  document.getElementById('tgba_stop').onclick = () => {
    ls.set(Q, []); ls.set(CUR, null); status('已清空队列');
  };

  // 页面加载后自动续跑
  const cur = ls.get(CUR, null);
  const q = ls.get(Q, []);
  if (q.length) {
    // 已在消息页：读视口顶部 bubble 的 timestamp 写回 cur.ts，再走流程
    setTimeout(async () => {
      if (cur && cur.mid === q[0].mid) {
        const bubbles = [...document.querySelectorAll('.bubble')];
        let ts = null;
        for (const b of bubbles) {
          const r = b.getBoundingClientRect();
          if (r.top > 40 && r.top < 300) { ts = parseInt(b.dataset.timestamp || '0'); break; }
        }
        if (ts) { const c = ls.get(CUR, {}); c.ts = ts; ls.set(CUR, c); }
      }
      status('自动续跑…');
      processNext();
    }, 3000);
  }
})();
