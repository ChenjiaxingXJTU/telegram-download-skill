# -*- coding: utf-8 -*-
"""并行下载实验：单进程内多条消息 asyncio 并发，观察聚合带宽是否提升。
用法: python dl_parallel_test.py <链接1> <链接2> [...] [阈值kbps] [持续秒数]
每条独立速度监控；同时统计全局聚合速度。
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
    link = link.strip().rstrip("/")
    m = re.search(r"t\.me/c/(\d+)/(\d+)", link)
    if m:
        return int("-100" + m.group(1)), int(m.group(2))
    m = re.search(r"t\.me/([A-Za-z0-9_]+)/(\d+)", link)
    if m:
        return m.group(1), int(m.group(2))
    return None, None


class AggregateMeter:
    """全局聚合速度：所有任务的字节增量之和 / 时间。"""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.total_bytes = 0
        self.t0 = time.monotonic()
        self.last_t = self.t0
        self.last_total = 0
        self.inst_Bps = 0.0
        self.peak_Bps = 0.0
        self.samples = []  # (t, Bps) 最近采样

    async def add(self, n: int):
        async with self.lock:
            self.total_bytes += n
            now = time.monotonic()
            dt = now - self.last_t
            if dt >= 1.0:
                self.inst_Bps = (self.total_bytes - self.last_total) / dt
                if self.inst_Bps > self.peak_Bps:
                    self.peak_Bps = self.inst_Bps
                self.samples.append((now, self.inst_Bps))
                self.samples = [s for s in self.samples if now - s[0] <= 60]
                self.last_t = now
                self.last_total = self.total_bytes

    def recent_1min_Bps(self) -> float:
        if not self.samples:
            return 0.0
        # 最近 60 秒的平均
        now = time.monotonic()
        window = [s for s in self.samples if now - s[0] <= 60]
        if not window:
            return self.samples[-1][1]
        # 用字节差近似：样本速率平均
        return sum(s[1] for s in window) / len(window)

    def summary(self) -> str:
        el = max(time.monotonic() - self.t0, 0.001)
        avg = self.total_bytes / el
        r1 = self.recent_1min_Bps()
        return (f"聚合 {self.total_bytes/2**20:.1f} MiB / {el:.0f}s  "
                f"均速 {avg*8/1000:.0f}kbps  "
                f"近1min {r1*8/1000:.0f}kbps  "
                f"峰值 {self.peak_Bps*8/1000:.0f}kbps")


async def download_one(c, ref, mid, min_Bps, slow_sec, min_kbps, meter: AggregateMeter, tag: str) -> str:
    src = await c.get_entity(ref)
    title = getattr(src, "title", None) or getattr(src, "username", None) or str(ref)
    msgs = await c.get_messages(src, ids=[mid])
    msg = msgs[0] if msgs else None
    if msg is None:
        return f"{tag}: fail 消息不存在"
    if msg.media is None:
        return f"{tag}: fail 无媒体"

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
        # 增量报给聚合计
        delta = cur - state["last_cur"]
        if delta > 0:
            asyncio.ensure_future(meter.add(delta))
        dt = now - state["last_t"]
        if dt <= 0:
            return
        inst = delta / dt
        if inst > state["peak_Bps"]:
            state["peak_Bps"] = inst
        if inst >= min_Bps:
            state["slow_since"] = None
        else:
            if state["slow_since"] is None:
                state["slow_since"] = now
                print(f"  [{tag}] [慢速] {inst*8/1000:.0f}kbps < {min_kbps:g}kbps，开始计时",
                      flush=True)
            elif now - state["slow_since"] >= slow_sec:
                raise SpeedAbort(
                    f"持续 {slow_sec:g}s 低于 {min_kbps:g}kbps (最近 {inst*8/1000:.0f}kbps)")
        state["last_t"] = now
        state["last_cur"] = cur
        if now - state["last_print"] >= 5 or cur == total:
            state["last_print"] = now
            print(f"  [{tag}] {cur/2**20:.1f}/{total/2**20:.1f} MiB  "
                  f"单流 {inst*8/1000:.0f}kbps  峰值 {state['peak_Bps']*8/1000:.0f}kbps  "
                  f"| {meter.summary()}",
                  flush=True)

    try:
        p = await c.download_media(msg, file=str(out_dir), progress_callback=cb)
    except SpeedAbort as e:
        print(f"  [{tag}] [停止] {e}", flush=True)
        return f"{tag}: slow-abort"
    if not p:
        return f"{tag}: fail 空"
    elapsed = time.monotonic() - state["t0"]
    print(f"  [{tag}] [完成] {p}  {elapsed:.1f}s  "
          f"单流峰值 {state['peak_Bps']*8/1000:.0f}kbps", flush=True)
    return f"{tag}: ok"


async def main() -> int:
    links = [a for a in sys.argv[1:] if "t.me" in a]
    nums = [a for a in sys.argv[1:] if "t.me" not in a]
    min_kbps = float(nums[0]) if nums else DEFAULT_MIN_KBPS
    slow_sec = float(nums[1]) if len(nums) > 1 else DEFAULT_SLOW_SEC
    min_Bps = min_kbps * 1000 / 8.0

    if len(links) < 2:
        print("至少需要 2 条链接做并行实验")
        print(__doc__)
        return 1

    print(f"[实验] {len(links)} 条并发下载，阈值 {min_kbps:g}kbps / {slow_sec:g}s",
          flush=True)
    print(f"[对照] 串行单流基线约 1150kbps（本日实测）", flush=True)

    cfg = load_config()
    meter = AggregateMeter()
    results = []
    async with TelegramClient(str(BASE / (cfg["session"] + ".session")),
                              int(cfg["api_id"]), cfg["api_hash"],
                              proxy=proxy_arg(cfg)) as c:
        tasks = []
        for i, link in enumerate(links, 1):
            ref, mid = parse_link(link)
            if ref is None:
                results.append(f"[{i}] fail 解析")
                continue
            print(f"[启动 {i}/{len(links)}] {link}", flush=True)
            tasks.append(download_one(c, ref, mid, min_Bps, slow_sec,
                                      min_kbps, meter, f"T{i}"))
        results.extend(await asyncio.gather(*tasks))

    print("\n===== 并行实验汇总 =====", flush=True)
    print(meter.summary(), flush=True)
    for r in results:
        print(f"  {r}", flush=True)
    ok = sum(1 for r in results if r.endswith(": ok"))
    print(f"成功 {ok}/{len(results)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
