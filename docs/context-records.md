<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Context records (schema 1)

A context record says how large one Claude Code conversation's context is, whether its prompt cache is warm,
and what the next prompt would cost. herdr-kit reads records and never writes them: `hk context` and the
Context tab show them per agent, and the compact daemon (`hk compact`) sizes agents from them. Any program can
write records; this page is the interface. One writer is context-steward-plugin, a Claude Code plugin (any
writer that follows this page works the same).

Without records herdr-kit still works: agents show `no record`, and the compact daemon sizes an agent from its
own transcript (`[compact] size_source`, docs/reference/compact.md).

## Where

- One file per conversation: `<state_dir>/<session id>.json`, where `<state_dir>` is `[context] state_dir` in
  the herdr-kit config (docs/reference/configuration.md, Configuration) and `<session id>` is the Claude Code session id of the
  conversation (Herdr reports it as the agent's `agent_session`). A writer is configured to write into the same
  folder herdr-kit reads.
- A session id that contains `/` or starts with `.` is never read.
- Write the whole file at once (a temporary file in the same folder, then rename it over the record): herdr-kit
  reads at any moment, and a half-written file shows as `unreadable record` until the next write.
- Write after every turn of the conversation (a turn of a background subagent may write too). herdr-kit
  compares `updated_at` with the conversation's transcript: a record more than 120 seconds older than the
  transcript's last main-thread turn is treated as stale, and the transcript's size wins.

## Format

A UTF-8 JSON object. Fields herdr-kit does not know are ignored, so a writer may add its own. Times are
ISO 8601 (`2026-01-31T12:00:00Z`; a time without an offset is read as UTC). A number is a JSON number (not a
string, not `true`/`false`).

| Field | Type | Needed | What herdr-kit does with it |
|---|---|---|---|
| `schema` | integer | recommended | `1` for this page. A record with a higher number is shown as an error ("newer than herdr-kit reads"); a record without one is read as schema 1. |
| `session_id` | string | recommended | The conversation's id, the same as the file name. Not read today (the file name is). |
| `conversation_id` | string | optional | The Claude session id of the conversation the record describes now; its transcript is `<Claude config dir>/projects/*/<conversation_id>.jsonl`. Equal to `session_id` at start; after `/clear` the same record file gets the new conversation's id. herdr-kit reads the transcript under this id, or under the id Herdr reports when that transcript is newer (Lookup). An empty value, or one with `/` or starting with `.`, is ignored. |
| `updated_at` | time | yes | When the record was written. Freshness against the transcript, the start of an agent's idle time, and whether a record is newer than a `/clear` the daemon made. |
| `model` | string | optional | Shown in the Context tab. |
| `context_tokens` | number | yes | Tokens in the main conversation's context now: input, cache read and cache write of its last main-thread request. The compact thresholds are compared with it. |
| `recache_tokens_if_cold` | number | optional | Tokens a cold cache has to write again on the next prompt. Default: `context_tokens`. |
| `cache.expires_at` | time | recommended | When the prompt cache goes cold. Warm or cold is decided from it at read time, since a cache goes cold without a new record. Without it the Context tab shows no cache state and the compact daemon counts the cache as cold. |
| `cache.ttl_seconds` | number | optional | The cache lifetime (300 or 3600). Picks the 1-hour cache-write price at 3600 and above. Default 300. |
| `cache.last_request_at` | time | optional | The last request that sized the context (its last usage). Decides whether `compact` is newer than it. |
| `cost.next_prompt_warm_usd` | number | optional | Cost of the next prompt with a warm cache. Default: `context_tokens` × `cost.prices_per_mtok.cache_read` / 10⁶. |
| `cost.next_prompt_cold_usd` | number | optional | Cost of the next prompt with a cold cache. Default: `recache_tokens_if_cold` × the cache-write price (`cache_write_1h` or `cache_write_5m` by `ttl_seconds`, else `cache_write`) / 10⁶. |
| `cost.prices_per_mtok` | object | optional | Prices in USD per million tokens: `input`, `cache_read`, `cache_write_5m`, `cache_write_1h`, `cache_write`. Used only for the defaults above. |
| `cost.session_total_usd` | number | optional | Not read today. |
| `herdr.session`, `herdr.pane` | strings | recommended | The Herdr session name and pane id the agent runs in (`HERDR_SESSION`, `HERDR_PANE_ID` in the agent's environment). After `/clear` Herdr reports the new conversation's id while a writer may keep writing the record it started with; the pane ties the two together. `hk doctor` also counts, per configured session, the records written in the last 7 days that name it. |
| `compact` | object | optional | A compact (auto, `/compact` or one a plugin asked for) since the last request: `{"trigger": "auto" \| "manual" \| "plugin", "at": time, "pre_tokens": number, "post_tokens": number}`. Read by `hk context` only (display; the compact daemon does not read it). Valid only when `at` is after `cache.last_request_at` (without `cache.last_request_at` it is not used). A writer that sets it also sets `context_tokens` and `recache_tokens_if_cold` to `post_tokens`; `hk context` then shows `post_tokens` as is on a cold cache, and the COMPACT column `auto 14:05 319k→42k`. Without it, `hk context` looks for the newest `compact_boundary` in the transcript instead (see below). |
| `ended_at` | time | optional | The conversation ended (for example on `/clear`). A record whose `ended_at` is not older than its `updated_at` is skipped when an agent is looked up by its pane; writing to it again later (a newer `updated_at`) makes it live again. |

## After a compact

Claude Code writes a `compact_boundary` entry into the transcript when a conversation is compacted, and the
next request is what sizes the new context. Until then a record still shows the size before the compact. `hk
context` corrects that for display:

1. the record's `compact` field, when it is valid (`at` after `cache.last_request_at`); the transcript is not read;
2. else the transcript (`<Claude config dir>/projects/*/<session id>.jsonl`, read from its end): when its newest
   `compact_boundary` is newer than both `updated_at` and the last main-thread turn with usage, the agent shows
   that boundary's `postTokens` as is (no overhead for the system prompt and tools is guessed),
   a cold cache, costs from that size, and `last_compact` in `hk context --json`.

A transcript written more than 10 minutes after `updated_at` with no such compact marks the record `stale`
(`"stale": true` in `--json`, `⚠ stale record` in the table): the writer may have stopped. The numbers shown are
still the record's. One cause seen: a writer started through a tool-manager shim (mise) that exits with an error
in a folder whose mise config is not trusted; `hk doctor` warns about an untrusted mise config in herdr-kit's
own folders. A compact followed by more turns does not correct a stale record (only the writer knows the new
size): the row keeps the flag until the writer writes again, and the fix belongs to the writer.

## Lookup

For each Herdr agent herdr-kit reads `<state_dir>/<agent's session id>.json`. When there is no such file, it
takes the newest record (by `updated_at`) that names the agent's Herdr session and pane in `herdr` and has not
ended.
A nested non-interactive `claude -p` run inside the pane also makes Herdr report that run's id. So when the
record under the reported id has ended or does not name this session and pane in `herdr`, and the pane has a
live record updated within the last 6 hours, herdr-kit uses the pane's record, whichever of the two was updated
last.

The conversation (its transcript) is chosen from two candidates: the chosen record's `conversation_id`, and
the id Herdr reports unless it is a nested run's id (the record replaced its record). When they differ, the one
whose transcript was written last wins, and one with a transcript beats one without: right after `/clear`
Herdr already reports the new id while the writer may still carry the old `conversation_id` until its next
write. A tie, or no transcript for either, keeps `conversation_id`. Without `conversation_id`, it is the record's
`session_id` when the pane's record replaced a nested run's record, else the id Herdr reports.

Without `conversation_id`, a record that replaced a nested run's record may describe a conversation that went
on under a new id after `/clear`. When the transcript under its `session_id` was last written more than 120
seconds before the record's `updated_at`, the compact daemon takes no action on the agent (`nested run:
conversation unknown`), because it cannot tell which transcript to read. `hk context` still shows the record's
size.

## Example

A minimal record:

```json
{"schema": 1, "session_id": "0b0e5f3a-1c2d-4e5f-8a9b-0c1d2e3f4a5b", "updated_at": "2026-01-31T12:00:00Z",
 "context_tokens": 182000, "cache": {"ttl_seconds": 3600, "expires_at": "2026-01-31T13:00:00Z"}}
```

A full record:

```json
{
 "schema": 1,
 "session_id": "0b0e5f3a-1c2d-4e5f-8a9b-0c1d2e3f4a5b",
 "updated_at": "2026-01-31T12:00:00Z",
 "herdr": {"session": "work", "pane": "w2:p1"},
 "model": "claude-opus-4-1",
 "context_tokens": 182000,
 "recache_tokens_if_cold": 180000,
 "cache": {"ttl_seconds": 3600, "last_request_at": "2026-01-31T11:59:40Z", "expires_at": "2026-01-31T12:59:40Z"},
 "cost": {"next_prompt_warm_usd": 0.12, "next_prompt_cold_usd": 1.35, "session_total_usd": 14.3,
          "prices_per_mtok": {"input": 5, "cache_write_5m": 6.25, "cache_write_1h": 10, "cache_read": 0.5}}
}
```

## Versions

The format is versioned by `schema`. A change that only adds optional fields keeps the number; anything else
(a field renamed, removed or read differently) raises it, and herdr-kit reads the new number only in a release
that says so in its changelog. A writer keeps writing the number it was built for.
