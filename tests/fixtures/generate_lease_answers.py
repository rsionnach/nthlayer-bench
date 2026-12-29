"""Regenerates lease_answers.json from nthlayer-core itself (opensrm-o6c5).

Not collected by pytest and not runnable from this repo's venv, as
``generate_core_auth_answers.py``. Run it with core's own interpreter:

    cd ../nthlayer-core && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python \\
        ../nthlayer-bench/tests/fixtures/generate_lease_answers.py \\
        > ../nthlayer-bench/tests/fixtures/lease_answers.json

Each entry is ``{"status", "body"}`` as core sent it, asked in this order of
one store, for one lease: Bench 1 takes it, takes it again, Bench 2 asks for
it and tries to release it, Bench 1 releases it, and releases it again.
``refused`` is a reader's token asking; ``absent`` a path core does not serve,
which is how a core before 5.3.0 answers ``POST /leases/{name}``.
"""
import asyncio
import hashlib
import json
import sys
import tempfile

import httpx
import structlog

from nthlayer_core import server
from nthlayer_core.auth import AuthConfig, AuthMode, parse_tokens, set_auth
from nthlayer_core.store import Store

# Core logs to stdout, which is the fixture.
structlog.configure(logger_factory=structlog.PrintLoggerFactory(sys.stderr))

LEASE = "/leases/bench-decision-case-INC-2026-0001"


async def ask(method: str, path: str, **kwargs) -> dict:
    transport = httpx.ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://core") as client:
        response = await client.request(method, path, **kwargs)
    return {"status": response.status_code, "body": response.text}


async def main() -> None:
    def take(holder: str) -> dict:
        return {"json": {"holder": holder, "ttl_seconds": 300}}

    with tempfile.TemporaryDirectory() as folder:
        server.set_store(Store(f"{folder}/core.db"))
        set_auth(AuthConfig(AuthMode.OPEN))
        answers = {
            "granted": await ask("POST", LEASE, **take("bench-1")),
            "renewed": await ask("POST", LEASE, **take("bench-1")),
            "held": await ask("POST", LEASE, **take("bench-2")),
            "release_held": await ask("DELETE", LEASE, params={"holder": "bench-2"}),
            "released": await ask("DELETE", LEASE, params={"holder": "bench-1"}),
            "release_free": await ask("DELETE", LEASE, params={"holder": "bench-1"}),
            "absent": await ask("POST", "/no-such-route/x", **take("bench-1")),
        }
        set_auth(AuthConfig(AuthMode.TOKEN, parse_tokens({"tokens": [
            {"sha256": hashlib.sha256(b"r").hexdigest(), "principal": "dash", "roles": ["reader"]}]})))
        answers["refused"] = await ask(
            "POST", LEASE, headers={"Authorization": "Bearer r"}, **take("bench-1"))
    json.dump(answers, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


asyncio.run(main())
