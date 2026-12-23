# OfferPilot Electron

OfferPilot Electron starts FastAPI and Vite in development. Packaged builds run
one frozen FastAPI service that serves both APIs and the React SPA. Preload
exposes only `window.offerPilotRuntime`: `apiBaseUrl`, `platform` and, on
Windows/Linux, `windowControls` wrapper functions (`minimize`,
`toggleMaximize`, `close`, `isMaximized`, `onMaximizedChange`). Context
isolation stays on, Node integration stays off, and `ipcRenderer` is never
exposed.

## Development and requirements

Use Node.js 22, pnpm 12.15.0, Python 3.13 and uv. Each subproject keeps its
own dependencies. From the repository root:

```sh
pnpm --dir frontend install --frozen-lockfile
pnpm --dir electron install --frozen-lockfile
uv sync --project backend --frozen --all-groups --python 3.13
pnpm --dir electron run dev
```

The Electron project's postinstall runs Electron 43's explicit binary installer.
Jobs that launch only a packaged runtime can set `ELECTRON_SKIP_BINARY_DOWNLOAD=1`.

Development discovers sibling `backend/` and `frontend/` directories. Override
with `OFFER_PILOT_BACKEND_DIR` and `OFFER_PILOT_FRONTEND_DIR` when necessary;
these overrides also apply to builds. Services bind to available localhost
ports. Windows uses the backend's Psycopg-compatible event loop.

The development launcher forwards Electron stdout/stderr as UTF-8, including
native Chromium messages. Main-process rebuilds restart Electron; preload
updates keep the current process. Closing Vite or pressing Ctrl+C requests
shutdown over the private `offerpilot:shutdown` IPC channel and waits up to
three seconds before forced process-tree cleanup. Already-exited processes
are harmless; real cleanup failures report the PID, operation and exit code.
The Electron GUI starts with `windowsHide: false`; only background helpers use
hidden startup, so Windows does not suppress the main window's first show.

## Native builds

Run commands below from `electron/`:

```sh
pnpm run build:electron  # Compile only the Electron/Vite shell
pnpm run build:frontend  # Build and stage the React SPA
pnpm run build:backend   # Freeze and stage the native backend
pnpm run build           # Full build for the current host
pnpm run build:win       # Windows x64 NSIS, on Windows x64
pnpm run build:linux     # Linux x64 AppImage and deb, on Linux x64
```

Full builds always disable electron-builder publishing. The release workflow
owns publication. Unsupported hosts and architectures fail before staging.
Resources are staged as `resources/frontend` and
`resources/backend/offer-pilot-api`; PyInstaller supporting files and executable
permissions are preserved. Build output goes to `release/<version>/`.
Backend packaging uses a separate uv-managed Python 3.13 environment under
`resources/backend-build/venv`, including its shared Python library. It leaves
the development backend environment in place.
Generated resources, dependencies, logs, installers and screenshots are not
committed.

Linux official builds use Ubuntu 22.04 and are verified on 22.04 and 24.04.
Build on the oldest supported distribution; a locally built backend can depend
on its host's glibc. Other distributions are best-effort. Install prerequisites:

```sh
sudo apt-get update
sudo apt-get install -y binutils dpkg libgl1 libfontconfig1 libharfbuzz0b fonts-dejavu-core fonts-noto-cjk
```

The renderer additionally requires the usual Electron GTK/NSS/GBM/audio
libraries. Installing the deb resolves its declared desktop dependencies.

## Host shell and session files

The desktop backend runs Supervisor commands with its own account permissions
after a separate approval for each call. Any client with backend access can
approve. Commands can modify or delete files outside the workspace.
The default directory is `~/.offerpilot/workspaces/<thread_id>/` in packaged
builds. `OFFER_PILOT_RUNTIME_DIR` overrides the runtime root. Development uses
the backend working directory. Deleting a conversation removes its workspace.
See [host shell permissions and limits](../README.md#host-shell).

The offline `--self-check` also executes a native command in a temporary path
containing spaces and Chinese characters. The external shell uses the host
library search paths, excluding the private bundled dependencies. On Windows
the backend groups commands and their children in a Job Object. On Linux it
uses a new process group per call.

## Linux compatibility libraries and offline self-check

Aspose remains the DOCX renderer. The build fetches these pinned Ubuntu archive
packages over HTTPS and verifies SHA-256 before extracting them privately:

| Package | Version | SHA-256 |
| --- | --- | --- |
| libicu66 | 66.1-2ubuntu2.1 | `00d0de456134668f41bd9ea308a076bc0a6a805180445af8a37209d433f41efe` |
| libssl1.1 | 1.1.1f-1ubuntu2.24 | `7cf39d70a639017d1dd7c8d36daa2258063608688e449fddf40ffdd46f992a78` |

The source URLs are recorded in `scripts/linux-libraries.mjs`. Verified archives
are cached under `resources/library-cache`. The backend bundle's `compat/`
directory contains ICU/OpenSSL SONAME libraries, package copyright files and
`manifest.json`. Only the Linux backend child receives this library directory
in `LD_LIBRARY_PATH`; Electron and system libraries retain their environment.
Updating compatibility libraries requires updating the pinned version/hash and
running both Ubuntu verification jobs.

The frozen backend supports `--self-check` for PDF rendering, a DOCX round trip to
PNG, initialization of the bundled OCR models and validation of the bundled
Models.dev snapshot and license. The media check also exercises Pillow, WAV
slicing and the H.264 and AAC encoders. The backend bundles PyAV with its
FFmpeg libraries. System ffmpeg and ffprobe commands are not required.
The local backend handles clip extraction even when Chromium cannot play a
source codec. The chat preview always offers the original download. It does not start HTTP, read
model credentials or make external model calls. Exit 0 means all checks pass;
nonzero means a dependency or render failed. JSON results are printed to stdout.

The backend ships `_internal/model_catalog/models.dev.json` and its MIT
`LICENSE` in the PyInstaller directory. Staging checks for both files.
The writable catalog cache defaults to `~/.offerpilot/data/model-catalog`
or `data/model-catalog` under `OFFER_PILOT_RUNTIME_DIR`. Set
`model_catalog.auto_update: false` in the runtime YAML (nested under
`model_catalog`) to disable daily network checks. **Settings → Advanced → Update catalog** still
works on demand. The backend saves each connection's preferred catalog in
the nullable `catalog_provider_id` column and preserves custom addresses and IDs.
Built-in endpoints use their own catalog for the **Model ID** dropdown
and searchable comparison dialog. Both show newer releases first. For older
caches the backend looks up release dates in the bundled snapshot until the
next full catalog refresh. Custom gateways can switch catalogs.
The backend resolves `builtin_provider_id` using the same endpoint rules
as generation, including environment overrides. Changing the address or
protocol in the editor requires replacing or clearing a saved key. Changing
only the search catalog preserves the key. Proxy initialization failures
leave the local catalog available and background updates retry in one hour.
Startup adds the nullable `tb_model_selection.display_name` column to existing
databases. Model pickers fall back to the saved ID for blank labels.
**Fetch models** asks the local backend to list the saved provider's models.
In automatic mode the model preview uses the protocol selected by the draft options.
Only the backend contacts the provider for discovery. Offline entry and local
catalog search remain available if discovery fails. The desktop database adds
nullable `catalog_model` and `max_output_tokens_override` fields at startup.
A confirmed gateway link or an exact built-in match supplies missing metadata
after overrides, YAML windows and provider discovery. Requests retain the
original model ID. Changing the API mode isolates provider observations while
preserving manual capacity settings and confirmed links.
The desktop backend creates `tb_model_media_observation` at startup.
Chat and JD analysis share automatic image capability checks. Older
`supports_image_input` values can still be loaded and have no effect on
delivery. Large text pastes are stored with the chat in the backend runtime
directory and excluded from the reusable library.
Changing a gateway's search catalog leaves its budget unchanged. The next
budget calculation uses any successfully updated snapshot, including offline.
See the [catalog guide](../backend/docs/model-catalog.md) for offline recovery.

Model API protocol, thinking defaults, and advanced request parameters are saved
in the backend's model configuration database. Existing desktop databases are
upgraded at startup. Live provider compatibility is not checked by self-check.
Provider type changes are rejected if linked model selections have incompatible
saved settings; adjust or remove those selections before changing the type.
Saving the provider default or clearing a thinking budget clears the saved
thinking settings. Advanced parameters reject credential aliases, including
camelCase token and password fields, at every nesting level with HTTP 422.
Advanced OpenAI-compatible extension fields are forwarded as request body fields.
For a staged Linux backend, from `electron/`:

```sh
LD_LIBRARY_PATH="$PWD/resources/backend/offer-pilot-api/compat${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" resources/backend/offer-pilot-api/offer-pilot-api --self-check
```

## Install, verify and remove

Replace `X.Y.Z` below with the downloaded version. Keep the two Linux installers
and their `.sha256` file in one directory:

```sh
sha256sum --check OfferPilot-Linux-x64-vX.Y.Z.sha256
sudo apt install ./OfferPilot-Linux-x64-vX.Y.Z.deb
# Remove the application while retaining personal runtime data:
sudo apt remove offerpilot
```

The deb installs `/opt/OfferPilot/offerpilot`, a desktop launcher and the usual
Electron installer hooks, including supported AppArmor integration.

For the portable package:

```sh
chmod +x OfferPilot-Linux-x64-vX.Y.Z.AppImage
./OfferPilot-Linux-x64-vX.Y.Z.AppImage
```

If the AppImage runtime requests FUSE, Ubuntu 22.04 uses `libfuse2` and Ubuntu
24.04 uses `libfuse2t64`. A FUSE-free fallback is
`APPIMAGE_EXTRACT_AND_RUN=1 ./OfferPilot-Linux-x64-vX.Y.Z.AppImage`.
On systems that restrict Electron user namespaces, prefer the installed deb
and its platform integration. Deleting an AppImage removes the portable
application; personal data remains in its runtime directory.

## Unified Release workflow

The workflow remains named `Release` in
`.github/workflows/build-windows-release.yml`:

1. Dispatch a `bump-patch`, `bump-minor` or `bump-major` from `main`.
2. Review and merge `release/vX.Y.Z`. Root/frontend/Electron versions and
   both sidebar `nav.version` labels (`vX.Y.Z`, shown beside the brand name)
   are synchronized; dependency versions remain locked.
3. The merge is tagged `vX.Y.Z`. Existing tags are never moved; re-running
   the same merge accepts a tag only when it already targets that commit.
4. Windows and Ubuntu 22.04 build jobs upload artifacts without publishing.
5. Ubuntu 22.04 and 24.04 install/uninstall the deb, launch the AppImage,
   and verify frozen dependencies, page loading, health, deep-route refresh,
   preload isolation and backend shutdown under Xvfb.
6. Only after all required jobs pass does one publishing job create a draft,
   upload the complete assets and publish. A failed upload leaves a draft.

Assets are `OfferPilot-Windows-x64-vX.Y.Z.exe`,
`OfferPilot-Linux-x64-vX.Y.Z.AppImage`, `.deb`, and `.sha256`.
To replace assets in an already published release, dispatch `build-windows`
or `build-linux` with `X.Y.Z` (no leading `v`). To create or complete a draft,
use `build-all` or re-run failed jobs. Single-platform rebuilds preserve the
other platform and existing release notes. Publishing is serialized per tag.

Manual builds require a tag containing the pnpm release tools and relevant
platform support. Historical unsupported tags fail clearly; prepare a new
release instead of retagging. Actions artifacts, available partial installers,
build diagnostics and smoke-test evidence are retained for 14 days. A failed
required build or verification prevents public release creation.

## Checks and troubleshooting

```sh
pnpm run test
pnpm run lint
pnpm run build:electron
# After building, with a display or under xvfb-run:
pnpm run test:linux --executable /path/to/offerpilot --resources /path/to/resources --output /tmp/offerpilot-evidence
```

The smoke test uses Playwright's Electron support, a fresh temporary runtime
and screenshots outside the repository. CI provides Xvfb, xauth, fonts and
Electron desktop libraries; CI launch arguments accommodate runner sandbox
restrictions without changing production startup settings.

A checksum mismatch stops staging; remove only the named corrupted archive
from `resources/library-cache` and retry. A frozen self-check failure is logged
in the verification artifact. Inspect its native-library error and rebuild
before publishing. A missing installation target or installer is an error,
not a successful partial release.

## Runtime data and logs

Default backend data is under `~/.offerpilot`: `config.yaml`, SQLite data,
resume/chat uploads and backend logs. Electron child stdout/stderr remains in
Electron `userData/logs`. Installation and removal preserve these directories.
Set `OFFER_PILOT_RUNTIME_DIR` to select an isolated root: backend files live at
that root and Electron user data/logs at its `electron/` subdirectory. This is
used by packaged-app verification and leaves the default paths unchanged.

The packaged backend upgrades the configured database when it starts. Existing
model selections get empty capacity overrides and discovery caches. In Model
Settings, save or refresh an Anthropic or Gemini Developer API model to query
its capacity for the selected connection. Inference reads the locally saved
capacity, and the fallback settings continue to come from `config.yaml`.
If a custom OpenAI endpoint or OpenAI Compatible connection requires a key, save
its key in Model Settings. The packaged backend uses `OPENAI_API_KEY` as a fallback
only for the official OpenAI connection.
OpenAI Compatible connections on the default local Ollama port use
`max_tokens`. For a custom endpoint, select the server's Chat Completions
limit field with `chat_completions_output_limit_field` in Advanced Request Settings.
The packaged client uses the same blocking handoff and chat endpoints as the web app.
Hover over the context ring beside thinking intensity or focus it with Tab to see
the input estimate and **Compact now**. Sending `/compact` alone has the same effect.
Older YAML loads without rewriting the user's file. Review the 85% trigger and
adaptive summary allowance in [Supervisor context compaction](../backend/docs/context-compaction.md).

Application-owned terminal output and new logs use UTF-8. Python development,
packaged and build processes receive `PYTHONUTF8=1`,
`PYTHONIOENCODING=utf-8:backslashreplace` and `PYTHONUNBUFFERED=1`; backend
entry points also configure available stdout/stderr streams explicitly.
Existing log files with invalid UTF-8 are preserved as `.legacy-<id>` archives
before a new log is opened. Invalid external bytes appear as an
`[encoding-error: source]` diagnostic with `\xNN` escapes, without guessing
an encoding or inserting replacement characters. Historical text is not
rewritten. These changes do not change the system code page or GPU settings;
AMD/Chromium diagnostics remain visible.


## Responsive window and appearance

The shared frontend implements desktop, tablet-width and narrow-window layouts.
The default BrowserWindow size is 1280×820, with a 640×560 minimum. On Windows
and Linux the window uses `titleBarStyle: 'hidden'` without a title bar overlay;
the renderer draws minimize/maximize/close buttons (46×72px, hover feedback, red
close hover) whose bottom edge lines up with the 72px header divider. They call
the main process through the `window-controls:*` IPC channels, which only accept
the main window as sender, and the main process pushes maximize state changes so
the restore icon stays accurate. The buttons are repeated inside open dialogs
because native modal dialogs render in the top layer. macOS keeps its native
traffic lights and title bar overlay. The frontend light/dark/system preference
updates its theme-color metadata; Electron handles did-change-theme-color to
synchronize the window background.
See [the shared UI specification](../frontend/DESIGN.md).


### Context compaction preferences

Settings → Advanced stores the five [compaction switches](../backend/docs/context-compaction.md#advanced-settings)
and summary model in the backend database for the active runtime directory.
Changes apply to the next request without restarting Electron. The backend
adds missing preference columns at startup and respects the YAML master switch.
