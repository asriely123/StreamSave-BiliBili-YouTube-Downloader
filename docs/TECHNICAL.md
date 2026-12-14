# 技术、安全与构建文档

本文档涵盖 StreamSave 的系统架构、下载与转码机制、安全边界及开发构建流程。

## 1. 系统架构与生命周期

StreamSave 采用「本机回环 HTTP 服务 + 原生 WebView2 窗口」架构：

```mermaid
flowchart LR
    UI["index.html · WebView2 (Strawberry Milk)"] -->|"127.0.0.1 + Token"| API["app.py · FastAPI"]
    API --> TASK["后台下载线程 · tasks_lock"]
    API --> THUMB["受限封面代理（防重定向 SSRF）"]
    TASK --> DL["downloader.py · yt-dlp"]
    DL --> SITE["YouTube / Bilibili"]
    DL --> FFMPEG["imageio-ffmpeg (libx264 / aac)"]
    FFMPEG --> FILE["本地 MP4 / 音频文件"]
```

### 启动与单实例流程

1. Windows 下通过命名互斥锁 `Local\StreamSave_SingleInstance_Mutex` 检测是否已有运行中的实例。
2. 若已有实例，读取 `%LOCALAPPDATA%\StreamSave\instance.json` 中的端口与一次性 Token，调用受鉴权的 `POST /api/focus` 由运行中的实例自我聚焦并恢复窗口，随后退出新进程。
3. 主实例优先绑定 `127.0.0.1:8765`；若该端口已被其他非 StreamSave 程序占用，自动回退至 `127.0.0.1` 的空闲回环端口，绝不暴露到局域网或公网。
4. 本地健康检查与聚焦请求通过无代理 `ProxyHandler({})` 直连本机回环地址，避免系统代理软件拦截 `127.0.0.1`。
5. 服务在后台线程启动，若发生异常会立刻中止等待并弹出原生错误对话框，日志滚动写入 `%LOCALAPPDATA%\StreamSave\streamsave.log`（最大 512 KB）。
6. 主线程设置 `AppUserModelID`（`StreamSave.Desktop`）并创建初始底色为 `#FFF5F9` 的 pywebview（`edgechromium`）窗口，全链路绑定 `streamsave.ico`（EXE 文件与任务管理器图标、Win32 大/小窗口句柄图标、任务栏图标、右下角系统托盘 `NotifyIcon` 及 `/favicon.ico`）；窗口关闭时销毁托盘、通知 Uvicorn 退出并清理 `instance.json`。

### 本地 API 清单

| 方法 | 路径 | 鉴权 | 用途 |
| --- | --- | --- | --- |
| GET | `/` | 本机 Host | 返回注入一次性 Token 的 `index.html`（`Cache-Control: no-store`） |
| GET | `/api/health` | 本机 Host | 返回存活探测结果 `{"app": "StreamSave", "ok": true}` |
| GET | `/api/config` | Host + Origin + Token | 返回默认保存目录与当前监听端口 |
| POST | `/api/analyze` | Host + Origin + Token | 规范化链接、解析视频元数据及原生 `h264_resolutions` |
| GET | `/api/thumbnail` | Host + Origin + Query Token | 代理白名单图片 CDN 封面 |
| POST | `/api/download` | Host + Origin + Token | 校验参数并创建后台下载任务 |
| GET | `/api/tasks/{id}` | Host + Origin + Token | 查询任务阶段、进度、错误与保存文件路径 |
| POST | `/api/tasks/{id}/cancel` | Host + Origin + Token | 触发任务取消事件 |
| POST | `/api/select-folder` | Host + Origin + Token | 在 WinForms STA 线程调用原生 Windows 文件夹选择器 |
| POST | `/api/open-folder` | Host + Origin + Token | 在系统文件管理器中打开目录 |
| POST | `/api/focus` | Host + Origin + Token | 恢复并置前当前桌面窗口 |
| POST | `/api/shutdown` | Host + Origin + Token | 销毁桌面窗口并结束本地服务 |

---

## 2. 下载引擎与 Premiere 兼容模式

### URL 规范化与白名单

`normalize_url()` 在严格的主机白名单前提下，兼容常见用户粘贴习惯：

- 自动补全缺失的 `https://`（如 `www.bilibili.com/video/BV...`、`b23.tv/xxx`、`youtu.be/xxx`、`youtube.com/shorts/xxx`）；
- 从中英文分享文案（含标题与链接紧邻无空格的情况）提取受支持链接；
- 将裸 `BV` 号与 `av` 号规范化为完整 Bilibili 视频链接；
- 明确拒绝非 HTTP(S) 协议（如 `javascript:`、`file://`、`ftp://`）、带 `@` 凭据、非常规端口以及伪装后缀域名（如 `bilibili.com.example.org`）。

### 短边分辨率与输出命名

- 分辨率按视频流的短边 `min(width, height)` 计算，确保竖屏 1080×1920 正确识别与下载为 `1080p`。
- 视频输出文件名包含清晰度与兼容标记（`[1080p].mp4` / `[1080p-PR].mp4`），避免切换清晰度或模式重下同一视频时因 `overwrites=False` 被静默跳过。
- 双流下载（独立视频流 + 独立音频流）将视频流映射为 0%–80%、音频流映射为 80%–95%、合并阶段映射为 96%，避免进度条倒退。

### Premiere 兼容模式（H.264 / AVC）两级策略

1. **解析探测**：`MediaDownloader.analyze()` 额外返回 `h264_resolutions`，标明哪些清晰度在平台存在原生 H.264（`avc*` / `h264`）流。
2. **一级优先（零转码直出）**：开启 `premiere_compat` 后，自定义选流器优先匹配目标清晰度的原生 H.264 视频流与 AAC（`mp4a`）音频流直接封装为 MP4。
3. **二级兜底（自动转码保画质）**：若所选清晰度在平台仅有 AV1 / VP9 / HEVC，或下载合并后经内置 FFmpeg 探测不符合 8-bit `h264 (yuv420p) + aac`，自动调用内置 FFmpeg 以 `libx264 -pix_fmt yuv420p -preset medium -crf 18 -c:a aac -b:a 192k -movflags +faststart` 生成临时文件并原子替换目标 MP4。
4. 转码子进程在 Windows 下以 `CREATE_NO_WINDOW` 运行，通过 `-progress pipe:1` 实时上报转码百分比，并定期轮询 `cancel_event`，取消时立即终止进程并清理 `.pr_tmp.mp4`。

---

## 3. 安全不变量与合规边界

- **合规边界**：不提供且不得加入绕过登录、会员、付费、地区或 DRM 限制的逻辑，不静默导入浏览器 Cookie 或凭据。
- **本地服务隔离**：
  - 仅绑定 `127.0.0.1`，关闭 `/openapi.json`、`/docs` 与 `/redoc`。
  - 启动时生成随机 `API_TOKEN`，通过 `Cache-Control: no-store` 的首页 `<meta>` 注入前端；业务接口校验 `Host`、`Origin`/`Referer` 与 `X-StreamSave-Token`（常数时间比较），防御本机跨站 CSRF 与 DNS Rebinding。
- **封面代理防 SSRF**：
  - 仅允许 `.hdslb.com`、`.biliimg.com`、`.ytimg.com`、`.googleusercontent.com`（及对应根域），拒绝带凭据或非常规端口的地址，自动升级为 HTTPS 并附加对应平台 Referer。
  - 自定义 `_SafeThumbnailRedirectHandler` 逐跳复检重定向目标白名单（最多 3 跳），阻断重定向至内网或任意域名。
  - 限制单张封面不超过 10 MiB，必须为非 SVG 的 `image/*`，响应头附带 `X-Content-Type-Options: nosniff`、`Content-Security-Policy: sandbox` 与 `Cache-Control: private, max-age=3600`。
- **并发与文件系统安全**：所有 `TaskState` 多字段读写统一在 `tasks_lock` 内完成，历史任务数超过 50 条自动淘汰已完成项；不覆盖已有同名成品，取消后保留的 `.part` 文件可手动删除或续传。

---

## 4. 开发、测试、构建与许可说明

### 开发环境与命令

```powershell
# 创建虚拟环境并运行源码
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py

# 运行离线单元测试与 API 安全测试
.\scripts\test.ps1

# 打包单文件 Windows EXE（输出到 dist\StreamSave.exe 并打印体积与 SHA-256）
.\scripts\build.ps1
.\scripts\build.ps1 -SkipInstall
```

### 发布前验收清单

1. 运行 `.\scripts\test.ps1` 确认全部离线测试通过。
2. 运行 `.\scripts\build.ps1` 从 `packaging/StreamSave.spec` 重新生成 `dist/StreamSave.exe`。
3. 直接启动 `dist/StreamSave.exe`，验证独立窗口创建（无暗色闪屏）、非法链接拒绝、YouTube 与 Bilibili 公开链接解析、B站封面加载、普通模式与 Premiere 兼容模式下载、仅音频导出、目录选择、取消及正常退出。
4. 记录并随 Release 发布 `StreamSave.exe` 的大小与 SHA-256 哈希。

### 依赖更新与第三方开源许可

- 站点解析失效优先通过更新 `yt-dlp` 解决，升级后必须重新跑测试、实测公开链接并重新构建 EXE。
- **许可证说明**：StreamSave 自身源码采用 [MIT License](../LICENSE)；打包分发的第三方组件保留各自上游许可，主要包括 `yt-dlp`（Unlicense）、`FastAPI` / `Uvicorn` / `pywebview`（MIT / BSD 类许可）以及 `imageio-ffmpeg` 提供的 FFmpeg 二进制（遵循其上游 LGPL / GPL 构建许可与源代码提供义务，二次分发单文件 EXE 时应注意保留相关声明）。
