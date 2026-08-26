# StreamSave · BiliBili / YouTube Downloader

<p align="center">
  <img src="assets/streamsave-icon-256.png" alt="StreamSave 淡粉色视频卡片图标" width="112">
</p>

StreamSave 是一个 Windows 本地视频下载工具。粘贴 YouTube、Bilibili 或短链接后，它会读取公开视频信息与实际可用清晰度，并将视频或音频保存到本地。界面运行在独立的 WebView2 窗口中，不会打开外部浏览器。

> 仅下载你有权保存的内容，并遵守平台条款、版权规则与当地法律。本项目不会绕过登录、会员、付费或 DRM 限制。

## 功能

- 支持 `youtube.com`、`youtu.be`、`bilibili.com`、`bilibili.tv` 与 `b23.tv`
- 显示标题、作者、时长、封面和可用分辨率
- 将当前视频封面另存为 JPG、PNG 或 WebP，并沿用当前保存目录
- 默认优先保存为 Premiere Pro 可直接导入的 H.264/AAC MP4；同清晰度只有 AV1/VP9 时自动转码
- 可切换为“原始最佳编码”，跳过兼容转码并保留来源编码
- 下载视频并用 FFmpeg 自动合并最佳音轨
- 单独导出 MP3、M4A 或 WAV
- 显示下载大小、速度、剩余时间和进度
- 支持选择保存目录、取消任务及打开下载文件夹
- Bilibili 封面通过受限的本地代理加载与导出，兼容图片 CDN 防盗链
- 重复启动时唤醒现有窗口，关闭窗口时结束本地服务
- 淡粉色单窗口界面，宽屏并列显示视频预览与保存设置，窄屏自动切换为单列

## 直接使用

下载或克隆仓库后，双击 [dist/StreamSave.exe](dist/StreamSave.exe)。预构建版本内含 Python、yt-dlp 和 FFmpeg，无需额外安装 Python。

Windows 可能因文件未使用商业代码签名证书而显示“未知发布者”。请只运行来自本仓库或可信发布页的文件，并在需要时核对文件哈希。

## 从源码运行

要求 Windows 10/11、Python 3.10+ 和 Microsoft Edge WebView2 Runtime。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

也可以双击 `start.bat`。首次运行会创建 `.venv` 并安装依赖。

## 测试与构建

```powershell
.\scripts\test.ps1
.\scripts\build.ps1
```

构建产物写入 `dist/StreamSave.exe`。PyInstaller 中间文件写入被 Git 忽略的 `build/`。

应用图标的可编辑母版是 `assets/streamsave-icon.svg`。修改母版后先执行以下命令生成预览 PNG 与多尺寸 Windows ICO，再重新构建 EXE：

```powershell
.\scripts\generate-icon.ps1
.\scripts\build.ps1 -SkipInstall
```

## 项目结构

```text
.
├─ app.py                    # FastAPI、本地任务状态和 WebView2 生命周期
├─ downloader.py             # yt-dlp 解析、格式选择与 FFmpeg 后处理
├─ index.html                # 独立窗口中的前端界面
├─ assets/                   # 应用图标 SVG 母版与 PNG 预览
├─ packaging/StreamSave.spec # 可移植的 PyInstaller 配置
├─ scripts/                  # 测试、图标生成与构建脚本
├─ tests/                    # 单元测试
├─ docs/                     # 使用、架构、开发与安全文档
├─ dist/StreamSave.exe       # 当前预构建 Windows 程序
└─ archive/                  # 早期交付压缩包，仅用于留档
```

## 文档

- [使用指南](docs/USER_GUIDE.md)
- [架构说明](docs/ARCHITECTURE.md)
- [开发与构建](docs/DEVELOPMENT.md)
- [安全边界与限制](docs/SECURITY.md)
- [变更日志](CHANGELOG.md)
- [协作约定](AGENTS.md)

## 已知限制

- 仅面向 Windows 桌面环境。
- 平台接口会变化；解析失败时通常需要更新 `yt-dlp` 并重新构建。
- 解析时列出的清晰度来自平台当时实际返回的格式，但下载时仍可能因链接过期、地区、登录或会员权限而失败或回退。
- H.264 兼容模式需要在来源没有同清晰度 H.264 时重新编码视频，因此会增加处理时间和 CPU 占用；原始最佳编码可能无法被部分剪辑软件直接导入。
- 当前版本不导入浏览器 Cookie，也不处理需要账号、会员或付费权限的内容。

## 技术栈

Python、FastAPI、Uvicorn、pywebview/WebView2、yt-dlp、imageio-ffmpeg、PyInstaller。
