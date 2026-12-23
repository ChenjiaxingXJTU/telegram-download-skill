# -*- coding: utf-8 -*-
"""Telethon 断点续传下载器：.part 文件续传，完成后改名。
用法:
  python dl_resumable.py <t.me/c/链接> [阈值kbps] [持续秒数]
  python dl_resumable.py --adopt <已有文件> <链接>   # 把残留文件转为 .part 再续传
原理: iter_download(offset=已下字节) 从断点继续；download_media 不支持续传。
"""
import asyncio
import re
import sys
import time
from pathlib import Path

from telethon import TelegramClient

from tg_utils import BASE, MEDIA_ROOT, load_config, proxy_arg

DEFAULT_MIN_KBPS = 500
DEFAULT_SLOW_SEC = 300


class SpeedAbort(Exception):
    pass


def parse_link(link: str):
    link = link.strip().rstrip("/")
    m = re.search(r"t\.me/c/(\d+)/(\d+)", link)
    if m:
        return int("-100" + m.group(1)), int(m.group(2))
    m = re.search(r"t\.me/([A-Za-z0-9_]+)/(\d+)", link)
    if m:
        return m.group(1), int(m.group(2))
    return None, None


def extract_fname(msg, mid) -> str:
    """从消息提取文件名：File.name → document.attributes → document_id 兜底。"""
    try:
        f = msg.file
        if f is not None and getattr(f, "name", None):
            return f.name
    except Exception:
        pass
    doc = getattr(msg, "document", None)
    if doc is not None:
        for attr in (getattr(doc, "attributes", None) or []):
            if getattr(attr, "file_name", None):
                return attr.file_name
    doc_id = getattr(msg.media, "document_id", None) or mid
    return f"{doc_id}.mp4"


async def download_resumable(c, ref, mid, min_Bps, slow_sec, min_kbps) -> str:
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

    fname = extract_fname(msg, mid)
    # 避免覆盖已完成的同名文件
    final = out_dir / fname
    part = out_dir / (fname + ".part")
    if final.exists() and not part.exists():
        # 已有完整文件？若大小等于 total 则跳过
        total = msg.file.size if msg.file else 0
        if total and final.stat().st_size == total:
            return f"ok: 已存在 {final}"
        # 大小不符：视为残留，转 part 续传
        final.rename(part)

    total = msg.file.size if msg.file else 0
    start = part.stat().st_size if part.exists() else 0
    if total and start > total:
        part.unlink()
        start = 0
    if total and start == total:
        part.rename(final)
        return f"ok: 续传完成 {final}"

    print(f"    [续传] 从 {start/2**20:.1f}/{total/2**20:.1f} MiB "
          f"({start*100//max(total,1) if total else 0}%)", flush=True)

    state = {
        "last_t": time.monotonic(),
        "last_cur": start,
        "slow_since": None,
        "last_print": 0.0,
        "peak_Bps": 0.0,
        "t0": time.monotonic(),
        "cur": start,
    }

    def check_speed(cur):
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
                    f"持续 {slow_sec:g}s 低于 {min_kbps:g}kbps (最近 {inst*8/1000:.0f}kbps)")
        state["last_t"] = now
        state["last_cur"] = cur
        if now - state["last_print"] >= 5:
            state["last_print"] = now
            slow_left = ""
            if state["slow_since"]:
                left = slow_sec - (now - state["slow_since"])
                slow_left = f" 慢速剩余{left:.0f}s"
            print(f"    {cur/2**20:.1f}/{total/2**20:.1f} MiB  "
                  f"瞬时 {inst*8/1000:.0f}kbps  "
                  f"峰值 {state['peak_Bps']*8/1000:.0f}kbps{slow_left}",
                  flush=True)

    # 续传主体：iter_download 支持 offset
    location = await c.get_input_entity(msg.peer_id) if hasattr(msg, "peer_id") else None
    try:
        # Telethon: download_media 内部用 file.get_input_location；公开 API 是 iter_download
        input_file = msg.media if hasattr(msg.media, "get_input_location") else None
        # 更稳妥：用 DownloadParams 路径 —— client.iter_download 接受 media 对象
        with open(part, "ab") as f:
            async for chunk in c.iter_download(msg.media, offset=start,
                                               request_size=512 * 1024):
                if not chunk:
                    continue
                f.write(chunk)
                state["cur"] += len(chunk)
                check_speed(state["cur"])
        # 完成
        if total and state["cur"] < total:
            return f"fail: 提前结束 {state['cur']}/{total}"
        part.rename(final)
    except SpeedAbort as e:
        print(f"    [停止] {e}（.part 保留 {state['cur']/2**20:.1f} MiB，可续传）",
              flush=True)
        return "slow-abort"
    except Exception as e:
        print(f"    [错误] {type(e).__name__}: {e}（.part 保留可续传）", flush=True)
        return f"fail: {type(e).__name__}: {e}"

    elapsed = time.monotonic() - state["t0"]
    got = state["cur"] - start
    print(f"    [完成] {final}  本次 {got/2**20:.1f} MiB / {elapsed:.1f}s  "
          f"峰值 {state['peak_Bps']*8/1000:.0f}kbps", flush=True)
    return "ok"


async def main() -> int:
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 1

    # --adopt 模式：接受 <文件> 或 <文件>.part，统一转到正确 fname.part
    if args[0] == "--adopt":
        if len(args) < 3:
            print("用法: --adopt <已有文件或.part路径> <链接>")
            return 1
        existing = Path(args[1])
        if not existing.exists() and existing.with_suffix(existing.suffix + ".part").exists():
            existing = existing.with_suffix(existing.suffix + ".part")
        if not existing.exists():
            print(f"[abort] 文件不存在: {existing}")
            return 1
        # 若还不是 .part 后缀则改名
        if not existing.name.endswith(".part"):
            part = existing.with_suffix(existing.suffix + ".part")
            existing.rename(part)
            existing = part
        part = existing
        print(f"[adopt] {part.name} ({part.stat().st_size/2**20:.1f} MiB)，定位目标名…")
        link = args[2]
        ref, mid = parse_link(link)
        if ref is None:
            print("[abort] 链接解析失败")
            return 1
        cfg = load_config()
        async with TelegramClient(str(BASE / (cfg["session"] + ".session")),
                                  int(cfg["api_id"]), cfg["api_hash"],
                                  proxy=proxy_arg(cfg)) as c:
            src = await c.get_entity(ref)
            title = getattr(src, "title", None) or getattr(src, "username", None) or str(ref)
            msgs = await c.get_messages(src, ids=[mid])
            msg = msgs[0] if msgs else None
            if msg is None or msg.media is None:
                print("[abort] 消息无效")
                return 1
            fname = extract_fname(msg, mid)
            out_dir = MEDIA_ROOT / re.sub(r"[^\w.-]+", "_", title)
            out_dir.mkdir(parents=True, exist_ok=True)
            target_part = out_dir / (fname + ".part")
            if part.resolve() != target_part.resolve():
                if target_part.exists():
                    if part.stat().st_size > target_part.stat().st_size:
                        target_part.unlink()
                        part.rename(target_part)
                    else:
                        part.unlink()
                else:
                    part.rename(target_part)
            print(f"[adopt] 就位: {target_part} "
                  f"({target_part.stat().st_size/2**20:.1f} MiB)")
        # 继续走正常续传（part 已就位）
        min_kbps = float(args[3]) if len(args) > 3 else DEFAULT_MIN_KBPS
        slow_sec = float(args[4]) if len(args) > 4 else DEFAULT_SLOW_SEC
        min_Bps = min_kbps * 1000 / 8.0
        cfg = load_config()
        async with TelegramClient(str(BASE / (cfg["session"] + ".session")),
                                  int(cfg["api_id"]), cfg["api_hash"],
                                  proxy=proxy_arg(cfg)) as c:
            st = await download_resumable(c, ref, mid, min_Bps, slow_sec, min_kbps)
            print(f"[结果] {st}")
            return 0 if st.startswith("ok") else 2

    link = args[0]
    min_kbps = float(args[1]) if len(args) > 1 else DEFAULT_MIN_KBPS
    slow_sec = float(args[2]) if len(args) > 2 else DEFAULT_SLOW_SEC
    min_Bps = min_kbps * 1000 / 8.0
    ref, mid = parse_link(link)
    if ref is None:
        print("[abort] 无法解析链接")
        return 1
    print(f"[配置] {link}  阈值 {min_kbps:g}kbps / {slow_sec:g}s", flush=True)
    cfg = load_config()
    async with TelegramClient(str(BASE / (cfg["session"] + ".session")),
                              int(cfg["api_id"]), cfg["api_hash"],
                              proxy=proxy_arg(cfg)) as c:
        st = await download_resumable(c, ref, mid, min_Bps, slow_sec, min_kbps)
        print(f"[结果] {st}")
        return 0 if st.startswith("ok") else 2


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
