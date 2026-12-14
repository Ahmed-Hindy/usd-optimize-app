"""Optional before/after checks using the standalone USD Scene Audit CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TextIO

from usd_optimize_app.backend import OptimizeJobSettings, build_optimize_request
from usd_optimize_app.errors import OptimizeError
from usd_optimize_app.models import OptimizeResult
from usd_optimize_app.usd_runner import run_optimization


def _audit(
    executable: str,
    env: dict[str, str],
    stage: Path,
    report: Path,
    *options: str,
    compare: bool = False,
) -> tuple[dict, int]:
    """Delegate validation and baseline comparison to usd-audit."""
    try:
        policy = "serious" if compare else "never"
        process = subprocess.run(
            [executable, "all", str(stage), "--fail-on", policy, "--fail-threshold", "0", *options],
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if process.returncode and not (compare and process.returncode == 1):
            raise OptimizeError(f"USD audit failed for {stage}: {process.stderr.strip()[-1500:]}")
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise OptimizeError(f"Could not run USD audit for {stage}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != 2:
        raise OptimizeError("Expected usd-audit report schema 2.")
    return data, process.returncode


def run_audited(
    settings: OptimizeJobSettings, *, stream: TextIO | None = None
) -> tuple[OptimizeResult, int]:
    """Check for new errors without loading another OpenUSD build into this process."""
    request = build_optimize_request(settings)
    if request.dry_run or not request.write_output or request.input_path == request.output_path:
        raise OptimizeError("--audit requires an optimization that writes a separate USD copy.")
    executable = shutil.which(os.environ.get("USD_AUDIT_EXECUTABLE") or "usd-audit")
    if not executable:
        raise OptimizeError("Install usd-audit separately or set USD_AUDIT_EXECUTABLE.")
    # Snapshot before run_optimization adds native libraries to the process environment.
    env = os.environ.copy()
    for key in ("PYTHONPATH", "PYTHONHOME", "PXR_PLUGINPATH_NAME", "USD_OPTIMIZE_RUNTIME_ROOT"):
        env.pop(key, None)
    output = request.output_path
    baseline = Path(f"{output}.audit-before.json")
    report = Path(f"{output}.audit.json")
    for path in (output, baseline, report):
        if path.exists() and not request.force:
            raise OptimizeError(f"Output already exists: {path}. Use --force to replace it.")
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="usdopt_audit_") as folder:
            before, _ = _audit(
                executable, env, request.input_path, baseline, "--write-baseline", str(baseline)
            )
            # Keep input policy even when the derivative lives in another project.
            config = before.get("configuration", {}).get("path")
            if not config:
                config = str(Path(folder) / "empty.toml")
                Path(config).touch()
            result = run_optimization(request)
            after, status = _audit(
                executable,
                env,
                output,
                report,
                "--baseline",
                str(baseline),
                "--config",
                config,
                "--json-out",
                str(report),
                compare=True,
            )
            delta = after["baseline"]
            errors = after["finding_summary"]["by_severity"]["error"]
            print(
                f"Audit: {delta['new']} new, {delta['fixed']} fixed, "
                f"{delta['unchanged']} unchanged ({errors} new error occurrences)",
                file=stream,
            )
            print(f"Audit report: {report}", file=stream)
            return result, status
    except (OSError, KeyError, TypeError) as exc:
        raise OptimizeError(f"Could not complete USD audit: {exc}") from exc
