# -*- coding: utf-8 -*-
"""Telegram 下载工具共用库：配置加载、频道解析（@用户名/显示名/数字ID）、
超限压缩（ffmpeg）、保证在线播放的视频属性。"""
import json
import subprocess
from pathlib import Path

from telethon.tl.types import DocumentAttributeVideo

FFMPEG = r"D:\tools\ffmpeg\bin\ffmpeg.exe"
FFPROBE = r"D:\tools\ffmpeg\bin\ffprobe.exe"
GB = 1024 ** 3

BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / "config.json"
COMPRESS_DIR = BASE / "compressed"
MEDIA_ROOT = Path(r"D:\workspace\tg-media")

DEFAULT_CONFIG = {
    "api_id": 0,            # 在 my.telegram.org 申请
    "api_hash": "",         # 同上
    "session": "pandora",   # 本地 session 文件名（不含 .session 后缀）
    "dest": "",             # 目标频道：@用户名 或 数字 ID
    "source": "",
    "premium": False,
    "upload_limit_gb": 2,
    "proxy": "http://127.0.0.1:7897",  # MTProto 的 DC IP 国内直连不通，必须挂代理
}


def load_config() -> dict:
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    CONFIG_PATH.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[init] 已生成配置模板 {CONFIG_PATH}，请填入 api_id / api_hash 后重跑")
    return {}


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def size_limit(cfg: dict) -> int:
    """单文件上传上限（字节）。恒按 upload_limit_gb（默认 2GB）：
    超限一律 ffmpeg 压缩后再传；Premium 只提速，不放大文件上限（用户规则）。"""
    try:
        gb = float(cfg.get("upload_limit_gb", 2))
    except (TypeError, ValueError):
        gb = 2
    return int(gb * GB)


def proxy_arg(cfg: dict):
    """把 config 里的 proxy 字符串转成 Telethon 的 proxy 参数；为空则 None（直连）。"""
    p = (cfg.get("proxy") or "").strip()
    if not p:
        return None
    if "://" not in p:
        p = "http://" + p
    from urllib.parse import urlparse
    u = urlparse(p)
    return (u.scheme.replace("socks5h", "socks5"), u.hostname or "127.0.0.1", u.port or 7897)


def probe(path: Path) -> dict:
    """返回 {'duration': 秒, 'width': px, 'height': px}，失败则全 0。"""
    try:
        out = subprocess.run(
            [FFPROBE, "-v", "quiet", "-print_format", "json",
             "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=60,
        ).stdout
        j = json.loads(out or "{}")
        dur = float(j.get("format", {}).get("duration", 0) or 0)
        w = h = 0
        for s in j.get("streams", []):
            if s.get("codec_type") == "video":
                w = int(s.get("width", 0) or 0)
                h = int(s.get("height", 0) or 0)
                break
        return {"duration": int(dur), "width": w, "height": h}
    except Exception:
        return {"duration": 0, "width": 0, "height": 0}


def video_attributes(path: Path):
    """显式构造视频属性，保证 Telegram 判定为可流式在线播放的视频（而非文件）。"""
    m = probe(path)
    return DocumentAttributeVideo(
        duration=m["duration"] or 1,
        w=m["width"] or 1280,
        h=m["height"] or 720,
        supports_streaming=True,
    )


def compress_to_limit(src: Path, limit: int) -> "Path | None":
    """把超过 limit 的视频压到上限以内。H.264+AAC+faststart，保证在线播放兼容。
    两轮策略：先 1080p/crf28，仍超限再 720p/crf30。成功返回压缩文件路径，失败返回 None。
    原始文件不改动。"""
    if not Path(FFMPEG).exists():
        print(f"  [warn] 找不到 ffmpeg（{FFMPEG}），无法压缩，跳过该文件")
        return None
    COMPRESS_DIR.mkdir(parents=True, exist_ok=True)
    passes = [
        ("_tg.mp4", ["-preset", "veryfast", "-crf", "28",
                     "-maxrate", "4M", "-bufsize", "8M",
                     "-vf", "scale=min(1920\\,iw):-2"]),
        ("_tg2.mp4", ["-preset", "veryfast", "-crf", "30",
                      "-maxrate", "2M", "-bufsize", "4M",
                      "-vf", "scale=min(1280\\,iw):-2"]),
    ]
    for suffix, opts in passes:
        dst = COMPRESS_DIR / (src.stem + suffix)
        if dst.exists() and dst.stat().st_size <= limit:
            return dst  # 之前压过（如上传中断后重试），直接复用
        cmd = [FFMPEG, "-y", "-i", str(src),
               "-c:v", "libx264", *opts,
               "-c:a", "aac", "-b:a", "128k",
               "-movflags", "+faststart", str(dst)]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=7200)
        except Exception as e:
            print(f"  [warn] 压缩失败：{e}")
            continue
        if dst.stat().st_size <= limit:
            return dst
    return None


async def resolve_channel(client, ref: str):
    # 支持三种输入：@用户名 / 频道显示名 / 数字ID
    # 名字匹配不到时遍历会话列表模糊匹配
    try:
        return await client.get_entity(ref)
    except Exception:
        pass
    if ref.lstrip("-").isdigit():
        try:
            return await client.get_entity(int(ref))
        except Exception:
            pass
    needle = ref.lstrip("@").lower()
    exact, hits = [], []
    async for d in client.iter_dialogs():
        title = (getattr(d, "name", "") or getattr(getattr(d, "entity", None), "title", "") or "").strip().lower()
        if title == needle:
            exact.append(d)
        elif needle in title:
            hits.append(d)
    pool = exact or hits
    if len(pool) == 1:
        return pool[0].entity
    if not pool:
        raise ValueError(f"在你的会话里找不到：{ref}")
    print("[match] '%s' 匹配到多个频道，请用更精确的名字或数字ID：" % ref)
    for d in hits:
        print("   - %s  (id=%s)" % (d.name, d.id))
    raise ValueError("候选不唯一，见上方列表")
