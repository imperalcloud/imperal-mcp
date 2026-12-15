"""One rule for the facts of a local call (owner 2026-12-15): how long the call itself took, and whether a write
created its file.

Two places see a local call run -- Webbee's own tool executor runs it, an external shell's hooks see it start and end
-- and both take these facts from here, so every surface shows the same time and the kernel reads the same fields:

* ``duration_ms`` -- the call's own time, from its start to its end; never the gap between two events of the session
  (that gap holds the model's thinking and the waits around it: `ls -la` was shown as 1560 s);
* ``created`` -- a write found no file at its path before it ran (only the one that ran the write knows this): the
  kernel proves a created file by its existence after, a changed one only by its declared check.

The start is plain data (epoch seconds) so a hook can keep it between its two processes.
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, Optional

# the tools whose call writes one file by its path (the executor's names and an external shell's)
WRITE_TOOLS = frozenset({"write_file", "create_file", "Write"})


def start(path: Optional[str] = None) -> Dict[str, Any]:
    """The facts known when a call starts: its time, and -- for a write -- whether its file was there."""
    out: Dict[str, Any] = {"at": time.time()}
    if path:
        out["existed"] = os.path.exists(path)
    return out


def finish(started: Any, wrote: bool = False) -> Dict[str, Any]:
    """The facts of the call at its end: ``duration_ms``, and ``created`` for a write whose start saw no file.
    A start that is missing or unreadable gives nothing -- never a made-up time."""
    if not isinstance(started, dict):
        return {}
    try:
        at = float(started["at"])
    except (KeyError, TypeError, ValueError):
        return {}
    out: Dict[str, Any] = {"duration_ms": max(0, int(round((time.time() - at) * 1000)))}
    if wrote and isinstance(started.get("existed"), bool):
        out["created"] = not started["existed"]
    return out


def write_path(tool: str, args: Any, root: str = "") -> Optional[str]:
    """The file a write call writes, as a path on this machine (relative to ``root``), or None."""
    if str(tool or "") not in WRITE_TOOLS or not isinstance(args, dict):
        return None
    p = str(args.get("file_path") or args.get("path") or "").strip()
    if not p:
        return None
    return p if os.path.isabs(p) or not root else os.path.join(root, p)
