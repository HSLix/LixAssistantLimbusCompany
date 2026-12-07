"""只读探测：在当前帧上实际执行「战斗准备页」与「镜牢队伍准备页」的判据，不做任何游戏输入。

用途只有一个：试运行后从日志确认 task.mirror._pick 的 prepare 分支与 team 分支在当前现场
分别命中还是落空，不改动现有 Workflow、不改判据阈值、不点击、不按键、不等待。
"""
from lalc import RunContext, normalize_match_text, step

# 判据常量与 task.mirror／step.confirm_team_battle 保持一致，只用于本次只读试验
TEAM_ASSET = "mirror/team_select"
STAR_ASSET = "mirror/star"
TEAM_BONUS_REGION = {"x": 1080, "y": 500, "width": 200, "height": 62}
TEAM_BONUS_KEYWORD = "星芒奖励"
CN_PREPARE_REGION = {"x": 1100, "y": 452, "width": 180, "height": 48}
PREPARE_ASSET = "prepare_team/clear_selection"
CN_CLEAR_TEXT = "重置选择"
EN_CLEAR_TEXT = "Clear Selection"


def _norm(text: str) -> str:
    """与 task.mirror 相同的规范化：去空白与符号并转小写，保留中文与数字。"""
    return normalize_match_text(text)


def _text_in(items: list[dict], region: dict[str, int]) -> str:
    """从整屏 OCR 条目里挑出中心落在该区域的文字，合并成规范化小写文本。"""
    left = int(region["x"])
    top = int(region["y"])
    right = left + int(region["width"])
    bottom = top + int(region["height"])
    parts: list[str] = []
    for item in items:
        center = item.get("centerxy") or (0, 0)
        x, y = int(center[0]), int(center[1])
        if left <= x <= right and top <= y <= bottom:
            text = str(item.get("text", ""))
            if text:
                parts.append(text)
    return _norm(" ".join(parts))


def _hits(ctx: RunContext, asset: str) -> list[dict]:
    """按素材默认阈值匹配当前帧，返回全部命中。"""
    return ctx.action("observe.match_asset", asset=asset) or []


def _detail(hits: list[dict]) -> str:
    """命中摘要：数量、最高分与中心点。"""
    if not hits:
        return "0 处"
    best = hits[0]
    return (
        f"{len(hits)} 处，最高分 {round(float(best.get('score') or 0.0), 3)}，"
        f"中心 {tuple(best.get('centerxy') or ())}"
    )


@step
def execute(ctx: RunContext) -> dict[str, str]:
    """重新截图后只读执行两类页面判据，记录素材命中、区域文本与 condition 的实际返回值。"""
    meta = ctx.action("observe.capture_screen")
    prepare_hits = _hits(ctx, PREPARE_ASSET)
    team_hits = _hits(ctx, TEAM_ASSET)
    star_hits = _hits(ctx, STAR_ASSET)
    result = ctx.action("observe.ocr") or {}
    items = list(result.get("items") or [])
    clear_text = _text_in(items, CN_PREPARE_REGION)
    bonus_text = _text_in(items, TEAM_BONUS_REGION)

    # 与 task.mirror._pick 相同口径：把准备页按钮区文字作为 clear_text 交给 condition
    prepare_condition = bool(
        ctx.condition("step.confirm_team_battle", clear_text=clear_text)
    )
    # Step 自身口径：不带 clear_text，模板不中时走局部 OCR 兜底
    prepare_self = bool(ctx.condition("step.confirm_team_battle"))
    # 单独验证文字兜底分支：中文「重置选择」与英文 Clear Selection 两种输入
    prepare_cn_text = bool(
        ctx.condition("step.confirm_team_battle", clear_text=CN_CLEAR_TEXT)
    )
    prepare_en_text = bool(
        ctx.condition("step.confirm_team_battle", clear_text=EN_CLEAR_TEXT)
    )
    # 与 task.mirror._pick 相同口径的镜牢队伍页判据：模板命中或右下角「星芒奖励」
    team_matched = bool(team_hits) or TEAM_BONUS_KEYWORD in bonus_text

    ctx.log(
        f"探测帧 {meta['width']}x{meta['height']}："
        f"{PREPARE_ASSET} {_detail(prepare_hits)}；"
        f"{TEAM_ASSET} {_detail(team_hits)}；"
        f"{STAR_ASSET} {_detail(star_hits)}",
        level="info",
        screenshot=True,
    )
    ctx.log(
        f"准备页按钮区文字 {clear_text!r}；镜牢队伍页右下角文字 {bonus_text!r}；"
        f"prepare condition（task.mirror 口径）={prepare_condition}、"
        f"prepare condition（Step 自身口径）={prepare_self}、"
        f"中文文字兜底={prepare_cn_text}、英文文字兜底={prepare_en_text}；"
        f"team 判据={team_matched}",
        level="info",
    )

    # 只模拟这两条判据的分派顺序（team 在 prepare 之前），不代表完整 _pick 的结论
    if team_matched:
        kind = "team（镜牢前队伍准备页）"
    elif prepare_condition:
        kind = "prepare（战斗前准备页）"
    else:
        kind = "两条判据都未命中"

    return {
        "size": f"{meta['width']}x{meta['height']}",
        "prepare_asset_hits": _detail(prepare_hits),
        "team_asset_hits": _detail(team_hits),
        "star_asset_hits": _detail(star_hits),
        "clear_text": clear_text,
        "bonus_text": bonus_text,
        "prepare_condition": str(prepare_condition),
        "prepare_self": str(prepare_self),
        "prepare_cn_text": str(prepare_cn_text),
        "prepare_en_text": str(prepare_en_text),
        "team_matched": str(team_matched),
        "kind": kind,
    }
