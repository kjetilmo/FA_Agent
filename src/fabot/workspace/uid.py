"""Case UID generation.

Every OLGA case minted by FA Bot v2 gets a short, time-sortable UID
that is embedded both inside ``case.json`` / ``result.json`` /
``lineage.json`` and in those files' names (``case.<uid>.json`` etc.).

The UID is the stable cross-reference used by the lineage DAG —
parent / restart pointers carry the parent case's UID, not its
on-disk path, so case directories can be renamed or moved without
breaking the lineage graph.

Format
------
12 characters, `Crockford base32 alphabet
<https://www.crockford.com/base32.html>`_::

    TTTTTTRRRRRR
    └─6─┘└──6──┘
      │     └── 30 random bits (~1 billion distinct UIDs / millisecond)
      └──── 30-bit timestamp suffix at ms resolution

The timestamp uses milliseconds since the Unix epoch, truncated to the
low 30 bits. This wraps roughly every 12.4 days, so the UID is
*locally* sortable (within a session, within a wave) but not globally
sortable — that's fine, we sort by ``mtime`` for chronological
listings and use the UID purely as an identity.

The Crockford alphabet excludes ``I``, ``L``, ``O``, ``U`` so the UID
is easy to read aloud and copy from logs.
"""

from __future__ import annotations

import os
import re
import time

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32
_TIMESTAMP_CHARS = 6
_RANDOM_CHARS = 6
UID_LENGTH = _TIMESTAMP_CHARS + _RANDOM_CHARS

UID_RE = re.compile(rf"^[{_ALPHABET}]{{{UID_LENGTH}}}$")


def _encode(value: int, n_chars: int) -> str:
    """Encode ``value`` as ``n_chars`` base32 characters (big-endian)."""
    out = []
    for _ in range(n_chars):
        out.append(_ALPHABET[value & 0x1F])
        value >>= 5
    return "".join(reversed(out))


def mint_case_uid(*, now_ms: int | None = None) -> str:
    """Mint a fresh case UID.

    Parameters
    ----------
    now_ms:
        Optional override for the timestamp (milliseconds since
        Unix epoch). Used by tests for determinism; production
        callers leave it ``None``.
    """
    ts_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    ts_part = _encode(ts_ms & ((1 << (_TIMESTAMP_CHARS * 5)) - 1), _TIMESTAMP_CHARS)
    # 30 random bits = 4 bytes, mask off the top 2 bits.
    rand_bits = int.from_bytes(os.urandom(4), "big") & ((1 << (_RANDOM_CHARS * 5)) - 1)
    rand_part = _encode(rand_bits, _RANDOM_CHARS)
    return ts_part + rand_part


def is_valid_uid(value: str) -> bool:
    """``True`` if ``value`` has the shape of a minted case UID."""
    return bool(UID_RE.fullmatch(value))


__all__ = ["UID_LENGTH", "UID_RE", "is_valid_uid", "mint_case_uid"]
