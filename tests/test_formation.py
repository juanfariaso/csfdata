"""Tests for canonical per-simulation stellar formation times."""

from pathlib import Path

import h5py
import pytest

from csfdata.catalogue.formation import (
    FORMATION_TIMES_FILENAME,
    read_formation_times,
    write_formation_times,
)


def test_formation_times_round_trip_in_particle_key_order(tmp_path: Path) -> None:
    """Canonical files preserve exact mappings in deterministic key order."""
    simulation_root = tmp_path / "0001"
    simulation_root.mkdir()

    path = write_formation_times(simulation_root, {102: 1.25, 101: 0.5})

    assert path == simulation_root / FORMATION_TIMES_FILENAME
    assert read_formation_times(simulation_root) == {101: 0.5, 102: 1.25}
    with h5py.File(path, "r") as source:
        assert source.attrs["schema_version"] == 1
        assert source["particle_key"][:].tolist() == [101, 102]
        assert source["formation_time"].attrs["unit"] == "Myr"


def test_formation_times_reject_nonfinite_values(tmp_path: Path) -> None:
    """A canonical inventory cannot silently preserve unusable times."""
    simulation_root = tmp_path / "0001"
    simulation_root.mkdir()

    with pytest.raises(ValueError, match="finite"):
        write_formation_times(simulation_root, {101: float("nan")})
