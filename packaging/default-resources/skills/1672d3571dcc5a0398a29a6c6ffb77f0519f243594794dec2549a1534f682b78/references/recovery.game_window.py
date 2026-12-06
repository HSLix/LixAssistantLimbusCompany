"""目标窗口缺失或游戏进程退出后，恢复本次运行的窗口会话。"""

RECOVERY_SCOPE = "game_window"


def detect(ctx) -> bool:
    """执行器仅在已确认目标窗口不可用时检测本规则。"""
    return True


def recover(ctx) -> None:
    """等待已有游戏，或在确认无游戏进程后启动。"""
    ctx.action("control.start_game")
