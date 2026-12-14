# AGENTS.md

本文件适用于整个仓库。修改代码、测试、文档或打包配置时遵守以下约定。

## 架构边界

- `app.py`：本地 FastAPI 服务、CSRF/Host/Origin 安全校验、下载任务状态、原生文件夹选择、受限封面代理、单实例互斥与 WebView2 窗口生命周期。
- `downloader.py`：多形式 URL 规范化与主机白名单、yt-dlp 信息解析与短边选流、Premiere 兼容模式（原生 H.264 直出 + FFmpeg 兜底转码）、进度钩子与音频导出。
- `index.html`：Strawberry Milk 视觉体系单文件前端；不得绕过后端 URL 校验直接访问任意网络资源；图标风格保持现有极简符号体系不变。
- `packaging/StreamSave.spec`：Windows 单文件打包配置，所有路径必须相对于仓库根目录，排除无关跨平台 GUI 与开发依赖。
- `dist/StreamSave.exe`：本地构建产物（已被 `.gitignore` 忽略，不得重新纳入 Git 跟踪）；源码行为改变后应重新构建并实机验收。
- `archive/`：历史交付物，只作留档，不作为当前源码或发布依据。

## 安全不变量

- 本地服务只绑定 `127.0.0.1`（默认 `8765`，冲突时仅回退至空闲回环端口），严禁改为公网监听；关闭 `/openapi.json`、`/docs` 与 `/redoc`。
- 业务接口必须维持 `Host`、`Origin`/`Referer` 与一次性 `X-StreamSave-Token` 校验；首页 `GET /` 必须返回 `Cache-Control: no-store`。
- 支持站点必须经过 `normalize_url` / `supported_platform` 的严格主机白名单校验，不得放宽对非法协议、伪装域名、带凭据或非常规端口 URL 的拦截。
- `/api/thumbnail` 仅允许已批准的图片 CDN，必须保留 query Token 校验、逐跳重定向白名单复检、10 MiB 上限、拒绝 `image/svg+xml` 以及 `nosniff` + `CSP: sandbox` 响应头。
- 不加入绕过登录、会员、付费、地区或 DRM 的逻辑；不静默导入浏览器 Cookie。
- 文件系统操作必须使用明确路径，保留 Windows 文件名清理与目录创建逻辑；网络与下载工作不得阻塞 WebView 主线程。

## 修改流程

1. 先阅读相关源文件与 `docs/TECHNICAL.md`。
2. 保持 UI、API 和 `MediaDownloader` 的职责分离。
3. 新增站点时同步更新 URL 校验、界面文案、README、`docs/TECHNICAL.md` 与测试。
4. 新增外部请求时说明信任边界、超时、大小限制和允许的目标主机。
5. 同步更新 `docs/DEVLOG.md` 记录重要变更与关键决策；不提交 `.venv*`、`build/`、`dist/`、`__pycache__/`、`.part`、`*.pr_tmp.mp4` 或调试文件。

## 验证命令

```powershell
.\scripts\test.ps1
```

修改打包、依赖、资源路径、窗口启动或下载核心后，还必须执行：

```powershell
.\scripts\build.ps1
```

然后直接启动 `dist/StreamSave.exe`，检查独立窗口创建（无暗色闪屏）、非法链接拒绝、YouTube/Bilibili 链接与封面、普通/Premiere 兼容下载及正常退出。

## 文档规则

- 文档使用 UTF-8 Markdown，中文引号统一使用「」和『』，命令默认面向 PowerShell。
- 只记录源码能够证明的行为；不要宣称支持受限内容或保证所有清晰度始终可用。
- 测试入口以 `scripts/test.ps1` 为准，构建入口以 `scripts/build.ps1` 为准。
