"""The destructive-consent question is a schema the MCP host accepts (2026-12-13): an elicitation schema takes
primitive fields only; a Literal was refused before the person was ever asked, so no destructive tool could run."""
from types import SimpleNamespace

from imperal_mcp import server


def test_the_decision_is_a_plain_string_with_its_three_choices():
    field = server._DestructiveConsent.model_fields["decision"]
    assert field.annotation is str
    schema = server._DestructiveConsent.model_json_schema()["properties"]["decision"]
    assert schema["type"] == "string" and schema["enum"] == ["approve_once", "autopilot", "reject"]


def test_the_mcp_library_accepts_the_schema():
    try:
        from mcp.server.elicitation import _validate_elicitation_schema as validate
    except ImportError:            # an older or newer library names it otherwise: the field check above stands
        return
    validate(server._DestructiveConsent)


def test_anything_but_the_three_choices_is_a_refusal():
    ok = SimpleNamespace(action="accept", data=SimpleNamespace(decision="approve_once"))
    odd = SimpleNamespace(action="accept", data=SimpleNamespace(decision="yes please"))
    gone = SimpleNamespace(action="decline", data=None)
    assert server._consent_from_elicit(ok) == "approve_once"
    assert server._consent_from_elicit(odd) == "reject" and server._consent_from_elicit(gone) == "reject"
