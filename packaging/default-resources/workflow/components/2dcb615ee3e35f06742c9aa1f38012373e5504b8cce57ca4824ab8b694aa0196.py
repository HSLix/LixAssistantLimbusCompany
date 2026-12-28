"""只读试验：用默认阈值匹配镜牢主题包页的未探索标记，输出命中与卡片归属供开发核对。"""
from lalc import RunContext, step

# 与 sub_workflow.mirror_theme_pack 同一份素材、区域与归属规则
NEW_TAG_ASSET = "mirror/theme_pack_new_tag"
NEW_TAG_REGION = {"x": 0, "y": 170, "width": 1280, "height": 30}
DETAIL_ASSET = "mirror/theme_pack_detail"
NEW_TAG_MAX_DX = 320


@step
def execute(ctx: RunContext) -> dict[str, int]:
    """
    只观察不动作：先截图，再用默认阈值匹配卡片详情图标与 y 170~200 的未探索标记，
    记录每个命中的中心与分数，并按卡片范围推断标记属于第几张卡片。
    """
    ctx.action("observe.capture_screen")
    details = sorted(
        ctx.action("observe.match_asset", asset=DETAIL_ASSET) or [],
        key=lambda hit: int((hit.get("centerxy") or (0, 0))[0]),
    )
    tags = ctx.action("observe.match_asset", asset=NEW_TAG_ASSET, region=NEW_TAG_REGION) or []
    centers = [int((detail.get("centerxy") or (0, 0))[0]) for detail in details]
    gaps = [b - a for a, b in zip(centers, centers[1:]) if b > a]
    spacing = min(gaps) if gaps else NEW_TAG_MAX_DX
    ctx.log(
        f"详情图标命中 {len(details)} 个："
        + "、".join(
            f"{tuple(int(value) for value in (detail.get('centerxy') or (0, 0)))}"
            f"({float(detail.get('score') or 0.0):.3f})"
            for detail in details
        )
    )
    ctx.log(
        f"未探索标记命中 {len(tags)} 个："
        + (
            "、".join(
                f"{tuple(int(value) for value in (tag.get('centerxy') or (0, 0)))}"
                f"({float(tag.get('score') or 0.0):.3f})"
                for tag in tags
            )
            if tags else "无（默认阈值在 y 170~200 未匹配到）"
        )
    )
    spans = []
    for index, detail in enumerate(details):
        center = int((detail.get("centerxy") or (0, 0))[0])
        width = int(detail.get("width") or 0)
        right = center + max(20, width // 2 + 4)
        spans.append((index, right - spacing, right))
    ctx.log(
        f"卡片间距推断 {spacing}px；卡片横向范围 "
        + "、".join(f"#{index + 1}[{left},{right}]" for index, left, right in spans)
    )
    owners = []
    for tag in tags:
        x = int((tag.get("centerxy") or (0, 0))[0])
        owner = next((index for index, left, right in spans if left <= x <= right), None)
        owners.append(owner + 1 if owner is not None else 0)
    ctx.log(f"标记归属卡片序号 {owners}（0 表示没有落在任何卡片范围）")
    return {"details": len(details), "tags": len(tags), "spacing": int(spacing)}
