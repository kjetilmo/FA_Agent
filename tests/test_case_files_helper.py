"""Tests for case-file sidecar path helpers (Phase 4A.6)."""

from __future__ import annotations

import pytest

from fabot.workspace import (
    AmbiguousCaseFilesError,
    case_json_path,
    find_case_json,
    find_lineage_json,
    find_result_json,
    is_legacy_case_dir,
    lineage_json_path,
    result_json_path,
)


def test_case_json_path_with_uid_emits_uid_tagged_name(tmp_path):
    p = case_json_path(tmp_path, uid="ABCDEF234567")
    assert p == tmp_path / "case.ABCDEF234567.json"


def test_result_json_path_with_uid(tmp_path):
    p = result_json_path(tmp_path, uid="ABCDEF234567")
    assert p.name == "result.ABCDEF234567.json"


def test_lineage_json_path_with_uid(tmp_path):
    p = lineage_json_path(tmp_path, uid="ABCDEF234567")
    assert p.name == "lineage.ABCDEF234567.json"


def test_read_mode_prefers_uid_tagged_over_legacy(tmp_path):
    (tmp_path / "case.json").write_text("{}")
    (tmp_path / "case.ABCDEF234567.json").write_text("{}")
    p = case_json_path(tmp_path)
    assert p.name == "case.ABCDEF234567.json"


def test_read_mode_falls_back_to_legacy_bare_name(tmp_path):
    (tmp_path / "case.json").write_text("{}")
    p = case_json_path(tmp_path)
    assert p == tmp_path / "case.json"


def test_read_mode_returns_legacy_path_when_nothing_exists(tmp_path):
    p = case_json_path(tmp_path)
    assert p == tmp_path / "case.json"
    assert not p.exists()


def test_read_mode_ambiguous_multiple_uid_tagged_raises(tmp_path):
    (tmp_path / "case.ABCDEF234567.json").write_text("{}")
    (tmp_path / "case.HJKMNP345678.json").write_text("{}")
    with pytest.raises(AmbiguousCaseFilesError):
        case_json_path(tmp_path)


def test_result_read_disambiguates_with_legacy_case_uid(tmp_path):
    (tmp_path / "case.json").write_text(
        '{"name": "retry", "case_uid": "HJKMNP345678"}', encoding="utf-8"
    )
    (tmp_path / "result.ABCDEF234567.json").write_text(
        '{"status": "failed", "case_uid": "ABCDEF234567"}', encoding="utf-8"
    )
    current = tmp_path / "result.HJKMNP345678.json"
    current.write_text(
        '{"status": "ok", "case_uid": "HJKMNP345678"}', encoding="utf-8"
    )

    assert result_json_path(tmp_path) == current
    assert find_result_json(tmp_path) == current


def test_result_read_disambiguates_with_uid_tagged_case(tmp_path):
    (tmp_path / "case.HJKMNP345678.json").write_text(
        '{"name": "retry", "case_uid": "HJKMNP345678"}', encoding="utf-8"
    )
    (tmp_path / "result.ABCDEF234567.json").write_text(
        '{"status": "failed", "case_uid": "ABCDEF234567"}', encoding="utf-8"
    )
    current = tmp_path / "result.HJKMNP345678.json"
    current.write_text(
        '{"status": "ok", "case_uid": "HJKMNP345678"}', encoding="utf-8"
    )

    assert result_json_path(tmp_path) == current


def test_result_read_still_raises_when_current_uid_does_not_match(tmp_path):
    (tmp_path / "case.json").write_text(
        '{"name": "retry", "case_uid": "ZZZZZZZZZZZZ"}', encoding="utf-8"
    )
    (tmp_path / "result.ABCDEF234567.json").write_text("{}", encoding="utf-8")
    (tmp_path / "result.HJKMNP345678.json").write_text("{}", encoding="utf-8")

    with pytest.raises(AmbiguousCaseFilesError):
        result_json_path(tmp_path)


def test_find_helpers_return_none_when_missing(tmp_path):
    assert find_case_json(tmp_path) is None
    assert find_result_json(tmp_path) is None
    assert find_lineage_json(tmp_path) is None


def test_find_case_json_returns_existing(tmp_path):
    (tmp_path / "case.json").write_text("{}")
    assert find_case_json(tmp_path) == tmp_path / "case.json"


def test_find_case_json_finds_uid_tagged(tmp_path):
    target = tmp_path / "case.ABCDEF234567.json"
    target.write_text("{}")
    assert find_case_json(tmp_path) == target


def test_is_legacy_case_dir_true_for_bare_case_json(tmp_path):
    (tmp_path / "case.json").write_text("{}")
    assert is_legacy_case_dir(tmp_path) is True


def test_is_legacy_case_dir_false_when_uid_tagged_present(tmp_path):
    (tmp_path / "case.json").write_text("{}")
    (tmp_path / "case.ABCDEF234567.json").write_text("{}")
    assert is_legacy_case_dir(tmp_path) is False


def test_is_legacy_case_dir_false_for_uid_only(tmp_path):
    (tmp_path / "case.ABCDEF234567.json").write_text("{}")
    assert is_legacy_case_dir(tmp_path) is False


def test_is_legacy_case_dir_false_for_empty_dir(tmp_path):
    assert is_legacy_case_dir(tmp_path) is False


def test_legacy_read_does_not_synthesise_uid(tmp_path):
    """Reading a legacy case dir must not mint or write a UID-tagged
    sidecar — that would forge identity for a case the runner never
    tagged. The bare ``case.json`` content is left untouched."""
    legacy = tmp_path / "case.json"
    payload = '{"name": "legacy", "schema_version": 1}'
    legacy.write_text(payload, encoding="utf-8")

    # Read through every helper.
    assert find_case_json(tmp_path) == legacy
    assert case_json_path(tmp_path) == legacy
    assert is_legacy_case_dir(tmp_path) is True

    # No siblings created, content unchanged.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["case.json"]
    assert legacy.read_text(encoding="utf-8") == payload
