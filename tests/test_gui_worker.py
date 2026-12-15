from pathlib import Path

import pytest

from usd_optimize_app.audit import AuditAfterWriteError
from usd_optimize_app.audit_results import AuditComparison
from usd_optimize_app.backend import OptimizeJobSettings
from usd_optimize_app.errors import OptimizeError
from usd_optimize_app.gui import job_worker
from usd_optimize_app.gui.job_worker import (
    InputDiagnosticsThread,
    OptimizeJobThread,
    _read_log_tail,
)
from usd_optimize_app.models import OptimizeResult


def test_input_diagnostics_thread_runs_read_only_preset(monkeypatch, tmp_path: Path) -> None:
    input_path = tmp_path / "asset.usda"
    captured_settings = []

    def fake_run(settings):
        captured_settings.append(settings)
        settings.inspection_path.write_text(
            '{"is_valid":true,"message":"OK","scene_graph":[{"name":"X","path":"/X","type_name":"Xform","children":[]}]}',
            encoding="utf-8",
        )
        return OptimizeResult(
            input_path=input_path,
            output_path=settings.output_path,
            preset_name="diagnostics",
            success=True,
            duration_seconds=0.1,
            operations=["printStats"],
            worker_output="| Total  1  0  0 |",
        )

    monkeypatch.setattr(job_worker, "run_optimize_job", fake_run)
    completed = []
    thread = InputDiagnosticsThread(input_path, request_id=7)
    inspected = []
    thread.inspected.connect(lambda request_id, value: inspected.append(value))
    thread.completed.connect(lambda request_id, result: completed.append((request_id, result)))

    thread.run()

    assert inspected[0].scene_graph[0].path == "/X"
    assert len(captured_settings) == 1
    settings = captured_settings[0]
    assert settings.preset_name == "diagnostics"
    assert settings.write_output is False
    assert settings.output_path.name == "diagnostics.usda"
    assert completed[0][0] == 7
    assert completed[0][1].worker_output == "| Total  1  0  0 |"


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (None, []),
        ("{", []),
        ('{"is_valid":true,"message":"OK","scene_graph":[]}', [(8, "OK")]),
    ],
)
def test_diagnostics_failure_preserves_completed_inspection(
    monkeypatch, tmp_path: Path, payload, expected
) -> None:
    def fake_run(settings):
        if payload is not None:
            settings.inspection_path.write_text(payload, encoding="utf-8")
        raise RuntimeError("diagnostics failed")

    monkeypatch.setattr(job_worker, "run_optimize_job", fake_run)
    thread = InputDiagnosticsThread(tmp_path / "asset.usda", request_id=8)
    events = []
    thread.inspected.connect(lambda request_id, value: events.append((request_id, value.message)))
    thread.failed.connect(lambda request_id, error: events.append((request_id, error)))
    thread.completed.connect(lambda request_id, result: events.append((request_id, result)))

    thread.run()

    assert events == [*expected, (8, "diagnostics failed")]


def test_optimize_thread_executes_a_prebuilt_normalized_request(
    monkeypatch,
    tmp_path: Path,
) -> None:
    input_path = tmp_path / "input.usda"
    output_path = tmp_path / "output.usda"
    input_path.write_text("#usda 1.0\n", encoding="utf-8")
    captured_requests = []

    def fake_run(request):
        captured_requests.append(request)
        return OptimizeResult(
            input_path=input_path,
            output_path=output_path,
            preset_name="safe_publish",
            success=True,
            duration_seconds=0.1,
            operations=["computeExtents"],
            prim_paths=request.prim_paths,
        )

    monkeypatch.setattr(job_worker, "run_optimization", fake_run)
    thread = OptimizeJobThread(
        OptimizeJobSettings(
            input_path=input_path,
            output_path=output_path,
            preset_name="safe_publish",
            prim_paths=("/World/Asset/Mesh", "/World/Asset"),
        )
    )
    output_messages = []
    thread.output_received.connect(output_messages.append)

    thread.run()

    assert captured_requests[0].prim_paths == ("/World/Asset",)
    assert "Scope: 1 selected prim root(s) and descendants.\n" in output_messages


def test_optimize_thread_skips_redundant_log_tail_after_live_streaming(
    monkeypatch, tmp_path: Path
) -> None:
    input_path = tmp_path / "input.usda"
    output_path = tmp_path / "output.usda"
    log_path = tmp_path / "output.usda.log"
    input_path.write_text("#usda 1.0\n", encoding="utf-8")
    log_path.write_text("live line\n", encoding="utf-8")

    def fake_run(request):
        assert request.on_output is not None
        request.on_output("live line\n")
        return OptimizeResult(
            input_path=input_path,
            output_path=output_path,
            preset_name="safe_publish",
            success=True,
            duration_seconds=0.1,
            operations=["computeExtents"],
            log_path=log_path,
            worker_output="live line",
        )

    monkeypatch.setattr(job_worker, "run_optimization", fake_run)
    thread = OptimizeJobThread(
        OptimizeJobSettings(
            input_path=input_path,
            output_path=output_path,
            preset_name="safe_publish",
        )
    )
    output_messages: list[str] = []
    thread.output_received.connect(output_messages.append)

    thread.run()

    assert f"Optimized: {output_path}\n" in output_messages
    assert output_messages.count("live line\n") == 1
    assert not any("Worker log tail" in message for message in output_messages)


def test_read_log_tail_limits_gui_log_output(tmp_path: Path) -> None:
    log_path = tmp_path / "worker.log"
    log_path.write_text("\n".join(f"line {index}" for index in range(10)), encoding="utf-8")

    log_tail = _read_log_tail(log_path, max_lines=3)

    assert log_tail == "line 7\nline 8\nline 9"


def test_read_log_tail_returns_empty_string_for_missing_file(tmp_path: Path) -> None:
    assert _read_log_tail(tmp_path / "missing.log") == ""


def test_read_log_tail_returns_empty_string_for_a_directory(tmp_path: Path) -> None:
    assert _read_log_tail(tmp_path) == ""


def test_read_log_tail_spans_multiple_blocks(monkeypatch, tmp_path: Path) -> None:
    log_path = tmp_path / "worker.log"
    log_path.write_text("\n".join(f"line {index}" for index in range(100)), encoding="utf-8")
    monkeypatch.setattr(job_worker, "_LOG_TAIL_BLOCK_BYTES", 16)

    assert _read_log_tail(log_path, max_lines=2) == "line 98\nline 99"


@pytest.mark.parametrize("outcome", ["passed", "gate", "preflight", "post_write", "invalid"])
def test_audit_and_copy_outcomes_are_separate(monkeypatch, tmp_path, outcome):
    source = tmp_path / "input.usda"
    source.touch()
    output = tmp_path / "output.usda"
    result = OptimizeResult(source, output, "safe_publish", True, 0, [])
    comparison = AuditComparison(0, 0, 0, (), outcome != "gate", tmp_path / "result.json")
    settings = OptimizeJobSettings(source, output, "safe_publish", prim_paths=("/World",))
    worker = OptimizeJobThread(settings, audit_snapshot={})
    events = []
    worker.audit_completed.connect(lambda data: events.append(("comparison", data)))
    worker.audit_failed.connect(lambda message: events.append(("audit_error", message)))
    worker.succeeded.connect(lambda value: events.append(("saved", value)))
    worker.failed.connect(lambda message: events.append(("failure", message)))

    def run(request, *, stream, include_details, confirmed):
        assert confirmed == {}
        assert include_details
        assert request.cancel_event is not None
        assert request.prim_paths == ("/World",)
        if outcome == "preflight":
            raise OptimizeError("no executable")
        if outcome == "post_write":
            raise AuditAfterWriteError(result, "cancelled after save")
        return result, int(outcome == "gate")

    def load(path, status):
        assert path == output
        assert status == int(outcome == "gate")
        if outcome == "invalid":
            raise OptimizeError("malformed report")
        return comparison

    monkeypatch.setattr(job_worker, "run_audited", run)
    monkeypatch.setattr(job_worker, "load_comparison", load)
    worker.run()
    if outcome == "preflight":
        assert events == [("failure", "no executable")]
    elif outcome == "post_write":
        assert events == [("audit_error", "cancelled after save"), ("saved", result)]
    elif outcome == "invalid":
        assert events == [("audit_error", "malformed report"), ("saved", result)]
    else:
        assert events == [("comparison", comparison), ("saved", result)]
