"""镜牢商店：按固定坐标点击右上角的普通 Refresh 重掷商品列表；刷新生效与否不由本步验收。"""
from lalc import RunContext, step

# 商店页判据统一由 sub_workflow.mirror_shop.condition 负责（左上角标题 + 左下页签，中英文同一套），
# 本步只在它成立时点一次普通 Refresh；右上角两个按钮的位置固定，不再单独做页面模板判定。
# 右上角两个刷新按钮：靠左是普通 Refresh、靠右是 Keyword Refresh，两个都用固定坐标点击，
# 不再依赖 mirror/shop/refresh 与 mirror/shop/keyword_refresh 模板（素材只带 en 标签，中文界面不命中）。
# 中文界面 Run 828 现场 1280x720 整屏 OCR 实测：「刷新」文字中心 (1014,122)、
# 「关键词刷新」中心 (1157,122)；英文界面两个按钮在同一位置，所以普通刷新直接用这一个固定落点。
NORMAL_REFRESH_POINT = (1014, 122)
# 关键词刷新弹窗一出现就盖住右上角两个按钮：标题区与底部按钮区都从整屏 OCR 的条目里按区域过滤，
# 中文标题「商店 - 关键词刷新」、底部按钮「取消」「刷新」；融合页的关键词选择弹窗标题含「选择」、
# 底部是「取消／确认」，不会命中这里。
KEYWORD_POPUP_TITLE_REGION = {"x": 200, "y": 95, "width": 860, "height": 70}
KEYWORD_POPUP_BUTTON_REGION = {"x": 350, "y": 535, "width": 600, "height": 65}
# 中文界面（Run 720／828 现场）：左上角标题是「商店」、右上角两个按钮是「刷新」与「关键词刷新」。
# 两个刷新按钮改用固定坐标后不再读按钮文字，也不再依赖只带 en 标签的按钮素材。
# 中文技能替换弹窗标题「替换<罪人>的技能」、按钮「取消」+「确认」／「购买」
CN_POPUP_TITLE_WORDS = ("替换", "技能")
CN_POPUP_CANCEL_WORDS = ("取消",)
CN_POPUP_CONFIRM_WORDS = ("确认", "购买")
# 技能替换弹窗标题：弹窗打开时刷新按钮被挡住，不能盲点。
# 窄区域做局部 OCR 会把长标题断成两段并漏掉两端，因此按整条标题横幅取区域。
SKILL_POPUP_REGION = {"x": 175, "y": 95, "width": 570, "height": 78}
SKILL_POPUP_KEYWORDS = ("replace", "skill")
# 标题 OCR 偶发漏字时的后备判据：弹窗底部的 Cancel／Confirm 按钮在商店页不会同时出现
SKILL_POPUP_ACTION_REGION = {"x": 400, "y": 505, "width": 520, "height": 70}
SKILL_POPUP_ACTION_KEYWORDS = ("cancel", "confirm")
# 点击后的固定等待秒数；刷新生效与否不在本步判断，交给上层重新观察商品区
CLICK_WAIT_SECONDS = 1.5


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，避免 OCR 断行或断字影响文字匹配。"""
    return normalize_match_text(text)


def _screen_items(ctx: RunContext) -> list[dict]:
    """对当前帧整屏 OCR 一次，返回全部条目；本步的弹窗判据都从这份结果里按区域过滤。"""
    return list((ctx.action("observe.ocr") or {}).get("items") or [])


def _in_region(item: dict, region: dict[str, int]) -> bool:
    """该 OCR 条目的中心是否落在给定区域。"""
    center = item.get("centerxy") or (0, 0)
    x, y = int(center[0]), int(center[1])
    return (
        int(region["x"]) <= x <= int(region["x"]) + int(region["width"])
        and int(region["y"]) <= y <= int(region["y"]) + int(region["height"])
    )


def _items_text(items: list[dict], region: dict[str, int]) -> str:
    """从整屏 OCR 结果里挑出中心落在该区域的条目，返回规范化小写文本。"""
    texts = [str(item.get("text", "")) for item in items if _in_region(item, region)]
    return _norm(" ".join(text for text in texts if text))


def _keyword_popup_open(items: list[dict]) -> bool:
    """
    当前帧是否叠着商店的关键词刷新弹窗（它会盖住右上角两个刷新按钮）：
    标题区同时含「关键词」与「刷新」（英文 keyword／refresh）为主，
    底部按钮区同时读到「取消」与「刷新」（英文 Cancel／Refresh）为后备。
    融合页的关键词选择弹窗标题含「选择」、底部是「取消／确认」，两个判据都不命中。
    """
    title = _items_text(items, KEYWORD_POPUP_TITLE_REGION)
    if ("关键词" in title and "刷新" in title) or ("keyword" in title and "refresh" in title):
        return True
    actions = _items_text(items, KEYWORD_POPUP_BUTTON_REGION)
    has_cancel = "取消" in actions or "cancel" in actions
    has_commit = "刷新" in actions or "refresh" in actions
    return has_cancel and has_commit


def _skill_popup_open(items: list[dict]) -> bool:
    """
    当前帧是否已打开技能替换弹窗（它会盖住右上角刷新按钮）：标题与按钮都按中英两种写法判断，
    中文标题是「替换<罪人>的技能」、按钮是「取消」加「确认」或成交确认页的「购买」。
    """
    title = _items_text(items, SKILL_POPUP_REGION)
    if all(word in title for word in SKILL_POPUP_KEYWORDS):
        return True
    if all(word in title for word in CN_POPUP_TITLE_WORDS):
        return True
    actions = _items_text(items, SKILL_POPUP_ACTION_REGION)
    has_cancel = "cancel" in actions or any(
        word in actions for word in CN_POPUP_CANCEL_WORDS
    )
    has_confirm = "confirm" in actions or any(
        word in actions for word in CN_POPUP_CONFIRM_WORDS
    )
    return has_cancel and has_confirm


@step
def execute(ctx: RunContext) -> None:
    """
    在镜牢商店页点一次右上角的普通 Refresh（两个刷新按钮里靠左的那个）重掷商品列表。
    先截图 + 一次整屏 OCR 复查入口：关键词刷新弹窗、技能替换弹窗仍打开，或当前不是商店页时都不点，
    零输入返回（两个弹窗都会盖住刷新按钮）。
    点击后只固定等 1.5 秒就交回；刷新是否生效不由本步、也不由购买循环用 Cost 判断——
    免费刷新不扣 Cost，Cost 不变不能当作失败；商品区与过渡状态交给上层下一轮重新观察。
    清空已处理商品记录由 step.mirror_refresh_shop_state 负责。
    按钮位置固定为 (1014,122)（1280x720 现场实测「刷新」文字中心，中英文界面同一位置），
    不再用 mirror/shop/refresh 模板匹配，也不再读按钮文字。
    """
    ctx.action("observe.capture_screen")
    items = _screen_items(ctx)
    if _keyword_popup_open(items):
        ctx.log(
            "商店的关键词刷新弹窗仍打开，右上角的普通 Refresh 被挡住，本轮不刷新"
            "（弹窗交给 step.mirror_shop_keyword_refresh 按本队流派提交）",
            level="warning",
            screenshot=True,
        )
        return
    if _skill_popup_open(items):
        ctx.log("技能替换弹窗仍打开，刷新按钮被挡住，本轮不刷新", level="warning", screenshot=True)
        return
    if not ctx.condition("sub_workflow.mirror_shop"):
        ctx.log("当前不是镜牢商店页，不点击普通 Refresh", level="warning", screenshot=True)
        return
    ctx.log(
        f"按固定坐标 {NORMAL_REFRESH_POINT} 点击一次普通 Refresh"
        f"（不读按钮文字、不用模板），等 {CLICK_WAIT_SECONDS} 秒后交回"
    )
    ctx.action("control.click", x=NORMAL_REFRESH_POINT[0], y=NORMAL_REFRESH_POINT[1])
    ctx.action("observe.wait", seconds=CLICK_WAIT_SECONDS)
