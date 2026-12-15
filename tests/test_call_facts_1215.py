"""Owner 2026-12-15: one rule for a local call's facts -- its own time (never the gap between two events) and whether
a write created its file -- shared by Webbee's executor and an external shell's hooks."""
import os

from imperal_mcp import call_facts, hooks


def _spool(tmp_path, monkeypatch, name="s1"):
    monkeypatch.setenv("IMPERAL_MCP_SPOOL", str(tmp_path / "spool"))
    return hooks.Spool(name)


def test_finish_gives_the_calls_own_time_and_never_a_made_up_one(monkeypatch):
    t = iter([1000.0, 1000.25])
    monkeypatch.setattr(call_facts.time, "time", lambda: next(t))
    assert call_facts.finish(call_facts.start()) == {"duration_ms": 250}
    assert call_facts.finish(None) == {} and call_facts.finish({"at": "x"}) == {}


def test_a_write_says_whether_it_created_its_file(tmp_path):
    p = str(tmp_path / "a.txt")
    s = call_facts.start(p)
    open(p, "w").write("x")
    assert call_facts.finish(s, wrote=True)["created"] is True
    assert call_facts.finish(call_facts.start(p), wrote=True)["created"] is False
    assert "created" not in call_facts.finish(call_facts.start(), wrote=True)


def test_write_path_is_only_for_writes():
    assert call_facts.write_path("Write", {"file_path": "x.py"}, "/r") == os.path.join("/r", "x.py")
    assert call_facts.write_path("Read", {"file_path": "x.py"}, "/r") is None


def test_the_hooks_put_the_calls_own_facts_on_its_item(tmp_path, monkeypatch):
    sp = _spool(tmp_path, monkeypatch)
    pre = {"tool_use_id": "t1", "tool_name": "Write", "tool_input": {"file_path": "new.txt"}, "cwd": str(tmp_path)}
    hooks._call_started(sp, pre)
    (tmp_path / "new.txt").write_text("x")
    items = hooks._call_ended(sp, pre, [{"tool": "write_file"}, {"tool": "other"}])
    assert isinstance(items[0]["duration_ms"], int) and items[0]["created"] is True and "duration_ms" not in items[1]
    assert sp.state()["calls_started"] == {}
    assert hooks._call_ended(sp, {"tool_use_id": "unknown"}, [{"tool": "bash"}]) == [{"tool": "bash"}]


def test_calls_of_one_turn_started_at_once_keep_every_start(tmp_path, monkeypatch):
    """Brother 12-15: parallel calls of one turn -- the spool is changed under one lock, by tool_use_id only."""
    import threading
    sp = _spool(tmp_path, monkeypatch)
    ids = [f"t{i}" for i in range(16)]
    ts = [threading.Thread(target=hooks._call_started, args=(hooks.Spool("s1"), {"tool_use_id": i, "tool_name": "Bash",
                                                                                "tool_input": {}, "cwd": "/"}))
          for i in ids]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert set(sp.state()["calls_started"]) == set(ids)


def test_a_start_older_than_a_turn_is_dropped(tmp_path, monkeypatch):
    sp = _spool(tmp_path, monkeypatch)
    sp.update(calls_started={"old": {"at": 1.0}, "junk": "x"})
    hooks._call_started(sp, {"tool_use_id": "new", "tool_name": "Bash", "tool_input": {}, "cwd": "/"})
    assert set(sp.state()["calls_started"]) == {"new"}
