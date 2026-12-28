"""What nthlayer-common's client makes of core's own answers about who calls.

``fixtures/core_auth_answers.json`` is written by core itself
(``fixtures/generate_core_auth_answers.py``). ``WHOAMI`` maps each of its
``whoami_*`` answers, without the prefix, to the ``APIResult`` a real
``CoreAPIClient`` returns for it.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
from nthlayer_common.api_client import APIResult, CoreAPIClient

ANSWERS = json.loads((Path(__file__).parent / "fixtures" / "core_auth_answers.json").read_text())


def core_answering(name: str, *, token: str | None = "t") -> CoreAPIClient:
    """A real client of a core that gives the answer ``name`` to everything."""
    answer = ANSWERS[name]

    async def handle(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0)
        return httpx.Response(answer["status"], text=answer["body"])

    client = CoreAPIClient(base_url="http://core", max_retries=0, token=token)
    client._client = httpx.AsyncClient(
        base_url="http://core", transport=httpx.MockTransport(handle))
    return client


async def _whoami(name: str) -> APIResult:
    client = core_answering(name, token=None if name == "whoami_no_token" else "t")
    try:
        return await client.whoami()
    finally:
        await client.close()


async def _read_all() -> dict[str, APIResult]:
    return {name.removeprefix("whoami_"): await _whoami(name)
            for name in ANSWERS if name.startswith("whoami_")}


WHOAMI = asyncio.run(_read_all())
