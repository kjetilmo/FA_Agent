"""Tests for ``fabot.workspace.uid``."""

from __future__ import annotations

import pytest

from fabot.workspace.uid import UID_LENGTH, is_valid_uid, mint_case_uid


def test_uid_has_expected_length_and_alphabet() -> None:
    uid = mint_case_uid()
    assert len(uid) == UID_LENGTH
    assert is_valid_uid(uid)
    # No ambiguous Crockford-excluded characters.
    for ch in ("I", "L", "O", "U"):
        assert ch not in uid


def test_uids_are_unique_over_many_mints() -> None:
    uids = {mint_case_uid() for _ in range(10_000)}
    assert len(uids) == 10_000


def test_timestamp_prefix_is_sortable_within_session() -> None:
    # When called with monotonically increasing now_ms, the
    # timestamp prefix (first 6 chars) must be lexicographically
    # non-decreasing.
    base_ms = 1_715_000_000_000
    prefixes = [mint_case_uid(now_ms=base_ms + i)[:6] for i in range(0, 5_000, 50)]
    assert prefixes == sorted(prefixes)


def test_explicit_timestamp_is_deterministic_for_the_prefix() -> None:
    uid_a = mint_case_uid(now_ms=1_715_000_000_000)
    uid_b = mint_case_uid(now_ms=1_715_000_000_000)
    # Same ms → same timestamp prefix; random suffix may differ.
    assert uid_a[:6] == uid_b[:6]
    assert is_valid_uid(uid_a) and is_valid_uid(uid_b)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "SHORT",
        "TOOOOLONGUID",
        "ABCDEFGHJKLM",  # contains 'L'
        "ABCDEFGHJK!",  # contains punctuation
        "abcdefghjkmn",  # lowercase rejected
    ],
)
def test_is_valid_uid_rejects_garbage(bad: str) -> None:
    assert not is_valid_uid(bad)
