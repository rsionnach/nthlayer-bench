"""The Context block, on a snapshot correlate's own code built
(tests/case_fixtures.py)."""
from __future__ import annotations

import pytest
from case_fixtures import Core, held
from nthlayer_common.api_client import APIResult

from nthlayer_bench.sre.brief import BriefError
from nthlayer_bench.sre.case_context import find_snapshot, render_context

QUERY = 'sum(rate(http_requests_total{service="payment-api",code!~"5.."}[5m]))'


@pytest.fixture
def snapshot() -> dict:
    (row,) = held("ordinary")["assessments"]
    return row


def test_each_item_is_shown_in_full_with_its_source(snapshot):
    assert render_context(snapshot, "payment-api").split("\n") == [
        "Context",
        "  Runbook  https://runbooks.example.com/payment-api  (manifest: ownership.runbook)",
        "  Documentation  https://docs.example.com/payment-api  (manifest: ownership.documentation)",
        f"  SLO query: availability  {QUERY}  (manifest: slos.indicator_query)",
        "  Changes  2 in the 30 minutes before the breach",
    ]


def test_an_item_of_another_service_says_so(snapshot):
    lines = render_context(snapshot, "checkout").split("\n")
    assert lines[1].startswith("  Runbook (payment-api)  https://")


@pytest.mark.parametrize(("changes", "lookup", "line"), [
    ([], {"status": "ok", "lookback_seconds": 1800}, "none in the 30 minutes before the breach"),
    ([{}], {"status": "ok", "lookback_seconds": 60}, "1 in the 1 minute before the breach"),
    ([{}], {"status": "ok", "lookback_seconds": 90}, "1 in the 90 seconds before the breach"),
    ([{}] * 3 + [{"seconds_before_anchor": -45.0}], {"status": "capped", "lookback_seconds": 1800},
     "at least 3 in the 30 minutes before the breach"),
    ([{"seconds_before_anchor": -45.0}], {"status": "capped", "lookback_seconds": 1800},
     "not known: there were too many for correlate to read"),
    ([{}], {"status": "partial", "lookback_seconds": 1800},
     "1 in the 30 minutes before the breach (not every dependency was searched)"),
    ([], {"status": "failed", "lookback_seconds": 1800}, "not known: correlate could not read them"),
    ([{}], None, "1 before the breach"),
    ([{}], "capped", "1 before the breach"),
    ([{}], {"lookback_seconds": 0}, "1 before the breach"),
    ([{}], {"lookback_seconds": True}, "1 before the breach"),
    ([{}], {"lookback_seconds": "1800"}, "1 before the breach"),
])
def test_the_number_of_changes_says_how_far_it_can_be_trusted(snapshot, changes, lookup, line):
    snapshot["data"].update(change_candidates=changes, change_lookup=lookup)
    assert render_context(snapshot, "payment-api").split("\n")[-1] == f"  Changes  {line}"


@pytest.mark.parametrize("changes, count", [
    # correlate looks up to a minute past the breach (change_skew_seconds).
    ([{"seconds_before_anchor": 600.0}, {"seconds_before_anchor": -45.0}], "1"),
    ([{"seconds_before_anchor": -45.0}], "none"),
    ([{"seconds_before_anchor": 0.0}], "1"),
    ([{}, None, "text", {"seconds_before_anchor": "-45"}], "4"),
])
def test_a_change_after_the_breach_is_not_counted_before_it(snapshot, changes, count):
    snapshot["data"]["change_candidates"] = changes
    assert f"  Changes  {count} in the 30 minutes" in render_context(snapshot, "payment-api")


@pytest.mark.parametrize("changes", [None, 2, {"a": 1}])
def test_a_snapshot_without_a_list_of_changes_shows_no_number(snapshot, changes):
    snapshot["data"]["change_candidates"] = changes
    assert "Changes" not in render_context(snapshot, "payment-api")


@pytest.mark.parametrize("context", [[], None, "text", 7, [None, "text", {}]])
def test_a_snapshot_with_no_item_to_show_gives_no_block(snapshot, context):
    snapshot["data"]["context"] = context
    assert render_context(snapshot, "payment-api") == ""


@pytest.mark.parametrize("data", [None, "text", {}])
def test_a_snapshot_with_no_context_at_all_gives_no_block(data):
    """One from before correlate resolved context (opensrm-tko8.4)."""
    assert render_context({"id": "csn-1", "data": data}, "payment-api") == ""


@pytest.mark.parametrize("broken", [
    {"title": None}, {"title": ""}, {"ref": None}, {"ref": " \n"}, {"ref": ["https://x"]}])
def test_an_item_that_cannot_be_shown_does_not_hide_the_others(snapshot, broken):
    snapshot["data"]["context"][0].update(broken)
    lines = render_context(snapshot, "payment-api").split("\n")
    assert [line.split()[0] for line in lines] == ["Context", "Documentation", "SLO", "Changes"]


@pytest.mark.parametrize("odd", [{"source": None}, {"source": 7}, {"applies_to": None},
                                 {"applies_to": {"service": 7}}, {"applies_to": "text"}])
def test_an_item_with_less_to_say_is_still_shown(snapshot, odd):
    snapshot["data"]["context"][0].update(odd)
    source = "" if "source" in odd else "  (manifest: ownership.runbook)"
    assert render_context(snapshot, "payment-api").split("\n")[1] == (
        f"  Runbook  https://runbooks.example.com/payment-api{source}")


def test_no_text_from_a_manifest_adds_a_line_of_its_own(snapshot):
    item = snapshot["data"]["context"][2]
    item.update(ref="sum(\n  rate(x[5m])\n)\x1b[2J", title="a\n  Changes  9", source="b\nc")
    item["applies_to"]["service"] = "d\ne"
    lines = render_context(snapshot, "payment-api").split("\n")
    assert len(lines) == 5
    assert "  sum( rate(x[5m]) )\\x1b[2J  " in lines[3]


# -- finding it ---------------------------------------------------------------

async def test_the_snapshot_is_found_by_its_id_among_the_services_own():
    core = Core("ordinary")
    (mine,) = core.assessments
    newer = {**mine, "id": "csn-newer", "created_at": "2099-01-01T00:00:00+00:00"}
    core.assessments += [newer, {**mine, "service": "checkout"}, {**mine, "kind": "slo_status"}]
    assert await find_snapshot(core.client, "payment-api", {"vrd-breach-1", mine["id"]}) is mine
    core.client.get_assessments.assert_awaited_once_with(
        service="payment-api", kind="correlation_snapshot", limit=100)


@pytest.mark.parametrize(("newer", "found", "reads"), [
    (99, True, 1), (100, True, 2), (999, True, 2), (1000, False, 2)])
async def test_an_older_snapshot_is_looked_for_as_far_as_core_allows(newer, found, reads):
    core = Core("ordinary")
    (mine,) = core.assessments
    core.assessments += [{**mine, "id": f"csn-{n}", "created_at": "2099-01-01T00:00:00+00:00"}
                         for n in range(newer)]
    assert (await find_snapshot(core.client, "payment-api", {mine["id"]}) is mine) is found
    assert core.client.get_assessments.await_count == reads


async def test_a_snapshot_core_no_longer_holds_is_not_an_error():
    core = Core("ordinary")
    assert await find_snapshot(core.client, "payment-api", {"csn-gone"}) is None
    assert core.client.get_assessments.await_count == 1


@pytest.mark.parametrize("data", [None, {}, "text", 7, [None, "text", {"id": None}]])
async def test_an_answer_that_is_not_a_list_of_assessments_finds_nothing(data):
    core = Core("ordinary")
    core.client.get_assessments.side_effect = None
    core.client.get_assessments.return_value = APIResult(ok=True, status_code=200, data=data)
    assert await find_snapshot(core.client, "payment-api", {"csn-1"}) is None


async def test_a_refused_read_is_an_error():
    core = Core("ordinary")
    core.client.get_assessments.side_effect = None
    core.client.get_assessments.return_value = APIResult(ok=False, status_code=503, error="busy")
    with pytest.raises(BriefError, match="busy.*503"):
        await find_snapshot(core.client, "payment-api", {"csn-1"})
