"""临时观察探针：在中文镜牢商店点开一张饰品商品卡，把「购买E.G.O饰品」详情留在屏幕上。

只点一次商品卡（不点购买），用于随后试运行 step.mirror_shop_gift_pick 验证中文详情标题判定与
「取消」退出路径；起点不是商店页时零输入返回。
"""
import unicodedata

from lalc import RunContext, step

SHOP_TITLE_REGION = {"x": 150, "y": 92, "width": 280, "height": 58}
# 当前现场（1280x720 中文商店）第二行第二列「震荡手环」商品卡中心（名字行 (778,342) 上方 88 像素）
GIFT_CARD_POINT = (778, 254)
WAIT_SECONDS = 1.5


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，保留所有语言的字母。"""
    return normalize_match_text(text)


@step
def execute(ctx: RunContext) -> dict[str, str]:
    """商店页时点开一次饰品商品卡，记录详情标题区 OCR 后返回；不做购买输入。"""
    ctx.action("observe.capture_screen")
    title = ctx.action("observe.ocr", region=SHOP_TITLE_REGION) or {}
    text = _norm(" ".join(str(item.get("text", "")) for item in title.get("items") or []))
    if "商店" not in text and "shop" not in text:
        ctx.log("当前不在镜牢商店页，探针不点击任何卡片", level="warning", screenshot=True)
        return {"action": "not_in_shop"}
    ctx.log(f"点击饰品商品卡 {GIFT_CARD_POINT} 打开购买详情（不点购买）")
    ctx.action("control.click", x=GIFT_CARD_POINT[0], y=GIFT_CARD_POINT[1])
    ctx.action("observe.wait", seconds=WAIT_SECONDS)
    ctx.action("observe.capture_screen")
    detail = ctx.action("observe.ocr", region={"x": 340, "y": 140, "width": 420, "height": 60}) or {}
    ctx.log(
        "详情标题区 OCR："
        + " | ".join(
            f"{item.get('text', '')}@[{int(item['centerxy'][0])},{int(item['centerxy'][1])}]"
            for item in detail.get("items") or []
            if item.get("centerxy")
        )
    )
    return {"action": "opened"}
