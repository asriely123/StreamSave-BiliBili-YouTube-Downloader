# StreamSave · BiliBili / YouTube 本地下载器

StreamSave 是一个面向 Windows 的本地视频与音频下载工具。界面采用 Strawberry Milk 视觉风格，运行在独立的 WebView2 窗口中，不打开外部浏览器。

> 仅下载你有权保存的公开内容，并遵守平台条款、版权规则与当地法律。本项目不导入浏览器 Cookie，不绕过登录、会员、付费、地区或 DRM 限制。

## 主要功能

- **多形式链接兼容**：支持 YouTube（`youtube.com`、`youtu.be`、`shorts`、`live`、`embed`、`m.`、`music.`、`youtube-nocookie.com`）与 Bilibili（`bilibili.com`、`bilibili.tv`、`b23.tv`、`bili2233.cn`）；自动补全缺失的 `https://`，支持直接粘贴 B站 App 分享文案或裸 `BV` / `av` 号。
- **Premiere 兼容模式（H.264 / AVC）**：开启后优先零转码直出原生 H.264 + AAC 的 MP4；当所选高画质在平台仅有 AV1 / VP9 / HEVC 时，自动使用内置 FFmpeg 转码为 8-bit `yuv420p` H.264 + AAC 的标准 MP4，避免导入 Adobe Premiere Pro 时报错「使用不被支持的压缩格式 av1」。
- **音频与视频导出**：视频自动按短边归类清晰度（兼容竖屏视频）并合并音轨；支持单独导出 `MP3`、`M4A` 或 `WAV`。
- **本地桌面体验**：支持记忆上次保存目录与偏好设置、原生 Windows 目录选择器、分阶段进度展示、安全取消、B站防盗链封面代理以及单实例窗口唤醒。

## 快速开始

### 方式一：运行预构建 EXE

从 GitHub Releases 下载或通过 `.\scripts\build.ps1` 本地构建后，双击 `dist\StreamSave.exe`。程序内含 Python、yt-dlp 与 FFmpeg，无需额外配置运行环境。

> 未经商业代码签名的单文件程序可能触发 Windows「未知发布者」提示，请仅运行来自可信来源或自行构建的产物。

### 方式二：从源码运行

要求 Windows 10/11、Python 3.10+ 与 Microsoft Edge WebView2 Runtime。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

也可以直接双击 `start.bat`（首次运行自动安装依赖，依赖齐全后支持离线启动）。

## 使用说明

1. 在顶部输入框粘贴视频链接、短链、B站分享文案或 `BV` 号，点击「解析视频」。
2. 核对封面、标题、平台与时长，在右侧选择「视频」或「仅音频」。
3. 若视频需要导入 Premiere Pro 剪辑，打开「Premiere 兼容模式（H.264 / AVC）」开关；界面会实时提示当前清晰度是原生 H.264 直出还是下载后自动转码。
4. 确认保存位置后点击「开始下载」；完成后可直接通过薄荷绿结果卡片打开保存目录。

## 测试与构建

```powershell
.\scripts\test.ps1   # 运行离线单元测试与本地 API 安全测试
.\scripts\build.ps1  # 构建单文件 dist\StreamSave.exe（依赖未变可加 -SkipInstall）
```

## 项目结构

```text
.
├─ app.py                    # FastAPI 本地服务、安全鉴权、任务状态与 WebView2 生命周期
├─ downloader.py             # URL 规范化、yt-dlp 选流、Premiere H.264 转码与 FFmpeg 封装
├─ index.html                # Strawberry Milk 单文件桌面前端
├─ packaging/StreamSave.spec # 可移植 PyInstaller 打包配置
├─ scripts/                  # test.ps1 与 build.ps1
├─ tests/                    # 下载层与 API/安全测试（零额外依赖）
├─ docs/                     # TECHNICAL.md 与 DEVLOG.md
├─ LICENSE                   # MIT 开源许可
└─ archive/                  # 早期交付留档，不作为当前源码依据
```

## 已知限制与文档

- 仅面向 Windows 10/11 桌面环境；平台接口变化导致解析失败时，通常需升级 `yt-dlp` 并重新构建。
- 清晰度列表来自平台当时公开返回的格式，下载时仍可能受地区、临时链接过期或登录/会员权限影响。
- 本项目源码采用 [MIT 协议](LICENSE)，随单文件打包分发的 `yt-dlp` 与 `imageio-ffmpeg`（内置 FFmpeg）遵循各自上游开源许可，详见 [技术、安全与构建文档](docs/TECHNICAL.md)。
- 详细架构、安全边界与开发日志见：[技术、安全与构建文档](docs/TECHNICAL.md) · [开发日志](docs/DEVLOG.md) · [协作约定](AGENTS.md)。
