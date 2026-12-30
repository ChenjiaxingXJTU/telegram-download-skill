# Telegram 下载限速突破与提速技能

实战验证的 Telegram 视频下载提速方案：**MTProto 直连被压制时，换浏览器 Web 通道可提速约 100 倍**；并附带速度监控、断点续传、并行实验工具。

> 实测环境：Windows + Clash 代理 + Telethon；结论时间 2026-10 ~ 2026-12。  
> 最近一次实战补充（2026-12-24）：速度监控阈值、双流并行复测、`.part` 断点续传、超时与浏览器会话冲突。

---

## 核心结论（先看这个）

| 通道 | 实测速度 | 结论 |
|---|---|---|
| Telethon MTProto 直连 | **0.15-0.3 MiB/s**（≈1.2-2.4 Mbps） | 被路径级压制 |
| MTProto 多连接并行（6/12 连接） | 0.09-0.28 MiB/s（聚合） | **无效**，共享账号配额 |
| Premium 后 MTProto 下载 | 0.2-0.3 MiB/s | **无效**（上传有 10 倍提升） |
| 单流 vs 双流并行（同账号） | 1150 → 1990 kbps 聚合 | **+73%**，非翻倍 |
| **浏览器 Web 通道**（web.telegram.org） | **16 MB/s** | **成功突破，约 100 倍** |
| 节点裸带宽（Cloudflare 对照） | 34 MB/s | 瓶颈不在节点 |

### 为什么有效

1. **流量"长相"决定待遇**  
   Telegram 对裸 MTProto 协议做路径级识别与压制（GFW/机场/出口全链路）。  
   浏览器通道把 MTProto 封装进 **443 端口 HTTPS/WSS**，流量看起来就是普通网页，整条链路不限速。

2. **账号级限速池**  
   同账号所有连接共享上下行配额，加连接数、开 Premium 下载都绕不过。  
   两条并发只能把池子用得更满（约 +40~73%），不能扩大池子。

3. **"禁止转发/保存"只是 UI 标志**  
   MTProto API 对频道成员仍返回完整媒体，直接 `download_media` 即可。

---

## 方案 A：浏览器 Web 通道（推荐，最快）

**原理**：在 web.telegram.org 页面内用 fetch/blob 拉媒体，流量走 443 HTTPS。

### 前置条件

- Edge/Chrome 以远程调试模式启动，**必须独立 profile 目录**  
  （Edge 136+ 在默认用户目录上会**静默忽略** `--remote-debugging-port`）
  ```bat
  msedge.exe --remote-debugging-port=9222 --user-data-dir="D:\edge_debug"
  ```
- 登录 web.telegram.org
- CDP 端口：`http://127.0.0.1:9222`

### 三个入口（任选）

1. **TMD 脚本**（Tampermonkey）：每条媒体旁下载按钮 + 进度面板  
2. **⚡ 注入按钮**：点开视频 → 右上角 → `fetch(blob)` 保存  
3. **📦 批量面板**：贴多条链接自动逐条下载（基于 Web A `/a/`，`data-message-id` 精确定位消息，Service Worker 分块 Range 拉取，见 [`scripts/userscripts/`](scripts/userscripts/)）

参考实现见 [`scripts/`](scripts/) 中基于 CDP 的驱动脚本思路；完整油猴脚本见实战经验文档。

### 关键坑

| 坑 | 正确做法 |
|---|---|
| 调试端口在默认 profile 不监听 | 独立 `--user-data-dir` |
| `Page.navigate` 断开 CDP WebSocket | 导航后重新 `connect_tab()` |
| WebK 虚拟列表回收 DOM | MutationObserver 抢点，或整页导航后注入 |
| `.bubble` 的 `data-mid` ≠ API msg id | 用 `data-timestamp` 匹配消息 |
| Tampermonkey 装本地 http 脚本报无效 | 剪贴板粘贴安装 |

---

## 方案 B：MTProto 直连 + 断点续传 + 速度监控（推荐用于批量/归档）

虽然单流只有 ~2 Mbps，但适合无人值守批量拉取；配合 `.part` 续传不怕超时。

### 脚本

| 脚本 | 用途 |
|---|---|
| `scripts/dl_resumable.py` | **断点续传**（`iter_download(offset=)`），支持 `--adopt` 抢救残留文件 |
| `scripts/dl_monitor.py` | 单条下载 + 速度监控（持续低于阈值自动停止） |
| `scripts/dl_batch_monitor.py` | 多链接串行批量，每条独立监控 |
| `scripts/dl_parallel_test.py` | 双流并行实验，统计聚合带宽 |
| `scripts/download_msg.py` | 最简单条下载 |

### 快速开始

```bash
cd scripts
cp config.example.json config.json   # 填 api_id / api_hash / proxy

# 单条下载（500kbps 以下持续 5 分钟则停止）
python dl_monitor.py "https://t.me/c/<频道ID>/<消息ID>"

# 批量（阈值 500kbps、300 秒可作位置参数覆盖）
python dl_batch_monitor.py "链接1" "链接2" ... 500 300

# 断点续传（中断后重跑同一命令即可）
python dl_resumable.py "https://t.me/c/<频道ID>/<消息ID>"

# 把残留的半截文件转成 .part 并续传
python dl_resumable.py --adopt "D:\path\to\partial.mp4" "https://t.me/c/..."
```

### 速度监控规则（可配）

- 默认阈值 **500 kbps**，**连续 300 秒**低于阈值 → 中止该条（保留 `.part`）
- 任一次速度 ≥ 阈值 → 重置计时器
- 日志每 5 秒打印：进度 / 瞬时 kbps / 峰值 / 慢速剩余秒数

### 断点续传要点

- `download_media` **不支持**续传，中断即丢进度  
- 正确做法：`client.iter_download(media, offset=已下字节)` 写入 `xxx.mp4.part`，完成后改名  
- 旧的半截文件用 `--adopt` 转入续传流程

### 并行策略

- **同账号双协程并发**：聚合约 +40~73%（1150 → 1990 kbps），值得一试  
- **不要开多进程**：Telethon session 是 SQLite 单进程锁，会 `database is locked`  
- **不要指望 12 连接分片**：共享配额，聚合不变  

### 运维与会话注意（2026-12-24 实战）

| 坑 | 现象 | 正确做法 |
|---|---|---|
| 后台任务 2h 超时 | 大文件（>1.5GB）必被杀 | 用 `dl_resumable.py`，超时后从 `.part` 续；或拆小任务 |
| 会话重启带走后台进程 | 日志停更数小时、无 python 进程 | 查文件 mtime + `tasklist`；`.part` 还在就能续 |
| `download_media` 被杀 | 只留半截 `xxx.mp4`（无 `.part`） | `dl_resumable.py --adopt <半截文件> <链接>` |
| 与用户抢浏览器 | 多开 web.telegram.org → `many sessions so conflict` | 用户在用浏览器时不要 CDP/多开页面；大文件优先让用户用篡改猴手点 |
| MTProto vs 篡改猴 | MTProto ~2Mbps，篡改猴/浏览器 MB/s 级 | **大文件直接浏览器篡改猴**，MTProto 留给无人值守小文件批量 |
| 超 2GB 文件 | 2282 MiB 超上传线 | ffmpeg 两轮：1080p/CRF28 → 仍超则 720p/CRF30；原片保留 |

**通道选择经验**：几百 MB 以上、人在机器前 → 篡改猴浏览器通道；无人值守批量、可接受 ~2Mbps → MTProto + 断点续传 + 速度监控。

---

## 配置说明（config.json）

```json
{
  "api_id": 0,
  "api_hash": "",
  "session": "pandora",
  "proxy": "http://127.0.0.1:7897"
}
```

- `proxy`：MTProto 的 DC IP 国内直连通常不通，**必须挂代理**（Clash/v2ray 等）  
- `session`：等同账号钥匙，**不要提交到 git**  
- 受限频道"禁止下载"无需特殊处理，API 层可直接拉媒体  

---

## 仓库结构

```
├── README.md                 ← 你正在读的技能总览
├── docs/
│   └── 实战经验总结.md        ← 完整复盘：选型三次推翻、踩坑清单、实验数据
└── scripts/
    ├── dl_resumable.py       ← 断点续传
    ├── dl_monitor.py         ← 速度监控
    ├── dl_batch_monitor.py   ← 批量 + 监控
    ├── dl_parallel_test.py   ← 并行带宽实验
    ├── download_msg.py       ← 最简下载
    ├── tg_utils.py           ← 公共工具
    ├── config.example.json   ← 配置模板
    └── userscripts/
        ├── tg_batch_downloader.user.js        ← 批量下载器（Tampermonkey）
        └── telegram_media_downloader.user.js  ← TMD 2.02 修复版（WebK/WebA 检测、302 兜底）
```

## 更多

完整实验数据、GUI/CLI 架构、cmd/PowerShell/Telethon 踩坑表见  
[`docs/实战经验总结.md`](docs/实战经验总结.md)。

## License

MIT
