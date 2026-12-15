"""Check the GUI adapter against the standalone Scene Audit schema 2 contract."""

import json
from pathlib import Path

import pytest

from usd_optimize_app.audit_results import audit_paths, load_comparison
from usd_optimize_app.errors import OptimizeError


def _write(path: Path, rows: list, **extra) -> None:
    path.write_text(json.dumps({"schema_version": 2, "findings": rows, **extra}), encoding="utf-8")


def _row(**fields) -> dict:
    return {"code": "missing", "message": "Missing value", "severity": "warning", **fields}


def test_comparison_distinguishes_cli_identities_from_occurrences(tmp_path: Path) -> None:
    output = tmp_path / "asset.usda"
    before, after, report = audit_paths(output)
    common = _row(prim_path="/Model.attr", normalized_path="/Other", identity="a")
    fixed = _row(prim_path="/Model.attr", identity="b")
    new = _row(prim_path="/Model.attr", identity="c", count=3, severity="error")
    stage = _row(normalized_path="stage-id")
    _write(before, [common, fixed, stage])
    _write(
        after,
        [
            new,
            common | {"message": "Changed text", "severity": "info", "count": 5},
            common | {"message": "Second row"},
            stage,
        ],
    )
    _write(report, [new], baseline={"new": 1, "fixed": 1, "unchanged": 2})

    result = load_comparison(output, 1)

    assert not result.passed
    assert result.report_path == report
    assert (result.new, result.fixed, result.unchanged) == (1, 1, 2)
    assert [(row.change, row.count) for row in result.findings] == [
        ("new", 3),
        ("fixed", 1),
        ("unchanged", 5),
        ("unchanged", 1),
        ("unchanged", 1),
    ]
    retained = result.findings[2]
    assert retained.severity == "info"
    assert retained.message == "Changed text"
    assert retained.prim_path == "/Model.attr"
    assert result.findings[-1].prim_path == ""
    assert result.findings[-1].subject == "stage-id"


def test_empty_comparison_passes(tmp_path: Path) -> None:
    output = tmp_path / "empty.usdc"
    before, after, report = audit_paths(output)
    _write(before, [])
    _write(after, [])
    _write(report, [], baseline={"new": 0, "fixed": 0, "unchanged": 0})
    result = load_comparison(output, 0)
    assert result.passed
    assert result.findings == ()


@pytest.mark.parametrize(
    "report",
    [
        None,
        "{",
        "null",
        '{"schema_version":1,"findings":[]}',
        '{"schema_version":2,"findings":null}',
        '{"schema_version":2,"findings":[null]}',
        '{"schema_version":2,"findings":[],"baseline":{"new":1,"fixed":0,"unchanged":0}}',
    ],
)
def test_reject_missing_or_inconsistent_reports(tmp_path: Path, report: str | None) -> None:
    output = tmp_path / "asset.usda"
    before, after, comparison = audit_paths(output)
    _write(before, [])
    _write(after, [])
    if report is not None:
        comparison.write_text(report, encoding="utf-8")
    with pytest.raises(OptimizeError):
        load_comparison(output, 0)


@pytest.mark.parametrize(
    "field",
    [
        {"prim_path": []},
        {"identity": {}},
        {"normalized_path": 1},
        {"count": True},
        {"count": 0},
        {"severity": None},
        {"message": 2},
    ],
)
def test_reject_malformed_finding(tmp_path: Path, field: dict) -> None:
    output = tmp_path / "asset.usda"
    _write(audit_paths(output)[0], [_row(**field)])
    with pytest.raises(OptimizeError, match="Invalid Scene Audit finding"):
        load_comparison(output, 0)


def test_reject_wrong_new_identity_even_when_totals_match(tmp_path: Path) -> None:
    output = tmp_path / "asset.usda"
    before, after, report = audit_paths(output)
    _write(before, [_row(normalized_path="/A")])
    _write(after, [_row(normalized_path="/B")])
    _write(report, [_row(normalized_path="/C")], baseline={"new": 1, "fixed": 1, "unchanged": 0})
    with pytest.raises(OptimizeError, match="does not match"):
        load_comparison(output, 0)
