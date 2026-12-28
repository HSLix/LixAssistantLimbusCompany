"""只读测量试验：重新标定「卡片框左下角角标 → 整卡矩形」的内缩（新 12x11 角标模板）。

mirror/shop/ego_corner 的模板已从 16x16 换成 12x11（主流程表里只登记了 (16,16): (1,7)），
step.mirror_sell_gift_slot 因此拿不到内缩、退回标称网格。本步不改素材、不点击、不保存，
只在当前 Sell E.G.O Gift 弹窗上量两件事：

1) 逐格匹配角标 mirror/shop/ego_corner（阈值 0.8），记录命中框与模板宽高；
2) 逐格用 mirror/gift 图鉴（阈值降到 0.6）匹配已入库的饰品卡：这些命中框就是该素材当初保存时的
   整卡矩形，代表「和之前一样」的取景。

两者相减得到该模板尺寸下应登记的内缩：左内缩 = 饰品卡框左边 − 角标框左边，
底内缩 = 角标框底边 − 饰品卡框底边；逐格列出看离散度，再据此决定主流程的常量。
"""
import re

from lalc import RunContext, step

# 右侧饰品列表区域（与主流程一致）
GRID_REGION = {"x": 615, "y": 195, "width": 505, "height": 345}
# 现场几何（与 step.mirror_sell_gift_slot / sub_workflow.mirror_sell_gift_maintain 一致）
COLUMNS = 5
COLUMN_LEFT = 645
COL_STEP = 92
CARD_WIDTH = 68
CARD_HEIGHT = 73
CELL_PAD = 10
PRICE_TOP_DELTA = 89
ROW_TOLERANCE = 8
MIN_ROW_PRICES = 2
FIRST_ROW_TOP = 215
TOP_BUFFER = 8
LIST_BOTTOM = 535
CORNER_ASSET = "mirror/shop/ego_corner"
CORNER_THRESHOLD = 0.8
GIFT_GROUP = "mirror/gift"
# 已入库的饰品模板按 0.6 找：这里只要「这块卡片当初是怎么截的」，不要求它仍然达到默认阈值 0.9
GIFT_THRESHOLD = 0.6
# 每条日志里最多列几个饰品卡命中
MAX_GIFT_HITS = 3
# 只把宽高在这个范围内的饰品命中当成整卡模板（排除图鉴里的小图、角标、图标类素材）
CARD_MIN_SIDE = 50
CARD_MAX_SIDE = 100


def _rows(ctx: RunContext) -> list:
    """用格区价格数字反推本屏完整可见的卡片行，口径与 sub_workflow.mirror_sell_gift_maintain 一致。"""
    result = ctx.action("observe.ocr", region=GRID_REGION) or {}
    clusters: list = []
    for item in result.get("items") or []:
        digits = re.sub(r"[^0-9]", "", str(item.get("text", "")))
        center = item.get("centerxy")
        if len(digits) < 2 or not center:
            continue
        y = int(center[1])
        for cluster in clusters:
            if abs(cluster[0] - y) <= ROW_TOLERANCE:
                cluster[1].append(digits)
                break
        else:
            clusters.append([y, [digits]])
    rows = []
    for y, prices in clusters:
        if len(prices) < MIN_ROW_PRICES:
            continue
        top = y - PRICE_TOP_DELTA
        if top < FIRST_ROW_TOP - TOP_BUFFER or top + CARD_HEIGHT > LIST_BOTTOM:
            continue
        rows.append((top, prices))
    rows.sort()
    return rows


def _windows(rows: list) -> list:
    """按本屏行几何生成逐格搜索窗口：卡片矩形四周各放宽 CELL_PAD，再夹在格区区域内。"""
    windows: list = []
    x_max = GRID_REGION["x"] + GRID_REGION["width"]
    y_max = GRID_REGION["y"] + GRID_REGION["height"]
    for top, _prices in rows:
        for column in range(COLUMNS):
            left = COLUMN_LEFT + COL_STEP * column
            x0 = max(left - CELL_PAD, GRID_REGION["x"])
            y0 = max(top - CELL_PAD, GRID_REGION["y"])
            x1 = min(left + CARD_WIDTH + CELL_PAD, x_max)
            y1 = min(top + CARD_HEIGHT + CELL_PAD, y_max)
            if x1 - x0 < CARD_WIDTH or y1 - y0 < CARD_HEIGHT:
                continue
            windows.append(
                ({"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}, top, column)
            )
    return windows


@step
def execute(ctx: RunContext) -> dict[str, str]:
    """
    在当前弹窗帧上逐格测量角标框与已入库饰品卡框，输出应登记的左内缩／底内缩候选。
    只做观察：不点击、不按键、不写素材库。
    """
    ctx.action("observe.capture_screen")
    rows = _rows(ctx)
    tops = [top for top, _prices in rows]
    ctx.log(f"测量：价格行反推出 {len(rows)} 个完整卡片行（标称卡片顶边 {tops}）", level="info")
    windows = _windows(rows)
    if not windows:
        ctx.log("测量：没有可用的格子窗口，无法标定（弹窗未开或格区不可见）", level="warning", screenshot=True)
        return {"rows": str(len(rows)), "cells": "0", "insets": "none"}

    groups = (
        ctx.action(
            "observe.match_asset_group_in_regions",
            group=GIFT_GROUP,
            regions=[window for window, _top, _column in windows],
            threshold=GIFT_THRESHOLD,
            nms=False,
        )
        or []
    )

    implied: list = []
    cell_count = 0
    for index, (window, top, column) in enumerate(windows):
        cell_count += 1
        corners = (
            ctx.action(
                "observe.match_asset",
                asset=CORNER_ASSET,
                region=window,
                threshold=CORNER_THRESHOLD,
            )
            or []
        )
        corner_detail = "; ".join(
            f"({hit.get('x')},{hit.get('y')},{hit.get('width')}x{hit.get('height')})"
            f" s={round(float(hit.get('score') or 0.0), 3)}"
            for hit in corners
        ) or "未命中"
        gifts = []
        for hit in (groups[index] if index < len(groups) else []) or []:
            width = int(hit.get("width") or 0)
            height = int(hit.get("height") or 0)
            if not (CARD_MIN_SIDE <= width <= CARD_MAX_SIDE and CARD_MIN_SIDE <= height <= CARD_MAX_SIDE):
                continue
            gifts.append(hit)
        gifts.sort(key=lambda hit: float(hit.get("score") or 0.0), reverse=True)
        gift_detail = "; ".join(
            f"{str(hit.get('logical_name', '')).rsplit('/', 1)[-1]}"
            f"({hit.get('x')},{hit.get('y')},{hit.get('width')}x{hit.get('height')})"
            f" s={round(float(hit.get('score') or 0.0), 3)}"
            for hit in gifts[:MAX_GIFT_HITS]
        ) or "无整卡命中"
        ctx.log(
            f"第{top}行第{column + 1}列（标称顶边 {top}）：角标 {corner_detail} ｜ 饰品卡 {gift_detail}",
            level="info",
        )
        if not corners or not gifts:
            continue
        corner = corners[0]
        card = gifts[0]
        left_inset = int(card.get("x") or 0) - int(corner.get("x") or 0)
        bottom_inset = (
            int(corner.get("y") or 0)
            + int(corner.get("height") or 0)
            - (int(card.get("y") or 0) + int(card.get("height") or 0))
        )
        size = (int(corner.get("width") or 0), int(corner.get("height") or 0))
        implied.append((size, left_inset, bottom_inset))
        ctx.log(
            f"第{top}行第{column + 1}列：角标尺寸 {size}、饰品卡 "
            f"{str(card.get('logical_name', '')).rsplit('/', 1)[-1]} 的整卡 "
            f"({card.get('x')},{card.get('y')},{card.get('width')}x{card.get('height')})"
            f" → 反推内缩（左 {left_inset}，底 {bottom_inset}）",
            level="info",
            screenshot=True,
        )

    if implied:
        sizes = sorted({item[0] for item in implied})
        summary = "; ".join(
            f"尺寸 {size}：左内缩 {sorted(item[1] for item in implied if item[0] == size)}、"
            f"底内缩 {sorted(item[2] for item in implied if item[0] == size)}"
            for size in sizes
        )
        ctx.log(f"测量汇总（{len(implied)} 格可反推）：{summary}", level="info", screenshot=True)
        med = sorted((item[1], item[2]) for item in implied)[len(implied) // 2]
        return {
            "rows": str(len(rows)),
            "cells": str(cell_count),
            "insets": f"({med[0]},{med[1]})",
        }
    ctx.log("测量：没有任何格子同时命中角标与饰品卡，无法反推内缩", level="warning", screenshot=True)
    return {"rows": str(len(rows)), "cells": str(cell_count), "insets": "none"}
