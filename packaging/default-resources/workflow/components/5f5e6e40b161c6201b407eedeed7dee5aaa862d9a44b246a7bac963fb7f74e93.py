"""镜牢商店融合：每次调用按当前融合页推进一轮，优先做「现成融合」，否则点融合耗材。

现场（1280x720，Run 503~512）实测：
- Fusion Available 标签在右侧列表顶端（实测 y≈218~242）；标签下方这一行是「现成配方」卡，最多五张，
  与下方 E.G.O Gifts Owned 网格同列（列距约 90、左对齐面板内容左边 x≈645）。点中可融合的那张会自动
  把配方材料放进融合格并显示结果预测，此时 Fusion Available 消失、列表上移。
  2026-11-24 现场（Run 614 卡住的那一帧）实测：第一张卡上方显示红色 Cannot Fuse，点它没有任何反应，
  第二张卡点中才有 100% 预测；旧逻辑「只点标签下方第一张」因此会一轮轮空转。
  本步改为开发者要求的固定落点方案：不判断哪张能融合，从左往右依次点这一行的五个固定落点。
- 融合页左侧环形区域里还有一个空的「最后融合格」，素材 mirror/shop/fuse/final_fuse_place
  在它还在时空位命中（实测中心 (200,349)、分数 1.0）；点满材料后该空位消失。
- 右侧 Gifts Owned 列表里的礼物卡与售出弹窗的 mirror/gift/* 模板同尺寸（实测 68x73），
  mirror/gift 整组匹配在 0.85 阈值能命中当前屏的礼物卡（0.874~0.932）。
- 右侧网格实测为 3 行 x 5 列：卡片 68x73，列距 95（首列 x≈640），行距 91（首行 y≈220、
  第二行 311、第三行 402）。Run 524 原匹配区域从 y=240 起，首行整行被切掉（模板高 73，
  顶部被裁掉就无法对齐），首行礼物永远匹配不到；区域改为 y=205..575。
- 点过礼物卡后鼠标停在卡上会弹出 E.G.O GIFT 详情浮窗，盖住网格右半边：Run 524 同一页
  没有浮窗时整组命中 8 张（含 venomous_skin 0.908），浮窗出现后只剩左两列 3 张。
  因此每点完一张就点标题栏空点把光标移开、收起浮窗，再截屏复查左侧融合格。
- 右侧耗材只匹配一次（开发者要求）：调用开始时那一帧截图上把本帧所有耗材的坐标一次记下来，
  之后按坐标逐个点击；点完后的截图只用于看 final_fuse_place 是否消失（融合格是否塞满），
  不再重新匹配右侧列表，避免浮窗／选中高亮让第二帧漏识别。
- 这一次匹配改为「逐窗匹配」（开发者要求：复用自维护饰品获取饰品位置的那套办法，不读卡面数字角标）：
  先用素材 mirror/shop/ego_corner（卡片框左下角的角标）在整片列表区域里定位每张卡片，按
  标定内缩（左 1、底 4）倒推整卡矩形（与 step.mirror_sell_gift_slot／step.mirror_sell_gift_measure
  同一套常量，不按模板宽高查表，也不拒绝其它尺寸），每张卡四周各放宽 CELL_PAD（10）像素生成一个搜索窗口，交给
  observe.match_asset_group_in_regions 在同一帧里分别匹配（模板只读、解码一次）。
  逐窗把待匹配位置从约 13 万降到约 6 千（整块匹配现场实测约 11 秒一次）。
  角标一张都没定位到、或逐窗一张都没命中时退回一次整块匹配，保证不会因为几何假设漏检。
- 点一张礼物卡会把它放进融合格，但礼物卡仍留在原位（只是加高亮），列表不会重排，
  所以同一帧预计算的多张卡坐标可以依次点击；每点一次都在左侧区域复查 final_fuse_place。
- 融合页底部 Fuse (804,586) 会打开确认弹窗，确认按钮文案为 Confirm。
  耗材路径沿用「Confirm 优先、读不到按一次 Enter 兜底」；Fusion Available 固定落点路径不按 Enter，
  因为要用「有没有确认弹窗」决定换下一个落点，读不到就按这个落点没有可融合配方处理。
- 点掉融合确认弹窗后游戏会弹出 E.G.O Gift GET! 到手弹窗，它盖住融合页：
  两条路径一样——点完 Confirm 就清空耗材位置记录并交回融合循环，由
  sub_workflow.mirror_shop_fuse 的下一轮按「遇到就处理」识别到手弹窗后确认；
  本步不再复查到手弹窗，也不判定这次融合成功还是失败（开发者要求）。
- 右侧滚动条滑块与售出弹窗同一模板 mirror/shop/sell_gift_scroll_end（实测 0.983）。

Fusion Available 一行最多五个固定落点，每点一个落点就点一次 Fuse，出现融合确认弹窗才算这张可融合；
五个落点都不行就记一条带截图的 warning，并在本次会话跳过这一行，继续处理下方耗材。
耗材路径一次调用最多点 5 张耗材卡（Super Shop 上限），提前点满、final_fuse_place 消失时立即
点 Fuse 并确认融合；否则把已点的材料记录进运行时，交回上层继续匹配或滚动。

融合成功率（开发者新增条件，区域 (420,440)~(500,490)，全屏 OCR 取文字中心落在该矩形的项）：
- 读取时机与 final_fuse_place 模板复查一致：每点入一张耗材后，在同一帧读一次成功率；达到 99% 及以上
  就当场点 Fuse＋确认，不再等 final_fuse_place 消失。每轮开头不再读成功率（开发者要求）；
  确认后不做验收（开发者要求）：不复查到手弹窗、没有失败分支，交给融合循环按后续画面分派；
- mode="percent_exit" 供上层在「右侧列表划到最底、可选耗材都选完」时收尾判断：
  成功率 ≥90% 也确认融合，低于 90%（或读不到）零输入返回 percent_low，由上层按原条件退出。

采样与通用分流（开发者要求）：
- 每次调用只做一次全屏 OCR：标题、Select a Keyword 提示、Fusion Available 中文兜底与成功率
  都从这同一份 items 里按区域（文字中心）筛出来，不再分别做局部 OCR（原来每轮 3 次区域 OCR）；
  确认弹窗内按 Fuse／Confirm 也用同一帧的 items 定位，不重复做局部识别。
- 帧不是融合页、关键词弹窗，且整帧文字命中 CONNECTING／连接中／加载 等过渡关键词时，零输入返回
  transition，交外层等待后重新观察；融合确认弹窗还开着时同样零输入返回 transition，不重复点 Fuse。
"""
import re
import unicodedata

from lalc import RunContext, step

# 融合页标识（开发者要求：判据只保留一份）：标题区域与中英文关键词统一由
# sub_workflow.mirror_shop_fuse.condition 维护，本步只查那一个 condition，不再复制区域/关键词；
# 以后把模板换成 OCR 或改标题区域，只改那一处。
# 关键词弹窗 / Select a Keyword 提示：出现时说明本次会话还没选流派，本步不做任何点击
FUSE_KEYWORD_TITLE_REGION = {"x": 380, "y": 70, "width": 520, "height": 60}
FUSE_KEYWORD_TITLE_KEYWORD = "fusionkeywordselection"
# 中文标题是「合成 - 关键词选择」（Run 713 现场文字中心 (641,101)）
FUSE_KEYWORD_TITLE_KEYWORDS_ZH = ("关键词",)
FUSE_KEYWORD_PROMPT_REGION = {"x": 730, "y": 350, "width": 250, "height": 60}
FUSE_KEYWORD_PROMPT = "selectakeyword"
# 中文提示是「请选择关键词。」（Run 713 现场文字中心 (847,386)）
FUSE_KEYWORD_PROMPT_ZH = "选择关键词"
# 右侧 Fusion Available 标签只在列表顶端出现；限定区域可避开下方 E.G.O Gifts Owned 的相似横幅
# （实测同一模板在 Gifts Owned 上还会给 0.809 的误命中）
FUSE_AVAILABLE_ASSET = "mirror/shop/fuse/fusion_available"
FUSE_AVAILABLE_REGION = {"x": 620, "y": 200, "width": 510, "height": 75}
FUSE_AVAILABLE_THRESHOLD = 0.9
# 中文界面现成合成标签的写法尚未采集到现场证据：按「可」+「合成／融合」的保守组合兵底，
# 命中时记 info，便于后续用真实证据收窄；模板命中优先。
# Fusion Available 这一行最多五张配方卡（开发者要求：不判断哪张能融合，五个固定落点从左往右点）。
# 2026-11-24 16:23 现场（1280x720）实测：标签 (637,218,153x25)；这一行卡片与下方 E.G.O Gifts Owned
# 同列（列距约 90、左对齐内容左边 x≈645），卡片中心 y≈300；第一张卡上方会显示红色 Cannot Fuse，
# 点它没有任何反应（Run 614 就是在这里空转），第二张卡点中才装填配方。旧逻辑「只点第一张」已废弃。
FUSE_ROW_POINTS = (
    (679, 300),
    (769, 300),
    (859, 300),
    (949, 300),
    (1039, 300),
)
# 融合确认后的 E.G.O Gift GET! 到手弹窗不在本步识别（开发者要求：不做验收），
# 由融合循环下一轮按「遇到就处理」交给 step.mirror_gift_get_confirm 确认。
# 本次会话是否已经判定 Fusion Available 一行都不可融合（由 step.mirror_shop_fuse_open 开新会话时清空）
RECIPE_BLOCKED_KEY = "fuse_recipe_blocked"
# 左侧环形区域与最后融合格空位
LEFT_PANEL_REGION = {"x": 140, "y": 150, "width": 430, "height": 420}
FINAL_FUSE_ASSET = "mirror/shop/fuse/final_fuse_place"
FINAL_FUSE_THRESHOLD = 0.85
# 右侧 Gifts Owned 网格（避开滚动条）。上边界必须高于首行卡片 y≈220，否则 73px 高的模板
# 会被区域裁掉顶部而全部匹配失败；下边界覆盖到第三行卡片底部（402+73=475）。
RIGHT_LIST_REGION = {"x": 630, "y": 205, "width": 500, "height": 370}
LIST_TOP = 205
LIST_BOTTOM = RIGHT_LIST_REGION["y"] + RIGHT_LIST_REGION["height"]
# 逐窗匹配（开发者要求：复用自维护饰品获取饰品位置的那套办法，不再读卡面上的数字角标）：
# 用素材 mirror/shop/ego_corner（贴在卡片框左下角的角标）在整片列表区域里定位每张卡片：
# 角标模板的左边／底边与卡片框有固定内缩，按命中模板宽高查表归一化后倒推整卡矩形
# （卡片左边 = 角标左边 + 左内缩、卡片底边 = 角标底边 − 底内缩、卡片顶边 = 底边 − 卡高），
# 与 step.mirror_sell_gift_slot._card_by_corner、step.mirror_sell_gift_measure._card_rect 同一套换算；
# 卡片宽高全场统一 68x73（售出弹窗与融合页实测一致）。
# 每张卡再按四周各放宽 CELL_PAD（开发者要求 10）像素生成一个搜索窗口，交给
# observe.match_asset_group_in_regions 在同一帧里分别匹配（模板只读、解码一次）。
# 窗口内可匹配位置只有 21x21=441 个，整块区域（500x370）是 433x298≈12.9 万个。
CORNER_ASSET = "mirror/shop/ego_corner"
CORNER_THRESHOLD = 0.8
# 角标模板裁剪边距与卡片框不是零距离，内缩只由「模板左边/底边与卡片框的相对位置」决定，与模板宽高无关：
# 与 step.mirror_sell_gift_slot / step.mirror_sell_gift_measure 共用同一对标定值（Run 875 现场 9 格标定，
# 模板 12x11：左内缩 1、底内缩 4），倒推出的 68x73 整卡框与素材库已入库饰品的整卡框逐格一致。
# 素材再被重裁时用 step.probe_corner_calib 复测，不在本文件另维护尺寸表。
CORNER_LEFT_INSET = 1
CORNER_BOTTOM_INSET = 4
# 标定时用的模板尺寸，只用于日志提示（不参与判定）
CORNER_CALIB_SIZE = (12, 11)
CARD_WIDTH = 68
CARD_HEIGHT = 73
CELL_PAD = 10
# 同一张卡被多个角标命中时，整卡中心相距在这个范围内视为同一张卡
CARD_DEDUP_RADIUS = 20
# 多窗口结果合并时，命中中心相距不超过这么多像素视为同一张卡
DEDUP_RADIUS = 3
# 点完一张卡后收起详情浮窗用的标题栏空点（与 step.mirror_shop_fuse_scroll 的刷新点一致，
# 位于 Recipes 与 Fusion Guide 之间；点它只把光标移开，不会触发任何按钮、不改融合状态）
TIP_DISMISS_POINT = (800, 160)
TIP_DISMISS_WAIT_SECONDS = 0.4
GIFT_GROUP = "mirror/gift"
CONSUMABLE_THRESHOLD = 0.85
# 同一帧最多点几张耗材卡：Super Shop 最多五个融合格，普通商店只会有三个
MAX_MATERIALS_PER_CALL = 5
# 已点过的耗材记录：按位置（半径 30）判断，列表不重排时不会重复点同一张卡
RUNTIME_KEY = "mirror.runtime"
USED_KEY = "fuse_used"
USED_RADIUS = 30
# 底部 Fuse 按钮：OCR 为主，兜底落点与现场实测一致
FUSE_BUTTON_REGION = {"x": 640, "y": 555, "width": 300, "height": 60}
FUSE_FALLBACK = (804, 586)
# 融合确认弹窗的 Confirm：居中区域 OCR，读不到时按 Enter；
# 同一区域也用来判断「确认弹窗还开着」（确认按钮仍在），此时不重复点 Fuse。
CONFIRM_REGION = {"x": 300, "y": 300, "width": 680, "height": 300}
CONFIRM_WORDS = ("confirm", "确认")
# 融合成功率区域（开发者指定 (420,440) 到 (500,490)）：全屏 OCR 后按文字中心筛进这个矩形。
# 每点入一张耗材后 ≥99% 直接确认融合；上层滚到最底、可选耗材都选完时 ≥90% 也确认融合。
PERCENT_REGION = {"x": 420, "y": 440, "width": 80, "height": 50}
PERCENT_X_RANGE = (420, 500)
PERCENT_Y_RANGE = (440, 490)
PERCENT_FUSE_DIRECT = 99.0
PERCENT_FUSE_AT_BOTTOM = 90.0
PERCENT_NUMBER_PATTERN = r"\d+(?:\.\d+)?"
# 融合确认后不再有界轮询复查到手弹窗（开发者要求：遇到就处理，不做验收）。
# 通用过渡态关键词（联网/加载）：命中时按「过渡」等待，不当业务失败。
TRANSITION_KEYWORDS = ("connecting", "正在连接", "连接中", "重新连接", "加载中", "loading")
# 动作后的固定等待
RECIPE_WAIT_SECONDS = 1.2
CLICK_WAIT_SECONDS = 1.2
FUSE_WAIT_SECONDS = 1.2
CONFIRM_WAIT_SECONDS = 1.5


from lalc import normalize_match_text, ocr_condition_args


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，保留所有语言的字母，避免中文 OCR 断字影响文字匹配。"""
    return normalize_match_text(text)


def _frame_items(ctx: RunContext) -> list:
    """对当前帧做一次全屏 OCR，返回全部文字项；不刷新截图，同帧多处判据共用这一份结果。"""
    result = ctx.action("observe.ocr") or {}
    return result.get("items") or []


def _items_in(items: list, region: dict[str, int]) -> list:
    """筛出文字中心落在指定矩形内的文字项；坐标沿用全屏 OCR 的原图坐标，不再平移。"""
    x0, y0 = int(region["x"]), int(region["y"])
    x1 = x0 + int(region["width"])
    y1 = y0 + int(region["height"])
    selected = []
    for item in items:
        center = item.get("centerxy")
        if not center:
            continue
        x, y = int(center[0]), int(center[1])
        if x0 <= x <= x1 and y0 <= y <= y1:
            selected.append(item)
    return selected


def _items_text(items: list, region: dict[str, int]) -> str:
    """把一个区域内的文字项拼成规范化小写文本。"""
    joined = " ".join(
        str(item.get("text", "")) for item in _items_in(items, region) if item.get("text")
    )
    return _norm(joined)


def _transition_hint(items: list) -> str:
    """通用过渡态检测：整帧文字里命中的联网/加载关键词，未命中返回空串（只用于分流，不点击）。"""
    text = _norm(" ".join(str(item.get("text", "")) for item in items if item.get("text")))
    for word in TRANSITION_KEYWORDS:
        if word in text:
            return word
    return ""


def _on_fuse_page(ctx: RunContext, items: list) -> bool:
    """当前帧是否在 Fuse E.G.O Gift 融合页：只查 sub_workflow.mirror_shop_fuse.condition，
    并把本帧已取的全屏 OCR 传进去复用，不重复识别、不复制标题区域与关键词。
    """
    return bool(
        ctx.condition(
            "sub_workflow.mirror_shop_fuse", **ocr_condition_args({"items": items})
        )
    )


def _keyword_popup_open(items: list) -> bool:
    """当前帧是否叠着 Fusion - Keyword Selection 弹窗（英文或用中文「关键词」判定）。"""
    title = _items_text(items, FUSE_KEYWORD_TITLE_REGION)
    if FUSE_KEYWORD_TITLE_KEYWORD in title:
        return True
    return any(word in title for word in FUSE_KEYWORD_TITLE_KEYWORDS_ZH)


def _keyword_prompt(items: list) -> bool:
    """融合页右侧是否还显示 Select a Keyword／请选择关键词。"""
    prompt = _items_text(items, FUSE_KEYWORD_PROMPT_REGION)
    return FUSE_KEYWORD_PROMPT in prompt or FUSE_KEYWORD_PROMPT_ZH in prompt


def _settings(ctx: RunContext) -> dict:
    """RunState.settings；不可用时按空字典处理。"""
    settings = ctx.run_state.settings
    return settings if isinstance(settings, dict) else {}


def _used(ctx: RunContext) -> list:
    """读取本次融合会话已点过的耗材位置记录。"""
    runtime = _settings(ctx).get(RUNTIME_KEY)
    record = runtime.get(USED_KEY) if isinstance(runtime, dict) else None
    return record if isinstance(record, list) else []


def _write_runtime(ctx: RunContext, key: str, value) -> None:
    """写一条本次融合会话的运行时记录；写不进去只记 warning。"""
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法记录融合耗材位置", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[key] = value
    settings[RUNTIME_KEY] = runtime


def _mark_used(ctx: RunContext, name: str, center) -> None:
    """点之前先记下这张卡的位置，重入时不会对同一张卡重复点击。"""
    record = _used(ctx)
    record.append({"name": str(name), "x": int(center[0]), "y": int(center[1])})
    _write_runtime(ctx, USED_KEY, record)


def _is_used(record: list, center) -> bool:
    """该位置是否已经在本次会话点过：列表不重排，按半径判断即可。"""
    x, y = int(center[0]), int(center[1])
    for item in record:
        if not isinstance(item, dict):
            continue
        if abs(x - int(item.get("x", 0))) <= USED_RADIUS and abs(y - int(item.get("y", 0))) <= USED_RADIUS:
            return True
    return False


def _point_in(items: list, region: dict[str, int], words: tuple[str, ...]):
    """在指定区域找包含任一关键词（英文／中文）的文字中心；找不到返回 None。"""
    for item in _items_in(items, region):
        text = _norm(item.get("text", ""))
        if not any(word in text for word in words):
            continue
        center = item.get("centerxy")
        if center:
            return (int(center[0]), int(center[1]))
    return None


def _confirm_dialog_open(items: list) -> bool:
    """当前帧是否还叠着融合确认弹窗（确认按钮区域读到 Confirm／确认）：出现时只等待，不重复点 Fuse。"""
    return _point_in(items, CONFIRM_REGION, CONFIRM_WORDS) is not None


def _fusion_available_hits(ctx: RunContext, items: list) -> list[dict]:
    """
    当前帧是否存在现成合成（Fusion Available）：英文标签模板优先；模板不命中时
    用同帧全屏 OCR 结果按「可」+「合成／融合」中文标签兜底，命中记 info 方便后续修正。
    """
    hits = (
        ctx.action(
            "observe.match_asset",
            asset=FUSE_AVAILABLE_ASSET,
            region=FUSE_AVAILABLE_REGION,
            threshold=FUSE_AVAILABLE_THRESHOLD,
        )
        or []
    )
    hits = [hit for hit in hits if hit.get("centerxy")]
    if hits:
        return hits
    for item in _items_in(items, FUSE_AVAILABLE_REGION):
        text = _norm(item.get("text", ""))
        if "可" not in text or ("合成" not in text and "融合" not in text):
            continue
        center = item.get("centerxy")
        if not center:
            continue
        ctx.log(
            f"英文 Fusion Available 模板未命中，按中文标签 {item.get('text')!r} "
            f"@({int(center[0])},{int(center[1])}) 认定存在现成合成",
            level="info",
        )
        return [{"centerxy": [int(center[0]), int(center[1])], "score": 0.0}]
    return []


def _fuse_percent(ctx: RunContext, items: list) -> float | None:
    """
    当前帧的融合成功率百分比（开发者指定区域 (420,440)~(500,490)）：
    直接复用同帧全屏 OCR 的文字项，筛出中心落在这个矩形的项，拼成一段文本后提取 0~100 的数字取最大值。
    OCR 会把「99%」拆成「99」和「%」两项，所以先拼接再找数字；
    读不到数字时返回 None，并用 debug 记录原始文本，便于按现场证据核对或收窄区域。
    """
    texts: list[str] = []
    for item in _items_in(items, PERCENT_REGION):
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        center = item.get("centerxy")
        x, y = int(center[0]), int(center[1])
        if not PERCENT_X_RANGE[0] <= x <= PERCENT_X_RANGE[1]:
            continue
        if not PERCENT_Y_RANGE[0] <= y <= PERCENT_Y_RANGE[1]:
            continue
        texts.append(text)
    joined = " ".join(texts)
    values = [
        float(raw)
        for raw in re.findall(PERCENT_NUMBER_PATTERN, joined)
        if 0.0 <= float(raw) <= 100.0
    ]
    if not values:
        ctx.log(
            f"融合成功率区域 ({PERCENT_X_RANGE[0]},{PERCENT_Y_RANGE[0]})~"
            f"({PERCENT_X_RANGE[1]},{PERCENT_Y_RANGE[1]}) 没有读到百分比数字，"
            f"OCR 文本 {joined!r}",
            level="debug",
        )
        return None
    percent = max(values)
    ctx.log(f"融合成功率区域 OCR 文本 {joined!r} → 取最大值 {percent:g}%")
    return percent


def _percent_fuse(ctx: RunContext, reason: str, percent: float) -> dict[str, str]:
    """
    融合成功率达到阈值时确认融合：点一次 Fuse 与 Confirm（沿用 _fuse_and_confirm）后直接返回 fused。
    开发者要求不做验收：后续画面（到手弹窗／联网过渡／融合页）都由融合循环按「遇到就处理」分派，
    本步不复查到手弹窗，也没有 fuse_unconfirmed 失败路径。
    """
    ctx.log(f"融合成功率 {percent:g}%（{reason}），按开发者要求直接确认融合")
    _fuse_and_confirm(ctx, reason, 0)
    return {"action": "fused", "reason": reason, "materials": "0", "percent": f"{percent:g}"}


def _percent_exit(ctx: RunContext, percent: float | None) -> dict[str, str]:
    """
    收尾判断（上层已滚到最底、可选耗材都选完）：成功率 ≥90% 仍然确认融合；
    低于 90% 或读不到成功率时零输入返回 percent_low，由上层按原退出条件关闭融合页。
    """
    if percent is None or percent < PERCENT_FUSE_AT_BOTTOM:
        ctx.log(
            "右侧列表已到底、没有可选耗材，融合成功率 "
            + ("未读到" if percent is None else f"{percent:g}%")
            + f"（低于 {PERCENT_FUSE_AT_BOTTOM:g}%），不确认融合，交上层退出融合"
        )
        return {"action": "percent_low", "percent": "" if percent is None else f"{percent:g}"}
    return _percent_fuse(ctx, "percent_bottom_90", percent)


def _recipe_blocked(ctx: RunContext) -> bool:
    """本次融合会话是否已经判定 Fusion Available 一行都点不出融合确认弹窗。"""
    runtime = _settings(ctx).get(RUNTIME_KEY)
    return isinstance(runtime, dict) and runtime.get(RECIPE_BLOCKED_KEY) is True


def _set_recipe_blocked(ctx: RunContext) -> None:
    """记录「本次会话不再处理 Fusion Available」，由 step.mirror_shop_fuse_open 开新会话时清空。"""
    _write_runtime(ctx, RECIPE_BLOCKED_KEY, True)


def _card_rects(ctx: RunContext) -> list:
    """
    用自维护饰品那套卡片角标（素材 mirror/shop/ego_corner，贴在卡片框左下角）在右侧列表区域里
    定位每张礼物卡：按标定内缩（左 1、底 4）归一化，倒推整卡矩形（不按模板宽高查表），
    （卡片左边 = 角标左边 + 左内缩、卡片底边 = 角标底边 − 底内缩、卡片顶边 = 底边 − 卡高）；
    卡片宽高全场统一 68x73，不按格子区分。
    只保留整卡仍落在列表区域内的命中（被列表上沿／下沿裁切的残卡不参与：既匹配不到完整卡片，也不该点）。
    返回 [(整卡矩形, 角标命中), ...]，按从上到下、从左到右排序，同一张卡按中心去重。
    """
    hits = (
        ctx.action(
            "observe.match_asset",
            asset=CORNER_ASSET,
            region=RIGHT_LIST_REGION,
            threshold=CORNER_THRESHOLD,
        )
        or []
    )
    sizes: set = set()
    rects: list = []
    for hit in hits:
        width = int(hit.get("width") or 0)
        height = int(hit.get("height") or 0)
        if width <= 0 or height <= 0:
            continue
        sizes.add((width, height))
        left_inset = min(max(CORNER_LEFT_INSET, 0), width - 1)
        bottom_inset = min(max(CORNER_BOTTOM_INSET, 0), height - 1)
        left = int(hit.get("x") or 0) + left_inset
        bottom = int(hit.get("y") or 0) + height - bottom_inset
        rect = {
            "x": left,
            "y": bottom - CARD_HEIGHT,
            "width": CARD_WIDTH,
            "height": CARD_HEIGHT,
        }
        if rect["x"] < RIGHT_LIST_REGION["x"] or rect["y"] < LIST_TOP:
            continue
        if rect["y"] + CARD_HEIGHT > LIST_BOTTOM:
            continue
        rects.append((rect, hit))
    if sizes and sizes - {CORNER_CALIB_SIZE}:
        ctx.log(
            f"角标模板尺寸 {sorted(sizes)} 与标定尺寸 {CORNER_CALIB_SIZE} 不同，"
            f"仍按标定内缩 ({CORNER_LEFT_INSET},{CORNER_BOTTOM_INSET}) 倒推（不阻止使用）；"
            "若整卡裁剪出现固定偏移，用 step.probe_corner_calib 复测内缩",
            level="info",
        )
    rects.sort(key=lambda item: (item[0]["y"], item[0]["x"]))
    deduped: list = []
    centers: list = []
    for rect, hit in rects:
        cx = rect["x"] + CARD_WIDTH // 2
        cy = rect["y"] + CARD_HEIGHT // 2
        if any(
            abs(cx - seen_x) <= CARD_DEDUP_RADIUS and abs(cy - seen_y) <= CARD_DEDUP_RADIUS
            for seen_x, seen_y in centers
        ):
            continue
        centers.append((cx, cy))
        deduped.append((rect, hit))
    ctx.log(
        f"卡片角标 {CORNER_ASSET} 在右侧列表阈值 {CORNER_THRESHOLD} 命中 {len(hits)} 处，"
        f"倒推出 {len(deduped)} 张完整卡片（顶边 {[rect['y'] for rect, _hit in deduped]}）"
    )
    return deduped


def _cell_windows(ctx: RunContext, rects: list) -> list:
    """
    每张卡一个搜索窗口：整卡矩形四周各放宽 CELL_PAD 像素，并夹在列表区域内
    （窗口必须完整位于客户区，也不能小于卡片，否则这张卡不参与匹配）。
    返回按「从上到下、从左到右」排列的窗口列表。
    """
    windows: list = []
    x_max = RIGHT_LIST_REGION["x"] + RIGHT_LIST_REGION["width"]
    for rect, _hit in rects:
        x0 = max(rect["x"] - CELL_PAD, RIGHT_LIST_REGION["x"])
        y0 = max(rect["y"] - CELL_PAD, LIST_TOP)
        x1 = min(rect["x"] + CARD_WIDTH + CELL_PAD, x_max)
        y1 = min(rect["y"] + CARD_HEIGHT + CELL_PAD, LIST_BOTTOM)
        if x1 - x0 < CARD_WIDTH or y1 - y0 < CARD_HEIGHT:
            ctx.log(
                f"卡片 ({rect['x']},{rect['y']}) 的搜索窗口夹到列表区域后小于卡片，跳过这一张",
                level="warning",
            )
            continue
        windows.append(
            {"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}
        )
    return windows


def _whole_region_hits(ctx: RunContext) -> list:
    """整块匹配：逐格方案不可用时的兜底（一次匹配整片列表区域，慢但与原行为一致）。"""
    return (
        ctx.action(
            "observe.match_asset_group",
            group=GIFT_GROUP,
            region=RIGHT_LIST_REGION,
            threshold=CONSUMABLE_THRESHOLD,
        )
        or []
    )


def _gift_hits(ctx: RunContext) -> list:
    """
    本帧的 mirror/gift 命中：先用卡片角标定位每张卡的整卡矩形（与自维护饰品同一套位置获取办法），
    再按整卡四周各放宽 CELL_PAD 像素的窗口逐窗匹配（observe.match_asset_group_in_regions），
    同一帧里模板只读取／解码一次；
    角标一张都没定位到、或逐窗一张都没命中时退回一次整块匹配，保证不会因为几何假设漏检。
    多窗口结果按命中中心去重后合并（窗口之间不重叠，正常情况下不会重复）。
    """
    rects = _card_rects(ctx)
    windows = _cell_windows(ctx, rects)
    if not windows:
        ctx.log(
            "右侧列表没有用卡片角标定位出完整卡片，退回一次整块匹配（较慢）",
            level="warning",
            screenshot=True,
        )
        return _whole_region_hits(ctx)
    groups = (
        ctx.action(
            "observe.match_asset_group_in_regions",
            group=GIFT_GROUP,
            regions=windows,
            threshold=CONSUMABLE_THRESHOLD,
            nms=True,
        )
        or []
    )
    hits: list = []
    centers: list = []
    for window_hits in groups:
        for hit in window_hits or []:
            center = hit.get("centerxy")
            if not center:
                continue
            x, y = int(center[0]), int(center[1])
            if any(
                abs(x - seen_x) <= DEDUP_RADIUS and abs(y - seen_y) <= DEDUP_RADIUS
                for seen_x, seen_y in centers
            ):
                continue
            centers.append((x, y))
            hits.append(hit)
    ctx.log(
        f"逐窗匹配：{len(windows)} 个卡片窗口（整卡四周各放宽 {CELL_PAD} 像素）"
        f"共命中 {len(hits)} 张礼物卡"
    )
    if hits:
        return hits
    ctx.log(
        "逐窗匹配一张礼物卡都没命中，可能角标定位偏移，退回一次整块匹配（较慢）",
        level="warning",
    )
    return _whole_region_hits(ctx)


def _try_recipe_row(ctx: RunContext) -> dict[str, str] | None:
    """
    按开发者要求处理 Fusion Available 这一行：五个固定落点从左往右依次尝试。
    每点一个落点就点一次 Fuse：出现融合确认弹窗就点 Confirm，点到即认为这个落点可融合，
    直接返回 fused（开发者要求：不再复查到手弹窗、不做验收）。
    没有确认弹窗说明这个落点上没有可融合的配方，收起浮窗后点下一个固定落点。
    五个落点都没有确认弹窗时记一条带截图的 warning、写会话标记并返回 None，
    由调用方继续处理下方耗材（本次会话不再处理 Fusion Available）。
    """
    for index, point in enumerate(FUSE_ROW_POINTS, 1):
        ctx.log(
            f"尝试 Fusion Available 第{index}/{len(FUSE_ROW_POINTS)}个固定落点 {point}"
            "（不看配方是否可用，点完就试着融合）"
        )
        ctx.action("control.click", x=point[0], y=point[1])
        ctx.action("observe.wait", seconds=RECIPE_WAIT_SECONDS)
        ctx.action("observe.capture_screen")
        fuse = _point_in(_frame_items(ctx), FUSE_BUTTON_REGION, ("fuse", "合成")) or FUSE_FALLBACK
        ctx.log(f"第{index}个落点已点击，尝试融合：点击 Fuse {fuse}")
        ctx.action("control.click", x=fuse[0], y=fuse[1])
        ctx.action("observe.wait", seconds=FUSE_WAIT_SECONDS)
        ctx.action("observe.capture_screen")
        confirm = _point_in(_frame_items(ctx), CONFIRM_REGION, ("confirm", "确认"))
        if not confirm:
            ctx.log(
                f"第{index}个落点点击后没有出现融合确认弹窗，"
                "按这个落点没有可融合配方处理，改点下一个固定落点",
                level="info",
            )
            # 移开光标收起礼物详情浮窗，避免浮窗盖住后面要点的卡片（这一下只移光标，不改融合状态）
            ctx.action("control.click", x=TIP_DISMISS_POINT[0], y=TIP_DISMISS_POINT[1])
            ctx.action("observe.wait", seconds=TIP_DISMISS_WAIT_SECONDS)
            continue
        ctx.log(f"第{index}个落点出现融合确认弹窗，点击 Confirm {confirm}，交回融合循环处理后续画面")
        ctx.action("control.click", x=confirm[0], y=confirm[1])
        return {"action": "fused", "reason": f"recipe_row_{index}", "materials": "0"}
    ctx.action("observe.capture_screen")
    ctx.log(
        f"Fusion Available 一行 {len(FUSE_ROW_POINTS)} 个固定落点都点过、也各点过一次 Fuse，"
        "都没有出现融合确认弹窗：这一行当前没有可融合的配方。"
        "本次会话不再处理 Fusion Available，继续处理下方耗材",
        level="warning",
        screenshot=True,
    )
    _set_recipe_blocked(ctx)
    return None


def _fuse_and_confirm(ctx: RunContext, reason: str, materials: int) -> dict[str, str]:
    """点一次 Fuse 并确认融合：Confirm 优先、Enter 兜底，点完只把控制权交回融合循环。

    点掉确认弹窗后游戏会弹出 E.G.O Gift GET! 到手弹窗，它盖住融合页、也盖住右侧礼物列表，
    所以这里不再复查 Confirm、不再补按 Enter，也不再检查已点卡片是否还留在列表原位：
    融合成功时融合格里的材料已被消耗、列表随后会重排，直接清空本次会话的耗材位置记录，
    由融合循环的下一轮用模板 mirror/ego_gift_get 识别并确认到手弹窗。
    """
    point = _point_in(_frame_items(ctx), FUSE_BUTTON_REGION, ("fuse", "合成")) or FUSE_FALLBACK
    ctx.log(f"点击融合按钮 Fuse {point}（{reason}，本次已点 {materials} 张耗材）")
    ctx.action("control.click", x=point[0], y=point[1])
    ctx.action("observe.wait", seconds=FUSE_WAIT_SECONDS)
    ctx.action("observe.capture_screen")
    confirm = _point_in(_frame_items(ctx), CONFIRM_REGION, ("confirm", "确认"))
    if confirm:
        ctx.log(f"融合确认弹窗已出现，点击 Confirm {confirm}")
        ctx.action("control.click", x=confirm[0], y=confirm[1])
    else:
        ctx.log("没有在确认区域读到 Confirm，按一次 Enter 确认融合")
        ctx.action("control.key_press", key="enter")
    ctx.action("observe.wait", seconds=CONFIRM_WAIT_SECONDS)
    # 确认后游戏弹出 E.G.O Gift GET! 到手弹窗：融合格已被清空、右侧列表会重排，
    # 本次会话点过的位置记录不再有效，直接清空后交回融合循环处理到手弹窗。
    _write_runtime(ctx, USED_KEY, [])
    ctx.log(
        f"融合已确认（{reason}），本次会话的耗材位置记录已清空，交回融合循环确认 E.G.O Gift GET! 到手弹窗"
    )
    return {"action": "fused", "reason": reason, "materials": str(materials)}


@step
def execute(ctx: RunContext, *, consumables: str = "", mode: str = "materials") -> dict[str, str]:
    """
    按当前融合页推进一轮：
    - 关键词弹窗或 Select a Keyword 提示还在 → 零输入返回，交上层先选流派；
    - 当前帧整帧文字命中 CONNECTING／连接中／加载 等过渡关键词、又不是融合页 → 零输入返回 transition，
      交上层等待后重新观察（不把联网过渡当失败）；
    - 融合成功率（全屏 OCR 筛开发者指定区域 (420,440)~(500,490)）不在每轮开头读，改为每点入一张耗材后
      与 final_fuse_place 复查在同一帧读一次：达到 99% 就直接 Fuse＋确认，不再等 final_fuse_place 消失；
      mode="percent_exit" 只做收尾判断，改用 90% 阈值（上层滚到底、耗材选完）；
    - 有 Fusion Available 且本次会话还没判定这一行不可融合 → 按 FUSE_ROW_POINTS 五个固定落点
      从左往右逐个点击，每点一个就点一次 Fuse；出现融合确认弹窗才点 Confirm，点到就返回 fused
      （上层下一轮仍会从头五个落点重来）；
      五个落点都没有确认弹窗 → 记带截图的 warning、本次会话不再处理这一行，继续下面耗材；
    - 没有最后融合格空位（材料已点满）→ 直接 Fuse＋确认；
    - 否则把本帧右侧列表里属于「融合耗材名单」的礼物卡一次匹配出来，
      从左上到右下最多点 MAX_MATERIALS_PER_CALL 张；每点一张都在左侧复查 final_fuse_place，
      空位消失就立即 Fuse＋确认；空位还在则在同一帧读一次融合成功率，≥99% 也立即 Fuse＋确认；
    - 右侧耗材只在这一帧上匹配一次、坐标一次记全；之后的截图只用于复查左侧空位与读成功率，不重新匹配；
    - 本帧没有可点的耗材 → 零输入返回 no_consumable，由上层决定滚动右侧列表。
    consumables 是上层算出的融合耗材素材逻辑名，多个用 | 分隔。
    mode="materials"（默认）按上面的现成融合/耗材路径推进；
    mode="percent_exit" 只做收尾判断：成功率 ≥90% 就确认融合，否则零输入返回 percent_low。
    本步开头只做一次全屏 OCR，上述判据全部复用它；返回 transition 也是零输入（未点击、未等待）。
    """
    ctx.action("observe.capture_screen")
    items = _frame_items(ctx)
    if _keyword_popup_open(items):
        return {"action": "keyword_popup"}
    if not _on_fuse_page(ctx, items):
        hint = _transition_hint(items)
        if hint:
            # 通用分流：联网/加载过渡画面不是失败，零输入返回让外层等待后重新观察
            ctx.log(
                f"当前是联网/加载过渡画面（{hint}），本步不做输入，交回融合循环等待",
                level="warning",
                screenshot=True,
            )
            return {"action": "transition"}
        ctx.log("当前不在 Fuse E.G.O Gift 弹窗上，本步不做输入", level="warning", screenshot=True)
        return {"action": "not_fuse_popup"}
    if _keyword_prompt(items):
        ctx.log("融合页仍显示 Select a Keyword，本步先不做输入，交上层选择流派")
        return {"action": "keyword_required"}
    if _confirm_dialog_open(items):
        # 开发者要求「遇到就处理」：确认弹窗还开着说明上一次点击还没被处理，
        # 这时零输入返回，由融合循环等待后重新观察，避免在同一画面上重复点 Fuse。
        ctx.log("融合确认弹窗还开着，本步不做输入，等它自己消失或被处理", level="warning")
        return {"action": "transition"}

    # 开发者要求：每轮开头不再读融合成功率，改为每点入一张耗材后读一次（与 final_fuse_place 复查同一帧）。
    # percent_exit 是上层「列表滚到底、可选耗材都选完」时的收尾判断，仍按 90% 阈值单独读一次。
    if mode == "percent_exit":
        return _percent_exit(ctx, _fuse_percent(ctx, items))

    # 只有模板命中才带 x/y；中文 OCR 兜底的命中只有 centerxy，所以这里一律按 centerxy 取坐标。
    available = [hit for hit in _fusion_available_hits(ctx, items) if hit.get("centerxy")]
    if available and not _recipe_blocked(ctx):
        hit = sorted(available, key=lambda item: (item["centerxy"][1], item["centerxy"][0]))[0]
        center = hit["centerxy"]
        ctx.log(
            f"命中 Fusion Available（分数 {round(float(hit.get('score', 0.0)), 3)}，"
            f"标签中心 ({int(center[0])},{int(center[1])})），按五个固定落点尝试这一行的配方"
        )
        recipe = _try_recipe_row(ctx)
        if recipe is not None:
            return recipe
        # 五个固定落点都没有确认弹窗：warning 与跳过标记已在 _try_recipe_row 里记录，
        # 这里继续走下面的耗材路径，本次会话不再回到 Fusion Available
    elif available:
        ctx.log("本次融合会话已判定 Fusion Available 一行不可融合，跳过这一行直接处理下方耗材")

    places = (
        ctx.action(
            "observe.match_asset",
            asset=FINAL_FUSE_ASSET,
            region=LEFT_PANEL_REGION,
            threshold=FINAL_FUSE_THRESHOLD,
        )
        or []
    )
    if not places:
        ctx.log("左侧已没有 final_fuse_place 空位，说明融合格已点满，直接点击 Fuse")
        return _fuse_and_confirm(ctx, "full", 0)

    # 右侧耗材只匹配这一帧：把本帧所有命中耗材的坐标一次记下来，之后只按坐标点击，不再重新匹配。
    # 匹配方式改为逐窗匹配（复用自维护饰品用卡片角标获取饰品位置的办法，整卡四周各放宽 CELL_PAD 像素）。
    hits = _gift_hits(ctx)
    allowed = {name for name in str(consumables or "").split("|") if name}
    used = _used(ctx)
    candidates: list = []
    rejected: list[str] = []
    for hit in hits:
        name = str(hit.get("logical_name") or "")
        center = hit.get("centerxy")
        if not name or not center:
            continue
        if name not in allowed:
            rejected.append(name)
            continue
        if int(center[1]) < LIST_TOP:
            continue
        if _is_used(used, center):
            continue
        candidates.append((int(center[1]), int(center[0]), name, center, float(hit.get("score", 0.0))))
    if rejected:
        # 识别到了但不点：这些是名单外的礼物（商店购买流派里未设为「优先消耗」的、或「优先获取」的），
        # 属于每帧都会出现的正常跳过，按 debug 记录（开发者要求），便于区分「没识别到」和「被名单过滤掉」
        ctx.log(
            "本帧已识别但不在融合耗材名单、因此不点的礼物："
            + ", ".join(sorted(set(rejected)))
            + "（名单已按商店购买流派与「优先获取」排除，并加回「优先消耗」的饰品）",
            level="debug",
        )
    if not candidates:
        ctx.log(
            f"本帧右侧列表没有匹配到融合耗材（整组命中 {len(hits)} 张礼物卡，"
            f"耗材名单 {len(allowed)} 条），交上层滚动列表",
            screenshot=True,
        )
        return {"action": "no_consumable"}

    candidates.sort()
    ctx.log(
        f"本帧一次匹配到 {len(candidates)} 张融合耗材卡（坐标已全部记下），按从上到下、从左到右最多点 "
        f"{MAX_MATERIALS_PER_CALL} 张；每点一张都复查左侧 final_fuse_place 并读一次融合成功率，"
        "不再重新匹配右侧列表："
        + "; ".join(
            f"{name}@({int(center[0])},{int(center[1])})" for _, _, name, center, _ in candidates
        )
    )
    clicked = 0
    for _, _, name, center, _score in candidates[:MAX_MATERIALS_PER_CALL]:
        # 点击前先记录位置：购买/融合材料不可安全重放，重入时不再点同一张卡
        _mark_used(ctx, name, center)
        ctx.action("control.click", x=int(center[0]), y=int(center[1]))
        clicked += 1
        ctx.action("observe.wait", seconds=CLICK_WAIT_SECONDS)
        # 点完立刻把光标移到标题栏空点收起详情浮窗：浮窗会盖住网格右半边，
        # 不收起来的话后面按已记录坐标点卡会点在浮窗上（这一下只移光标，不改融合状态）
        ctx.action("control.click", x=TIP_DISMISS_POINT[0], y=TIP_DISMISS_POINT[1])
        ctx.action("observe.wait", seconds=TIP_DISMISS_WAIT_SECONDS)
        # 这张截图只用于判断左侧融合格是否已塞满、并读同一帧的融合成功率，不重新匹配右侧耗材
        ctx.action("observe.capture_screen")
        places = (
            ctx.action(
                "observe.match_asset",
                asset=FINAL_FUSE_ASSET,
                region=LEFT_PANEL_REGION,
                threshold=FINAL_FUSE_THRESHOLD,
            )
            or []
        )
        if not places:
            ctx.log(f"点入第 {clicked} 张耗材后 final_fuse_place 消失，融合格已满")
            return _fuse_and_confirm(ctx, "filled", clicked)
        # 开发者要求：每点入一张耗材读一次融合成功率（与上面的 final_fuse_place 复查同一帧）。
        percent = _fuse_percent(ctx, _frame_items(ctx))
        if percent is not None and percent >= PERCENT_FUSE_DIRECT:
            return _percent_fuse(ctx, "percent_99", percent)
        ctx.log(
            f"点入第 {clicked} 张耗材（{name}），final_fuse_place 仍在、融合成功率未达 "
            f"{PERCENT_FUSE_DIRECT:g}%，继续点下一张"
        )
    return {"action": "materials_added", "count": str(clicked)}
