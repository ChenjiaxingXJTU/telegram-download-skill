# -*- coding: utf-8 -*-
"""下载单条消息的媒体。
用法: python download_msg.py "https://t.me/c/3996887967/13800"
也支持: python download_msg.py <频道ID> <消息ID>"""
import asyncio
import re
import sys
import time

from telethon import TelegramClient

from tg_utils import BASE, MEDIA_ROOT, load_config, proxy_arg


async def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python download_msg.py <t.me/c/链接 或 频道ID> [消息ID]")
        return 1
    link = sys.argv[1].strip()
    m = re.search(r"t\.me/c/(\d+)/(\d+)", link)
    if m:
        marked = int("-100" + m.group(1))
        mid = int(m.group(2))
    elif len(sys.argv) >= 3 and sys.argv[1].lstrip("-").isdigit():
        marked = int(sys.argv[1])
        mid = int(sys.argv[2])
    else:
        print("无法解析输入")
        return 1

    cfg = load_config()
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
        last = {"t": 0.0}

        def cb(cur, total):
            now = time.monotonic()
            if now - last["t"] > 5 or cur == total:
                last["t"] = now
                print(f"  {cur/2**20:.1f}/{total/2**20:.1f} MiB", flush=True)

        p = await c.download_media(msg, file=str(out_dir), progress_callback=cb)
        print(f"[完成] {p}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
