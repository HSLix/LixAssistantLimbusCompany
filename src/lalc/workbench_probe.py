"""开发与运行修复的临时图像分析和可信 Python 入口。"""
import copy
import io
import uuid

from .recognition import checked_region, client_image, color_ratio
from .manifest import LoadedManifest
from .runtime import RunGate, WorkflowExecutor, _Frame


class Frame:
    """不可变像素快照。裁剪、标记和识别均不修改原帧。"""

    def __init__(self, tools, image, size, captured_at=None, cached=False):
        self.tools, self.image, self.size = tools, image, size
        self.id = uuid.uuid4().hex
        self.info = dict(frame_id=self.id, captured_at=captured_at, cached=cached, size=size)

    def crop(self, region=None):
        r = checked_region(region, *self.size)
        x, y = r["x"], r["y"]
        return client_image(self.image, self.size)[y:y+r["height"], x:x+r["width"]].copy()

    def png(self, region=None, grid=False, mark=None):
        import cv2
        if grid or mark:
            data = self.tools.marked_image(self, grid=grid, region=mark)
            if region is None:
                return data
            from .recognition import decode_image
            r = checked_region(region, *self.size)
            x, y = r["x"], r["y"]
            image = decode_image(data)[y:y+r["height"], x:x+r["width"]]
        else:
            image = self.crop(region)
        return cv2.imencode(".png", image)[1].tobytes()

    def match(self, name, **options):
        return self.tools.library.match(name, self.image, self.size, run_id=None, observation=1,
            emit=lambda *_: None, record_usage=False, _checkpoint=self.tools.checkpoint, **options)

    def color(self, color, region=None, tolerance=0):
        return color_ratio(self.image, self.size, color, region, tolerance)

    def ocr(self, **options):
        return self.tools.ocr_service.recognize(self.crop(), checkpoint=self.tools.checkpoint, **options)


class Probe:
    """每次脚本独立清理输入会话，运行修复沿用原执行器的接管检查。"""

    def __init__(self, tools):
        self.tools = tools
        self.frames = vars(tools.host or tools).setdefault("_probe_frames", {})
        self.images = []
        self.local = None

    def capture(self):
        self.tools.checkpoint()
        service = getattr(self.tools.host, "service", None)
        cached = service is not None and service._state["phase"] == "running" and self.tools.runtime_gate is None
        if cached:
            session = service._focused_session
            if session is None or session.image is None:
                raise ValueError("运行中尚无缓存帧。")
        else:
            session, _, _ = self.tools.capture(auto_park_cursor=False)
        frame = Frame(self.tools, bytes(session.image), session.size, session.captured_at, cached)
        return self.remember(frame)

    def remember(self, frame):
        self.frames[frame.id] = (frame.image, frame.size, dict(frame.info))
        while len(self.frames) > 16:
            self.frames.pop(next(iter(self.frames)))
        return frame

    def frame(self, frame_id):
        if frame_id not in self.frames:
            raise ValueError("帧已过期，请重新截图。")
        pixels, size, info = self.frames[frame_id]
        frame = Frame(self.tools, pixels, size)
        frame.id, frame.info = frame_id, dict(info)
        return frame

    def show(self, frame, region=None, grid=False, mark=None):
        result = self.tools.image(frame.png(region, grid, mark), frame.info, len(self.images)+1)
        self.images.append(result)
        return result

    def action(self, name, **args):
        self.tools.checkpoint()
        service = self.tools.host.service
        if self.tools.runtime_gate is not None:
            executor = service._active_executor
        else:
            if service._state["phase"] == "running":
                raise ValueError("运行中不能注入开发动作。")
            if self.local is None:
                def emit(event, fields):
                    self.tools.log.record({"type": event, **fields})
                local = self.local = copy.copy(service)
                local._emit = emit
                local._gate = RunGate()
                local._gate.checkpoint = self.tools.checkpoint
                local._input_session = local._focused_session = None
                local._active_executor = WorkflowExecutor(LoadedManifest({"manifest_id": "probe"}, {}, {}),
                    local._gate, emit, manifest_manager=self.tools.host.manager, control_input=local._control_input, check_input=local._check_input)
            executor = self.local._active_executor
        executor._frames.append(_Frame("probe", "probe", "step", "execute", executor._allocate_call_id()))
        try:
            return executor.context.action(name, **args)
        finally:
            executor._frames.pop()

    def click(self, x, y):
        self.action("control.click", x=x, y=y)

    def key_press(self, key):
        self.action("control.key_press", key=key)

    def drag(self, x, y, end_x, end_y, seconds=2.5):
        self.action("control.drag", x=x, y=y, end_x=end_x, end_y=end_y, seconds=seconds)

    def sleep(self, seconds):
        self.action("observe.wait", seconds=seconds)

    def execute(self, code):
        output = io.StringIO()
        try:
            exec(compile(code, "<probe>", "exec"), {"probe": self,
                "print": lambda *a, **kw: print(*a, file=output, **kw)})
            result = self.tools.text({"stdout": output.getvalue(), "images": [r["details"] for r in self.images]})
            for image in self.images:
                result["content"].extend(image["content"])
            return result
        finally:
            if self.local and self.local._input_session:
                self.local._input_session.close()
