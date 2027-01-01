"""队伍全灭后终止本场镜牢探索：寻路页齿轮 → Dungeon Progress → Forfeit → 结算页交回上层。

镜牢的队伍可以不全选，本场队伍全灭后游戏不会自己走到 Defeat 结算：全灭失败弹窗按
Accept results 接受结果后又回到寻路页继续。本子流程由 task.mirror 在读到全灭标记后调用，
在寻路页打开 Dungeon Progress 弹窗点 Forfeit 终止本场探索，由游戏自己给出 Defeat 结算，
后面的收尾与放弃奖励仍走既有流程（step.mirror_defeat_confirm → 结算页 → 收尾判定）。
"""
from lalc import ExecutionFailure, RunContext, sub_workflow, ocr_condition_args

# 寻路页判定统一用 sub_workflow.mirror_pathfind 的 condition
# （右上角三颗按钮 + 齿轮命中 ≥3 个），本层不再自己数按钮
# Dungeon Progress 弹窗与它上面的放弃确认弹窗都落在这块区域（与 step.mirror_halt 一致）
POPUP_REGION = {"x": 210, "y": 90, "width": 850, "height": 510}
PROGRESS_KEYWORD = "dungeonprogress"
# 放弃确认弹窗的文字标记（中英文）：与 step.mirror_forfeit 的判据一致。
# 现场实测正文是「Quit exploring the dungeon?」（标题 Pause Exploration），不是 Forfeit，
# 所以同时认 quit exploring／退出探索，避免把确认弹窗当成未知页而反复去点齿轮。
FORFEIT_LABELS = ("forfeit", "quitexploring", "放弃", "退出探索")
MAX_ROUNDS = 20


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，保留汉字，避免 OCR 断行影响弹窗文字匹配。"""
    return normalize_match_text(text)


def _screen_items(ctx: RunContext) -> list[dict]:
    """对当前帧整屏 OCR 一次，返回全部条目；本轮区域文字判断都从这份结果里过滤。"""
    return list((ctx.action("observe.ocr") or {}).get("items") or [])


def _region_text(items: list[dict], region: dict[str, int]) -> str:
    """从整屏 OCR 结果里挑出中心落在该区域的条目，返回规范化小写文本；不刷新截图。"""
    left = int(region["x"])
    top = int(region["y"])
    right = left + int(region["width"])
    bottom = top + int(region["height"])
    parts: list[str] = []
    for item in items:
        center = item.get("centerxy") or (0, 0)
        x, y = int(center[0]), int(center[1])
        if left <= x <= right and top <= y <= bottom:
            text = str(item.get("text", ""))
            if text:
                parts.append(text)
    return _norm(" ".join(parts))


def _items(
    ctx: RunContext,
    ocr_texts: list[str] | None,
    ocr_centers: list[list[int]] | None,
) -> list[dict]:
    """把调用方同一帧的 OCR 文字／中心点还原成条目；没传就自己读一次当前帧（不刷新截图）。"""
    if ocr_texts is None or ocr_centers is None or len(ocr_texts) != len(ocr_centers):
        return _screen_items(ctx)
    return [
        {"text": text, "centerxy": point}
        for text, point in zip(ocr_texts, ocr_centers) if len(point) == 2
    ]


def condition(
    ctx: RunContext,
    *,
    ocr_texts: list[str] | None = None,
    ocr_centers: list[list[int]] | None = None,
) -> bool:
    """终止探索弹窗观察函数：Dungeon Progress 弹窗或放弃确认弹窗在时为真，只识别不点击。

    寻路页本身不算本流程（由 sub_workflow.mirror_pathfind.condition 判定），
    弹窗区域与中英文放弃文案与 execute 同一份（不再由上层重复维护）。
    调用方本帧已有整屏 OCR 时传 ocr_texts／ocr_centers 复用，不重复识别。
    """
    popup = _region_text(_items(ctx, ocr_texts, ocr_centers), POPUP_REGION)
    return PROGRESS_KEYWORD in popup or any(label in popup for label in FORFEIT_LABELS)


@sub_workflow
def execute(ctx: RunContext) -> dict[str, str | bool]:
    """
    每轮重新观察一次，按当前画面推进一步：
    先处理正常加载／联网过渡；Dungeon Progress 弹窗或放弃确认弹窗在时只调一次
    step.mirror_forfeit（点 Forfeit 或点确认弹窗的 Confirm）；两者都不在但仍在寻路页时
    调一次 step.mirror_exit_open_settings 打开弹窗；既没有弹窗也不在寻路页时判定已离开，
    直接交回 task.mirror，由它按新画面（Defeat 结算页等）重新分派。
    本层不判断结算是否完成，也不推进结算页；同一分支连续超过 12 次命中或总轮数耗尽时失败。
    """
    previous_branch = ""
    consecutive_hits = 0

    def hit(branch: str) -> None:
        """同一分支前十二次可执行，第十三次在输入前报错。"""
        nonlocal previous_branch, consecutive_hits
        consecutive_hits = consecutive_hits + 1 if branch == previous_branch else 1
        previous_branch = branch
        if consecutive_hits > 12:
            raise ExecutionFailure("workflow_branch_limit", f"连续第13次命中分支：{branch}")

    for round_index in range(1, MAX_ROUNDS + 1):
        meta = ctx.action("observe.capture_screen")
        # 每轮只做一次整屏 OCR：弹窗与确认提示的文字判据都从这份结果里按区域过滤
        items = _screen_items(ctx)
        if ctx.condition(
            "step.wait_normal_transition",
            width=meta["width"],
            height=meta["height"],
            **ocr_condition_args({"items": items}),
        ):
            # 通用等待不是业务分支：等待后业务分支重新从 1 计数
            previous_branch = ""
            consecutive_hits = 0
            ctx.call("step.wait_normal_transition")
            continue
        popup = _region_text(items, POPUP_REGION)
        if PROGRESS_KEYWORD in popup:
            hit("step.mirror_forfeit#forfeit")
            ctx.log(
                f"第{round_index}轮：Dungeon Progress 弹窗在，只点一次 Forfeit 终止本场探索"
            )
            ctx.call("step.mirror_forfeit")
            continue
        if any(label in popup for label in FORFEIT_LABELS):
            hit("step.mirror_forfeit#confirm")
            ctx.log(f"第{round_index}轮：放弃确认弹窗在，只点一次 Confirm")
            ctx.call("step.mirror_forfeit")
            continue
        if ctx.condition("sub_workflow.mirror_pathfind"):
            hit("step.mirror_exit_open_settings")
            ctx.log(
                f"第{round_index}轮：仍在寻路页（寻路页 condition 成立：三颗按钮＋齿轮命中 ≥3 个），"
                "点齿轮打开 Dungeon Progress 弹窗"
            )
            ctx.call("step.mirror_exit_open_settings")
            continue
        ctx.log(
            f"第{round_index}轮：Dungeon Progress 弹窗与寻路页标识都不在，终止流程交回上层，"
            "由新画面（Defeat 结算页等）继续分派",
            level="warning",
            screenshot=True,
        )
        return {"completed": True, "reason": "已离开寻路页或弹窗已关闭", "page": "left"}
    raise ExecutionFailure("mirror_forfeit_rounds_exhausted", "终止本场镜牢探索的预算耗尽")
