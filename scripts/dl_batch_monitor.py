# -*- coding: utf-8 -*-
"""批量下载多条消息，每条都带速度监控：持续低于阈值则停止该条并继续下一条。
用法: python dl_batch_monitor.py <链接1> <链接2> ... [阈值kbps] [持续秒数]
支持 t.me/c/<id>/<msg> 和 t.me/<username>/<msg>。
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


def parse_link(link: str):
    """返回 (entity_ref, mid)；entity_ref 为 int（-100...）或 str（@username）。"""
    link = link.strip().rstrip("/")
    m = re.search(r"t\.me/c/(\d+)/(\d+)", link)
    if m:
        return int("-100" + m.group(1)), int(m.group(2))
    m = re.search(r"t\.me/([A-Za-z0-9_]+)/(\d+)", link)
    if m:
        return m.group(1), int(m.group(2))
    return None, None


async def download_one(c, ref, mid, min_Bps, slow_sec, min_kbps) -> str:
    """下载单条消息，返回 'ok'|'slow-abort'|'fail: ...'。"""
    src = await c.get_entity(ref)
    title = getattr(src, "title", None) or getattr(src, "username", None) or str(ref)
    msgs = await c.get_messages(src, ids=[mid])
    msg = msgs[0] if msgs else None
    if msg is None:
        return "fail: 消息不存在"
    if msg.media is None:
        return "fail: 无媒体"

    out_dir = MEDIA_ROOT / re.sub(r"[^\w.-]+", "_", title)
    out_dir.mkdir(parents=True, exist_ok=True)

    state = {
        "last_t": time.monotonic(),
        "last_cur": 0,
        "slow_since": None,
        "last_print": 0.0,
        "peak_Bps": 0.0,
        "t0": time.monotonic(),
    }

    def cb(cur, total):
        now = time.monotonic()
        dt = now - state["last_t"]
        if dt <= 0:
            return
        inst = (cur - state["last_cur"]) / dt
        if inst > state["peak_Bps"]:
            state["peak_Bps"] = inst
        if inst >= min_Bps:
            state["slow_since"] = None
        else:
            if state["slow_since"] is None:
                state["slow_since"] = now
                print(f"    [慢速] {inst*8/1000:.0f}kbps < {min_kbps:g}kbps，开始计时",
                      flush=True)
            elif now - state["slow_since"] >= slow_sec:
                raise SpeedAbort(
                    f"持续 {slow_sec:g}s 低于 {min_kbps:g}kbps "
                    f"(最近 {inst*8/1000:.0f}kbps)")
        state["last_t"] = now
        state["last_cur"] = cur
        if now - state["last_print"] >= 5 or cur == total:
            state["last_print"] = now
            slow_left = ""
            if state["slow_since"]:
                left = slow_sec - (now - state["slow_since"])
                slow_left = f" 慢速剩余{left:.0f}s"
            print(f"    {cur/2**20:.1f}/{total/2**20:.1f} MiB  "
                  f"瞬时 {inst*8/1000:.0f}kbps  "
                  f"峰值 {state['peak_Bps']*8/1000:.0f}kbps{slow_left}",
                  flush=True)

    try:
        p = await c.download_media(msg, file=str(out_dir), progress_callback=cb)
    except SpeedAbort as e:
        print(f"    [停止] {e}", flush=True)
        return "slow-abort"
    if not p:
        return "fail: 下载返回空"
    elapsed = time.monotonic() - state["t0"]
    print(f"    [完成] {p}  用时 {elapsed:.1f}s  "
          f"峰值 {state['peak_Bps']*8/1000:.0f}kbps", flush=True)
    return "ok"


async def main() -> int:
    args = [a for a in sys.argv[1:] if not a[0].isdigit() or "://" in a or "t.me" in a]
    # 阈值/时长：位置参数在链接之后（纯数字且非链接）
    links = [a for a in sys.argv[1:] if "t.me" in a]
    nums = [a for a in sys.argv[1:] if "t.me" not in a]
    min_kbps = float(nums[0]) if len(nums) > 0 else DEFAULT_MIN_KBPS
    slow_sec = float(nums[1]) if len(nums) > 1 else DEFAULT_SLOW_SEC
    min_Bps = min_kbps * 1000 / 8.0

    if not links:
        print(__doc__)
        return 1

    print(f"[配置] {len(links)} 条链接，阈值 {min_kbps:g}kbps，"
          f"持续 {slow_sec:g}s 低于则停该条", flush=True)

    cfg = load_config()
    results = []
    async with TelegramClient(str(BASE / (cfg["session"] + ".session")),
                              int(cfg["api_id"]), cfg["api_hash"],
                              proxy=proxy_arg(cfg)) as c:
        for i, link in enumerate(links, 1):
            ref, mid = parse_link(link)
            if ref is None:
                print(f"\n[{i}/{len(links)}] [跳过] 无法解析: {link}", flush=True)
                results.append((link, "fail: 解析失败"))
                continue
            print(f"\n[{i}/{len(links)}] {link}", flush=True)
            try:
                st = await download_one(c, ref, mid, min_Bps, slow_sec, min_kbps)
            except Exception as e:
                st = f"fail: {type(e).__name__}: {e}"
                print(f"    [错误] {st}", flush=True)
            results.append((link, st))
            # 条间隔 3 秒，防 FloodWait
            await asyncio.sleep(3)

    print("\n===== 汇总 =====", flush=True)
    ok = sum(1 for _, s in results if s == "ok")
    for link, st in results:
        mark = "✔" if st == "ok" else "✘"
        print(f"  {mark} {st:16s} {link}", flush=True)
    print(f"成功 {ok}/{len(results)}", flush=True)
    return 0 if ok == len(results) else 2


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
