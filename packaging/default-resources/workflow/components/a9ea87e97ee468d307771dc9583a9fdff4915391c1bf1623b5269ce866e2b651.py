"""镜牢主题包子流程：先等页面动画，做法自维护收录，再按选择偏好的优先级下拉选择主题包。

开发者要求的流程：
1. 进入主题包页面不再额外等 1 秒（开发者要求去掉这次进入等待），每次正式做整组匹配前
   统一等 4 秒，等待结束后截一张 info 级别的稳定截图，然后才开始识别；刷新后同样由这 4 秒兜住
   新主题包淡入与网络加载，不依赖外层通用等待是否命中，保证至少等满 4 秒。
   这 4 秒之后、整组匹配之前再补一次通用检测（step.detect_normal_transition）：
   加载中先等 step.wait_normal_transition 再回到顶部重新等满 4 秒，
   Server Error 则抛 server_error_popup 交恢复规则，不拿过渡帧做整组匹配。
   难度核对也排在这张稳定帧之后、收录与选择之前：923 日志里进入页面约 0.5 秒就核对难度，
   顶栏还在淡入（Refresh 按钮尚未画出、还留着上一页的数值），///NORMAL 与 ///HARD 两个模板
   都是 0 命中；同一份 ///HARD 模板在稳定帧上能到 0.97，所以不在过渡帧上核对难度。
   每轮的稳定截图都带 info 日志（含刷新后的第 2、3… 轮），
   便于按轮对照刷新前后的实际卡片名单；
2. 先用 mirror/theme_pack_detail（每张卡片右上角的放大镜）找出这一页的卡片，
   再按详情图标把页面划分成「每张卡片一个搜索窗口」——以详情图标下方 150x240 的封面矩形为基准，
   四周各放宽 PACK_WINDOW_PAD 像素（比主题包模板大一圈、留点冗余），用
   observe.match_asset_group_in_regions 在同一帧里逐窗做 mirror/theme_pack 整组匹配
   （开发者要求：复用自维护饰品按标志划分小区域来加速的那套做法；整组匹配仍显式传
   PACK_THRESHOLD＝0.95，开发者要求从 Action 默认的 0.9 收紧）认出已收录的主题包；
   窗口夹到客户区后放不下封面模板时退回一次整屏整组匹配（较慢，与改动前一致）；
   命中中心落在这张卡片的相对窗口内就算同一张卡片（模板就是从详情图标下方裁出来的，
   两者在同一张卡片上的相对位置固定）；
3. 认不出来的卡片就是还没收录的主题包：在开始这次观察的同一帧里，把每张未收录卡片的详情图标
   下方 150x240 封面全部预剪切好（observe.stage_asset_crop），再逐张调
   step.mirror_theme_pack_collect 点详情、读弹窗顶部标题、用预剪好的裁剪存成
   mirror/theme_pack/<名字>（与商店饰品自维护同一套做法：先剪素材，再一个个收录名字；
   本地化标题按原样保留，中文界面下就是中文目录名，只有空／过长／撞保留名才退回哈希）；
   新收录的主题包一律按「默认选择」等级的偏好处理（页面按素材目录派生列表，偏好缺失即默认）；
   收录完不再重新截图观察：特殊交互会让主题包边缘高光常驻，重新匹配达不到 0.95 的阈值，
   所以直接用本帧已经识别到的卡片信息继续分类与选择；
4. 页面总览开启「优先探索未探索卡包」时，先在 y 170~200 的标记行按默认阈值匹配
   mirror/theme_pack_new_tag（卡片左上角的红色小标记，只在本页使用）：命中的卡片就是还没探索过的
   主题包，按优先选择处理并排在已探索的「优先选择」之前；未开启时忽略标记，行为不变。
   只要出现「优先选择」就点它并向下拉完成选择；
   没有「优先选择」时继续刷新：每轮点一次右上角 Refresh 后不再单独等待，直接回到循环顶部，
   由整组匹配前统一的 4 秒覆盖新主题包淡入与网络加载（616 日志：刷新后只等 1 秒就截图，
   那一帧只画出左边一张卡，按这份残缺名单把 avoid 的 the_wedge_in_the_wake_of_dawnbreak
   下拉了，而画全的稳定帧里其实有 prefer 的 Addicting Lust），
   判断 Refresh 是否还可用之前先补一张干净截图（收录步骤留下的当前帧还压着详情弹窗的暗幕，
   灰按钮被压暗后达不到默认阈值，会把「已经不能刷新」误判成「还能刷新」），
   直到模板 mirror/theme_pack_no_refresh 命中（Refresh 已经不可用）才停止刷新，
   然后按 默认选择 → 尽量不选 的顺序挑一个下拉；整页一个主题包都认不出来时退回旧做法
   （直接下拉最左边卡片），保证镜牢还能继续推进，只是这一次不按偏好选；
5. 下拉后固定等待并重新截图：按开发者要求不再检查是否还停在主题包页，
   命中火车头时记 path，否则一律返回 completed；真正进了哪一页由 task.mirror 的整屏情景分派重新判定，
   本层不猜测。
"""
import re

from lalc import ocr_condition_args, ExecutionFailure, RunContext, sub_workflow

TRAIN_HEAD_ASSET = "mirror/train_head"
# 主题包选择页标题 SELECT FLOOR n THEME PACK（1280x720）
HEADER_REGION = {"x": 470, "y": 92, "width": 340, "height": 56}
# 中文界面标题是「选择3层主题卡包」（Run 726 现场文字中心 (640,118)），_norm 会去掉中文，
# 所以主题包页判据另用一份保留原文的区域文本
HEADER_KEYWORD_ZH = "主题卡包"
# 每张卡片右上角的放大镜（详情）图标；按开发者要求整屏匹配，不再限定卡片带区域
DETAIL_ASSET = "mirror/theme_pack_detail"
# 已收录主题包的模板组：模板都放在 mirror/theme_pack/<名字>，整组匹配显式传 PACK_THRESHOLD。
# 开发者要求把这一组自维护识别的阈值从 Action 默认的 0.9 收紧到 0.95；
# 其它匹配（详情图标、未探索标记、灰色 Refresh 等）仍用各自的阈值。
PACK_GROUP = "mirror/theme_pack"
PACK_THRESHOLD = 0.95
# 主题包封面模板尺寸（开发者要求：详情图标下方 150x240）；预剪切的裁剪几何只在子流程这一处定义
CROP_WIDTH = 150
CROP_HEIGHT = 240
# Refresh 已经不可用的按钮状态模板（灰色 Refresh 按钮，143x28），只在右上角按钮带里匹配
NO_REFRESH_ASSET = "mirror/theme_pack_no_refresh"
NO_REFRESH_REGION = {"x": 960, "y": 10, "width": 240, "height": 80}
# 固定等待（开发者要求：进入主题包页不再额外等 1 秒，每次正式做整组匹配前统一等 4 秒；
# 刷新后不做单独等待，同样由这 4 秒覆盖新主题包淡入与网络加载，
# 不管外层通用等待有没有命中，本子流程都保证至少等满 4 秒再截图识别）
MATCH_SETTLE_SECONDS = 4.0
# 下拉之后的固定等待：选择行为会开始加载下一层
PULL_SETTLE_SECONDS = 1.5
# 已收录模板命中中心相对详情图标中心的窗口（模板裁自图标下方右对齐，实测 dx≈-56、dy≈+130）：
# 命中中心落在这个窗口里就算同一张卡片
CARD_DX_MIN = -170
CARD_DX_MAX = 60
CARD_DY_MIN = -40
CARD_DY_MAX = 420
# 整组匹配改为「按详情图标划分的逐张卡片小窗口」（开发者要求：复用自维护饰品按标志划分小区域来加速的
# 做法，窗口只比主题包模板大一圈、留点冗余）：每张卡片以详情图标下方 150x240 的封面矩形为基准
# （与 _crop_region 完全同一套几何，模板就是从这里裁出来的），四周各放宽 PACK_WINDOW_PAD 像素
# 作为搜索窗口，交给 observe.match_asset_group_in_regions 在同一帧里分别匹配（模板只读、解码一次）。
# 整屏可匹配位置约 1131x481≈54 万处；单张卡片的窗口只有 (150+24)x(240+24)，可匹配位置约 25x25≈625 处，
# 三张卡合计不到整屏的千分之一，整组匹配因此大幅加速。
PACK_WINDOW_PAD = 12
# 多窗口结果合并时，命中中心相距不超过这么多像素视为同一处（窗口之间不重叠，正常不会重复）
PACK_DEDUP_RADIUS = 3
# 选择偏好与镜牢设置页「主题包」一致：settings.mirror.settings.theme_packs.preferences
MIRROR_PAGE_ID = "mirror.settings"
THEME_PACKS_KEY = "theme_packs"
PREFERENCES_KEY = "preferences"
PREFERENCE_PREFER = "prefer"
PREFERENCE_DEFAULT = "default"
PREFERENCE_AVOID = "avoid"
PREFERENCE_VALUES = (PREFERENCE_PREFER, PREFERENCE_DEFAULT, PREFERENCE_AVOID)
# 难度选择与镜牢设置页（总览顶部）同一份配置：settings.mirror.settings.difficulty，取值 normal／hard。
# 主题包选择页右上角的难度标签就是当前游戏难度（///NORMAL 或 ///HARD），
# 与这里不一致时先点一次难度胶囊的箭头切换，再按本页流程收录与选择主题包。
DIFFICULTY_KEY = "difficulty"
DIFFICULTY_NORMAL = "normal"
DIFFICULTY_HARD = "hard"
# 有界预算：一页通常三张卡片，收录 + 刷新 + 选择各留余量；
# 刷新不再限一次：没有「优先选择」就继续刷新，直到 mirror/theme_pack_no_refresh 命中，
# MAX_REFRESH 只是模板漏识别时防止无限刷新的兜底上限
MAX_ROUNDS = 18
MAX_COLLECT = 9
MAX_REFRESH = 6
# 未探索主题包标记：卡片左上角的红色小标记。开发者要求只在本页使用，并且只匹配
# y 170~200 这一行区域、用默认阈值（0.9）命中就算这张卡片还没探索过。
NEW_TAG_ASSET = "mirror/theme_pack_new_tag"
NEW_TAG_REGION = {"x": 0, "y": 170, "width": 1280, "height": 30}
# 标记与所属卡片的归属兜底宽度：只有一张卡片、或标记不落在任何卡片范围时使用
NEW_TAG_MAX_DX = 320
# 页面总览上的「优先探索未探索卡包」开关；与勋章页同一份配置
UNEXPLORED_KEY = "theme_pack_prefer_unexplored"
# 同一个详情图标中心在这个像素容差内算同一张卡片（两套模板与动画前后会差几个像素）
HANDLED_TOLERANCE = 14


from lalc import normalize_match_text



def _frame_ocr(ctx: RunContext, frame: dict, region: dict | None = None) -> dict:
    """仅在本次调用的同一截图内共享整屏结果。区域使用客户区像素坐标。"""
    if "items" not in frame:
        frame.update(ctx.action("observe.ocr") or {"items": []})
    if region is None:
        return frame
    x, y = region["x"], region["y"]
    return {"items": [item for item in frame["items"]
                      if x <= item["centerxy"][0] < x + region["width"]
                      and y <= item["centerxy"][1] < y + region["height"]]}


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，避免 OCR 断行或断字影响文字匹配。"""
    return normalize_match_text(text)


def _region_text(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> str:
    """对当前帧指定区域做一次局部 OCR，返回规范化小写文本；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    items = result.get("items") or []
    return _norm(" ".join(str(item.get("text", "")) for item in items if item.get("text")))


def _screen_items(ctx: RunContext, frame_ocr: dict) -> list[dict]:
    """对当前帧整屏 OCR 一次，返回全部条目；标题区判据从这份结果里过滤。"""
    result = _frame_ocr(ctx, frame_ocr) or {}
    return list(result.get("items") or [])


def _in_region(item: dict, region: dict[str, int]) -> bool:
    """该 OCR 条目的中心是否落在给定区域。"""
    center = item.get("centerxy") or (0, 0)
    x, y = int(center[0]), int(center[1])
    return (
        int(region["x"]) <= x <= int(region["x"]) + int(region["width"])
        and int(region["y"]) <= y <= int(region["y"]) + int(region["height"])
    )


def _items(
    ctx: RunContext, frame_ocr: dict,
    ocr_texts: list[str] | None,
    ocr_centers: list[list[int]] | None,
) -> list[dict]:
    """把调用方同一帧的 OCR 文字／中心点还原成条目；没传就自己读一次当前帧（不刷新截图）。"""
    if ocr_texts is None or ocr_centers is None or len(ocr_texts) != len(ocr_centers):
        return _screen_items(ctx, frame_ocr)
    return [
        {"text": text, "centerxy": point}
        for text, point in zip(ocr_texts, ocr_centers) if len(point) == 2
    ]


def _theme_page_items(items: list[dict]) -> bool:
    """从一份 OCR 条目里判定主题包选择页：标题区同时含 SELECT FLOOR 与 THEME PACK，或中文「主题卡包」。"""
    texts = [
        str(item.get("text", ""))
        for item in items
        if item.get("text") and _in_region(item, HEADER_REGION)
    ]
    raw = " ".join(texts)
    header = _norm(raw)
    if "selectfloor" in header and "themepack" in header:
        return True
    return HEADER_KEYWORD_ZH in raw


def _theme_page(ctx: RunContext, frame_ocr: dict) -> bool:
    """主题包选择页特征（整屏 OCR 后按标题区过滤，与 condition 共用同一份判定）。"""
    return _theme_page_items(_screen_items(ctx, frame_ocr))


def condition(
    ctx: RunContext,
    *,
    ocr_texts: list[str] | None = None,
    ocr_centers: list[list[int]] | None = None,
) -> bool:
    """主题包选择页观察函数：标题区读到 SELECT FLOOR + THEME PACK 或中文「主题卡包」时为真。

    与 execute 的 _theme_page 共用同一份标题判据（区域与中英文关键词只在本文件维护），
    只识别不点击；调用方本帧已有整屏 OCR 时传 ocr_texts／ocr_centers 复用，不重复识别。
    """
    frame_ocr = {}
    return _theme_page_items(_items(ctx, frame_ocr, ocr_texts, ocr_centers))


def _details(ctx: RunContext) -> list:
    """整屏匹配详情图标（放大镜）命中，按中心 x 从左到右排序。"""
    hits = ctx.action("observe.match_asset", asset=DETAIL_ASSET) or []
    return sorted(hits, key=lambda hit: int((hit.get("centerxy") or (0, 0))[0]))


def _known(ctx: RunContext, details: list, size: dict[str, int]) -> list:
    """
    对当前帧做一次 mirror/theme_pack 整组匹配（阈值 PACK_THRESHOLD＝0.95），方式是逐张卡片的小窗口匹配：
    先用详情图标把页面划分成每张卡片一个窗口（封面四周各放宽 PACK_WINDOW_PAD 像素），
    再用 observe.match_asset_group_in_regions 在同一帧里逐窗匹配（模板只读、解码一次），
    多窗口结果按命中中心去重后合并。窗口夹到客户区后放不下封面模板时，退回一次整屏整组匹配
    （较慢，行为与改动前一致），保证不会因为几何假设漏检。
    逐窗一张都没命中属于正常结果：这一页没有已收录的主题包，全部卡片都要收录，因此不再补整屏匹配。
    """
    windows = _pack_windows(ctx, details, size)
    if not windows:
        ctx.log(
            "主题包页没能按详情图标划出卡片窗口，退回一次整屏整组匹配（较慢）",
            level="warning",
            screenshot=True,
        )
        return (
            ctx.action(
                "observe.match_asset_group", group=PACK_GROUP, threshold=PACK_THRESHOLD
            )
            or []
        )
    groups = (
        ctx.action(
            "observe.match_asset_group_in_regions",
            group=PACK_GROUP,
            regions=windows,
            threshold=PACK_THRESHOLD,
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
                abs(x - seen_x) <= PACK_DEDUP_RADIUS and abs(y - seen_y) <= PACK_DEDUP_RADIUS
                for seen_x, seen_y in centers
            ):
                continue
            centers.append((x, y))
            hits.append(hit)
    ctx.log(
        f"逐窗匹配：{len(windows)} 张卡片窗口（封面四周各放宽 {PACK_WINDOW_PAD} 像素，"
        f"阈值 {PACK_THRESHOLD}）共命中 {len(hits)} 个已收录主题包"
    )
    if not hits:
        ctx.log(
            "逐窗匹配没有命中任何已收录主题包：按这一页确实没有已收录主题包处理，"
            "这些卡片全部进入收录"
        )
    return hits


def _pack_windows(ctx: RunContext, details: list, size: dict[str, int]) -> list:
    """
    按详情图标把这一页划分成「每张卡片一个搜索窗口」：以详情图标下方 150x240 的封面矩形
    （与 _crop_region 同一套几何，模板就是从这里裁出来的）为基准，四周各放宽 PACK_WINDOW_PAD 像素，
    再夹在客户区内（窗口必须完整落在客户区，也不能小于封面模板）。
    夹完小于 CROP_WIDTH x CROP_HEIGHT 的卡片不参与窗口匹配（整张封面已不在画面内）。
    返回按详情图标从左到右排列的窗口列表。
    """
    width = int(size.get("width") or 0)
    height = int(size.get("height") or 0)
    windows: list = []
    for detail in details:
        region = _crop_region(detail)
        x0 = max(region["x"] - PACK_WINDOW_PAD, 0)
        y0 = max(region["y"] - PACK_WINDOW_PAD, 0)
        x1 = min(region["x"] + CROP_WIDTH + PACK_WINDOW_PAD, width)
        y1 = min(region["y"] + CROP_HEIGHT + PACK_WINDOW_PAD, height)
        if x1 - x0 < CROP_WIDTH or y1 - y0 < CROP_HEIGHT:
            ctx.log(
                f"详情图标中心 {tuple(detail.get('centerxy') or ())} 的卡片窗口夹到客户区后"
                f"小于封面模板 {CROP_WIDTH}x{CROP_HEIGHT}，这张卡片不参与窗口匹配",
                level="warning",
            )
            continue
        windows.append({"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0})
    return windows


def _crop_region(detail: dict) -> dict[str, int]:
    """详情图标下方 150x240 的封面矩形：右边缘对齐图标右边缘，顶边紧贴图标底边。"""
    left = int(detail.get("x") or 0) + int(detail.get("width") or 0) - CROP_WIDTH
    top = int(detail.get("y") or 0) + int(detail.get("height") or 0)
    return {"x": left, "y": top, "width": CROP_WIDTH, "height": CROP_HEIGHT}


def _is_handled(detail: dict, handled: list) -> bool:
    """这张卡片的详情图标中心是否已经点过（容差内算同一张，避免图标漂几像素就重复点）。"""
    center = detail.get("centerxy") or (0, 0)
    x, y = int(center[0]), int(center[1])
    return any(
        abs(x - px) <= HANDLED_TOLERANCE and abs(y - py) <= HANDLED_TOLERANCE
        for px, py in handled
    )


def _remember(detail: dict, handled: list) -> None:
    """记下已经点过的卡片中心，供下一轮跳过。"""
    center = detail.get("centerxy") or (0, 0)
    handled.append((int(center[0]), int(center[1])))


def _matches_card(hit: dict, detail: dict) -> bool:
    """已收录模板的命中中心是否落在这张卡片上（相对详情图标的固定窗口）。"""
    detail_center = detail.get("centerxy") or (0, 0)
    hit_center = hit.get("centerxy") or (0, 0)
    dx = int(hit_center[0]) - int(detail_center[0])
    dy = int(hit_center[1]) - int(detail_center[1])
    return CARD_DX_MIN <= dx <= CARD_DX_MAX and CARD_DY_MIN <= dy <= CARD_DY_MAX


def _preferences(ctx: RunContext) -> dict:
    """页面配置里的主题包偏好：键是素材逻辑名 mirror/theme_pack/<名字>，值 prefer／default／avoid。"""
    settings = ctx.run_state.settings
    page = settings.get(MIRROR_PAGE_ID) if isinstance(settings, dict) else None
    packs = page.get(THEME_PACKS_KEY) if isinstance(page, dict) else None
    raw = packs.get(PREFERENCES_KEY) if isinstance(packs, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {
        str(name): str(value) for name, value in raw.items()
        if str(value) in PREFERENCE_VALUES
    }


def _preference(prefs: dict, asset: str) -> str:
    """
    素材对应的偏好：先按完整逻辑名精确匹配，再按目录名归一化后匹配
    （页面配置里的键可能用中文标题、或另一种标点／下划线写法）；
    同一个目录名对应多个不同取值时不猜，按默认选择处理。
    """
    if asset in prefs:
        return prefs[asset]
    leaf = _norm(str(asset).rsplit("/", 1)[-1])
    if not leaf:
        return PREFERENCE_DEFAULT
    values = {
        value for key, value in prefs.items()
        if _norm(str(key).rsplit("/", 1)[-1]) == leaf
    }
    return values.pop() if len(values) == 1 else PREFERENCE_DEFAULT


def _prefer_unexplored(ctx: RunContext) -> bool:
    """页面总览的「优先探索未探索卡包」开关；只接受布尔值，缺失或非法值按关闭处理。"""
    settings = ctx.run_state.settings
    page = settings.get(MIRROR_PAGE_ID) if isinstance(settings, dict) else None
    raw = page.get(UNEXPLORED_KEY) if isinstance(page, dict) else None
    return raw if isinstance(raw, bool) else False


def _card_span(detail: dict, spacing: int) -> tuple[int, int]:
    """按相邻卡片详情图标的间距推断这张卡片的横向范围：标记在卡片左上角，用它归属卡片。"""
    center = detail.get("centerxy") or (0, 0)
    width = int(detail.get("width") or 0)
    right = int(center[0]) + max(20, width // 2 + 4)
    return right - spacing, right


def _unexplored(ctx: RunContext, details: list) -> set:
    """
    在卡片左上角的标记行（y 170~200）按默认阈值匹配未探索标记，
    返回被标记卡片在 details 里的下标集合。
    标记按「卡片横向范围」归属：相邻详情图标中心间距当作卡片宽度，每张卡片范围从右边缘往左推一个宽度；
    不落在任何卡片范围时退回最近图标，距离超过一个卡片宽度则当作误识别忽略。
    """
    tags = ctx.action("observe.match_asset", asset=NEW_TAG_ASSET, region=NEW_TAG_REGION) or []
    centers = [int((detail.get("centerxy") or (0, 0))[0]) for detail in details]
    gaps = [b - a for a, b in zip(centers, centers[1:]) if b > a]
    spacing = min(gaps) if gaps else NEW_TAG_MAX_DX
    marked = set()
    missed = 0
    for tag in tags:
        x = int((tag.get("centerxy") or (0, 0))[0])
        owner = None
        for index, detail in enumerate(details):
            left, right = _card_span(detail, spacing)
            if left <= x <= right:
                owner = index
                break
        if owner is None:
            distances = [abs(center - x) for center in centers]
            nearest = min(range(len(centers)), key=lambda index: distances[index])
            if distances[nearest] > spacing:
                missed += 1
                continue
            owner = nearest
        marked.add(owner)
    if missed:
        ctx.log(
            f"有 {missed} 个未探索标记离所有卡片都超过 {spacing}px，按误识别忽略",
            level="warning",
        )
    return marked


def _difficulty(ctx: RunContext) -> str:
    """页面总览顶部选择的镜牢难度；缺失或非法值按普通处理（与页面默认值一致）。"""
    settings = ctx.run_state.settings
    page = settings.get(MIRROR_PAGE_ID) if isinstance(settings, dict) else None
    raw = page.get(DIFFICULTY_KEY) if isinstance(page, dict) else None
    return DIFFICULTY_HARD if str(raw).strip().lower() == DIFFICULTY_HARD else DIFFICULTY_NORMAL


def _ensure_difficulty(ctx: RunContext) -> dict[str, str]:
    """
    确认主题包页右上角的难度与页面选择一致：本流程只调用一次难度 Step，不重试；
    箭头由 step.mirror_theme_difficulty 每场最多点一次，不符合时只记 warning，不补点。
    调用点在第一轮 4 秒稳定帧之后：进入页面瞬间顶栏还在淡入，难度标签匹配不到。
    """
    wanted = _difficulty(ctx)
    result = ctx.call("step.mirror_theme_difficulty") or {}
    status = str(result.get("status") or "")
    if status == "switched":
        ctx.log(
            f"已按设置页把镜牢难度切换为 {wanted}（点了一次难度胶囊箭头并复验通过）；"
            "切换会重新加载本层可选主题包，仍由循环顶部统一的稳定等待兜住"
        )
    elif status == "already":
        ctx.log(f"镜牢难度已与设置页一致（{wanted}），不点难度箭头")
    elif status == "not_page":
        ctx.log("已出现火车头，不在主题包选择页，不核对难度")
    else:
        ctx.log(
            f"难度没有确认到设置页选择的 {wanted}（{status}），本次按当前画面继续选择主题包；"
            "按开发者要求不再重试、不再点难度箭头",
            level="warning",
            screenshot=True,
        )
    return result


def _cards(ctx: RunContext, details: list, known: list, prefs: dict, marked: set) -> list:
    """
    把这一页的卡片配成 [{index, detail, asset, preference, center, unexplored}]：
    asset 为空串表示还没收录；center 是已收录模板的命中中心（用来算下拉起点）；
    unexplored 表示这张卡片在标记行里匹配到未探索标记。
    """
    cards = []
    for index, detail in enumerate(details, start=1):
        match = None
        for hit in known:
            if not _matches_card(hit, detail):
                continue
            if match is None or float(hit.get("score") or 0.0) > float(match.get("score") or 0.0):
                match = hit
        if match is None:
            cards.append(
                {"index": index, "detail": detail, "asset": "", "preference": "", "center": None,
                 "unexplored": (index - 1) in marked}
            )
            continue
        asset = str(match.get("logical_name") or "")
        cards.append(
            {
                "index": index,
                "detail": detail,
                "asset": asset,
                "preference": _preference(prefs, asset),
                "center": match.get("centerxy"),
                "unexplored": (index - 1) in marked,
            }
        )
    return cards


def _pull(ctx: RunContext, card: dict, reason: str) -> dict[str, str | bool]:
    """
    下拉一张卡片完成选择：起点优先用已收录模板的命中中心（裁出来的封面中心，必然落在卡片主体上），
    没认出来的卡片退回「详情图标左下方」的标称卡片中心。下拉后固定等 1.5 秒再截图：
    按开发者要求不再检查是否还停在主题包页——命中火车头时返回 page=path，
    其余情况一律按已完成返回（page=unknown），落点由 task.mirror 的整屏情景分派重新判定。
    """
    center = card.get("center")
    if not center:
        detail_center = card["detail"].get("centerxy") or (0, 0)
        center = (int(detail_center[0]) - 40, int(detail_center[1]) + 130)
    ctx.log(
        f"下拉主题包完成选择（{reason}）：{card.get('asset') or '未收录卡片'}，"
        f"偏好 {card.get('preference') or PREFERENCE_DEFAULT}，卡片主体起点 "
        f"({int(center[0])}, {int(center[1])})"
    )
    ctx.call(
        "step.mirror_theme_pack_select",
        pack_x=int(center[0]),
        pack_y=int(center[1]),
    )
    ctx.action("observe.wait", seconds=PULL_SETTLE_SECONDS)
    ctx.action("observe.capture_screen")
    if ctx.action("observe.match_asset", asset=TRAIN_HEAD_ASSET):
        return {"completed": True, "reason": f"pulled_{reason}", "page": "path"}
    # 按开发者要求：下拉后不再检查是否还停在主题包页，直接按已完成返回，落点交给上层分派
    return {"completed": True, "reason": f"pulled_{reason}", "page": "unknown"}


@sub_workflow
def execute(ctx: RunContext) -> dict[str, str | bool]:
    """
    按开发者要求的顺序推进：进入不再额外等 1 秒 → 整组匹配前统一等 4 秒 → 收录未入库主题包 →
    有优先选择就选它 → 否则点一次 Refresh，刷新后不再单独等待，回到循环顶部再等那 4 秒
    → 按 优先 → 默认 → 尽量不选 选一个下拉。
    每次只做一次动作，动作后回到循环顶部重新截图观察；预算耗尽抛 workflow_rounds_exhausted。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if ctx.action("observe.match_asset", asset=TRAIN_HEAD_ASSET):
        ctx.log("已在镜牢寻路页面，无需再选择主题包")
        return {"completed": True, "reason": "already_path", "page": "path"}
    if not _theme_page(ctx, frame_ocr):
        ctx.log("当前不是镜牢主题包选择页，不执行主题包选择", level="warning", screenshot=True)
        return {"completed": False, "reason": "not_theme_page", "page": "unknown"}
    ctx.log(
        "进入镜牢主题包页：按开发者要求不再额外等 1 秒，"
        f"直接由每次整组匹配前统一的 {MATCH_SETTLE_SECONDS} 秒兜住页面淡入与网络加载；"
        "刷新后同样不单独等待"
    )
    prefs = _preferences(ctx)
    # 未探索优先只在页面总览开启时生效；关闭时完全不看标记，选择顺序与原来一致
    prefer_unexplored = _prefer_unexplored(ctx)
    ctx.log(
        f"页面已开启「优先探索未探索卡包」：在 y {NEW_TAG_REGION['y']}~"
        f"{NEW_TAG_REGION['y'] + NEW_TAG_REGION['height']} 按默认阈值匹配 {NEW_TAG_ASSET}，"
        "命中的卡片按优先选择处理"
        if prefer_unexplored else
        "页面未开启「优先探索未探索卡包」：不检查未探索标记，按主题包偏好选择"
    )
    # 本次调用已经点过详情的卡片中心：无论收录成功与否都不再重复点，避免同一张卡片反复收录
    handled: list = []
    collected = 0
    refreshes = 0

    for round_index in range(1, MAX_ROUNDS + 1):
        # 开发者要求：正式做整组匹配前统一等 MATCH_SETTLE_SECONDS（4 秒）再截图。
        # 第一次进入也不再额外等 1 秒（开发者要求去掉这次进入等待）；刷新后不做单独等待，
        # 这一等同样覆盖新主题包淡入与网络加载，不依赖外层通用等待是否命中
        # （616 日志就是刷新后只等 1 秒就截图，把只画出一张卡的过渡帧当成了整页名单）
        ctx.action("observe.wait", seconds=MATCH_SETTLE_SECONDS)
        frame_ocr.clear()
        meta = ctx.action("observe.capture_screen")
        # 开发者要求：每一轮稳定后的截图都打 info 日志，刷新后的第 2、3… 轮也要有，
        # 不能只有第一轮有截图（否则刷新后的实际卡片名单无法按轮对照）
        if round_index == 1:
            ctx.log(
                f"整组匹配前统一等 {MATCH_SETTLE_SECONDS} 秒结束（进入时不再额外等待），"
                "附稳定后的截图",
                level="info",
                screenshot=True,
            )
        else:
            ctx.log(
                f"第{round_index}轮：整组匹配前统一等 {MATCH_SETTLE_SECONDS} 秒结束"
                "（刷新后不单独等待），附稳定后的截图",
                level="info",
                screenshot=True,
            )
        # 整组匹配前先确认画面不在加载／联网过渡中：4 秒稳定等待保持不变，
        # 这里只补一次通用检测——Server Error 直接抛 server_error_popup 交恢复规则，
        # 加载中则先等待，再回到循环顶部重新等满 4 秒，不拿过渡帧做整组匹配或判定已离开本页。
        if ctx.condition("step.wait_normal_transition", width=meta["width"], height=meta["height"], **ocr_condition_args(_frame_ocr(ctx, frame_ocr))):
            ctx.log(
                f"第{round_index}轮：整组匹配前检测到加载／联网过渡，先通用等待，"
                f"再回到顶部重新等满 {MATCH_SETTLE_SECONDS} 秒后识别"
            )
            ctx.call("step.wait_normal_transition")
            continue
        if ctx.action("observe.match_asset", asset=TRAIN_HEAD_ASSET):
            ctx.log(f"第{round_index}轮：画面里已有火车头，说明主题包已选好、进入寻路页")
            return {"completed": True, "reason": "path_visible", "page": "path"}
        if not _theme_page(ctx, frame_ocr):
            ctx.log(f"第{round_index}轮：已不在主题包页（多半正在加载下一层），交回上层重新观察")
            return {"completed": True, "reason": "left_theme_page", "page": "left"}
        # 难度核对排在收录与选择之前：设置页选择 Normal／Hard，画面右上角的 ///NORMAL／///HARD
        # 与之不一致时点一次难度胶囊箭头切换（本场只点这一次），后面的整组匹配才是切换后的名单。
        # 只在第一轮、且在 4 秒稳定帧之后核对：923 日志里进入页面约 0.5 秒就核对，顶栏还在淡入
        # （Refresh 按钮尚未画出、还留着上一页的数值），两个难度模板都是 0 命中。
        if round_index == 1:
            difficulty = _ensure_difficulty(ctx)
            if str(difficulty.get("status") or "") == "switched":
                ctx.log(
                    "难度箭头已点下：切换会重新加载本层可选主题包，回到循环顶部重新等满 "
                    f"{MATCH_SETTLE_SECONDS} 秒再识别卡片"
                )
                continue
        details = _details(ctx)
        if not details:
            ctx.log(
                "主题包页里一张卡片的详情图标都没匹配到（可能停在详情弹窗上或页面还在切换），"
                "无法继续收录与选择，交回上层重新观察",
                level="warning",
                screenshot=True,
            )
            return {"completed": False, "reason": "detail_missing", "page": "themepack"}
        marked = _unexplored(ctx, details) if prefer_unexplored else set()
        if prefer_unexplored:
            ctx.log(
                f"第{round_index}轮：本页 {len(details)} 张卡片里有 {len(marked)} 张带未探索标记"
            )
        cards = _cards(ctx, details, _known(ctx, details, meta), prefs, marked)
        ctx.log(
            f"第{round_index}轮：{len(details)} 张卡片里按阈值 {PACK_THRESHOLD} 认出 "
            f"{sum(1 for card in cards if card['asset'])} 张已收录主题包，"
            f"其余 {sum(1 for card in cards if not card['asset'])} 张按未收录处理",
            level="debug",
        )
        unknown = [
            card for card in cards
            if not card["asset"] and not _is_handled(card["detail"], handled)
        ]
        remaining = MAX_COLLECT - collected
        if unknown and remaining > 0:
            # 开发者要求：先基于这一帧把没收录的封面全部预剪切好，再逐张点详情看名字收录
            unknown = unknown[:remaining]
            staged = []
            for card in unknown:
                region = _crop_region(card["detail"])
                crop_id = ctx.action("observe.stage_asset_crop", region=region)
                detail_center = card["detail"].get("centerxy") or (0, 0)
                _remember(card["detail"], handled)
                staged.append((card, crop_id, detail_center, region))
            positions = [
                f"第{card['index']}张@({int(center[0])},{int(center[1])}) "
                f"裁剪 ({region['x']},{region['y']},{region['width']}x{region['height']})"
                for card, _crop_id, center, region in staged
            ]
            ctx.log(
                f"第{round_index}轮：本帧有 {len(staged)} 张未收录卡片，先按详情图标下方 "
                f"{CROP_WIDTH}x{CROP_HEIGHT} 预剪切好封面，再逐张点详情读标题收录："
                + "；".join(positions)
            )
            for card, crop_id, detail_center, _region in staged:
                collected += 1
                result = ctx.call(
                    "step.mirror_theme_pack_collect",
                    detail_cx=int(detail_center[0]),
                    detail_cy=int(detail_center[1]),
                    crop_id=str(crop_id),
                    index=int(card["index"]),
                ) or {}
                status = str(result.get("status") or "")
                if status == "collected":
                    # 特殊交互会让主题包边缘高光常驻：收录后不再重新截图匹配，
                    # 直接把本帧这张卡片补成刚收录的素材（新收录按默认选择处理）
                    asset = str(result.get("asset") or "")
                    card["asset"] = asset
                    card["preference"] = _preference(prefs, asset)
                    card["center"] = None
                    ctx.log(
                        f"第{card['index']}张主题包卡片已收录 {result.get('name')} → "
                        f"素材 {asset}（按默认选择等级的偏好处理）"
                    )
                elif status == "missing_detail":
                    ctx.log(
                        f"第{card['index']}张卡片的详情图标复验时没匹配到，跳过",
                        level="warning",
                    )
                else:
                    ctx.log(
                        f"第{card['index']}张卡片的详情弹窗没读到主题包名（{status}），"
                        "本次不收录，已丢弃预剪切的封面",
                        level="warning",
                        screenshot=True,
                    )
            ctx.log(
                f"本轮预剪切的 {len(staged)} 张卡片处理完（累计收录 {collected} 张）；"
                "按开发者要求不再重新观察这一页（主题包边缘高光会常驻），"
                "直接用本帧信息继续按偏好选择"
            )

        known_cards = [card for card in cards if card["asset"]]
        if not known_cards:
            ctx.log(
                "这一页一个已收录的主题包都没认出来（收录都没成功）：退回旧做法，"
                "直接下拉最左边卡片，本次不按偏好选择",
                level="warning",
                screenshot=True,
            )
            return _pull(ctx, cards[0], "leftmost_fallback")

        if prefer_unexplored:
            unexplored_cards = [card for card in known_cards if card["unexplored"]]
            if unexplored_cards:
                ctx.log(
                    "本页存在未探索的主题包："
                    + "、".join(str(card.get("asset") or "") for card in unexplored_cards)
                    + "，按优先选择处理"
                )
                return _pull(ctx, unexplored_cards[0], "unexplored")
        prefers = [
            card for card in known_cards if card["preference"] == PREFERENCE_PREFER
        ]
        if prefers:
            return _pull(ctx, prefers[0], PREFERENCE_PREFER)
        # 开发者要求：没有「优先选择」时不再限刷一次，就一直刷新，
        # 直到模板 mirror/theme_pack_no_refresh 命中（Refresh 按钮已经不可用）才停止刷新。
        # 判断前必须单独补一张截图：本轮的收录（step.mirror_theme_pack_collect）会点开详情弹窗、
        # 按 Esc 关掉后直接返回，当前帧还停在弹窗压着页面暗幕的那一张，灰掉的 Refresh 按钮被压暗后
        # 达不到默认阈值，就会把「已经不能刷新」误判成「还能刷新」而继续空点 Refresh
        # （550 日志第 2、3 轮就是这样多点了两次无效刷新）。这里只读右上角按钮带，
        # 不重新匹配主题包封面（收录后卡片边缘高光会常驻）。
        frame_ocr.clear()
        ctx.action("observe.capture_screen")
        no_refresh = bool(
            ctx.action(
                "observe.match_asset",
                asset=NO_REFRESH_ASSET,
                region=NO_REFRESH_REGION,
            )
        )
        summary = [(card["asset"], card["preference"]) for card in known_cards]
        if not no_refresh and refreshes < MAX_REFRESH:
            refreshes += 1
            ctx.log(
                f"第{round_index}轮：可选主题包 {summary} 里没有「优先选择」，也没有匹配到 "
                f"{NO_REFRESH_ASSET}：第 {refreshes}/{MAX_REFRESH} 次点右上角 Refresh 重掷本层主题包"
            )
            result = ctx.call("step.mirror_theme_pack_refresh") or {}
            if str(result.get("status") or "") == "refreshed":
                ctx.log(
                    "Refresh 已点下，刷新后不再单独等待：回到循环顶部，由整组匹配前统一的 "
                    f"{MATCH_SETTLE_SECONDS} 秒覆盖新主题包淡入与网络加载，再按 "
                    "优先 → 默认 → 尽量不选 的顺序判断"
                )
                handled.clear()
                collected = 0
                continue
            ctx.log(
                f"Refresh 没能点下去（{result.get('status')}），按刷新结束处理，"
                "直接按 默认 → 尽量不选 选择",
                level="warning",
                screenshot=True,
            )
        elif no_refresh:
            ctx.log(
                f"第{round_index}轮：匹配到 {NO_REFRESH_ASSET}（Refresh 已不可用），"
                "停止刷新，按 默认选择 → 尽量不选 选择"
            )
        else:
            ctx.log(
                f"第{round_index}轮：Refresh 已到本次上限 {MAX_REFRESH} 且没匹配到 "
                f"{NO_REFRESH_ASSET}，按刷新结束处理，按 默认 → 尽量不选 选择",
                level="warning",
                screenshot=True,
            )

        chosen = None
        for level in (PREFERENCE_DEFAULT, PREFERENCE_AVOID):
            candidates = [card for card in known_cards if card["preference"] == level]
            if candidates:
                chosen = candidates[0]
                break
        if chosen is None:
            ctx.log(
                "刷新后既没有默认选择也没有尽量不选的主题包，退回直接下拉最左边卡片",
                level="warning",
                screenshot=True,
            )
            return _pull(ctx, known_cards[0], "no_preference_fallback")
        return _pull(ctx, chosen, chosen["preference"])

    raise ExecutionFailure(
        "workflow_rounds_exhausted",
        "主题包页的收录／选择预算耗尽，仍未完成主题包选择",
    )
