"""Tests for the isolated usd-optimize worker entry point."""

from __future__ import annotations

from pathlib import Path

import pytest

from usd_optimize_app import runtime_worker


def test_main_returns_success_after_a_completed_job(monkeypatch) -> None:
    """Allow Python and the native runtime to shut down normally after a job."""
    monkeypatch.setattr(runtime_worker, "_run_job", lambda _path: None)

    assert runtime_worker.main(["--job", "job.json"]) == 0


def test_main_returns_failure_after_a_job_error(monkeypatch) -> None:
    """Surface a worker failure without force-terminating the interpreter."""

    def raise_job_error(_path: object) -> None:
        raise RuntimeError("worker failed")

    monkeypatch.setattr(runtime_worker, "_run_job", raise_job_error)

    assert runtime_worker.main(["--job", "job.json"]) == 1


def test_collect_operation_results_preserves_analysis_payload() -> None:
    results = [(True, None, {"analysis": {"overlappingMeshes": ["/World/Mesh"]}})]
    config = [{"operation": "findOverlappingMeshes"}]

    assert runtime_worker._collect_operation_results(results, config) == [
        {
            "operation": "findOverlappingMeshes",
            "output": {"analysis": {"overlappingMeshes": ["/World/Mesh"]}},
        }
    ]


def test_relative_asset_path_is_rebased_for_a_new_output_directory(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    output_dir = tmp_path / "output"
    source_dir.mkdir()
    output_dir.mkdir()
    asset_path = source_dir / "payload.usd"

    rebased_path = runtime_worker._path_relative_to_output(
        str(asset_path),
        output_dir,
        "./payload.usd",
    )

    assert rebased_path == "../source/payload.usd"


def test_non_file_asset_identifiers_are_preserved() -> None:
    assert runtime_worker._preserve_asset_identifier("") is True
    assert runtime_worker._preserve_asset_identifier("omniverse://server/asset.usd") is True
    assert runtime_worker._preserve_asset_identifier("archive.usdz[layer.usd]") is True
    assert runtime_worker._preserve_asset_identifier("C:/assets/asset.usd") is True
    assert runtime_worker._preserve_asset_identifier(r"\\server\share\asset.usd") is True
    assert runtime_worker._preserve_asset_identifier("/assets/asset.usd") is True
    assert runtime_worker._preserve_asset_identifier("./payload.usd") is False
    assert runtime_worker._preserve_asset_identifier("../textures/albedo.png") is False


def test_collect_operation_results_rejects_missing_native_results() -> None:
    with pytest.raises(RuntimeError, match="1 results for 2 requested operations"):
        runtime_worker._collect_operation_results(
            [(True, None, None)],
            [{"operation": "first"}, {"operation": "second"}],
        )


def test_inspection_reuses_the_stage_given_to_nvidia(tmp_path, monkeypatch):
    import json
    import sys
    from types import SimpleNamespace

    from usd_optimize_app import backend

    opened = []
    stages = []

    def open_stage(path):
        opened.append(path)
        return object()

    core = SimpleNamespace(executeConfig=lambda context, config: [(True, None, {})])
    bindings = SimpleNamespace(
        ExecutionContext=lambda: SimpleNamespace(set_stage=stages.append),
        UsdOptimizeCore=SimpleNamespace(getInstance=lambda: core),
    )
    monkeypatch.setitem(
        sys.modules,
        "pxr",
        SimpleNamespace(Usd=SimpleNamespace(Stage=SimpleNamespace(Open=open_stage))),
    )
    monkeypatch.setitem(sys.modules, "usd_optimize.core", bindings)
    monkeypatch.setattr(runtime_worker, "configure_environment", lambda root: None)

    def inspect(stage):
        stages.append(stage)
        return backend.InputInspection(True, "loaded")

    monkeypatch.setattr(backend, "inspect_open_stage", inspect)
    job = tmp_path / "job.json"
    inspection = tmp_path / "inspection.json"
    job.write_text(
        json.dumps(
            {
                "input_path": "x.usda",
                "runtime_root": "runtime",
                "output_path": "unused.usda",
                "write_output": False,
                "inspection_path": str(inspection),
                "operations": [{"operation": "printStats"}],
                "result_path": str(tmp_path / "result.json"),
            }
        ),
        encoding="utf-8",
    )
    runtime_worker._run_job(job)
    assert opened == ["x.usda"]
    assert len(stages) == 2 and stages[0] is stages[1]
    assert backend.read_inspection(inspection).is_valid
