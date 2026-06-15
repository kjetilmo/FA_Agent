"""Locate OLGA executables and verify the license environment."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_OLGA_ROOT = Path(r"C:\Program Files\Schlumberger\Olga 2025.1.2")
LICENSE_ENV_VAR = "SLBSLS_LICENSE_FILE"


class ToolchainError(RuntimeError):
    """Raised when an OLGA executable or license setting cannot be found."""


@dataclass(frozen=True)
class Toolchain:
    """Resolved paths to the OLGA executables we use."""

    root: Path
    opi_exe: Path
    intsim_exe: Path
    license_servers: str

    @classmethod
    def discover(cls, root: str | Path | None = None) -> Toolchain:
        """Locate OLGA on disk and read the license env var.

        Pass an explicit ``root`` (e.g. for a non-default OLGA version) to
        override the autodetected install location.
        """
        if root is None:
            env_root = os.environ.get("OLGA_HOME")
            root = Path(env_root) if env_root else DEFAULT_OLGA_ROOT
        root = Path(root)
        if not root.is_dir():
            raise ToolchainError(f"OLGA root not found: {root}")

        opi = root / "opi.exe"
        if not opi.is_file():
            raise ToolchainError(f"opi.exe not found under {root}")

        intsim_candidates = sorted(root.glob("OlgaExecutables/OlgaIntSim-*.exe"))
        if not intsim_candidates:
            raise ToolchainError(f"OlgaIntSim executable not found under {root}")
        intsim = intsim_candidates[-1]

        license_servers = os.environ.get(LICENSE_ENV_VAR, "")
        if not license_servers:
            raise ToolchainError(
                f"Environment variable {LICENSE_ENV_VAR} is not set; OLGA cannot find a license."
            )

        return cls(root=root, opi_exe=opi, intsim_exe=intsim, license_servers=license_servers)

    @classmethod
    def try_discover(cls, root: str | Path | None = None) -> Toolchain | None:
        """Like :meth:`discover` but returns ``None`` instead of raising."""
        try:
            return cls.discover(root)
        except ToolchainError:
            return None
