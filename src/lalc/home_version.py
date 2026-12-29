"""用户首页的工作流选择偏好，独立于发布与运行快照。"""
import json
from uuid import UUID

from .run_editor import label
from .migrations import incompatibility
from .runtime import atomic_write_json


class VersionPolicy:
    """启动前选择最新兼容的已发布版本，固定模式绝不自动换版。"""

    def __init__(self, owner):
        self.owner = owner
        self.manager = owner.host.manager
        self.path = owner.service.data_root / "workflow-selection.json"
        self.pin = None
        self.warning = ""
        current = self.manager.default_manifest_id()
        versions = self.manager.list_manifests()
        self.seen_path = self.path.with_name("workflow-seen.json")
        self.seen = current
        self.badge = None
        try:
            if self.seen_path.is_file():
                self.seen = json.loads(self.seen_path.read_text("utf8"))["latest"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        try:
            if self.path.exists():
                value = json.loads(self.path.read_text("utf8"))["pin"]
                if value is not None and str(UUID(str(value))) != value:
                    raise ValueError("Invalid pinned workflow")
                self.pin = value
            else:
                if current and versions and versions[0]["manifest_id"] != current:
                    self.pin = current
                if current:
                    atomic_write_json(self.path, {"pin": self.pin})
        except (KeyError, TypeError, ValueError, OSError) as exc:
            self.pin = current
            owner.add_warning(str(exc))

    def mark_seen(self, latest):
        """仅记录已展示的列表，不改变固定版本或正在运行的版本。"""
        if latest and self.seen != latest:
            atomic_write_json(self.seen_path, {"latest": latest})
            self.seen = latest
        if self.badge is not None:
            self.badge.hide()

    def display(self, current, latest):
        """分清本次实际版本与下次选择策略。"""
        editor = self.owner.editor
        if self.badge is None:
            from qfluentwidgets import DotInfoBadge
            self.badge = DotInfoBadge.error(parent=editor.version.parentWidget(), target=editor.version)
        self.badge.setVisible(bool(latest and latest != self.seen))
        mode = label("固定版本", "Pinned") if self.pin else label("自动跟随最新", "Follow latest")
        identity = (self.pin or current or "—")[:8]
        pending = latest and not self.pin and latest != current
        suffix = label(" · 新版待检查", " · Update pending") if pending else ""
        if self.warning:
            suffix = label(" · 兼容性提示", " · Check compatibility")
        editor.version.setText(label("工作流 ", "Workflow ") + f"{identity}  ·  {mode}{suffix}  ▾")
        editor.version.setToolTip(self.warning or label("管理工作流版本", "Manage workflow versions"))
        self.owner.manifest_button.setText(mode + " · " + label("管理版本", "Manage versions"))

    def check_access(self):
        remote = getattr(self.owner.service, "_remote_mcp", None)
        if remote is not None:
            remote.check_local("Default")

    def save(self, pin):
        """忙时只保存偏好，避免重建当前运行的编辑器。"""
        self.check_access()
        busy = self.owner.inline_run or self.owner.editor.child_busy
        previous = self.pin
        self.pin = pin
        try:
            pinned = self.manager.load(pin) if pin else None
            if pinned is not None and not pinned.ok:
                raise ValueError(label("固定版本不可用", "Pinned version unavailable"))
            if pinned is not None:
                issue = incompatibility(self.manager.data_root, pinned.loaded.manifest)
                if issue:
                    raise ValueError(issue)
            atomic_write_json(self.path, {"pin": pin})
        except Exception:
            self.pin = previous
            raise
        if not busy:
            try:
                self._resolve(starting=False, pinned=pinned)
            except Exception:
                self.pin = previous
                atomic_write_json(self.path, {"pin": previous})
                raise
        self.owner.refresh_manifest_card()

    def resolve(self, *, starting=False):
        """启动前重新校验所选步骤，不允许新版悄悄删减步骤。"""
        self._resolve(starting=starting, pinned=None)

    def _resolve(self, *, starting, pinned):
        """只在同一次保存中复用固定版本的校验结果，启动时始终重新加载。"""
        self.check_access()
        owner = self.owner
        current = self.manager.default_manifest_id()
        choices = [self.pin] if self.pin else [v["manifest_id"] for v in self.manager.list_manifests()]
        if not choices:
            raise ValueError(label("没有可用的工作流版本", "No workflows available"))
        required = set()
        if not self.pin or starting:
            if owner.use_editor and owner.editor.steps():
                required = {step["id"] for step in owner.editor.snapshot()}
            else:
                required = {key for key, (toggle, _) in owner.task_rows.items() if toggle.isChecked()}
        incompatible = ""
        for identity in choices:
            result = pinned if pinned is not None else self.manager.load(identity)
            if not result.ok:
                continue
            issue = incompatibility(self.manager.data_root, result.loaded.manifest)
            if issue:
                incompatible = issue
                if self.pin:
                    raise ValueError(issue)
                continue
            supported = next((c.supported_task_ids for c in result.loaded.components.values()
                              if c.role == "automation_plan"), ())
            if not required.issubset(supported):
                if self.pin:
                    raise ValueError(label("固定版本不支持当前任务，请重新选择工作流版本。",
                                           "The pinned version does not support the selected tasks."))
                continue
            if identity != current:
                result = self.manager.set_default(identity)
                if not result.ok:
                    raise ValueError("; ".join(e.message for e in result.errors))
            self.warning = "" if identity == choices[0] else label(
                "新版不可用或不支持当前任务，已使用兼容版本。", "Using a compatible earlier version.")
            if self.warning:
                owner.add_warning(self.warning)
            if owner.current_manifest_id != identity:
                owner.render_state(owner.service.status)
            if not self.path.exists():
                atomic_write_json(self.path, {"pin": self.pin})
            self.display(identity, choices[0])
            return
        if incompatible:
            raise ValueError(incompatible)
        raise ValueError(label("固定版本不可用，请重新选择或恢复自动跟随。", "Pinned version unavailable.")
                         if self.pin else label("没有兼容当前任务的版本。", "No compatible version."))
