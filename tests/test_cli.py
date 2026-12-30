"""Tests for ``nthlayer_bench.cli`` argument validation."""
from __future__ import annotations

import hashlib

import pytest

from nthlayer_bench.cli import _validate_case_id
from nthlayer_bench.sre import DraftStore, NoteStore, OperatorIdentity


class TestValidateCaseId:
    def test_unset_is_none(self):
        assert _validate_case_id(None) is None

    def test_empty_string_is_none(self):
        assert _validate_case_id("") is None

    def test_whitespace_only_is_none(self):
        """`--case-id "   "` is operator typo territory; treat it as if
        unset rather than rendering a useless inline error."""
        assert _validate_case_id("   ") is None

    def test_strips_surrounding_whitespace(self):
        assert _validate_case_id("  case-123  ") == "case-123"

    def test_normal_case_id_passes_through(self):
        assert _validate_case_id("case-fraud-detect-001") == "case-fraud-detect-001"

    def test_forward_slash_rejected(self):
        """Path-segment delimiter would reshape the request URL when
        interpolated into f"/cases/{case_id}". Reject at the boundary."""
        with pytest.raises(SystemExit):
            _validate_case_id("../cases/foo")

    def test_question_mark_rejected(self):
        """Query delimiter would split the path into path + query."""
        with pytest.raises(SystemExit):
            _validate_case_id("case?x=1")

    def test_hash_rejected(self):
        """Fragment delimiter."""
        with pytest.raises(SystemExit):
            _validate_case_id("case#frag")

    def test_leading_double_dot_rejected(self):
        """Even without slashes, a leading '..' is path-traversal-shaped
        and rejected to keep operator intent unambiguous."""
        with pytest.raises(SystemExit):
            _validate_case_id("..foo")


class TestOperatorFlag:
    """``--operator`` reaches BenchApp (opensrm-4ohq); a bad name exits."""

    def _main(self, monkeypatch, argv, env=None):
        from unittest.mock import MagicMock

        from nthlayer_bench import cli

        monkeypatch.setattr("sys.argv", ["nthlayer-bench", *argv])
        monkeypatch.delenv("NTHLAYER_OPERATOR", raising=False)
        for key, value in (env or {}).items():
            monkeypatch.setenv(key, value)
        bench_app = MagicMock()
        # main imports BenchApp inside the function: patch it at its source.
        monkeypatch.setattr("nthlayer_bench.app.BenchApp", bench_app)
        cli.main()
        return bench_app

    def test_unsent_notes_are_kept_for_a_week_in_the_state_directory(self, monkeypatch, tmp_path):
        bench_app = self._main(
            monkeypatch, ["--core-url", "http://core:1/"], env={"XDG_STATE_HOME": str(tmp_path)})
        notes, drafts = (bench_app.call_args.kwargs[k] for k in ("note_store", "draft_store"))
        root = tmp_path / "nthlayer-bench"
        assert (type(notes), type(drafts)) == (NoteStore, DraftStore)
        # Apart, so that no Bench takes a draft for a note to send.
        assert notes.directory("alice") == NoteStore(
            root / "notes", "http://core:1").directory("alice")
        assert drafts.directory("alice") == DraftStore(
            root / "drafts", "http://core:1").directory("alice")
        assert notes.keep_days == drafts.keep_days == 7
        assert bench_app.call_args.kwargs["no_store_reason"] == ""

    def test_how_long_notes_are_kept_is_the_operators_choice(self, monkeypatch):
        for days in ("1", "3650"):
            bench_app = self._main(monkeypatch, ["--keep-notes", days])
            assert bench_app.call_args.kwargs["note_store"].keep_days == int(days)
            assert bench_app.call_args.kwargs["draft_store"].keep_days == int(days)

    @pytest.mark.parametrize("days", ["0", "-1", "3651", "1.5", "week", ""])
    def test_a_number_of_days_that_is_none_exits(self, monkeypatch, capsys, days):
        with pytest.raises(SystemExit) as exc:
            self._main(monkeypatch, ["--keep-notes", days])
        assert exc.value.code == 2
        assert "1 to 3650" in capsys.readouterr().err

    def test_without_a_home_directory_the_bench_still_starts(self, monkeypatch):
        def no_home():
            raise RuntimeError("Could not determine home directory.")

        monkeypatch.delenv("XDG_STATE_HOME", raising=False)
        monkeypatch.setattr("pathlib.Path.home", no_home)
        bench_app = self._main(monkeypatch, [])
        assert bench_app.call_args.kwargs["note_store"] is None
        assert bench_app.call_args.kwargs["draft_store"] is None
        assert bench_app.call_args.kwargs["no_store_reason"]

    def test_flag_is_passed_to_the_app(self, monkeypatch):
        bench_app = self._main(monkeypatch, ["--operator", " alice "])
        assert bench_app.call_args.kwargs["identity"].name == "alice"
        bench_app.return_value.run.assert_called_once_with()

    def test_env_var_is_used_without_the_flag(self, monkeypatch):
        bench_app = self._main(monkeypatch, [], env={"NTHLAYER_OPERATOR": "bob"})
        assert bench_app.call_args.kwargs["identity"].name == "bob"

    def test_flag_beats_the_env_var(self, monkeypatch):
        bench_app = self._main(monkeypatch, ["--operator", "alice"],
                               env={"NTHLAYER_OPERATOR": "bob"})
        assert bench_app.call_args.kwargs["identity"].name == "alice"

    def test_neither_gives_the_role_label(self, monkeypatch):
        bench_app = self._main(monkeypatch, [])
        assert bench_app.call_args.kwargs["identity"] == OperatorIdentity("operator", "operator")

    def test_a_name_is_recorded_hashed_by_default(self, monkeypatch):
        """opensrm-mww9: override spec section 4 privacy default."""
        bench_app = self._main(monkeypatch, ["--operator", "alice"])
        assert bench_app.call_args.kwargs["identity"] == OperatorIdentity(
            "alice", hashlib.sha256(b"alice").hexdigest())

    def test_plaintext_operator_records_the_name(self, monkeypatch):
        bench_app = self._main(monkeypatch, ["--operator", "alice", "--plaintext-operator"])
        assert bench_app.call_args.kwargs["identity"] == OperatorIdentity("alice", "alice")

    @pytest.mark.parametrize(("argv", "env"), [
        (["--operator", "alice\nsmith"], {}),
        ([], {"NTHLAYER_OPERATOR": "alice\x1b[31m"}),
    ])
    def test_a_non_printable_name_exits_before_the_app_starts(self, monkeypatch, argv, env):
        with pytest.raises(SystemExit) as caught:
            self._main(monkeypatch, argv, env=env)
        assert isinstance(caught.value.code, str)

    @pytest.mark.parametrize("token", ["two words", "t\u00f6ken"])
    def test_a_token_no_request_can_carry_exits_before_the_app_starts(self, monkeypatch, token):
        """nthlayer-common refuses it when the client is made [opensrm-hz6y]."""
        with pytest.raises(SystemExit) as caught:
            self._main(monkeypatch, [], env={"NTHLAYER_CORE_TOKEN": token})
        assert isinstance(caught.value.code, str)
        assert token not in caught.value.code

    @pytest.mark.parametrize("token", ["", "t0ken"])
    def test_a_usable_token_or_none_starts_the_app(self, monkeypatch, token):
        bench_app = self._main(monkeypatch, [], env={"NTHLAYER_CORE_TOKEN": token})
        bench_app.return_value.run.assert_called_once_with()
