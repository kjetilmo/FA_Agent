"""Quick end-to-end verification: emit a multi-branch genkey, run opi /c."""
from pathlib import Path
import shutil, subprocess, sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fabot.domain import (
    Branch, Connection, EndpointRef, Fluid, MultiBranchNetwork, Node,
    PipeSegment, ResolvedSourceLocation, SourceKind, SourceState,
)
from fabot.olga.genkey_emitter import (
    MultiBranchRenderOptions,
    render_multibranch_genkey,
)


def _pipe(name: str, length_m: float = 1000.0) -> PipeSegment:
    return PipeSegment(
        name=name, length_m=length_m, inner_diameter_m=0.2,
        wall_thickness_m=0.012, roughness_m=4.5e-5, inclination_deg=0.0,
        u_value_W_m2K=5.0, ambient_temperature_C=4.0,
    )


def _loc(b: str, p: int = 1, s: int = 1) -> ResolvedSourceLocation:
    return ResolvedSourceLocation(branch_name=b, pipe_index=p, section=s)


def manifold_two_well() -> MultiBranchNetwork:
    return MultiBranchNetwork(
        name="ManifoldTwoWell",
        branches=(
            Branch(name="A", pipes=(_pipe("a1", 2000.0),)),
            Branch(name="B", pipes=(_pipe("b1", 1500.0),)),
            Branch(name="trunk", pipes=(_pipe("t1", 5000.0),)),
        ),
        nodes=(
            Node(name="ai", kind="closed"),
            Node(name="bi", kind="closed"),
            Node(name="manifold", kind="junction"),
            Node(name="host", kind="pressure", pressure_pa=8e6,
                 temperature_C=25.0, gas_mass_fraction=1.0),
        ),
        connections=(
            Connection(node="ai", endpoints=(EndpointRef(branch="A", terminal="inlet"),)),
            Connection(node="bi", endpoints=(EndpointRef(branch="B", terminal="inlet"),)),
            Connection(node="manifold", endpoints=(
                EndpointRef(branch="A", terminal="outlet"),
                EndpointRef(branch="B", terminal="outlet"),
                EndpointRef(branch="trunk", terminal="inlet"),
            )),
            Connection(node="host", endpoints=(
                EndpointRef(branch="trunk", terminal="outlet"),)),
        ),
        sources=(
            SourceState(name="wA", kind=SourceKind.MASSFLOW, location=_loc("A"),
                        mass_flow_kg_s=8.0, temperature_C=70.0, gas_mass_fraction=0.4),
            SourceState(name="wB", kind=SourceKind.MASSFLOW, location=_loc("B"),
                        mass_flow_kg_s=6.0, temperature_C=65.0, gas_mass_fraction=0.5),
        ),
    )


def main() -> int:
    workdir = Path(__file__).resolve().parents[1] / "runs" / "spike-emit-verify"
    workdir.mkdir(parents=True, exist_ok=True)
    # Use a real PVT table.
    src_pvt = Path("examples/BasicCase/3phase.tab")
    fluid = Fluid(label="Fluid1", pvt_table_path=workdir / src_pvt.name)
    shutil.copy(src_pvt, fluid.pvt_table_path)

    text = render_multibranch_genkey(
        manifold_two_well(), fluid,
        options=MultiBranchRenderOptions(case_name="VerifyManifold"),
    )
    genkey = workdir / "VerifyManifold.genkey"
    genkey.write_text(text, encoding="utf-8")
    print(f"Wrote {genkey}")
    print(f"  bytes: {genkey.stat().st_size}")

    opi = r"C:\Program Files\Schlumberger\Olga 2025.1.2\opi.exe"
    print("Running opi (full steady run)...")
    cp = subprocess.run(
        [opi, "/t", "4", "/p", "Normal", str(genkey)],
        cwd=str(workdir), capture_output=True, text=True,
    )
    print(f"Return code: {cp.returncode}")
    summary = workdir / "BatchExecutionSummary.txt"
    if summary.is_file():
        print("--- BatchExecutionSummary.txt (last 20 lines) ---")
        for line in summary.read_text().splitlines()[-20:]:
            print(line)
    return cp.returncode


if __name__ == "__main__":
    sys.exit(main())
