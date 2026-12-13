"""Sign-in by code (2026-12-13): the terminal shows a QR of the link with the code in it, and tells the gateway who
asks -- this app, its version, this computer and its system -- so the approving page names it."""
import asyncio
from types import SimpleNamespace

from imperal_mcp import auth


def test_the_prompt_shows_a_qr_and_the_link_with_the_code(capsys):
    auth._default_prompt("ABCD-EFGH", "https://panel.example/device", "https://panel.example/device?code=ABCD-EFGH")
    out = capsys.readouterr().out
    assert "Scan with your phone" in out and "https://panel.example/device?code=ABCD-EFGH" in out
    assert "ABCD-EFGH" in out
    assert any(ch in out for ch in "▀▄█")        # the QR is drawn with half and full blocks


def test_without_a_qr_the_link_and_the_code_still_sign_in(monkeypatch, capsys):
    monkeypatch.setattr(auth, "qr_text", lambda url: "")
    auth._default_prompt("ABCD-EFGH", "https://panel.example/device", "https://panel.example/device?code=ABCD-EFGH")
    out = capsys.readouterr().out
    assert "Scan with your phone" not in out and "device?code=ABCD-EFGH" in out


def test_who_asks_fits_the_gateways_form():
    info = auth.client_info()
    assert info["client_kind"] == "cli"
    for key, limit in (("device_name", 80), ("os_name", 40), ("os_version", 40), ("app_version", 40)):
        assert info[key] is None or (isinstance(info[key], str) and 0 < len(info[key]) <= limit), key


def test_the_authorize_request_carries_who_asks(monkeypatch):
    sent = {}

    class _Resp:
        status_code, content = 400, b"{}"

        def json(self):
            return {}

        text = "no"

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, **k):
            sent.update(json or {})
            return _Resp()
    monkeypatch.setattr(auth.httpx, "AsyncClient", _Client)
    try:
        asyncio.run(auth.login_device(SimpleNamespace(api_url="https://gw.example"), on_prompt=lambda *a: None,
                                      open_browser=False))
    except RuntimeError:
        pass
    assert sent["client_kind"] == "cli" and "device_name" in sent and "os_name" in sent and sent["code_challenge"]
