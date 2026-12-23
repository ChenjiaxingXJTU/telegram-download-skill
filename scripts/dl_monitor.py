# -*- coding: utf-8 -*-
"""带速度监控的单条消息下载：速度持续低于阈值则中止。
用法: python dl_monitor.py <t.me/c/链接> [阈值kbps] [持续秒数]
默认: 阈值 500kbps，持续 300 秒（5 分钟）低于则停止。
"""
import asyncio
import re
import sys
import time

from telethon import TelegramClient

from tg_utils import BASE, MEDIA_ROOT, load_config, proxy_arg

DEFAULT_MIN_KBPS = 500
DEFAULT_SLOW_SEC = 300


class SpeedAbort(Exception):
    pass


async def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    link = sys.argv[1].strip()
    min_kbps = float(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_MIN_KBPS
    slow_sec = float(sys.argv[3]) if len(sys.argv) > 3 else DEFAULT_SLOW_SEC
    min_Bps = min_kbps * 1000 / 8.0  # bytes/s

    m = re.search(r"t\.me/c/(\d+)/(\d+)", link)
    if not m:
        print("[abort] 无法解析链接，需要 t.me/c/<频道>/<消息> 格式")
        return 1
    marked = int("-100" + m.group(1))
    mid = int(m.group(2))

    cfg = load_config()
    print(f"[配置] 阈值 {min_kbps:g}kbps ({min_Bps:.0f} B/s)，"
          f"持续 {slow_sec:g}s 低于则停止", flush=True)

    async with TelegramClient(str(BASE / (cfg["session"] + ".session")),
                              int(cfg["api_id"]), cfg["api_hash"],
                              proxy=proxy_arg(cfg)) as c:
        src = await c.get_entity(marked)
        title = getattr(src, "title", str(marked))
        print(f"[频道] {title} (id={marked})", flush=True)
        msgs = await c.get_messages(src, ids=[mid])
        msg = msgs[0] if msgs else None
        if msg is None:
            print("[abort] 消息不存在（可能已删除或不在可见范围）", flush=True)
            return 1
        print(f"[消息] id={msg.id} 日期={msg.date}", flush=True)
        if msg.media is None:
            print(f"[abort] 该消息无媒体。文本: {(msg.text or '')[:200]}", flush=True)
            return 1

        out_dir = MEDIA_ROOT / re.sub(r"[^\w.-]+", "_", title)
        out_dir.mkdir(parents=True, exist_ok=True)

        state = {
            "last_t": time.monotonic(),
            "last_cur": 0,
            "slow_since": None,   # 持续低于阈值的起始时刻
            "last_print": 0.0,
            "peak_Bps": 0.0,
            "abort": False,
        }

        def cb(cur, total):
            now = time.monotonic()
            dt = now - state["last_t"]
            if dt <= 0:
                return
            inst = (cur - state["last_cur"]) / dt  # bytes/s
            if inst > state["peak_Bps"]:
                state["peak_Bps"] = inst
            # 超过阈值：重置慢速计时
            if inst >= min_Bps:
                state["slow_since"] = None
            else:
                if state["slow_since"] is None:
                    state["slow_since"] = now
                    print(f"  [慢速] {inst*8/1000:.0f}kbps < {min_kbps:g}kbps，"
                          f"开始计时（连续 {slow_sec:g}s 则停止）", flush=True)
                elif now - state["slow_since"] >= slow_sec:
                    state["abort"] = True
                    raise SpeedAbort(
                        f"速度持续 {slow_sec:g}s 低于 {min_kbps:g}kbps "
                        f"(最近 {inst*8/1000:.0f}kbps)，中止下载")

            state["last_t"] = now
            state["last_cur"] = cur

            # 每 5 秒打印一次进度
            if now - state["last_print"] >= 5 or cur == total:
                state["last_print"] = now
                avg = cur / max(now - (state.get("t0") or now), 0.001)
                slow_left = ""
                if state["slow_since"]:
                    left = slow_sec - (now - state["slow_since"])
                    slow_left = f" 慢速剩余{left:.0f}s"
                total_s = total / 2**20 if total else 0
                cur_s = cur / 2**20
                print(f"  {cur_s:.1f}/{total_s:.1f} MiB  "
                      f"瞬时 {inst*8/1000:.0f}kbps  "
                      f"峰值 {state['peak_Bps']*8/1000:.0f}kbps{slow_left}",
                      flush=True)

        state["t0"] = time.monotonic()
        print("[下载] 开始…", flush=True)
        try:
            p = await c.download_media(msg, file=str(out_dir), progress_callback=cb)
        except SpeedAbort as e:
            print(f"\n[停止] {e}", flush=True)
            print("[说明] 已按规则中止；文件可能不完整，请检查后手动重试。", flush=True)
            return 2
        if not p:
            print("[abort] download_media 返回空（可能无文件名或已存在）", flush=True)
            return 1
        elapsed = time.monotonic() - state["t0"]
        print(f"[完成] {p}", flush=True)
        print(f"[速度] 用时 {elapsed:.1f}s，峰值 {state['peak_Bps']*8/1000:.0f}kbps "
              f"({state['peak_Bps']/2**20:.2f} MiB/s)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
