"""Qt worker for running shared-backend optimization jobs."""

from __future__ import annotations

import json
from contextlib import suppress
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from PySide6.QtCore import QThread, Signal

from usd_optimize_app.audit import AuditAfterWriteError, DestinationSnapshot, run_audited
from usd_optimize_app.audit_results import load_comparison
from usd_optimize_app.backend import (
    OptimizeJobSettings,
    build_optimize_request,
    read_inspection,
    run_optimize_job,
)
from usd_optimize_app.models import OptimizeRequest, OptimizeResult
from usd_optimize_app.usd_runner import run_optimization

MAX_LOG_TAIL_LINES = 80
_LOG_TAIL_BLOCK_BYTES = 8 * 1024


class OptimizeJobThread(QThread):
    """Run one optimization job without blocking the GUI thread."""

    output_received = Signal(str)
    audit_completed = Signal(object)
    audit_failed = Signal(str)
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(
        self, settings: OptimizeJobSettings, *, audit_snapshot: DestinationSnapshot | None = None
    ) -> None:
        super().__init__()
        self._audit_snapshot = audit_snapshot
        self._cancel_event = Event()
        self._streamed_output = False
        self._settings = replace(
            settings, cancel_event=self._cancel_event, on_output=self._on_worker_output
        )

    def cancel(self) -> None:
        """Request cancellation of the worker subprocess at its next poll."""
        self._cancel_event.set()

    def _on_worker_output(self, text: str) -> None:
        self._streamed_output = True
        self.output_received.emit(text)

    def run(self) -> None:
        """Run the optimization job and emit the result."""
        self._streamed_output = False
        try:
            self.output_received.emit("Starting optimization...\n")
            request = build_optimize_request(self._settings)
            if request.prim_paths:
                selected_count = len(request.prim_paths)
                self.output_received.emit(
                    f"Scope: {selected_count} selected prim root(s) and descendants.\n"
                )
            else:
                self.output_received.emit("Scope: entire stage.\n")
            result = (
                self._run_audited(request)
                if self._audit_snapshot is not None
                else run_optimization(request)
            )
        except Exception as error:
            self.failed.emit(str(error))
            return

        self._emit_result_summary(result)
        self.succeeded.emit(result)

    def _run_audited(self, request: OptimizeRequest) -> OptimizeResult:
        """Report copy success independently of the output audit and its policy gate."""
        summary = StringIO()
        try:
            result, status = run_audited(
                request, stream=summary, include_details=True, confirmed=self._audit_snapshot
            )
        except AuditAfterWriteError as exc:
            self.audit_failed.emit(str(exc))
            return exc.result
        self.output_received.emit(summary.getvalue())
        try:
            comparison = load_comparison(result.output_path, status)
        except Exception as exc:
            self.audit_failed.emit(str(exc))
        else:
            self.audit_completed.emit(comparison)
        return result

    def _emit_result_summary(self, result: OptimizeResult) -> None:
        if not self._settings.write_output:
            self.output_received.emit(
                "Diagnostics completed in the side panel. No USD output was written.\n"
            )
        else:
            self.output_received.emit(f"Optimized: {result.output_path}\n")
        if result.report_path:
            self.output_received.emit(f"Report: {result.report_path}\n")
        if result.log_path:
            self.output_received.emit(f"Log: {result.log_path}\n")
            if not self._streamed_output:
                self._emit_log_tail(result.log_path)
        elif result.worker_output and not self._streamed_output:
            self.output_received.emit("\nWorker results:\n")
            self.output_received.emit(result.worker_output + "\n")
        if result.operation_results:
            self.output_received.emit("\nOperation results:\n")
            self.output_received.emit(json.dumps(result.operation_results, indent=2) + "\n")
        for warning in result.warnings:
            self.output_received.emit(f"Warning: {warning}\n")

    def _emit_log_tail(self, log_path: Path) -> None:
        log_tail = _read_log_tail(log_path)
        if not log_tail:
            return
        self.output_received.emit(f"\nWorker log tail ({MAX_LOG_TAIL_LINES} lines max):\n")
        self.output_received.emit(log_tail + "\n")


class InputDiagnosticsThread(QThread):
    """Run the read-only diagnostics preset for one inspected input."""

    inspected = Signal(int, object)
    completed = Signal(int, object)
    failed = Signal(int, str)

    def __init__(self, input_path: Path, request_id: int) -> None:
        super().__init__()
        self._input_path = input_path
        self._request_id = request_id
        self._cancel_event = Event()

    def cancel(self) -> None:
        """Request cancellation of the diagnostics subprocess."""
        self._cancel_event.set()

    def run(self) -> None:
        """Run diagnostics without leaving report files beside the source USD."""
        try:
            with TemporaryDirectory(prefix="usdopt_gui_diagnostics_") as temp_dir:
                inspection_path = Path(temp_dir) / "inspection.json"
                settings = OptimizeJobSettings(
                    input_path=self._input_path,
                    output_path=Path(temp_dir) / "diagnostics.usda",
                    preset_name="diagnostics",
                    force=True,
                    write_output=False,
                    cancel_event=self._cancel_event,
                    inspection_path=inspection_path,
                )
                try:
                    result = run_optimize_job(settings)
                except Exception:
                    # The worker saves the hierarchy before printStats. Keep the original
                    # job error if inspection never finished or left a partial file.
                    with suppress(OSError, ValueError, TypeError, KeyError, AttributeError):
                        inspection = read_inspection(inspection_path)
                        self.inspected.emit(self._request_id, inspection)
                    raise
                inspection = read_inspection(inspection_path)
        except Exception as error:
            self.failed.emit(self._request_id, str(error))
            return
        self.inspected.emit(self._request_id, inspection)
        self.completed.emit(self._request_id, result)


def _read_log_tail(log_path: Path, max_lines: int = MAX_LOG_TAIL_LINES) -> str:
    """Return the final lines of a log without loading the complete file."""
    if max_lines <= 0:
        return ""
    try:
        with log_path.open("rb") as log_file:
            log_file.seek(0, 2)
            position = log_file.tell()
            chunks: list[bytes] = []
            newline_count = 0
            while position > 0 and newline_count <= max_lines:
                read_size = min(_LOG_TAIL_BLOCK_BYTES, position)
                position -= read_size
                log_file.seek(position)
                chunk = log_file.read(read_size)
                chunks.append(chunk)
                newline_count += chunk.count(b"\n")
    except OSError:
        return ""

    tail_text = b"".join(reversed(chunks)).decode("utf-8", errors="replace")
    return "\n".join(tail_text.splitlines()[-max_lines:]).strip()
