"""独立开发资料。图片按内容保存，历史回放引用当时的用例。"""
import hashlib
import json
import re
import time
import uuid
from copy import deepcopy
from datetime import datetime, timezone

from .game_version import observe_game_version
from .recognition import decode_image
from .run_context import RunState
from .runtime import WorkflowExecutor, RunGate, InputValidationError, atomic_write_json
from .workbench_probe import Frame, Probe


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


class Library:
    """测试只按逻辑名绑定组件，运行时再选择草稿或已发布版本。"""

    def __init__(self, root):
        self.root = root / "test_library"

    def directory(self, case_id):
        if not re.fullmatch("[a-z0-9][a-z0-9_-]{0,79}", case_id):
            raise ValueError("用例 ID 仅允许小写英文、数字、下划线和短横线。")
        return self.root / ("case-" + case_id)

    def case(self, case_id):
        return read(self.directory(case_id) / "case.json")

    def image(self, case_id, digest):
        if not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("无效测试图片。")
        return self.directory(case_id) / (digest + ".png")

    def history(self, case_id, limit=10):
        files = sorted(self.directory(case_id).glob("result-*.json"), reverse=True)
        return [read(p) for p in files[:limit]]

    def items(self, logical_name=None):
        rows = []
        for path in sorted(self.root.glob("case-*/case.json")):
            case = read(path)
            history = self.history(case["id"], None)
            related = {case["logical_name"]}
            for result in history:
                related.update(result["components"])
            if logical_name is None or logical_name in related:
                rows.append({k: v for k, v in case.items() if k != "scenes"} |
                            dict(components=sorted(related), status=history[0]["status"] if history else None))
        return rows

    def save(self, tools, case_id, case):
        case = deepcopy(case)
        folder = self.directory(case_id)
        scenes = case["scenes"]
        if not case["logical_name"] or case["start"] not in scenes or not any(s.get("goal") is True for s in scenes.values()):
            raise ValueError("需要入口逻辑名、初始场景及目标场景。")
        RunState(**case.get("run_state", {}))
        if type(case.get("inputs", {})) is not dict:
            raise ValueError("inputs 应为对象。")
        folder.mkdir(parents=True, exist_ok=True)
        for scene in scenes.values():
            for edge in scene.get("transitions", []):
                if edge["to"] not in scenes or len(edge.keys() & {"key", "click", "drag", "after"}) != 1:
                    raise ValueError("每条转换需要一个动作和有效目标。")
                for rect in ([edge["click"]] if "click" in edge else edge.get("drag", [])):
                    if len(rect) != 4 or any(type(i) is not int for i in rect) or min(rect[2:]) < 1:
                        raise ValueError("区域需要 [x,y,width,height]。")
                if "drag" in edge and len(edge["drag"]) != 2:
                    raise ValueError("拖动需要起点和终点区域。")
                if "after" in edge and not (0 < edge["after"] <= 3600):
                    raise ValueError("等待转换时间无效。")
            if "frame_id" in scene:
                data = Probe(tools).frame(scene.pop("frame_id")).png()
                scene["image"] = hashlib.sha256(data).hexdigest()
                self.image(case_id, scene["image"]).write_bytes(data)
            if not scene.get("image") or not self.image(case_id, scene["image"]).is_file():
                raise ValueError("场景缺图，请先提供 frame_id。")
        version = observe_game_version(self.root.parent)["game_version"]
        created = self.case(case_id)["created_game_version"] if (folder/"case.json").exists() else version
        case.update(id=case_id, created_game_version=created, updated_game_version=version)
        atomic_write_json(folder/"case.json", case)
        return case

    def run(self, tools, case_id, manifest_id=None):
        case = self.case(case_id)
        replay = Replay(self, tools, case)
        manager = tools.host.manager
        started = time.monotonic()
        result = dict(case=case, target=manifest_id or "draft", events=replay.events,
                      recorded_at=datetime.now(timezone.utc).isoformat())
        try:
            manifest = manager.load(manifest_id).loaded if manifest_id else manager.load_draft(tools.host.candidate/"manifest.json")
            if manifest is None:
                raise ValueError("Manifest 不可用。")
            name = case["logical_name"]
            if name not in manifest.components:
                result.update(status="missing_component")
            else:
                value = replay.execute(manifest)
                status = "passed"
                if replay.unexpected:
                    status = "unexpected_action"
                elif not replay.scene.get("goal"):
                    status = "goal_not_reached"
                elif "expected_return" in case and case["expected_return"] != value:
                    status = "wrong_return"
                result.update(status=status, value=value)
        except InputValidationError as exc:
            result.update(status="incompatible", error=str(exc))
        except Exception as exc:
            tools.checkpoint()
            result.update(status="unexpected_action" if replay.unexpected else "error", error=str(exc))
        result.update(components=sorted(replay.components), duration_ms=round((time.monotonic()-started)*1000),
                      final_scene=replay.current, virtual_seconds=replay.clock)
        atomic_write_json(self.directory(case_id)/f"result-{time.time_ns()}-{uuid.uuid4().hex}.json", result)
        return result


class OfflineExecutor(WorkflowExecutor):
    """子调用不进入自动恢复、版本选择或修复流程。"""

    def _invoke_entry(self, logical_name, component, arguments, parent_call_id):
        return self._invoke_component(logical_name, component, arguments, parent_call_id=parent_call_id)


class Replay:
    """只有动作和模拟时间推动场景，重复观察不消耗画面。"""

    def __init__(self, library, tools, case):
        self.library, self.tools, self.case = library, tools, case
        self.current = case["start"]
        self.events, self.components = [], {case["logical_name"]}
        self.clock = self.entered = self.observation = 0
        self.unexpected = False
        self.frame = self.captured_scene = None

    @property
    def scene(self):
        return self.case["scenes"][self.current]

    def emit(self, event, fields):
        self.tools.checkpoint()
        if len(self.events) >= 5000:
            raise ValueError("测试事件过多，请检查循环。")
        if event == "component_started":
            self.components.add(fields["logical_name"])
        self.events.append(dict(event=event, scene=self.current, seconds=self.clock, data=fields))

    def capture(self, save, **options):
        import cv2
        image = decode_image(self.library.image(self.case["id"], self.scene["image"]).read_bytes())
        height, width = image.shape[:2]
        self.frame = Frame(self.tools, cv2.cvtColor(image, cv2.COLOR_BGR2BGRA).tobytes(), (width, height))
        self.observation += 1
        self.captured_scene = self.current
        return dict(width=width, height=height, observation=self.observation, captured_at=str(self.clock))

    def evidence(self):
        if self.captured_scene is None:
            raise ValueError("尚未截图。")
        return {"observation": self.observation, "scene": self.captured_scene}

    def control(self, op, args):
        def inside(rect, prefix=""):
            x, y, w, h = rect
            return x <= args[prefix+"x"] < x+w and y <= args[prefix+"y"] < y+h

        self.clock += args.get("seconds", 0)
        for edge in self.scene.get("transitions", []):
            if ((op == "key_press" and "key" in edge and args["key"].lower() == edge["key"].lower())
                    or (op == "click" and "click" in edge and inside(edge["click"]))
                    or (op == "drag" and "drag" in edge and inside(edge["drag"][0]) and inside(edge["drag"][1], "end_"))
                    or (op == "wait" and "after" in edge and self.clock-self.entered >= edge["after"])):
                self.emit("transition", dict(action=op, inputs=args, to=edge["to"]))
                self.current, self.entered = edge["to"], self.clock
                return
        if op != "wait":
            self.unexpected = True
            raise ValueError(f"{self.current} 未定义 {op} {args}")

    def execute(self, manifest):
        gate = RunGate()
        gate.checkpoint = self.tools.checkpoint
        executor = OfflineExecutor(manifest, gate, self.emit, manifest_manager=self.tools.host.manager, capture_screen=self.capture, control_input=self.control,
            match_asset=lambda *a, **kw: self.frame.match(*a, **kw),
            color_ratio=lambda *a: self.frame.color(*a), ocr=lambda **kw: self.frame.ocr(**kw),
            run_state=RunState(**self.case.get("run_state", {})), recovery_limit=0,
            game_language=self.tools.host.service.game_language, save_screenshot=self.evidence,
            observation_evidence=lambda: self.evidence() if self.frame else {"image_unavailable": True})
        executor.virtual_time = lambda: self.clock
        name = self.case["logical_name"]
        return executor._invoke_entry(name, manifest.components[name], self.case.get("inputs", {}), None)
