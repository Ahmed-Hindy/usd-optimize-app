"""Scene Audit workflows, comparison filters and explicit selection."""

from pathlib import Path

import pytest

from usd_optimize_app.audit_results import AuditComparison, AuditFinding, audit_paths
from usd_optimize_app.backend import InputInspection, SceneGraphNode
from usd_optimize_app.models import OptimizeResult


@pytest.fixture
def comparison(tmp_path: Path) -> AuditComparison:
    return AuditComparison(
        new=1,
        fixed=1,
        unchanged=1,
        findings=(
            AuditFinding("new", "error", "broken", "Failed check", "/New", 2),
            AuditFinding("fixed", "warning", "kind", "Kind mismatch", "/Hero.visibility", 1),
            AuditFinding("unchanged", "info", "asset", "Missing file", "", 1, "tex/sky.png"),
        ),
        passed=False,
        report_path=tmp_path / "copy.audit.json",
    )


def test_filter_and_select_without_changing_scope_on_missing_prims(window, comparison):
    window._set_runtime_state(True, "Ready")
    panel = window._results_panel
    window._controller._inspection_controller.scene_completed.emit(
        InputInspection(
            True,
            "Loaded",
            2,
            prim_count=2,
            scene_graph=tuple(
                SceneGraphNode(name=name, path=f"/{name}", type_name="Mesh")
                for name in ("Hero", "Props")
            ),
        )
    )
    panel.scene_tree.topLevelItem(1).setSelected(True)
    panel.scene_filter_edit.setText("Props")
    view = panel.audit_view
    view.set_comparison(comparison)
    panel.show_audit()
    assert view.table.rowCount() == 3
    assert "2 occurrences" in view.details.toPlainText()
    view.select_button.click()
    assert "unchanged" in view.navigation_message.text()
    assert panel.selected_paths == ("/Props",)
    view.change_filter.setCurrentText("Fixed")
    view.severity_filter.setCurrentText("Error")
    assert view.table.rowCount() == 0
    assert not view.select_button.isEnabled()
    assert "No matching findings" in view.details.toPlainText()
    view.severity_filter.setCurrentText("Warning")
    assert view.table.rowCount() == 1
    assert panel.selected_paths == ("/Props",)
    view.select_button.click()
    assert panel.selected_paths == ("/Hero",)
    assert not panel.scene_filter_edit.text()
    assert panel.tabs.currentWidget() == panel.scene_tab
    view.set_comparison(comparison)
    assert view.table.rowCount() == 3
    view.table.setCurrentCell(2, 0)
    assert view.table.item(2, 2).text() == "tex/sky.png"
    assert "tex/sky.png" in view.details.toPlainText()
    assert not view.select_button.isEnabled()


@pytest.mark.parametrize("incomplete", [False, True])
def test_saved_copy_keeps_audit_failure_visible(window, comparison, incomplete, monkeypatch):
    controller = window._controller
    panel = window._results_panel
    monkeypatch.setattr(
        controller, "_show_completion", lambda _: pytest.fail("Unexpected success popup")
    )
    if incomplete:
        controller._on_audit_failed("Output audit cancelled.")
        assert "cancelled" in panel.audit_view.details.toPlainText()
        assert panel.audit_view.table.isHidden()
    else:
        controller._on_audit_completed(comparison)
    result = OptimizeResult(Path("a.usda"), Path("copy.usda"), "safe_publish", True, 0.2, [])
    controller._on_job_succeeded(result)
    controller._on_thread_finished()
    assert panel.tabs.currentWidget() == panel.audit_view
    expected = "Audit incomplete" if incomplete else "Audit failed"
    assert expected in window._status_message_label.text()
    assert expected in panel.overview_result_value.text()
    assert "Saved copy.usda" in panel.overview_result_value.text()
    controller.handle_input_edited()
    assert not panel.tabs.isTabVisible(panel.audit_tab_index)


def test_audit_requires_copy_and_checks_sidecars(window, tmp_path, monkeypatch):
    workflow = window._workflow_panel
    controller = window._controller
    assert not workflow.audit_checkbox.isChecked()
    workflow.audit_checkbox.setChecked(True)
    source = tmp_path / "asset.usda"
    workflow.set_input_path(str(source))
    workflow.set_output_path(str(source))
    errors = []
    prompts = []
    monkeypatch.setattr(controller, "_show_error", errors.append)
    monkeypatch.setattr(controller, "_start_job", lambda _: pytest.fail("Unexpected job"))
    monkeypatch.setattr(controller, "_confirm_replacement", lambda title, msg: prompts.append(msg))
    controller.run_job()
    assert "separate output USD" in errors[0]
    output = tmp_path / "copy.usda"
    workflow.set_output_path(str(output))
    for path in audit_paths(output):
        path.touch()
    controller.run_job()
    assert len(prompts) == 1
    assert all(str(path) in prompts[0] for path in audit_paths(output))
    workflow.workflow_combo.setCurrentIndex(workflow.workflow_combo.findData("find_overlaps"))
    assert workflow.audit_box.isHidden()
    assert not workflow.audit_checkbox.isEnabled()


def test_audited_copy_only_forces_confirmed_files(window, tmp_path, monkeypatch):
    workflow = window._workflow_panel
    controller = window._controller
    workflow.audit_checkbox.setChecked(True)
    workflow.set_input_path(str(tmp_path / "source.usda"))
    output = tmp_path / "copy.usda"
    workflow.set_output_path(str(output))
    jobs = []
    monkeypatch.setattr(
        controller,
        "_start_job",
        lambda settings, confirmed: jobs.append((settings.force, set(confirmed))),
    )
    monkeypatch.setattr(controller, "_confirm_replacement", lambda *_: True)
    controller.run_job()
    report = audit_paths(output)[1]
    report.touch()
    controller.run_job()
    assert jobs == [(False, set()), (True, {report})]
