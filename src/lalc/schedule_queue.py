"""在唯一 GUI 实例中串行处理 Windows 定时请求。"""

import logging
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .sequence_schedule import valid_id

logger = logging.getLogger(__name__)


class ScheduleQueue:
    """等待手动任务、子会话及后台工作释放后才提交下一条序列。"""

    def __init__(self, coordinator, *, started=False):
        self.coordinator = coordinator
        self.auto_close = started
        self.waiting = []
        self.active = None
        self.close_game = True
        self.target = None
        self.deadline = 0
        self.timer = QTimer()
        self.timer.setInterval(350)
        self.timer.timeout.connect(self.advance)

    def enqueue(self, identity):
        if not valid_id(identity):
            raise ValueError("无效的序列编号")
        user = self.coordinator.user
        if user and (user.owns_run or user.editor.child_busy) and user.running_sequence == identity:
            return
        if identity != self.active and identity not in self.waiting:
            self.waiting.append(identity)
            self.timer.start()

    def advance(self):
        """只在有待处理请求时轮询，避免模态对话中的嵌套事件循环重复启动。"""
        owner = self.coordinator
        if QApplication.activeModalWidget() is not None:
            return
        user = owner.user
        if (user and user.owns_run) or owner.busy(owner.service.status):
            return
        self.active = None
        self.timer.stop()
        if self.deadline or not self.waiting:
            try:
                if self.wait_for_game():
                    self.timer.start()
                    return
            except Exception as error:
                logger.exception("定时执行后无法关闭游戏")
                if user:
                    user.add_warning(str(error))
            self.target = None
            self.deadline = 0
        if not self.waiting:
            if self.auto_close and user and owner.developer is None:
                self.auto_close = False
                user.close()
            return
        identity = self.waiting.pop(0)
        self.active = identity
        try:
            if user is None:
                user = owner.open_window()
            editor = user.editor
            for index, plan in enumerate(editor.plans):
                if plan.get("schedule_id") != identity:
                    continue
                config = plan.get("schedule", {})
                if not config.get("enabled"):
                    return
                self.auto_close &= config["close"]
                self.close_game &= config["close"]
                if not user.use_editor or not plan["steps"]:
                    raise ValueError("执行序列没有可用步骤")
                if editor.store.data.get("environment") == "child" and not editor.background:
                    raise ValueError("当前版本不支持已选择的子会话，已取消定时执行")
                if not getattr(user, "_agent_ready", True):
                    raise ValueError("自动修复配置不完整")
                editor.single = False
                editor.select_plan(index)
                logger.info("定时启动序列 %s", identity)
                user.start_plan(scheduled=True)
                if editor.background:
                    self.target = (editor.child, editor.child.request_number)
                elif user.owns_run:
                    self.target = (None, owner.service.status["run_id"])
                return
            logger.warning("未找到定时序列 %s，已跳过", identity)
        except Exception as error:
            logger.exception("定时执行失败 %s", identity)
            if user:
                user.add_warning(f"定时执行失败：{error}")
        finally:
            self.timer.start()

    def wait_for_game(self):
        """队列结束后只发一次关闭请求，异步等待窗口消失，不强杀游戏。"""
        if not self.close_game or not self.target:
            self.close_game = True
            return False
        child, request_id = self.target
        if child is not None:
            user = self.coordinator.user
            if not user or child is not user.editor.child or request_id != child.request_number:
                return False
            if not child.socket or not child.submitted_run or not child.pid:
                return False
            if not self.deadline:
                child.command("close_game", run=child.submitted_run)
        elif not self.coordinator.service.completed_game(request_id, close=not self.deadline):
            return False
        if not self.deadline:
            self.deadline = time.monotonic() + 20
        if time.monotonic() >= self.deadline:
            raise TimeoutError("游戏退出超时，已保留游戏进程")
        return True
