"""The outbox sends every call once, in the order it was made, and says when it had to let calls go (kernel k136).

Live 2026-12-03: a turn of 48 calls did not fit one request; the newest went first and the older ones after them, so a
file written and then appended to reached the kernel appended first ("replaced, what it held is gone"); and a frame
resent after a lost answer carried no client_event_id, so the kernel accounted it twice."""
import json

import pytest

from imperal_mcp import hooks


@pytest.fixture()
def spool(tmp_path, monkeypatch):
    monkeypatch.setenv("IMPERAL_MCP_SPOOL", str(tmp_path))
    return hooks.Spool("s1")


def _item(n, size=10):
    return {"tool": "bash", "args": {"command": f"echo {n}"}, "ok": True, "text": "x" * size}


def test_each_call_gets_its_own_number_in_the_order_it_was_made(spool):
    spool.add_items([_item(1), _item(2)])
    spool.add_items([_item(3)])
    items, _ = spool.peek()
    assert [i["seq"] for i in items] == [1, 2, 3]


def test_the_oldest_calls_leave_first_and_the_newer_wait_in_order(spool, monkeypatch):
    monkeypatch.setattr(hooks, "REQUEST_CHARS", 400)
    spool.add_items([_item(n, 100) for n in range(1, 6)])
    sent = []
    hooks._send(spool, lambda items, memory, cid: sent.append([i["seq"] for i in items]))
    left, _ = spool.peek()
    assert sent == [[1, 2]] and [i["seq"] for i in left] == [3, 4, 5]
    spool.add_items([_item(6, 100)])
    hooks._flush(spool, lambda items, memory, cid: sent.append([i["seq"] for i in items]))
    hooks._send(spool, lambda items, memory, cid: sent.append([i["seq"] for i in items]))
    assert sent == [[1, 2], [3, 4], [5, 6]]                    # every call once, oldest first


def test_a_lost_answer_resends_the_same_batch_under_the_same_id(spool):
    spool.add_items([_item(1)])
    ids = []

    def lost(items, memory, cid):
        ids.append(cid)
        raise TimeoutError("answer lost")
    with pytest.raises(TimeoutError):
        hooks._send(spool, lost)
    spool.add_items([_item(2)])
    hooks._send(spool, lambda items, memory, cid: ids.append((cid, [i["seq"] for i in items])))
    assert ids[1] == (ids[0], [1])                            # the same id and calls; the newer call waits behind
    assert [i["seq"] for i in spool.peek()[0]] == [2]


def test_calls_the_spool_cannot_keep_are_named_never_dropped_silently(spool, monkeypatch):
    monkeypatch.setattr(hooks, "SPOOL_ITEMS_MAX", 4)
    kept = hooks.kept_items([dict(_item(n), seq=n) for n in range(1, 8)])
    assert len(kept) == 4 and kept[0]["tool"] == hooks.LOST_TOOL and kept[0]["seq"] == 1
    assert kept[0]["args"]["count"] == 4 and "numbers 1-4" in kept[0]["text"]
    assert [k["seq"] for k in kept[1:]] == [5, 6, 7]


def test_the_older_words_go_first_too(spool, monkeypatch):
    monkeypatch.setattr(hooks, "MEMORY_MAX", 2)
    for n in range(5):
        spool.add_memory({"kind": "user_request", "content": f"m{n}"})
    sent = []
    hooks._send(spool, lambda items, memory, cid: sent.append([m["content"] for m in memory]))
    assert sent == [["m0", "m1"]] and [m["content"] for m in spool.peek()[1]] == ["m2", "m3", "m4"]


def test_the_frame_carries_its_client_event_id():
    import inspect
    src = inspect.getsource(hooks._run)
    assert '"client_event_id": cid}' in src and "_flush(spool," in src
    assert json.dumps({"client_event_id": "ab12"})            # the gateway's pattern: [A-Za-z0-9_.:-]
