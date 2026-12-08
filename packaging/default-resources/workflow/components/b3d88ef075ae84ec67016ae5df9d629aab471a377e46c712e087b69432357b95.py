"""镜牢入口编排：入口链页面全部由本子流程要调用的 Step condition 组合判定，每轮只调一次动作 Step。"""

from lalc import ExecutionFailure, RunContext, sub_workflow, ocr_condition_args

# 客户区固定 1280x720：中央弹窗区域
POPUP_REGION = {"x": 420, "y": 175, "width": 440, "height": 365}
ENTRY_BUTTON_REGION = {"x": 870, "y": 450, "width": 390, "height": 95}
# Drive 页只认右上角那块 inferno／地狱标题文字。旧区域 (640,0)-(1280,360) 太宽，
# 镜牢商店货架上的饰品名「地狱蝶之梦」中心 (778,342) 也落在里面，商店页因此被报成 drive
# （Run 888 第 159~161 轮：task.mirror 连续四轮重调镜牢入口子流程后撞分支上限）。
# 收窄到 (1000,100)-(1220,200)：文字从调用方本帧整屏 OCR 结果里按中心点过滤，不额外截图。
DRIVE_HEADER_REGION = {"x": 1000, "y": 100, "width": 220, "height": 100}
# 入口页上的奖励弹窗区域（1280x720 基准）：本层只按这块区域切好本帧 OCR 文字，
# 是否结算／是不是「当前进度已过期」通知都交给对应 Step 的 condition 判定
REWARD_POPUP_REGION = {"x": 210, "y": 90, "width": 850, "height": 520}


def _screen_items(ctx: RunContext) -> list[dict]:
    """对当前帧整屏 OCR 一次，返回全部条目；本轮区域文字判断都从这份结果里过滤。"""
    return list((ctx.action("observe.ocr") or {}).get("items") or [])


def _in_region(item: dict, region: dict[str, int]) -> bool:
    """该 OCR 条目的中心是否落在给定区域。"""
    center = item.get("centerxy") or (0, 0)
    x, y = int(center[0]), int(center[1])
    return (
        int(region["x"]) <= x <= int(region["x"]) + int(region["width"])
        and int(region["y"]) <= y <= int(region["y"]) + int(region["height"])
    )


def _region_texts(items: list[dict], region: dict[str, int]) -> str:
    """从整屏 OCR 结果里挑出中心落在该区域的条目，返回合并后的小写文本；不刷新截图。"""
    texts = [str(item.get("text", "")) for item in items if _in_region(item, region)]
    return " ".join(text for text in texts if text).lower()


def condition(
    ctx: RunContext, *, ocr_texts: list[str], ocr_centers: list[list[int]],
) -> str | None:
    """
    本子流程的页面判据全部由它要调用的 Step condition 组合而成，本层不再自己维护页面词表：
    中央弹窗（step.mirror_confirm_entry → progress／confirm）、
    入口页奖励弹窗（step.mirror_expired_reward_notice／step.mirror_exploration_reward → reward）、
    入口页（step.mirror_open_entry → entry）、Drive 页（step.mirror_enter_from_drive → drive）、
    主界面（step.open_drive_page → main）。都不成立时返回 None：本子流程在这里没有可执行的动作。
    """
    items = [
        {"text": text, "centerxy": point}
        for text, point in zip(ocr_texts, ocr_centers, strict=True) if len(point) == 2
    ]
    popup = ctx.condition(
        "step.mirror_confirm_entry",
        popup_texts=[item["text"] for item in items if _in_region(item, POPUP_REGION)],
    )
    if popup:
        return popup
    reward_text = _region_texts(items, REWARD_POPUP_REGION)
    if ctx.condition("step.mirror_expired_reward_notice", text=reward_text):
        return "reward"
    if ctx.condition("step.mirror_exploration_reward", text=reward_text):
        return "reward"
    if ctx.condition("step.mirror_open_entry", text=_region_texts(items, ENTRY_BUTTON_REGION)):
        return "entry"
    # Drive 页只按 DRIVE_HEADER_REGION 这块右上角标题区里的 inferno／地狱文字判定，
    # 判据本身由 step.mirror_enter_from_drive.condition 维护
    if ctx.condition(
        "step.mirror_enter_from_drive", text=_region_texts(items, DRIVE_HEADER_REGION)
    ):
        return "drive"
    if ctx.condition("step.open_drive_page", ocr_texts=ocr_texts, ocr_centers=ocr_centers):
        return "main"
    return None


# 点击 Drive 导航后，客户端切到 Drive 页可能比下一轮观察更慢（Run 625：仍停在 Window 主界面约 6 秒，
# 三次点击后第 4 次命中分支直接判失败，故障后现场已经是 Drive 页），因此点击后在分支内做一次有界等待：
# 只有看到 Drive 页／入口页特征才提前结束，等待预算用完就交回循环顶部重新观察，不叠加上一次点击。
DRIVE_WAIT_ROUNDS = 5
DRIVE_WAIT_SECONDS = 1.0


def _wait_drive_page(ctx: RunContext) -> bool:
    """点击后有界观察：认出入口链的下一页（非主界面）就提前返回，未知帧继续等。"""
    for _ in range(DRIVE_WAIT_ROUNDS):
        ctx.action("observe.capture_screen")
        items = _screen_items(ctx)
        page = ctx.condition("sub_workflow.mirror_enter", **ocr_condition_args({"items": items}))
        if page is not None and page != "main":
            return True
        ctx.action("observe.wait", seconds=DRIVE_WAIT_SECONDS)
    return False


@sub_workflow
def execute(ctx: RunContext) -> dict[str, str | bool]:
    """每轮重新截图，用本子流程 condition 判定页面并只调一次动作 Step；不属于入口链的页面交回上层。"""
    previous_branch = ""
    consecutive_hits = 0
    # 「当前进度已过期」通知先点过一次取消：取消后同一通知仍在，说明必须先领取才能进入，
    # 下一轮改为确认领取（只在本层这一次调用内升级，不写 RunState）
    notice_cancelled = False

    def hit(branch: str) -> None:
        """同一分支前三次可执行，第四次在输入前报错。"""
        nonlocal previous_branch, consecutive_hits
        consecutive_hits = consecutive_hits + 1 if branch == previous_branch else 1
        previous_branch = branch
        if consecutive_hits > 3:
            raise ExecutionFailure("workflow_branch_limit", f"连续第四次命中分支：{branch}")

    for round_index in range(1, 20 + 1):
        meta = ctx.action("observe.capture_screen")
        # 每轮只做一次整屏 OCR：中央弹窗、入口信息栏、右下角按钮区的文字都从这份结果里过滤
        items = _screen_items(ctx)
        ocr = ocr_condition_args({"items": items})
        # 正常加载／联网过渡必须先于页面分支处理：Run 637 里确认 Enter 后客户端进入 CONNECTING，
        # 但入口页模板与右上角信息栏仍在，页面分支每轮都命中 entry 并往中央点了四次，
        # 第 4 次在输入前触发分支上限失败；通用等待因此不能只在最后兜底。
        if ctx.condition(
            "step.wait_normal_transition",
            width=meta["width"],
            height=meta["height"],
            **ocr,
        ):
            # 复用本轮整屏 OCR（文字＋中心点），只清零同一分支的连续计数，不重置总预算
            previous_branch = ""
            consecutive_hits = 0
            ctx.log(f"第{round_index}轮：仍处于正常加载／联网过渡，先等待再看页面")
            ctx.call("step.wait_normal_transition")
            continue
        page = ctx.condition("sub_workflow.mirror_enter", **ocr)
        if page in ("progress", "confirm"):
            hit(page)
            ctx.log(f"第{round_index}轮：中央已有 {page} 弹窗，只执行一次确认点击")
            ctx.call("step.mirror_confirm_entry", expected_popup=page)
            continue
        if page == "reward":
            # 该点哪个奖励 Step 也由两者自己的 condition 决定：通知只有取消／确认两颗按钮，
            # 先按 reward_rules 对未知结果的「不领取」语义点一次取消，不消费周常加成；
            # 取消后通知仍在时才改为确认领取，避免卡在入口
            reward_text = _region_texts(items, REWARD_POPUP_REGION)
            if ctx.condition("step.mirror_expired_reward_notice", text=reward_text):
                hit("step.mirror_expired_reward_notice")
                claim = notice_cancelled
                ctx.log(
                    f"第{round_index}轮：入口页上有「当前进度已过期」通知，"
                    + ("取消过一次仍在，改为确认领取" if claim else "点一次取消，不领取奖励")
                )
                ctx.call("step.mirror_expired_reward_notice", claim=claim)
                if not claim:
                    notice_cancelled = True
                continue
            hit("step.mirror_exploration_reward")
            ctx.log(f"第{round_index}轮：入口页上有 Exploration Reward 结算弹窗，按 reward_rules 推进一步")
            ctx.call("step.mirror_exploration_reward")
            continue
        if page == "drive":
            hit("step.mirror_enter_from_drive")
            ctx.log(f"第{round_index}轮：在 Drive 页，只点一次镜牢入口")
            ctx.call("step.mirror_enter_from_drive")
            continue
        if page == "entry":
            hit("step.mirror_open_entry")
            ctx.log(f"第{round_index}轮：在入口页，只点一次入口按钮")
            ctx.call("step.mirror_open_entry")
            continue
        if page == "main":
            hit("step.open_drive_page")
            ctx.log(f"第{round_index}轮：在主界面，点一次 Drive 导航")
            ctx.call("step.open_drive_page")
            if _wait_drive_page(ctx):
                ctx.log(f"第{round_index}轮：点击后已看到 Drive 页特征，回到循环顶部重新分派")
            else:
                ctx.log(
                    f"第{round_index}轮：点击后有界等待未出现 Drive 页特征，回到循环顶部重新观察",
                    level="warning",
                )
            continue
        # condition 组合的 Step 条件都不成立：本子流程只编排入口链，这里没有可推进的动作。
        # 镜牢内的奖励卡、饰品、寻路、商店等页面由 task.mirror 自己的判据分派，因此短暂等待确认后交回，
        # 不再把不属于入口链的页面累计成未知分支上限（Run 986 在 Select Encounter Reward Card 页失败）
        hit("unknown")
        ctx.log(
            f"第{round_index}轮：当前页面不属于镜牢入口链，短暂等待后再确认",
            level="warning",
            screenshot=True,
        )
        if consecutive_hits >= 3:
            return {"completed": False, "reason": "当前页面不属于镜牢入口链", "page": "unknown"}
        ctx.action("observe.wait", seconds=1.0)
    raise ExecutionFailure("workflow_rounds_exhausted", "总推进预算耗尽，未完成当前流程")
