# OfferPilot

[English](README.md) · [简体中文](README.zh-CN.md)

OfferPilot is a locally hosted AI job-search assistant monorepo with a
FastAPI backend, a Vite + React SPA frontend, and an Electron desktop shell.
It supports resume upload and preview, model-provider and model-selection
configuration, synchronous and streaming AI conversations, reusable chat
attachments, LangGraph checkpoint recovery, and Windows/Linux desktop packaging.

## Responsive workspace

The shared web/desktop UI keeps a black-and-white palette and supports light,
dark, and system appearance in Settings → Appearance. Desktop navigation includes
conversation history; tablets use an icon rail, and narrow windows use bottom
navigation. Resume search, status filters, side-by-side document analysis, and
mobile answer panels share the same API and streaming state.

See [the frontend design specification](frontend/DESIGN.md). Electron opens at
1280×820, can resize to 640×560, and draws its own theme-aware window buttons
on Windows/Linux through a narrow preload `windowControls` bridge.

## Project structure

```text
OfferPilot/
├── backend/   # FastAPI APIs, Agents, database, resume parsing, pytest tests
├── frontend/  # Vite + React web UI, SSE chat, resume and settings pages
├── electron/  # Electron shell, managed processes, resource staging, packaging
├── docs/      # Cross-project technical documentation
└── LICENSE
```

The three subprojects keep their dependencies and commands independent:

- `backend/` uses Python `>=3.13` and `uv`.
- `frontend/` uses Node.js 22, pnpm 12.15.0, Vite, React 19, and React Router.
- `electron/` uses Node.js 22, pnpm 12.15.0, Electron, Vite, and Electron Builder.

## Core features

- Resume management: upload, parse, replace, list, inspect, delete, and
  preview original files. PDF, DOCX, PNG, JPG, and JPEG are supported.
  Parsing runs in the backend so changing frontend routes does not cancel a
  task that has already started.
- Model configuration: manage providers, API keys, base URLs, and model
  selections without returning API keys in plaintext. OpenAI and OpenAI
  Compatible models can select automatic, Responses,
  or Chat Completions protocol; provider-specific thinking controls and advanced
  request-body parameters are stored per model. A chat can temporarily override
  the thinking value for subsequent runs without changing the saved default.
  Saving a model with the provider default selected or an empty thinking budget
  stores `thinking: null`, clearing provider-specific thinking settings. An explicit
  budget of `0` is preserved for Google models.
  Model and provider capabilities vary; unsupported parameters return the
  provider error. Structured extraction uses the provider's default temperature
  unless a temperature is explicitly supplied in advanced parameters.
  Advanced parameters must not contain credentials (including provider-specific
  API-key, token, password, and client-secret aliases at any nesting level,
  in camelCase or separated forms) or fields controlled by the application.
  Invalid advanced parameters are rejected with HTTP 422 without saving or
  returning credential values. Existing
  databases are upgraded at startup. These combinations are not automatically
  verified against live model services.
  Changing a provider's type is rejected with HTTP 422 if any linked model's
  saved API mode, thinking settings, or advanced parameters are incompatible.
  Adjust or remove the linked selections before switching provider types.
  OpenAI-compatible extension fields such as `top_k` can be entered directly in
  the advanced JSON object and are forwarded in the provider's request body.
- Offline model search in **Settings → Model configuration** uses the
  [Models.dev catalog](https://models.dev/). Choose a provider preset, edit
  the connection, then select a model from its **Model ID** dropdown or
  enter an exact ID. The dropdown and expanded search results show the newest
  releases first. Expand the field to compare capabilities and reference
  prices. An optional **Display name**
  appears in model pickers and is searchable alongside the ID. The
  [catalog guide](backend/docs/model-catalog.md) covers regional endpoints,
  reference capabilities, custom gateways and offline updates.
- Choose **Fetch models** to search the IDs published by a saved connection.
  For a gateway, **Confirm link** or **Link catalog model** adds a source for
  missing metadata. The request keeps the original ID. Settings distinguish
  supported, unsupported and unknown image, audio and video inputs.
- AI conversations: `/ai/chat` for synchronous responses and
  `/ai/chat/stream` for SSE streaming, with text, image, PDF, DOCX, and common
  text-file attachments. Drag media into chat or use the file picker. Audio
  (MP3, WAV, M4A, OGG, FLAC) and video (MP4, WebM, MOV, MKV) support up to
  512 MiB per file. The library retains originals. Open an attachment in chat
  history to preview it in supported browsers or download it.
  The Agent can [read a region or interval](backend/docs/chat-runs.md#reading-media-attachments)
  again in the same thread, including after context compaction.
  Chat sends native media automatically when the message contains at most
  four media items and 8,192 estimated media tokens. Unsupported inputs
  remain available by reference. JD screenshot analysis can fall back to
  OCR with the same model.
- [Long pastes](backend/docs/chat-runs.md#pasted-text) become private text
  attachments above 2,000 estimated tokens per paste. Preview or remove
  them in the composer, then reopen them in history. They stay out of
  the reusable file library.
  Thinking text and its recorded duration are restored from saved conversation
  history for provider content blocks as well as legacy reasoning metadata.
  Assistant messages show visible text only; Responses reasoning and tool-call
  blocks stay out of the answer body, while reasoning summaries and tool results
  keep their dedicated displays.
- File library: the frontend provides a file-library page and the backend
  exposes `/ai/files` endpoints for viewing and reusing historical chat
  attachments across conversations.
- Agent runtime: LangChain/LangGraph tool calls, native asynchronous user input and retries,
  and database checkpoints.
- Desktop runtime: Electron starts the backend and frontend in development and
  starts the local packaged service from Electron resources after packaging.

## Requirements

- Python `>=3.13`
- `uv`
- Node.js 22 and pnpm 12.15.0
- Electron Builder and backend PyInstaller packaging dependencies for native
  Windows x64 or Linux x64 installer builds

The backend uses SQLite by default and needs no additional database service.
PostgreSQL configuration is available in `backend/config.yaml`.

## Local development

### 1. Start the backend

```sh
cd backend
uv sync
uv run python run_server.py --reload --host 127.0.0.1 --port 8080
```

The backend reads `backend/config.yaml` by default. Use
`backend/config.example.yaml` as a template for a local configuration. The
default SQLite database is `backend/data/offer_pilot.db`; resumes are stored
under `backend/data/resumes`, and chat attachments under
`backend/data/chat_files`.

Once started:

- Health check: [http://127.0.0.1:8080/health](http://127.0.0.1:8080/health)
- Swagger UI: [http://127.0.0.1:8080/docs](http://127.0.0.1:8080/docs)
- OpenAPI JSON: [http://127.0.0.1:8080/openapi.json](http://127.0.0.1:8080/openapi.json)

If `frontend/dist` has been built, FastAPI also serves the React application
and deep-route fallback from [http://127.0.0.1:8080/](http://127.0.0.1:8080/).

### 2. Start the frontend

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm run dev
```

The frontend uses the current page's same-origin relative API path by default.
Without `VITE_API_URL`, Vite proxies API requests to
`VITE_API_PROXY_TARGET`, which defaults to `http://127.0.0.1:8080`.
The local frontend is usually available at
[http://127.0.0.1:3000](http://127.0.0.1:3000).

### 3. Start the Electron shell

```sh
cd electron
pnpm install --frozen-lockfile
pnpm run dev
```

Electron development discovers sibling `backend/` and `frontend/`
directories, starts both processes on available localhost ports, and injects
the backend API address into the frontend.

If the subprojects are elsewhere, set:

```sh
OFFER_PILOT_BACKEND_DIR=/path/to/backend
OFFER_PILOT_FRONTEND_DIR=/path/to/frontend
```

PowerShell example:

```powershell
$env:OFFER_PILOT_BACKEND_DIR="C:\projects\OfferPilot\backend"
$env:OFFER_PILOT_FRONTEND_DIR="C:\projects\OfferPilot\frontend"
pnpm run dev
```

## Common commands

Backend:

```sh
cd backend
uv sync
uv run pytest
uv run pytest tests/unit/test_ai_api.py
uv run pytest tests/unit/test_resume_api.py
```

Frontend:

```sh
cd frontend
pnpm run lint
pnpm run typecheck
pnpm run build
```

Electron:

```sh
cd electron
pnpm run lint
pnpm run build:electron
pnpm run build
```

Running `pnpm run build` in `electron/` builds the frontend, packages the
backend with PyInstaller, and builds installers for the current host: Windows
x64 NSIS or Linux x64 AppImage and deb. Use `pnpm run build:win` or
`pnpm run build:linux` to select a platform explicitly; builds require a native
x64 host. The packaged application starts FastAPI, which serves the React SPA.

Linux release builds use Ubuntu 22.04 and are verified on Ubuntu 22.04 and
24.04. Install build prerequisites and follow installation, checksum and
troubleshooting instructions in [the Electron guide](electron/README.md).

## Desktop releases

The `Release` workflow in `.github/workflows/build-windows-release.yml`
handles both platforms:

1. Dispatch `bump-patch`, `bump-minor`, or `bump-major` from `main`.
2. Review and merge the generated `release/vX.Y.Z` pull request.
3. The merge creates an immutable `vX.Y.Z` tag, builds both platforms, and
   verifies Linux installers on both supported Ubuntu versions.
4. After all required jobs succeed, a draft Release receives the complete
   assets and is published with automatically generated notes.

Versions are synchronized across the root, frontend, Electron and both sidebar
`nav.version` translations, which display `vX.Y.Z` beside the brand name.
pnpm lockfiles pin dependencies; they have no application-version
field to bump. The backend package version remains independent.

Published assets are `OfferPilot-Windows-x64-vX.Y.Z.exe`,
`OfferPilot-Linux-x64-vX.Y.Z.AppImage`, `OfferPilot-Linux-x64-vX.Y.Z.deb`,
and `OfferPilot-Linux-x64-vX.Y.Z.sha256`.
Use `build-windows` or `build-linux` with an existing `X.Y.Z` tag to replace
only that platform's assets in an existing published Release. Use `build-all`
to recover an unpublished or draft release. Builds and logs remain available
as Actions artifacts for 14 days, including partial installers on failures.
Older tags without the pnpm/release tooling or Linux support fail clearly;
prepare a new version rather than moving an existing tag.

## Runtime configuration

Backend configuration is documented in `backend/config.example.yaml`:

- `database`: SQLite by default at `./data/offer_pilot.db`, with optional
  PostgreSQL support.
- `resume_upload_dir`: defaults to `./data/resumes`.
- `chat_file_upload_dir`: defaults to `./data/chat_files` for AI
  attachments and the file library.
- `cors`: cross-origin requests are allowed by default for local development.
- `model_catalog.auto_update` defaults to `true`. The backend checks Models.dev
  in the background every 24 hours. Set it to `false` to use manual updates
  only. Use **Settings → Advanced → Update catalog** for a manual check.
  `model_catalog.cache_dir` defaults to `./data/model-catalog`. A failed
  download or invalid snapshot leaves the last working catalog available.
  Valid catalog settings survive fallback for unrelated configuration errors.
- `exa_api_key`: omit it or set it to `null` to use Exa MCP. Startup and
  ordinary chat do not contact Exa. The first web search or URL read discovers
  the remote tools. If a request fails, the next call can reconnect without
  restarting OfferPilot. With a key, the Exa SDK also supports similar-page
  search. Both modes expose `web_search` and `web_fetch` to the model.
  SDK reads try a live crawl on cache misses. Set `livecrawl` to true to
  request fresh content. Both modes report failed URLs alongside successful
  sources. If every URL fails, the tool reports an error. A page failure
  keeps the discovered MCP tools available for the next request.
- `web_search`, `model_call_retry_attempts`,
  `graph_recursion_limit`, `context_compaction`, and `debug`: configure Agent
  tools, retries, LangGraph recursion limits, context compaction and debugging.
  Supervisor pauses at 85% of its usable input budget by default. It builds
  one replacement handoff from the previous handoff and all uncovered messages.
  The strict target uses 20% of the actual request or fixed overhead plus
  2,000 tokens, whichever is larger. Choose an independent summary model in
  settings or leave it unset to follow the conversation model.
  Hover over the ring beside thinking intensity (focus it with Tab or tap on
  mobile) and choose **Compact now**, or send `/compact` alone. The operation
  preserves the original history, draft attachments and completed work.
  Model Settings shows shared and independent limits, their sources, and the
  effective budget for each connection and model. Override the shared window,
  independent input limit or output ceiling separately. After manual settings,
  YAML windows and provider discovery, the active Models.dev snapshot fills
  missing fields from a confirmed link or an exact built-in match. A gateway's
  default catalog only affects search. The backend adds the nullable
  override and discovery columns to existing SQLite and PostgreSQL databases at startup.
  [Supervisor context compaction](backend/docs/context-compaction.md)

Frontend and static-hosting runtime settings:

- `VITE_API_URL`: backend API base URL at build time; same-origin relative
  paths are used when unset.
- `VITE_API_PROXY_TARGET`: Vite development API proxy target, defaulting to
  `http://127.0.0.1:8080`.
- `window.offerPilotRuntime.apiBaseUrl`: runtime override injected by the
  Electron preload bridge. The same bridge also exposes `platform` and, on
  Windows/Linux, `windowControls` for the self-drawn window buttons.
- `OFFER_PILOT_FRONTEND_DIST`: FastAPI frontend directory override. It
  defaults to the repository's `frontend/dist`; Electron production passes
  `resources/frontend` with `--frontend-dist`.

After packaging, Electron reads backend configuration from
`~/.offerpilot/config.yaml`. On first launch it creates default
configuration, SQLite data, resume-upload, and backend runtime-log
directories under `~/.offerpilot`. Managed-process stdout/stderr remains
under Electron's `userData/logs`. Set `OFFER_PILOT_RUNTIME_DIR` to isolate
both backend data and Electron user data under a different directory; the
default paths are unchanged.

Terminal output and new logs use UTF-8. Python development, packaged and build
children use `PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8:backslashreplace` and
`PYTHONUNBUFFERED=1`; backend entry points also configure available standard
streams. Logs containing invalid UTF-8 are preserved as `.legacy-<id>` archives
before new logs are opened. Undecodable external bytes are reported with an
`[encoding-error: source]` diagnostic and `\xNN` escapes; historical text is
not rewritten.

The Electron development launcher decodes and forwards native output. Main
rebuilds restart Electron, while preload updates keep the current process.
Closing the dev server or pressing Ctrl+C requests shutdown over private IPC,
with a three-second grace period before forced process-tree cleanup. Exited
PIDs are harmless; cleanup failures report the PID, operation and exit code.
System-wide encoding and GPU settings are unchanged, and AMD/Chromium errors
remain visible.
The Electron GUI starts visibly; hidden startup is reserved for background helpers.

## API overview

- `/resumes`: resume upload/parsing, list, detail, replacement, deletion,
  and preview.
- `GET /model-catalog` reads local presets and models. Optionally filter by
  `provider_id`. Unknown IDs return HTTP 422 with a validation error array.
  `POST /model-catalog/refresh` checks Models.dev on demand and returns
  HTTP 503 if proxy setup or the update fails.
- `/model-providers` manages connections and an optional `catalog_provider_id`
  for each connection. Existing databases gain this nullable column at startup.
  The read-only `builtin_provider_id` identifies the preset matching the
  effective route. A custom gateway returns `null` even with a saved catalog.
- `POST /model-providers/discover?provider_name=team&api_mode=auto` lists models
  on a saved connection. The optional body `{"extra_params":{"reasoning":{"summary":"auto"}}}`
  lets automatic mode preview the draft's effective protocol. A partial response
  still contains usable IDs.
- `/model-selections` accepts an optional `catalog_model` reference and
  `max_output_tokens_override`. Responses include `metadata` with per-field
  sources alongside the existing `capacity` and effective input budget.
  `POST /model-selections/{id}/capacity/refresh` refreshes both.
- `/model-selections` keeps the provider model ID in `model_name`. An optional
  `display_name` is stored with the selection. Omit it on update to keep the
  label or pass `null` to clear it. Existing databases gain the nullable
  column at startup.
- `/ai/chat`: synchronous AI conversation.
- `/ai/chat/stream`: streaming AI conversation over SSE.
- `/ai/files`: chat-attachment library list, detail, and original-file
  access.

AI streaming events include `thread`, `token`, `tool_start`, `tool_progress`,
`tool_end`, `tool_error`, `input_required`, `input_resolved`, `run_status`,
`snapshot`, `final`, and `error`. The
frontend also supports `reasoning` events. A `thread` event can include
`resolved_attachments`, `attachment_count`, and
`requires_image_input`. The last field remains for older clients. Model
settings display detected input capabilities. The legacy
`supports_image_input` value is accepted but no longer controls delivery.
The backend creates `tb_model_media_observation` at startup and records
input acceptance and explicit rejection independently per provider,
effective protocol, model ID and modality.

Resume upload and replacement endpoints return parsing progress as
`text/event-stream` events: `resume`, `progress`, `model_error`,
`final`, and `error`. Requests must include `selection_id`. Disconnecting
an SSE connection does not cancel parsing; the persisted parsing status from
the list/detail endpoints is authoritative.

Chat execution belongs to `ChatRunManager`, independently of SSE connections.
Use `POST /ai/chat/runs` with an `Idempotency-Key` header to submit a message,
`GET /ai/chat/runs?thread_id=...` to inspect FIFO queue order, and
`GET /ai/chat/runs/{run_id}/events?after=...` to subscribe/reconnect. Answer an
`input_required` request via `POST /ai/chat/runs/{run_id}/inputs/{request_id}`
with `{"answer":{"selected_option_ids":["revise"],"free_text":null,"note":null}}` or
`{"answer":{"type":"retry"}}`. The original coroutine continues without
replaying the tool. Legacy query/retry commands on `/ai/chat/stream` return 410.

The `query` tool accepts `question`, required `selection_mode` (`single` or
`multiple`), and `options: [{id, label, description}]`. Provide at least two
options with unique IDs, with the recommended option first; there is no fixed
upper limit. Single mode accepts one selected ID or a nonblank `free_text`
answer. Multiple mode accepts one to all options, free text, or both. `note`
is an independent, optional explanation and cannot be the only answer.
Duplicate/unknown IDs, blank answers and invalid single-choice combinations
return 422. Selected IDs are ordered by the original options before comparing
repeat answers. Pending questions retain all options and their mode on refresh
or SSE reconnect. Old three-choice history remains readable; old tool calls and
old answer bodies are not accepted by the new query contract. This change
requires no database migration and does not restore pre-upgrade runs.

`POST /ai/chat/runs/{run_id}/cancel` cancels and awaits that run. Success,
failure and cancellation all advance to the next queued message. Cancel queued
runs individually to prevent their execution. Disconnecting or changing pages
does not cancel execution. Deleting a conversation cancels its runs before
removing history.

This is a **single-backend-process** design. A restart marks active runs
`interrupted` and queued runs `cancelled`; neither is automatically resumed.
The new `tb_chat_run` table is created from ORM metadata at startup. It stores
submission/status data, not Python stacks or Futures. Existing conversation
history remains readable. Abandoned checkpoint paths are finalized before new
input; unknown tool outcomes are not automatically replayed. Cancellation does
not roll back external side effects. Tool events precede the batch checkpoint
and are not proof that the batch is durable.

`chat_runs` in `backend/config.example.yaml` controls active/queued limits,
input timeout (disabled by default), replay bytes/event counts, subscriber queue
size and terminal cache retention. Snapshots replace expired event history.
Synchronous `/ai/chat` fails explicitly if user input is required. Standalone
resume/JD jobs fail after their automatic retries and can be started again.

See [the chat run protocol](backend/docs/chat-runs.md) for lifecycle details.

The frontend supports Simplified Chinese and English. The initial locale uses
the persisted user choice, then the browser/system language, and falls back to
Simplified Chinese. REST and SSE requests send `Accept-Language`; the backend
returns matching `Content-Language` and localizes known errors and temporary
progress messages. AI output, user input, and source documents remain
unchanged.

## Host shell

**Every Supervisor can run commands as the FastAPI account.** This includes
desktop, development and self-hosted instances. Each call requires manual
approval in interactive chat. Review the actual command, directory, shell and
timeout separately from the model's explanation. Any client with API access
can request and approve commands, including its own. Approval does not
authenticate a person. There is no sandbox or enable switch.
Commands can use the network and read, change or
delete anything that account can access. Restrict API access to trusted users
and origins, including on local machines. Review the default wildcard CORS
setting before deployment. Command text and captured output can appear in
chat history and model requests. Keep secrets out of commands.

The model receives the operating system, architecture, selected shell, version
when available and default directory. Windows prefers PowerShell 7 and falls
back to Windows PowerShell. Linux tries the user's shell, Bash and sh. Commands
use the host PATH. Missing tools are reported without automatic installation.

The first `shell(command, cwd=None, timeout=30)` call creates
`workspaces/<thread_id>/` under the backend runtime directory. New conversations use six lowercase letters
and digits, for example `k4m7q2`. Existing IDs stay unchanged. Special IDs are
encoded to prevent path and case collisions. Relative paths start there and
absolute paths are allowed. Files survive restarts and context compaction.
Deleting the conversation removes that directory and its contents, leaving
external directories and link targets intact. Copy files you want to keep
outside the workspace before deleting the chat.

Each call starts a fresh non-interactive process. Changes to environment
variables or current directory last only for that call. Commands in one
conversation run in the order the backend accepts approvals. Waiting for a
decision or a turn does not consume the command timeout. Other conversations
may run concurrently.
Wait for child processes within the command. Shell exit, cancellation, timeout
and backend shutdown terminate remaining managed children. Closing an SSE
connection leaves execution running. The timeout range is 1–300 seconds.

The expandable tool card shows the command, working directory, stdout, stderr,
exit code, duration and any timeout or truncation. Set `shell_output_bytes`
in the backend configuration to change the combined 32768-byte output limit.
Large outputs retain the beginning and end of each stream.

## Supervisor analysis tools

Chat can run resume and job-description analysis with the selected conversation
model. Resume analysis accepts an existing resume ID or a supported file-library
file ID; JD analysis accepts pasted text, a source URL and/or image file IDs.
The tools create or update the same records used by the resume and JD pages.
Chat tool cards show progress, retries, errors and links to the result pages.
An application-wide `/analysis/events` subscription keeps lists and details up
to date after navigation or reconnection.

Leaving the chat or disconnecting keeps analysis running. Explicitly stopping
the chat cancels its unfinished analysis and records a failure marked cancelled.
An already-running resume analysis is left running when requested again. Backend
restart marks abandoned analyses failed; completed results remain available.
See [the chat run protocol](backend/docs/chat-runs.md) for event payloads and
lifecycle details. No database migration or new configuration is required.

## Development conventions

- The root `AGENTS.md` contains repository-wide rules; follow the relevant
  subproject guide after entering a subproject.
- When backend APIs or schemas change, update frontend types and calls under
  `app/lib/api/`.
- When the SSE protocol changes, update backend event output,
  `useChatStream()`, and related UI together.
- When packaging or resource directories change, update Electron scripts,
  Electron documentation, and this README.
- Never commit real keys, local configuration, databases, logs, dependency
  directories, or build artifacts.

## License

See `LICENSE`.
