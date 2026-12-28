"""只读识别试验（临时 Step，不点击）：确认中文界面 Drive 页的可识别特征。"""
from lalc import RunContext, step

# 第二个按钮（镜像迷宫）与整列按钮的区域，按 1280x720 现现场坐标
TILE_REGION = {"x": 350, "y": 165, "width": 200, "height": 110}
COLUMN_REGION = {"x": 340, "y": 80, "width": 210, "height": 440}
# 待验证的现有素材：都是英文文字模板，中文界面预期不命中
ASSETS = ("drive/inferno", "mirror/entry")


def _dump(items: list[dict]) -> str:
    """把 OCR 条目压成一行，便于在日志里对照位置。"""
    return " | ".join(
        f"{item.get('text')}@{item.get('centerxy')}({float(item.get('score') or 0):.2f})"
        for item in items
    )


@step
def execute(ctx: RunContext) -> None:
    """只观察：整屏 OCR、按钮区域多次调参 OCR、现有素材匹配结果。"""
    ctx.action("observe.capture_screen")
    full = (ctx.action("observe.ocr") or {}).get("items") or []
    ctx.log(f"全屏 OCR 共 {len(full)} 条：{_dump(full)}")
    for name, region, options in (
        ("tile 默认", TILE_REGION, None),
        ("tile thresh0.15", TILE_REGION, {"thresh": 0.15}),
        ("tile unclip2.4", TILE_REGION, {"thresh": 0.15, "unclip_ratio": 2.4}),
        ("column 默认", COLUMN_REGION, None),
    ):
        result = ctx.action("observe.ocr", region=region, det_options=options) or {}
        items = result.get("items") or []
        ctx.log(f"{name} OCR 共 {len(items)} 条：{_dump(items)}")
    for asset in ASSETS:
        hits = ctx.action("observe.match_asset", asset=asset, threshold=0.7) or []
        ctx.log(f"素材 {asset} 命中 {len(hits)} 个（阈值 0.7）")
