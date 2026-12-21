# OfferPilot

OfferPilot 是一个本地运行的 AI 求职助手单仓库项目，包含 FastAPI 后端、Vite + React SPA 前端和 Electron 桌面壳。当前能力覆盖简历文件上传与预览、模型供应商和模型选择配置、AI 同步/流式对话、聊天附件上传与文件库复用、LangGraph checkpoint 会话恢复，以及 Windows/Linux 桌面安装包构建。

## 项目结构

```text
OfferPilot/
├── backend/   # FastAPI API、Agent、数据库、简历解析、pytest 测试
├── frontend/  # Vite + React Web UI、SSE 聊天、简历和设置页面
├── electron/  # Electron 桌面壳、托管进程、资源 staging、安装包构建
├── docs/      # 跨项目技术文档
└── LICENSE
```

三个子项目目前保持依赖和命令独立：

- `backend/` 使用 Python `>=3.13` 和 `uv`。
- `frontend/` 使用 Node.js 22、pnpm 12.15.0、Vite、React 19 和 React Router。
- `electron/` 使用 Node.js 22、pnpm 12.15.0、Electron、Vite、Electron Builder。

## 核心功能

- 简历管理：上传解析、替换解析、列表、详情、删除和原文件预览；支持 PDF、DOCX、PNG、JPG、JPEG。解析任务在后端后台运行，前端路由切换不会中断已开始的解析。
- 模型配置：维护模型供应商、API Key、Base URL 和具体模型选择；响应不回显 API Key 明文。
- AI 对话：提供 `/ai/chat` 同步对话和 `/ai/chat/stream` SSE 流式对话，支持文本、图片、PDF、DOCX 和常见文本文件附件。
- 文件库：前端新增“文件库”页面，后端提供 `/ai/files` 系列接口，可查看历史聊天附件并在不同会话中复用。
- Agent 运行：基于 LangChain/LangGraph，支持工具调用、原生异步用户输入与重试，以及数据库 checkpoint。
- 桌面运行：Electron 开发模式自动启动后端和前端，打包后从 Electron resources 启动本地服务。

## 环境要求

- Python `>=3.13`
- `uv`
- Node.js 22 和 pnpm 12.15.0
- Windows x64 或 Linux x64 原生安装包构建需要 Electron Builder 与后端 PyInstaller 打包依赖

后端默认使用 SQLite，不需要额外数据库服务。PostgreSQL 配置已预留，可在 `backend/config.yaml` 中启用。

## 本地开发

### 1. 启动后端

```sh
cd backend
uv sync
uv run python run_server.py --reload --host 127.0.0.1 --port 8080
```

后端默认读取 `backend/config.yaml`。如果需要新建本地配置，可参考 `backend/config.example.yaml`。默认 SQLite 数据库位于 `backend/data/offer_pilot.db`，简历文件位于 `backend/data/resumes`，聊天附件文件位于 `backend/data/chat_files`。

启动后可访问：

- API 探活：`http://127.0.0.1:8080/health`
- Swagger 文档：`http://127.0.0.1:8080/docs`
- OpenAPI JSON：`http://127.0.0.1:8080/openapi.json`

如果已经构建 `frontend/dist`，FastAPI 也会在 `http://127.0.0.1:8080/` 提供 React 页面和深层路由回退。

### 2. 启动前端

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm run dev
```

前端默认使用当前页面同源相对路径；未设置 `VITE_API_URL` 时，Vite 开发服务器会把 API 代理到 `VITE_API_PROXY_TARGET`，默认是 `http://127.0.0.1:8080`。本地访问地址通常是 `http://127.0.0.1:3000`。

### 3. 启动 Electron 桌面壳

```sh
cd electron
pnpm install --frozen-lockfile
pnpm run dev
```

Electron 开发模式会自动查找相邻的 `backend/` 和 `frontend/`，选择可用 localhost 端口启动两个子进程，并把后端 API 地址注入给前端。

如果子项目不在默认位置，可设置：

```sh
OFFER_PILOT_BACKEND_DIR=/path/to/backend
OFFER_PILOT_FRONTEND_DIR=/path/to/frontend
```

PowerShell 示例：

```powershell
$env:OFFER_PILOT_BACKEND_DIR="C:\projects\OfferPilot\backend"
$env:OFFER_PILOT_FRONTEND_DIR="C:\projects\OfferPilot\frontend"
pnpm run dev
```

## 常用命令

后端：

```sh
cd backend
uv sync
uv run pytest
uv run pytest tests/unit/test_ai_api.py
uv run pytest tests/unit/test_resume_api.py
```

前端：

```sh
cd frontend
pnpm run lint
pnpm run build
```

Electron：

```sh
cd electron
pnpm run lint
pnpm run build:electron
pnpm run build
```

在 `electron/` 目录运行 `pnpm run build` 会依次构建前端、用 PyInstaller 打包后端、构建 Electron，并根据当前宿主系统生成 Windows x64 NSIS 或 Linux x64 AppImage、deb 安装包。也可明确运行 `pnpm run build:win` 或 `pnpm run build:linux`；构建要求对应系统的 x64 主机。生产版由 FastAPI 同时提供 API 和 React SPA。

Linux 正式产物在 Ubuntu 22.04 构建，并在 Ubuntu 22.04、24.04 验证。系统构建依赖、安装、校验及故障排查见 [Electron 文档](electron/README.md)。

## 桌面发布

`.github/workflows/build-windows-release.yml` 中的 `Release` 工作流统一管理两个平台：

1. 从 `main` 手动运行 `bump-patch`、`bump-minor` 或 `bump-major`。
2. 检查并合并生成的 `release/vX.Y.Z` Pull Request。
3. 合并后创建不可变的 `vX.Y.Z` 标签，并行构建 Windows、Linux，在两个 Ubuntu 版本验证 Linux 安装包。
4. 全部必要检查通过后，将完整资产上传草稿 Release，再公开发布并自动生成说明。

版本升级会同步根项目、前端、Electron 和双语侧边栏的 `nav.version` 字段，侧栏在品牌名旁单独显示 `vX.Y.Z`。pnpm 锁文件固定依赖，没有需要随应用升级的版本字段；后端包版本独立维护。

发布资产为 `OfferPilot-Windows-x64-vX.Y.Z.exe`、`OfferPilot-Linux-x64-vX.Y.Z.AppImage`、`OfferPilot-Linux-x64-vX.Y.Z.deb` 和 Linux 的 `.sha256` 校验文件。使用 `build-windows` 或 `build-linux`，输入不带 `v` 的已有版本号，可替换已公开 Release 的单平台资产；使用 `build-all` 恢复未发布或草稿状态的版本。构建日志、成功产物及失败时已有的安装包在 Actions 中保留 14 天。

缺少 pnpm 发布工具或 Linux 构建支持的旧标签会明确报错，需要发布新版本，已有标签保持不变。

## 运行配置

后端主要配置项位于 `backend/config.example.yaml`：

- `database`：默认 SQLite，路径 `./data/offer_pilot.db`；可切换 PostgreSQL。
- `resume_upload_dir`：默认 `./data/resumes`。
- `chat_file_upload_dir`：默认 `./data/chat_files`，用于 AI 对话附件和文件库。
- `cors`：本地开发默认允许跨域。
- 省略 `exa_api_key` 或设为 `null` 时，应用会在首次搜索或读取网页时连接 Exa MCP。启动和普通聊天不依赖 Exa，连接失败后下次调用会重试，无需重启。
- 配置 `exa_api_key` 后，应用通过 Exa SDK 搜索、读取网页和查找相似网页。SDK 读取未缓存的网址时会尝试抓取，指定 `livecrawl=true` 可请求刷新。
- 两种模式都向模型提供 `web_search` 和 `web_fetch`。批量读取会保留成功来源并逐条报告失败，全部失败时工具显示错误。网页读取失败后，已发现的 MCP 工具仍可继续使用。
- `web_search`、`model_call_retry_attempts`、`graph_recursion_limit`、`context_compaction` 和 `debug` 用于配置 Agent 工具、重试、LangGraph 递归上限、上下文压缩和调试。模型设置按连接和模型显示生效容量及来源，可手动覆盖或刷新。手动设置、YAML 和供应商探测结果缺失的容量字段按实际内置供应商和完整模型 ID 从 [Models.dev 目录](backend/docs/model-catalog.md) 补齐。自定义网关的目录偏好只影响搜索。Supervisor 可跟随当前模型或使用单独的摘要模型。默认在可用输入预算的 85% 暂停推理，生成一份完整交接摘要。压缩后必须低于压缩前实际请求的 20% 和固定开销加 2,000 Token 两者中的较大值，同时低于原请求和触发线。将鼠标悬停在思考强度旁的圆环上，或用 Tab 聚焦、在触屏上点按，可查看预计占用并选择“立即压缩”。也可单独发送 `/compact`，原始历史和待发送附件会保留。已有 SQLite 和 PostgreSQL 数据库在启动时自动添加可空字段。 [Supervisor 上下文压缩说明](backend/docs/context-compaction.md)

前端和静态托管运行时配置：

- `VITE_API_URL`：构建期指定后端 API 基础地址；不设置时使用同源相对路径。
- `VITE_API_PROXY_TARGET`：Vite 开发服务器的 API 代理目标，默认 `http://127.0.0.1:8080`。
- `window.offerPilotRuntime.apiBaseUrl`：Electron preload 注入的运行时覆盖地址；同一桥接还提供 `platform`，以及 Windows/Linux 上用于自绘窗口按钮的 `windowControls`。
- `OFFER_PILOT_FRONTEND_DIST`：FastAPI 前端目录覆盖路径，默认查找仓库中的 `frontend/dist`；Electron 生产版通过 `--frontend-dist` 传入 `resources/frontend`。

Electron 打包后会从 `~/.offerpilot/config.yaml` 读取后端配置；首次启动时如果该文件不存在，会在 `~/.offerpilot` 下创建默认配置、SQLite 数据库目录、简历上传目录和后端运行时日志目录。托管进程 stdout/stderr 日志仍写入 Electron `userData/logs`。

可通过 `OFFER_PILOT_RUNTIME_DIR` 指定独立运行目录，同时隔离后端数据和 Electron 用户数据；默认目录保持不变。

终端输出和新日志统一使用 UTF-8。Python 开发、打包运行及构建子进程固定设置
`PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8:backslashreplace` 和
`PYTHONUNBUFFERED=1`，后端入口也会配置可用的标准输出和错误输出流。
已有日志若包含非法 UTF-8，会原样归档为 `.legacy-<id>` 后新建日志；无法解码的
外部字节以 `[encoding-error: source]` 和 `\xNN` 转义形式保留，不猜测转码或改写历史文本。

Electron 开发启动器会解码并转发原生日志。主进程重建会重启桌面进程，preload
更新保留当前进程。关闭开发服务或按 Ctrl+C 时，启动器先通过内部 IPC 请求正常退出，
等待最多 3 秒后再强制清理进程树。进程已退出时不再重复报错，真正的清理失败会报告
PID、操作和退出码。这些机制不修改系统全局编码或 GPU 配置，AMD/Chromium 错误仍会显示。
Electron 图形进程以可见方式启动，隐藏启动仅用于后台辅助进程。

## API 概览

- `/resumes`：简历上传解析、列表、详情、替换解析、删除和预览。
- `/model-providers`：模型供应商配置 CRUD。
- `/model-selections`：模型选择配置 CRUD。
- `/ai/chat`：同步 AI 对话。
- `/ai/chat/stream`：SSE 流式 AI 对话。
- `/ai/files`：聊天附件文件库列表、详情和原文件查看。

AI 对话流式事件包括 `thread`、`token`、`tool_start`、`tool_progress`、`tool_end`、`tool_error`、`input_required`、`input_resolved`、`run_status`、`snapshot`、`final`、`error`。前端也支持展示 `reasoning` 类型事件。`thread` 事件会额外返回 `resolved_attachments`、`attachment_count` 和 `requires_image_input`，用于前端回填正式文件 ID，并在图片模式附件线程切换到仅文本模型时展示非阻塞提示。

简历上传和替换接口使用 `text/event-stream` 返回解析进度，事件包括 `resume`、`progress`、`model_error`、`final`、`error`，请求必须携带 `selection_id`。SSE 连接断开不代表解析取消，最终结果以列表/详情接口持久化的解析状态为准。

聊天由 `ChatRunManager` 执行，通过 `POST /ai/chat/runs` 提交、`GET /ai/chat/runs/{run_id}/events` 订阅或重连。收到 `input_required` 后，通过 `POST /ai/chat/runs/{run_id}/inputs/{request_id}` 回答，原协程继续执行。旧版 query/retry 命令返回 410。断开订阅不会取消执行；主动停止通过运行的 cancel 接口执行。

`query` 工具接收 `question`、必填的 `selection_mode`（`single` 或 `multiple`）以及
`options: [{id, label, description}]`。每次至少两个选项、ID 唯一、首项为推荐项，数量无固定上限。
回答示例为 `{"answer":{"selected_option_ids":["revise"],"free_text":null,"note":"优先修改最近的经历"}}`；
错误重试仍使用 `{"answer":{"type":"retry"}}`。单选允许选择一项或仅提交非空手填答案；
多选允许选择一至全部选项、仅手填，或将勾选与手填组合。补充说明 `note` 独立可选，不能单独作为答案。
空答案、未知或重复 ID、单选数量超限及单选与手填混用返回 422。服务端按原选项顺序规范化答案，
同一答案重复提交返回 200，冲突返回 409。刷新或 SSE 重连会恢复待答问题的模式和全部选项。
旧三选一历史记录仍可读取，新调用和回答不再接受旧格式；无需数据库迁移，也不恢复升级前未完成的运行。

## Supervisor 分析工具

聊天支持使用当前会话模型调用简历和岗位分析。简历分析接受已有简历 ID，或将文件库中的
PDF、DOCX、PNG、JPG、JPEG 文件复制为新简历；岗位分析接受 JD 文本、来源 URL 和图片文件 ID。
分析结果保存在简历库和岗位分析页，聊天工具卡片显示进度、模型重试、错误和详情链接。
全局 `/analysis/events` 订阅让列表、详情在任务更新和断线重连后自动刷新。

离开聊天页或断开连接不会停止分析；主动停止聊天会取消该轮尚未完成的分析，记录以失败状态
结束并注明已取消。再次请求分析正在处理的简历会返回现有记录链接，保留原任务。
后端重启将遗留的处理中记录标为失败，已完成结果继续保留。无需数据库迁移或新增配置，
事件载荷与生命周期见[聊天运行协议](backend/docs/chat-runs.md)。

## 开发约定

- 根目录 `AGENTS.md` 描述总仓库规则；进入具体子项目后继续遵守对应子目录的 `AGENTS.md`。
- 后端接口或 schema 变化时，同步更新前端 `app/lib/api/` 类型和调用。
- SSE 协议变化时，同步更新后端事件输出、前端 `useChatStream()` 和相关 UI。
- 打包或资源目录变化时，同步更新 Electron scripts、Electron README 和本文件。
- 不要提交真实密钥、本地配置、数据库、日志、依赖目录或构建产物。

## 许可证

见 `LICENSE`。


## 响应式工作区

网页与桌面客户端共用黑白视觉，设置中的“外观”支持浅色、深色和跟随系统。
桌面将历史对话合并到主侧栏，平板使用图标栏，窄屏使用底部导航。
简历库支持搜索、状态筛选和排序；宽屏详情可并排查看原件与解析，
手机待回答问题使用独立面板并保留草稿。

Electron 默认窗口为 1280×820，最小为 640×560；Windows/Linux 上由前端自绘随主题变化的窗口按钮，
preload 仅新增窄口径的 `windowControls` 包装函数，后端 API、SSE 协议及打包目标保持兼容。
参见 [前端设计规范](frontend/DESIGN.md)。
