"""The optional integration uses the audit CLI in a separate environment."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from usd_optimize_app import audit
from usd_optimize_app.cli import main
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
