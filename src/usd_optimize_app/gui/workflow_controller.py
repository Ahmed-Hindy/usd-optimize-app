"""Coordinate workflow form intent, inspection, and optimization jobs."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QTreeWidgetItemIterator

from usd_optimize_app.audit import DestinationSnapshot, snapshot_destinations
from usd_optimize_app.audit_results import AuditComparison, audit_paths
from usd_optimize_app.backend import (
    InputInspection,
    OptimizeJobSettings,
    PresetView,
    get_environment_status,
    get_gui_workflows,
    resolve_default_output_path,
)
from usd_optimize_app.constants import SUPPORTED_USD_EXTENSIONS
from usd_optimize_app.diagnostics import stage_diagnostics
from usd_optimize_app.formatting import format_file_size
from usd_optimize_app.gui.analysis_view import format_analysis_results
from usd_optimize_app.gui.job_worker import OptimizeJobThread
from usd_optimize_app.gui.log_view import append_log_text
from usd_optimize_app.gui.preferences import GuiPreferences
from usd_optimize_app.gui.report_views import populate_diagnostics_table
from usd_optimize_app.gui.results_panel import OverviewState, ResultsPanel
from usd_optimize_app.gui.scene_graph_view import populate_scene_tree
from usd_optimize_app.gui.stage_inspection import StageInspectionController
from usd_optimize_app.gui.workflow_panel import WorkflowFormState, WorkflowPanel
from usd_optimize_app.models import EnvironmentStatus, OptimizeResult
from usd_optimize_app.operation_scope import scoped_operation_skip_reason
from usd_optimize_app.operations import get_operation_presentation

THREAD_SHUTDOWN_TIMEOUT_MS = 5_000


class WorkflowController(QObject):
    """Own GUI workflow state without owning the application window layout."""

    status_changed = Signal(str, str)
    runtime_changed = Signal(bool, str)

    def __init__(
        self,
        workflow_panel: WorkflowPanel,
        results_panel: ResultsPanel,
        *,
        preferences: GuiPreferences | None = None,
        environment_status_provider: Callable[[], EnvironmentStatus] = get_environment_status,
        confirm_replacement: Callable[[str, str], bool] | None = None,
        show_error: Callable[[str], None] | None = None,
        show_completion: Callable[[OptimizeResult], None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._workflow_panel = workflow_panel
        self._results_panel = results_panel
        self._preferences = preferences or GuiPreferences()
        self._environment_status_provider = environment_status_provider
        self._confirm_replacement = confirm_replacement or (lambda _title, _message: False)
        self._show_error = show_error or (lambda _message: None)
        self._show_completion = show_completion or (lambda _result: None)
        self._presets = get_gui_workflows()
        self._inspection_controller = StageInspectionController(self)
        self._inspection_controller.scene_completed.connect(self._on_input_inspected)
        self._inspection_controller.diagnostics_completed.connect(
            self._on_input_diagnostics_completed
        )
        self._inspection_controller.diagnostics_failed.connect(self._on_input_diagnostics_failed)
        self._active_job: OptimizeJobThread | None = None
        self._audit_outcome: tuple[str, str] | None = None
        self._environment_usable = False
        self._shutting_down = False
        self._input_dirty = False
        self._last_inspected_input = ""
        self._output_is_auto_generated = True
        self._setting_auto_output = False
        self._run_started_at: float | None = None
        self._job_outcome: tuple[str, str] | None = None
        self._latest_result_summary = "No workflow run yet."
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._update_elapsed_status)
        self._connect_panels()

    @property
    def active_job(self) -> OptimizeJobThread | None:
        """Expose the active worker for shutdown coordination only."""
        return self._active_job

    def start(self, *, restore_session: bool) -> None:
        """Populate controls and inspect the optional restored stage."""
        self._workflow_panel.set_workflows(
            [(preset.display_name, preset.name) for preset in self._presets]
        )
        if restore_session:
            saved_workflow = self._preferences.load_workflow()
            if saved_workflow:
                self._workflow_panel.select_workflow(saved_workflow)
            self._load_saved_paths()
        self.refresh_environment_status()
        self._refresh_presentation()

    def refresh_environment_status(self) -> None:
        """Read runtime status and notify the window shell."""
        status = self._environment_status_provider()
        was_usable = self._environment_usable
        self._environment_usable = status.is_usable
        if status.is_usable:
            details = f"{status.operation_count or 0} operations available"
            self.runtime_changed.emit(True, details)
            inspection = self._inspection_controller.scene_result
            if not was_usable and inspection is not None and not inspection.is_valid:
                self._inspect_input()
        else:
            first_error = status.errors[0] if status.errors else "Unknown environment problem."
            self.runtime_changed.emit(False, first_error)
        self._refresh_presentation()

    def handle_input_edited(self) -> None:
        """Invalidate stage state while source text is being typed."""
        self._results_panel.hide_audit()
        if not self._input_dirty:
            self._inspection_controller.reset()
        self._input_dirty = True
        self._clear_scene_view("Waiting for input confirmation.")
        self._clear_diagnostics_view("Waiting for input confirmation.")
        self._set_status("Input change pending", "neutral")
        self._refresh_presentation()

    def commit_input(self, force: bool) -> None:
        """Commit the selected source, derive output, and start inspection."""
        if self._shutting_down:
            return
        input_text = self._workflow_panel.input_path
        if not force and not self._input_dirty and input_text == self._last_inspected_input:
            return
        self._rebuild_output_from_input()
        self._preferences.save_input_path(input_text)
        self._preferences.save_output_path(self._workflow_panel.output_path)
        self._inspect_input()

    def handle_output_changed(self, output_text: str) -> None:
        """Persist manual output changes and restore automatic output when cleared."""
        if self._shutting_down:
            return
        if not self._setting_auto_output:
            self._output_is_auto_generated = not output_text.strip()
            if self._output_is_auto_generated:
                self._rebuild_output_from_input()
                if self._workflow_panel.output_path:
                    return
        self._preferences.save_output_path(output_text)

    def handle_workflow_changed(self) -> None:
        """Refresh presentation for a newly selected workflow."""
        workflow_name = self._workflow_panel.workflow_name
        if workflow_name:
            self._preferences.save_workflow(workflow_name)
        self._refresh_presentation()

    def handle_scope_changed(self) -> None:
        """Refresh scoped operation disclosure and run settings."""
        self._refresh_presentation()

    def run_job(self) -> None:
        """Confirm replacement if needed and start one optimization worker."""
        preset = self._current_preset()
        input_text = self._workflow_panel.input_path
        if preset is None:
            self._show_error("Choose a workflow.")
            return
        if not input_text:
            self._show_error("Choose an input USD path.")
            return
        output_path = self._effective_output_path()
        confirmed = None
        if output_path is not None and self._workflow_panel.audit_checkbox.isChecked():
            output = output_path.resolve()
            if output == Path(input_text).expanduser().resolve():
                self._show_error("Scene Audit requires a separate output USD. Choose another path.")
                return
            try:
                confirmed = snapshot_destinations(output, *audit_paths(output))
            except OSError as exc:
                self._show_error(str(exc))
                return
            if confirmed and not self._confirm_replacement(
                "Confirm file replacement",
                "Replace these files for the audited run?\n\n" + "\n".join(map(str, confirmed)),
            ):
                return
        elif not self._confirm_output_replacement(preset, Path(input_text)):
            return
        self._preferences.save_input_path(input_text)
        settings = OptimizeJobSettings(
            input_path=Path(input_text),
            output_path=output_path,
            preset_name=preset.name,
            force=bool(confirmed) if confirmed is not None else True,
            write_output=preset.risk != "diagnostic",
            prim_paths=self._results_panel.selected_paths,
        )
        if confirmed is not None:
            self._start_job(settings, confirmed=confirmed)
        else:
            self._start_job(settings)

    def cancel_job(self) -> None:
        """Request cancellation of the active job."""
        if self._active_job is None:
            return
        self._active_job.cancel()
        self._workflow_panel.set_cancelling()
        self._set_status("Cancelling workflow…", "warning")

    def open_output_folder(self) -> None:
        """Open the effective output folder when it exists."""
        output_path = self._effective_output_path()
        folder = output_path.parent if output_path is not None else Path("reports")
        if not folder.exists():
            self._show_error(f"Folder does not exist yet: {folder}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder.resolve())))

    def shutdown(self, timeout_ms: int = THREAD_SHUTDOWN_TIMEOUT_MS) -> bool:
        """Cancel jobs and inspection work before Qt destroys its objects."""
        self._shutting_down = True
        if self._active_job is not None and self._active_job.isRunning():
            self._active_job.cancel()
            if not self._active_job.wait(timeout_ms):
                self._shutting_down = False
                self._set_status("Waiting for workflow cancellation…", "warning")
                return False
        if not self._inspection_controller.shutdown(timeout_ms):
            self._shutting_down = False
            self._set_status("Waiting for stage inspection to finish…", "warning")
            return False
        return True

    def _connect_panels(self) -> None:
        self._workflow_panel.input_edited.connect(self.handle_input_edited)
        self._workflow_panel.input_committed.connect(self.commit_input)
        self._workflow_panel.output_changed.connect(self.handle_output_changed)
        self._workflow_panel.workflow_changed.connect(self.handle_workflow_changed)
        self._workflow_panel.run_requested.connect(self.run_job)
        self._workflow_panel.cancel_requested.connect(self.cancel_job)
        self._workflow_panel.open_output_requested.connect(self.open_output_folder)
        self._results_panel.scope_changed.connect(self.handle_scope_changed)
        self._results_panel.audit_view.prim_requested.connect(self._select_audit_prim)

    def _select_audit_prim(self, path: str) -> None:
        """Select the exact input prim without widening scope on a missing path."""
        panel = self._results_panel
        prim_path = path.partition(".")[0]
        items = QTreeWidgetItemIterator(panel.scene_tree)
        while item := items.value():
            if item.data(0, Qt.ItemDataRole.UserRole) == prim_path:
                panel.scene_filter_edit.clear()
                panel.scene_tree.clearSelection()
                panel.scene_tree.setCurrentItem(item)
                item.setSelected(True)
                panel.show_scene()
                panel.scene_tree.scrollToItem(item)
                panel.scene_tree.setFocus()
                return
            items += 1
        panel.audit_view.set_navigation_message(
            "This prim is absent from the loaded input hierarchy. Selection is unchanged."
        )

    def _load_saved_paths(self) -> None:
        saved_paths = self._preferences.load_paths()
        self._workflow_panel.set_input_path(saved_paths.input_path)
        self._setting_auto_output = True
        self._workflow_panel.set_output_path(saved_paths.output_path)
        self._setting_auto_output = False
        self._output_is_auto_generated = not saved_paths.output_path
        if saved_paths.input_path and saved_paths.output_path:
            self._output_is_auto_generated = saved_paths.output_path == str(
                resolve_default_output_path(Path(saved_paths.input_path))
            )
        if saved_paths.input_path and not saved_paths.output_path:
            self._rebuild_output_from_input()
        if saved_paths.input_path:
            self._inspect_input()

    def _inspect_input(self) -> None:
        input_text = self._workflow_panel.input_path
        self._input_dirty = False
        self._results_panel.hide_audit()
        self._last_inspected_input = input_text
        self._latest_result_summary = "No workflow run yet."
        if not input_text:
            self._inspection_controller.reset()
            self._clear_scene_view("Choose an input USD to inspect its hierarchy.")
            self._clear_diagnostics_view("Choose an input USD to inspect stage statistics.")
            self._refresh_presentation()
            return
        self._clear_diagnostics_view("Inspecting stage statistics…")
        self._inspection_controller.inspect(Path(input_text))
        self._refresh_presentation()

    def _on_input_inspected(self, inspection: InputInspection) -> None:
        if inspection.is_valid:
            self._show_scene_inspection(inspection)
            self._results_panel.show_scene()
        else:
            self._clear_scene_view(inspection.message)
            self._results_panel.show_overview()
        self._refresh_presentation()

    def _on_input_diagnostics_completed(self, result: OptimizeResult) -> None:
        self._render_stage_diagnostics(result)
        self._refresh_presentation()

    def _on_input_diagnostics_failed(self, message: str) -> None:
        self._clear_diagnostics_view(f"Diagnostics unavailable: {message}")
        self._refresh_presentation()

    def _show_scene_inspection(self, inspection: InputInspection) -> None:
        input_name = Path(self._workflow_panel.input_path).name
        prim_label = "prim" if inspection.prim_count == 1 else "prims"
        root_label = "root" if inspection.root_prim_count == 1 else "roots"
        details = [
            f"{inspection.prim_count:,} {prim_label}",
            f"{inspection.root_prim_count or 0} {root_label}",
        ]
        if inspection.authored_reference_count:
            details.append(f"{inspection.authored_reference_count} references")
        if inspection.authored_payload_count:
            details.append(f"{inspection.authored_payload_count} payloads")
        if inspection.scene_graph_truncated:
            details.append("display truncated")
        message = f"{input_name} · {' · '.join(details)}"
        self._results_panel.scene_summary_label.setText(message)
        self._results_panel.scene_summary_label.setToolTip(inspection.message)
        self._results_panel.scene_filter_edit.clear()
        populate_scene_tree(self._results_panel.scene_tree, inspection.scene_graph)

    def _clear_scene_view(self, message: str) -> None:
        self._results_panel.scene_summary_label.setText(message)
        self._results_panel.scene_summary_label.setToolTip(message)
        self._results_panel.scene_filter_edit.clear()
        self._results_panel.scene_tree.clear()

    def _clear_diagnostics_view(self, message: str) -> None:
        self._results_panel.diagnostics_summary_label.setText(message)
        self._results_panel.diagnostics_summary_label.setToolTip(message)
        self._results_panel.diagnostic_table.setRowCount(0)

    def _render_stage_diagnostics(self, result: OptimizeResult) -> bool:
        stats, metrics = stage_diagnostics(result)
        if not stats and metrics.faces is None and metrics.vertices is None:
            return False
        populate_diagnostics_table(self._results_panel.diagnostic_table, stats)
        total = next((stat for stat in stats if stat.prim_type == "Total"), None)
        details = [f"{total.numeric_count:,} prims"] if total is not None else []
        if metrics is not None and metrics.faces is not None:
            details.append(f"{metrics.faces:,} faces")
        if metrics is not None and metrics.vertices is not None:
            details.append(f"{metrics.vertices:,} vertices")
        summary = " · ".join(details) if details else "Stage diagnostics completed."
        self._results_panel.diagnostics_summary_label.setText(summary)
        self._results_panel.diagnostics_summary_label.setToolTip(summary)
        return True

    def _refresh_presentation(self) -> None:
        preset = self._current_preset()
        paths = self._results_panel.selected_paths
        self._update_scope(preset, paths)
        reason = self._run_blocking_reason()
        input_message, input_kind = self._input_presentation(reason)
        running = self._active_job is not None
        job_label = ""
        if running and self._run_started_at is not None:
            job_label = f"Running · {int(monotonic() - self._run_started_at)}s"
        self._workflow_panel.set_form_state(
            WorkflowFormState(
                input_message=input_message,
                input_kind=input_kind,
                run_enabled=reason is None,
                running=running,
                job_label=job_label,
            )
        )
        self._update_workflow_details(preset, bool(paths))
        self._refresh_overview(preset, paths)
        if not running:
            if reason is None:
                if self._inspection_controller.diagnostics_error:
                    self._set_status("Ready to run (stage diagnostics unavailable)", "warning")
                else:
                    self._set_status("Ready to run", "success")
            else:
                kind = (
                    "error"
                    if not self._environment_usable or self._inspection_controller.has_error
                    else "neutral"
                )
                if "Inspecting" in reason or "Press Enter" in reason:
                    kind = "info"
                self._set_status(reason, kind)

    def _update_scope(self, preset: PresetView | None, paths: tuple[str, ...]) -> None:
        if not paths:
            message = "Scope: Entire stage. Select prims to limit the operation."
        elif len(paths) == 1:
            message = f"Scope: {paths[0]} and all descendants"
        else:
            message = f"Scope: {len(paths)} selected prim roots and all descendants"
        skipped_labels: list[str] = []
        if paths and preset is not None:
            skipped_labels = [
                get_operation_presentation(operation_name).label
                for operation_name in preset.operations
                if scoped_operation_skip_reason(operation_name) is not None
            ]
            if skipped_labels:
                message += f" · Skipped to preserve scope: {', '.join(skipped_labels)}"
        self._results_panel.scene_scope_label.setText(message)
        self._results_panel.scene_scope_label.setToolTip(message)
        if not paths:
            self._results_panel.scene_scope_label.setStyleSheet("color: #9e9a91;")
        elif skipped_labels:
            self._results_panel.scene_scope_label.setStyleSheet("color: #d0a05c;")
        else:
            self._results_panel.scene_scope_label.setStyleSheet("color: #e5e1d8;")
        scope_controls_enabled = self._active_job is None
        self._results_panel.scene_tree.setEnabled(scope_controls_enabled)
        self._results_panel.clear_scope_button.setEnabled(bool(paths) and scope_controls_enabled)

    def _update_workflow_details(self, preset: PresetView | None, is_scoped: bool) -> None:
        if preset is None:
            return
        operations: list[tuple[str, str]] = []
        for operation_name in preset.operations:
            presentation = get_operation_presentation(operation_name)
            label = f"{presentation.category} · {presentation.label}"
            tooltip = presentation.description
            skip_reason = scoped_operation_skip_reason(operation_name) if is_scoped else None
            if skip_reason is not None:
                label += " · skipped for selected scope"
                tooltip += f"\n\nSkipped for selected prims: {skip_reason}"
            operations.append((label, tooltip))
        self._workflow_panel.set_workflow_details(
            description=preset.description,
            operations=operations,
            is_diagnostic=preset.risk == "diagnostic",
        )

    def _refresh_overview(self, preset: PresetView | None, paths: tuple[str, ...]) -> None:
        stage = self._results_panel.scene_summary_label.text()
        scope = (
            "Entire stage"
            if not paths
            else (paths[0] if len(paths) == 1 else f"{len(paths)} selected prim roots")
        )
        workflow = preset.display_name if preset is not None else "Choose a workflow"
        self._results_panel.set_overview(
            OverviewState(
                stage=stage,
                scope=scope,
                workflow=workflow,
                latest_result=self._latest_result_summary,
            )
        )

    def _input_presentation(self, reason: str | None) -> tuple[str, str]:
        inspection = self._inspection_controller.scene_result
        if self._input_dirty:
            return "Press Enter or leave the field to inspect.", "info"
        if inspection is not None:
            return inspection.message, "success" if inspection.is_valid else "error"
        if not self._workflow_panel.input_path:
            return "", "neutral"
        if reason and "Inspecting" in reason:
            return "Inspecting stage…", "info"
        return "", "neutral"

    def _run_blocking_reason(self) -> str | None:
        if self._active_job is not None:
            return "A workflow is already running."
        if not self._environment_usable:
            return "Runtime setup is required before running a workflow."
        if self._current_preset() is None:
            return "Choose a workflow."
        if not self._workflow_panel.input_path:
            return "Choose an input USD."
        if self._input_dirty:
            return "Press Enter or leave the input field to inspect."
        return self._inspection_controller.blocking_reason()

    def _rebuild_output_from_input(self) -> None:
        input_text = self._workflow_panel.input_path
        output_text = ""
        if input_text:
            input_path = Path(input_text)
            if input_path.suffix.lower() in SUPPORTED_USD_EXTENSIONS:
                output_text = str(resolve_default_output_path(input_path))
        self._output_is_auto_generated = True
        self._setting_auto_output = True
        self._workflow_panel.set_output_path(output_text)
        self._setting_auto_output = False

    def _effective_output_path(self) -> Path | None:
        preset = self._current_preset()
        if preset is not None and preset.risk == "diagnostic":
            return None
        if self._workflow_panel.output_path:
            return Path(self._workflow_panel.output_path).expanduser()
        if not self._workflow_panel.input_path:
            return None
        return resolve_default_output_path(Path(self._workflow_panel.input_path))

    def _confirm_output_replacement(self, preset: PresetView, input_path: Path) -> bool:
        if preset.risk == "diagnostic":
            return True
        output_path = self._effective_output_path()
        if output_path is None or not output_path.exists():
            return True
        resolved_input = input_path.expanduser().resolve()
        resolved_output = output_path.expanduser().resolve()
        if resolved_input == resolved_output:
            return self._confirm_replacement(
                "Confirm source replacement",
                "The output is the source USD. Continuing permanently replaces the source file.",
            )
        return self._confirm_replacement(
            "Confirm output replacement", f"Replace the existing output file?\n\n{resolved_output}"
        )

    def _start_job(
        self, settings: OptimizeJobSettings, *, confirmed: DestinationSnapshot | None = None
    ) -> None:
        self._results_panel.clear_log()
        self._latest_result_summary = "Running…"
        self._audit_outcome = None
        self._results_panel.hide_audit()
        self._active_job = OptimizeJobThread(settings, audit_snapshot=confirmed)
        self._active_job.audit_completed.connect(self._on_audit_completed)
        self._active_job.audit_failed.connect(self._on_audit_failed)
        self._run_started_at = monotonic()
        self._job_outcome = None
        self._active_job.output_received.connect(
            lambda text: append_log_text(self._results_panel.log_edit, text)
        )
        self._active_job.succeeded.connect(
            lambda result: self._on_job_succeeded(result, write_output=settings.write_output)
        )
        self._active_job.failed.connect(self._on_job_failed)
        self._active_job.finished.connect(self._on_thread_finished)
        self._active_job.finished.connect(self._active_job.deleteLater)
        self._elapsed_timer.start()
        self._refresh_presentation()
        self._results_panel.show_overview(expand=True)
        self._set_status("Workflow running…", "info")
        self._active_job.start()

    def _on_audit_completed(self, comparison: AuditComparison) -> None:
        self._results_panel.audit_view.set_comparison(comparison)
        self._audit_outcome = (
            ("Audit passed", "success") if comparison.passed else ("Audit failed", "error")
        )

    def _on_audit_failed(self, message: str) -> None:
        self._results_panel.audit_view.set_error(message)
        self._audit_outcome = ("Audit incomplete", "warning")
        append_log_text(self._results_panel.log_edit, f"\nAudit incomplete: {message}\n")

    def _on_job_succeeded(self, result: OptimizeResult, *, write_output: bool = True) -> None:
        if self._audit_outcome is None:
            append_log_text(self._results_panel.log_edit, "\nFinished successfully.\n")
        if not write_output:
            self._show_diagnostics(result)
            return
        self._latest_result_summary = self._format_write_result_summary(result)
        if self._audit_outcome is not None:
            status, kind = self._audit_outcome
            self._latest_result_summary += f" · {status}"
            self._job_outcome = (f"Optimized copy saved · {status}", kind)
            self._refresh_presentation()
            self._results_panel.show_audit()
            return
        self._job_outcome = ("Optimized copy completed", "success")
        self._results_panel.show_overview(expand=True)
        self._refresh_presentation()
        self._show_completion(result)

    def _show_diagnostics(self, result: OptimizeResult) -> None:
        stats = self._render_stage_diagnostics(result)
        analyses = [row for row in result.operation_results if row.get("operation") != "printStats"]
        if analyses:
            self._results_panel.analysis_edit.setPlainText(format_analysis_results(analyses))
            self._results_panel.set_analysis_visible(True)
            completion_message = "Analysis complete"
        elif stats:
            completion_message = "Diagnostics complete"
        else:
            completion_message = "Workflow complete"
        self._latest_result_summary = f"{completion_message} in {result.duration_seconds:.1f}s"
        self._job_outcome = (completion_message, "success")
        self._refresh_presentation()
        self._results_panel.show_overview(expand=True)

    def _on_job_failed(self, message: str) -> None:
        if message == "Optimization cancelled.":
            append_log_text(self._results_panel.log_edit, "\nCancelled.\n")
            self._latest_result_summary = "Cancelled."
            self._job_outcome = ("Workflow cancelled", "warning")
        else:
            append_log_text(self._results_panel.log_edit, f"\nFailed: {message}\n")
            first_line = message.partition("\n")[0] or "Unknown error"
            self._latest_result_summary = f"Failed: {first_line}"
            self._job_outcome = ("Workflow failed", "error")
            self._show_error(message)
        self._refresh_presentation()
        self._set_status(*self._job_outcome)
        self._results_panel.show_overview(expand=True)

    @staticmethod
    def _format_write_result_summary(result: OptimizeResult) -> str:
        parts = [f"Saved {result.output_path.name} in {result.duration_seconds:.1f}s"]
        if result.input_size_bytes is not None and result.output_size_bytes is not None:
            before = format_file_size(result.input_size_bytes)
            after = format_file_size(result.output_size_bytes)
            delta = ""
            if result.input_size_bytes > 0:
                pct = (result.output_size_bytes - result.input_size_bytes) / result.input_size_bytes
                delta = f" ({pct * 100:+.1f}%)"
            parts.append(f"{before} → {after}{delta}")
        if result.warnings:
            warning_label = "warning" if len(result.warnings) == 1 else "warnings"
            parts.append(f"{len(result.warnings)} {warning_label}")
        return " · ".join(parts)

    def _on_thread_finished(self) -> None:
        self._elapsed_timer.stop()
        self._run_started_at = None
        self._active_job = None
        self._refresh_presentation()
        if self._job_outcome is not None:
            self._set_status(*self._job_outcome)
        self._job_outcome = None

    def _update_elapsed_status(self) -> None:
        if self._run_started_at is not None:
            self._workflow_panel.set_elapsed_seconds(int(monotonic() - self._run_started_at))

    def _current_preset(self) -> PresetView | None:
        name = self._workflow_panel.workflow_name
        return next((preset for preset in self._presets if preset.name == name), None)

    def _set_status(self, message: str, kind: str) -> None:
        self.status_changed.emit(message, kind)
