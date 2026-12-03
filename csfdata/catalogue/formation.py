"""Store canonical stellar formation times for one catalogue simulation."""

from __future__ import annotations

import math
from pathlib import Path

import h5py


FORMATION_TIMES_FILENAME = "formation_times.h5"


def write_formation_times(
    simulation_root: Path | str,
    formation_times: dict[int, float],
) -> Path:
    """Atomically write one simulation's canonical stellar formation times.

    Args:
        simulation_root: Catalogue simulation directory containing ``raw/``.
        formation_times: Native particle keys mapped to formation times in Myr.

    Returns:
        Written ``formation_times.h5`` path.

    Raises:
        FileNotFoundError: If ``simulation_root`` is not a directory.
        ValueError: If the mapping is empty or contains invalid keys or times.
        OSError: If the HDF5 file cannot be written or promoted atomically.
    """
    root = Path(simulation_root)
    if not root.is_dir():
        raise FileNotFoundError(f"Simulation directory does not exist: {root}")
    if not formation_times:
        raise ValueError("Stellar formation-time mapping cannot be empty.")

    # Sort by particle key so independently regenerated files have stable rows.
    records: list[tuple[int, float]] = []
    for particle_key, formation_time in formation_times.items():
        if isinstance(particle_key, bool) or not isinstance(particle_key, int):
            raise ValueError("Stellar formation-time keys must be integers.")
        if isinstance(formation_time, bool) or not isinstance(formation_time, (int, float)):
            raise ValueError("Stellar formation times must be numeric Myr values.")
        value = float(formation_time)
        if not math.isfinite(value):
            raise ValueError("Stellar formation times must be finite Myr values.")
        records.append((particle_key, value))
    records.sort()

    output_path = root / FORMATION_TIMES_FILENAME
    staging_path = root / f".{FORMATION_TIMES_FILENAME}.tmp"
    try:
        with h5py.File(staging_path, "w") as output:
            output.attrs["schema_version"] = 1
            output.create_dataset(
                "particle_key",
                data=[particle_key for particle_key, _ in records],
                dtype="i8",
            )
            times = output.create_dataset(
                "formation_time",
                data=[formation_time for _, formation_time in records],
                dtype="f8",
            )
            times.attrs["unit"] = "Myr"
        staging_path.replace(output_path)
    finally:
        if staging_path.exists():
            staging_path.unlink()
    return output_path


def read_formation_times(simulation_root: Path | str) -> dict[int, float]:
    """Read and validate one simulation's canonical formation-time file.

    Args:
        simulation_root: Catalogue simulation directory containing the file.

    Returns:
        Particle keys mapped to formation times in canonical Myr.

    Raises:
        FileNotFoundError: If ``formation_times.h5`` does not exist.
        ValueError: If the file has an unsupported or inconsistent schema.
        OSError: If HDF5 cannot read the file.
    """
    path = Path(simulation_root) / FORMATION_TIMES_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"Stellar formation-time file is missing: {path}")

    with h5py.File(path, "r") as source:
        if source.attrs.get("schema_version") != 1:
            raise ValueError(f"Unsupported stellar formation-time schema: {path}")
        if "particle_key" not in source or "formation_time" not in source:
            raise ValueError(f"Stellar formation-time datasets are missing: {path}")
        if source["formation_time"].attrs.get("unit") != "Myr":
            raise ValueError(f"Stellar formation-time unit must be Myr: {path}")
        particle_keys = [int(value) for value in source["particle_key"][:]]
        formation_times = [float(value) for value in source["formation_time"][:]]

    if len(particle_keys) != len(formation_times) or not particle_keys:
        raise ValueError(f"Stellar formation-time datasets are inconsistent: {path}")
    if len(set(particle_keys)) != len(particle_keys):
        raise ValueError(f"Stellar formation-time keys are not unique: {path}")
    if not all(math.isfinite(value) for value in formation_times):
        raise ValueError(f"Stellar formation times must be finite: {path}")
    return dict(zip(particle_keys, formation_times, strict=True))
