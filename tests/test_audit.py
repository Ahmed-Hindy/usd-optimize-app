"""The optional integration uses the audit CLI in a separate environment."""

import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from usd_optimize_app import audit
from usd_optimize_app.backend import OptimizeJobSettings
from usd_optimize_app.cli import main
from usd_optimize_app.errors import OptimizeError
from usd_optimize_app.models import OptimizeResult


@pytest.mark.parametrize("exit_code", [0, 1])
@pytest.mark.parametrize("json_mode", [True, False])
def test_audit_preserves_input_policy_and_gate(tmp_path, monkeypatch, capsys, exit_code, json_mode):
    source = tmp_path / "input.usda"
    source.touch()
    output = tmp_path / "publish" / "output.usda"
    config = tmp_path / ".usd-audit.toml"
    config.touch()
    events = []
    monkeypatch.setenv("USD_AUDIT_EXECUTABLE", "audit-cli")
    monkeypatch.setenv("PYTHONPATH", "foreign-usd")
    monkeypatch.setattr(audit.shutil, "which", lambda name: name)

    def fake_process(args, env, **kwargs):
        assert args[:2] == ["audit-cli", "all"]
        assert "PYTHONPATH" not in env
        payload = {"schema_version": 2}
        if "--write-baseline" in args:
            assert args[2] == str(source) and "never" in args
            events.append("before")
            payload["configuration"] = {"path": str(config)}
            path = Path(args[args.index("--write-baseline") + 1])
            code = 0
        else:
            assert args[2] == str(output) and "serious" in args
            assert args[args.index("--config") + 1] == str(config)
            assert Path(args[args.index("--baseline") + 1]).is_file()
            events.append("after")
            payload["baseline"] = {"new": exit_code, "fixed": 1, "unchanged": 2}
            payload["finding_summary"] = {"by_severity": {"error": exit_code}}
            path = Path(args[args.index("--json-out") + 1])
            code = exit_code
        path.write_text(json.dumps(payload), encoding="utf-8")
        return SimpleNamespace(returncode=code)

    def optimize(request):
        assert request.prim_paths == ("/World",)
        events.append("optimize")
        monkeypatch.setenv("PYTHONPATH", "optimizer-usd")
        request.output_path.touch()
        return OptimizeResult(source, output, "safe_publish", True, 0, [])

    monkeypatch.setattr(audit.subprocess, "run", fake_process)
    monkeypatch.setattr(audit, "run_optimization", optimize)
    args = ["optimize", "--input", str(source), "--output", str(output), "--audit"]
    args += ["--prim-path", "/World"]
    if json_mode:
        args.append("--json")
    assert main(args) == exit_code
    assert events == ["before", "optimize", "after"]
    captured = capsys.readouterr()
    if json_mode:
        assert json.loads(captured.out)["audit_exit_code"] == exit_code
    assert f"{exit_code} new" in (captured.err if json_mode else captured.out)
    assert main(args) == 1
    assert "already exists" in capsys.readouterr().err
    assert len(events) == 3


@pytest.mark.parametrize(
    "extra", [["--dry-run"], ["--preset", "diagnostics"], ["--output", "x.usda", "--force"]]
)
def test_audit_requires_new_copy(extra, capsys):
    assert main(["optimize", "--input", "x.usda", "--audit", *extra]) == 1
    assert "separate USD copy" in capsys.readouterr().err


def test_missing_audit_executable_stops_before_optimization(monkeypatch, capsys):
    monkeypatch.setattr(audit.shutil, "which", lambda name: None)
    assert main(["optimize", "--input", "x.usda", "--audit"]) == 1
    assert "USD_AUDIT_EXECUTABLE" in capsys.readouterr().err


@pytest.mark.parametrize("outcome", ["pass", "cancel", "missing_report"])
def test_gui_audit_replaces_only_current_reports(tmp_path, monkeypatch, outcome):
    source = tmp_path / "input.usda"
    source.touch()
    output = tmp_path / "optimized.usda"
    before, full, delta = audit.audit_paths(output)
    for path in (before, full, delta):
        path.write_text("stale", encoding="utf-8")
    cancel = Event()
    settings = OptimizeJobSettings(source, output, "safe_publish", force=True, cancel_event=cancel)
    result = OptimizeResult(source, output, "safe_publish", True, 0, [])
    monkeypatch.setattr(audit.shutil, "which", lambda name: "audit-cli")
    monkeypatch.setattr(audit, "find_runtime_root", lambda: tmp_path)
    monkeypatch.setenv("PATH", audit.os.pathsep.join([str(tmp_path / "lib"), "other"]))
    monkeypatch.setenv("PXR_PLUGINPATH_NAME", "foreign")

    def optimize(request):
        request.output_path.touch()
        if outcome == "cancel":
            cancel.set()
        return result

    def run(args, env, cancel_event):
        assert env["PATH"] == "other"
        assert "PXR_PLUGINPATH_NAME" not in env
        assert cancel_event is cancel
        baseline = Path(args[args.index("--write-baseline") + 1])
        baseline.write_text('{"schema_version":2}', encoding="utf-8")
        if "--baseline" in args:
            assert Path(args[args.index("--baseline") + 1]) == before
            assert before.is_file()
            assert not full.exists() and not delta.exists()
            if cancel_event.is_set():
                raise OptimizeError("Optimization cancelled.")
            if outcome != "missing_report":
                report = Path(args[args.index("--json-out") + 1])
                report.write_text(
                    json.dumps(
                        {
                            "schema_version": 2,
                            "baseline": {"new": 0, "fixed": 2, "unchanged": 0},
                            "finding_summary": {"by_severity": {"error": 0}},
                        }
                    ),
                    encoding="utf-8",
                )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(audit, "_run_cli", run)
    monkeypatch.setattr(audit, "run_optimization", optimize)
    if outcome == "pass":
        assert audit.run_audited(settings, include_details=True) == (result, 0)
        assert json.loads(full.read_text())["schema_version"] == 2
        assert json.loads(delta.read_text())["baseline"]["fixed"] == 2
    else:
        with pytest.raises(audit.AuditAfterWriteError) as failure:
            audit.run_audited(settings, include_details=True)
        assert failure.value.result is result
        if outcome == "cancel":
            assert str(failure.value) == "Output audit cancelled."
        assert not full.exists() and not delta.exists()
    assert output.is_file()
    assert json.loads(before.read_text())["schema_version"] == 2


def test_cancel_before_audit_does_not_launch_process(monkeypatch):
    cancelled = Event()
    cancelled.set()
    monkeypatch.setattr(audit.subprocess, "Popen", lambda *_a, **_k: pytest.fail("spawned"))
    with pytest.raises(OptimizeError, match="Optimization cancelled"):
        audit._run_cli(["audit-cli"], {}, cancelled)


def test_cancel_during_audit_stops_running_process(monkeypatch):
    from unittest.mock import MagicMock

    cancelled = Event()
    process = MagicMock()
    process.__enter__.return_value = process
    process.poll.return_value = None

    def launch(*_args, **_kwargs):
        cancelled.set()
        return process

    monkeypatch.setattr(audit.subprocess, "Popen", launch)
    with pytest.raises(OptimizeError, match="Optimization cancelled"):
        audit._run_cli(["audit-cli"], {}, cancelled)
    process.terminate.assert_called_once()
    process.wait.assert_called_once()


def test_audit_rejects_an_output_hard_link_to_the_input(tmp_path):
    source = tmp_path / "input.usda"
    source.touch()
    output = tmp_path / "copy.usda"
    try:
        output.hardlink_to(source)
    except OSError:
        pytest.skip("Filesystem does not support hard links")
    settings = OptimizeJobSettings(source, output, "safe_publish", force=True)
    with pytest.raises(OptimizeError, match="separate USD copy"):
        audit.run_audited(settings, include_details=True)


@pytest.mark.parametrize("phase", ["input", "optimize", "output", "cli"])
def test_report_changes_during_audit_are_preserved(tmp_path, monkeypatch, phase):
    source = tmp_path / "source.usda"
    source.touch()
    output = tmp_path / "copy.usda"
    before, full, delta = audit.audit_paths(output)
    full.write_text("old GUI report")
    confirmed = audit.snapshot_destinations(output, before, full, delta)
    settings = OptimizeJobSettings(source, output, "safe_publish", force=True)
    monkeypatch.setattr(audit.shutil, "which", lambda name: "audit-cli")

    def run(executable, env, stage, report, *options, compare=False, **kwargs):
        if (phase == "input" and not compare) or (phase == "output" and compare):
            delta.write_text("another job")
        report.write_text("{}")
        return {
            "baseline": {"new": 0, "fixed": 0, "unchanged": 0},
            "finding_summary": {"by_severity": {"error": 0}},
        }, 0

    def optimize(request):
        output.touch()
        if phase == "optimize":
            full.write_text("another job")
        return OptimizeResult(source, output, "safe_publish", True, 0, [])

    monkeypatch.setattr(audit, "_audit", run)
    monkeypatch.setattr(audit, "run_optimization", optimize)
    if phase == "cli":
        audit.run_audited(settings)
        assert not full.exists()
        assert delta.exists()
    else:
        error = OptimizeError if phase == "input" else audit.AuditAfterWriteError
        with pytest.raises(error, match="changed during"):
            audit.run_audited(settings, include_details=True, confirmed=confirmed)
        assert output.exists() == (phase != "input")
        changed = full if phase == "optimize" else delta
        assert changed.read_text() == "another job"
