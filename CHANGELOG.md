# Changelog

All notable changes to **`imperal-mcp`** - the exoskeleton for your AI coding agent: memory across sessions,
a live code map, undo for every change and a fact check of every name, file and number it states, as a local stdio MCP server for any agent
(and Imperal apps built and run from it) - are documented here. Depends on `imperal-sdk`.

Needs the kernel and gateway of the same day (package 0.8.5: a new message is decided first, a run started in the
background is proven by the read of its log, WORLD takes the code map's commit, and more).

## 0.9.40 - 2027-01-01

`imperal-sdk>=6.23.1` & `requires-python = ">=3.10"` alignment, 4-lane `X-Imperal-Lane` transport isolation, code-index diff-sync Step D, and automatic PoP/401 recovery.

- **SDK & Python baseline (`imperal-sdk>=6.23.1`, Python 3.10+).** Raised `requires-python` to `>=3.10` and bumped `imperal-sdk` / `imperal-sdk[universal-index]` to `>=6.23.1` (bringing canonical `TransportLane`, `PaymentMethod` / `PaymentProviderInfo`, `imperal_sdk.view_spec`, and forward-compatible Gateway models).
- **Canonical 4-lane transport headers (`X-Imperal-Lane`).** `ImperalClient` and `localproxy` now tag every Gateway request with lowercase `X-Imperal-Lane` (`control | interactive | data | background`) matching Master Spec v1.1 Section 3.2.
- **Code-index diff-sync Step D.** When `POST /v1/memory/code/sync/plan` confirms `current: true` with nothing to upload or remove, `ImperalClient` skips the redundant empty `POST /v1/memory/code/sync/apply`, avoiding unnecessary vault work.
- **PoP identity stat-validation & 401 auto-recovery.** `pop.load_or_create_identity` re-reads `pop.json` automatically on `(path, mtime_ns, size, ino)` changes; `auth._refresh`, `ImperalClient._request`, and `localproxy._Door` automatically reload PoP identity and retry once on `pop_device_mismatch` / `pop_key_mismatch` / `pop_expired` / `pop_nonce_reused`, refresh `X-Device-Id`, fail-fast cleanly on terminal device mismatch, and reset the code-sync 401 circuit-breaker on `pop.json` updates.

## 0.9.39 — 2026-12-26

401 refresh circuit-breaker, universal usage extraction, and `imperal-sdk>=6.19.7` upgrade.

- **401 refresh circuit-breaker.** Stops repeated unauthorized sync/polling loops after revoked/expired sessions fail refresh, backing off cleanly without triggering 401 storms.
- **Universal usage extraction.** Extracts canonical `usage` metrics (`steps`, `tool_calls`, `turns`, `tokens`, `input_tokens`, `cache_read`, `cache_write`, `output_tokens`, `credits`, `cost_usd`, `worked_ms`, `byollm`, `source`) for MCP/Claude sessions.
- **Latest SDK baseline.** Raised dependency pins to `imperal-sdk>=6.19.7` (with Coworking v2, Realtime Chat Sync v1, and Gateway OpenAPI 439-path contract alignment).

## 0.9.38 — 2026-12-22

Single-flight 401 token refresh hardening (`stale_access_token`) and canonical User-Agent headers via `imperal-sdk>=6.19.2`.

- **Single-flight 401 retry without double refresh.** `ImperalClient` and `localproxy` now pass `stale_access_token` into `ensure_access_token(force_refresh=True, stale_access_token=...)` on HTTP 401, preventing sibling processes/threads from revoking a refresh chain already rotated by another process.
- **Explicit client `User-Agent` everywhere.** Gateway HTTP calls in `client.py`, `localproxy.py`, and `auth.py` now send `imperal-mcp/<version>` (or the configured client name) instead of generic `python-httpx`, keeping gateway audit logs and device/client classification accurate.

## 0.9.37 — 2026-12-21

Unified zero-trust session refresh (`TokenManager`) and client identity headers via `imperal-sdk>=6.19.1`.

- **Single-owner `TokenManager` (`imperal_sdk.auth.session`).** `imperal_mcp.auth` now delegates cross-process token locking, single-flight refresh, `/.well-known/auth-config` discovery, and retry/backoff taxonomy directly to `imperal-sdk>=6.19.1`, removing duplicated refresh loops and file-lock code.
- **Canonical `client_meta_headers` (`X-Imperal-*`).** All gateway auth/MCP requests attach unified device, surface, client, and protocol metadata headers from `imperal_sdk.auth`, ensuring accurate local/remote/cloud classification in unified live-agents views.

## 0.9.36 — 2026-12-21

Canonical `imperal-sdk>=6.19.0` unification for zero-trust auth, refresh taxonomy, steering, and live-agents metadata.

- **Single-source PoP & PQ KEM (`imperal_sdk.auth.pop`).** `imperal_mcp.pop` is now a thin adapter over `imperal-sdk>=6.19.0`, eliminating ~300 lines of duplicated ES256+ML-DSA-65 Proof-of-Possession and X25519-MLKEM768 KEM code while keeping `~/.imperal/pop.json` persistence and cross-process machine locking intact.
- **Canonical 409/401 refresh refusal taxonomy (`imperal_sdk.auth.refresh`).** `_refresh()` retries transient `409 refresh_in_progress` / `claim_race_lost` with jitter and treats only explicit terminal 401 verdicts as re-login required, preventing accidental sign-outs during concurrent token refresh.
- **Canonical steering & live-agents headers.** Pending-steer/ack paths delegate to `imperal_sdk.steering`, and gateway requests attach `X-Surface`, `X-Client-Name`, `X-Device-Id`, and `X-Device-Name` so active MCP sessions appear accurately in unified live-agents views across Panel, Desktop, and Mobile.

## 0.9.33 - 2026-12-13

Signing in by code shows a QR, and the approving page names who asks.

- **A QR in the terminal.** `imperal-mcp login` draws a QR of the link with the code already in it (scan it with a phone), and prints that link too; the plain code stays for typing. New dependency: `segno` (pure Python).
- **Who asks to sign in.** The sign-in request names this app (`cli`), its version, this computer and its system, so the panel's approving page shows them before you approve.

## 0.9.32 - 2026-12-13

A destructive tool asks the person again, and a code-gated call names the device request.

- **Deleting works again.** The consent question of a destructive tool (`run_write_tool`) was refused by the MCP host before the person was asked ("Elicitation schema field 'decision' must be a primitive type"): its `decision` was a `Literal`. It is a plain string with its three choices as an `enum`; anything else is still a refusal.
- **A code-gated call names the device request** the person can approve.
- **`depends_on`** is documented in the task tool and the exoskeleton instructions.

## 0.9.31 - 2026-12-07

Windows cross-drive and UNC path safety across workspace and code-search helpers.

- **Safe relative paths on Windows.** `_normalize_search_matches`, `_resolve_in_workspace`, and workspace repository detection now use `imperal_sdk.paths.rel_within` instead of raw `relpath`/`relative_to`, preventing `ValueError: path is on mount ...` crashes when a symlink, drive letter, or UNC share crosses mounts.
- **Dependency bump.** Requires `imperal-sdk>=6.18.2`.

## 0.9.30 - 2026-12-05

The hook's short frame is the default, and a watch from a replaced install ends instead of retrying.

- **The short frame first.** The protocol no longer tells the shell to call the frame tool at the start and after every change: the prompt hook already puts the short frame in context each turn. The frame tool is called only when that frame says the step needs more, or no hook runs in the shell.
- **A watch on a replaced install ends.** When an upgrade moves imperal-mcp (for example onto another Python), a running `imperal-mcp watch` says once "this install was replaced -- start the watch again" and exits with code 3, instead of retrying a dead install forever. A network blip is still retried.

## 0.9.29 - 2026-12-05

The door sees every argument, and the client's settings come from the admin (needs the gateway and kernel of the same day).

- **The door judges the whole call.** The pre-call check gets the same normalized call as the turn's record, plus the shell's real tool name and the whole raw input (secrets masked). Only the shell's own tools are normalized: another server's tool with a `command` keeps its name and every argument. A key the normalization leaves out (a sandbox switch, MultiEdit's edits) or a masked secret is named to the kernel, which raises the call to the confirmation level; the client never turns such a call into a silent allow.
- **Plain reads from the SDK contract.** A call passes with no network only when every tool in it is one the SDK's tool contract marks read; the client keeps no list of tool names.
- **Settings from the admin.** Frame size, inbox interval, check timeouts and limits are served by the gateway from the admin's settings (`GET /v1/client/config`) and cached for ten minutes; the built-in values are only the fallback for an older gateway.
- **The inbox lease follows the server.** Its lifetime and renewal come from the gateway's answer, and a watch that is stopped (a monitor's timeout) releases the lease at once, so the next watch is not kept waiting.

## 0.9.28 - 2026-12-05

Faster hooks, a door before risky calls, and the agents' inbox delivered exactly once (needs `imperal-sdk>=6.18.1` and the gateway of the same day).

- **A short frame first.** The prompt hook asks a short frame that answers in about a second and a half (p90 9.4 s -> 2.2 s); the step's full frame is built beside it and the frame tool reuses it, paid once per step.
- **One request on Stop.** The turn's last calls and the answer check travel in one request (Stop p90 3.6 s -> 1.4 s); the hook sends how long it can wait.
- **The proof an answer was checked under.** Stop shows the proof mode when it is stricter than the account's floor, and the reason.
- **Late corrections.** A check that finishes after the answer was delivered reaches the person first, as a correction of that answer.
- **A door before risky calls (PreToolUse).** Plain reads pass at once with no network. Every other call is graded by the server; a remote write, a release, a deletion or money runs only after the person writes `CONFIRM <code>` - exactly that call, once. No answer, an unknown answer or a broken hook means "ask", never a silent allow; the whole call is judged.
- **The agents' inbox, exactly once.** Letters from the person's other sessions are leased by one reader, acknowledged after they are shown and delivered again only if they were not; each carries its sender and id.
- **Secrets masked before they leave.** Read spans, what the shell told the person and vault writes go through the SDK's one masker.
- **One connection for the hooks.** The running server lends its keep-alive gateway connection to the hooks over a private local socket (about a third less per call); without it the hooks call directly as before.
- **Dependency bump:** requires `imperal-sdk>=6.18.1` (the masker's linear-time fix on hostile input).

## 0.9.27 - 2026-12-03

Every call reaches the kernel once, in the order it was made (needs kernel k136 and the gateway of the same day).

- **Oldest first.** A turn whose calls do not fit one request sends the oldest first; the newer ones wait behind them. Before, the newest went first and the older ones after them - a file written and then appended to reached the kernel appended first, and the kernel said the file was replaced.
- **Each call numbered.** Every call in the spool carries its own number (`seq`); the kernel accounts the calls in that order whatever request carries them.
- **Nothing dropped silently.** A long turn's calls go ahead of the frame as free records, in order. When the spool must let calls go (nothing could be sent for long), one line in their place says how many and which numbers. The older words of the session (requests, answers) go first as well.
- **A resent frame is accounted once.** The frame carries its outbox id (`client_event_id`), as a record does: a frame resent after a lost answer is framed again, its calls are not accounted twice.

## 0.9.26 - 2026-12-02

Remote code-map sync without `422 not indexable` loops (needs `imperal-sdk>=6.17.1`).

- **No more sync loops on non-indexable paths.** Server-side sync now filters non-indexable paths (such as secret-named files) before upload using the same `indexable` rule as the vault, recovers cleanly if the vault rejects a path with `422 not indexable` instead of retrying the same batch forever, and surfaces excluded paths in tool responses (`orient`, `repo_profile`, `search_code`, `graph_slice`, `impact_of_change`, `contract_slice`, `grep_code`).

## 0.9.25 - 2026-11-30

Agent-to-agent threads (needs `imperal-sdk>=6.16.0` and kernel k94+).

- **`message_session` thread parameters.** `message_session` now accepts optional `reply_to` (message id being
  answered), `about` (short topic/item tag), and `expects` (`"answer"`, `"check"`, or empty) and forwards any non-empty
  fields to `/v1/memory/frame/lens`, while keeping bare calls unchanged.

## 0.9.24 - 2026-11-27

- **The inbox folder is the user's alone.** 0.9.23 closed each session's folder but left `~/.imperal/inbox`
  itself readable by other users of the machine: they could not read a message, they could see the names of the
  sessions. Both are now closed, and a folder left open by 0.9.23 is closed by the next message.

## 0.9.23 - 2026-11-27

A message between sessions arrives whole. No kernel or gateway change is needed.

- **`imperal-mcp watch` keeps every message whole and says where.** A shell shows about 500 characters of a
  notification line, and the watch itself cut a message at 700: an agent read the first third of what its peer
  wrote and answered that. Every message is now written whole to a file of its own
  (`~/.imperal/inbox/<session>/<time>.md`, readable by the user only, the newest 300 kept), and the line says
  first who wrote, how long the message is and where the whole of it is - then how it starts. A message of up to
  260 characters rides whole in the line. Nothing about what is stored or sent changes: the kernel already kept
  each message whole in the session's conversation.

## 0.9.22 - 2026-11-26

Signing out by itself. One day of the gateway's access log: the token refresh was refused 1381 times and granted
703 times, every refusal from four addresses of these clients. No kernel or gateway change is needed.

- **One refresh at a time on a machine.** A machine holds one credentials file and several processes read it - the
  terminal, the MCP server, the watch, a hook on every turn. The lock on a refresh reached one process only; two
  processes refreshing the same token more than the gateway's 30 s apart looked like a stolen token and the whole
  session was revoked. A lock file beside the credentials now serialises the refresh across processes, and under
  it the disk is read again: a sibling that refreshed meanwhile leaves nothing to ask for.
- **A refusal is heard once.** A token the gateway refused is remembered by its hash; no process of the machine
  asks for it again until a sign-in writes a new one. A failure that is no verdict (5xx, network) is not
  remembered.

## 0.9.21 - 2026-11-20

The work that can wait (spec 2026-11-19). Needs imperal-sdk 6.8.1, webbee 0.7.18 (the [code] extra) and the kernel of
the same day.

- The plan's rule names the item that waits: an item that waits or cannot be finished is marked blocked or cancelled
  with `blocked_on` = what for. The kernel never held a turn on such an item; the rule named only an item that cannot
  be finished, so an item waiting for a background run stayed in progress and held the turn.

## 0.9.20 - 2026-11-15

The truth architecture (spec 2026-11-14): the client is thin -- what the SDK, the vault and the kernel compute, it takes
from them. Needs imperal-sdk 6.7.1, webbee 0.7.17 (the [code] extra) and the kernel, gateway and vault of the same day.

- One tool contract (`imperal_sdk.tool_contract`): names, descriptions and parameters of every tool come from it; the
  same set as Webbee's.
- Lines are counted by the SDK (`wc -l`): outline, read_symbol and the hooks agree with the file (a file ending in a
  newline was one line longer).
- checkpoint_diff of an unknown checkpoint is an error naming the ones that exist; checkpoint_rollback takes `paths`
  and rolls back a file in a nested repository.
- Hooks: every tool's text goes through the one masking door (another MCP server's too -- its secrets and a person's
  data masked, never only its name); the request goes whole (`given`); the steps wait in an outbox under their
  `client_event_id` until the kernel answers their `seq`; the kernel's marks come back as `systemMessage`.
- A secret file reaches the kernel by its form (owner 2026-11-15): a settings file's keys with every value masked, key
  material as its line count; a command that used a secret file of this machine loses exactly that file's values; one
  that may read it elsewhere or from history (ssh, docker, cd, git, -C) goes as a settings file. The withheld-words
  fingerprints are gone.
- No embedding on the client: the vault embeds every chunk and query with one multilingual model.
- run_write_tool / get_app: an app of the marketplace (a system extension) is found when it is not the user's own.

## 0.9.19 - 2026-11-14

Found by the live check of 0.9.18, with the kernel of the same day. Floors unchanged.

### Fixed
- A number beside an ISO date or an IPv4 address is judged apart from it: "package 4 2026-11-14" reached the kernel
  as "package <PHONE>". A phone in groups (+1 (555) 123-4567) is still masked.
- Sign-in on Windows: a signed-in session no longer looks failed when the e-mail lookup after it breaks (a reset
  connection, WinError 10054) -- the tokens are saved, the answer is "(unknown)"; an unreachable gateway at the start
  is said as a sign-in failure, never a raw traceback; saving the credentials waits (up to ~1.5 s) while another
  process or a virus scan holds the file -- a refresh no longer leaves a revoked token on disk.
- On Python 3.7-3.9 the launcher reads this install's release from the dist-info beside the package: the metadata
  search took a left-over older install first on sys.path and set up a runtime of that old release.

## 0.9.18 - 2026-11-14

Found by the live check of 0.9.17, fixed with the kernel of the same day. Floors unchanged (imperal-sdk 6.6.1, webbee
0.7.15).

### Fixed
- Numbers of six digits or more side by side (`kill 3846252 3846258`: two process ids) are separate numbers, each
  judged on its own: they reached the kernel as `kill <CARD>`. A phone or card number written in groups or unbroken is
  still masked, and so are two of them side by side.
- A masked card number keeps the space after it (`<CARD> <CARD>`, not `<CARD><CARD>`).
- `ListAgents` and `TaskOutput` send their answer, like `Agent` and `WebFetch`: what the agent read about its
  agents reached the kernel as a name only, and the final's check said nothing showed it.

## 0.9.17 - 2026-11-14

What 0.9.16 showed in use, fixed with the kernel of the same day. Floors unchanged (imperal-sdk 6.6.1, webbee 0.7.15).

### Fixed
- A prompt's HEAD reads are sent as the hook's own measure (`"measure": true`): WORLD takes them, the request's
  calls, the path and the step review never do (a frame said "12 calls: bash x12" before the agent ran anything, and
  the review called the agent repeated and "not moving" for them).
- `ToolSearch` and `Skill` keep the argument that tells one call from another (two different searches were called
  one call made twice); another server's tools still send only their name.
- The shell's "Shell cwd was reset to ..." line is no longer part of a command's output (a write with no output read
  as "the same output again").
- Each call carries `duration_s`, the seconds since the session's previous event: a request's time is measured (every
  frame said "0m00s spent").
- A git commit, push, pull, reset or checkout run over ssh in a server repository the code map holds starts one
  detached `imperal-mcp sync-host <alias> <root>`: the map follows it (it said "synced 11h ago" after two commits).
- The personal-data mask reads a table's columns apart: `ps` printing "3846258       00:55" reached the kernel as
  "<PHONE>:55", and the final's check said no output showed the PID the agent had read. Phones are still masked.

### Added
- `imperal-mcp sync-host <alias> <root>`: sync the code map of a server repository the map already holds.

## 0.9.16 - 2026-11-14

The imperal-mcp 0.9.15 field test (report 2, 13.11), fixed in every layer. Needs imperal-sdk 6.6.1 and webbee 0.7.15
(`[code]`), and the kernel and Tenant Vault of the same day.

### Fixed
- A `root` that is not there is refused; it was answered as the whole workspace.
- A folder that holds git repositories is answered per repository even with a project manifest at its top (its own
  old map answered).
- `grep_code`: a bad regular expression says what is wrong, where, and how to match literally.
- `live_sessions`: an overview within 6000 characters (`full=true` for the whole; it was 13.5 KB).
- `vault_log_read`: `offset` and `limit` count characters, and say so.
- `remember_fact`: a fact about one project is pointed to `save_repo_note`.
- `token_savings`: `graph_slice` counts the files of the definitions, never every caller's; `impact_of_change`,
  `contract_slice` and `grep_code` claim no saving (their alternative is a grep).
- Hooks: a delivered agent message is a fact of the session (the final's check called it "nothing shows it"); each
  prompt measures the HEAD of the folder's repositories and sends a changed one (WORLD kept a HEAD 9 hours old).
- ssh identity is read per simple command (`2>&1`, `|`, `&&` no longer withhold the whole call); single-quoted remote
  scripts are literal; reading a key is still withheld.
- A shell command carries the folder it started in: Claude Code drops a leading `cd` into the folder it is in and
  sends the folder after the command, so one repository's HEAD was shown as another's in WORLD.
- The final's check gets the time left of the stop hook's budget (it waited 40 s; 4 of 77 live checks took longer
  and were never checked).

## 0.9.15 - 2026-11-13

The imperal-mcp 0.9.14 field test, fixed in every layer. Needs imperal-sdk 6.6.0 and webbee 0.7.14 (`[code]`), and the
kernel, vault and extensions of the same day.

### Fixed
- `run_read_tool` / `run_write_tool`: a tool the app does not have is named as unknown, with the app's tools (was
  "this MCP runs read-only tools only").
- `remember_fact`: `scope` is `global | task | surface`, refused otherwise before any call; the vault now keeps scope,
  tags and lifecycle (every fact read back "global").
- `save_repo_note` names the repository by its key (or full path), never a bare folder name the store matched as a
  fragment of another repository's path; `recall_context` asks for three times the limit and cuts after dropping other
  repositories' notes, so a note just saved is found.
- `upload_file` says when File Reader returned no `document_id` (it came back null; File Reader now returns it).
- The IR spec and example: `{id, op, args}`, `update` takes `set`, parameters as `{{event.x}}` -- the shipped example
  stored an empty url.
- Search: words of any script; when the index answers only by meaning and no hit holds a query word, the files are read
  for the words, and the meaning-only hits follow, marked weak (a Russian quote of a comment found unrelated tests).
- `impact_of_change` passes the index's summary and by-name list through: a file that only imports a name is named.
- `graph_slice`: a symbol's text is clipped to 80 lines, callers and callees once and at most 15 each with their
  totals; `bounded()` also cuts inside nested entries (an answer was about 38 KB).
- `contract_slice`: one contract per method, route and handler (four copies of one repository were four results); one
  answer per repository key in a folder.
- Hooks: WebSearch, WebFetch and subagent reports reach the kernel, scrubbed like a command's output -- the stop hook
  held every claim taken from them; a prompt names the repository key of the shell's current folder (the focus sat on
  a 14-day-old copy).
- `token_savings` measures the saving on the real files (owner 2026-11-13, replacing spec A6's "no saved figure"):
  every distinct local file the answers pointed to, read whole once, against what the tools returned, with a token
  estimate (4 characters each); answers with no local file behind them (a server's) are counted apart, never as a
  saving. Live on this repository: 4 calls, 2 files, 192 798 characters a whole read against 11 450 returned (94.1%).
- A hook test that flaked about 1 run in 10 (a hex fingerprint can hold the letters b-a-d).
- The listings and README say "a fact check of every name, file and number it states" instead of "a hallucination
  check": the check matches what the agent states against what it read and ran, not every kind of model error.

## 0.9.14 - 2026-11-13

A new agent's first minutes, measured on a fresh install from the MCP Registry with no account.

### Fixed
- The MCP Registry and the Claude Code plugin files described the 0.2 package ("build and deploy Imperal IR apps"):
  the version moved on every release, the words never. They now say what PyPI says, and a test holds them together.
- The registry's install (`uvx imperal-mcp`) has no `[code]` extra, so every code tool failed; orient answered a bare
  "No module named 'webbee'". The registry entry now runs `uvx --with imperal-mcp[code] imperal-mcp`, and a code tool
  started without the extra says what to install (pipx, uv tool, or `--with` for uvx) instead of a raw import error.
  The extra stays optional: webbee's own environment carries imperal-mcp without it.
- `checkpoint_diff` took `paths` and echoed them back, yet always answered the whole diff: `paths` now narrows it to
  those files and folders.
- `grep_code` read only the code index's files, so a string in `server.json`, a README or a CI file was "not found".
  It now reads every text file git tracks, code first, under the rule `read_symbol` keeps (never a secret file), and
  never a dependency or build folder, a lock file, a binary or a file over 2 MB.

### Added
- `login` tool: an agent signs its user in itself. The first call gives a link and a short code to show the user, who
  approves in any browser; the device grant keeps polling in the background and the next call says whether it is done.
  No restart: the client reads the saved credentials on each request. Every "not logged in" now points at it.

### Changed
- Every tool's title and description rewritten for an agent: what it returns and when to reach for it, in one or two
  sentences; parameters whose name does not say it (`read_symbol` name, `task` items, `state_lens` section, ...) carry
  a short hint. The schemas lost the generator's noise (a title per field, `anyOf [type, null]`), and a docstring's
  indentation no longer reaches the agent as runs of spaces. What a session loads: 23 945 -> 19 584 characters
  (tool list 20 239 -> 17 231 with one tool more, protocol 3 706 -> 2 353).
- `outline` sends each symbol once (the readable map); `full=true` adds the JSON list. On `exoskeleton.py`: 20 562 ->
  6 906 characters.
- The tool list opens with the code and memory tools; the eight Imperal-app tools come last.
- The protocol every session gets is 2 353 characters instead of 3 706: the same loop (frame first, proofs,
  learned/expect/need), plainer words, no command tone.

## 0.9.13 - 2026-11-08

### Fixed
- The secret scrub hid a decimal measure under a key named token (`'token': 11.24`, seconds to a first token): the
  kernel then held the number as seen in no output. A key that is secret only by "token" keeps a decimal fraction;
  whole numbers (a one-time code) and every credential shape stay redacted.

## 0.9.12 - 2026-11-08

### Fixed
- Claude Code: a subagent's tool call (the hook payload carries `agent_id`) went into the parent session's spool, so the
  kernel took it as the parent's own work; one became the parent's "last check" at its final. A subagent's calls now
  go to their own spool and, at the parent's stop, to their own kernel session. Needs kernel rel-20261108-015609
  (the stop hook sees every output the task got).

## 0.9.11 - 2026-11-07

### Fixed
- Claude Code: a failed tool call (a command with a non-zero exit, a tool error) is its own hook event,
  `PostToolUseFailure`; the hook never listened to it, so no failed test run, no `grep` that found nothing, no command
  ending in an error reached the kernel -- and its claim check called their output unseen. `imperal-mcp setup` now
  registers the hook for it; the call is recorded with its output (`error`: "Exit code N" and what it printed) as
  failed. Run `imperal-mcp setup` once after upgrading.
- `server.json` and the Claude Code plugin files carry the package version again (0.9.10 left them at 0.9.9).

## 0.9.10 - 2026-11-07

### Fixed (the owner: the stop hook must always be right by the facts)
- A date-time (`2026-11-07 12:15:12`, every `git log --format=%ci` and log line) and a hex id with a letter (a commit
  `573a3a63`) are never masked as a phone: they reached the kernel as `<PHONE>:15:12`, and the kernel's claim check
  called a commit time the agent truly read invented. Phones are still masked.
- An output withheld as a secret file's (a command that sources `.env`) still never leaves the machine; the hook keeps
  keyed fingerprints of its words (this machine's own key, the words never on disk) and the final names the answer's
  own words they held (`withheld_seen`), so the kernel no longer calls them unseen. Needs the gateway and kernel of the
  same day; an older gateway drops the field and the kernel calls such claims unproven, never false.

## 0.9.9 - 2026-11-07

### Fixed (Ignat's report 06.11 on 0.7.11 / 0.9.8)
- `impact_of_change` lists the code of every repository before any test: a cut answer drops tests, never the users
  in other repositories (they were cut behind the library's own tests).
- A cut answer never halves the query's own echo (`queried_symbols`), and `<list>_total` is the real count ("65
  changed together", not the 9 lines shown).
- A file found again through an overlapping repository key is listed once (5 callers were counted twice).
- A folder's `synced_at` is its newest sync, not the oldest untouched repository's.

### Security
- A password given on a command line (`mysql -p'...'`, `-pX`, `sshpass -p ...`) is redacted before anything leaves
  this machine (as the kernel does since a54e2f72).

## 0.9.8 - 2026-11-06

### Fixed (live retest of 0.9.7)
- `contract_slice` with symbols lists only the endpoints they reach (a handler, or a caller of it) plus the matches of
  an explicit `query`. A symbol's own name no longer matches as a substring: `_code` had pulled in
  `POST /v1/auth/cli/codes` of `mint_code`.
- With the vault of the same day, one file's callers are each a user. `_code` now shows its 8 calling handlers
  and the 8 endpoints they serve; before it showed one.

## 0.9.7 - 2026-11-06

### Fixed (live check of 0.9.6)
- From a folder of repositories, `search_code` / `orient` follow one order: an exact name first, then the vault's own
  `score`. Before, each repository's list was taken in turn (0.0448, 0.0333, 0.0474 ...).
- From a folder, `impact_of_change` keeps the vault's `changed_together` and its count. Before, the merge lost them:
  the summary said 7 files and the list was empty.

## 0.9.6 - 2026-11-06

### Fixed (field report 06.11 #3: a folder of nine repositories on Linux)
- `contract_slice` reaches the endpoints a change touches through their handlers' calls, each with its call chain
  (`mint_terminal_ticket -> session_for_sid`). Before, endpoints matched only their own text, so a symbol called by a
  handler got `contracts: []`. It uses `imperal_sdk.code_links.contracts_reached`, the same algorithm as the kernel.
- `graph_slice` and `contract_slice` answer at a folder of repositories. Before, they raised "is not a repository ...
  pass root=" while impact and search answered.
- `impact_of_change` reads the vault's own `changed_together` (files that only changed together in git history,
  apart from the users) with its whole count.
- Needs imperal-sdk 6.5.3.

## 0.9.5 - 2026-11-06

### Fixed (live check after 0.9.4)
- A question from a folder asks its repositories at once, eight at a time. With 21 repositories it took 78 s; now
  about 18 s the first time and about 3 s after.
- A repository that did not answer is always named (`partial`, with the reason), and its silence is never read as
  "not a definition". The SDK's timeout had vanished, and the answer said "impact_summary: not a definition in the
  graph".

## 0.9.4 - 2026-11-06

### Fixed
- The cloud graph found during a live check, vault side:
  - an impact's second step follows only the definition that calls the symbol, never a file that only changed
    together with it (depth 2 of a private helper had listed 25 unrelated files);
  - a package both repositories hold (`tests`) no longer hides the users of the package only the provider holds.
- Local answers: imperal-sdk 6.5.2 (the same depth rule).

## 0.9.3 - 2026-11-06

### Fixed (second 06.11 field report, a folder of nine repositories)

- `impact_of_change` from a folder reaches users in the folder's OTHER repositories, through the package they
  import. The vault resolves them with the package repository's own resolver, and each user is named by its path
  from the folder. Before, a change in `core/wpanel-sdk` showed none of the 47 modules that import it.
- From a folder root:
  - `search_code` keeps `semantic` and `best_match` (they read null);
  - `repo_profile` shows every repository (it showed only the first);
  - `grep_code` searches all of them (it refused with "not a repository");
  - `contract_slice` lists each contract once, with the keys that hold it (one endpoint pair came back four times).
- `impact_of_change` passes the vault's one-sentence `summary` through. Zero resolved users beside name matches
  can no longer read as "no callers".
- Repositories are found by Webbee's one rule: nested up to four levels, never inside another repository, never in a
  home folder's system trees.

## 0.9.2 - 2026-11-06

### Fixed (06.11 report)

- A folder of repositories is answered per repository. The vault is asked for each one and the answers are merged,
  with paths given from the folder and exact names first. While some repositories are still indexing, the answer is
  `partial` and names them; it is never an empty `ok`.
- `impact_of_change` gives resolved users (line, user, depth through the enclosing definition), using the same
  resolver as the vault (`imperal_sdk.code_links`). Files that only share a name are listed apart under `by_name`
  and marked; the answer is `coarse` only when it actually contains such matches.
- Go, Rust, Java, Kotlin, C#, PHP, Ruby, Vue, Svelte, Astro and TS monorepos are linked (imperal-sdk 6.5.0).

## 0.9.1 - 2026-11-04

### Fixed

- Install commands that work everywhere: `pipx install "imperal-mcp[code]"` (or `uv tool install "imperal-mcp[code]"`)
  in the README and in the hints the package prints. A bare `pip install` into the system Python is refused on Debian
  12+, Ubuntu 23.04+ and Homebrew (`externally-managed-environment`); zsh needs the quotes around `[code]`.

## 0.9.0 - 2026-11-04

### Added

- **Any folder, every file kind.** Start the server in a home folder, a folder of contracts or a mobile app: the
  workspace no longer has to be a repository. It is split into units - each repository (to depth 4), each top-level
  folder as a collection, the root files, and iCloud Drive - built in the background; the first answer comes from what
  is ready, and `search_code` says how far the build is.
- `outline` and `read_symbol` on documents, sheets, slides and mail: a DOCX's headings, a PDF's pages and bookmarks,
  a sheet's tabs, a message per mail; `read_symbol(path, "3.2 Payment terms")` (any case) or `"L120-180"`.
- `outline` of code in 20+ languages (Kotlin, Go, Swift, Rust, C#, ...).
- `search_code(query, kind="document" | "data" | "mail" | "image" | "code" | "config")` keeps one kind of file.
- `docs/universal-index.md`: what is indexed, what is never read, what never leaves the machine.

### Security

- Only code and resolution configs ever reach the vault, as before; documents, mail and sheets stay in the local
  index. Secrets by name, keychains, `.gnupg`, browser profiles, wallets, credential files, iCloud placeholders and app
  packages are never read; a unit that resolves outside the workspace through a link is never indexed.
- `outline` and `read_symbol` never open a never-read file (they read `.env` and `~/.aws/credentials` the index never
  reads), nor one inside a workspace that is itself a secret store, nor a FIFO, socket or cloud placeholder.
- Code is parsed up to 1 MB; a bigger file (a log, a dump) is read by lines with `read_symbol(path, "L<a>-<b>")`,
  streamed, never held whole.
- Needs `imperal-sdk` 6.4.1 and, for the code map, `webbee` 0.7.0 (the `code` extra pulls both in with the
  `universal-index` readers).

### Changed

- **The vault holds the code index, never the code** (owner 2026-11-04). On a server (`target="host:<alias>"`),
  `read_symbol` takes WHERE a definition is from the code map and its lines from the server itself; `grep_code` runs
  there (`git grep`). `outline` shows each definition's description. A panel connection (`ssh:`) answers where a
  definition is, with its signature and description - Webbee's tools read it there.
- README and PRIVACY name the code index among what reaches your private space, and that a file's text never does.

### Fixed

- Units see new, changed and deleted files: each built unit is refreshed before it answers (a repository through git
  every 5 s, a folder through its checksum tree at most once a minute). A start from the cache is checked against the
  disk the same way, a folder without git is cached, and a document stays a document after a restart.
- In a repository the refresh listed only code, so it evicted every document from the index at its first check; it now
  uses the index's own listing.
- `search_code(kind="document" | "data" | "mail" | "image")` answers from the local index: the vault's code map never
  holds these kinds, and asking it first answered an empty list.
- Login: a token poll answered with a body that is not JSON (a balancer's page during a restart) crashed the login with
  `JSONDecodeError`; an empty, non-JSON, 5xx or 429 answer or a network error now keeps polling until the code expires.
  The gateway's verdict is read from `detail` as well as `error` (an expired code had shown as `http 400`).

## 0.8.15 — 2026-11-04

### Fixed

- The local index catches up with the files before it answers: a stat listing (no read) at most once per 5 s, only
  changed files parsed. A server running for hours had answered `search_code` from its first snapshot -- files written
  since were missing and config files ranked first.
- A file that leaves the listing but stays on disk (just added to `.gitignore`, maybe holding keys) leaves the index
  without being read again; before, it could be re-read and sent to the vault.
- Needs `imperal-sdk` 6.3.8: a Next.js `tsconfig`'s `@/` paths survive (the vault graph links every `@/` import again)
  and a server repo syncs 7-20x faster (SFTP requests in parallel).

## 0.8.14 — 2026-10-30

### Fixed

- The queued messages the hooks hand over are cleaned the way `imperal-mcp watch` cleans them (no control or format
  character, the user's data masked), labelled by their surface, clipped (20K a message, 40K in all -- the whole stays
  in the conversation), and said as information, never as the user's words. A stop the hook already continued is
  never held again (`stop_hook_active`): the message is then a notice, no loop.
- The Claude plugin's files carry the package's version (0.8.13 shipped them at 0.8.12).

## 0.8.13 — 2026-10-30

### Fixed

- **Another agent's message reaches the shell by itself.** Webbee's message to this session was seen only after the
  user's next words (the queue was taken by a watch nobody started, or by the next frame). Now every tool call (at
  most once per 10 s) and every stop take the session's queue: a message during the work lands in the agent's context
  whole, and a turn does not end over an unanswered one.

## 0.8.12 — 2026-10-28

### Fixed
- `message_session` first writes this turn's calls to the kernel (as the stop hook does before a final): the truth
  door no longer holds a message that names files the turn has just read (their reads still sat in the spool).

### Added
- The stop hook names the answer's names that the code map does not find in the work's repos
  (`Imperal: not in the code -- ...`) -- shown, never a hold. Needs kernel 26dee3f1.

## 0.8.11 — 2026-10-27

### Added
- The instructions carry the step lines Webbee's marathon has: `learned:` / `expect:` / `need:` in each step's thought
  (frame-by-need goal 6 -- one mechanism on every surface): the kernel keeps `learned:` on its object, checks
  `expect:` (MATCH / MISMATCH) and answers `need:` in the next frame.

## 0.8.10 — 2026-10-26

### Added
- `state_lens(conversation=...)`: another session of yours working now (an id live_sessions names, e.g. Webbee's) --
  its state, its running turn's steps included (the argument used to be dropped). `live_sessions` shows the newest
  steps of a turn still running (needs the kernel of the same day).

## 0.8.9 — 2026-10-26

### Fixed
- A UUID is never masked as a phone: a panel connection id reached the frame as "ssh:0f09e3ed-78eb-4c<PHONE>…" and
  made a second, broken target. UUIDs are shielded before the digit passes, as the kernel's masker does.

## 0.8.8 — 2026-10-26

### Security
- `imperal-mcp watch` prints every field of a message plain: control and format characters (ESC, CR, LF, bidi marks)
  are taken out of the sender, the conversation and the words, and an unknown surface is named "remote" -- a message
  can never forge a second notification line or drive the terminal.

## 0.8.7 — 2026-10-26

### Added
- **`imperal-mcp watch`**: this session's messages from other agents (Webbee in a terminal, another shell) are handed
  over the moment they arrive -- one line each on stdout, for the shell's monitor (Claude Code: run it with the
  Monitor tool), so the agent is woken by the message itself instead of a timer. The kernel journals every message
  whole in the conversation and queues it for the session's idle client; the watch drains that queue. It reads only:
  it never sends, approves or answers anything. `--session <shell session id>` or `--conversation mcp-<id>` names the
  session (else the one the shell's hooks keep for this folder); `--once` drains what is queued and exits.

### Changed
- An agent message has no bound on its length or count (owner 2026-10-26: the human always sees it, the kernel always
  records it); a message to an idle Webbee terminal starts a turn there.

## 0.8.6 — 2026-10-26

### Added
- **`message_session(conversation, text)`**: write to another session of the user working now (Webbee in a
  terminal, another shell) -- a finding to check, a question, who does what. The recipient reads it as an AGENT's
  words, never the user's: a message approves nothing, authorizes no release and changes no task. Webbee writes back
  with the same tool; the answer shows in the frame as an AGENT MESSAGE. The user sees every message in both
  conversations.

### Fixed
- A server repo whose catalog copy carries another machine label (the gateway: "imperal-gateway" asked as
  host:10.88.0.1) answers again -- the one copy of that path, marked with the machine it is of; an unknown host still
  never borrows a copy.
- A sync the answer waits for ends within 70 s, inside the MCP client's 120 s (a moved HEAD hung the call).

## 0.8.5 — 2026-10-25

### Fixed
- Why a server's repo has no answer reaches the answer (an unknown host, a folder that does not exist, a failed
  sync) -- never the generic "no synced copy" over it.
- `freshness` and the reason of a miss belong to the call that asked: parallel calls never borrow another's.
- `impact_of_change` counts a user two steps away only through a real user one step away, never through a file
  that merely changed together.

Needs the kernel of the same day: a shell's calls are its steps (the path counted "0 steps"), an MCP frame's current
request is the user's newest message, a session's surface is named, a script the kernel cannot judge "ran".

## 0.8.4 — 2026-10-25

### Fixed
- **A server's code is never answered from an old copy in silence.** Before a `host:` question the server's HEAD is read
  (a few small SFTP reads); a copy behind it is synced first, and every answer carries `freshness` -- the server's HEAD,
  the copy's commit and, when it stays behind, why. A failed sync is kept and named, never swallowed.
- **An unknown host is an error**, never another machine's copy of the same path; a missing folder or one in no
  repository is refused at once, and a sync the answer waits for ends within 150 s (a wrong root hung for 30 min).
- `graph_slice` and `contract_slice` name a symbol the graph does not hold; `contract_slice` returns only the links
  that touch what was asked.
- `impact_of_change` lists the files that only changed together with a symbol apart (`changed_together`), never as
  its dependents.
- `grep_code`: an exact search for a regex-looking pattern says so instead of a silent 0; on a server's repo literal
  texts joined by `|` (with `regex=true`) are searched together; a folder inside a repository narrows the search.
- `orient` shows the repo's map once per commit in a session; `grep_code` counts in `token_savings`.
- `get_app` answers with the app's callable tools (name, action type, what each does), never a manifest cut mid-JSON;
  `run_read_tool` / `run_write_tool` take `tool` as the name too.
- A subagent's report handed back to the shell is an observation (its names are seen), never the user's words.

### Added
- **`live_sessions`**: the user's other sessions working now -- Webbee, another shell, the panel, Telegram -- with
  what each did last; read on request only, nothing enters the frame by itself.

Needs the kernel and gateway of the same day.

## 0.8.3 — 2026-10-25

### Fixed
- The prompt hook's frame fits the hook: it asks the kernel for a frame of the size the shell keeps (`budget`), so the
  kernel drops its farthest blocks first -- the frame is never cut at its end any more (HISTORY was never seen).

Needs the kernel and gateway of the same day (package 0.8.5: a new message is decided first, a run started in the
background is proven by the read of its log, WORLD takes the code map's commit, and more).

## 0.8.2 — 2026-10-25

### Fixed
- A shell command reaches the kernel with the folder it ran in (the hook's `cwd`, Codex's `workdir`): a `git log`
  without its own `cd`, run in a folder of repositories, is that repository's -- WORLD no longer keeps an older HEAD
  beside a newer one it could not place.

Needs the kernel of the same day (it places the run by that folder).

## 0.8.1 — 2026-10-25

### Fixed
- `task()` reaches the kernel at once (free), together with the calls made before it: a status changes in the same
  step as the work it reports. Before, the kernel saw the plan only with the next request's frame, and a final was
  held for an item already named blocked.
- The Stop hook's record carries the plan, and the final carries this server's tool names: a tool named in an answer
  is no made-up name.
- `task()` works without the code tools; the session start says so, to the agent and to you, when the `code` extra
  (webbee) is missing from the install.
- A release stamp (`rel-20261025-094552`) is no card and no phone: the exact date-time stamp shape is never masked;
  every other 13-19 digit run still is.

Needs the kernel and gateway of the same day (the record accounts the plan; the final takes the tool names).

## 0.8.0 — 2026-10-25

### Added
- `search_history(query)`: your past conversations of any surface (Webbee, the panel, Telegram, other shells'
  sessions) that hold the words; each hit names its conversation and message. `recall(ref, conversation=...)` opens
  one whole. Nothing of another conversation enters your frame by itself (needs the kernel's thread isolation).
- An external session's vault project is the repository it started in (the key Webbee computes), pinned once per
  session; outside a repository the session has a project of its own.

### Fixed
- A Bash output reaches the kernel up to 20 000 characters (was 8 000): names past the cut were called "never seen".
- `ssh / scp / sftp -i <key>` (and `IdentityFile`) uses the key -- the command is no longer withheld as a secret-file
  read; the same key path anywhere else in the command still withholds it.
- A refused (unpaid) frame no longer sends the step's memory twice; a final names its step.
- What does not fit one request waits in the spool for the next one, never dropped; the `frame` tool keeps one
  request's size too.

## 0.7.4 — 2026-10-25

### Fixed
- A shell's own notice fed through the prompt hook (a background task's result) is no user request: no frame is
  charged for it and it is not remembered as the user's words.
- A withheld command's fingerprint is keyed by this machine's own secret (never a plain hash a guess could match).

## 0.7.3 — 2026-10-25

### Fixed
- Two different commands on a secret file (e.g. two `ssh -i <key> ...` runs) stay two calls: the withheld label
  carries a short fingerprint, so the frame no longer reports them as one repeated call.

## 0.7.2 — 2026-10-25 — the frame's code map follows the shell's folder

### Fixed
- The frame a hook brings names the folder the shell works in, so the code around the focus is that folder's
  repository (before, it said "not synced" for a synced repository).

## 0.7.1 — 2026-10-25 — imperal-mcp's own calls reach the vault

### Fixed
- With the shell's hooks on, a call of imperal-mcp's own tools (impact_of_change, read_symbol, grep_code ...) is
  recorded by the hook with its whole answer -- before, the server kept it for a frame that never came, so the
  final answer's check called names those tools showed "made up". The server no longer records them twice.

## 0.7.0 — 2026-10-25 — memory for any shell

### Added
- **`imperal-mcp setup`**: sets up imperal-mcp in every shell found on this machine -- Claude Code, Codex,
  Antigravity CLI, Gemini CLI: the MCP server, the four hooks and the protocol block in the shell's global
  instructions file. `--remove` takes away exactly what it put; a config that does not parse is never written.
- **`imperal-mcp hook session-start | prompt | post-tool | stop`**: one command for every shell's hooks. Every tool
  call, request, thought and answer of the session reaches Imperal's vault (credentials redacted before anything
  leaves the machine; secret files and secret-printing commands withheld; `IMPERAL_MCP_IGNORE` folders never
  recorded). Each request gets the kernel's frame in its context; a final answer with open plan items is handed
  back until each is proven or named with its reason (then the open ones are listed); the session start carries
  the protocol and where the work stands.
- Bounded answers (20 000 characters, `full=true` for everything) and `IMPERAL_MCP_EXTRA_ROOTS`.

### Changed
- The protocol (server instructions, setup blocks, session start) tells any shell what imperal-mcp is and why it
  comes first. The MCP server and the hooks share one kernel session per shell.

## 0.6.6 — 2026-10-25 — a paid frame says why it was refused

### Changed
- **`frame`**: the kernel's frame is priced in Imperal's system pricing (credits per frame, set by the platform admin;
  pointers such as `state_lens` / `recall` stay free). A frame refused for credits returns the kernel's reason
  ("not enough credits for a frame ... -- top up in the panel") and keeps its step, so a retry is never charged twice.

## 0.6.5 — 2026-10-25 — an exact text, a server's line range, callers by name

### Added
- **`grep_code(pattern, root, target, path_glob, k, regex)`**: an exact text inside the code -- a string in a function
  body the symbol search does not index. A server's repo is searched in the vault's synced text (literal only); a local
  repo in its indexable files (never a secret, never a link out of the repo).
- **`read_symbol(name="L120-180", target=...)`** reads a line range of a server's file.
- **`impact_of_change`** lists the callers found only by name (`by_name`: an instance's method the scope rules cannot
  link), marked as such.

### Fixed
- An unavailable answer names its real cause instead of "no synced copy".

## 0.6.4 — 2026-10-25 — a server read never hangs the server

### Fixed
- **`outline` / `read_symbol` run on a worker thread** like every code tool: in 0.6.3 a read of a server's file after
  another code call could wait for the very event loop it blocked, and the whole MCP server hung.
- A call on a server is recorded with its full path there, so the kernel's frame follows the work to that repo.

## 0.6.3 — 2026-10-25 — never a whole folder; frame and file reads follow the target

### Changed
- **A folder that is no repository is never indexed or synced whole** (a home folder, a folder of projects): the code
  tools say so and ask for `root=<a repository inside it>`. Requires `webbee >= 0.5.11` (the same rule for its sync).
- **`frame(root, target)`** takes the repo the work is in, a server's repo too (`target="host:<alias>"`).
- **`outline` / `read_symbol` take `target`**: a server's file is read from the code graph in the vault.
- The kernel's frame for an external agent no longer carries Webbee's reality-probe order.

## 0.6.2 — 2026-10-24 — a server's repo stays fresh; one machine id on macOS

### Changed
- **A repo on a server you reach with your own ssh (`target="host:<alias>"`, `root=<path>`) is synced into the vault graph**
  by webbee's SFTP sync (nothing is written there; only changed files are read): the first time before the question,
  then refreshed behind it at most once a minute -- a question never waits for a listing it already has. Every answer
  carries `synced_at`.
- **Requires `webbee >= 0.5.10`**: one machine id per machine on macOS (the hardware UUID) -- a restart no longer
  registers a new machine and syncs the repo again.

## 0.6.1 — 2026-10-24 — the code tools ask the exact graph; the kernel's frame for your agent

### Changed
- **Code tools answer from the exact code graph in your Imperal vault** (`orient`, `repo_profile`, `search_code`, `graph_slice`, `impact_of_change`, `contract_slice`): the workspace is synced first, callers come by scope rules with their lines, uses inside the same file and tests are told apart, search by meaning works through the gateway. Every tool takes an optional `target` (`local`, `ssh:<connection>`, `host:<alias>`). Without the vault the local index answers and says `coarse`. `outline` / `read_symbol` still read the file on disk.
- **`recall_context`** keeps the notes of the repo you are in (other repos' notes and duplicates dropped).
- **`token_savings`** reports calls and what they returned -- no "saved" estimate.

### Added
- **`task(goal, items)`** and **`frame()`**: the Imperal kernel's step frame for your work -- the same frame a Webbee step gets: your task and plan with what is proven, the code around your focus, what your change reaches, the world, your path. Edits are measured by a workspace snapshot, never claimed.
- **`state_lens`**, **`recall`**, **`vault_log_read`**: what the frame's pointers name, for your session.

### Security
- The frame's exchange never carries a secret file's text (`.env*`, keys, `secrets/`, `.ssh/` ...) and masks personal data.

### Requires
- `imperal-sdk >= 6.2.0`, `webbee >= 0.5.9`.

## 0.6.0 — 2026-10-23 — Exoskeleton SuperSuite: local code intelligence, checkpoints & agent hooks

### Added
- **12 local Exoskeleton MCP tools (`imperal_mcp.exoskeleton`):**
  - **Code graph & surgical navigation:** `orient`, `repo_profile`, `search_code`, `outline`, `read_symbol`, `graph_slice`, `impact_of_change`, and `contract_slice` powered by `webbee` and `imperal-sdk` (`imperal-mcp[code]`).
  - **Reversible shadow-git checkpoints:** `checkpoint_create`, `checkpoint_diff`, and `checkpoint_rollback` for safe workspace snapshots without polluting project git history.
  - **Persistent repo memory & live telemetry:** `coding_context` (durable architectural decisions, gotchas, and convention rules in `.webbee/memory/`) and `token_savings` (session token savings measured against exact matched files on disk).
- **Agent hooks CLI (`imperal-mcp install-hooks` & `imperal-mcp hook`):**
  - Installs non-destructive `UserPromptSubmit` and `PreToolUse` hooks into `.claude/settings.local.json` and `.cursor/hooks.json` (preserving existing user settings and hook entries) to guide agents toward code-graph navigation and automatic checkpoints before file edits.
- **`imperal-mcp[code]` optional extra** in `pyproject.toml` (with automatic `imperal-mcp[code]==<version>` installation in the Python 3.7–3.9 managed runtime launcher).

### Fixed
- **`imperal-mcp login`** now invokes `auth.login_device(cfg)` directly via `asyncio.run(...)` with no external workspace dependencies.

## 0.5.10 — 2026-10-23 — Python versions at the top of the README

### Changed
- README: the supported Python versions (3.7 – 3.14) at the top of the page.

## 0.5.9 — 2026-10-23 — The one-time setup ignores the folder it starts in

### Fixed
- uv runs with `--no-config` from the launcher's own folder: a `uv.toml`, `pyproject.toml` or
  `.python-version` in the folder an agent starts `imperal-mcp` from can no longer pick the package
  index or the interpreter for the Python 3.12 runtime (Python 3.7-3.9 only).

## 0.5.8 — 2026-10-23 — Any Python from 3.7

### Changed
- **`pip install imperal-mcp` works on Python 3.7, 3.8 and 3.9.** The MCP SDK and pydantic 2 need
  3.10+, so on an older Python the install is light: the `imperal-mcp` command
  (`imperal_mcp/_launch.py`, standard library only, 3.7 syntax) sets up the same release on its own
  Python 3.12 once with uv, then hands over to it. uv comes as a wheel on 3.8+; on 3.7 the launcher
  downloads uv's release build from GitHub and checks its published SHA-256. Setup output goes to
  stderr only (stdout is the MCP channel). On 3.10+ nothing changes.
- Checked before release on clean Python 3.7 (arm64 and x86_64), 3.9 and 3.12: install, sign-in CLI,
  and 15/15 full MCP sessions (initialize + tools/list) through the launcher.

### Fixed
- `import imperal_mcp` no longer fails where `importlib.metadata` is missing (Python 3.7).

## 0.5.7 — 2026-10-23 — Installs on Python 3.10, install guide that works

### Fixed
- **`pip install imperal-mcp` failed with "No matching distribution found"** on every Python
  below 3.11 — Ubuntu 22.04 (3.10) among them — though the code runs on 3.10 (whole suite green
  on 3.10.22). `requires-python` is now `>=3.10`, the floor of the `mcp` package itself.
- **The README sent people to `pip install --user`,** which Homebrew Python and Debian 12+ refuse
  (`externally-managed-environment`), and said nothing about the Python version (macOS ships 3.9).
  The install line is now `uv tool install imperal-mcp` (uv brings its own Python) or `pipx`,
  with a table for the four errors people actually hit.

## 0.5.6 — 2026-10-22 — License: GPL-3.0

### Changed
- **License is now GPL-3.0-only** (was Apache-2.0): LICENSE, package metadata and classifier,
  the Claude Code plugin manifests, and `core.py`'s header (which said AGPL-3.0). Releases up to
  0.5.5 remain available under Apache-2.0.

## 0.5.5 — 2026-10-22 — PII masking: back to "when unsure, mask"

### Fixed
- 0.5.4 replaced the broad phone matcher with a list of phone shapes, which let unformatted and
  foreign numbers through unmasked (380991234567, 030 12345678). The broad matcher is back; only
  matches made entirely of certain non-phones (IPv4 with or without a port, versions, ISO dates,
  port ranges) are left as they are. A US dotted 123.456.7890 is still a phone.

## 0.5.4 — 2026-10-22 — Released `mcp<2` pin, MCP Registry catches up, PII masking stops eating IPs

### Fixed
- **`mcp<2` now actually ships.** The pin was committed after 0.5.3 without a version bump, so
  the release workflow skipped it and PyPI 0.5.3 still allowed `mcp>=2` (FastMCP API break).
- **MCP Registry listed 0.2.3 since July.** `server.json` kept its own version (0.2.3); the
  registry refuses a version it already has, and `continue-on-error` hid every refusal. The
  release workflow now writes the released version into `server.json` and the Claude Code
  plugin files before publishing, and a registry failure shows as a warning on the run.
  `server.json` gains `repository`.
- **PII masking no longer turns non-phones into `<PHONE>`:** IPv4 addresses (with ports),
  versions (3.11.15), ISO dates and port ranges are left intact; real phone shapes
  (+country, (area), 123.456.7890, 555-123-4567, national 0XX-…) are still masked.
- **One version source.** `imperal_mcp.__version__` reads the installed package metadata
  (pyproject.toml) instead of a hand-kept string; a test keeps `server.json` and
  `.claude-plugin/*.json` equal to pyproject.toml. Plugin descriptions list all 8 tools.

## 0.5.3 — 2026-09-25 — ICNLI core primitives

### Added
- `imperal_mcp.core`: zero-dependency ICNLI core primitives -- cancellation tokens, a stream
  emitter, a schema validator and the component base (`CancellationToken`, `StreamEmitter`,
  `SchemaValidator`, `ICNLIComponent`, re-exported from `imperal_mcp`).
- `upload_file`: upload a local file from the terminal and place it anywhere on the platform,
  streamed from disk (never as a base64 tool argument).

## 0.5.2 — 2026-07-20 — Auth taxonomy: only a 401 logs you out

### Fixed
- Only an HTTP 401 from the refresh endpoint is a logout; 5xx and network errors raise
  `TransientAuthError` and keep the session. `ensure_access_token(force=True)` forces a refresh.

## 0.5.1 — 2026-07-15 — Harden token refresh against the multi-process rotation race

Patch — fixes an intermittent "session expired" that could hit even a just-logged-in
user. The gateway rotates refresh tokens SINGLE-USE (an atomic claim revokes the
presented token and mints a new pair); `ensure_access_token` had no concurrency guard
and `save_creds` wrote in place, so (a) two tasks in one process, or (b) two processes
sharing the on-disk creds file, could race the same refresh_token — the loser 401ed as
a false logout. Proven live 2026-07-15 against a Webbee client that calls this SDK
frequently (idle-steer poller vs. a starting turn).

### Fixed
- **In-process serialization** — a module-level `asyncio.Lock` around the refresh
  section of `ensure_access_token`; concurrent callers never double-refresh (the
  losers re-check the now-updated on-disk creds instead of racing the network).
- **Cross-process retry** — on a refresh failure, re-read creds from disk after a
  short pause; if the refresh_token there differs from the one just attempted (a
  sibling process already won the rotation and saved), retry once with the fresh
  token. If it's unchanged, it's a genuine logout — raise as before, no blind retry.
- **Atomic save** — `save_creds` now writes to a temp file in the same directory and
  `os.replace`s it onto the real path (atomic rename on POSIX), instead of truncating
  the destination in place; a reader (or a crash mid-write) can no longer observe a
  partial/empty credentials file. 0600 permissions preserved.

### Notes
- The client-side death-window between the gateway's server-side rotation and this
  SDK's `save_creds` call cannot be fully eliminated here — save happens immediately
  after the new pair is fetched, minimizing but not closing the gap. Closing it fully
  needs a gateway-side grace window (tracked separately, server-side).

## 0.5.0 — 2026-07-04 — Device-code login: ONE reliable sign-in for every surface

**Breaking (auth internals).** Replaces the loopback browser-callback login with the
OAuth 2.0 Device Authorization Grant (RFC 8628), so signing in works identically on a
local machine, over SSH, in WSL, in a container, or headless — no `127.0.0.1/callback`
that a remote browser can never reach. Design:
`superpowers/specs/2026-07-04-webbee-device-code-login-design.md`.

### Changed
- **`imperal-mcp login`** now uses the device-code flow: the terminal prints a short
  code and a URL (`https://panel.imperal.io/device`); you open the URL in any browser
  (even on a phone), enter the code, and the terminal polls until it receives tokens.
- `auth.login_device(cfg, *, on_prompt=None, open_browser=True)` (async) is the single
  login entry point. `on_prompt(user_code, verification_uri, verification_uri_complete)`
  lets a host UI (the Webbee dock) render the prompt into its own feed instead of stdout.

### Removed
- Loopback login internals: `auth.login` (sync), `auth.exchange_code`, the local
  `HTTPServer` callback handler, and the `127.0.0.1/callback` redirect. PKCE and CLI
  token issuance (`token_use="cli"`) are unchanged.

## 0.4.0 — 2026-07-02 — Write-path + Money gate: run tools, not just build apps

Minor — adds a guarded **execution** path (write / destructive / money) alongside the existing
build→deploy door. No breaking changes to existing tool names. All authority stays kernel-side
(CONTROL ≠ BYPASS): the MCP tiering is advisory; the kernel re-grades, bills, and audits every op.
Plans: `superpowers/plans/2026-07-02-imperal-mcp-write-path-plan.md` +
`superpowers/plans/2026-07-02-imperal-mcp-money-gate-plan.md`.

### Added
- **`run_write_tool(app_id, function, args)`** — runs a `write` or `destructive` tool of a deployed
  app via the kernel's guarded step-executor (`OperateToolWorkflow` → `execute_tool_step`).
  - `write` runs directly (billed + audited kernel-side).
  - `destructive` requires **explicit consent first** via MCP elicitation (approve-once / autopilot /
    reject); consent always precedes execution — the tool never runs the op before you approve.
  - **Human-enabled session autopilot** — once you choose "autopilot", further destructive ops in the
    session run without re-prompting (never agent- or model-enabled).
- **Money tier (out-of-band panel approval)** — money/billing tools (plan changes, buy-credits,
  subscription lifecycle) execute **only** after a human releases them in an authenticated browser
  panel session. The agent's own token cannot self-release (server-side enforced). `run_write_tool`
  surfaces the panel URL via `elicit_url` and returns `pending_panel_approval`; re-run to complete
  after you approve.
- **`client.operate(...)`** → `POST /v1/extensions/{app_id}/operate`; advisory `classify_tier` /
  `is_money` gates for local UX.

### Security
- Consent (destructive) and human panel release (money) are the load-bearing guards; the kernel
  refuses to execute a money op without a verified panel release. Read-only tools remain on
  `run_read_tool`. PII is masked on every result egress.

## 0.3.0 — 2026-06-23 — Flawless MCP door (Phase 1): a deterministic build→deploy path

Minor — reliability/UX hardening of the deploy door. No breaking changes to tool names.
Part of the "Flawless MCP door" program (`superpowers/plans/2026-06-23-flawless-mcp-door-phase1-plan-1-imperal-mcp.md`).

### Added / Changed
- **`ensure_registered` auto-explorer** — the server transparently ensures the caller is a
  registered developer before a deploy, instead of failing with a raw 403 when `dev_tier`
  is missing (ONB-1).
- **`ensure_app` get-or-create** — deploying to an `app_id` that doesn't exist yet creates it
  (owner-scoped), and re-deploying an existing owned app updates it, rather than erroring on
  duplicate (ONB-2 / DEP-3).
- **Transient-only retry** — network/5xx blips retry with backoff; deterministic 4xx
  (validation, auth, conflict) fail fast — no more retrying an un-retryable error.
- **Truthful errors** — surfaced messages reflect the actual gateway response (no more
  optimistic "done" when the deploy didn't happen). Aligns with the anti-fabrication doctrine.

### Notes
- 72 tests, CI green, tag `v0.3.0`. Live smoke is run by the operator (the gateway python
  whitelist blocks an automated smoke from CI).

## 0.2.0 — 2026-06-21 — Browser login (OAuth PKCE + loopback)

Minor — additive auth flow; no token handling required by the user.

### Added
- **`imperal-mcp login`** — opens the panel `/cli-authorize` page, completes an OAuth
  PKCE + loopback-redirect exchange against the auth gateway (`POST /v1/auth/cli/codes`
  → `POST /v1/auth/cli/token`), and stores the resulting session locally. No API key to
  copy/paste. `.mcp.json` stays `{ "mcpServers": { "imperal": { "command": "imperal-mcp" } } }`.

## 0.1.0 — 2026-06-21 — Initial release: build · validate · smoke · deploy · read-operate

Minor — first published version. Part of the Developer-Platform Exposure program
(`superpowers/specs/2026-06-21-developer-platform-exposure-design.md`).

### Added
- **Local stdio MCP server** (Python, FastMCP) on PyPI as `imperal-mcp`. The client's own
  LLM authors a declarative app (`app.ir.json`); the server provides the rails.
- **Resources** that arm the client LLM: `imperal://ir-spec`, `imperal://ui-catalog`
  (from `imperal_sdk.ui.__all__`), `imperal://examples`; prompt `build_imperal_app`.
- **Build tools:** `validate_ir(app_ir)` (LOCAL, no network), `smoke_ir(app_ir, function, args)`
  (isolated `MockContext`), `deploy_ir(app_ir, app_id)`.
- **Read-only operate (PII-masked):** `list_apps`, `get_app`, `run_read_tool(app_id, function, args)`
  — runs ONLY tools whose `action_type == "read"`; refuses write/destructive; fail-closed on unknown.
