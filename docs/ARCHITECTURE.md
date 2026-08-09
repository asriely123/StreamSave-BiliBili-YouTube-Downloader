# 架构说明

## 总览

StreamSave 是一个“本地 HTTP 服务 + 原生 WebView2 窗口”的 Windows 应用。前端负责交互，FastAPI 负责本地 API 与任务状态，yt-dlp/FFmpeg 负责媒体处理。

```mermaid
flowchart LR
    UI["index.html · WebView2"] -->|"127.0.0.1:8765 API"| API["app.py · FastAPI"]
    API --> TASK["后台下载线程与任务状态"]
    API --> THUMB["受限封面代理"]
    TASK --> DL["downloader.py · yt-dlp"]
    DL --> SITE["YouTube / Bilibili"]
    DL --> FFMPEG["imageio-ffmpeg"]
    FFMPEG --> FILE["本地媒体文件"]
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
| POST | `/api/download` | 创建后台下载任务 |
| GET | `/api/tasks/{id}` | 查询进度与错误 |
| POST | `/api/tasks/{id}/cancel` | 请求取消任务 |
| POST | `/api/select-folder` | 打开 Windows 文件夹选择器 |
| POST | `/api/open-folder` | 打开保存目录 |
| POST | `/api/shutdown` | 关闭桌面窗口和本地服务 |

## 下载层

`MediaDownloader.analyze` 使用 yt-dlp 获取元数据，并只从实际格式条目汇总分辨率。`MediaDownloader.download` 根据模式生成格式选择表达式：视频优先 MP4 视频流与 M4A 音频流，再回退到其他兼容组合；音频使用 FFmpeg 后处理器导出指定格式。

取消通过 `threading.Event` 传入进度钩子。任务状态保存在进程内字典中，不持久化到磁盘。

## 封面代理

直接在 WebView 中加载 Bilibili 图片会受到防盗链限制。后端代理只允许 `.hdslb.com`、`.biliimg.com`、`.ytimg.com` 和 `.googleusercontent.com`，设置对应 Referer，限制响应为图片且最大 10 MiB。这一白名单是安全边界，不应改为任意代理。

## 打包

`packaging/StreamSave.spec` 收集 HTML、图标、yt-dlp、WebView2/pythonnet、Uvicorn 与 FFmpeg 二进制，生成无控制台的单文件 Windows EXE。所有源码与资源路径都从 spec 所在目录计算，避免依赖开发者机器的绝对路径。

