"""Parse concise diagnostics from usd-optimize worker output."""

from __future__ import annotations

import re
from dataclasses import dataclass

from usd_optimize_app.models import OptimizeResult


@dataclass(frozen=True)
class StageStat:
    """One stage-statistics row reported by the printStats operation."""

    prim_type: str
    count: str
    inactive: str
    invisible: str

    @property
    def numeric_count(self) -> int | None:
        """Return the leading count when the worker adds descriptive annotations."""
        match = re.match(r"[\d,]+", self.count)
        return int(match.group().replace(",", "")) if match else None


@dataclass(frozen=True)
class StageMetrics:
    """Top-level geometric metrics emitted by printStats."""

    faces: int | None = None
    vertices: int | None = None
    renderable_geometries: int | None = None


def parse_stage_stats(worker_output: str) -> list[StageStat]:
    """Parse the stable table emitted by usd-optimize's printStats operation."""
    stats: list[StageStat] = []
    for line in worker_output.splitlines():
        if not line.startswith("|"):
            continue
        body = line.strip().strip("|").strip()
        match = re.match(r"^(\S+)\s+(.+?)\s+(\d+|--)\s+(\d+|--)$", body)
        if match is None or match.group(1) in {"Prim", ""}:
            continue
        stats.append(StageStat(*match.groups()))
    return stats


def parse_stage_metrics(worker_output: str) -> StageMetrics:
    """Parse concise geometric metrics from the printStats banner."""
    values: dict[str, int] = {}
    for key, label in {
        "faces": "Faces",
        "vertices": "Vertices",
        "renderable_geometries": "Renderable Geometries",
    }.items():
        match = re.search(rf"\|\s*{label}:\s*([\d,]+)", worker_output)
        if match:
            values[key] = int(match.group(1).replace(",", ""))
    return StageMetrics(**values)


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _structured_rows(payload: dict) -> list[StageStat]:
    """Use NVIDIA's annotated type counts when the table is complete."""
    types = payload.get("types")
    total = _count(payload.get("prims"))
    if not isinstance(types, dict) or total is None or (total and not types):
        return []
    rows = []
    for name, info in [*types.items(), ("Total", payload)]:
        if not isinstance(info, dict):
            return []
        count = total if info is payload else _count(info.get("count"))
        if count is None:
            return []
        extra = info.get("extra")
        label = f"{count} ({extra})" if extra else str(count)
        inactive = _count(info.get("inactive"))
        invisible = _count(info.get("invisible"))
        rows.append(
            StageStat(
                name,
                label,
                str(inactive) if inactive is not None else "--",
                str(invisible)
                if invisible is not None and name not in {"Shader", "Material"}
                else "--",
            )
        )
    return rows


def stage_diagnostics(result: OptimizeResult) -> tuple[list[StageStat], StageMetrics]:
    """Read printStats JSON, falling back to the banner for missing metrics."""
    payload = {}
    for operation in reversed(result.operation_results):
        output = operation.get("output")
        if operation.get("operation") == "printStats" and isinstance(output, dict):
            analysis = output.get("analysis")
            if isinstance(analysis, dict):
                payload = analysis
                break
    rows = _structured_rows(payload) or parse_stage_stats(result.worker_output)
    banner = parse_stage_metrics(result.worker_output)

    def metric(key: str, fallback: int | None) -> int | None:
        value = _count(payload.get(key))
        return fallback if value is None else value

    return rows, StageMetrics(
        faces=metric("faces", banner.faces),
        vertices=metric("vertices", banner.vertices),
        renderable_geometries=metric("renderableGeometries", banner.renderable_geometries),
    )
