"""镜牢战斗准备。每次只推进选人或提交，交回 Task 重新观察。"""
from lalc import RunContext, sub_workflow, ExecutionFailure

RUNTIME_KEY = "mirror.runtime"
TEAM_SELECTED_KEY = "battle_team_selected"
# 战斗准备页连续读不到开始战斗／Battle 的次数：此时 Step 不按 Enter、先尝试 Clear Selection 重置，
# 本层复位出战顺序标记后下一轮重选罪人；连续超过 MAX_PREPARE_MISSES 次报错，避免重置与重选无限交替
PREPARE_MISSES_KEY = "prepare_submit_misses"
MAX_PREPARE_MISSES = 3

def _write_runtime(ctx: RunContext, key: str, value: bool | int | str, warning: str) -> bool:
    """只更新指定镜牢字段，保留同一运行中其他步骤写入的值。"""
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log(warning, level="warning")
        return False
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[key] = value
    settings[RUNTIME_KEY] = runtime
    return True


def _team_selected(ctx: RunContext) -> bool:
    """本场镜牢是否已经选过出战顺序；没有记录时按还没选过处理。"""
    runtime = (ctx.run_state.settings or {}).get(RUNTIME_KEY)
    return isinstance(runtime, dict) and runtime.get(TEAM_SELECTED_KEY) is True


def _set_team_selected(ctx: RunContext, selected: bool) -> None:
    """
    记录本场镜牢的出战顺序状态；新一场镜牢开始时复位为 False。
    首次写入时 RunState 里还没有这个记录，拿到的是空 dict，
    必须写回 settings 并立即赋值，否则记录不生效，下一场战斗准备仍会被当成没选过而再清空一次。
    """
    if not _write_runtime(ctx, TEAM_SELECTED_KEY, selected, "RunState.settings 不可写，无法记录本场镜牢的出战顺序状态"):
        return
    ctx.log(f"记录本场镜牢出战顺序状态 {TEAM_SELECTED_KEY}={selected}")


def _prepare_misses(ctx: RunContext) -> int:
    """本场镜牢连续在战斗准备页读不到提交按钮的次数；没有记录时按 0 处理。"""
    runtime = (ctx.run_state.settings or {}).get(RUNTIME_KEY)
    if isinstance(runtime, dict):
        value = runtime.get(PREPARE_MISSES_KEY)
        if isinstance(value, int) and value >= 0:
            return value
    return 0


def _set_prepare_misses(ctx: RunContext, value: int) -> None:
    """记录本场镜牢连续读不到提交按钮的次数；成功提交或页面变化时由本层清零。"""
    if not _write_runtime(ctx, PREPARE_MISSES_KEY, value, "RunState.settings 不可写，无法更新战斗准备页提交失败次数"):
        return


@sub_workflow
def execute(ctx: RunContext, *, team: int) -> None:
    """重入时重新验证准备页，实际动作由 Step 再核对。"""
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.confirm_team_battle"):
        return
    if not _team_selected(ctx):
        ctx.call("step.select_team_sinners", team_index=team, first_clear_selection=True)
        _set_team_selected(ctx, True)
    else:
        confirmed = ctx.call("step.confirm_team_battle") or {}
        ctx.log(f"战斗准备页提交结果：{confirmed}")
        reason = str(confirmed.get("reason") or "")
        if str(confirmed.get("submitted")) == "true":
            _set_prepare_misses(ctx, 0)
        elif reason == "no_participants":
            # 参战人数为 0 时「开始战斗」是灰色不可点，按 Enter 不会推进（Run 998 现场：进入战斗节点后
            # 准备页停在 0/12，本层按「本场已选过出战顺序」只做提交，连续 7 轮空转撞分支上限）。
            # 这里复位出战顺序标记，下一轮按队伍配置重新选择罪人把参战人数补上。
            _set_team_selected(ctx, False)
            ctx.log(
                "战斗准备页参战人数为 0（开始战斗不可点）：本轮不按 Enter，"
                "复位出战顺序标记，下一轮按队伍配置重新选择罪人",
                level="warning",
                screenshot=True,
            )
        elif reason == "submit_text_unreadable":
            misses = _prepare_misses(ctx) + 1
            _set_prepare_misses(ctx, misses)
            ctx.log(
                f"战斗准备页未读到开始战斗／Battle（第{misses}次）：不按 Enter；"
                "Step 已尝试 Clear Selection 重置，下一轮按队伍配置重新选择罪人顺序",
                level="warning",
            )
            if misses >= MAX_PREPARE_MISSES:
                raise ExecutionFailure(
                    "prepare_submit_unreadable",
                    f"连续{misses}次在战斗准备页读不到开始战斗／Battle，重置选择后仍无法提交",
                )
            _set_team_selected(ctx, False)
        else:
            ctx.log(f"战斗准备页未提交（{reason}），本轮不动作，交下一轮重新观察")
