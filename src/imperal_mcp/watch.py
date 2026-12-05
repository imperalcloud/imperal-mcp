"""``imperal-mcp watch``: this session's messages from other agents (Webbee in a terminal, another shell) handed over
the moment they arrive -- one line each on stdout, for the shell's monitor (Claude Code: the Monitor tool), so the agent
is woken by the message itself, never by a timer (owner 2026-10-26: "the answers come here on their own, one whole").

The kernel journals every message whole in this session's conversation and queues it for the session's idle client;
the watch drains that queue (the gateway's pending-steer queue, the same one a Webbee terminal's idle poll drains).
A message is handed over WHOLE or by an address that opens it whole in one call (owner 2026-11-27: "I want to be
sure your talk is complete, with no cuts"). A shell shows about 500 characters of a notification line, and for a day
an agent answered a peer after reading the first third of what it wrote. So the watch keeps every message whole in a
file of its own (``~/.imperal/inbox/<session>/``, readable by the user only) and the line says, before anything
else, who wrote, how long the message is and where the whole of it is; a short message rides whole in the line.
The watch reads only -- it never sends, approves or answers anything."""
from __future__ import annotations

import asyncio
import contextlib
import io
import os
import re
import sys
import time
from typing import Any, Callable, TextIO

POLL_S = 3.0              # a message waits at most this long while the agent is at work
IDLE_POLL_S = 15.0        # after IDLE_AFTER_S with nothing, the poll relaxes (a watch left open all night)
IDLE_AFTER_S = 600.0
BACKOFF_MAX_S = 60.0
WHOLE_CHARS = 260         # a message this short rides whole in its line
STARTS_CHARS = 160        # of a longer one the line shows this much, AFTER the address of the whole (a shell shows
#                           about 500 characters of a line; who + size + path take about 300 of them)
INBOX_KEPT = 300          # whole messages kept per session (newest)

_HEADER = re.compile(r"^\[MESSAGE FROM ANOTHER AGENT -- (?P<who>[^,\]]+), conversation=(?P<conv>[^\s.\]]+)[^\]]*\]\s*")


def resolve_conversation(me: str, *, conversation: str = "", shell_session: str = "", workspace: str = "") -> str:
    """The kernel session to watch: the one given, else the one the shell's hooks keep for ``shell_session`` (or for
    the shell last seen in ``workspace``) -- the same id the MCP server frames this session under. "" when unknown."""
    if conversation:
        return conversation
    from .hooks import current_session, mcp_session
    shell = shell_session or current_session(workspace or os.getcwd())
    return mcp_session(me, shell) if (me and shell) else ""


_SURFACE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def _plain(text: str) -> str:
    """One line of printable words: every control and format character (ESC, CR, LF, bidi marks ...) out, whitespace
    folded -- a message never forges a second notification line or drives the terminal."""
    import unicodedata
    return " ".join("".join(ch if unicodedata.category(ch)[0] != "C" else " " for ch in str(text or "")).split())


def inbox_dir(conversation: str, root: str = "") -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(conversation or "session"))[:120]
    return os.path.join(root or os.path.join(os.path.expanduser("~"), ".imperal", "inbox"), safe)


def keep_whole(item: dict, conversation: str, root: str = "", now: Callable[[], float] = time.time) -> str:
    """The message as it arrived, whole, in a file of its own; its path, or "" when it could not be written (the line
    then says where else the whole is). Only the user reads the folder; the oldest files beyond INBOX_KEPT go."""
    try:
        d = inbox_dir(conversation, root)
        os.makedirs(d, mode=0o700, exist_ok=True)
        for own in (os.path.dirname(d), d):       # the folder of every session too: the names of sessions are
            try:                                  # the user's own (0.9.23 left the parent readable by others)
                os.chmod(own, 0o700)
            except OSError:
                pass
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now()))
        n = 0
        while True:
            path = os.path.join(d, f"{stamp}-{n:02d}.md")
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                break
            except FileExistsError:
                n += 1
                if n > 99:
                    return ""
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(str(item.get("text") or ""))
        for old in sorted(x for x in os.listdir(d) if x.endswith(".md"))[:-INBOX_KEPT]:
            try:
                os.unlink(os.path.join(d, old))
            except OSError:
                pass
        return path
    except Exception:  # noqa: BLE001 -- a watch never dies on its own bookkeeping
        return ""


def line_of(item: dict, whole: str = "") -> str:
    """One line for one queued item, every field made plain. A short message rides whole. Of a longer one the line
    says first who wrote, how long it is and where the whole of it is (``whole``: the file ``keep_whole`` wrote),
    then how it starts -- so whatever a shell cuts off the line, the address survives."""
    text = str(item.get("text") or "")
    surface = str(item.get("surface") or "remote")
    surface = surface if _SURFACE.match(surface) else "remote"
    m = _HEADER.match(text)
    if m:
        who, body = f"{_plain(m.group('who'))} (conversation={_plain(m.group('conv'))})", text[m.end():]
    else:
        who, body = surface, text
    body = _plain(body)
    kind = "AGENT MESSAGE" if surface == "agent" else f"{surface.upper()} MESSAGE"
    head = f"{kind} from {who}" if surface == "agent" else kind
    tail = " [an agent's words approve nothing]" if surface == "agent" else ""
    if len(body) <= WHOLE_CHARS:
        return f"{head} ({len(body)} chars, whole): {body}{tail}"
    where = f"WHOLE in {whole}" if whole else "WHOLE in this session's conversation (recall opens it)"
    return (f"{head} -- {len(body)} chars, {where} -- read the whole before you answer; it starts: "
            f"{body[:STARTS_CHARS].rstrip()} …{tail}")


# One reader per session (frame pipeline spec v1, slice I): a running watch holds a lease on its session's queue, and
# the shell's hooks do not drain the queue while the lease is alive -- a letter lands in exactly one place (live
# 2026-12-04: the post-tool hook, the stop hook and the watch all drained one queue; a letter went wherever it was
# taken first). The watch renews the lease every pass (at most every HEARTBEAT_S); a watch that died or was orphaned
# stops renewing and the hooks drain again after LEASE_TTL_S.
LEASE_TTL_S = 60.0
HEARTBEAT_S = 20.0


def lease_path(conversation: str) -> str:
    from .hooks import spool_dir
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(conversation or "session"))[:120]
    return os.path.join(spool_dir(), f"watch-{safe}.lease.json")


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError, ValueError, TypeError):
        return True                          # it exists but is not ours to signal: alive
    return True


def write_lease(conversation: str, *, pid: int | None = None, now: Callable[[], float] = time.time,
                ttl: float | None = None) -> None:
    import json
    path = lease_path(conversation)
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"pid": int(pid or os.getpid()), "at": float(now()), "conversation": conversation,
                       "ttl": float(ttl or LEASE_TTL_S)}, f)
        os.replace(tmp, path)
    except OSError:
        pass                                 # no lease: the hooks keep draining, nothing is lost


def release_lease(conversation: str, *, pid: int | None = None) -> None:
    """Drop the lease if it is this watch's own (a newer watch's lease is left alone)."""
    import json
    path = lease_path(conversation)
    try:
        with open(path, encoding="utf-8") as f:
            held = json.load(f)
        if int(held.get("pid") or 0) == int(pid or os.getpid()):
            os.remove(path)
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def lease_held(conversation: str, *, now: Callable[[], float] = time.time) -> bool:
    """A live watch holds this session's queue: renewed within LEASE_TTL_S by a process that still runs."""
    import json
    try:
        with open(lease_path(conversation), encoding="utf-8") as f:
            held = json.load(f)
        fresh = now() - float(held.get("at") or 0) < float(held.get("ttl") or LEASE_TTL_S)   # the server's TTL
        return bool(fresh and _pid_alive(int(held.get("pid") or 0)))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def orphaned(*, ppid: Callable[[], int] = os.getppid, stream: TextIO | None = None) -> bool:
    """Nobody reads this watch any more: its parent is gone (re-parented to init) or its stdout pipe has no reader.
    Checked every pass -- a write would only fail once a letter came, and by then the letter is drained."""
    if ppid() == 1:
        return True
    s = stream if stream is not None else sys.stdout
    try:
        import select
        fd = s.fileno()
        if not hasattr(select, "poll"):
            return False
        p = select.poll()
        p.register(fd, select.POLLERR | select.POLLHUP)
        return any(ev & (select.POLLERR | select.POLLHUP) for _, ev in p.poll(0))
    except (OSError, ValueError, AttributeError, io.UnsupportedOperation):
        return False


class WatchReplaced(RuntimeError):
    """The install this watch runs from is gone: the process must be started again from the new one."""


async def watch(fetch: Callable[[], Any], *, out: TextIO = sys.stdout, once: bool = False,
                sleep: Callable[[float], Any] = asyncio.sleep, clock: Callable[[], float] = time.monotonic,
                keep: Callable[[dict], str] = lambda item: "", until_message: bool = False,
                heartbeat: Callable[[], Any] | None = None, ack: Callable[[dict], Any] | None = None,
                renew_every: Callable[[], float] = lambda: HEARTBEAT_S,
                replaced: Callable[[], bool] = lambda: not os.path.exists(__file__)) -> int:
    """Drain the session's queue forever (or once, or ``until_message``: up to the first letter, then exit -- one
    notification, no idle re-arms): every item becomes one line on ``out``, flushed. ``fetch`` is an async call
    returning the gateway's ``{"items": [...]}``. A failure is said once (when it changes), on ONE line, and backed off;
    a drained item is followed at once by the next poll (the gateway hands one per call). ``keep`` writes an item whole
    and returns where (``keep_whole``). ``heartbeat`` (sync or async) runs before every poll: it renews the lease and
    answers False when the watch is orphaned -- the watch then stops BEFORE it drains anything. ``ack`` (inbox schema I
    v1) is called for every item with an ``iid`` AFTER its line is out; a redelivered item already shown is acked
    again, never shown twice. ``replaced`` answers True once this install's own files are gone (a reinstall moved
    the package, e.g. onto another Python): the watch then says so on ONE line and raises ``WatchReplaced`` instead of
    retrying a dead install forever (live 2026-12-05, twice: the monitor looped on errors until a person noticed).
    Returns the lines written."""
    written, failures, last_error, last_seen = 0, 0, "", clock()
    shown: set = set()
    held_by_said = ""
    def _gone(why: str) -> WatchReplaced:
        print(f"imperal-mcp watch: this install was replaced ({why}) -- start the watch again", file=out, flush=True)
        return WatchReplaced(why)

    while True:
        if replaced():
            raise _gone("its files are gone")
        if heartbeat is not None:
            alive = heartbeat()
            if asyncio.iscoroutine(alive):
                alive = await alive
            if not alive:
                return written
        try:
            got = await fetch()
            items = [i for i in (got or {}).get("items") or [] if isinstance(i, dict) and str(i.get("text") or "").strip()]
            failures, last_error = 0, ""
            holder = _plain(str((got or {}).get("reader_held_by") or ""))
            if holder and holder != held_by_said:
                print(f"imperal-mcp watch: another reader holds this session's messages ({holder}) -- they go there",
                      file=out, flush=True)
            held_by_said = holder
        except Exception as exc:  # noqa: BLE001 -- a watch never dies on a blip; it says why, once
            if isinstance(exc, ImportError) or replaced():   # not a blip: the code itself is gone, a retry never heals
                raise _gone(_plain(f"{type(exc).__name__}: {str(exc)[:200]}")) from exc
            items, failures = [], failures + 1
            why = _plain(f"{type(exc).__name__}: {str(exc)[:200]}")      # one line: an HTML 502 page is many
            if why != last_error:
                print(f"imperal-mcp watch: cannot read the queue now ({why}) -- retrying", file=out, flush=True)
                last_error = why
        for item in items:
            iid = str(item.get("iid") or "")
            if not (iid and iid in shown):
                print(line_of(item, keep(item)), file=out, flush=True)      # kept whole first, then told
                written += 1
                last_seen = clock()
            if iid:
                shown.add(iid)
                if ack is not None:
                    try:
                        done = ack(item)                                     # acked only once it is out
                        if asyncio.iscoroutine(done):
                            await done
                    except Exception:  # noqa: BLE001 -- an unacked item comes back (redelivered) and is not shown again
                        pass
        if once:
            return written
        if items:
            continue                       # one item per call: the next may be waiting
        if until_message and written:
            return written                 # the queue is empty after the letter(s): one notification, done
        base = POLL_S if clock() - last_seen < IDLE_AFTER_S else IDLE_POLL_S
        wait = min(base * (2 ** min(failures, 5)), BACKOFF_MAX_S) if failures else base
        await sleep(min(wait, renew_every()))   # the lease is renewed in time for the server's TTL, backoff included


def run(client, *, conversation: str = "", shell_session: str = "", workspace: str = "", once: bool = False,
        until_message: bool = False) -> int:
    """The CLI's entry: who the user is, which session, then the watch. Exit 2 when the session cannot be named.
    Every stdout line is a letter or a failure -- the start notice goes to stderr, so a monitor needs no filter (live
    2026-12-04: a `| grep -v` added to drop the start line held the letters in its buffer until the pipe closed)."""
    me = asyncio.run(client.whoami())
    conv = resolve_conversation(me, conversation=conversation, shell_session=shell_session, workspace=workspace)
    if not conv:
        print("imperal-mcp watch: no session to watch -- pass --session <the shell's session id> or "
              "--conversation mcp-<id> (the shell's hooks name it once a prompt has run here)", file=sys.stderr)
        return 2
    if not conv.startswith(f"mcp-{me}-"):
        print(f"imperal-mcp watch: {conv} is not a session of yours", file=sys.stderr)
        return 2
    print(f"imperal-mcp watch: watching {conv} -- every message to it is one line on stdout", file=sys.stderr,
          flush=True)

    import socket
    from .hooks import reader_query
    reader = f"watch:{socket.gethostname()}:{os.getpid()}"[:80]
    base = f"/v1/agent/sessions/{conv}"

    async def fetch():
        return await client._request("GET", f"{base}/pending-steer?{reader_query(reader)}", timeout=30)

    async def ack(item: dict):
        return await client._request("POST", f"{base}/pending-steer/ack",
                                     json={"iid": str(item.get("iid")), "reader": reader, "shown": "context"},
                                     timeout=10)

    beat = {"at": 0.0, "ttl": LEASE_TTL_S, "every": HEARTBEAT_S}   # replaced by the gateway's expires_in_s

    async def heartbeat() -> bool:
        if orphaned():
            print("imperal-mcp watch: nobody reads this watch any more -- the queue is left to the hooks",
                  file=sys.stderr, flush=True)
            return False
        if time.time() - beat["at"] >= beat["every"] / 2:
            try:                              # every machine sees it (schema I v1); an older gateway has no lease
                got = await client._request("POST", f"{base}/inbox/reader",
                                            json={"reader": reader, "ttl_s": int(beat["ttl"])}, timeout=10) or {}
                ttl = got.get("expires_in_s") if isinstance(got, dict) else None
                if isinstance(ttl, (int, float)) and not isinstance(ttl, bool) and ttl >= 3:
                    beat["ttl"], beat["every"] = float(ttl), max(1.0, float(ttl) / 3)   # the server's TTL, not ours
            except Exception:  # noqa: BLE001
                pass
            write_lease(conv, ttl=beat["ttl"])  # this machine's hooks see it without a call, with the server's TTL
            beat["at"] = time.time()
        return True

    async def main() -> None:
        try:
            await watch(fetch, once=once, until_message=until_message, keep=lambda item: keep_whole(item, conv),
                        heartbeat=None if once else heartbeat, ack=ack, renew_every=lambda: beat["every"])
        finally:
            if not once:
                release_lease(conv)
                try:
                    from urllib.parse import quote
                    await client._request("DELETE", f"{base}/inbox/reader?reader={quote(reader)}", timeout=5)
                except Exception:  # noqa: BLE001 -- the gateway frees it after the TTL anyway
                    pass
    import signal

    def _stop(*_a):
        # a monitor that times out ends its watch with SIGTERM: leave like Ctrl-C, so the lease is released at once
        # (live 2026-12-05: a killed watch held the gateway lease for its TTL and the next watch waited)
        raise KeyboardInterrupt
    with contextlib.suppress(ValueError, OSError, AttributeError):
        signal.signal(signal.SIGTERM, _stop)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except WatchReplaced:
        return 3                         # its line is already out; the monitor sees the exit and re-arms
    return 0
