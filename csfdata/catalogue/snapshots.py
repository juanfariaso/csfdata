"""Maintain snapshot and stellar-formation inventories for collections.

One ``snapshot-times.sqlite`` file belongs to each collection. It records the
time, size, and relative path of every usable primary snapshot, allowing full
and lite catalogues to select snapshots without reopening raw output files.
The same refresh writes adapter-provided ``formation_times.h5`` files beside
individual simulation metadata when that capability is available.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import math
from pathlib import Path
import socket
import sqlite3
import subprocess

import yaml

from csfdata.adapters.base import SimulationAdapter
from csfdata.adapters.dcaf import DcafAdapter
from csfdata.catalogue.collection import read_collection_configuration
from csfdata.catalogue.configuration import read_simulation_configuration
from csfdata.catalogue.formation import write_formation_times
from csfdata.catalogue.lite import file_sha256, is_lite_catalogue, read_lite_source
from csfdata.catalogue.registry import find_simulations


@dataclass(frozen=True)
class SnapshotTime:
    """One usable primary snapshot recorded in a collection inventory.

    Args:
        path: Path relative to the simulation root, normally below ``raw/``.
        time: Exact stored model time in canonical Myr.
        size_bytes: Source snapshot size in bytes at inventory-refresh time.
    """

    path: Path
    time: float
    size_bytes: int


@dataclass(frozen=True)
class SnapshotTimeInventory:
    """The durable snapshot-time mapping for one collection.

    Args:
        collection_id: Stable ID of the represented collection.
        collection_sha256: Digest of the matching ``collection.yaml``.
        snapshots: Usable snapshots grouped by simulation ID.
        issues: Snapshot-reading failures grouped by simulation ID.
    """

    collection_id: str
    collection_sha256: str
    snapshots: dict[str, tuple[SnapshotTime, ...]]
    issues: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class SnapshotTimeRefreshReport:
    """Summary of one collection snapshot-inventory refresh.

    Args:
        inventory_path: Written ``snapshot-times.sqlite`` path.
        simulation_count: Number of indexed simulations inspected.
        snapshot_count: Number of usable snapshots recorded.
        formation_record_count: Number of stellar formation records written.
        issues: Failures grouped by simulation ID.
    """

    inventory_path: Path
    simulation_count: int
    snapshot_count: int
    issues: dict[str, tuple[str, ...]]
    formation_record_count: int = 0


@dataclass(frozen=True)
class SnapshotSelection:
    """Snapshot-selection result for one catalogue simulation.

    Args:
        simulation_id: Stable ID of the selected simulation.
        target_time: Requested physical time after optional normalization.
        snapshot_time: Stored snapshot time, or ``None`` when unmatched.
        tolerance: Adaptive allowed time difference, or ``None`` when it
            cannot be determined.
        source_paths: Required paths relative to the source catalogue root.
        source_size_bytes: Total expected source-file size from the inventory.
        issue: Reason that no snapshot was selected, or ``None`` on success.
    """

    simulation_id: str
    target_time: float
    snapshot_time: float | None
    tolerance: float | None
    source_paths: tuple[Path, ...]
    source_size_bytes: int
    issue: str | None


@dataclass(frozen=True)
class SnapshotListReport:
    """Selection results and provenance for one collection snapshot request.

    Args:
        source_catalogue: Full catalogue recorded as the raw-data source.
        source_hostname: Host recorded for the source catalogue.
        collection_id: Collection from which simulations were selected.
        collection_sha256: Digest of the source ``collection.yaml``.
        time: Requested physical time, or multiplier when normalized.
        normalization: Optional Myr-valued configuration parameter name.
        filters: Indexed parameter filters used to select simulations.
        selections: One result for every simulation matched by ``filters``.
    """

    source_catalogue: Path
    source_hostname: str
    collection_id: str
    collection_sha256: str
    time: float
    normalization: str | None
    filters: dict[str, str | int | float | bool | tuple[float | None, float | None]]
    selections: tuple[SnapshotSelection, ...]


@dataclass(frozen=True)
class SnapshotClearReport:
    """Summary of snapshot files deleted from one lite catalogue.

    Args:
        lite_catalogue: Lite catalogue from which snapshots were removed.
        deleted_paths: Snapshot files removed by the operation.
        reclaimed_size_bytes: Total byte size of files removed.
    """

    lite_catalogue: Path
    deleted_paths: tuple[Path, ...]
    reclaimed_size_bytes: int


@dataclass(frozen=True)
class SnapshotImportReport:
    """Summary of one manifest-driven snapshot transfer into a lite catalogue.

    Args:
        lite_catalogue: Lite catalogue that received the snapshot files.
        copied_paths: Source-relative paths transferred by ``rsync``.
        skipped_paths: Source-relative paths already present and preserved.
    """

    lite_catalogue: Path
    copied_paths: tuple[Path, ...]
    skipped_paths: tuple[Path, ...]


def refresh_snapshot_times(
    catalogue_root: Path | str,
    collection_id: str,
    progress: Callable[[int, int, str], None] | None = None,
) -> SnapshotTimeRefreshReport:
    """Refresh one collection's snapshot and stellar-formation inventories.

    Args:
        catalogue_root: Indexed full catalogue root containing the raw data.
        collection_id: One collection ID to inspect and refresh.
        progress: Optional callback invoked before each simulation is inspected.
            It receives the one-based simulation number, total count, and ID.

    Returns:
        The written inventory path, counts, and any per-simulation read issues.

    Raises:
        FileNotFoundError: If the collection definition is absent.
        ValueError: If the collection uses an unsupported importer.
        OSError: If inventory data cannot be read or written.

    Notes:
        The inventory is always written, including usable entries from a
        partially unreadable collection. Callers should treat a non-empty
        ``issues`` mapping as an incomplete refresh.
    """
    root = Path(catalogue_root).resolve()
    collection_root = root / "collections" / collection_id
    collection_path = collection_root / "collection.yaml"
    if not collection_path.is_file():
        raise FileNotFoundError(f"Collection configuration is missing: {collection_path}")
    collection = read_collection_configuration(collection_path)
    # Keep selection explicit until another supported adapter justifies a
    # shared registration layer.
    adapter_types: dict[str, type[SimulationAdapter]] = {"dcaf": DcafAdapter}
    if collection.importer not in adapter_types:
        raise ValueError(f"Unsupported catalogue importer: {collection.importer}")
    adapter_type = adapter_types[collection.importer]

    snapshots: dict[str, tuple[SnapshotTime, ...]] = {}
    issues: dict[str, tuple[str, ...]] = {}
    formation_record_count = 0
    simulations = find_simulations(root, collection_id)
    for simulation_number, simulation in enumerate(simulations, start=1):
        if progress is not None:
            progress(simulation_number, len(simulations), simulation.simulation_id)
        adapter = adapter_type(simulation.path / "raw")
        simulation_issues: list[str] = []

        # Snapshot inventory and formation inventory are independent: preserve
        # whichever source can be read when the other is incomplete.
        try:
            times = adapter.snapshot_times()
            records = tuple(
                SnapshotTime(
                    Path("raw") / relative_path,
                    time,
                    (adapter.run_root / relative_path).stat().st_size,
                )
                for relative_path, time in times.items()
            )
        except (OSError, ValueError) as error:
            simulation_issues.append(f"Snapshot times: {error}")
        else:
            snapshots[simulation.simulation_id] = records

        try:
            formation_times = adapter.stellar_formation_times()
            write_formation_times(simulation.path, formation_times)
        except NotImplementedError:
            # Formation times are an optional adapter capability.
            pass
        except (OSError, ValueError) as error:
            simulation_issues.append(f"Formation times: {error}")
        else:
            formation_record_count += len(formation_times)

        if simulation_issues:
            issues[simulation.simulation_id] = tuple(simulation_issues)

    inventory = SnapshotTimeInventory(
        collection_id,
        file_sha256(collection_path),
        snapshots,
        issues,
    )
    inventory_path = collection_root / "snapshot-times.sqlite"
    with sqlite3.connect(inventory_path) as connection:
        # The inventory is a collection-local database so lite copies can
        # transfer exactly one collection without copying the global registry.
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                schema_version INTEGER NOT NULL,
                collection_id TEXT NOT NULL,
                collection_sha256 TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS snapshots (
                simulation_id TEXT NOT NULL,
                relative_path TEXT NOT NULL,
                time REAL NOT NULL,
                size_bytes INTEGER NOT NULL,
                PRIMARY KEY (simulation_id, relative_path)
            );
            CREATE INDEX IF NOT EXISTS snapshot_time_lookup
                ON snapshots (simulation_id, time);
            CREATE TABLE IF NOT EXISTS issues (
                simulation_id TEXT NOT NULL,
                message TEXT NOT NULL,
                PRIMARY KEY (simulation_id, message)
            );
            """
        )
        # Replacing all rows in one transaction removes stale snapshots while
        # preserving the prior complete inventory if this refresh is interrupted.
        connection.execute("DELETE FROM inventory")
        connection.execute("DELETE FROM snapshots")
        connection.execute("DELETE FROM issues")
        connection.execute(
            "INSERT INTO inventory (schema_version, collection_id, collection_sha256) "
            "VALUES (?, ?, ?)",
            (1, inventory.collection_id, inventory.collection_sha256),
        )
        connection.executemany(
            "INSERT INTO snapshots (simulation_id, relative_path, time, size_bytes) "
            "VALUES (?, ?, ?, ?)",
            [
                (simulation_id, str(record.path), record.time, record.size_bytes)
                for simulation_id, records in inventory.snapshots.items()
                for record in records
            ],
        )
        connection.executemany(
            "INSERT INTO issues (simulation_id, message) VALUES (?, ?)",
            [
                (simulation_id, message)
                for simulation_id, messages in inventory.issues.items()
                for message in messages
            ],
        )
    return SnapshotTimeRefreshReport(
        inventory_path,
        len(simulations),
        sum(len(records) for records in snapshots.values()),
        issues,
        formation_record_count,
    )


def read_snapshot_times(
    catalogue_root: Path | str,
    collection_id: str,
    simulation_ids: Sequence[str] | None = None,
) -> SnapshotTimeInventory:
    """Read and validate one collection's SQLite snapshot inventory.

    Args:
        catalogue_root: Full or lite catalogue root containing the collection.
        collection_id: Expected collection ID.
        simulation_ids: Optional simulation IDs to read. When omitted, read
            every recorded simulation in the collection.

    Returns:
        Parsed snapshot paths, times, sizes, and refresh issues.

    Raises:
        FileNotFoundError: If the inventory or collection definition is absent.
        ValueError: If the inventory schema, identity, or contents are invalid.
    """
    root = Path(catalogue_root).resolve()
    collection_root = root / "collections" / collection_id
    collection_path = collection_root / "collection.yaml"
    inventory_path = collection_root / "snapshot-times.sqlite"
    if not collection_path.is_file():
        raise FileNotFoundError(f"Collection configuration is missing: {collection_path}")
    if not inventory_path.is_file():
        raise FileNotFoundError(
            f"Snapshot inventory is missing: {inventory_path}. Run refresh-snapshot-times first."
        )
    if simulation_ids is not None and not all(isinstance(value, str) for value in simulation_ids):
        raise ValueError("simulation_ids must be a sequence of simulation ID strings.")

    with sqlite3.connect(inventory_path) as connection:
        # Validate both the collection identity and schema before trusting
        # paths that may later be sent to rsync or opened by analysis code.
        inventory_table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'inventory'"
        ).fetchone()
        if inventory_table is None:
            raise ValueError("Snapshot inventory has an unsupported schema; refresh it first.")
        metadata = connection.execute(
            "SELECT schema_version, collection_id, collection_sha256 FROM inventory"
        ).fetchone()
        if metadata is None or metadata[0] != 1 or metadata[1] != collection_id:
            raise ValueError("Snapshot inventory has an invalid collection identity.")
        collection_sha256 = metadata[2]
        if collection_sha256 != file_sha256(collection_path):
            raise ValueError("Snapshot inventory does not match collection.yaml; refresh it first.")

        where = ""
        arguments: list[str] = []
        if simulation_ids:
            where = " WHERE simulation_id IN (" + ", ".join("?" for _ in simulation_ids) + ")"
            arguments.extend(simulation_ids)
        rows = connection.execute(
            "SELECT simulation_id, relative_path, time, size_bytes FROM snapshots"
            + where
            + " ORDER BY simulation_id, time, relative_path",
            arguments,
        ).fetchall()
        issue_rows = connection.execute(
            "SELECT simulation_id, message FROM issues"
            + where
            + " ORDER BY simulation_id, message",
            arguments,
        ).fetchall()

    snapshots: dict[str, list[SnapshotTime]] = {}
    for simulation_id, path, time, size_bytes in rows:
        relative_path = Path(path)
        if (
            not relative_path.parts
            or relative_path.parts[0] != "raw"
            or relative_path.is_absolute()
            or ".." in relative_path.parts
            or size_bytes < 0
        ):
            raise ValueError("Snapshot inventory has an invalid snapshot record.")
        snapshots.setdefault(simulation_id, []).append(
            SnapshotTime(relative_path, float(time), int(size_bytes))
        )
    issues: dict[str, list[str]] = {}
    for simulation_id, message in issue_rows:
        issues.setdefault(simulation_id, []).append(message)
    return SnapshotTimeInventory(
        collection_id,
        collection_sha256,
        {simulation_id: tuple(records) for simulation_id, records in snapshots.items()},
        {simulation_id: tuple(messages) for simulation_id, messages in issues.items()},
    )


def list_snapshots(
    catalogue_root: Path | str,
    collection_id: str,
    time: float,
    filters: dict[
        str,
        str | int | float | bool | tuple[float | None, float | None],
    ] | None = None,
    normalization: str | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> SnapshotListReport:
    """Select the closest valid inventory snapshot for every filtered simulation.

    Args:
        catalogue_root: Indexed full or lite catalogue root.
        collection_id: One collection ID to inspect.
        time: Physical target time in Myr, or multiplier when normalized.
        filters: Exact or inclusive-range indexed configuration filters.
        normalization: Optional known canonical configuration parameter in Myr.
        progress: Optional callback invoked before each selected simulation is
            inspected. It receives the one-based count, total count, and
            simulation ID.

    Returns:
        Provenance plus one selected or unmatched result per filtered simulation.

    Raises:
        FileNotFoundError: If the catalogue, registry, or inventory is absent.
        ValueError: If the collection or inventory is incompatible.
    """
    selection_catalogue = Path(catalogue_root).resolve()
    source_catalogue = selection_catalogue
    source_hostname = socket.gethostname()
    if is_lite_catalogue(selection_catalogue):
        source = read_lite_source(selection_catalogue)
        if source.collection_id != collection_id:
            raise ValueError("Lite catalogue does not contain the requested collection.")
        source_catalogue, source_hostname = source.catalogue_root, source.hostname
    inventory = read_snapshot_times(selection_catalogue, collection_id)
    simulations = find_simulations(selection_catalogue, collection_id, filters)
    selections: list[SnapshotSelection] = []
    for simulation_number, simulation in enumerate(simulations, start=1):
        if progress is not None:
            progress(simulation_number, len(simulations), simulation.simulation_id)
        target_time = float(time)
        if normalization is not None:
            parameter = read_simulation_configuration(
                simulation.path / "config.yaml"
            ).parameter(normalization)
            if parameter is None or not parameter.is_known or parameter.unit != "Myr":
                selections.append(
                    SnapshotSelection(
                        simulation.simulation_id,
                        target_time,
                        None,
                        None,
                        (),
                        0,
                        f"Missing known Myr normalization parameter: {normalization}",
                    )
                )
                continue
            target_time *= float(parameter.value)
        if simulation.simulation_id in inventory.issues:
            selections.append(
                SnapshotSelection(
                    simulation.simulation_id,
                    target_time,
                    None,
                    None,
                    (),
                    0,
                    "; ".join(inventory.issues[simulation.simulation_id]),
                )
            )
            continue
        records = tuple(
            sorted(
                inventory.snapshots.get(simulation.simulation_id, ()),
                key=lambda record: record.time,
            )
        )
        if not records:
            selections.append(
                SnapshotSelection(
                    simulation.simulation_id,
                    target_time,
                    None,
                    None,
                    (),
                    0,
                    "No readable snapshots are recorded in the inventory.",
                )
            )
            continue
        selected_index = min(
            range(len(records)),
            key=lambda index: abs(records[index].time - target_time),
        )
        selected = records[selected_index]
        if len(records) == 1:
            tolerance = 0.0
        elif target_time < selected.time and selected_index > 0:
            tolerance = (selected.time - records[selected_index - 1].time) / 2.0
        elif target_time > selected.time and selected_index < len(records) - 1:
            tolerance = (records[selected_index + 1].time - selected.time) / 2.0
        elif selected_index == 0:
            tolerance = (records[1].time - selected.time) / 2.0
        else:
            tolerance = (selected.time - records[selected_index - 1].time) / 2.0
        if abs(selected.time - target_time) > tolerance:
            selections.append(
                SnapshotSelection(
                    simulation.simulation_id,
                    target_time,
                    None,
                    tolerance,
                    (),
                    0,
                    "No snapshot is within the adaptive time tolerance.",
                )
            )
            continue
        source_path = (
            Path("collections")
            / collection_id
            / "simulations"
            / simulation.simulation_id
            / selected.path
        )
        selections.append(
            SnapshotSelection(
                simulation.simulation_id,
                target_time,
                selected.time,
                tolerance,
                (source_path,),
                selected.size_bytes,
                None,
            )
        )
    return SnapshotListReport(
        source_catalogue,
        source_hostname,
        collection_id,
        inventory.collection_sha256,
        float(time),
        normalization,
        dict(filters or {}),
        tuple(selections),
    )


def write_snapshot_manifest(report: SnapshotListReport, path: Path | str) -> Path:
    """Write a portable YAML manifest for one snapshot-selection report.

    Args:
        report: Results returned by ``list_snapshots``.
        path: New YAML path to create.

    Returns:
        Absolute path to the created manifest.

    Raises:
        FileExistsError: If the requested manifest path already exists.
    """
    manifest_path = Path(path).resolve()
    if manifest_path.exists():
        raise FileExistsError(f"Snapshot manifest already exists: {manifest_path}")
    selected: list[dict[str, object]] = []
    unmatched: list[dict[str, object]] = []
    for selection in report.selections:
        if selection.issue is not None:
            unmatched.append(
                {
                    "simulation_id": selection.simulation_id,
                    "target_time": selection.target_time,
                    "tolerance": selection.tolerance,
                    "issue": selection.issue,
                }
            )
            continue
        selected.append(
            {
                "simulation_id": selection.simulation_id,
                "target_time": selection.target_time,
                "snapshot_time": selection.snapshot_time,
                "time_offset": selection.snapshot_time - selection.target_time,
                "tolerance": selection.tolerance,
                "source_paths": [
                    str(source_path) for source_path in selection.source_paths
                ],
            }
        )
    total_selected_size_bytes = sum(selection.source_size_bytes for selection in report.selections)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 2,
                "source": {
                    "catalogue_root": str(report.source_catalogue),
                    "hostname": report.source_hostname,
                    "collection_id": report.collection_id,
                    "collection_sha256": report.collection_sha256,
                },
                "selection": {
                    "time": report.time,
                    "normalization": report.normalization,
                    "method": "nearest_with_adaptive_tolerance",
                    "filters": dict(report.filters),
                },
                "summary": {
                    "matched_simulations": len(report.selections),
                    "selected_snapshots": len(selected),
                    "unmatched_simulations": len(unmatched),
                },
                "selected_snapshots": selected,
                "unmatched_simulations": unmatched,
                "total_selected_size": (
                    f"{total_selected_size_bytes} B"
                    if total_selected_size_bytes < 1024
                    else f"{total_selected_size_bytes / 1024:.1f} KiB"
                    if total_selected_size_bytes < 1024**2
                    else f"{total_selected_size_bytes / 1024**2:.1f} MiB"
                    if total_selected_size_bytes < 1024**3
                    else f"{total_selected_size_bytes / 1024**3:.1f} GiB"
                ),
            },
            allow_unicode=False,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return manifest_path


def import_snapshots(
    lite_catalogue: Path | str,
    manifest_path: Path | str,
    overwrite: bool = False,
) -> SnapshotImportReport:
    """Copy inventory-approved snapshots from a manifest into a lite catalogue.

    Args:
        lite_catalogue: Local lite catalogue that will receive snapshots.
        manifest_path: YAML manifest produced by ``write_snapshot_manifest``.
        overwrite: Whether existing local snapshots may be replaced.

    Returns:
        Source-relative paths copied and paths preserved because they existed.

    Raises:
        FileNotFoundError: If the lite catalogue, manifest, or inventory is absent.
        ValueError: If the manifest does not match lite provenance or requests
            files not represented by the local snapshot inventory.
        OSError: If ``rsync`` cannot copy the approved files.

    Notes:
        The transfer reads source paths exclusively from the manifest and checks
        every path against the lite inventory before starting ``rsync``.
    """
    lite_root = Path(lite_catalogue).resolve()
    if not is_lite_catalogue(lite_root):
        raise ValueError(f"Snapshots may be imported only into a lite catalogue: {lite_root}")
    source = read_lite_source(lite_root)
    inventory = read_snapshot_times(lite_root, source.collection_id)
    with Path(manifest_path).open(encoding="utf-8") as stream:
        manifest = yaml.safe_load(stream)
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 2:
        raise ValueError("Snapshot manifest must use schema_version 2.")
    manifest_source = manifest.get("source")
    selected_snapshots = manifest.get("selected_snapshots")
    if not isinstance(manifest_source, dict) or not isinstance(selected_snapshots, list):
        raise ValueError("Snapshot manifest must contain source and selected_snapshots.")
    if (
        manifest_source.get("catalogue_root") != str(source.catalogue_root)
        or manifest_source.get("hostname") != source.hostname
        or manifest_source.get("collection_id") != source.collection_id
        or manifest_source.get("collection_sha256") != source.collection_sha256
    ):
        raise ValueError("Snapshot manifest does not match this lite catalogue source.")

    source_paths: list[Path] = []
    for selection in selected_snapshots:
        if not isinstance(selection, dict):
            raise ValueError("Snapshot manifest has an invalid selected snapshot entry.")
        simulation_id = selection.get("simulation_id")
        snapshot_time = selection.get("snapshot_time")
        paths = selection.get("source_paths")
        if (
            not isinstance(simulation_id, str)
            or not isinstance(snapshot_time, (int, float))
            or isinstance(snapshot_time, bool)
            or not isinstance(paths, list)
            or not paths
        ):
            raise ValueError("Snapshot manifest has an invalid selected snapshot entry.")
        expected_root = (
            Path("collections")
            / source.collection_id
            / "simulations"
            / simulation_id
        )
        for path_text in paths:
            path = Path(path_text) if isinstance(path_text, str) else None
            if (
                path is None
                or path.is_absolute()
                or ".." in path.parts
                or path in source_paths
            ):
                raise ValueError("Snapshot manifest has an invalid source path.")
            try:
                snapshot_path = path.relative_to(expected_root)
            except ValueError as error:
                raise ValueError("Snapshot manifest path does not match its simulation ID.") from error
            if not snapshot_path.parts or snapshot_path.parts[0] != "raw":
                raise ValueError("Snapshot manifest may import only raw snapshot paths.")
            records = inventory.snapshots.get(simulation_id, ())
            if not any(
                record.path == snapshot_path
                and math.isclose(record.time, float(snapshot_time))
                for record in records
            ):
                raise ValueError("Snapshot manifest path is absent from the lite inventory.")
            source_paths.append(path)

    copied_paths = tuple(
        path for path in source_paths if overwrite or not (lite_root / path).exists()
    )
    skipped_paths = tuple(path for path in source_paths if path not in copied_paths)
    if copied_paths:
        source_root = f"{source.catalogue_root}/"
        if source.hostname != socket.gethostname():
            source_root = f"{source.hostname}:{source_root}"
        subprocess.run(
            [
                "rsync",
                "-rt",
                "--partial",
                "--info=progress2",
                "--files-from=-",
                source_root,
                f"{lite_root}/",
            ],
            input="".join(f"{path}\n" for path in copied_paths),
            text=True,
            check=True,
        )
    return SnapshotImportReport(lite_root, copied_paths, skipped_paths)


def clear_snapshots(
    lite_catalogue: Path | str,
    progress: Callable[[int, int, str], None] | None = None,
) -> SnapshotClearReport:
    """Remove every inventory-recorded snapshot file from a lite catalogue.

    Args:
        lite_catalogue: Root of the lite catalogue to clear.
        progress: Optional callback invoked after each inventory-recorded
            snapshot is inspected. It receives the completed count, total
            count, and source-relative snapshot path.

    Returns:
        Paths removed and their total reclaimed size in bytes.

    Raises:
        ValueError: If the target is not a lite catalogue.
        FileNotFoundError: If the lite collection definition or inventory is absent.
        OSError: If a snapshot cannot be inspected or removed.

    Notes:
        This is intentionally non-interactive. It preserves metadata, canonical
        configuration, derived products, and raw support files such as
        ``background_gas*.dat``.
    """
    lite_root = Path(lite_catalogue).resolve()
    if not is_lite_catalogue(lite_root):
        raise ValueError(f"Snapshots may be cleared only from a lite catalogue: {lite_root}")
    source = read_lite_source(lite_root)
    inventory = read_snapshot_times(lite_root, source.collection_id)
    collection_root = lite_root / "collections" / source.collection_id
    deleted_paths: list[Path] = []
    reclaimed_size_bytes = 0
    total_snapshots = sum(len(records) for records in inventory.snapshots.values())
    inspected_snapshots = 0
    for simulation_id, records in inventory.snapshots.items():
        for record in records:
            snapshot_path = collection_root / "simulations" / simulation_id / record.path
            inspected_snapshots += 1
            if snapshot_path.is_file():
                reclaimed_size_bytes += snapshot_path.stat().st_size
                snapshot_path.unlink()
                deleted_paths.append(snapshot_path)
            if progress is not None:
                progress(
                    inspected_snapshots,
                    total_snapshots,
                    f"{simulation_id}/{record.path}",
                )
    return SnapshotClearReport(lite_root, tuple(deleted_paths), reclaimed_size_bytes)
