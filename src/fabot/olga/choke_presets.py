"""CV-vs-opening characteristics for production chokes.

These presets are used by :class:`fabot.olga.case_runner.ChokeSpec` as
default ``cv_curve`` factories. Each preset returns a normalised
(opening, CV/CV_max) table that ``ChokeSpec`` rescales by ``cv_max``
at emit time, so the same curve shape can drive any choke size.

The default is a plug-and-cage equal-percentage characteristic
matching a typical Cameron CV-200 production choke (flow opens slowly
near closed, ramps up quickly near full open).

Unit note: OLGA's ``TABLE ... YVARIABLE=CV`` expects the CV value in
its default flow-coefficient unit (USGPM at 1 psi drop for water-
equivalent service). ``ChokeSpec.cv_max`` is consumed verbatim into
that field.
"""

from __future__ import annotations


# Normalised plug-and-cage characteristic, 11 points 0..1.
# Values picked to match a typical Cameron-style equal-percentage trim:
# slow opening at low travel, accelerating to full CV at full open.
_PLUG_AND_CAGE_NORMALISED: tuple[tuple[float, float], ...] = (
    (0.0, 0.00),
    (0.1, 0.02),
    (0.2, 0.05),
    (0.3, 0.10),
    (0.4, 0.18),
    (0.5, 0.28),
    (0.6, 0.42),
    (0.7, 0.58),
    (0.8, 0.75),
    (0.9, 0.90),
    (1.0, 1.00),
)


def default_plug_and_cage() -> tuple[tuple[float, float], ...]:
    """11-point normalised plug-and-cage CV characteristic.

    Returns ``((opening, cv_norm), ...)`` with ``opening`` in
    ``[0, 1]`` and ``cv_norm = CV(opening) / CV_max`` also in
    ``[0, 1]``. The first row is ``(0, 0)``, the last is ``(1, 1)``.
    """

    return _PLUG_AND_CAGE_NORMALISED


def linear_characteristic() -> tuple[tuple[float, float], ...]:
    """Linear CV-vs-opening characteristic (CV proportional to travel).

    Returns the trivial 2-point table ``((0, 0), (1, 1))``. Useful as
    a baseline / sanity-check curve.
    """

    return ((0.0, 0.0), (1.0, 1.0))
