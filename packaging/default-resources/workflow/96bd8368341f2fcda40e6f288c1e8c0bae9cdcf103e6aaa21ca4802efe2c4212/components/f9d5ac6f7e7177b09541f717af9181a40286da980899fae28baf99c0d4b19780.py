"""临时探针：在中文商店里点开技能替换商品，把弹窗推进到成交确认页并逐页记录整屏 OCR，最后点 Cancel 回商店（不购买）。

只用于观察中文界面的技能替换弹窗文字与版面：选择页的三张技能卡、确认页的提示语与两张对比卡、
底部按钮的中文标签。所有页面只记录 OCR，不购买（成交确认页只点 Cancel）。
开发者要求下才手动试运行；本步没有页面入口判据，落点由日志与截图判断，也不重试。
"""
import unicodedata

from lalc import RunContext, step

# 当前现场（中文商店、1280x720）：「替换堂吉诃德的技能」名字行中心 (624, 342)，
# 商品卡图标在名字行上方 88 像素处（与 step.mirror_shop_skill_replace 的 CARD_CLICK_OFFSET_Y 一致）
CARD_POINT = (624, 254)
# 弹窗里的固定坐标：三个选项从左到右是 1→2、2→3、1→3，底部 Cancel／Confirm 在 y≈542
OPTION_1_POINT = (315, 340)
CONFIRM_POINT = (814, 542)
CANCEL_POINT = (523, 542)
CLICK_WAIT_SECONDS = 1.5
AFTER_ACTION_SECONDS = 1.0
OPTION_CLICK_SECONDS = 1.0
# 弹窗底部按钮区：只覆盖 y>=505，与技能替换 Step 的判断区域一致
BUTTON_REGION = {"x": 400, "y": 505, "width": 520, "height": 70}
# 底部按钮的中英文标签：任一出现就认为弹窗还开着
BUTTON_LABELS = ("取消", "确认", "cancel", "confirm")


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白与符号并转小写，保留所有语言的字母，避免 OCR 断字影响标签匹配。"""
    return normalize_match_text(text)


def _log_ocr(ctx: RunContext, tag: str) -> None:
    """对当前帧整屏 OCR 一次并按「文本@中心(分数)」记日志（附当前截图），供事后分析版面与文字。"""
    result = ctx.action("observe.ocr") or {}
    items = result.get("items") or []
    parts = []
    for item in items:
        center = item.get("centerxy") or [0, 0]
        parts.append(
            f"{item.get('text')}@[{int(center[0])},{int(center[1])}]"
            f"({float(item.get('score') or 0.0):.2f})"
        )
    ctx.log(f"[{tag}] 整屏 OCR {len(items)} 条：" + " | ".join(parts), level="info", screenshot=True)


def _popup_open(ctx: RunContext) -> bool:
    """底部按钮区是否读到 Cancel／Confirm（中文为「取消」「确认」）：弹窗还开着时为真。"""
    result = ctx.action("observe.ocr", region=BUTTON_REGION) or {}
    labels = {_norm(item.get("text", "")) for item in result.get("items") or []}
    return any(label in labels for label in BUTTON_LABELS)


@step
def execute(ctx: RunContext) -> None:
    """
    商店 → 技能替换选择页 → 成交确认页，每个页面记一次整屏 OCR，最后在确认页点 Cancel 退出（不购买）。
    第一步点选项时选第一项（1→2）：即使后续出现意外成交，也落在第 1 队已配置的技能替换上，
    不会买到没配置的选项。任何一步没有到达预期页面都只记日志，不重试、不补点。
    """
    ctx.action("observe.capture_screen")
    _log_ocr(ctx, "商店")
    ctx.log(f"点击技能替换商品卡 {CARD_POINT}（名字行上方 88 像素）")
    ctx.action("control.click", x=CARD_POINT[0], y=CARD_POINT[1])
    ctx.action("observe.wait", seconds=CLICK_WAIT_SECONDS)
    ctx.action("observe.capture_screen")
    _log_ocr(ctx, "点开商品卡后")

    ctx.log(f"点击第一项 {OPTION_1_POINT}（1→2），让后面的 Confirm 进入成交确认页而不是直接成交")
    ctx.action("control.click", x=OPTION_1_POINT[0], y=OPTION_1_POINT[1])
    ctx.action("observe.wait", seconds=OPTION_CLICK_SECONDS)
    ctx.action("observe.capture_screen")
    _log_ocr(ctx, "点第一项后")

    ctx.log(f"点击选择页 Confirm {CONFIRM_POINT}（选择页这一步不扣 Cost）")
    ctx.action("control.click", x=CONFIRM_POINT[0], y=CONFIRM_POINT[1])
    ctx.action("observe.wait", seconds=CLICK_WAIT_SECONDS)
    ctx.action("observe.capture_screen")
    _log_ocr(ctx, "点选择页 Confirm 后")

    for attempt in range(1, 4):
        if not _popup_open(ctx):
            ctx.log(f"第{attempt}次核对：底部已没有 Cancel／Confirm，弹窗已关闭，回到商店")
            break
        ctx.log(
            f"第{attempt}次核对：弹窗仍开着，点击 Cancel {CANCEL_POINT} 放弃本次替换（不扣 Cost）"
        )
        ctx.action("control.click", x=CANCEL_POINT[0], y=CANCEL_POINT[1])
        ctx.action("observe.wait", seconds=AFTER_ACTION_SECONDS)
        ctx.action("observe.capture_screen")
        _log_ocr(ctx, f"第{attempt}次 Cancel 后")
