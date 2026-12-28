"""临时观察探针：点一次主界面体力读数，采集中文版体力兑换弹窗的现场文字与「»」按钮命中。

只做可逆的观察与单次点击，不点 Confirm、不消耗体力：
1. 已在弹窗里（「»」素材命中）时零输入返回；
2. 否则点一次体力读数打开弹窗，等待后整屏 OCR，记录全部文字与中心坐标；
3. 记录 main/stamina_charge_max 的命中情况，弹窗保持打开，交回后再由外层按 esc 收起。

本步不接入正式流程，只为中文界面适配采集特征。
"""
import re

from lalc import RunContext, step

# 主界面体力读数区域（与 step.check_stamina_overflow 一致），用读数框中心作为点击点
STAMINA_REGION = {"x": 340, "y": 656, "width": 100, "height": 46}
STAMINA_PATTERN = re.compile(r"(\d{1,4})[/\\|](\d{1,4})")
# 读不到读数时的回退点击点：1280x720 实测 "127/159" 中心附近
FALLBACK_POINT = (390, 672)
MAX_ASSET = "main/stamina_charge_max"
AFTER_CLICK_SECONDS = 1.5


def _region_items(ctx: RunContext, region: dict[str, int]) -> list[dict]:
    """对当前帧指定区域做一次 OCR，返回条目列表；不刷新截图。"""
    result = ctx.action("observe.ocr", region=region) or {}
    return list(result.get("items") or [])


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


@step
def execute(ctx: RunContext) -> dict[str, str]:
    """点一次体力读数并采集中文弹窗文字；起点已是弹窗或读数缺失时按说明零输入返回。"""
    ctx.action("observe.capture_screen")
    if ctx.action("observe.match_asset", asset=MAX_ASSET):
        ctx.log("当前画面已命中「»」按钮，说明体力兑换弹窗已经打开，探针不做输入")
        _dump(ctx, "已在体力兑换弹窗")
        return {"action": "already_open"}

    point = FALLBACK_POINT
    for item in _region_items(ctx, STAMINA_REGION):
        text = re.sub(r"\s+", "", str(item.get("text", "")))
        box = item.get("box") or {}
        if box and STAMINA_PATTERN.search(text):
            point = (int(box["x"] + box["width"] // 2), int(box["y"] + box["height"] // 2))
            break

    ctx.log(f"点击体力读数 {point} 打开兑换弹窗，等 {AFTER_CLICK_SECONDS} 秒后采集文字")
    ctx.action("control.click", x=point[0], y=point[1])
    ctx.action("observe.wait", seconds=AFTER_CLICK_SECONDS)
    ctx.action("observe.capture_screen")
    _dump(ctx, "打开后")
    matches = ctx.action("observe.match_asset", asset=MAX_ASSET) or []
    ctx.log(
        f"[打开后] {MAX_ASSET} 命中 {len(matches)} 个："
        + " | ".join(
            f"{hit.get('centerxy')}({float(hit.get('score') or 0.0):.3f})"
            for hit in matches
            if hit.get("centerxy")
        )
    )
    return {"action": "probed", "popup_left_open": "true"}
