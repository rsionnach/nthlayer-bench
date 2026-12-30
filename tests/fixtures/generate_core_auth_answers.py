"""Regenerates core_auth_answers.json from nthlayer-core itself (opensrm-hz6y).

Not collected by pytest and not runnable from this repo's venv: it imports
nthlayer-core, which nthlayer-bench does not depend on. Run it with core's own
interpreter, so that the fixture is what core answers, not what the Bench reads:

    cd ../nthlayer-core && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python \\
        ../nthlayer-bench/tests/fixtures/generate_core_auth_answers.py \\
        > ../nthlayer-bench/tests/fixtures/core_auth_answers.json

Each entry is ``{"status", "body"}`` as the ASGI app sent it, ``body`` being the
text. The ``whoami_*`` entries are GET /whoami:

- ``token_<role>``: a token whose principal holds that role alone;
- ``no_token``, ``unknown_token``: a core with a tokens file refusing the caller;
- ``open``, ``insecure``: the two modes with no tokens file;
- ``whoami_absent``: a path core does not serve. A core older than /whoami
  (before 5.0.0) answers GET /whoami so, and has no authentication.

``approval_by_writer`` is POST /verdicts of an approval with a writer's token,
``note_by_reader`` and ``note_by_unknown_token`` of an operator's note: the ways
core refuses a note that the Bench built.
"""
import asyncio
import hashlib
import json
import sys

import httpx
import structlog

from nthlayer_core.auth import AuthConfig, AuthMode, parse_tokens, set_auth
from nthlayer_core.server import app

# Core logs to stdout, which is the fixture.
structlog.configure(logger_factory=structlog.PrintLoggerFactory(sys.stderr))

PRINCIPALS = {"operator": "alice-oncall", "writer": "workers", "reader": "dashboards"}


async def ask(token: str | None, method: str = "GET", path: str = "/whoami", **kwargs) -> dict:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://core") as client:
        response = await client.request(method, path, headers=headers, **kwargs)
    return {"status": response.status_code, "body": response.text}


async def main() -> None:
    answers = {}
    set_auth(AuthConfig(AuthMode.TOKEN, parse_tokens({"tokens": [
        {"sha256": hashlib.sha256(role.encode()).hexdigest(), "principal": name, "roles": [role]}
        for role, name in PRINCIPALS.items()
    ]})))
    for role in PRINCIPALS:
        answers[f"whoami_token_{role}"] = await ask(role)
    answers["whoami_no_token"] = await ask(None)
    answers["whoami_unknown_token"] = await ask("nobody")
    answers["approval_by_writer"] = await ask(
        "writer", "POST", "/verdicts",
        json={"id": "approval-r-1", "type": "approval", "created_at": "2026-12-28T00:00:00+00:00"},
    )
    note = {"id": "vrd-1", "type": "operator_note", "created_at": "2026-12-28T00:00:00+00:00"}
    for key, token in (("note_by_reader", "reader"), ("note_by_unknown_token", "nobody")):
        answers[key] = await ask(token, "POST", "/verdicts", json=note)
    set_auth(AuthConfig(AuthMode.OPEN))
    answers["whoami_open"] = await ask(None)
    answers["whoami_absent"] = await ask(None, path="/no-such-route")
    set_auth(AuthConfig(AuthMode.INSECURE))
    answers["whoami_insecure"] = await ask(None)
    json.dump(answers, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


asyncio.run(main())
