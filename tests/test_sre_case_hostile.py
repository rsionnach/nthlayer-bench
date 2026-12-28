"""Any field of a stored verdict may hold anything (opensrm-ao2x).

Core checks that ``id``, ``type`` and ``created_at`` are strings, and stores the
rest as sent. So: every other field of every verdict that respond and measure
really wrote on a case (tests/case_fixtures.py), at every depth, given each
kind of JSON value in turn. ``derived`` is core's own and is left alone.
"""
from __future__ import annotations

import copy
from collections.abc import Iterator

import pytest
from case_fixtures import Core, ok
from core_read import read_all

from nthlayer_bench.sre.brief import build_paging_brief, render_brief
from nthlayer_bench.sre.post_incident import (
    build_post_incident_review,
    render_post_incident_review,
)
from nthlayer_bench.sre.reasoning_capture import fetch_operator_notes
from nthlayer_bench.sre.remediation_approve import load_approve_target
from nthlayer_bench.sre.remediation_reject import load_reject_target
from nthlayer_bench.sre.verdict_fields import is_degraded

ANYTHING = (None, "text", 7, True, 1.5, ["a"], [["a"], {"b": 1}, None], {"a": {"b": 1}})
CHECKED_BY_CORE = {"id", "type", "created_at", "derived"}


def _paths(value: object, path: tuple = ()) -> Iterator[tuple]:
    if path:
        yield path
    if isinstance(value, dict):
        for key in value:
            if path or key not in CHECKED_BY_CORE:
                yield from _paths(value[key], (*path, key))


def _with(row: dict, path: tuple, value: object) -> dict:
    row = copy.deepcopy(row)
    at = row
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = value
    return row


async def _read_everything(client, case_id: str) -> None:
    render_brief(await build_paging_brief(client, case_id))
    render_post_incident_review(await build_post_incident_review(client, case_id))
    await fetch_operator_notes(client, case_id)
    await load_approve_target(client, case_id)
    await load_reject_target(client, case_id)


@pytest.mark.parametrize("scenario", ["ordinary", "infrastructure", "approved_and_failed"])
async def test_no_field_of_a_verdict_can_take_a_case_away(scenario):
    core = Core(scenario)
    case, rows = core.cases[0], read_all(core.verdicts)
    client = core.client
    raised, tried = [], 0
    for index, row in enumerate(rows):
        for path in _paths(row):
            for value in ANYTHING:
                held = [*rows[:index], _with(row, path, value), *rows[index + 1:]]
                (anchor,) = [v for v in held if v["id"] == case["underlying_verdict"]]
                client.get_verdict.side_effect = [ok(anchor)] * 5
                client.get_descendants.side_effect = [ok([v for v in held if v is not anchor])] * 5
                tried += 1
                try:
                    await _read_everything(client, case["id"])
                except Exception as exc:
                    raised.append((row["type"], ".".join(path), value, repr(exc)))
    assert raised == []
    assert tried > 1000


@pytest.mark.parametrize("tags", [None, 7, "degraded", ["other"], {"degraded": 1}])
async def test_only_a_list_that_holds_the_tag_says_an_agent_failed(tags):
    core = Core("ordinary")
    core.of(core.cases[0], "triage")["judgment"]["tags"] = tags
    core.verdicts = [v for v in core.verdicts if v["type"] != "remediation"]
    brief = await build_paging_brief(core.client, core.cases[0]["id"])
    assert (brief.severity, brief.awaiting) == (2, ["remediation"])
    assert is_degraded({"judgment": {"tags": ["other", "degraded"]}})


async def test_an_approval_result_that_names_no_action_is_still_a_result():
    """respond writes a null when the incident holds no remediation (workers
    respond/worker.py ``_escalate_approval``)."""
    core = Core("approved_and_failed")
    core.verdicts[-1]["metadata"]["custom"]["approved_action"] = None
    brief = await build_paging_brief(core.client, core.cases[0]["id"])
    assert brief.approval_result.startswith("approved action failed")


@pytest.mark.parametrize("value", [None, 7, ["a"], {"a": 1}])
async def test_a_breach_summary_that_is_not_text_is_not_shown(value):
    core = Core("ordinary")
    core.verdicts = core.verdicts[:1]
    core.verdicts[0]["subject"]["summary"] = value
    assert (await build_paging_brief(core.client, core.cases[0]["id"])).summary == ""
