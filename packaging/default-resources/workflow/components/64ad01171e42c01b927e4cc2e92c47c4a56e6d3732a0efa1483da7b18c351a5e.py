"""邮件领取编排：右上角信封出现红点 → 点开 Mailbox → Claim All → Close 返回。

每轮重新截图，并优先处理正常加载／联网过渡；每轮只做一个动作，同一分支连续三次后第四次在执行前报错。
入口判据由 condition 提供（step.mail_badge_check 的信封红点判定）：没有红点时本子流程不做任何输入。
"""
from lalc import (
    ExecutionFailure,
    RunContext,
    normalize_match_text,
    ocr_condition_args,
    sub_workflow,
)

# Mailbox 页标题：实测 "Mailbox" 中心 (640,120)
TITLE_REGION = {"x": 540, "y": 95, "width": 200, "height": 52}
TITLE_KEYWORDS = ("mailbox", "信箱", "邮件", "邮箱")
# 底部按钮行：History／Close／Claim All，实测 y≈551
BUTTON_REGION = {"x": 180, "y": 520, "width": 900, "height": 70}
CLAIM_LABELS = frozenset({"claimall", "全部领取", "领取全部"})
CLOSE_LABELS = frozenset({"close", "关闭"})
DESIGN_WIDTH = 1280
DESIGN_HEIGHT = 720
# 预算：打开、领取、关闭、观察返回各留余量；同一分支连续超过 12 次命中仍先报错
MAX_ROUNDS = 20
WAIT_SECONDS = 1.0


def _norm(text: str) -> str:
    """去掉空白与符号并转小写，保留中文与字母数字。"""
    return normalize_match_text(text)


def _scaled(region: dict[str, int], width: int, height: int) -> dict[str, int]:
    """把 1280x720 设计区域换算到当前客户区。"""
    return {
        "x": region["x"] * width // DESIGN_WIDTH,
        "y": region["y"] * height // DESIGN_HEIGHT,
        "width": max(1, region["width"] * width // DESIGN_WIDTH),
        "height": max(1, region["height"] * height // DESIGN_HEIGHT),
    }


def _in_region(item: dict, region: dict[str, int]) -> bool:
    """该 OCR 条目的中心是否落在给定区域。"""
    center = item.get("centerxy") or (0, 0)
    x, y = int(center[0]), int(center[1])
    return (
        region["x"] <= x <= region["x"] + region["width"]
        and region["y"] <= y <= region["y"] + region["height"]
    )


def _region_text(items: list[dict], region: dict[str, int]) -> str:
    """把中心落在区域内的 OCR 文本合并成规范化文本；不刷新截图。"""
    return "".join(
        _norm(str(item.get("text", "")))
        for item in items
        if item.get("text") and _in_region(item, region)
    )


def _find_label(
    items: list[dict], region: dict[str, int], labels: frozenset[str]
) -> dict | None:
    """在按钮区域内找文字正好等于给定标签的条目；找不到返回 None。"""
    for item in items:
        if not item.get("text") or not _in_region(item, region):
            continue
        if _norm(str(item.get("text"))) in labels:
            return item
    return None


def condition(ctx: RunContext, *, width: int = 1280, height: int = 720) -> bool:
    """信封按钮右上角出现红点时成立（复用 step.mail_badge_check 的判定）。"""
    return ctx.condition("step.mail_badge_check", width=width, height=height)


@sub_workflow
def execute(ctx: RunContext) -> dict[str, str | bool]:
    """按 Mailbox 状态推进：打开 → Claim All → Close；页面关闭后返回结果。"""
    opened = False
    claimed = False
    closed = False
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
        # 每轮只做一次整屏 OCR：标题与底部按钮都从这份结果里按区域筛选
        items = list((ctx.action("observe.ocr") or {}).get("items") or [])
        width, height = int(meta["width"]), int(meta["height"])
        ocr = ocr_condition_args({"items": items})
        # 每轮优先处理通用等待：加载／联网过渡帧上的标题与按钮都不可靠
        if ctx.condition(
            "step.wait_normal_transition", width=width, height=height, **ocr
        ):
            previous_branch = ""
            consecutive_hits = 0
            ctx.log(f"第{round_index}轮：仍处于正常加载／联网过渡，先等待再观察邮件")
            ctx.call("step.wait_normal_transition")
            continue

        title = _region_text(items, _scaled(TITLE_REGION, width, height))
        claim_item = _find_label(items, _scaled(BUTTON_REGION, width, height), CLAIM_LABELS)
        close_item = _find_label(items, _scaled(BUTTON_REGION, width, height), CLOSE_LABELS)
        mail_open = (
            any(word in title for word in TITLE_KEYWORDS)
            or claim_item is not None
            or close_item is not None
        )
        if mail_open:
            if claim_item is not None and not claimed:
                hit("claimall")
                ctx.log(
                    f"第{round_index}轮：Mailbox 已打开，点一次 Claim All @ {claim_item['centerxy']}"
                )
                result = ctx.call("step.mail_action", action="claim_all") or {}
                claimed = bool(result.get("done"))
                if not claimed:
                    ctx.log(
                        "Claim All 动作未执行（按钮复查失败），等待后重新观察",
                        level="warning",
                        screenshot=True,
                    )
                continue
            if close_item is not None:
                hit("close")
                ctx.log(
                    f"第{round_index}轮：邮件领取已处理，点一次 Close @ {close_item['centerxy']} 返回"
                )
                result = ctx.call("step.mail_action", action="close") or {}
                closed = bool(result.get("done"))
                if not closed:
                    ctx.log(
                        "Close 动作未执行（按钮复查失败），等待后重新观察",
                        level="warning",
                        screenshot=True,
                    )
                continue
            hit("mail_wait")
            ctx.log(
                f"第{round_index}轮：Mailbox 已打开，但未识别到 Claim All／Close 按钮，等待后重新观察",
                level="warning",
                screenshot=True,
            )
            ctx.action("observe.wait", seconds=WAIT_SECONDS)
            continue

        if not opened:
            if not ctx.condition("step.mail_badge_check", width=width, height=height):
                ctx.log("信封按钮右上角没有红点，无需领取邮件")
                return {"completed": False, "reason": "no_mail", "claimed": False}
            hit("open_mail")
            ctx.log(f"第{round_index}轮：信封按钮右上角有红点，点一次信封打开 Mailbox")
            result = ctx.call("step.mail_action", action="open") or {}
            if not result.get("done"):
                ctx.log(
                    "信封按钮复查失败，未点击信封；本轮不打开 Mailbox",
                    level="warning",
                    screenshot=True,
                )
                return {"completed": False, "reason": "no_mail", "claimed": False}
            opened = True
            continue

        if claimed:
            ctx.log(f"第{round_index}轮：Mailbox 已关闭，Claim All 已完成，邮件领取结束")
            return {"completed": True, "reason": "mail_claimed", "claimed": True}
        if closed:
            ctx.log(
                "Mailbox 已关闭，但没有执行 Claim All（未识别到领取按钮），交回上层",
                level="warning",
                screenshot=True,
            )
            return {"completed": False, "reason": "closed_without_claim", "claimed": False}
        hit("mail_missing")
        ctx.log(
            f"第{round_index}轮：点过信封但当前画面既不是 Mailbox 也无法确认已返回，等待后重新观察",
            level="warning",
            screenshot=True,
        )
        ctx.action("observe.wait", seconds=WAIT_SECONDS)

    raise ExecutionFailure("workflow_rounds_exhausted", "邮件领取在预算内没有完成")
