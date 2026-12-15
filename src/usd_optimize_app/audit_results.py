"""Read USD Scene Audit comparisons without importing a second OpenUSD runtime."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from usd_optimize_app.errors import OptimizeError


@dataclass(frozen=True)
class AuditFinding:
    """One reported finding, including its occurrence count and optional USD subject."""

    change: str
    severity: str
    code: str
    message: str
    prim_path: str
    count: int
    identity: str = ""

    @property
    def subject(self) -> str:
        """Display stage-level asset identities without treating them as prim paths."""
        return self.prim_path or self.identity or "Stage"


@dataclass(frozen=True)
class AuditComparison:
    """CLI gate outcome and unique identity counts with the underlying finding rows."""

    new: int
    fixed: int
    unchanged: int
    findings: tuple[AuditFinding, ...]
    passed: bool
    report_path: Path


def audit_paths(output_path: Path) -> tuple[Path, Path, Path]:
    """Return input baseline, full output findings, and delta report paths in order."""
    return (
        Path(f"{output_path}.audit-before.json"),
        Path(f"{output_path}.audit-after.json"),
        Path(f"{output_path}.audit.json"),
    )


def _read_report(path: Path) -> dict:
    """Read a complete schema 2 report produced by the isolated CLI."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise OptimizeError(f"Could not read Scene Audit report {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != 2:
        raise OptimizeError(f"Expected Scene Audit report schema 2 in {path}.")
    rows = data.get("findings")
    if not isinstance(rows, list):
        raise OptimizeError(f"Missing Scene Audit findings in {path}.")
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("code"), str)
            or not row["code"]
            or not isinstance(row.get("message"), str)
            or row.get("severity") not in ("error", "warning", "info")
            or type(row.get("count", 1)) is not int
            or row.get("count", 1) < 1
            or any(
                row.get(key) is not None and not isinstance(row[key], str)
                for key in ("prim_path", "normalized_path", "identity")
            )
        ):
            raise OptimizeError(f"Invalid Scene Audit finding in {path}.")
    return data


def _key(row: dict) -> tuple[str, str | None, str | None]:
    """Match usd_scene_audit.cli.finding_key without importing the other OpenUSD runtime."""
    return row["code"], row.get("prim_path") or row.get("normalized_path"), row.get("identity")


def _finding(row: dict, change: str) -> AuditFinding:
    return AuditFinding(
        change=change,
        severity=row["severity"],
        code=row["code"],
        message=row["message"],
        prim_path=row.get("prim_path") or "",
        count=row.get("count", 1),
        identity=row.get("identity") or row.get("normalized_path") or "",
    )


def load_comparison(output_path: Path, status: int) -> AuditComparison:
    """Join the CLI's new findings with fixed input rows and retained output rows.

    Baseline totals count unique identities, even when several rows or occurrences
    share a key. The CLI exit code determines whether the audit gate passed.
    """
    if status not in (0, 1):
        raise OptimizeError(f"Unexpected Scene Audit exit code {status}.")
    before_path, after_path, report_path = audit_paths(output_path)
    before = _read_report(before_path)["findings"]
    after = _read_report(after_path)["findings"]
    delta = _read_report(report_path)
    totals = delta.get("baseline")
    original = set(map(_key, before))
    current = set(map(_key, after))
    new = current - original
    fixed = original - current
    unchanged = original & current
    counts = {"new": len(new), "fixed": len(fixed), "unchanged": len(unchanged)}
    if (
        not isinstance(totals, dict)
        or any(type(totals.get(k)) is not int or totals[k] != n for k, n in counts.items())
        or set(map(_key, delta["findings"])) != new
    ):
        raise OptimizeError("Scene Audit comparison does not match the input and output reports.")

    rows = [_finding(row, "new") for row in delta["findings"]]
    rows.extend(_finding(row, "fixed") for row in before if _key(row) in fixed)
    rows.extend(_finding(row, "unchanged") for row in after if _key(row) in unchanged)
    return AuditComparison(
        **counts, findings=tuple(rows), passed=status == 0, report_path=report_path
    )
