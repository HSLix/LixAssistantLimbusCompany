"""临时观察探针：在中文镜牢商店里收集「饰品商品卡／购买详情／合成页／流派关键词弹窗」的现场证据。

只做可逆的观察与单次点击，不购买、不融合、不消耗 Cost：
1. 先在当前商店页记录商品区整屏 OCR 与 mirror/gift 整组模板命中（验证中文名称读不出时能否靠卡面素材认出饰品）；
2. 点开一张未购买的饰品卡看购买详情弹窗，记录标题与按钮文字，然后按一次 Esc 关闭；
3. 点左侧「合成饰品」打开合成页，记录整页 OCR；
4. 点右侧中央打开流派关键词弹窗，记录 OCR；
5. 连按两次 Esc 依次关闭关键词弹窗与合成页，记录回到商店页的 OCR。

本步不接入正式流程，只为中文界面适配采集文字与落点。
"""
import unicodedata

from lalc import RunContext, step

SHOP_TITLE_REGION = {"x": 150, "y": 92, "width": 280, "height": 58}
SHOP_ITEM_REGION = {"x": 505, "y": 175, "width": 700, "height": 390}
GIFT_GROUP = "mirror/gift"
GIFT_THRESHOLD = 0.85
# 当前现场（1280x720 中文商店）实测：左侧「合成饰品」文字中心、右侧列表面板中央
FUSE_GIFTS_POINT = (295, 392)
FUSE_RIGHT_PANEL_POINT = (880, 355)
# 第二行第二列的「震荡手环」商品卡中心（名字行 (778,342) 上方 88 像素）
GIFT_CARD_POINT = (778, 254)
WAIT_SECONDS = 1.5
ESC_WAIT_SECONDS = 1.0


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，保留所有语言的字母，避免 OCR 断字影响文字匹配。"""
    return normalize_match_text(text)


def _dump(ctx: RunContext, title: str) -> None:
    """对当前帧整屏 OCR 一次，把全部条目按「文字@中心(分数)」记录成一条 info 日志。"""
    result = ctx.action("observe.ocr") or {}
    items = result.get("items") or []
    parts = []
    for item in items:
        center = item.get("centerxy") or (0, 0)
        parts.append(
            f"{item.get('text', '')}@[{int(center[0])},{int(center[1])}]"
            f"({float(item.get('score') or 0.0):.2f})"
        )
    ctx.log(f"[{title}] 整屏 OCR {len(items)} 条：" + " | ".join(parts))


def _in_region(item: dict, region: dict[str, int]) -> bool:
    """该 OCR 条目的中心是否落在给定区域。"""
    center = item.get("centerxy") or (0, 0)
    x, y = int(center[0]), int(center[1])
    return (
        int(region["x"]) <= x <= int(region["x"]) + int(region["width"])
        and int(region["y"]) <= y <= int(region["y"]) + int(region["height"])
    )


def _shop(ctx: RunContext) -> bool:
    """当前帧是否为镜牢商店页：左上角标题区读到 Shop／商店。"""
    result = ctx.action("observe.ocr", region=SHOP_TITLE_REGION) or {}
    text = _norm(" ".join(str(item.get("text", "")) for item in result.get("items") or []))
    return "shop" in text or "商店" in text


@step
def execute(ctx: RunContext) -> dict[str, str]:
    """按说明采集五段现场 OCR；起点不是商店页时零输入返回。"""
    ctx.action("observe.capture_screen")
    if not _shop(ctx):
        ctx.log("当前不在中文镜牢商店页，探针不做任何输入", level="warning", screenshot=True)
        return {"action": "not_in_shop"}

    _dump(ctx, "商店页")
    hits = (
        ctx.action(
            "observe.match_asset_group",
            group=GIFT_GROUP,
            region=SHOP_ITEM_REGION,
            threshold=GIFT_THRESHOLD,
        )
        or []
    )
    ctx.log(
        f"[商店页] mirror/gift 整组命中 {len(hits)} 张："
        + " | ".join(
            f"{hit.get('logical_name')}@[{int(hit['centerxy'][0])},{int(hit['centerxy'][1])}]"
            f"({float(hit.get('score') or 0.0):.3f})"
            for hit in hits
            if hit.get("centerxy")
        )
    )
    items = (ctx.action("observe.ocr", region=SHOP_ITEM_REGION) or {}).get("items") or []
    ctx.log(
        "[商店页] 商品区 OCR："
        + " | ".join(
            f"{item.get('text', '')}@[{int(item['centerxy'][0])},{int(item['centerxy'][1])}]"
            for item in items
            if item.get("centerxy") and _in_region(item, SHOP_ITEM_REGION)
        )
    )

    # 1) 打开一张未购买饰品卡的购买详情，记录标题与按钮后关闭
    ctx.log(f"点击饰品商品卡 {GIFT_CARD_POINT} 查看购买详情（不购买）")
    ctx.action("control.click", x=GIFT_CARD_POINT[0], y=GIFT_CARD_POINT[1])
    ctx.action("observe.wait", seconds=WAIT_SECONDS)
    ctx.action("observe.capture_screen")
    _dump(ctx, "饰品购买详情")
    ctx.action("control.key_press", key="esc")
    ctx.action("observe.wait", seconds=ESC_WAIT_SECONDS)
    ctx.action("observe.capture_screen")
    _dump(ctx, "关闭购买详情后")

    # 2) 打开合成页
    ctx.log(f"点击「合成饰品」{FUSE_GIFTS_POINT} 打开合成页（不融合）")
    ctx.action("control.click", x=FUSE_GIFTS_POINT[0], y=FUSE_GIFTS_POINT[1])
    ctx.action("observe.wait", seconds=WAIT_SECONDS)
    ctx.action("observe.capture_screen")
    _dump(ctx, "合成页")

    # 3) 打开流派关键词弹窗
    ctx.log(f"点击合成页右侧中央 {FUSE_RIGHT_PANEL_POINT} 打开流派关键词弹窗（不提交）")
    ctx.action("control.click", x=FUSE_RIGHT_PANEL_POINT[0], y=FUSE_RIGHT_PANEL_POINT[1])
    ctx.action("observe.wait", seconds=WAIT_SECONDS)
    ctx.action("observe.capture_screen")
    _dump(ctx, "流派关键词弹窗")

    # 4) 依次关闭关键词弹窗与合成页，回到商店
    ctx.action("control.key_press", key="esc")
    ctx.action("observe.wait", seconds=ESC_WAIT_SECONDS)
    ctx.action("observe.capture_screen")
    _dump(ctx, "关闭关键词弹窗后")
    ctx.action("control.key_press", key="esc")
    ctx.action("observe.wait", seconds=ESC_WAIT_SECONDS)
    ctx.action("observe.capture_screen")
    _dump(ctx, "关闭合成页后")
    return {"action": "probed"}
