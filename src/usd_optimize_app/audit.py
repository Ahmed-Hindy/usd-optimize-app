"""Optional before/after checks using the standalone USD Scene Audit CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Event
from typing import TextIO

from usd_optimize_app.audit_results import audit_paths
from usd_optimize_app.backend import OptimizeJobSettings, build_optimize_request
from usd_optimize_app.errors import OptimizeError
from usd_optimize_app.models import OptimizeRequest, OptimizeResult
from usd_optimize_app.runtime_paths import resolve_runtime_paths
from usd_optimize_app.usd_env import find_runtime_root
from usd_optimize_app.usd_runner import run_optimization

# File identity, size and modification time at overwrite confirmation.
DestinationSnapshot = dict[Path, tuple[int, int, int, int]]


def snapshot_destinations(*paths: Path) -> DestinationSnapshot:
    """Record only existing destinations, so a newly appeared file is a change."""
    snapshot = {}
    for path in paths:
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        snapshot[path] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    return snapshot


def _check_destinations(expected: DestinationSnapshot, *paths: Path) -> None:
    """Refuse to overwrite files created or changed while waiting on other processes."""
    if snapshot_destinations(*paths) != expected:
        raise OptimizeError("Output or audit files changed during the run. Check them and retry.")


class AuditAfterWriteError(OptimizeError):
    """Report a failed output audit while preserving the optimized copy."""

    def __init__(self, result: OptimizeResult, message: str) -> None:
        super().__init__(message)
        self.result = result


def _run_cli(
    args: list[str], env: dict[str, str], cancel_event: Event | None
) -> subprocess.CompletedProcess[str]:
    """Wait for the standalone audit process, allowing GUI cancellation."""
    if cancel_event is None:
        return subprocess.run(
            args, env=env, capture_output=True, encoding="utf-8", errors="replace", check=False
        )
    if cancel_event.is_set():
        raise OptimizeError("Optimization cancelled.")
    # Avoid blocking on pipes while waiting for the worker or cancellation.
    with (
        TemporaryFile() as errors,
        subprocess.Popen(
            args,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=errors,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process,
    ):
        while process.poll() is None:
            if cancel_event.wait(0.1):
                process.terminate()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                raise OptimizeError("Optimization cancelled.")
        errors.seek(0)
        return subprocess.CompletedProcess(
            args, process.returncode, "", errors.read().decode("utf-8", errors="replace")
        )


def _audit(
    executable: str,
    env: dict[str, str],
    stage: Path,
    report: Path,
    *options: str,
    compare: bool = False,
    cancel_event: Event | None = None,
) -> tuple[dict, int]:
    """Delegate validation and baseline comparison to usd-audit."""
    try:
        policy = "serious" if compare else "never"
        process = _run_cli(
            [executable, "all", str(stage), "--fail-on", policy, "--fail-threshold", "0", *options],
            env,
            cancel_event,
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
    settings: OptimizeJobSettings | OptimizeRequest,
    *,
    stream: TextIO | None = None,
    include_details: bool = False,
    confirmed: DestinationSnapshot | None = None,
) -> tuple[OptimizeResult, int]:
    """Check for new errors without loading another OpenUSD build into this process."""
    request = (
        settings if isinstance(settings, OptimizeRequest) else build_optimize_request(settings)
    )
    # A different filename can still be a hard link to the input stage.
    same_file = request.input_path == request.output_path or (
        request.output_path.is_file()
        and request.input_path.is_file()
        and request.output_path.samefile(request.input_path)
    )
    if request.dry_run or not request.write_output or same_file:
        raise OptimizeError("--audit requires an optimization that writes a separate USD copy.")
    executable = shutil.which(os.environ.get("USD_AUDIT_EXECUTABLE") or "usd-audit")
    if not executable:
        raise OptimizeError("Install usd-audit separately or set USD_AUDIT_EXECUTABLE.")
    # GUI inspection may already have registered NVIDIA DLL paths.
    env = os.environ.copy()
    for key in ("PYTHONPATH", "PYTHONHOME", "PXR_PLUGINPATH_NAME", "USD_OPTIMIZE_RUNTIME_ROOT"):
        env.pop(key, None)
    root = find_runtime_root()
    if root and "PATH" in env:
        runtime_dirs = set(resolve_runtime_paths(root).required_dirs)
        env["PATH"] = os.pathsep.join(
            item for item in env["PATH"].split(os.pathsep) if Path(item) not in runtime_dirs
        )

    output = request.output_path
    baseline, full, report = audit_paths(output)
    # A forced CLI rerun must retire any previous GUI-only full report too.
    reports = (baseline, full, report)
    if confirmed is None:
        confirmed = snapshot_destinations(output, *reports)
    for path in (output, *reports):
        if path.exists() and not request.force:
            raise OptimizeError(f"Output already exists: {path}. Use --force to replace it.")
        if path.is_dir():
            raise OptimizeError(f"Expected a file path, got a directory: {path}")
    result = None
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        # A failed CLI invocation must never read a previous run's files as fresh results.
        with TemporaryDirectory(prefix="usdopt_audit_", dir=output.parent) as folder:
            pending = Path(folder)
            before_file = pending / baseline.name
            if request.on_output:
                request.on_output("Auditing the input stage...\n")
            before, _ = _audit(
                executable,
                env,
                request.input_path,
                before_file,
                "--write-baseline",
                str(before_file),
                cancel_event=request.cancel_event,
            )
            # Keep input policy even when the derivative lives in another project.
            config = before.get("configuration", {}).get("path")
            if not config:
                config = str(Path(folder) / "empty.toml")
                Path(config).touch()
            if request.cancel_event and request.cancel_event.is_set():
                raise OptimizeError("Optimization cancelled.")
            _check_destinations(confirmed, output, *reports)
            result = run_optimization(request)
            old_reports = {path: stamp for path, stamp in confirmed.items() if path in reports}
            _check_destinations(old_reports, *reports)
            for path in old_reports:
                path.unlink()
            before_file.replace(baseline)
            saved = snapshot_destinations(output, baseline)
            if request.on_output:
                request.on_output("Comparing the optimized copy against the input...\n")
            details = ["--write-baseline", str(pending / full.name)] if include_details else []
            comparison_file = pending / report.name
            after, status = _audit(
                executable,
                env,
                output,
                comparison_file,
                "--baseline",
                str(baseline),
                "--config",
                config,
                "--json-out",
                str(comparison_file),
                *details,
                compare=True,
                cancel_event=request.cancel_event,
            )
            delta = after["baseline"]
            errors = after["finding_summary"]["by_severity"]["error"]
            _check_destinations(saved, output, *reports)
            if include_details:
                (pending / full.name).replace(full)
            comparison_file.replace(report)
            print(
                f"Audit: {delta['new']} new, {delta['fixed']} fixed, "
                f"{delta['unchanged']} unchanged ({errors} new error occurrences)",
                file=stream,
            )
            print(f"Audit report: {report}", file=stream)
            return result, status
    except (OptimizeError, OSError, KeyError, TypeError, AttributeError) as exc:
        if result is not None:
            reason = (
                "Output audit cancelled."
                if request.cancel_event and request.cancel_event.is_set()
                else str(exc)
            )
            raise AuditAfterWriteError(result, reason) from exc
        if isinstance(exc, OptimizeError):
            raise
        raise OptimizeError(f"Could not complete USD audit: {exc}") from exc
