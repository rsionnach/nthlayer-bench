"""Who core says the operator is, and whether they may decide [opensrm-hz6y].

Core's answers are its own (``core_auth``), read by nthlayer-common's client.
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import httpx
import pytest
from core_auth import ANSWERS, WHOAMI, core_answering
from nthlayer_common.api_client import APIResult

from nthlayer_bench.sre.operator_check import (
    APPROVER_ROLE,
    OperatorCheck,
    Refusal,
    check_operator,
    decision_refusal,
    refusal_message,
)
from nthlayer_bench.sre.operator_identity import OperatorIdentity, operator_identity

ALICE = operator_identity("alice")
UNNAMED = operator_identity("operator")

IDENTITIES = {
    # In token mode core's word replaces the name given, unhashed.
    "token_operator": OperatorIdentity("alice-oncall", "alice-oncall"),
    "token_writer": OperatorIdentity("workers", "workers"),
    "token_reader": OperatorIdentity("dashboards", "dashboards"),
    # Core authenticates no one: whoever they said they are.
    "open": ALICE,
    "insecure": ALICE,
    "absent": ALICE,
    # Core refused to say.
    "no_token": ALICE,
    "unknown_token": ALICE,
}
assert len(IDENTITIES) == 8


async def _check(name: str, named: OperatorIdentity = ALICE) -> OperatorCheck:
    return await check_operator(AsyncMock(whoami=AsyncMock(return_value=WHOAMI[name])), named)


def test_every_answer_core_gives_is_covered():
    assert set(IDENTITIES) == set(WHOAMI)


@pytest.mark.parametrize("name", IDENTITIES)
async def test_the_identity_is_core_s_when_it_authenticates(name):
    check = await _check(name)
    assert check.identity == IDENTITIES[name]
    assert check.authenticated is name.startswith("token_")
    assert check.unauthorized is (name in ("no_token", "unknown_token"))
    assert bool(check.problem) is check.unauthorized


@pytest.mark.parametrize(("name", "problem"), [
    ("no_token", "it needs a token in NTHLAYER_CORE_TOKEN, read when the Bench starts"),
    ("unknown_token", "it does not accept the token in NTHLAYER_CORE_TOKEN, read when the Bench starts"),
])
async def test_a_missing_token_and_a_refused_one_read_as_what_they_are(name, problem):
    """The operator sets a token for one and replaces it for the other."""
    assert (await _check(name)).problem == problem


@pytest.mark.parametrize("body", [
    # Common refuses an auth mode it does not know, which decides whether the
    # principal is real, and a body with no principal.
    '{"principal": "alice-oncall", "roles": ["operator"], "auth": "biscuit"}',
    '{"roles": ["operator"], "auth": "token"}',
    "<html>login</html>",
])
async def test_an_unreadable_answer_names_no_one(body, monkeypatch):
    monkeypatch.setitem(ANSWERS, "whoami_unreadable", {"status": 200, "body": body})
    client = core_answering("whoami_unreadable")
    check = await check_operator(client, ALICE)
    await client.close()
    assert (check.identity, check.whoami, check.unauthorized) == (ALICE, None, False)
    assert decision_refusal(check, approving=True) is Refusal.UNKNOWN_OPERATOR


@pytest.mark.parametrize(("result", "problem"), [
    (APIResult(ok=False, status_code=0, error="connection_failed"), "no answer"),
    (APIResult(ok=False, status_code=503, error="unavailable"), "status=503: unavailable"),
    (APIResult(ok=False, status_code=403, error="forbidden"), "status=403: forbidden"),
    # A gateway's error can be a whole page.
    (APIResult(ok=False, status_code=502, error="<html>\n" + "x" * 500),
     "status=502: <html>\\n" + "x" * 180),
])
async def test_no_answer_is_a_problem_not_an_open_core(result, problem):
    check = await check_operator(AsyncMock(whoami=AsyncMock(return_value=result)), ALICE)
    assert (check.problem, check.unauthorized) == (problem, False)
    assert decision_refusal(check, approving=False) is Refusal.UNKNOWN_OPERATOR


@pytest.mark.parametrize(("exc", "logged"), [
    # Common's client lets a connection dropped mid-answer through.
    (httpx.ReadError("dropped"), False),
    (ValueError("bad body"), True),
])
async def test_an_exception_is_a_problem(exc, logged, caplog):
    check = await check_operator(AsyncMock(whoami=AsyncMock(side_effect=exc)), ALICE)
    assert check.problem == f"{type(exc).__name__}: {exc}"
    assert any(r.exc_info for r in caplog.records) is logged


@pytest.mark.parametrize(("name", "named", "approve", "reject"), [
    ("token_operator", ALICE, None, None),
    # The token names them, so the role label is no obstacle.
    ("token_operator", UNNAMED, None, None),
    ("token_writer", ALICE, Refusal.NOT_ALLOWED, None),
    ("token_reader", ALICE, Refusal.NOT_ALLOWED, Refusal.NOT_ALLOWED),
    ("open", ALICE, None, None),
    ("open", UNNAMED, Refusal.UNNAMED_OPERATOR, Refusal.UNNAMED_OPERATOR),
    ("insecure", ALICE, None, None),
    ("insecure", UNNAMED, Refusal.UNNAMED_OPERATOR, Refusal.UNNAMED_OPERATOR),
    ("absent", ALICE, None, None),
    ("absent", UNNAMED, Refusal.UNNAMED_OPERATOR, Refusal.UNNAMED_OPERATOR),
    ("no_token", ALICE, Refusal.UNKNOWN_OPERATOR, Refusal.UNKNOWN_OPERATOR),
    ("unknown_token", ALICE, Refusal.UNKNOWN_OPERATOR, Refusal.UNKNOWN_OPERATOR),
])
async def test_who_may_decide(name, named, approve, reject):
    check = await _check(name, named)
    assert decision_refusal(check, approving=True) is approve
    assert decision_refusal(check, approving=False) is reject


async def test_a_role_this_bench_does_not_know_changes_nothing(monkeypatch):
    body = '{"principal": "alice", "roles": ["auditor", "operator"], "auth": "token"}'
    monkeypatch.setitem(ANSWERS, "whoami_more_roles", {"status": 200, "body": body})
    client = core_answering("whoami_more_roles")
    check = await check_operator(client, UNNAMED)
    await client.close()
    assert decision_refusal(check, approving=True) is None


async def test_the_approver_role_is_the_one_core_requires():
    client = core_answering("approval_by_writer")
    result = await client.submit_verdict({})
    await client.close()
    assert result.status_code == 403
    assert result.detail["required_roles"] == [APPROVER_ROLE]


@pytest.mark.parametrize(("approving", "decision"), [(True, "approve"), (False, "reject")])
async def test_a_role_refusal_names_the_decision(approving, decision):
    message = refusal_message(
        Refusal.NOT_ALLOWED, await _check("token_reader"), approving=approving)
    assert {"approve", "reject"} & set(message.replace(":", "").split()) == {decision}


def test_a_principal_cannot_add_a_line_to_a_refusal():
    """Core refuses only a blank name or space around it (auth.parse_tokens)."""
    name = "bob\nCore accepted your approval."
    check = OperatorCheck(OperatorIdentity(name, name), WHOAMI["token_reader"].data)
    assert refusal_message(Refusal.NOT_ALLOWED, check, approving=True).isprintable()


@pytest.mark.parametrize("approving", [True, False])
async def test_each_refusal_has_its_own_words(approving):
    checks = {Refusal.UNKNOWN_OPERATOR: await _check("no_token"),
              Refusal.UNNAMED_OPERATOR: await _check("open", UNNAMED),
              Refusal.NOT_ALLOWED: await _check("token_reader")}
    assert set(checks) == set(Refusal)
    messages = {r: refusal_message(r, c, approving=approving) for r, c in checks.items()}
    # What only this refusal can tell the operator.
    telling = {Refusal.UNKNOWN_OPERATOR: checks[Refusal.UNKNOWN_OPERATOR].problem,
               Refusal.UNNAMED_OPERATOR: "--operator NAME",
               Refusal.NOT_ALLOWED: "dashboards"}
    for refusal, words in telling.items():
        assert [r for r, message in messages.items() if words in message] == [refusal]
