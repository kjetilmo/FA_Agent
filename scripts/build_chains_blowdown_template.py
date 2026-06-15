"""Template — Playbook H blowdown-trigger bracket builder.

Copy into a scope dir (e.g. ``runs/<project>/blowdown/``), fill in the
constants block, and run::

    & 'C:\\ProgramData\\Anaconda3\\python.exe' build_chains.py

For each (ID, trigger-fraction) pair this writes a 4-case chain:

  0. ``00-seed-<id>``     — steady seed (clone of an upstream sizing
                            case; refines the cold-spot pipe to the
                            section length declared by ``COLD_SECTION_M``
                            so the breach contour resolves cleanly).
  1. ``01-relax-<id>``    — 30 min constant-boundary relaxation
                            (Playbook G prelude).
  2. ``02-cool-<id>-t...`` — shut-in cooldown to the chosen trigger
                            time. Outlet PRESSURE node held at line P.
    3. ``03-blow-<id>-t...`` — restart from cooldown's ``.rsw``; a LEAK
                                                        orifice opens to flare back-pressure.

Idiom note: ``LeakSpec`` is the preferred blowdown model when flare
back-pressure, orifice diameter, or stroke time matters. It leaves the
host PRESSURE node at the isolated line pressure and withdraws inventory
through a section-bounded LEAK to flare. A staged ``NodeSpec.pressure_pa``
drop remains a screening fallback when no flare-rate / orifice geometry is
being studied.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

# ---------------------------------------------------------------------------
# constants — edit per study
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent

# Where the upstream design seed cases live. Each candidate ID has its own
# subdir holding ``case.json`` (e.g. a Playbook F wave's design-rate cases).
SEED_SCOPE = ROOT.parents[0] / "sizing" / "wave-3"

# Map<ID> -> seed dir name relative to SEED_SCOPE.
SEED_DIRS = {
    0.13: "id-0.13-design",
    0.14: "id-0.14-design",
}

# t_breach values from the upstream cooldown's HydrateMarginResult.
T_BREACH_S = {
    0.13: 21075.0,
    0.14: 21551.0,
}

TRIGGER_FRACTIONS = (0.5, 0.7, 0.9)
LINE_PRESSURE_PA = 8.0e6        # outlet held here during cooldown
FLARE_PRESSURE_PA = 5.0e5       # 5 bara flare backpressure
POST_BLOWDOWN_S = 7200.0        # 2 h re-equilibration after blowdown
COLD_SECTION_M = 25.0           # refinement on the cold-spot pipe
COLD_SPOT_LOCATION = "BRANCH-trunk:PIPE-2:1"

HYDRATE_CURVE = {
    "name": "default-no-MEG",
    "points": [
        [5.0, 12.0],
        [10.0, 22.0],
        [15.0, 38.0],
        [20.0, 70.0],
        [25.0, 130.0],
    ],
    "source": "heuristics-pack-default",
}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _round_to_60(t: float) -> float:
    return round(t / 60.0) * 60.0


def _trunk_outlet_kpis() -> list[dict]:
    return [
        {"name": "t_out_below_25C", "variable": "TM",
         "location": COLD_SPOT_LOCATION,
         "threshold": 25.0, "direction": "below"},
        {"name": "t_out_below_20C", "variable": "TM",
         "location": COLD_SPOT_LOCATION,
         "threshold": 20.0, "direction": "below"},
        {"name": "p_out_below_10bara", "variable": "PT",
         "location": COLD_SPOT_LOCATION,
         "threshold": 1.0e6, "direction": "below"},
    ]


# ---------------------------------------------------------------------------
# case factories
# ---------------------------------------------------------------------------
def make_seed(inner_d: float) -> dict:
    src = SEED_SCOPE / SEED_DIRS[inner_d] / "case.json"
    case = json.loads(src.read_text())
    case["name"] = f"00-seed-id-{inner_d:.2f}"
    # Refine the cold-spot pipe(s). Adjust branch index / inclination
    # filter to suit your topology.
    for pipe in case["network"]["branches"][2]["pipes"]:
        if pipe["inclination_deg"] == 0.0:
            pipe["section_length_m"] = COLD_SECTION_M
    case["trends"].extend([
        {"name": "hol_out_t", "variable": "HOL", "location": COLD_SPOT_LOCATION},
        {"name": "t_out_t", "variable": "TM", "location": COLD_SPOT_LOCATION},
        {"name": "p_out_t", "variable": "PT", "location": COLD_SPOT_LOCATION},
    ])
    case["hydrate_curve"] = HYDRATE_CURVE
    for node in case["network"]["nodes"]:
        if node.get("kind") == "pressure":
            node["pressure_pa"] = LINE_PRESSURE_PA
    return case


def make_relax(inner_d: float, seed: dict) -> dict:
    case = copy.deepcopy(seed)
    case["name"] = f"01-relax-id-{inner_d:.2f}"
    case["end_time_s"] = 1800.0
    case["transient"] = {
        "schedule": [{"time_s": 0.0}],
        "kpis": [],
        "profile_snapshots_s": [0.0, 900.0, 1800.0],
    }
    case["numerics"] = {"dt_start_s": 1.0, "max_dt_s": 5.0, "min_dt_s": 0.001}
    return case


def make_cooldown(inner_d: float, seed: dict, t_trigger_s: float) -> dict:
    case = copy.deepcopy(seed)
    case["name"] = f"02-cool-id-{inner_d:.2f}-t{int(t_trigger_s):05d}"
    case["end_time_s"] = t_trigger_s
    case["transient"] = {
        "schedule": [
            {"time_s": 0.0},
            {"time_s": 60.0, "inlet_mass_flow_kg_s": 0.0},
        ],
        "kpis": _trunk_outlet_kpis(),
        "profile_snapshots_s": sorted({
            0.0, 60.0, 300.0, 1800.0,
            min(3600.0, t_trigger_s),
            min(7200.0, t_trigger_s),
            t_trigger_s,
        }),
    }
    case["numerics"] = {"dt_start_s": 0.1, "max_dt_s": 30.0, "min_dt_s": 0.001}
    return case


def make_blowdown(inner_d: float, seed: dict, t_trigger_s: float) -> dict:
    case = copy.deepcopy(seed)
    case["name"] = f"03-blow-id-{inner_d:.2f}-t{int(t_trigger_s):05d}"
    case["end_time_s"] = POST_BLOWDOWN_S
    # Preferred idiom: keep the host pressure node at the isolated line
    # pressure and depressurise through a LEAK orifice to flare.
    for node in case["network"]["nodes"]:
        if node.get("kind") == "pressure":
            node["pressure_pa"] = LINE_PRESSURE_PA
    case["leaks"] = [{
        "label": "BD-01",
        "location": "outlet",
        "diameter_m": 0.060,
        "backpressure_pa": FLARE_PRESSURE_PA,
        "stroke_time_s": 30.0,
        "schedule": [
            {"time_s": 0.0, "opening": 0.0},
            {"time_s": 30.0, "opening": 1.0},
        ],
    }]
    case["transient"] = {
        "schedule": [{"time_s": 0.0, "inlet_mass_flow_kg_s": 0.0}],
        "kpis": _trunk_outlet_kpis(),
        "profile_snapshots_s": [0.0, 30.0, 120.0, 300.0,
                                900.0, 1800.0, 3600.0, POST_BLOWDOWN_S],
    }
    case["numerics"] = {"dt_start_s": 0.05, "max_dt_s": 5.0, "min_dt_s": 0.0001}
    return case


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main() -> None:
    n = 0
    for inner_d in T_BREACH_S:
        seed = make_seed(inner_d)
        relax = make_relax(inner_d, seed)
        for frac in TRIGGER_FRACTIONS:
            t_trigger = _round_to_60(frac * T_BREACH_S[inner_d])
            chain_dir = ROOT / f"chain-id-{inner_d:.2f}-t{int(t_trigger):05d}"
            chain_dir.mkdir(exist_ok=True)
            cool = make_cooldown(inner_d, seed, t_trigger)
            blow = make_blowdown(inner_d, seed, t_trigger)
            chain = {"name": chain_dir.name, "cases": [seed, relax, cool, blow]}
            (chain_dir / "chain.json").write_text(json.dumps(chain, indent=2))
            print(f"  wrote {chain_dir / 'chain.json'}  "
                  f"(trigger {t_trigger/3600:.2f} h, frac {frac})")
            n += 1
    print(f"\nDone. {n} chains ready ({n*4} cases total).")


if __name__ == "__main__":
    main()
