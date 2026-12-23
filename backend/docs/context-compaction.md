# Supervisor context compaction

Supervisor keeps the raw messages, exchanges, artifacts and files. The history API
always reads the full conversation. Only the input prepared for inference changes.
See [evaluation and regression evidence](context-evaluation.md) for the original
Flash/Luna observations and the separate offline handoff results.

## Advanced settings

Settings → Advanced saves each switch immediately for all conversations. Each
request (including an estimate) reads a fresh set of switches. Changes preserve
raw messages, prior handoffs and the selected summary model.

| GET / PATCH `/context-compaction-settings` field | When enabled |
| --- | --- |
| `historical_tool_results` | Shorten large tool outputs before counting the final input. |
| `historical_attachments` | Replace eligible historical attachments with references or deduplicate them. |
| `current_turn` | At the trigger, reduce completed tool groups in the current turn, even if automatic summaries are off. |
| `auto_compact` | Generate a history handoff if input still reaches the trigger. |
| `summary_repair` | Retry once for empty or truncated output, attempted tool calls, or context over the target budget. Manual compaction skips the budget retry when it saves no tokens. Summary format is not checked. |

PATCH accepts strict booleans and an optional `model_selection_id` (null follows
the chat model). Omitted fields are retained. The read-only `enabled` flag
reflects the server's YAML master switch. On startup SQLite and PostgreSQL add
nullable columns. Unset switches default to on except that historical attachments
inherit `compact_historical_attachments` until explicitly changed.

With automatic summaries off, the trigger alone does not block inference.
Manual compaction remains available. Context estimates and manual responses
report `auto_compact_enabled`. Input limits, tool pairing, file access checks,
image compatibility and summary validation always apply.

## Using manual compaction

Hover over the ring beside thinking intensity, use Tab to focus it, or tap on touch
screens. Its dialog shows the estimated input, hard budget, automatic trigger and
**Compact now**. Move into the dialog to use the button. Escape returns focus to
the ring. A successful operation shows both token estimates and the percentage
released. Sending `/compact` alone (surrounding whitespace allowed) runs the same
operation. Extra text is ordinary chat. Files stay in the draft. A button press
also leaves draft text intact.

The following endpoints accept a JSON body such as `{"selection_id":1}`. The optional
`thinking_override` follows the chat request. The app uses the active locale for errors.

| POST endpoint | Effect |
| --- | --- |
| `/ai/chats/{thread_id}/context` | Estimate the selected model's current input without generating or persisting anything. Both token counts match. |
| `/ai/chats/{thread_id}/compact` | Read committed state, bypass only the trigger, and save an accepted replacement. Does not enqueue, answer, resume a past run or append a chat message. |

Example committed result (token values are illustrative)

```json
{"thread_id":"example","changed":true,"before_tokens":90000,"after_tokens":17520,"revision":3,"available_input_tokens":98000,"trigger_input_tokens":88200}
```

An empty history, no eligible messages or no saving can return `changed=false` without
advancing the revision. Generation errors are retryable errors. The scheduler reserves
the thread across selection, preparation and commit. Pending admissions, active or
queued runs, input waits, deletion and other manual compactions conflict with the
operation (409). Other threads can proceed. Unknown selections or conversations give
404, invalid bodies 422, and preparation failures 503. A terminal failed run can be
compacted independently. An interrupted subgraph is closed without replay before
manual recovery. An unfinished operation is marked as an unknown outcome.

## Model capacity and database upgrade

Model Settings shows the capacity and estimated hard input budget for each provider connection and model. `context_window_tokens_override` is a shared total for input and output. `max_input_tokens_override` is an input-only ceiling. `max_output_tokens_override` caps the accepted output length. The create and update APIs accept a positive integer or `null` for each. On update, omission preserves a value for the same connection and model, and `null` restores automatic resolution. Changing the model name or provider connection clears omitted overrides. Editing a connection's endpoint, provider type or credentials clears its discovery cache and preserves overrides.

The backend resolves each limit in this order.

1. Use the saved override for the connection and exact model ID.
2. For the shared window, check `model_context_windows` by `connection-name:model-id`, `provider-brand:model-id`, then `model-id`.
3. Use observed metadata for this connection, effective protocol and exact saved model ID. The [model discovery guide](model-catalog.md) describes the supported providers and fallback behavior.
4. Fill missing limits from the active [Models.dev snapshot](model-catalog.md) using the confirmed `catalog_model` or the resolved built-in endpoint (including region) and exact, case-sensitive model ID. A custom gateway's search preference cannot supply capacity. There is no alias expansion or second lookup in the bundled data on a cache miss.

The catalog's positive `context` value supplies a shared window. Positive `input_limit` and `output_limit` values supply the individual ceilings. Catalog sources use the snapshot's retrieval timestamp. On refresh, the next budget calculation reads the new snapshot and already prepared requests retain their limits. Old Gemini discovery records retain observed token limits but discard budget semantics previously inferred from model names.

**Fetch models** requests online IDs on demand. A recent matching list observation can supply the initial metadata when saving a selection. Saving a model or pressing **Refresh capacity** can query its provider with a two-second deadline. Generation and discovery use the same resolved connection. Setting a custom base URL routes generation through that endpoint. Saved results match the connection, model and metadata request options, including Anthropic beta headers. Changing the thinking level for a run keeps the matching capacity. Results are fresh for 24 hours. A partial or failed lookup preserves each earlier field for up to seven days from its own observation time. Switching between Chat Completions and Responses invalidates any observations from the other protocol, including when the adapter switches in automatic mode. List/detail requests and inference use local results. The model response exposes `capacity` with per-field sources, lookup status, and budget. The legacy numeric `context_window_tokens` projects the resolved shared window or global default.

Creating or updating a model selection validates the options and token value types before lookup. Output limits are checked against the capacity resolved after lookup, including any valid cached result or exact Models.dev match. A missing output limit leaves the model maximum unknown. The lookup runs outside the database transaction. A failed validation rejects the save in full.

SQLite and PostgreSQL add the nullable columns at backend startup. Existing overrides and confirmed provider observations are preserved when their connection can be verified. Existing YAML and conversation history continue to work. Existing model selections can be saved or refreshed to discover provider capacity.

## Input and summary budgets

The hard input limit B is the smallest applicable ceiling minus safety margin M. A shared window C contributes `C − R`, where R is the per-request output reserve. An independent input limit contributes I directly. For known separate budgets with only I, B is `I − M`. If no input capacity is usable or the API's semantics are unknown, a marked global shared ceiling protects the estimate. The default shared fallback is 128,000, the configured main output reserve is 20,000, and the safety margin is 10,000.

Before **each** inference, including after tools, resolve the model, current tools
and prompts, validate complete tool exchanges, rebuild the view and apply useful
deterministic reductions. Count the entire resulting request, including message
framing and tool definitions. This gives T. The estimator uses roughly one token
per three UTF-8 bytes of serialized text and 2,048 per image. Provider usage can
differ. Usage counters and window size never substitute for T.

* H defaults to floor(0.85 × B). Below H inference proceeds after validation.
  At or above H the graph must compact successfully before inference.
  A pending failure always goes through the same fresh calculation.
* P is the actual input with an empty handoff, including all permanent instructions,
  tool schemas, the historical file manifest, mandatory query records, the exact wrapper once, the protected
  request with media, current-turn progress and remaining exchanges. S defaults to 2,000.
* L = max(T / 5, P + S). Freeze T, H, P and L for both attempts. Accept only
  `T_after < min(T, L, H)` and `T_after <= B`. The largest integer allowed is
  `min(T - 1, H - 1, max((T - 1) // 5, P + S - 1))`. For T of 90,000 with P of
  3,000 and B of 98,000, 17,999 passes and 18,000 fails. At T of 90,001,
  18,000 passes. S never forces the model to fill the space.
* For both automatic and manual handoffs the prompt suggests 4%–8% of T for visible
  text, using the actual input after earlier reductions. At T = 800,000 that is
  32,000–64,000 tokens. The range is clipped to available space or omitted if
  infeasible. A short nonempty handoff never triggers a repair on length alone.
* The output ceiling uses linear interpolation rounded down between the anchors
  below and stays constant beyond the endpoints. It is further capped by the
  optional configuration, provider capability, explicit selection limits and
  the summary model's own input/output constraints. With explicitly enabled
  reasoning, the generation limit covers thinking and the visible handoff together. The prompt
  separately limits the visible handoff to the smaller of that allowance and the space
  remaining above P. With thinking disabled or unspecified the remaining space
  also caps generation. The final recount enforces the same strict target in
  both cases. A numerical thinking budget must leave space for visible text.

| T, thousands | 16 | 32 | 64 | 128 | 256 | 800 | 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Generation ceiling, thousands | 2 | 8 | 16 | 20 | 30.72 | 96 | 120 |

Supervisor freezes the resolved connection, capacity and output settings during preparation. An explicit output limit is checked against the selected API and known model capability. Anthropic's adapter keeps its existing default limit within any known capability. Other adapters send a limit based on the configured reserve when the model's output limit is known. With unknown output capacity, main requests use the provider's default and estimate input using the configured reserve. The main reserve is the larger of that configured reserve and any known request output limit.

The summary model follows the current model unless a saved independent selection
is available. The summary request uses plain text with no business tools, schema,
JSON mode, inherited streaming callbacks or SDK retries. Each attempt preflights
the actual instructions, resolved agent reference, historical manifest, native messages, history markers,
closing reminder, repair hint, output allowance
and safety margin against the summary model. The planner can shrink the allowance
to fit a shared window. Insufficient fixed room or insufficient capacity for the
single batch blocks generation before the provider call.

The native wire fields are `max_completion_tokens` for OpenAI Chat Completions, `max_output_tokens` for Responses, `max_tokens` for DeepSeek and Anthropic, and `generationConfig.maxOutputTokens` for Gemini. Anthropic manual thinking also needs room for the configured thinking budget. OpenAI Compatible connections use `max_tokens` on the default local Ollama port 11434 and `max_completion_tokens` on other Chat Completions endpoints. Set `chat_completions_output_limit_field` in Advanced Request Settings to select either field for a custom endpoint. Responses continues to use `max_output_tokens`. [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/completions/methods/create) · [OpenAI Responses](https://developers.openai.com/api/reference/resources/responses/methods/create) · [Ollama compatibility](https://docs.ollama.com/api/openai-compatibility) · [DeepSeek Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/) · [Anthropic thinking](https://platform.claude.com/docs/en/build-with-claude/extended-thinking)

## Native handoff and recovery

Automatic compaction protects the latest uncovered raw HumanMessage and everything
derived from that turn. The summarizer receives only the earlier prefix. Even the
file manifest and per-message retrieval handles come from that prefix. A file
already present in earlier history remains eligible. The current request stays
verbatim in the main model view, including supported image blocks. Manual
compaction covers all committed messages, including the final user input.

Example with one completed tool exchange and a new request containing file F2:

```text
Raw       H(analyze F1) A(call c1) T(c1, parsed F1) H(compare F2)
Summary   S(instructions, resolved agent reference, F1 manifest, budget)
          S(<history_context_start>) [S(previous handoff)]
          H(analyze F1) A(call c1) T(c1, parsed F1)
          S(<history_context_end>) S(summarize now)
Main      S(agent) S(continuation, handoff with F1) H(compare F2)
Manual    S(agent) S(continuation, handoff with F1 and F2)
```

The example has an exclusive automatic boundary of 3 and manual boundary of 4.
A previous summary appears once and replaces its covered records in the
summary request. The continuation wrapper is a system message. It establishes
the authoritative history and task state, including unanswered work. External
file contents and retrieved fragments remain external evidence. Resident system
and developer instructions stay available. No continuation is appended to chat.

[The prompt](../agent/compaction/summary_input.py) asks for structured key
records followed by a free-text summary in the conversation language.
Records can cover selected inputs, decisions, requirements and important
attachments. Prose carries the goal, evidence and limitations, progress,
failed attempts, blockers and next actions. No XML document is required.
Unstructured prose, unfamiliar tags, missing sections and unusual ordering
do not trigger a repair. Existing v5 snapshots are rebuilt from the original history.

Human messages and successful query results are numbered from 1 in history
order. The snapshot stores their total count. Each slot is allocated before
filtering, selection or pagination. Skipped inputs leave gaps. The model selects
ordinary messages with markers such as `<user_input index="3"/>`, without
copying their content. The application sorts and deduplicates selected indices,
then inserts the exact visible user prompt up to 512 Unicode code points,
excluding injected documents. Longer messages retain their index. The model
can describe key details in prose.

| Actual generation allowance (tokens) | <2,000 | 2,000–3,999 | 4,000–7,999 | 8,000–15,999 | 16,000–31,999 | ≥32,000 |
|---|---:|---:|---:|---:|---:|---:|
| Maximum selected ordinary inputs | 12 | 20 | 32 | 48 | 64 | 80 |

These prompt limits are recalculated on each preflight. Effective constraints
should still appear in the handoff when their original messages are omitted.
An example handoff follows.

~~~text
<user_input index="7" type="query"><question>Which cities?</question><selection>Shanghai</selection><note>Raise the minimum to 25k.</note></user_input>
<requirement>Do not apply without confirmation.</requirement>
<attachment name="resume.md">First draft, superseded.</attachment>
<attachment name="resume.md">Current draft, local test only.</attachment>

The user narrowed the search to Shanghai. Two jobs meet the salary floor.
Check the original listings for remote days before recommending either job.
~~~

Every successful query within coverage is reconstructed from the original
call and response by tool_call_id. The application merges these records in
chronological order, independently of ordinary selection and its size limit.
Each record contains the question and actual selections, with separate
free_text and note when present. Failed, unanswered or unmatchable calls do
not supply a decision. Sensitive values are filtered. These records are
budgeted before generation. Even a plain prose reply receives the records
once. When a new summary replaces an old one they are rebuilt from the raw
prefix. The model only needs to explain how decisions affect the task.
There is no format validation on generation or restore.

The model sees a list of filenames in upload order, deduplicated internally
by file ID. The attachment tag needs only a name attribute. The model can
distinguish same-name files through brief descriptions in upload order.
Missing records are not synthesized. Thread grants and retrieval still use
the original file identities.

### Isolated history-b evaluation

For fixed maximum windows and natural trigger crossings, see the [calibrated window cuts](history-b-windows.md).

Run from backend with the six local cuts, replay database and verified local
o200k_base vocabulary. The following command runs offline.

```sh
uv run --frozen python -m tests.history_b.evaluate --mode A B B-auto B-manual B-chain
```

A uses the authorized raw view. B leaves the normal trigger in place. B-auto
sets the main window to the estimated input plus 30,000 (minimum 64,000) to
exercise automatic replacement. B-manual summarizes all committed history
before adding the probe. B-chain reuses one snapshot across all six cuts with
a 64,000-token main window. No A/B mode runs tool previews, historical file
reduction or current-turn folding. B sends the full visible historical file
blocks and tool results with source annotations. It excludes hidden artifacts.
Production retains its normal layers and estimator.

The replay counts decoded Responses fields and tool schemas with o200k_base.
It checks the configured budgets and a conservative 922,000-token input ceiling
observed in round four. Counts are estimates. Capacity failures stay separate
from paired comparisons. Each request records a payload hash and estimate.
Offline replies use a minimal mixed-format fixture to exercise normalization, restoration
and recounting. Files under dev/history-b/preflight-v5 have complete=false and
a separate preflight_passed flag. Only explicit --live runs may call the model
and write dev/history-b/evaluation-v5. Never score offline fixtures as answers.

The replay defaults to low reasoning effort. Pass `--effort medium` or `--effort xhigh` to select the same effort
for both the summary and all main requests. These runs use separate subdirectories named after the selected effort. Each call records the requested effort. In live medium and xhigh replays,
local estimates above the input ceiling are checked against the Responses input
token count endpoint. If counting fails, the local ceiling remains in force.
The diagnostic output allowance used in round five is separate from the normal
replay. See [round five](context-evaluation-round-5.md) and [round six](context-evaluation-round-6.md).

OpenAI Chat and Responses keep the closing controls in the input sequence.
Compatible gateways, Anthropic, Google and DeepSeek use one leading system
instruction and a final user-side control block after the history. This projection
is local to summary inference. It keeps the reminder at the end even for SDKs
that hoist system messages. The SDK maps typed calls and matching results to its
native fields. Preflight counts the projected messages submitted to the client.
Estimates include framing but are approximate, not provider billing counts.

### Active tool exchanges

After ordinary attachment and result reductions, the pipeline may fold older
complete exchanges in the active turn into a runtime progress block. It keeps
call IDs, status, argument and result previews, resource identifiers and available
lookup handles. Contiguous successful pages can share a range. Query exchanges
remain intact. The most recent exchange is preferred and pending image reads
retain their tool context. Raw messages remain the source for each rebuild.
Local reduction alone creates no summary event or revision. Once another user
turn arrives, the preceding turn can enter the next summary. An oversized
protected request or irreducible fixed cost blocks inference before generation.

Blank text, attempted tool calls, explicit truncation or an over-target result can receive one targeted
repair using the same history. A provider exception stops immediately. The graph
recounts the final view with live tools. Failure blocks the main call, preserving
the previous accepted coverage and revision. Interactive callers can retry or
terminate. SSE `context_compaction` uses `started`, `completed` and `failed`.
The scheduler uses synchronous checkpoint durability and publishes completion
after the child commit. Summary text and reasoning do not enter chat events.

[Version 6](../agent/compaction/durable.py) records the handoff text, user input count, exclusive raw
prefix boundary, IDs, revision, status, history digest, deletion set and handoff
digest in the existing checkpoint channel. One accepted replacement advances
revision once. Branches, changed content or resource bindings invalidate coverage.
The saver compares the locked parent with the namespace head for versioned loop and
update writes. Manual updates pin the read checkpoint. Late generations are checked
against the parent thread. On cancellation, recovery can adopt a committed child
whose prefix matches the collected raw history, including an explicit empty marker.
Prepared requests, indexes and model clients are runtime-only. There is no new table.

Older nine-field, TaskMemory v2, plain-text v3, XML v4 and v5 snapshots, including retained exceptions and
pending markers, rebuild from all raw messages. No model-generated migration
records are needed. This can require a larger summary model for a long first
migration. A failed migration leaves the old snapshot in place. Empty and pending
states never authorize inference over the trigger.

## Configuration migration

The backend does not modify a local YAML file. See [the example](../config.example.yaml).

| Setting | Behavior |
| --- | --- |
| `trigger_input_ratio` | Defaults to 0.85. With old `keep_recent_turns` or `target_input_ratio` keys, 0.80 is treated as the old default. Other custom triggers remain. Remove old keys to explicitly retain 0.80. |
| `target_input_ratio` | Ignored, including custom values. The former fraction of B has no direct equivalent. The new relative bound uses T. |
| `keep_recent_turns` | Ignored. Automatic compaction protects the active user turn. |
| `summary_base_tokens` | Positive integer S. Defaults to 2,000. |
| `summary_token_cap` | Optional positive integer. Default null uses the adaptive ceiling. |
| `summary_max_tokens` | Old 4,000 default is retired. Other explicit values migrate to the cap unless the new key is set. To keep 4,000 explicitly, set `summary_token_cap: 4000`. |

## Thread evidence and retrieval

[RegistryCache](../agent/compaction/index.py) is bounded per Supervisor and database.
It checks the immutable signature of the cached prefix before appending. Live grants
and resource deletions are checked again after generation and before using a view.
Each view requires the file IDs and injection modes referenced by its own history.
An upload queued on the same thread becomes visible only when its message enters
that history. Revoking a required grant or changing its mode invalidates the view.

[SourceRegistry](../agent/compaction/sources.py) derives an opaque reference from the thread, stable message ID (position for ID-less legacy data), kind, label, content hash and applicable record ID. The version is a full SHA-256 of the returned source before slicing. A checkpoint prefix digest detects changed content, attachment associations and copied threads. When the digest fails, the pipeline rebuilds from raw history. Runtime configuration, system prompts, hidden reasoning, error results and values matching credential patterns are excluded from the index. Pattern matching cannot guarantee redaction of arbitrary secrets in free text.

* User and assistant entries contain visible text. Legacy attachment messages contribute only a saved display prompt to the user index. Successful query answers have user references in addition to the original tool result. The question and offered options remain separate artifacts. Calls contain tool arguments. Successful result text and JSON-serializable artifacts have separate references. Retrieval outputs do not create an expanding index of copies.
* An attachment uses the exact injected text block, including its header. File IDs, names and injection modes come from the trusted ingestion layout. Later references point back to the corresponding injected version. Listing and reading require a thread-file association. OCR uses the same text paging path. A `file` entry identifies image pages. The prompt attachment list escapes names and deduplicates by stable ID in order of first appearance.
* A parsed analysis artifact anchors a resume or JD reference to a specific operation. Reading compares the repository projection (raw text and sections or JD result) with the historical artifact. A match returns the verified projection. A changed projection returns the historical bytes with origin `checkpoint_artifact_record_changed`. A missing row produces `deleted`. The business projection, its tool result, serialized artifact and matching call share the same deletion policy. Source listings omit these aliases. Prepared requests suppress the deleted arguments and use an explicit error result for the operation and its historical read pages. Sibling calls remain independently accessible. The original chat and checkpoint artifacts remain intact. This does not erase independent user messages or prose already written by the assistant. A record ID alone grants no access.

[Retrieval tools](../agent/compaction/retrieval.py) accept no thread ID, file path, URL or arbitrary database selector. Each JSON response is capped at 1,024 estimated content tokens. Framing, call arguments and parallel results still count toward B.

* `list_context_sources(kind="", offset=0, limit=8)` returns up to 20 entries in checkpoint order. Kinds are `user`, `assistant`, `call`, `result`, `artifact`, `attachment`, `file`, `resume` and `jd`. Continue with the returned item offset and same filter. User entries include their original one-based index, even if not selected for the handoff.
* `read_context_source(ref="", offset=0, limit=2000, keyword="", field="", version="", index=None)` accepts either a ref or the stable index of a user source in the current thread. For example, `read_context_source(index=3)` needs no previous listing. It reads a character range of the saved content or a top-level JSON field. Literal matching starts at offset. The response gives the actual offset, length, version, origin, untrusted fragment, omission flag and next offset. Continue without the keyword and keep the same field. A null next offset means the end of the selected content. A nonzero start still means some text was omitted. Unknown and unauthorized references share an error to avoid disclosing existence. A mismatched requested version yields `version_mismatch`.

For original pictures, audio or video, use `read_media_attachment` with
the file ID and optional region or time interval. For private pasted text,
use `read_pasted_text`. Omit the ID to list originals visible in this run.
Both tools stay available after a handoff and when compaction is off. The
most recent parallel tool results reach the next inference before historical
tool truncation applies. See [chat attachment limits](chat-runs.md#reading-media-attachments).

Current-turn reduction keeps the latest attachment tool exchange intact,
including parallel calls. When space is tight, it can shorten the accompanying
assistant prose. Explicit media reads reserve space for the clip and its
description before pasted text is paginated. After inference succeeds, the
checkpoint stores the page with the continuation offset that the model received.
Historical previews retain this offset when truncating the text. Context estimates
include eligible automatic images and use media metadata without encoding the originals.

For rendered document pages and older embedded images, use
`list_context_sources(kind="file")` followed by
`read_context_source(ref=..., offset=0)`. Offset selects a single zero-based
page. A vision model gets the actual authorized image block on its next inference.
The temporary page counts toward T and stays with the active read until delivered.
Tool history contains a handle, never a copy of the pixels. A text-only selection
gets `vision_model_required` for an image read. Earlier recognized pictures can be
represented by handles when switching models. Chat stores new pictures as
references and projects supported media only into the current request.
Missing grants or ambiguous old attachment
layouts block unsafe raw fallback. A summary records known uses and conclusions
only. Original files, OCR, image bytes and full documents stay out of the manifest.

The request layer preserves explicit previews for large retrievable results and
validates complete parallel exchanges. Three repetitions of an identical retrieval
exchange or a cycle of up to four exchanges in one turn block further inference.
The comparison includes the tool name, effective arguments and result, ignoring
generated call IDs and argument key order. For the two retrieval tools, omitted
arguments compare equal to their declared defaults. Different keywords, source
references, filters or page ranges remain distinct even on identical empty results.
This comparison leaves the recorded tool calls and business arguments unchanged.
The same check includes business calls when the prepared view reaches the
automatic threshold, including a first long turn without a previous handoff. New pages, changed work and new user turns permit progress.
The safeguard imposes no lifetime limit on successful handoffs.
