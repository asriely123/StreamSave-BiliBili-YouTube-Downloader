# 架构说明

## 总览

StreamSave 是一个“本地 HTTP 服务 + 原生 WebView2 窗口”的 Windows 应用。前端负责交互，FastAPI 负责本地 API 与任务状态，yt-dlp/FFmpeg 负责媒体处理。

```mermaid
flowchart LR
    UI["index.html · WebView2"] -->|"127.0.0.1:8765 API"| API["app.py · FastAPI"]
    API --> TASK["后台下载线程与任务状态"]
    API --> THUMB["受限封面读取与格式导出"]
    TASK --> DL["downloader.py · yt-dlp"]
    DL --> SITE["YouTube / Bilibili"]
    DL --> FFMPEG["imageio-ffmpeg"]
    FFMPEG --> FILE["本地媒体文件"]
    THUMB --> FFMPEG
```

## 启动生命周期

1. `app.py` 检查 `127.0.0.1:8765` 是否已有 StreamSave 实例。
2. 若已有实例，尝试恢复并聚焦标题为 `StreamSave` 的窗口后退出新进程。
3. 否则在后台线程启动 Uvicorn，绑定本机回环地址。
4. 服务就绪后，在主线程创建 pywebview `edgechromium` 窗口。
5. 窗口关闭时设置 Uvicorn 的 `should_exit`，并等待服务线程结束。

## API

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/` | 返回 `index.html` |
| POST | `/api/analyze` | 校验链接并读取视频信息与格式 |
| GET | `/api/thumbnail` | 代理受信任 CDN 上的封面 |
| POST | `/api/export-thumbnail` | 将受信任封面转换为 JPG、PNG 或 WebP 并保存到本地 |
| POST | `/api/download` | 创建后台下载任务 |
| GET | `/api/tasks/{id}` | 查询进度与错误 |
| POST | `/api/tasks/{id}/cancel` | 请求取消任务 |
| POST | `/api/select-folder` | 打开 Windows 文件夹选择器 |
| POST | `/api/open-folder` | 打开保存目录 |
| POST | `/api/shutdown` | 关闭桌面窗口和本地服务 |

## 前端

`index.html` 是不依赖外部前端资源的单文件界面。页面使用统一的淡粉色设计 Token，并在宽屏中并列展示视频预览与保存设置；宽度不足时按任务顺序折叠为单列。链接解析、文件夹选择、下载和退出仍只通过本地 API 完成，前端不会绕过后端白名单直接请求任意网络地址。

解析成功后，封面格式选择与导出操作会出现在预览卡片内；导出只设置自身的忙碌和结果状态，并沿用当前保存目录。视频模式还会显示编码策略选择，默认值为“H.264 · Premiere 兼容”，音频模式隐藏该字段。下载请求开始时会一次性提交模式、清晰度、编码策略与输出目录；任务进行期间这些控件都会锁定，任务结束后恢复。进度条与状态提示使用同一份任务状态，不额外维护第二套进度来源。

## 下载层

`MediaDownloader.analyze` 使用 yt-dlp 获取元数据，并只从实际格式条目汇总分辨率。`MediaDownloader.download` 根据模式和编码策略生成格式选择表达式：

- “H.264 · Premiere 兼容”先选择同清晰度的 H.264 MP4；没有时仍优先保留所选清晰度，下载来源提供的 AV1/VP9 等视频，再用内置 FFmpeg 转为 H.264、AAC、`yuv420p` MP4。
- “原始最佳编码”沿用原有策略，优先 MP4 视频流与 M4A 音频流，再回退到其他可用组合，不进行兼容转码。
- 音频模式使用 FFmpeg 后处理器导出指定格式，不显示也不读取视频编码策略。

兼容后处理器在 yt-dlp 完成合并和移动后运行。它先检查最终视频流编码，已经是 `avc1`/`avc3`/`h264` 时直接结束；其他编码写入同目录临时 MP4，成功后原子替换来源文件，失败或取消时保留原文件并删除临时转码文件。非 MP4 来源会改用 `.mp4` 扩展名，且不会覆盖同名文件。

取消通过 `threading.Event` 同时传入 yt-dlp 进度钩子和兼容后处理器。转码阶段通过 FFmpeg `-progress` 回传单独进度，仍映射到同一任务状态。任务状态保存在进程内字典中，不持久化到磁盘。

## 封面读取与导出

直接在 WebView 中加载 Bilibili 图片会受到防盗链限制。后端统一读取函数只允许 `.hdslb.com`、`.biliimg.com`、`.ytimg.com` 和 `.googleusercontent.com`，将请求升级为 HTTPS，设置对应 Referer，并在跳转后再次验证主机；响应必须是图片、最大 10 MiB，读取超时为 15 秒。这一白名单是预览与导出的共同安全边界，不应改为任意代理。

`/api/export-thumbnail` 使用统一读取结果和内置 FFmpeg 生成 JPG、PNG 或 WebP。输出标题经过 Windows 文件名清理，最长保留 140 个字符；路径冲突时自动递增序号，不覆盖已有文件。转换在 FastAPI 工作线程中进行，最长 60 秒，不接触 WebView 主线程。

## 打包

`packaging/StreamSave.spec` 收集 HTML、图标、yt-dlp、WebView2/pythonnet、Uvicorn 与 FFmpeg 二进制，生成无控制台的单文件 Windows EXE。所有源码与资源路径都从 spec 所在目录计算，避免依赖开发者机器的绝对路径。

`assets/streamsave-icon.svg` 是应用图标母版，`scripts/generate-icon.ps1` 负责生成 256 px 文档预览和包含多尺寸 PNG 图层的 `streamsave.ico`。PyInstaller 只读取生成后的 ICO；图标或前端变化后都要重新构建 `dist/StreamSave.exe`。
