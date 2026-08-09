# AGENTS.md

本文件适用于整个仓库。修改代码、测试、文档或打包配置时遵守以下约定。

## 架构边界

- `app.py`：本地 FastAPI API、下载任务状态、文件夹操作、封面代理及 WebView2 窗口生命周期。
- `downloader.py`：站点识别、yt-dlp 信息解析、格式选择、进度钩子与 FFmpeg 后处理。
- `index.html`：单文件前端；不得绕过后端 URL 校验直接访问任意网络资源。
- `packaging/StreamSave.spec`：Windows 单文件打包配置，必须保持路径相对于仓库根目录。
- `dist/StreamSave.exe`：构建产物，不得手工修改；源码行为改变后应重新构建并验收。
- `archive/`：历史交付物，只作留档，不作为当前源码或发布依据。

## 安全不变量

- 本地服务只绑定 `127.0.0.1:8765`，不得改为公网监听，除非任务明确要求并完成安全评审。
- 支持站点必须经过 `supported_platform` / `is_supported_url` 的主机白名单校验。
- `/api/thumbnail` 只能代理已批准的图片 CDN 后缀，禁止放宽为任意 URL，避免 SSRF。
- 不加入绕过登录、会员、付费、地区或 DRM 的逻辑；不静默导入浏览器 Cookie。
- 文件系统操作必须使用明确路径；保留 Windows 文件名清理与下载目录创建逻辑。
- 网络和下载工作不得阻塞 WebView 主线程。

## 修改流程

1. 先阅读相关源文件与 `docs/ARCHITECTURE.md`。
2. 保持 UI、API 和 `MediaDownloader` 的职责分离。
3. 新增站点时同时更新 URL 校验、界面文案、README、使用指南与测试。
4. 新增外部请求时说明信任边界、超时、大小限制和允许的目标主机。
5. 不提交 `.venv*`、`build/`、`__pycache__/`、`.part` 或调试文件。

## 验证命令

```powershell
.\scripts\test.ps1
```

修改打包、依赖、资源路径、窗口启动或下载核心后，还必须执行：

```powershell
.\scripts\build.ps1
```

然后直接启动 `dist/StreamSave.exe`，至少检查独立窗口创建、非法链接拒绝、一个 YouTube 链接、一个 Bilibili 链接、B站封面和正常退出。

## 文档规则

- 文档使用 UTF-8 Markdown，命令默认面向 PowerShell。
- 只记录源码能够证明的行为；不要宣称支持受限内容或保证所有清晰度始终可用。
- 构建入口以 `scripts/build.ps1` 为准，测试入口以 `scripts/test.ps1` 为准。

