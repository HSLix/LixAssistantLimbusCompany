"""Developer Policy 工具：候选开发、不可变版本试运行及运行证据读取。"""

from __future__ import annotations

import base64
import hashlib
import inspect
import json
import threading
import uuid
from typing import Any, Callable

from .actions import ASSET_MATCH_ACTIONS, application_actions
from .assets import AssetLibrary, asset_name
from .focused import FocusedAutomationSession, WindowsWindowPlatform
from .agent_diagnostics import error_details
from .ocr import ocr_service
from .runtime import UserInterruption


from .agent_policy import BASE_TOOLS
from .manifest_reference import DEFAULT_MANIFEST_LIST_LIMIT, ManifestReference

REPAIR_TOOLS = list(BASE_TOOLS)


class RepairTools:
    """通过宿主实现固定工具集；图片与返回值独立留存在本次交互目录。"""

    def __init__(self, data_root, log, *, platform=None, host=None, allowed=None, require_publish_summary=False):
        self.allowed = frozenset(REPAIR_TOOLS if allowed is None else allowed)
        self.host = host
        self.created_files = set()
        self.deleted_files = set()
        self.capture_settings_root = data_root
        self.library = AssetLibrary(data_root)
        self.log = log
        self.platform = platform
        self.cancelled = threading.Event()
        self.requested_manifest_id = None
        self.handoff = None
        self.active_manifest_id = None
        self.recheck_manifest_ids: set[str] | None = None
        self.run_state = None
        self.require_publish_summary = require_publish_summary
        self.runtime_gate = None
        self.read_other_runs = True
        self.parent_run_id = None
        self.trial_run_ids = set()
        self.legacy_runtime = False
        self.on_feedback: Callable[[Any], None] | None = None
        self.on_page_preview: Callable[[Any], None] | None = None
        self.sequence = 0
        self.previews = {}
        self.ocr_service = host.service.ocr_service if host is not None else ocr_service

    def checkpoint(self):
        if self.cancelled.is_set():
            raise RuntimeError("Repair tool cancelled")
        if self.requested_manifest_id is not None:
            raise RuntimeError("resume 已提交，本轮不再接受工具调用。")
        if self.runtime_gate is not None:
            self.runtime_gate.checkpoint()

    def call(self, name, arguments, *, tool_call_id=None):
        """工具错误原样反馈模型；不把工具失败当作整个修复进程失败。"""
        self.sequence += 1
        self.log.record({"type": "tool_reserved", "sequence": self.sequence})
        self.checkpoint()
        try:
            if name not in self.allowed:
                raise ValueError("当前模式和入口不允许此工具。")
            methods = {"read": self.read_page_scope, "edit": self.edit_page_scope,
                       "asset_tree": self.asset_tree, "asset_directory": self.asset_directory,
                       "asset_images": self.asset_images, "action_contracts": self.action_contracts,
                       "test_list": self.test_list,
                       "test_read": self.test_read,
                       "test_history": self.test_history,
                       "test_save": self.test_save,
                       "run_test": self.run_test,
                       "screenshot": self.screenshot, "run_probe": self.run_probe,
                       "game_screenshot": self.game_screenshot, "crop_asset": self.crop_asset,
                       "delete_component": self.delete_component,
                       "add_component": self.add_component, "add_recovery_rule": self.add_recovery_rule,
                       "validate_and_publish": self.publish, "trial_run": self.trial_run,
                       "read_run_state": self.read_run_state, "resume": self.resume, "report_status": self.report_status,
                       "list_runs": self.list_runs, "read_run_log": self.read_run_log,
                       "search_run_logs": self.search_run_logs,
                       "preview_crop": self.preview_crop, "remove_asset": self.remove_asset,
                       "restore_asset": self.restore_asset,
                       "merge_gift_assets": self.merge_gift_assets,
                       "list_manifests": self.list_manifests, "read_manifest": self.read_manifest,
                       "read_manifest_source": self.read_manifest_source,
                       "search_manifest_source": self.search_manifest_source,
                       "restore_candidate": self.restore_candidate,
                       "request_feedback": self.request_feedback,
                       "page_list": self.page_list, "page_read": self.page_read,
                       "page_create": self.page_create, "page_update": self.page_update,
                       "page_resource": self.page_resource,
                       "page_render": self.page_render, "page_preview": self.page_preview,
                       "page_set_enabled": self.page_set_enabled}
            methods.update(list_game_versions=self.list_game_versions, search_agent_sessions=self.search_agent_sessions,
                           read_agent_session=self.read_agent_session)
            result = methods[name](**arguments)
        except Exception as error:
            details = error_details(error, "tool:" + name,
                                    {"log_path": str(self.log.path), "round": self.log.group}, self.log.keys)
            result = {"content": [{"type": "text", "text": details["message"]}],
                      "details": {"error": details["message"], **details}, "isError": True}
            import logging
            logging.getLogger(__name__).error("Agent 工具错误：%s", details)
        self.log.record({"type": "repair_tool", "toolCallId": tool_call_id or f"host-{self.sequence}",
                         "name": name, "arguments": arguments, "result": result})
        filename = f"tool-{self.sequence}.json"
        return self.log.tool_result(filename, result)

    def page_drafts(self):
        from .page_drafts import PageDrafts
        if self.host is None or not getattr(self.host, "session", None):
            raise ValueError("页面工具需要 GUI Construct Session。")
        return PageDrafts(self.host.session)

    def page_list(self, **arguments):
        return self.text(self.page_drafts().list(**arguments))

    def read_page_scope(self, scope, *, filename=None, path=None, image=False, **paging):
        """Agent 的页面读取沿用页面权限、分页和图片预览。"""
        if "page_list" not in self.allowed:
            raise ValueError("读取页面需要 Construct 页面权限。")
        if scope == "page_settings":
            if filename is not None or path is not None or image:
                raise ValueError("page_settings 只接受分页参数。")
            return self.page_read(scope="settings", **paging)
        if scope not in {"page_draft", "page_installed"} or not filename:
            raise ValueError("读取页面文件须指定页面范围和逻辑文件名。")
        return self.page_read(scope="drafts" if scope == "page_draft" else "installed",
                              filename=filename, path="page.py" if path is None else path,
                              image=image, **paging)

    def edit_page_scope(self, scope, path, *, source=None, edits=None):
        """只在具备页面权限时修改当前 Session 的草稿入口。"""
        if "page_list" not in self.allowed:
            raise ValueError("编辑页面需要 Construct 页面权限。")
        if scope != "page_draft":
            raise ValueError("页面编辑仅支持 page_draft。")
        return self.text(self.page_drafts().update(path, source, edits=edits))

    def page_read(self, *, image=False, **arguments):
        if not image:
            return self.text(self.page_drafts().read(**arguments))
        from pathlib import Path
        scope = arguments.get("scope", "installed")
        filename, path = arguments.get("filename", ""), arguments.get("path", "page.py")
        from .file_content import image_preview
        content = self.page_drafts().file_content(scope, filename, path)
        picture = image_preview(content)
        metadata = {"scope": scope, "filename": filename, "path": path, "sha256": content.sha256,
                    "mime_type": "image/jpeg", "extension": "jpg", "preview": True, "original_size": len(content)}
        return self.page_result(metadata, picture)

    def page_create(self, **arguments):
        return self.text(self.page_drafts().create(**arguments))

    def page_update(self, filename, source):
        """远程 MCP 通过完整源码更新当前草稿。"""
        return self.text(self.page_drafts().update(filename, source))

    def page_resource(self, filename, path, *, content_base64=None, copy_from=None, remove=False):
        """只写 Session 草稿资源；复制来源限页面和 Asset。"""
        from .file_content import FileContent, content_hash, require_memory
        if sum((content_base64 is not None, copy_from is not None, remove is True)) != 1:
            raise ValueError("必须且只能选择 Base64 内容、受控复制来源或移除资源。")
        content = None
        if content_base64 is not None:
            if not isinstance(content_base64, str):
                raise ValueError("页面资源必须是 Base64 字符串。")
            require_memory(len(content_base64) * 2)
            content = base64.b64decode(content_base64, validate=True)
        if copy_from is not None:
            if not isinstance(copy_from, dict):
                raise ValueError("资源复制来源无效。")
            scope = copy_from.get("scope")
            if scope in {"installed", "drafts"} and set(copy_from) == {"scope", "filename", "path"}:
                content = self.page_drafts().file_content(scope, copy_from["filename"], copy_from["path"])
            elif scope == "assets" and set(copy_from) == {"scope", "path", "sha256"}:
                from .page_packages import real_directory
                real_directory(self.library.root)
                asset = {key: copy_from[key] for key in ("path", "sha256")}
                source = self.library.path(asset["path"])
                real_directory(source.parent)
                content = FileContent.from_path(source)
                if content_hash(content) != asset["sha256"]:
                    raise ValueError("Asset 内容哈希不符。")
            else:
                raise ValueError("资源复制仅允许页面或 Asset中的明确文件。")
        return self.text(self.page_drafts().write_resource(filename, path, content, remove=remove))

    def page_render(self, filename, *, width=900, theme=None):
        """仅内置 Construct 可渲染当前草稿；结果不参与安装审批。"""
        from qfluentwidgets import isDarkTheme

        from .i18n import current_language
        from .page_render import render_snapshot
        drafts = self.page_drafts()
        if drafts.session.entry not in {"gui", "mcp"} or "page_render" not in self.allowed:
            raise ValueError("草稿截图需要开发模式。")
        snapshot = drafts.snapshot(filename)
        if theme is not None and theme not in ("light", "dark"):
            raise ValueError("草稿截图主题须为 light 或 dark。")
        appearance = theme or ("dark" if isDarkTheme() else "light")
        image = render_snapshot(snapshot["package"], self.library.data_root, current_language(),
                                appearance, width, self.checkpoint)
        return self.image(image, {"filename": filename, "sha256": snapshot["sha256"],
                                  "view": "draft_defaults", "theme": appearance})

    def page_preview(self, filename, summary):
        """等待人审查固定版本；不把普通反馈或历史批准当成安装授权。"""
        from .page_preview import PreviewRequest
        from .file_content import content_hash
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("请总结字段变化、旧配置和 Plan 影响及兼容授权情况。")
        if self.on_page_preview is None:
            raise ValueError("当前入口未连接页面预览界面。")
        drafts = self.page_drafts()
        request = PreviewRequest(drafts, drafts.snapshot(filename), summary,
                                 (self.log.identity, self.log.group, self.sequence))
        evidence = f"tool-{self.sequence}-page-package"
        self.log.snapshot(evidence, request.snapshot["package"].files)
        self.log.save_json(f"tool-{self.sequence}-page-preview.json", {
            "filename": filename, "sha256": request.snapshot["sha256"],
            "source": request.snapshot["source"].decode("utf-8"), "summary": summary,
            "package_path": evidence,
            "files": [{"path": path, "sha256": content_hash(content), "size": len(content)}
                      for path, content in sorted(request.snapshot["package"].files.items())]})
        try:
            self.on_page_preview(request)
            while not request.done.wait(.05):
                self.checkpoint()
            self.checkpoint()
            if request.result is None:
                raise RuntimeError("页面审查已取消。")
            result = self.text(request.result)
            if request.result.get("status") == "preview_failed":
                result["isError"] = True
            return result
        finally:
            request.close()

    def page_set_enabled(self, filename, enabled, summary):
        """启停正式页面必须等待当前轮次的专用人工批准。"""
        from .page_preview import PreviewRequest
        from .page_packages import snapshot_page
        if type(enabled) is not bool or not isinstance(summary, str) or not summary.strip():
            raise ValueError("必须提供布尔 enabled 和非空变更说明。")
        if self.on_page_preview is None:
            raise ValueError("当前入口未连接页面确认界面。")
        drafts = self.page_drafts()
        package = snapshot_page(drafts.package_path(filename, "installed"))
        snapshot = {"filename": filename, "package": package, "sha256": package.sha256}
        request = PreviewRequest(drafts, snapshot, summary,
                                 (self.log.identity, self.log.group, self.sequence))
        request.enabled = enabled
        self.log.snapshot(f"tool-{self.sequence}-page-availability", package.files)
        try:
            self.on_page_preview(request)
            while not request.done.wait(.05):
                self.checkpoint()
            self.checkpoint()
            if request.result is None:
                raise RuntimeError("页面启停确认已取消。")
            result = self.text(request.result)
            if request.result.get("status") == "failed":
                result["isError"] = True
            return result
        finally:
            request.close()

    def request_feedback(self, message=None, questions=None):
        """等待 GUI 的真实答复；线程取消先作废请求再完成工具收尾。"""
        return self._feedback(message, questions=questions)

    def _feedback(self, message, *, pictures=(), questions=None):
        from .human_feedback import FeedbackRequest
        if questions is not None:
            if message is not None or not isinstance(questions, list) or not questions:
                raise ValueError("请提供消息或非空问题列表。")
            for question in questions:
                if not isinstance(question, dict) or set(question) - {"message", "options"} or not isinstance(question.get("message"), str) or not question["message"].strip():
                    raise ValueError("反馈问题内容不能为空。")
                options = question.get("options", [])
                if not isinstance(options, list) or any(not isinstance(o, dict) or set(o) - {"label", "description", "recommended"} or not isinstance(o.get("label"), str) or not o["label"].strip() or ("description" in o and not isinstance(o["description"], str)) or ("recommended" in o and not isinstance(o["recommended"], bool)) for o in options):
                    raise ValueError("反馈选项无效。")
            message = questions[0]["message"]
        elif not isinstance(message, str) or not message.strip():
            raise ValueError("人工反馈请求内容不能为空。")
        if self.on_feedback is None:
            raise ValueError("当前入口未连接人工反馈界面。")
        request = FeedbackRequest(message, (self.log.identity, self.log.group, self.sequence), pictures=pictures, questions=questions)
        try:
            self.on_feedback(request)
            while not request.done.wait(.05):
                self.checkpoint()
            self.checkpoint()
            if request.result is None:
                raise RuntimeError("人工反馈请求已取消。")
            return self.text(request.result)
        finally:
            request.close()

    def list_manifests(self, offset=0, limit=DEFAULT_MANIFEST_LIST_LIMIT):
        return self.text(ManifestReference(self.host.manager).list(offset, limit))

    def list_game_versions(self, **arguments):
        """只查版本索引，不遍历历史日志目录。"""
        from .agent_history import AgentHistory
        return self.text(AgentHistory(self.library.data_root).versions(**arguments))

    def search_agent_sessions(self, **arguments):
        """按观测字段筛选已索引对话；版本筛选不扩张文件读取权限。"""
        from .agent_history import AgentHistory
        return self.text(AgentHistory(self.library.data_root).search(**arguments))

    def read_agent_session(self, **arguments):
        """有界读取历史文字或显式图片，不恢复历史 Session 或执行工具。"""
        from .agent_history import AgentHistory
        metadata, content = AgentHistory(self.library.data_root).read(**arguments)
        result = self.text(metadata)
        if content is not None:
            extension = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}[metadata["mime_type"]]
            path = self.log.path / f"tool-{self.sequence}-history.{extension}"
            path.write_bytes(content)
            self.log.store.register_image(path)
            result["content"].append({"type": "image", "mimeType": metadata["mime_type"],
                                      "data": base64.b64encode(content).decode()})
        return result

    def page_result(self, metadata, content):
        """页面原图沿用同轮结果文件和自包含日志，不改变 Asset 专用行为。"""
        result = self.text(metadata)
        if content is not None:
            filename = f"tool-{self.sequence}-page.{metadata['extension']}"
            path = self.log.path / filename
            path.write_bytes(content)
            self.log.store.register_image(path)
            result["content"].append({"type": "image", "mimeType": metadata["mime_type"],
                                      "data": base64.b64encode(content).decode()})
        return result

    def read_manifest(self, manifest_id, offset=0, limit=50):
        return self.text(ManifestReference(self.host.manager).structure(manifest_id, offset, limit))

    def restore_candidate(self):
        """覆盖当前 Candidate 的未发布修改，恢复开局快照；空白开局恢复初始模板。"""
        if self.host is None:
            raise ValueError("没有可恢复的 Candidate。")
        before, baseline = self.host.restore_candidate(self.checkpoint)
        self.created_files.update(baseline.keys() - before.keys())
        self.deleted_files.update(before.keys() - baseline.keys())
        return self.text({"restored": True, "changed": before != baseline, "files": sorted(baseline)})

    def read_manifest_source(self, manifest_id, section, logical_name, offset=0, limit=100):
        """按逻辑名分页读取指定 Manifest 的已校验源码。可先用 search_manifest_source 定位命中行。"""
        return self.text(ManifestReference(self.host.manager).source(manifest_id, section, logical_name, offset, limit))

    def search_manifest_source(self, manifest_id, query, offset=0, limit=50):
        """在指定已发布 Manifest 的全部已校验 Python 源码中搜索非空字面子串，包含 Recovery Rule，忽略大小写。

        不执行源码。每行命中返回 section、logical_name、component_id、从 1 开始的 line_number 和原文 text。
        offset 是从 0 开始的命中偏移，limit 为 1–200，使用 next_offset 续页。用 read_manifest_source 读取上下文。
        """
        return self.text(ManifestReference(self.host.manager).search_source(
            manifest_id, query, offset, limit, checkpoint=self.checkpoint))

    def delete_component(self, filename, impact):
        """仅删除经本次人工确认的候选 Python 文件；不修改登记或历史版本。"""
        from pathlib import Path
        from .developer import candidate_files
        if self.host is None or "request_feedback" not in self.allowed:
            raise ValueError("删除需要 Candidate 和本轮人工反馈权限。")
        if not isinstance(filename, str) or not filename:
            raise ValueError("必须指定 Candidate 内的相对 Python 文件路径。")
        path = Path(filename)
        if (path.is_absolute() or path.as_posix() != filename or ".." in path.parts
                or "\\" in filename or ":" in filename or path.suffix != ".py"):
            raise ValueError("只能删除 Candidate 内的普通 .py 文件。")
        if not isinstance(impact, str) or not impact.strip():
            raise ValueError("删除前必须说明用户请求、当前情景和影响范围。")
        before = candidate_files(self.host.candidate)
        if filename not in before:
            raise ValueError("目标文件不存在。")
        confirmation = f"确认删除 {filename}"
        result = self.request_feedback(
            f"请求删除 Candidate 文件：{filename}\n\n{impact}\n\n"
            "只删除该文件，不自动修改 Manifest、调用方或已发布版本。\n"
            f"如仍确认删除，请输入以下完整文字并提交：\n{confirmation}")
        feedback = result["details"]
        if feedback["status"] != "confirmed" or feedback.get("text", "").strip() != confirmation:
            return self.text({"deleted": False, "filename": filename, "feedback": feedback})
        self.checkpoint()
        if candidate_files(self.host.candidate) != before:
            raise ValueError("确认期间 Candidate 已改变；请重新检查影响并请求确认。")
        (self.host.candidate / path).unlink()
        self.deleted_files.add(filename)
        return self.text({"deleted": True, "filename": filename})

    def add_component(self, filename, logical_name, source):
        """创建普通 Component 并登记；角色由实际源码决定。"""
        return self.add_source("components", filename, logical_name, source)

    def write_publish_summary(self, summary):
        """校验发布说明，并在发布前覆盖草稿中的旧说明。"""
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError('发布必须提供非空 summary；用户明确要求不写附加信息时传入字符串 "None"。')
        from .runtime import atomic_write_json
        path = self.host.candidate / "manifest.json"
        value, errors = self.host.manager._read_json(path)
        if not errors and isinstance(value, dict):
            value["AdditionalMessage"] = summary.strip()
            atomic_write_json(path, value)

    def publish(self, summary=None):
        """在当前 Agent 活动中完整校验并保存不可变版本，不改变 Default。"""
        if self.require_publish_summary or self.run_state is not None:
            self.write_publish_summary(summary)
        result = self.host.manager.publish(self.host.candidate / "manifest.json")
        if not result.ok:
            return {**self.text({"ok": False, "errors": [error.as_dict() for error in result.errors]}),
                    "isError": True}
        if self.recheck_manifest_ids is not None:
            self.recheck_manifest_ids.add(result.loaded.manifest_id)
        return self.text({"ok": True, "manifest_id": result.loaded.manifest_id,
                          "message": "已保存不可变版本，可用此 Manifest ID 试运行；Default 未改变。"})

    def read_run_state(self):
        """只返回当前父 Run 的状态副本，不向 Agent 暴露可写对象。"""
        if self.run_state is None:
            raise ValueError("当前入口没有活动 RunState。")
        return self.text(self.run_state.snapshot())

    def report_status(self, message):
        """将一句当前工作说明写入父 Run 的业务日志。"""
        if self.run_state is None or not isinstance(message, str) or not message.strip() or len(message) > 300:
            raise ValueError("运行修复状态需要 1–300 字。")
        from .agent_diagnostics import redact
        self.host.service._emit("component_log", {"level": "info", "ai_status": True,
            "message": "[AI] " + redact(" ".join(message.split()), keys=self.log.keys)})
        return self.text({"ok": True})

    def resume(self, manifest_id=None, *, action="execute", logical_name=None, inputs=None, **extra):
        """交还父 Run。可改用同角色组件，也可直接返回原调用需要的值。"""
        if self.run_state is None or self.handoff is not None:
            raise ValueError("当前没有可交接的修复请求。")
        if action not in ("execute", "return") or set(extra) - {"value"}:
            raise ValueError("未知交接方式或参数。")
        if action == "execute" and extra or action == "return" and (logical_name is not None or inputs is not None):
            raise ValueError("execute 和 return 的参数不能混用。")
        manifest_id = manifest_id if manifest_id is not None else self.active_manifest_id
        if self.recheck_manifest_ids is not None and manifest_id not in self.recheck_manifest_ids:
            raise ValueError("评测只能 Resume 本次尝试中发布的 Manifest。")
        ManifestReference(self.host.manager).read(manifest_id)
        decision = {"manifest_id": manifest_id, "action": action, **extra}
        if logical_name is not None:
            if not isinstance(logical_name, str) or not logical_name.strip():
                raise ValueError("无效逻辑名。")
            decision["logical_name"] = logical_name
        if inputs is not None:
            if not isinstance(inputs, dict):
                raise ValueError("inputs 应为对象。")
            decision["inputs"] = inputs
        self.requested_manifest_id = manifest_id
        self.handoff = decision
        return self.text({"handoff": "resume", **decision})

    def trial_run(self, manifest_id=None, *, logical_name=None, inputs=None, use_saved_config=True, run_state=None):
        """省略 manifest_id 直接试跑当前草稿，传入 ID 可复测已发布版本。"""
        from .application import StartError
        service = self.host.service
        request = {"manifest_id": manifest_id, "logical_name": logical_name,
                   "inputs": inputs if inputs is not None else {}, "use_saved_config": use_saved_config,
                   "run_state": run_state}
        configuration = {} if run_state is None else run_state
        if type(configuration) is not dict or configuration.keys() - {"settings", "task_repetitions"}:
            raise ValueError("run_state 仅接受 task_repetitions 和 settings。")
        try:
            if logical_name is None and request["inputs"]:
                raise ValueError("Plan 不接受业务入口参数。")
            run_id = service.start(logical_name, request["inputs"], manifest_id=manifest_id,
                                   _developer_trial=True, _trial_session_id=self.log.identity,
                                   _draft=self.host.candidate / "manifest.json" if manifest_id is None else None,
                                   use_saved_config=use_saved_config, **configuration)
        except StartError as error:
            return self.text({**request, "status": "rejected", "run_id": None,
                              "code": error.code, "message": str(error), "errors": error.errors,
                              "feedback": "试运行启动失败，未创建 Run。请修正原因后再次调用 trial_run。"})
        try:
            self.log.record({"type": "trial_started", "run_id": run_id, **request})
            while True:
                state = service.status
                if state["run_id"] != run_id:
                    raise RuntimeError("试运行的 Run ID 意外改变。")
                if state["phase"] == "finished":
                    break
                if self.cancelled.wait(.05):
                    service.stop()
                    service.wait_for(lambda current: current["phase"] == "finished")
        finally:
            # 工具日志写入失败也不能把正在操作游戏的运行遗留到 Agent 轮次之外。
            state = service.status
            if state["run_id"] == run_id and state["phase"] == "running":
                service.stop()
                service.wait_for(lambda current: current["phase"] == "finished")
        self.checkpoint()
        result = state["result"]
        stopped = result.get("failure_code", result.get("reason")) == "user_cancelled"
        outcome = ("试运行执行成功。" if result.get("status") == "success" else
                   "试运行执行失败。" if result.get("status") == "failure" else
                   "Plan 结果已返回；遍历完成不代表每个任务成功，请检查各项结果。")
        return self.text({**request, "run_id": run_id, "result": result,
                          "log": {"run_id": run_id, "first_sequence": 1,
                                  "last_sequence": state["last_sequence"]},
                          "feedback": "用户主动停止了本次运行，建议总结并等待用户的下个指示。" if stopped else
                          outcome + "按 Run ID 查看日志；再次试跑草稿请省略 manifest_id。"})

    def can_read_run(self, run_id):
        """按宿主记录确定归属，兼容尚未登记试运行 Session 或父 Run 的旧记录。"""
        if self.read_other_runs or run_id == self.parent_run_id:
            return True
        from .run_logs import trace_records
        try:
            records = trace_records(self.library.data_root, run_id, check=self.checkpoint)
            start = next(records, None)
            if not start or start.get("event") != "run_started" or start.get("run_id") != run_id:
                return False
            if start.get("developer_trial") is True:
                owner = start.get("trial_session_id")
                return owner == self.log.identity if owner is not None else run_id in self.trial_run_ids
            if self.legacy_runtime and self.parent_run_id is None and any(
                record and record.get("event") == "agent_invoked" and record.get("session_id") == self.log.identity
                for record in records
            ):
                self.parent_run_id = run_id
                return True
        except (OSError, ValueError):
            return False
        return False

    def imported_run_locations(self):
        """只在 Session 有权读取其他 Run 时提供导入副本的位置。"""
        if not self.read_other_runs:
            return {}
        from .run_log_sharing import imported_logs

        return {entry["run_id"]: (entry["root"], entry["original_run_id"])
                for entry in imported_logs(self.library.data_root, check=self.checkpoint)}

    def visible_run_locations(self):
        """先按权限筛选，再交给列表分页或检索。"""
        from .run_logs import retained_runs
        root = self.library.data_root
        locations = self.imported_run_locations()
        locations.update((run_id, (root, run_id)) for run_id in retained_runs(root) if self.can_read_run(run_id))
        return locations

    def run_location(self, run_id):
        """将用户可见的 Run ID 解析为经过权限检查的 Trace 位置。"""
        from .run_logs import trace_path
        root = self.library.data_root
        if self.can_read_run(run_id):
            try:
                trace_path(root, run_id)
            except (OSError, ValueError):
                location = self.imported_run_locations().get(run_id)
                if location is not None:
                    return location
            else:
                return root, run_id
        raise ValueError("Run 日志不可用：没有访问权限、记录不存在或已清理。")

    def run_origin(self, root, trace_id):
        if root == self.library.data_root:
            return {"origin": "local"}
        return {"origin": "imported", "original_run_id": trace_id}

    def list_runs(self, offset=0, limit=100):
        """按本机 Run ID 列出可读日志。origin 区分本机与导入，导入项含 original_run_id。"""
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("offset 必须非负，limit 必须为 1–200 的整数。")
        from .run_logs import run_summary
        locations = self.visible_run_locations()
        ids = sorted(locations, reverse=True)
        runs = []
        for identity in ids[offset:offset + limit]:
            root, trace_id = locations[identity]
            item = run_summary(root, trace_id, check=self.checkpoint)
            runs.append({**item, **self.run_origin(root, trace_id), "run_id": identity})
        if self.host is not None:
            current = self.host.service.status
            for item in runs:
                if (item["origin"] == "local" and item["run_id"] == current.get("run_id")
                        and current.get("phase") == "running"):
                    item["status"] = "running"
        return self.text({"run_ids": ids[offset:offset + limit], "runs": runs,
                          "next_offset": offset + limit if offset + limit < len(ids) else None})

    def read_run_log(self, run_id, start_sequence=1, limit=100, evidence_id=None, levels=None, logical_name=None,
                     *, render_sequence=None):
        """读取 Trace；用 evidence_id 查看原图，或只传 run_id 和 render_sequence 查看指定匹配、OCR 或点击事件的标注图。

        run_id 使用 list_runs 返回的本机查询编号，截图使用事件中原样返回的 evidence_id。
        先通过 search_run_logs 或本工具找到动作结束事件的 sequence，再传给 render_sequence。
        OCR 和匹配仅引用已保存的当前观察；点击保存或复用当前缓存帧。事件需有可读截图证据。
        """
        if type(run_id) is not int or run_id < 1:
            raise ValueError("run_id 必须为正整数。")
        from .run_logs import ACTION_ENDS, image_metadata, image_path, query_trace, run_log_counts, trace_records
        from .file_content import FileContent, image_preview
        root, trace_id = self.run_location(run_id)
        if render_sequence is not None:
            if type(render_sequence) is not int or render_sequence < 1:
                raise ValueError("render_sequence 必须为正整数。")
            if (evidence_id is not None or levels is not None or logical_name is not None
                    or type(start_sequence) is not int or start_sequence != 1 or type(limit) is not int or limit != 100):
                raise ValueError("render_sequence 仅与 run_id 一起使用。")
            start_sequence, limit = render_sequence, 1
        page = query_trace(root, [trace_id], start_sequence=start_sequence, limit=limit,
                           levels=levels, logical_name=logical_name, check=self.checkpoint)
        details = {"run_id": run_id, **self.run_origin(root, trace_id),
                   "events": [item["record"] for item in page["matches"]],
                   "next_sequence": page["next"]["start_sequence"] if page["next"] else None,
                   "damaged_records": page["damaged_records"],
                   "log_counts": run_log_counts(root, trace_id, check=self.checkpoint)}
        annotations = []
        if render_sequence is not None:
            from .image_annotations import action_annotations

            events = details["events"]
            if not events or events[0]["sequence"] != render_sequence:
                raise ValueError("指定的事件序号不存在。")
            record = events[0]
            action = record.get("logical_name")
            if (record.get("event") not in ACTION_ENDS
                    or (action not in ASSET_MATCH_ACTIONS and action not in {"observe.ocr", "control.click"})):
                raise ValueError("请选择匹配、OCR 或点击的动作结束事件。")
            metadata = image_metadata(record)
            evidence_id = metadata.get("evidence_id") if isinstance(metadata, dict) else None
            details.update(render_sequence=render_sequence, next_sequence=None)
            annotations = action_annotations(record)
        elif evidence_id is not None:
            def referenced(value):
                if isinstance(value, dict):
                    return value.get("evidence_id") == evidence_id or any(referenced(item) for item in value.values())
                return isinstance(value, list) and any(referenced(item) for item in value)

            prefix, separator, observation = str(evidence_id).partition("/")
            if (prefix != str(trace_id) or not separator or not observation.isdecimal()
                    or not any(referenced(record) for record in trace_records(root, trace_id, check=self.checkpoint) if record)):
                raise ValueError("截图必须是该 Run 日志引用的 evidence_id。")
        else:
            return self.text(details)
        path = image_path(root, trace_id, {"evidence_id": evidence_id})
        if path is None or not path.is_file():
            raise ValueError("截图证据不可用：缺失、已清理或路径越界。")
        content = image_preview(FileContent.from_path(path), annotations=annotations)
        filename = self.log.path / f"tool-{self.sequence}-run-preview.jpg"
        filename.write_bytes(content)
        self.log.store.register_image(filename)
        result = self.text({**details, "evidence_id": evidence_id})
        result["content"].append({"type": "image", "mimeType": "image/jpeg", "data": base64.b64encode(content).decode()})
        return result

    def search_run_logs(self, keyword, run_id, *, start_run_id=None,
                        start_sequence=1, limit=100, levels=None, logical_name=None):
        """只搜索指定的可读 Run；续读游标必须属于同一 Run。"""
        from .run_logs import query_trace
        if not isinstance(keyword, str) or not keyword.strip():
            raise ValueError("keyword 必须非空。")
        if type(run_id) is not int or run_id < 1:
            raise ValueError("必须指定正整数 run_id。")
        if start_run_id is not None and (type(start_run_id) is not int or start_run_id != run_id):
            raise ValueError("游标不属于选定 Run。")
        locations = {run_id: self.run_location(run_id)}
        return self.text(query_trace(self.library.data_root, [run_id], start_sequence=start_sequence, limit=limit,
                                    levels=levels, logical_name=logical_name, keyword=keyword, check=self.checkpoint,
                                    locations=locations))

    def add_recovery_rule(self, filename, logical_name, source):
        """创建 Recovery Rule 并登记，不赋予通用写入权限。"""
        return self.add_source("recovery_rules", filename, logical_name, source)

    def add_source(self, section, filename, logical_name, source):
        if self.host is None:
            raise ValueError("新增源码需要已初始化的 Developer Candidate。")
        result = self.host.add_source(section, filename, logical_name, source, self.checkpoint)
        self.created_files.add(filename)
        return self.text(result)

    @staticmethod
    def text(value):
        return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}], "details": value}

    def image(self, content, metadata, index=1):
        from .recognition import decode_image
        image = decode_image(content)
        if not content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Asset image must be PNG")
        filename = f"tool-{self.sequence}-image-{index}.png"
        (self.log.path / filename).write_bytes(content)
        self.log.store.register_image(self.log.path / filename)
        result = self.text({**metadata, "width": image.shape[1], "height": image.shape[0],
                            "evidence_path": str(self.log.path / filename)})
        result["content"].append({"type": "image", "mimeType": "image/png",
                                  "data": base64.b64encode(content).decode()})
        return result

    def asset_tree(self):
        lines = []
        for path in sorted(self.library.root.rglob("*")):
            relative = path.relative_to(self.library.root)
            if any(part.startswith(".") for part in relative.parts):
                continue
            name = relative.as_posix()
            self.library.path(name)
            if path.is_dir():
                asset_name(name)
                lines.append("  " * (len(path.relative_to(self.library.root).parts) - 1) + path.name + "/")
        return self.text({"tree": "\n".join(lines)})

    def asset_directory(self, logical_name):
        target = self.library.resolve_name(logical_name)
        directory = self.library.directory(target)
        files = sorted(path.name for path in directory.iterdir() if path.is_file())
        tag_file = self.library.path(f"{target}/asset-tag.json")
        tags = tag_file.read_text(encoding="utf-8") if tag_file.exists() else None
        result = {"logical_name": logical_name, "files": files, "tag_content": tags, "tags_missing": tags is None}
        if target != logical_name:
            result["target"] = target
        return self.text(result)

    def asset_images(self, images):
        """先核对全部图片，再返回完整批次，避免部分成功导致图片对应错误。"""
        from .recognition import decode_image
        if not isinstance(images, list) or not images:
            raise ValueError("images must be a nonempty list")
        checked = []
        for entry in images:
            if not isinstance(entry, dict) or set(entry) != {"logical_name", "sha256"}:
                raise ValueError("Each image requires logical_name and full sha256")
            try:
                name = self.library.resolve_name(entry["logical_name"])
                content = self.library.read({"path": f"{name}/{entry['sha256']}.png", "sha256": entry["sha256"]})
                decode_image(content)
                if not content.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("Asset image must be PNG")
            except (ValueError, OSError) as error:
                raise ValueError(f"Asset {entry['logical_name']}/{entry['sha256']}: {error}") from error
            checked.append((content, entry))
        result = {"content": [], "details": {"images": []}}
        for index, (content, entry) in enumerate(checked, 1):
            image = self.image(content, entry, index)
            result["content"].extend(image["content"])
            result["details"]["images"].append(image["details"])
        return result

    def action_contracts(self):
        """读取已注册 Trusted Action 的分类、签名和说明。observe.ocr 的 det_options 在这里查询。"""
        return self.text({"actions": [
            {"logical_name": name, "classification": action.classification,
             "signature": str(inspect.signature(action.execute)), "docstring": inspect.getdoc(action.execute)}
            for name, action in application_actions().items()]})

    def capture(self, *, auto_park_cursor: bool = True):
        """每次请求重新发现、恢复并置前唯一窗口；聚焦等待可被取消。"""
        self.checkpoint()
        platform = self.platform if self.platform is not None else WindowsWindowPlatform(checkpoint=self.checkpoint)
        if self.platform is None and hasattr(platform, "configure_capture"):
            platform.configure_capture(self.capture_settings_root)
        session = FocusedAutomationSession(platform, lambda event, fields: self.log.record({"type": event, **fields}))
        session.capture(auto_park_cursor=auto_park_cursor)
        self.checkpoint()
        path = self.log.path / f"tool-{self.sequence}-screenshot.png"
        metadata = session.save(path)
        self.log.store.register_image(path)
        return session, metadata, path

    def test_list(self, logical_name=None):
        """按入口和历次实际调用的逻辑名查用例。"""
        from .case_library import Library
        return self.text({"items": Library(self.host.service.data_root).items(logical_name)})

    def test_save(self, case_id, case: dict):
        """保存独立用例 {logical_name,inputs,run_state,start,scenes:{a:{frame_id,transitions:[{key:"p",to:"b"}]},b:{frame_id,goal:true}},expected_return?}。转换可用 click:[x,y,w,h]、drag:[起点区域,终点区域]、after:秒。可复用原 image。"""
        from .case_library import Library
        return self.text(Library(self.host.service.data_root).save(self, case_id, case))

    def test_read(self, case_id=None, scene=None, run_id=None, call_id: int = None):
        """读取用例和可选场景原图。或传 run_id、call_id 从历史调用提取起点，缺图须补。"""
        from .case_library import Library
        lib = Library(self.host.service.data_root)
        if run_id is not None:
            from .run_logs import trace_records, image_path
            from .workbench_probe import Probe, Frame
            from .recognition import decode_image
            import cv2
            root, trace_id = self.run_location(run_id)
            case = None
            for event in trace_records(root, trace_id, check=self.checkpoint):
                if not event:
                    continue
                if event.get("call_id") == call_id and event.get("event") == "component_started":
                    case = dict(logical_name=event["logical_name"], inputs=event["inputs"], start="initial",
                                scenes={"initial": {"goal": True}})
                if case is None:
                    continue
                if event.get("call_id") == call_id and event.get("event") in {"component_returned", "component_failed"}:
                    if "return_value" in event:
                        case["expected_return"] = event["return_value"]
                    break
                if not case["scenes"]["initial"].get("frame_id"):
                    for evidence in (event.get("debug_image"), event.get("return_value")):
                        if isinstance(evidence, dict) and evidence.get("evidence_id"):
                            path = image_path(root, trace_id, evidence)
                            if path and path.is_file():
                                bgr = decode_image(path.read_bytes())
                                frame = Frame(self, cv2.cvtColor(bgr, cv2.COLOR_BGR2BGRA).tobytes(), bgr.shape[1::-1])
                                Probe(self).remember(frame)
                                case["scenes"]["initial"]["frame_id"] = frame.id
                                break
            if case is None:
                raise ValueError("未找到组件调用。")
            return self.text(case)
        case = lib.case(case_id)
        if scene is None:
            return self.text(case)
        return self.image(lib.image(case_id, case["scenes"][scene]["image"]).read_bytes(), {"case": case, "scene": scene})

    def test_history(self, case_id, limit=5):
        """返回历史执行过程和当时的用例。"""
        from .case_library import Library
        return self.text({"history": Library(self.host.service.data_root).history(case_id, limit)})

    def run_test(self, case_id=None, logical_name=None, manifest_id=None):
        """按用例或关联组件离线执行，省略筛选运行全部，默认使用当前草稿。"""
        from .case_library import Library
        lib = Library(self.host.service.data_root)
        ids = [case_id] if case_id else [c["id"] for c in lib.items(logical_name)]
        return self.text({"results": [lib.run(self, key, manifest_id) for key in ids]})

    def screenshot(self, frame_id=None, region=None, grid=False, ocr=False):
        """获取原图和 frame_id，或复用最近 16 帧。可裁剪、叠加网格、识别原图文字。"""
        from .workbench_probe import Probe
        probe = Probe(self)
        frame = probe.frame(frame_id) if frame_id else probe.capture()
        if ocr:
            frame.info["ocr"] = frame.ocr(region=region)
        return probe.show(frame, region, grid)

    def run_probe(self, code):
        """可信 Python，print 输出。f=probe.capture() 或 probe.frame(id)，f.crop/ocr/match/color，probe.show(f, region=None, grid=False, mark=None)，probe.click/key_press/drag/sleep。"""
        from .workbench_probe import Probe
        return Probe(self).execute(code)

    def game_screenshot(self, *, auto_park_cursor: bool = True):
        """返回同次原图、网格图及默认设置的完整 OCR；识别失败保留图片并说明错误，不支持韩文。

        Workflow 的局部识别与检测调参见 action_contracts 中的 observe.ocr。
        """
        from .recognition import client_image

        session, metadata, path = self.capture(auto_park_cursor=auto_park_cursor)
        result = self.image(path.read_bytes(), {**metadata, "view": "original"})
        overlay = self.image(self.marked_image(session, grid=True), {"view": "grid", "spacing": 40}, 2)
        result["content"].extend(overlay["content"])
        result["details"]["grid"] = overlay["details"]
        def checkpoint():
            self.checkpoint()
            session.check(record=False)

        try:
            recognized = self.ocr_service.recognize(client_image(session.image, session.size), checkpoint=checkpoint)
            ocr = {"ocr": {"observation": session.observation, **recognized}}
        except UserInterruption:
            raise
        except Exception as error:
            # 窗口失效或取消不能被 OCR 降级掩盖。
            checkpoint()
            details = error_details(error, "tool:game_screenshot:ocr", keys=self.log.keys)
            ocr = {"ocr_error": details}
        checkpoint()
        result["content"].extend(self.text(ocr)["content"])
        result["details"].update(ocr)
        return result

    @staticmethod
    def marked_image(session, *, grid=False, region=None):
        """只在复制的像素上画辅助线，不污染原始截图和模板。"""
        import cv2
        from .recognition import client_image
        image = client_image(session.image, session.size)
        width, height = session.size
        if grid:
            for x in range(0, width, 40):
                cv2.line(image, (x, 0), (x, height - 1), (0, 255, 255), 1)
                cv2.putText(image, str(x), (x + 2, 12), cv2.FONT_HERSHEY_SIMPLEX, .3, (0, 255, 255), 1)
            for y in range(0, height, 40):
                cv2.line(image, (0, y), (width - 1, y), (0, 255, 255), 1)
                cv2.putText(image, str(y), (2, max(12, y - 2)), cv2.FONT_HERSHEY_SIMPLEX, .3, (0, 255, 255), 1)
        if region is not None:
            x, y, w, h = (region[key] for key in ("x", "y", "width", "height"))
            for column in (x, min(width - 1, x + w)):
                cv2.line(image, (column, 0), (column, height - 1), (0, 0, 255), 1)
            for row in (y, min(height - 1, y + h)):
                cv2.line(image, (0, row), (width - 1, row), (0, 0, 255), 1)
        ok, encoded = cv2.imencode(".png", image)
        if not ok:
            raise ValueError("辅助图 PNG 编码失败。")
        return encoded.tobytes()

    def preview_crop(self, logical_name, region, threshold=.9, tags=None):
        """从新截图预览裁剪及同图匹配；仅留交互证据，不加入活跃素材库。"""
        from .recognition import client_image, decode_image, detect_template
        asset_name(logical_name)
        tags = self.library.tags(tags)
        session, metadata, _ = self.capture()
        content, area = self.library.crop_content(session.image, session.size, region)
        matches = detect_template(client_image(session.image, session.size), decode_image(content), threshold=threshold)
        for match in matches:
            match["centerxy"] = (match["x"] + match["width"] // 2, match["y"] + match["height"] // 2)
        identity = uuid.uuid4().hex
        details = {"preview_id": identity, "logical_name": logical_name, "region": area, "tags": tags,
                   "threshold": threshold, "matches": matches, "match_count": len(matches),
                   "source_screenshot": metadata["path"], "interaction_id": self.log.identity}
        result = self.image(self.marked_image(session, region=area), {**details, "view": "crop_region"})
        crop = self.image(content, {"view": "crop"}, 2)
        result["content"].extend(crop["content"])
        result["details"]["crop"] = crop["details"]
        self.checkpoint()
        self.previews[identity] = {"pixels": session.image, "size": session.size,
                                   "observation": session.observation, **details}
        return result

    def crop_asset(self, preview_id):
        """只保存本对话已预览的原始像素，不重新截图或接受外部路径。"""
        if not isinstance(preview_id, str) or preview_id not in self.previews:
            raise ValueError("未知或已失效的 preview_id；请重新调用 preview_crop，不能引用其他对话或重启前的预览。")
        preview = self.previews[preview_id]
        self.checkpoint()
        result = self.library.save_crop(preview["logical_name"], preview["pixels"], preview["size"],
                                        preview["region"], run_id=None, observation=preview["observation"],
                                        tags=preview["tags"], preserve_existing_tags=True)
        # 来源同时指向独立留存的完整截图，不能依赖下次会被替换的 Candidate。
        result["source_screenshot"] = preview["source_screenshot"]
        result["preview_id"] = preview_id
        result["interaction_id"] = self.log.identity
        from .runtime import atomic_write_json
        atomic_write_json(self.library.data_root / "asset-provenance" / f"{result['provenance_id']}.json", result)
        return self.image(self.library.read({"path": result["path"], "sha256": result["sha256"]}), result)

    def remove_asset(self, logical_name, sha, reason, explicit_user_request=False):
        """默认取得本次人工确认，再截图归档并移除活跃图片及标签；明确用户要求可直接执行。"""
        asset_name(logical_name)
        self.library.read({"path": f"{logical_name}/{sha}.png", "sha256": sha})
        if type(explicit_user_request) is not bool:
            raise ValueError("explicit_user_request 必须是布尔值。")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("移除 Asset 必须提供非空理由。")
        if not explicit_user_request:
            if "request_feedback" not in self.allowed:
                raise ValueError("用户未明确要求归档，当前入口也无人工反馈权限。")
            confirmation = f"确认归档 {logical_name}/{sha}"
            feedback = self.request_feedback(
                f"请求归档素材：{logical_name}\nSHA：{sha}\n理由：{reason}\n"
                "归档后将立即退出共享库匹配，影响所有 Session。保留原图及标签供恢复。\n"
                f"允许归档请输入以下完整文字并提交；否则跳过：\n{confirmation}")["details"]
            if feedback["status"] != "confirmed" or feedback.get("text", "").strip() != confirmation:
                return self.text({"removed": False, "logical_name": logical_name, "sha256": sha, "feedback": feedback})
        self.checkpoint()
        _, _, path = self.capture()
        result = self.library.remove(logical_name, sha, reason, path.read_bytes(), checkpoint=self.checkpoint)
        return self.text(result)

    def restore_asset(self, logical_name, sha):
        """按原逻辑名和完整哈希恢复最新归档；权限由调用入口统一检查。"""
        return self.text(self.library.restore(logical_name, sha, checkpoint=self.checkpoint))

    def merge_gift_assets(self, source, target, preview=True, keep_names=None, preference=None):
        """预览或经人工确认合并两件重复饰品；确认后复核来源和设置。"""
        from .gift_asset_merge import gift_merge_plan, commit_gift_merge
        plan = gift_merge_plan(self.library, source, target, keep_names, preference)
        if preview or plan["conflicts"]:
            return self.text(plan)
        confirmation = f"确认合并 {source} → {target}"
        pictures = tuple(
            (name, self.library.read({"path": f"{name}/{sha}.png", "sha256": sha}))
            for name, entry in plan["assets"].items() for sha in entry["hashes"][:1]
        )
        summary = {key: plan[key] for key in ("source", "target", "changes", "preferences", "preference")}
        feedback = self._feedback(
            json.dumps(summary, ensure_ascii=False, indent=2) + f"\n旧素材路径将退役。请输入：{confirmation}",
            pictures=pictures,
        )["details"]
        if feedback["status"] != "confirmed" or feedback.get("text", "").strip() != confirmation:
            return self.text({"merged": False})
        self.checkpoint()
        if plan != gift_merge_plan(self.library, source, target, keep_names, preference):
            raise ValueError("素材或偏好已变化，请重新预览合并。")
        commit_gift_merge(self.library, plan)
        if self.host is not None:
            self.host.service.invalidate_page_settings("mirror.settings")
        return self.text({"merged": True, "source": source, "target": target})
