"""Deprecated tombstone — replaced by the library ``fabot run-wave`` entry.

The legacy per-study copy-paste pattern (one ``run_wave.py`` per
wave dir, hand-edited ``CASES`` list, shelling out to
``fabot run-case`` N times) has been removed in favour of a single
library call. New workflow:

1. Build a ``WaveSpec`` JSON file once::

       {
         "name": "<wave-label>",
         "cases": [
           {"name": "<case-1>", "case": { ...full CaseSpec... }},
           {"name": "<case-2>", "case": { ... }}
         ]
       }

2. Launch the wave with ``mode=async``::

       fabot run-wave runs/<project>/<scope>/<wave>/wave.json \\
           --workdir runs/<project>/<scope>/<wave> \\
           --workers 1

The CLI writes ``wave.manifest.json`` (with ``project`` / ``scope``
populated when the workdir sits in the canonical layout), per-case
``case.json`` + ``result.json`` + ``lineage.json``, and a top-level
``wave_result.json`` summary.

Poll progress with ``fabot wave-status`` / ``fabot wave-wait`` —
never re-launch ``run-wave`` to "check" an in-flight wave.
"""

from __future__ import annotations

import sys


def main() -> int:
    print(__doc__, file=sys.stderr)
    print(
        "\nERROR: scripts/run_wave_template.py is no longer a runnable "
        "template. Use `fabot run-wave` instead — see the docstring above.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
