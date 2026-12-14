# 开发日志

记录 StreamSave 的重要演进事项、关键技术决策与后续关注点。

## 2026-12-14 · 系统性安全加固、Premiere 兼容模式与 Strawberry Milk 界面重做

### 已完成事项

1. **后端安全与生命周期加固（`app.py`）**
   - 修复封面代理 `/api/thumbnail` 默认自动跟随重定向可能绕过白名单的 SSRF 风险，改用逐跳校验重定向处理程序，屏蔽 `image/svg+xml` 并附加 `nosniff` 与 `CSP: sandbox`。
   - 关闭 `/openapi.json`，引入启动随机 Token（经 `no-store` 首页 `<meta>` 注入）与 `Host` / `Origin` / `Referer` 校验，阻断本机跨站请求。
   - 改用 Windows 命名互斥锁 + `instance.json` + `/api/focus` 实现精准单实例唤醒；`8765` 端口被占时自动回退空闲回环端口；本机探针绕过系统 HTTP 代理；启动失败即时弹窗并写入滚动日志。
   - 将冷启动外部 PowerShell 的 WinForms 目录选择框替换为 WinForms STA 线程调度的 `pywebview` 原生 `IFileDialog`。
   - 全链路绑定 `streamsave.ico`：打包内置 `streamsave.ico`，设置 `AppUserModelID`、`webview.start(..., icon=...)`、Win32 `WM_SETICON`（大/小图标）、右下角 WinForms `NotifyIcon` 托盘图标及 `/favicon.ico`，统一任务栏、任务管理器、窗口与右下角系统托盘图标。
2. **下载引擎升级、链接多形式兼容与 Premiere 兼容模式（`downloader.py`、`app.py`）**
   - 新增 `normalize_url()`：兼容缺失 `https://`、各类 YouTube/Bilibili 变体域名与路径、带/不带空格的 B站分享文案以及裸 `BV`/`av` 号，同时保持严格主机白名单。
   - 新增 **Premiere 兼容模式（H.264 / AVC）**：采用「优先原生 `avc1 + mp4a` 零转码直出，无原生流或探测非 8-bit `yuv420p` H.264 + AAC 时自动调用内置 FFmpeg 转码」两级策略，支持实时转码进度与取消中断。
   - 修复竖屏分辨率误报（改用短边 `min(width, height)`）、双流下载进度条倒退、同视频换画质/模式被 `overwrites=False` 静默跳过、参数未校验与 `TaskState` 多线程撕裂问题。
3. **前端重构与 Strawberry Milk UI 重做（`index.html`、`app.py`）**
   - 严格按 `strawberry-milk` 设计规范重构前端（淡粉环境、白卡、墨紫文字、粉色交互渐变、薄荷绿成功态与玫红错误态，同步窗口初色 `#FFF5F9`，保留原有符号图标体系），接入 Premiere 开关及状态提示与偏好持久化。
   - 修复路径含「默认」触发目录回退 Bug、轮询失败锁死界面、非 JSON 报错崩溃、Toast 定时器踩踏、重复校验报错与暴露 `127.0.0.1` 的原生 `confirm()` 弹窗。
4. **测试、打包与文档收官（`tests/`、`packaging/`、`scripts/`、`docs/`）**
   - 离线测试从 4 项扩充至 25 项（覆盖下载层与全部 FastAPI 安全/业务路由），零新增测试依赖。
   - `requirements.txt` 去除 `uvicorn[standard]` 冗余扩展，`StreamSave.spec` 排除无关跨平台 GUI 与开发模块；修复 `start.bat` 断网启动问题与脚本 `python` 回退。
   - 将 `dist/` 移出 Git 跟踪并清理空目录 `.github/`；合并冗余旧文档为 `docs/TECHNICAL.md`，补充 `LICENSE` 与本开发日志，全仓统一中文引号为「」和『』。

### 关键技术决策

- **为何 Premiere 兼容模式采用「两级策略」而非纯格式回退或无脑全转码**：YouTube 2K/4K 与部分 B站视频在平台无原生 H.264，纯回退要么悄悄降画质要么产出 AV1 仍无法导入 PR；全转码则拖慢本就有原生 H.264 的 1080p 视频。两级策略 + FFmpeg 产物探针兼顾速度、画质与 100% 兼容性。
- **为何用标准库 ASGI 测试替代 `TestClient`**：运行时 `.venv` 未安装 `httpx`，直接调用 ASGI 应用避免引入额外测试依赖，保证 `scripts/test.ps1` 在干净环境开箱即用。
- **为何将 `dist/StreamSave.exe` 移出 Git 跟踪**：单文件 EXE 体积约 50–60 MB，随代码每次改动提交会导致仓库历史急剧膨胀；改为本地按需构建 + GitHub Actions / Releases 分发更可持续。

### 未完成 / 后续可选方向

- 结合用户反馈按需支持批量下载队列或播放列表选择（当前明确保持 `noplaylist=True` 单视频聚焦定位）。
- 如需面向公众大规模分发 EXE，可后续接入代码签名与自动化 Release 标签发布流程。
