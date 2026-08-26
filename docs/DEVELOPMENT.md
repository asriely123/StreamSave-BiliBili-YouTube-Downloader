# 开发与构建

## 环境要求

- Windows 10/11
- Python 3.10 或更高版本
- Microsoft Edge WebView2 Runtime
- 用于安装依赖的网络连接

## 创建开发环境

```powershell
git clone https://github.com/asriely123/StreamSave-BiliBili-YouTube-Downloader.git
cd StreamSave-BiliBili-YouTube-Downloader
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 运行源码

```powershell
.\.venv\Scripts\python.exe app.py
```

应用会绑定 `127.0.0.1:8765`。开发时确保该端口未被其他程序占用。

## 测试

```powershell
.\scripts\test.ps1
```

当前单元测试覆盖 YouTube/Bilibili URL 白名单、恶意相似域名拒绝、时长与字节格式化、视频编码识别与格式选择、H.264 跳过/转码/扩展名处理、窗口版终端进度禁用，以及封面 CDN 白名单、文件名清理、同名保护和 JPG/PNG/WebP 真实转换。媒体与封面转换测试会真实调用 `imageio-ffmpeg` 提供的 FFmpeg。涉及站点解析或窗口生命周期的修改还需要手动或集成测试。

自动化或受限环境可显式指定已有 Python；该解释器需要能够导入项目依赖：

```powershell
.\scripts\test.ps1 -PythonPath C:\path\to\python.exe
```

## 构建 EXE

```powershell
.\scripts\build.ps1
```

脚本会：

1. 创建 `.venv-build`；
2. 安装 `requirements-build.txt`；
3. 使用 `packaging/StreamSave.spec`；
4. 将成品写入 `dist/StreamSave.exe`。

依赖已安装且未变化时可使用：

```powershell
.\scripts\build.ps1 -SkipInstall
```

构建脚本同样接受 `-PythonPath`。测试、依赖安装或 PyInstaller 返回失败时，脚本会以非零状态终止。

## 更新应用图标

图标的唯一可编辑来源是 `assets/streamsave-icon.svg`。生成脚本使用本机 Microsoft Edge 将母版分别渲染为 16、24、32、48、64、128 与 256 px，并写入 `streamsave.ico`；同时保留 256 px PNG 供文档预览。

```powershell
.\scripts\generate-icon.ps1
```

修改图标后必须重新执行完整 EXE 构建。不要手工编辑 `streamsave.ico` 或 `dist/StreamSave.exe`。

## 发布前检查

1. 运行单元测试。
2. 从干净路径执行完整构建。
3. 直接启动 `dist/StreamSave.exe`，确认存在 Windows 原生窗口。
4. 测试非法 URL、一个 YouTube 视频、一个 Bilibili 视频及 B站封面。
5. 分别导出 JPG、PNG 与 WebP 封面，确认格式正确且同名文件不会被覆盖。
6. 用默认 H.264 兼容模式下载一个来源为 H.264 的视频，确认不会重复转码。
7. 用 H.264 兼容模式处理一个 AV1/VP9 来源，确认界面显示转换进度，最终文件为 H.264/AAC MP4 且可以导入目标剪辑软件。
8. 测试原始最佳编码、音频模式、取消、目录选择和退出。
9. 记录 EXE 大小与 SHA-256：

```powershell
Get-Item .\dist\StreamSave.exe | Select-Object Length, LastWriteTime
Get-FileHash .\dist\StreamSave.exe -Algorithm SHA256
```

## 依赖更新

站点解析问题优先通过升级 yt-dlp 解决。升级后必须重新运行单元测试、真实链接解析和完整 EXE 构建。不要在没有回归验证的情况下仅替换 `dist/StreamSave.exe`。
