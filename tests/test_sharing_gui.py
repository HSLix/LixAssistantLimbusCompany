"""覆盖直接导出、四 Tab 红点、Asset 冲突、可选页面 Review 和统一提交。

项目根目录运行：QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_sharing_gui.py
"""

from types import SimpleNamespace
from datetime import datetime
import json
import os
from shutil import copytree
import stat
import threading
import time

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QWidget, QMessageBox

from lalc.application import ApplicationService
from lalc.i18n import install_translations
from lalc.manifest import ManifestManager
from lalc.sharing import SharingPackage, build_export, catalog, save_package, sharing_activity
from lalc.sharing_gui import ExportDialog, ImportDialog, ResourceImportDialog, tree_items
from test_page_drafts import SOURCE
from test_sharing import source, put_asset, png
from test_user_pages import app


@pytest.fixture
def window(tmp_path, app):
    install_translations(app, "en_US")
    widget = QWidget()
    widget.service = ApplicationService(tmp_path / "target")
    widget.host = SimpleNamespace(manager=widget.service.manifest_manager)
    widget.jobs, widget.closing = [], False
    widget.clean_details = lambda text: text
    yield widget
    widget.service.shutdown()
    widget.close()
    app.processEvents()


def wait_for_export(predicate):
    deadline = time.monotonic() + 5
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
        time.sleep(.005)  # Windows 下让后台 Python 目录读取线程有机会取得 GIL。
    assert predicate()


def load_export(dialog, *kinds):
    dialog.show()
    wait_for_export(lambda: {"workflow", "assets"} <= dialog.selectors.keys())
    for kind in kinds:
        dialog.select_tabs.setCurrentItem(kind)
        wait_for_export(lambda: kind in dialog.selectors or dialog.catalog_panels[kind][2].isVisible())
        assert kind in dialog.selectors, dialog.catalog_panels[kind][1].text()


def make_package(source, tmp_path, *, pages_only=False, valid_page=False):
    manager, _ = source
    objects = build_export(manager, {"pages": ["sample.py"]} if pages_only else catalog(manager))
    if valid_page:
        next(obj for obj in objects if obj["kind"] == "pages")["files"]["page.py"] = SOURCE.encode()
    path = tmp_path / "shared.zip"
    save_package(objects, path)
    return SharingPackage(path)


def visit_all(dialog):
    for kind in ("workflow", "assets", "pages", "history"):
        dialog.tabs.setCurrentItem(kind)
    dialog.trust.setChecked(True)


@pytest.mark.parametrize("action", ["details", "import", "restart"])
def test_official_download_uses_summary_then_details_or_quick_import(window, source, tmp_path, monkeypatch, action):
    from hashlib import sha256
    from lalc.default_resources import export_default_resources, viewed_resource_packages
    from lalc.framework_update import ResourceRelease
    from lalc.sharing_gui import open_sharing
    from lalc.user_pages import UserSettings

    manager, marker = source
    path = tmp_path / "official.zip"
    (manager.data_root / "pages/mirror.py").write_text('PAGE_ID = "mirror.settings"\n', encoding="utf-8")
    UserSettings(manager.data_root).save("pages", "mirror.settings", {
        "shop_gifts": {"preferences": {"old": "avoid", "new": "prefer"}},
        "star_levels": {"new": 2},
    })
    assert export_default_resources(manager.data_root, path)["page_settings"] == 1
    name = "default-resources-20261123T143000Z.zip"
    exported = datetime.fromisoformat("2026-11-23T14:30:00Z")
    payload = path.read_bytes()
    resource = ResourceRelease(name, "https://example.test/package",
                               sha256(payload).hexdigest(), len(payload), datetime.fromisoformat("2026-11-24T14:30:00Z"),
                               exported)
    def download(item, target, *, root):
        assert item == resource and root == window.service.data_root
        target.write_bytes(payload)

    monkeypatch.setattr("lalc.framework_update.download_resource", download)
    local = {"shop_gifts": {"preferences": {"old": "prefer"}}}
    store = UserSettings(window.service.data_root)
    store.save("pages", "mirror.settings", local)
    seen = []
    monkeypatch.setattr(ImportDialog, "exec", lambda dialog: seen.append(dialog.package.path))
    if action == "details":
        monkeypatch.setattr(ResourceImportDialog, "exec", lambda dialog: QDialog.DialogCode.Accepted)
    else:
        staged = []
        def submit(dialog):
            assert dialog.commit.text() == "Import and install extension pages"
            assert dialog.commit.isEnabled()
            staged.append(dialog.package.root)
            dialog.submit()
            return QDialog.DialogCode.Rejected
        monkeypatch.setattr(ResourceImportDialog, "exec", submit)
        monkeypatch.setattr(QMessageBox, "question", lambda *args: pytest.fail("快捷导入不重复询问"))
        exec_message = QMessageBox.exec
        def choose_restart(dialog):
            buttons = {button.text(): button for button in dialog.buttons()}
            assert set(buttons) == {"Restart now", "Restart later"}
            assert dialog.defaultButton() is buttons["Restart later"]
            choice = "Restart now" if action == "restart" else "Restart later"
            QTimer.singleShot(0, buttons[choice].click)
            return exec_message(dialog)
        monkeypatch.setattr(QMessageBox, "exec", choose_restart)
        monkeypatch.setattr(QMessageBox, "warning", lambda *args: pytest.fail(args[-1]))
        window.imported_page_settings = lambda ids: seen.append(ids)
        def request_reload():
            assert not window.service.state["activity"]
            assert all(not path.exists() for path in staged)
            seen.append("restart")
        window.coordinator = SimpleNamespace(request_reload=request_reload)
        put_asset(window.service.data_root, "ui", png("blue"))
        copytree(manager.manifests_dir, window.host.manager.manifests_dir, dirs_exist_ok=True)
        manifest_file, = manager.manifests_dir.glob("*.json")
        manifest_path = window.host.manager.manifests_dir / manifest_file.name
        original_manifest = manifest_path.read_bytes()
    open_sharing(window, exporting=False, resource=resource)
    assert "20261123T143000Z" in viewed_resource_packages(window.service.data_root)
    if action == "details":
        assert len(seen) == 1 and not seen[0].exists()
        assert not (window.service.data_root / "assets").exists()
        assert UserSettings(window.service.data_root).value["pages"]["mirror.settings"] == local
    else:
        assert seen == (["restart"] if action == "restart" else [])
        assert (window.service.data_root / "pages/mirror/page.py").is_file()
        assert not marker.exists()
        assert [path.read_bytes() for path in (window.service.data_root / "assets/ui").glob("*.png")] == [png("red")]
        assert manifest_path.read_bytes() == original_manifest
        assert len(list(window.host.manager.manifests_dir.glob("*.json"))) == 2
        assert UserSettings(window.service.data_root).value["pages"]["mirror.settings"] == local


def test_export_defaults_and_direct_save(window, source, tmp_path, monkeypatch):
    window.host.manager = source[0]
    dialog = ExportDialog(window)
    try:
        load_export(dialog)
        assert dialog.select_tabs.currentRouteKey() == "workflow"
        assert set(dialog.selectors) == {"workflow", "assets"}
        selected = dialog.selection()
        assert set(selected["assets"]) == {"ui", "ui/child"}
        assert not selected["history"] and not selected["pages"]
        assert not hasattr(dialog, "review")
        path = tmp_path / "export.zip"
        def choose_save(_, title, suggestion, filters):
            import re
            assert re.fullmatch(r"lalc-sharing-\d{8}-\d{6}-\d{3}\.zip", suggestion)
            return str(path), "ZIP"
        monkeypatch.setattr("lalc.sharing_gui.QFileDialog.getSaveFileName", choose_save)
        dialog.advance()
        if os.name != 'nt':
            sibling = tmp_path / "ordinary-file"
            sibling.write_bytes(b"ordinary")
            assert stat.S_IMODE(path.stat().st_mode) == stat.S_IMODE(sibling.stat().st_mode)
        package = SharingPackage(path)
        try:
            assert len(package.objects) == 2
        finally:
            package.close()
    finally:
        dialog.close()



def test_export_cancel_does_not_prepare_snapshot(window, source, monkeypatch):
    window.host.manager = source[0]
    dialog = ExportDialog(window)
    load_export(dialog)
    monkeypatch.setattr("lalc.sharing_gui.QFileDialog.getSaveFileName", lambda *args: ("", ""))
    def unexpected(*args):
        pytest.fail("取消保存不应准备快照")
    monkeypatch.setattr("lalc.sharing_gui.build_export", unexpected)
    dialog.advance()
    assert dialog.result() == 0
    dialog.close()

def test_export_required_failure_can_retry_and_optional_failure_keeps_save(window, source, monkeypatch):
    from lalc import sharing_gui

    window.host.manager = source[0]
    calls = []
    read = sharing_gui.read_export_kind

    def fail_once(manager, kind):
        calls.append(kind)
        if kind in {"assets", "history"} and calls.count(kind) == 1:
            raise OSError("inventory unavailable")
        return read(manager, kind)

    monkeypatch.setattr(sharing_gui, "read_export_kind", fail_once)
    dialog = ExportDialog(window)
    try:
        dialog.show()
        _, asset_status, asset_retry = dialog.catalog_panels["assets"]
        wait_for_export(lambda: not asset_retry.isHidden())
        assert calls == ["workflow", "assets"]
        assert not dialog.next.isEnabled()
        assert "inventory unavailable" in asset_status.text()
        dialog.select_tabs.setCurrentItem("assets")
        assert not asset_retry.isHidden()
        asset_retry.click()
        wait_for_export(dialog.next.isEnabled)
        dialog.select_tabs.setCurrentItem("history")
        _, _, history_retry = dialog.catalog_panels["history"]
        wait_for_export(lambda: not history_retry.isHidden())
        assert dialog.next.isEnabled()
        assert dialog.selection()["history"] == []
    finally:
        dialog.close()


def test_cancelled_export_waits_for_reader_before_unlocking_and_reopening(window, source, monkeypatch):
    from lalc import sharing_gui

    window.host.manager = source[0]
    started, release = threading.Event(), threading.Event()
    read = sharing_gui.read_export_kind
    reads, observations = [], []

    def slow_first(manager, kind):
        reads.append(kind)
        if len(reads) == 1:
            started.set()
            release.wait(5)
        return read(manager, kind)

    monkeypatch.setattr(sharing_gui, "read_export_kind", slow_first)

    deadline = time.monotonic() + 3

    def cancel():
        dialog = window.findChild(ExportDialog)
        if not started.is_set() and time.monotonic() < deadline:
            QTimer.singleShot(10, cancel)
            return
        dialog.reject()
        observations.append((started.is_set(), dialog.isVisible(), window.service.status["activity"]))
        release.set()

    QTimer.singleShot(0, cancel)
    sharing_gui.open_sharing(window, exporting=True)
    assert observations == [(True, True, "Sharing")]
    assert reads == ["workflow"]
    assert window.service.status["activity"] is None
    reopened = ExportDialog(window)
    try:
        load_export(reopened)
        assert reopened.next.isEnabled()
        assert reads == ["workflow", "workflow", "assets"]
    finally:
        reopened.close()



def test_tabs_view_state_asset_conflicts_and_recheck_are_independent(window, source, tmp_path):
    put_asset(window.service.data_root, "ui", png("yellow"))
    package = make_package(source, tmp_path)
    dialog = ImportDialog(window, package)
    try:
        assert dialog.viewed == {"workflow"}
        assert not dialog.tabs.items["workflow"].text().endswith("🔴")
        assert dialog.tabs.items["history"].text().endswith("🔴")
        dialog.trust.setChecked(True)
        assert not dialog.commit.isEnabled()
        visit_all(dialog)
        assert not dialog.commit.isEnabled()
        dialog.set_kind_selected("assets", False)
        assert dialog.commit.isEnabled()
        dialog.set_kind_selected("assets", True)
        assert not dialog.commit.isEnabled()
        dialog.asset_action("skip")
        assert dialog.commit.isEnabled()
        assert not dialog.reviewed
        leaf = next(item for item in tree_items(dialog.assets) if item.data(0, 256) == "ui")
        dialog.assets.setCurrentItem(leaf)
        assert not dialog.asset_more.isChecked()
        assert "changed files" in dialog.asset_summary.text()
        assert [leaf.text(column) for column in range(3)] == ["ui", "Modified", "Skip"]
        assert "New · " in dialog.asset_changes.toPlainText()
        assert "Removed · " in dialog.asset_changes.toPlainText()
        viewed = set(dialog.viewed)
        dialog.recheck()
        assert dialog.viewed == viewed and dialog.asset_actions
        put_asset(window.service.data_root, "ui", png("purple"))
        dialog.recheck()
        assert not dialog.asset_actions and not dialog.commit.isEnabled()
    finally:
        dialog.close()
        package.close()


def test_import_change_columns_filter_and_full_name(window, source, tmp_path):
    manager, _ = source
    identity = "ui/a-very-long-asset-group-name-that-cannot-fit-in-the-left-pane"
    put_asset(manager.data_root, identity, png("red"))
    put_asset(window.service.data_root, identity, png("red"))
    put_asset(window.service.data_root, "ui", png("red"))
    package = make_package(source, tmp_path)
    dialog = ImportDialog(window, package)
    try:
        dialog.visit("assets")
        leaf = next(item for item in tree_items(dialog.assets) if item.data(0, 256) == identity)
        parent = leaf.parent()
        same_numbers = {dialog.number("assets", name) for name in (identity, "ui")}
        assert dialog.changes_only.isChecked() and leaf.isHidden()
        assert not same_numbers & dialog.selected
        assert not parent.isHidden() and parent.text(1) == ""
        dialog.set_kind_selected("assets", False)
        dialog.assets.setCurrentItem(parent)
        QTest.keyClick(dialog.assets, Qt.Key.Key_Space)
        assert dialog.number("assets", "ui/child") in dialog.selected
        assert not same_numbers & dialog.selected
        dialog.set_kind_selected("assets", True)
        assert not same_numbers & dialog.selected
        dialog.changes_only.setChecked(False)
        dialog.assets.setCurrentItem(leaf)
        assert leaf.text(1) == "Same content"
        assert leaf.text(2) == "Not selected"
        assert leaf.toolTip(0) == identity
        assert identity in dialog.asset_summary.text()
        leaf.setCheckState(0, Qt.CheckState.Checked)
        selected = set(dialog.selected)
        dialog.changes_only.setChecked(True)
        assert leaf.isHidden() and dialog.selected == selected
        assert identity not in dialog.asset_summary.text()
        dialog.set_kind_selected("assets", False)
        assert not same_numbers & dialog.selected
    finally:
        dialog.close()
        package.close()


def test_same_page_stays_out_of_default_install(window, source, tmp_path, monkeypatch):
    manager, _ = source
    pages = manager.data_root / "pages"
    copytree(pages / "sample", window.service.data_root / "pages/sample")
    new_page = pages / "new"
    new_page.mkdir()
    (new_page / "page.py").write_text('PAGE_ID = "new.page"\nPAGE_NAME = "New page"\n', encoding="utf-8")
    path = tmp_path / "pages.zip"
    save_package(build_export(manager, {"pages": ["sample.py", "new.py"]}), path)
    package = SharingPackage(path)
    dialog = ImportDialog(window, package)
    prompts = []
    try:
        same_number = dialog.number("pages", "sample.py")
        same = next(item for item in tree_items(dialog.pages) if item.data(0, 256) == same_number)
        assert same.isHidden() and same_number not in dialog.selected
        assert dialog.selection_counts["pages"].text() == "1/2 selected"
        assert dialog.change_counts["Same content"].text() == "Same content  1"
        dialog.set_kind_selected("pages", True)
        assert same_number not in dialog.selected

        dialog.changes_only.setChecked(False)
        assert not same.isHidden() and same.checkState(0) == Qt.CheckState.Unchecked
        same.setCheckState(0, Qt.CheckState.Checked)
        dialog.recheck()
        assert not dialog.changes_only.isChecked() and same_number in dialog.selected
        same.setCheckState(0, Qt.CheckState.Unchecked)

        def confirm(parent, title, message, *args):
            prompts.append(message)
            return QMessageBox.StandardButton.Yes

        dialog.trust.setChecked(True)
        monkeypatch.setattr(QMessageBox, "question", confirm)
        monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)
        dialog.submit()
        assert len(prompts) == 1 and "new.py" in prompts[0] and "sample.py" not in prompts[0]
        assert [entry["id"] for entry in dialog.result_data["completed"]] == ["new.py"]

        reopened = ImportDialog(window, package)
        try:
            assert reopened.changes_only.isChecked()
            assert not reopened.selected and all(item.isHidden() for item in tree_items(reopened.pages))
            assert reopened.selection_counts["pages"].text() == "0/2 selected"
            reopened.trust.setChecked(True)
            assert not reopened.commit.isEnabled()
        finally:
            reopened.close()
    finally:
        dialog.close()
        package.close()


def test_unreviewed_confirmation_cancel_then_explicit_install(window, source, tmp_path, monkeypatch):
    package = make_package(source, tmp_path, pages_only=True)
    dialog = ImportDialog(window, package)
    prompts = []
    try:
        dialog.trust.setChecked(True)
        assert dialog.commit.isEnabled() and not dialog.reviewed
        def decline(parent, title, message, *args):
            prompts.append(message)
            return QMessageBox.StandardButton.No
        monkeypatch.setattr(QMessageBox, "question", decline)
        dialog.submit()
        assert "sample.py" in prompts[0]
        assert not (window.service.data_root / "pages").exists()
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
        monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)
        dialog.submit()
        assert dialog.result_data["failed"] is None
        assert (window.service.data_root / "pages/sample/page.py").exists()
        assert not source[1].exists()
    finally:
        dialog.close()
        package.close()


def test_review_approval_does_not_install_until_import_selected(window, source, tmp_path, monkeypatch, app):
    package = make_package(source, tmp_path, pages_only=True, valid_page=True)
    dialog = ImportDialog(window, package)
    try:
        def approve(preview):
            preview.show()
            app.processEvents()
            preview.install_button.click()
            app.processEvents()
            return 0
        monkeypatch.setattr("lalc.page_preview.PagePreviewDialog.exec", approve)
        monkeypatch.setattr("lalc.developer_session.DeveloperSession.__init__", lambda *args, **kwargs: pytest.fail("Sharing 不应创建 Session"))
        dialog.open_page_review()
        assert dialog.reviewed and not (window.service.data_root / "pages").exists()
        dialog.trust.setChecked(True)
        monkeypatch.setattr(QMessageBox, "question", lambda *args: pytest.fail("已 Review 页面不应提示未 Review"))
        monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)
        dialog.submit()
        assert dialog.result_data["failed"] is None
        assert (window.service.data_root / "pages/sample/page.py").read_text(encoding="utf-8") == SOURCE
    finally:
        dialog.close()
        package.close()


def test_sharing_activity_blocks_runs_and_competing_activities(window):
    with sharing_activity(window.service):
        assert window.service.state["activity"] == "Sharing"
        with pytest.raises(Exception, match="活动"):
            with window.service.activity("Agent"):
                pytest.fail("不应取得第二个活动")
    assert window.service.state["activity"] is None


def test_failed_review_blocks_submit_and_is_not_treated_as_unreviewed(window, source, tmp_path, app):
    package = make_package(source, tmp_path, pages_only=True)
    dialog = ImportDialog(window, package)
    try:
        dialog.trust.setChecked(True)
        assert dialog.commit.isEnabled()
        dialog.open_page_review()
        app.processEvents()
        assert dialog.review_failed and not dialog.reviewed
        assert not dialog.commit.isEnabled()
        assert not (window.service.data_root / "pages").exists()
        dialog.recheck()
        assert not dialog.commit.isEnabled()
    finally:
        dialog.close()
        package.close()


def test_uuid_conflict_popup_names_original_and_confirmed_new_uuid(window, source, tmp_path, monkeypatch):
    manager, _ = source
    identity = catalog(manager)["workflow"][0]
    path = tmp_path / "workflow.zip"
    save_package(build_export(manager, {"workflow": [identity]}), path)
    package = SharingPackage(path)
    window.host.manager = manager
    dialog = ImportDialog(window, package)
    prompts = []
    try:
        new_id = dialog.checks[0]["manifest_id"]
        dialog.trust.setChecked(True)
        def decline(parent, title, text, *args):
            prompts.append(text)
            return QMessageBox.StandardButton.No
        monkeypatch.setattr(QMessageBox, "question", decline)
        dialog.submit()
        assert identity in prompts[0] and new_id in prompts[0]
        assert not (manager.manifests_dir / f"{new_id}.json").exists()
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
        monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
        dialog.submit()
        assert dialog.result_data["completed"][0]["manifest_id"] == new_id
        assert (manager.manifests_dir / f"{identity}.json").exists()
    finally:
        dialog.close()
        package.close()


def test_progress_worker_keeps_gui_responsive_across_repeated_hidden_parent_tasks(window, app):
    import time
    from PySide6.QtCore import QTimer
    from lalc.sharing_gui import sharing_task
    from lalc.file_content import checkpoint
    events = []
    timer = QTimer()
    timer.timeout.connect(lambda: events.append(True))
    timer.start(2)
    previous = app.quitOnLastWindowClosed()
    app.setQuitOnLastWindowClosed(True)
    try:
        for expected in range(3):
            def work():
                until = time.monotonic() + .03
                while time.monotonic() < until:
                    checkpoint()
                    time.sleep(.001)
                return expected
            assert sharing_task(window, work) == expected
        assert events and app.quitOnLastWindowClosed()
    finally:
        timer.stop()
        app.setQuitOnLastWindowClosed(previous)


def test_progress_cancel_waits_for_worker_checkpoint(window, app):
    import time
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from lalc.sharing_gui import sharing_task
    from lalc.file_content import checkpoint
    stopped = []
    def work():
        try:
            until = time.monotonic() + 2
            while time.monotonic() < until:
                checkpoint()
                time.sleep(.001)
        finally:
            stopped.append(True)
    QTimer.singleShot(10, lambda: QApplication.activeModalWidget().reject())
    with pytest.raises(InterruptedError):
        sharing_task(window, work)
    assert stopped


def test_unknown_disk_space_requires_explicit_continuation(window, monkeypatch):
    from lalc.file_content import require_disk
    from lalc.sharing_gui import sharing_task
    def unavailable(path):
        raise OSError("unknown disk")
    monkeypatch.setattr("lalc.file_content.shutil.disk_usage", unavailable)
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: asked.append(args[2]) or QMessageBox.StandardButton.Yes)
    assert sharing_task(window, lambda: require_disk([(window.service.data_root, 1)])) is None
    assert asked and window.allow_unknown_space


def test_skill_import_defaults_and_asset_tree_depth(window, source, tmp_path):
    from lalc.sharing_gui import asset_tree
    manager, _ = source
    folder = manager.data_root / 'skills/custom'
    folder.mkdir(parents=True)
    (folder / 'SKILL.md').write_text('guidance', encoding="utf-8")
    path = tmp_path / 'skill.zip'
    save_package(build_export(manager, {'skills': ['custom']}), path)
    package = SharingPackage(path)
    dialog = ImportDialog(window, package)
    try:
        assert not dialog.selected
        dialog.trust.setChecked(True)
        dialog.set_kind_selected('skills', True)
        assert dialog.commit.isEnabled()
        assert dialog.skills.topLevelItem(0).checkState(0).value == 2
    finally:
        dialog.close()
        package.close()
    tree = asset_tree(['ui', 'ui/child', 'ui/child/deep'])
    try:
        items = list(tree_items(tree))
        assert [item.text(0) for item in items] == ['ui', 'child', 'deep']
        assert items[0].isExpanded() and not items[1].isExpanded()
        items[0].setCheckState(0, Qt.CheckState.Unchecked)
        assert all(item.checkState(0).value == 0 for item in items)
    finally:
        tree.close()


@pytest.mark.parametrize("additional", ["", "版本附加说明"])
def test_export_labels_keep_ids_and_match_session_history_order(window, source, additional):
    from lalc.agent_repair import RepairLog
    manager, _ = source
    window.host.manager = manager
    manifest_id = catalog(manager)["workflow"][0]
    manifest_path = manager.manifests_dir / f"{manifest_id}.json"
    metadata = json.loads(manifest_path.read_text(encoding="utf-8"))
    if additional:
        metadata["AdditionalMessage"] = additional
    manifest_path.write_text(json.dumps(metadata), encoding="utf-8")
    os.utime(manifest_path, (100, 100))
    root = manager.data_root
    sessions = []
    # UUID 字典序与活动顺序相反，防止排序回退后测试仍通过。
    for identity, title, stamp in (("ffffffff-ffff-4fff-8fff-ffffffffffff", "最近会话", 300),
                                    ("00000000-0000-4000-8000-000000000000", None, 200)):
        path = root / "developer-sessions" / identity
        path.mkdir()
        (path / "session.json").write_text(json.dumps({"title": title} if title else {}), encoding="utf-8")
        log = RepairLog(root, path=path / "log")
        log.record({"type": "session_message", "message": {"role": "user", "content": [
            {"type": "text", "text": "旧会话首条请求。后续内容"}]}})
        os.utime(path, (stamp, stamp))
        sessions.append(path.relative_to(root).as_posix())
    original = next(path for path in (root / "developer-sessions").iterdir()
                    if path.relative_to(root).as_posix() not in sessions)
    os.utime(original, (150, 150))
    for category in ("developer-operations", "agent-interactions"):
        path = root / category / "day" / "operation"
        path.mkdir(parents=True)
        (path / "events.jsonl").write_text("", encoding="utf-8")
        os.utime(path, (500, 500))
    dialog = ExportDialog(window)
    try:
        load_export(dialog, "history")
        workflow = dialog.selectors["workflow"].item(0)
        assert workflow.text().split("\n") == [manifest_id, additional,
            datetime.fromtimestamp(100).strftime("%Y-%m-%d %H:%M:%S")]
        history = dialog.selectors["history"]
        ids = [history.item(index).data(Qt.ItemDataRole.UserRole) for index in range(history.count())]
        expected = sorted((root / "developer-sessions").iterdir(), key=lambda path: path.stat().st_mtime, reverse=True)
        assert ids[:3] == [path.relative_to(root).as_posix() for path in expected]
        assert ids[:2] == sessions
        assert history.item(0).text().split("\n")[1] == "最近会话"
        assert history.item(1).text().split("\n")[1] == "旧会话首条请求。"
        assert history.item(2).text().split("\n")[1] == ""
        assert all(not identity.startswith("developer-sessions/") for identity in ids[3:])
        assert history.item(0).text().split("\n")[-1] == datetime.fromtimestamp(300).strftime("%Y-%m-%d %H:%M:%S")
        dialog.set_export_selection(history, True)
        assert dialog.selection()["history"] == ids
        assert workflow.data(Qt.ItemDataRole.UserRole) == manifest_id
    finally:
        dialog.close()

def test_auto_resource_import_preserves_configuration(window, source, tmp_path, monkeypatch):
    """首次显示包内官方分组名，后续自动替换素材、页面，但不回填清空的配置。"""
    from datetime import datetime, timezone
    from dataclasses import replace
    from lalc.default_resources import export_default_resources, installed_resource_version
    from lalc.framework_update import ResourceRelease
    from lalc.sharing_gui import open_sharing
    from lalc.user_pages import UserSettings

    manager, marker = source
    archive = tmp_path / "official.zip"
    (manager.data_root / "pages/mirror.py").write_text('PAGE_ID = "mirror.settings"\n', encoding="utf-8")
    UserSettings(manager.data_root).save("pages", "mirror.settings", {"star_levels": {"A": 2}})
    export_default_resources(manager.data_root, archive)
    now = datetime(2026, 11, 23, 14, 30, tzinfo=timezone.utc)
    resource = ResourceRelease("default-resources-20261123T143000Z.zip", "https://example.test/r",
                               "a" * 64, 100, now, now)
    monkeypatch.setattr("lalc.framework_update.download_resource",
                        lambda item, path, **_: path.write_bytes(archive.read_bytes()))
    seen = []
    window.imported_page_settings = lambda ids: seen.append(ids)

    def confirm(dialog):
        assert dialog.names == ["Starlight"]
        dialog.submit()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(ResourceImportDialog, "exec", confirm)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: pytest.fail(args[-1]))
    root = window.service.data_root
    assert open_sharing(window, exporting=False, resource=resource, automatic=True, defer_restart=True)
    assert seen == [{"mirror.settings"}]
    assert UserSettings(root).value["pages"]["mirror.settings"]["star_levels"] == {"A": 2}
    UserSettings(root).save("pages", "mirror.settings", {"star_levels": {}})
    local_page = root / "pages/mirror/page.py"
    local_page.write_text('PAGE_ID = "mirror.settings"\n# modified', encoding="utf8")
    asset = next((root / "assets/ui").glob("*.png"))
    asset.write_bytes(png("blue"))
    newer = replace(resource, exported=now.replace(day=24), name="default-resources-20261124T143000Z.zip")
    monkeypatch.setattr(ResourceImportDialog, "exec", lambda *_: pytest.fail("duplicate approval"))
    assert open_sharing(window, exporting=False, resource=newer, automatic=True, defer_restart=True)
    assert installed_resource_version(root) == "20261124T143000Z"
    assert UserSettings(root).value["pages"]["mirror.settings"] == {"star_levels": {}}
    assert "# modified" not in local_page.read_text(encoding="utf8")
    assert [p.read_bytes() for p in (root / "assets/ui").glob("*.png")] == [png("red")]
    assert seen == [{"mirror.settings"}]
