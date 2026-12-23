# Native asynchronous chat runs

## Supervisor resume and job-description analysis

The Supervisor registers two tools using the model selected for the current run:

- `analyze_resume(resume_id?, file_id?)` requires exactly one source. An existing
  resume is re-analyzed; a supported file-library attachment is copied into a new,
  independently stored resume. Supported formats are PDF, DOCX, PNG, JPG and JPEG.
- `analyze_job_description(jd_text?, source_url?, file_ids?)` requires at least one
  source and creates a new record for every valid invocation. File IDs must refer
  to PNG/JPG/JPEG images. Inputs may be combined.

Tools use the existing workflow, automatic model retries, job manager and result
repositories. They return `resource_type` (`resume` or `job_description`),
`resource_id`, `job_id`, `status` and a structured `result` to the model. The tool
artifact preserves the full persisted `detail` for display and history. Failures
have ToolMessage status `error`, with record metadata when a record exists.
An already-running resume analysis returns an error with the existing record
link and `status: processing`; it is not restarted. File replacement retains its
existing behavior and supersedes the previous job, whose result cannot overwrite
the replacement. Invalid inputs are rejected before entering processing.

Job tasks run in an isolated execution context. Internal model output, internal
tools and user-input ports do not enter the Supervisor stream. Model retry
exhaustion fails the analysis rather than waiting for a chat answer. The outer
tool observes structured progress and waits for the persisted terminal result.
File preparation and result writes own short database sessions in worker threads,
so SQLite checkpoint writers can finish without blocking the event loop. Cancellation
awaits any in-flight write before publishing its terminal outcome.
New `tool_progress` events carry the normal chat run identity and `tool_call_id`,
plus resource identity, `job_id`, the inner event name and progress/retry data:

```json
{"tool_name":"analyze_resume","tool_call_id":"call-1","resource_type":"resume","resource_id":3,"job_id":"job-1","event":"progress","progress":0.5,"message":"Extracted resume text."}
```

The normal `run_id`, `thread_id` and monotonic `event_id` fields are attached by
ChatRunManager. Replay includes the original incremental events; snapshots merge
updates per tool call so model retries retain the last progress and phase message.
Progress after a tool terminal is ignored. Success and failure outputs retain
record metadata in both live events and saved chat history.

`GET /analysis/events` is an independent, application-wide SSE subscription. It
starts with `snapshot`, whose `tasks` array contains current task projections;
subsequent events are `resume`, `job_description`, `progress`, `model_error`,
`final` and `error`. All carry `resource_type`, `resource_id`, `job_id` and an
application-wide `event_id`. Snapshots contain status, progress, phase message,
model retry and error information. Each connection and reconnection replaces
the frontend task map and refreshes persisted list/detail data. Event sequence
numbers restart with the backend; the initial snapshot resets that watermark.
No historical event cursor is required on this endpoint.

The feed keeps active tasks and up to 256 recent task projections; subscriber
queues hold 128 events. Slow subscribers disconnect and recover with a fresh
snapshot. Job-local event history is bounded to 256 events, and each job observer
queues at most 128 events. A full job-observer queue drops its oldest update while
keeping the subscription and terminal result; slow observation never cancels work.
Progress and known errors are rendered in each subscriber's request locale.
Persisted technical error details remain unchanged. AppProvider owns one
subscription across pages; record refreshes occur on creation, terminal events
and feed snapshots.

Closing subscriptions or leaving a page never cancels analysis. Explicit chat
cancellation cancels and awaits that run's unfinished analysis jobs, storing
`failed` with `Analysis was cancelled.`. A result already persisted successfully
stays successful. Cancellation and supersession preserve links in tool history.
Application shutdown awaits jobs before closing database engines; startup marks
abandoned processing records failed. Jobs are not resumed across a restart.
These changes use existing tables and require no schema migration.

## Ownership

ChatRunManager owns one Task per active run and one FIFO queue per conversation.
At most one run writes a conversation checkpoint. SSE subscribers do not own the
Task. The application lifespan cancels and awaits chat runs before disposing DB
engines. InteractionBroker stores process-local Futures, registered before an
input event is published. Runtime tool injection carries the scoped interaction
port; a task-local context binding propagates the same port into child workflows.
Neither mechanism writes execution objects into graph state.

## HTTP contract

- POST `/ai/chat/runs`: existing JSON/multipart prompt fields; optional
  `Idempotency-Key` header (clients should always supply it); returns 202.
- GET `/ai/chat/runs?thread_id=...`: ordered submissions and pending inputs.
- GET `/ai/chat/runs/{run_id}`: current or persisted terminal state.
- GET `/ai/chat/runs/{run_id}/events?after=N`: SSE replay after N; zero or an
  expired watermark returns a `snapshot` with current events/pending inputs.
- POST `/ai/chat/runs/{run_id}/inputs/{request_id}`: `answer` object containing
  query `selected_option_ids`/optional `free_text`/optional `note`, or error retry
  `type=retry`.
- POST `/ai/chat/runs/{run_id}/cancel`: idempotent cancellation; waits for cleanup.

An answer returns 200, including identical repeats. Conflicting repeats return
409; missing, expired or cancelled inputs return 410; invalid answers return 422.
Queue capacity returns 429. Legacy stream query/retry commands return 410.
All new public fields are documented in OpenAPI. User-facing known errors use
the request locale; a running interaction retains its submission locale.

### Dynamic query decisions

The tool requires a concrete `question`, explicit `selection_mode` (`single` or
`multiple`), and at least two `options` with nonblank, unique `id`, nonblank
`label`, and nonblank `description`. Option count has no fixed upper limit; the
first option is recommended. Validation happens before registering a waiter or
publishing `input_required`. For example:

```json
{
  "question": "What should we do next?",
  "selection_mode": "multiple",
  "options": [
    {"id": "revise", "label": "Revise resume", "description": "Improve the resume first."},
    {"id": "prepare", "label": "Prepare interview", "description": "Practice likely questions."}
  ]
}
```

The pending input adds `type=query`, `request_id`, `run_id`, `thread_id`,
`tool_call_id` and `source`. Run responses, live input events and reconnect
snapshots preserve the same mode and complete options. Refresh restores the
question within the original active run; unsent drafts are not stored durably.

```json
{"answer":{"selected_option_ids":["revise","prepare"],"free_text":"Also discuss salary","note":"Focus on senior roles"}}
```

Single mode permits exactly one ID or a nonblank free-text answer, exclusively.
Multiple mode permits any nonempty subset, free text alone, or both. Optional
notes never count as an answer. Unknown/duplicate IDs, empty answers and invalid
cardinality return 422 without resolving the question. Text is trimmed, blank
optional text becomes null, and selected IDs are canonicalized in question
order before idempotency comparison. Reordered identical selections return 200;
a different valid answer returns 409. Existing request ownership, timeout,
cancellation, 410 expiry and retry semantics continue to apply.

The Agent receives `selected_options: [{id, label}]`, `free_text`, and `note`.
Question, mode and full options are retained in the tool artifact rather than
duplicated in model-visible content. Both live and historical tool summaries
merge that artifact with the result. The legacy three-choice history reader
continues to interpret `firstChoice`, `secondChoice`, `thirdChoice`, `other`
and their notes. Old-format tool calls and input answers are rejected. No data
rewrite, database migration, multi-question questionnaire, configurable selection
limit, new SSE event name, or pre-upgrade run recovery is introduced.

## One-time tool approval

Place `@requires_permission()` above `@tool` to require a decision in the
model tool node. The model's schema gains a required string `reason`.
The original function keeps its business arguments and injected runtime.
A colliding argument name fails registration. Unmarked tools run normally.

The same interactive input mechanism delivers this example in
`input_required` and `pending_inputs`:

```json
{
  "type": "permission", "request_id": "req-1", "run_id": "run-1",
  "thread_id": "k4m7q2", "tool_call_id": "call-1", "source": "shell",
  "tool_name": "shell", "reason": "List the saved files",
  "parameters": {"command": "ls", "cwd": "/app/workspaces/k4m7q2", "shell": "/bin/bash", "timeout": 30}
}
```

Post `{"answer":{"type":"permission","decision":"approve"}}` or replace
`approve` with `deny` at `/ai/chat/runs/{run_id}/inputs/{request_id}`.
Any client with access to this backend can decide. Deploy only within a
trusted environment. The first valid decision wins. Identical repeats are
idempotent during retention, conflicts return 409, expired requests 410
and attempts to change parameters 422. All subscribers receive
`input_resolved`. Each new call needs its own approval.

Approval uses validated arguments including defaults. The client cannot
supply execution data. Rejection yields `user_denied` without a tool start.
Missing interaction yields `permission_unavailable`. Neither launches the tool.
Calls can wait independently. Shell commands run serially in approval order
per conversation. A dependent command should follow in a later model turn.
Cancellation discards pending and queued calls. No approvals survive restart.

## Events and frontend reconciliation

Events carry application `run_id`, `thread_id` and monotonic `event_id`. Tool
start/end/error carry `tool_call_id`; interaction events also carry an independent
`request_id`, supporting multiple questions per call and reverse-order answers.
A snapshot replaces the current display at its watermark, then live events with
higher IDs are applied. The human `message_id` separates committed history before
this run from its live projection. Tokens are coalesced in the display snapshot.
Slow subscribers are detached; replay is bounded by both bytes and event count.
Terminated in-memory runs expire after the configured retention; persisted status
and checkpoint history remain available. No credential fields enter run records.

## Queue, cancellation and restart

New submissions are accepted while another run waits. Success, failure and
cancellation start the next item after cleanup. Cancelling one item does not
cancel its successors; the UI offers a separate action for queued items.
User input has no default timeout; configured expiry fails the run, never
substitutes an answer. Waiting runs count against the active-run limit.

The graph's tool batch still checkpoints only after all tools finish. During
termination, the manager merges known completed results, inserts error results
for unfinished calls, and completes the Supervisor parent node to discard the
old child continuation. A failed finalization blocks that conversation and fails
its queue. The next submission must not replay the abandoned tool batch.

At startup, formerly running/waiting records become interrupted and queued
records become cancelled. Old checkpoint continuations are not resumed. When
new input arrives, unknown tool results are explicitly finalized as unknown;
existing messages remain visible. Persisting a run record does not restore a
Python coroutine. External side effects may already have happened and are not
rolled back. Multi-worker operation is unsupported.

## Validation

Python typing uses the root `pyrightconfig.json` with `typeCheckingMode: basic`
and Python 3.13. Pyright is installed by `uv sync` as a development dependency.
To check all currently modified/new Python files from root PowerShell:

```powershell
$files = @(git diff --name-only --diff-filter=ACMR -- '*.py') + @(git ls-files --others --exclude-standard -- '*.py')
uv run --project backend pyright -p pyrightconfig.json @files
```

Running the same command without file arguments checks the entire backend,
including existing modules and tests outside this change.

`test_chat_runs.py` covers Broker timing/idempotency, concurrent input, FIFO,
restart marking, disconnect/slow subscriber behavior, actual nested LangGraph
cancellation and real HTTP answer submission. Database tests cover SQLite and
PostgreSQL DDL compilation; a live PostgreSQL server requires separate testing.

## Reliability and compatibility details

Admission preparation is serialized per conversation. Concurrent submissions with
one idempotency key share the same preparation; other conversations can prepare
attachments independently. Deletion closes admission, drains existing preparation
and execution, and only reopens the identifier after history, attachment links and
run records have been removed. Failed deletion can be retried. Checkpoint
finalization failures keep the conversation blocked until successful deletion.

Completed results (including structured multimodal content) are stored inside the
existing run submission JSON together with the completed status. `/ai/chat` waits
on the run manager rather than parsing SSE. Idempotent retries remain valid after
memory eviction and process restart. For older rows, history is restricted to the
turn identified by the submitted human message ID; unavailable results return 409.
Cancellation returns a cancellation reason, not an input-required explanation.

An empty replay buffer with a newer watermark is a replay gap. The compatibility
stream endpoint also starts with a snapshot when necessary. Tool terminals are
idempotent by call ID, including explicit unknown outcomes during cancellation.
Unknown runtime errors are logged server-side; clients receive a localized safe
message instead of raw provider or storage exceptions.

Conversation pagination merges checkpoint and unstarted conversation references
in SQL before materializing the selected page. Both SQLite and PostgreSQL use the
same SQLAlchemy statement. The frontend keeps a single subscription across locale
changes and repeated selection of the current conversation, rejects invalid event
IDs and stale polling states, and restores attachment references on reconnect.
History failures preserve the displayed conversation and retry; confirmed 404s
clear a stale selection. Optional browser storage failures never stop chat.

## Request validation and synchronous waiting

An omitted Idempotency-Key is generated by the server. An explicitly empty key
or a key longer than 128 characters returns localized HTTP 422. The fingerprint
includes the submission locale: reusing a key with a different Accept-Language
locale returns 409, without creating another run. Attachment hashes are computed
in a worker thread with the same fingerprint format as earlier releases.

The synchronous /ai/chat endpoint follows the conversation FIFO, so it can wait
behind an interactive run. It does not impose an additional execution timeout;
clients that need subscription and input controls should use /ai/chat/runs.
History reads and message conversion own short database sessions in worker
threads. New run timestamps use the same database clock as checkpoints; existing
rows are not rewritten, and no schema migration is required.

## Reading media attachments

The existing multipart chat endpoints accept up to 512 MiB per audio or
video file. Uploads use the same file IDs, library and thread links as
documents. Oversize media returns HTTP 413. Unreadable media returns 422.
Streaming WebM files without a declared duration can use track timestamps
to determine the available interval.
Use GET /ai/files/{file_id}/raw for the original, including byte ranges.
For a reusable text attachment, use GET /ai/files/{file_id}/text to preview
the text with the same encoding detection used for chat input. The raw
download retains the source encoding and bytes.

New pictures, audio and video use `injection_mode=media`. Only a reference
is persisted in the message. The model request is built after resolving
the current model, including for file-library reuse and images still in
the active history. Earlier image and OCR checkpoints remain readable.

Each message can carry up to four media items and 8,192 estimated media
tokens automatically. Images cost 2,048 tokens each. Audio and video
cost 100 plus 40 or 400 tokens per second respectively, rounded up. The
check includes unsupported items. Exceeding either threshold keeps the
entire batch as references. The remaining context and encoded byte limits
also apply. Current attachments take priority over older images. If adding
an older batch would exceed 16 MiB, the newer batches stay in the request.
When combining turns, each original is counted once toward the request media
limits. Text labels and message overhead count toward the context budget.
Audio and video are sent on submission and explicit reads only.
Ordinary tool results keep eligible images available for the next inference.
An explicit media read takes priority over automatic image delivery.

Chat Completions, Responses, Google and Anthropic can encode image inputs.
Google can also encode audio and video. Chat Completions can encode audio.
Unknown capabilities allow a first attempt on compatible protocols.
Explicit rejection removes only the affected media and retries the same
model once. [Capability observations](model-catalog.md#自动发送媒体) are
shared with JD screenshot analysis. Normal chat never substitutes a
summary or OCR transcript.
After a transient model failure exhausts automatic attempts in interactive
chat, submit `type=retry` through the pending input endpoint to resume the
same run. This also applies after a transient failure of the media fallback.

The Supervisor offers `read_media_attachment` for originals visible to the
active run, including after resuming a thread with compaction on or off.
An empty call lists IDs. A library item must first be attached to the thread.

When a media or pasted-text tool reports a read error, the stream emits
`tool_error` with a localized detail. History shows the error in the language
of the history request. The model still receives the structured error code
and any suggested smaller ranges. A successful media descriptor acknowledges
the request only. The next inference may still report an exhausted budget
or a decoding failure.

- Supply only `file_id` to read a whole original within the limits.
- For a picture, pass `region=[x, y, width, height]` in displayed pixels
  relative to the top left. The maximum output area is 4,000,000 pixels.
- For audio or video, supply `start_ms` inclusive and `end_ms` exclusive.
  Video clips include the frame already visible at the start of the interval.
  Common display rotations are applied to the encoded frames.
  The maximum interval is 180 seconds for audio and 30 seconds for video.
  On `read_limit` the Agent can request smaller intervals without further
  user approval. It must report any gaps when the budget runs out.
- The tool returns a descriptor. The next model request carries the
  corresponding PNG, mono 16 kHz WAV or MP4 with H.264 and optional AAC.
  These conversions leave the original unchanged. One read permits up to
  12 MiB before encoding. The combined encoded blocks may occupy 16 MiB.
- Missing files, invalid ranges, revoked access, unsupported inputs and
  exhausted budgets return distinct errors. Bytes from these reads never
  enter tool output, checkpoints or SSE events.

## Pasted text

The composer estimates each plain-text paste separately, counting an
ASCII character as a quarter token and every other Unicode code point as
one. A paste over 2,000 estimated tokens becomes a UTF-8 text attachment.
The draft, original line endings, existing attachments and order are
preserved. The composer keeps a failed paste for retry.

The multipart chat endpoints accept repeated `pasted_file_indices` fields.
For example, submit `files` in the order `notes.md`, `paste.txt`, `photo.png`
and send `pasted_file_indices=1`. Indices start at zero and exclude
`file_ids`. The paste is stored only upon submission. A manual upload
with the same name remains a reusable library file. Invalid markers or
non-UTF-8/non-.txt paste uploads return 422. The indices are part of the
idempotency fingerprint.

A paste has `injection_mode=paste`. It is excluded from the library,
file-ID reuse and direct analysis inputs. Use
`GET /ai/files/{file_id}/raw?thread_id={thread_id}` to reopen the original
from its own conversation. A missing or different thread returns 404.
Deleting the conversation removes the paste. The Supervisor's
`read_pasted_text` tool accepts the file ID and optional zero-based
`offset` and `limit` in Unicode code points. Each read returns up to
16,384 characters, shortened as needed to fit the model request's remaining
input budget. `next_offset` advances by the characters delivered to the model.
Follow it until it is null. `context_budget_exhausted` leaves the offset
unchanged. The completed tool event and conversation history record the page
from the successful model request. With compaction disabled, the latest reads
get space first. Earlier paste content may be shortened or omitted in the
model request while keeping the recorded continuation offset. The original
remains available at the same file ID and offsets.
