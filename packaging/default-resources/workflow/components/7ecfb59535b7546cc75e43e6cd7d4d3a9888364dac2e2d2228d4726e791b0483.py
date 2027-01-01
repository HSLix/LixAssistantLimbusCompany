"""主界面体力转换编排：打开补充脑啡肽（Charge Enkephalin）→ 取最大数量 → 确认 → 通用等待 → esc 关闭。

标题与确认按钮同时接受中英文，中英文界面的弹窗都能推进。
每轮重新截图判定弹窗状态，只调一个动作 Step；同一分支前三次可执行，第四次在执行前报错。
"""
import unicodedata

from lalc import ExecutionFailure, RunContext, sub_workflow

# 弹窗打开标志：标题 Charge Enkephalin／补充脑啡肽
# （1280x720 中文实测「补充脑啡肽」位于 x573~708、y104~140，中心 (640,122)）
POPUP_TITLE_REGION = {"x": 500, "y": 95, "width": 280, "height": 55}
POPUP_TITLE_KEYWORDS = ("chargeenkephalin", "补充脑啡肽")
# 底部按钮区：识别到 Confirm／确认 文本才执行确认
# （中文实测「✓确认」位于 x752~802、y517~551，中心 (777,533)；「×取消」在 (520,533)，不在本区域）
CONFIRM_REGION = {"x": 700, "y": 505, "width": 190, "height": 65}
CONFIRM_LABELS = frozenset({"confirm", "确认"})
# 数量选择器最右侧的「»」按钮
MAX_ASSET = "main/stamina_charge_max"
# 8 轮上限：打开、取最大、确认、关闭各一轮，留出动画与重试余量
MAX_ROUNDS = 8


from lalc import normalize_match_text



def _frame_ocr(ctx: RunContext, frame: dict, region: dict | None = None) -> dict:
    """仅在本次调用的同一截图内共享整屏结果。区域使用客户区像素坐标。"""
    if "items" not in frame:
        frame.update(ctx.action("observe.ocr") or {"items": []})
    if region is None:
        return frame
    x, y = region["x"], region["y"]
    return {"items": [item for item in frame["items"]
                      if x <= item["centerxy"][0] < x + region["width"]
                      and y <= item["centerxy"][1] < y + region["height"]]}


def _norm(text: str) -> str:
    """去掉空白、符号与勾选标记，保留各语言字母数字并转小写，避免断字影响文字匹配。"""
    return normalize_match_text(text)


def _popup_open(ctx: RunContext, frame_ocr: dict) -> bool:
    """在当前帧的标题区域 OCR，命中 Charge Enkephalin／补充脑啡肽 即认为兑换弹窗已打开。"""
    result = _frame_ocr(ctx, frame_ocr, POPUP_TITLE_REGION) or {}
    items = result.get("items") or []
    text = _norm("".join(str(item.get("text", "")) for item in items))
    return any(keyword in text for keyword in POPUP_TITLE_KEYWORDS)


def _confirm_visible(ctx: RunContext, frame_ocr: dict) -> bool:
    """在当前帧的底部按钮区 OCR，找到文字等于 Confirm／确认 的条目才算可确认。"""
    result = _frame_ocr(ctx, frame_ocr, CONFIRM_REGION) or {}
    items = result.get("items") or []
    return any(_norm(item.get("text", "")) in CONFIRM_LABELS for item in items)


def condition(
    ctx: RunContext, *, ocr_texts: list[str] | None = None, ocr_centers: list[list[int]] | None = None,
) -> bool:
    """
    需要体力转换时成立：复用只读 step.check_stamina_overflow 的判据
    （读数可采信、体力超过溢出阈值、脑啡肽模块未满），只识别不点击。
    调用方传入本帧 OCR 结果时复用该帧；不传则由该 Step 自己截图识别。
    """
    return ctx.condition(
        "step.check_stamina_overflow", ocr_texts=ocr_texts, ocr_centers=ocr_centers
    )


@sub_workflow
def execute(ctx: RunContext) -> dict[str, str | bool]:
    """按弹窗状态推进一次体力转换，弹窗在确认后关闭即返回 completed。"""
    frame_ocr = {}
    previous_branch = ""
    consecutive_hits = 0
    opened = False
    max_applied = False
    confirmed = False

    def hit(branch: str) -> None:
        """同一分支前十二次可执行，第十三次在输入前报错。"""
        nonlocal previous_branch, consecutive_hits
        consecutive_hits = consecutive_hits + 1 if branch == previous_branch else 1
        previous_branch = branch
        if consecutive_hits > 12:
            raise ExecutionFailure("workflow_branch_limit", f"连续第13次命中分支：{branch}")

    for round_index in range(1, MAX_ROUNDS + 1):
        frame_ocr.clear()
        ctx.action("observe.capture_screen")
        if not _popup_open(ctx, frame_ocr):
            if confirmed:
                ctx.log(f"第{round_index}轮：确认兑换后弹窗已关闭，体力转换结束")
                return {"completed": True, "reason": "popup_closed"}
            if opened:
                ctx.log(
                    f"第{round_index}轮：点过体力读数但弹窗仍未打开，交回上层重新观察",
                    level="warning",
                    screenshot=True,
                )
                return {"completed": False, "reason": "popup_not_opened"}
            hit("step.stamina_charge_open")
            ctx.log(f"第{round_index}轮：点一次体力读数打开补充脑啡肽（Charge Enkephalin）弹窗")
            ctx.call("step.stamina_charge_open")
            opened = True
            continue

        if not max_applied:
            hit("step.stamina_charge_max")
            ctx.log(f"第{round_index}轮：弹窗已打开，点一次「»」把数量取到最大")
            applied = ctx.call("step.stamina_charge_max") or {}
            if applied.get("applied"):
                max_applied = True
                continue
            # 取不到最大数量时不用默认的 1 个凑合，直接 esc 收起弹窗交回上层
            ctx.log("未能点到最大数量，按 esc 收起弹窗并交回上层", level="warning", screenshot=True)
            ctx.call("step.stamina_charge_close")
            return {"completed": False, "reason": "max_not_applied"}

        if _confirm_visible(ctx, frame_ocr):
            hit("step.stamina_charge_finish")
            ctx.log(f"第{round_index}轮：数量已取到最大，点一次确认→等待→esc 关闭弹窗")
            finished = ctx.call("step.stamina_charge_finish") or {}
            if finished.get("confirmed"):
                confirmed = True
            continue

        hit("unknown")
        ctx.log(
            f"第{round_index}轮：弹窗已打开但未识别到「»」或确认按钮，等待后重新观察",
            level="warning",
            screenshot=True,
        )
        ctx.action("observe.wait", seconds=1.0)

    raise ExecutionFailure("workflow_rounds_exhausted", "体力转换界面在预算内没有完成")
