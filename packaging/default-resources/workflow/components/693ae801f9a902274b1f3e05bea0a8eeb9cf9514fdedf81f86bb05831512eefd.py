"""镜牢楼层通关后的 Acquire E.G.O Gift 页面：按规避顺序逐个点手形图标，再点一次右下角 Select。"""
import re

from lalc import ExecutionFailure, RunContext, step

HAND_ASSET = "mirror/acquire_ego_gift_hand"
# 三张饰品卡上方的 Acquire E.G.O Gift 标题；手形模板漏识别时用它兜底确认仍在本页
TITLE_REGION = {"x": 350, "y": 140, "width": 700, "height": 50}
TITLE_KEYWORD = "acquireegogift"
# 中文界面：卡片标题与弹窗标题都是「获得E.G.O饰品」（Run 725 现场弹窗标题中心 (632,183)、
# 卡片标题在 (302,164)/(1096,164)）。英文标题与英文模板都不命中，旧实现会零输入返回，
# 弹窗一直不关，task.mirror 连续第四次命中 gift_get 后失败。
CN_TITLE_KEYWORD = "获得E.G.O饰品"
CN_CONFIRM_WORD = "确认"
# 【只用模板】到手弹窗不再用 OCR 兜底（旧实现按「标题区同时含『获得』『饰品』」判定）：
# Run 735 证据 735/5 是楼层饰品页，四张卡片标题「获得E.G.O饰品」中心在
# (303,164)/(568,164)/(832,164)/(1096,164)，其中两张落在 GIFT_GET_REGION 内，
# 被误判成 E.G.O Gift GET! 弹窗后按 Enter 并点回退坐标，把本页当成到手弹窗操作。
# 开发者要求不使用 OCR：中文到手弹窗的标题横幅已按现场裁剪，作为 mirror/ego_gift_get 的第二张图
# （zh，208x44，标题「获得E.G.O饰品!」中心 (632,184)，Run 736/737 现场）；裁剪只保留放大后的标题
# 文字与深色横幅，卡片上较小的「获得E.G.O饰品」标题没有感叹号、字号也不同，不会命中。
# 中文界面「拒绝饰品」后的放弃确认弹窗（Run 733 现场：「确定不选择E.G.O饰品，直接继续吗？」
# 取消 (515,493)、确认 (781,493)）：不处理会一直停在弹窗上，由 _pick 落到 unknown。
# 这里只点一次「取消」回到卡片页重新选择，不直接确认放弃。
CN_DECLINE_REGION = {"x": 430, "y": 310, "width": 420, "height": 40}
CN_DECLINE_TEXT = "确定不选择"
CN_CANCEL_REGION = {"x": 430, "y": 460, "width": 200, "height": 60}
CN_CANCEL_TEXT = "取消"
# 右下角 Select 按钮在 1280x720 客户区中的固定坐标（与右侧 已选/上限 计数同一行）
SELECT_POINT = (1116, 578)
# E.G.O Gift GET! 展示弹窗：点 Select 后弹出，是本步的退出信号，识别到就按 Enter 并交回外层大循环
GIFT_GET_ASSET = "mirror/ego_gift_get"
GIFT_GET_REGION = {"x": 380, "y": 130, "width": 520, "height": 110}
GIFT_GET_THRESHOLD = 0.85
POPUP_REGION = {"x": 250, "y": 150, "width": 720, "height": 450}
# 点击每个手形图标后的等待，等卡片选中反馈落定（属于同一组固定动作）
CLICK_WAIT_SECONDS = 0.6
# 点击 Select 后的固定等待：弹窗滑入动画与页面响应都需要时间
SELECT_WAIT_SECONDS = 1.2
# 按 Enter 后的固定等待：确认后页面要时间切换，落点由外层重新观察
ENTER_WAIT_SECONDS = 1.0
# Enter 补点：按 Enter 后弹窗标题仍在时的鼠标兜底，标签与回退坐标跟 step.mirror_gift_submit 保持一致
CONFIRM_LABEL = "confirm"
CONFIRM_FALLBACK = (765, 495)
CONFIRM_WAIT_SECONDS = 1.0
# 卡片上的 Mounting Trials 板块：手形图标贴在卡片左边缘，卡片宽约 244、卡间距约 265 像素，
# 所以按本张卡手形图标的位置推算卡片横向范围，避免整屏 OCR 的文字串到相邻卡片
CARD_LEFT_MARGIN = 20
CARD_RIGHT_MARGIN = 235
# Mounting Trials 板块在手形图标底边下方一段（1280x720 实测文字 y≈419~516，图标底边 383），
# 这个区间不含卡片上半部的饰品名与效果说明
TRIAL_TOP_OFFSET = 30
TRIAL_BOTTOM_OFFSET = 145
# 整屏 OCR 里出现这些文字才说明本页带 Mounting Trials，才走优先 debuff 策略（OCR 常把
# Mounting Trials 截成 Mountin、把 Enemy Level 读成 Enemy Lovel，所以只认这两个词干）
TRIAL_MARKERS = ("mountin", "enemylevel")
# 优先规避的 trial debuff 顺序改由镜牢设置页「楼层饰品选择的 debuff 规避」配置：
# settings["mirror.settings"]["floor_gift_debuffs"] 存游戏内英文关键词原文，本步按同一套规范化规则匹配。
# 越靠前越先点对应卡片，让这张卡的选择被后面的点击覆盖下去；卡片一次只能选一张，
# 所以「先点带规避 debuff 的卡、再点其余卡」= 最终选到没有该 debuff 的卡。
MIRROR_PAGE_ID = "mirror.settings"
FLOOR_DEBUFFS_KEY = "floor_gift_debuffs"
# 设置里还没有该字段（旧配置）或内容不可用时用这份默认顺序兜底，与页面默认值保持一致
DEFAULT_AVOID_DEBUFF_PRIORITY = (
    "coinpower",
    "clashpower",
    "basepower",
    "offenselevel",
    "finalpower",
    "damagedealt",
    "damagetaken",
    "defenselevel",
    "maxhp",
)
# 五项「威力类」debuff 之间不再按设置顺序比较，改按卡片上的数值加权比较：
# offense level 以外的 coin power／base power／Final Power／clash power 各自记录数值后乘 3，
# 与 offense level 的数值（权重 1）一起比较；同一张卡命中多项（复合文本）时把加权值相加。
# 分数高的卡先点，最后落在分数最低（debuff 最轻）的卡上；加权分相同时再按该项在设置里的
# 位置决胜（越靠后越晚点，例如拼点威力排在攻击等级后面，拼点威力卡就落在攻击等级卡之后）；
# 设置里没有的词仍然不算规避项。
POWER_DEBUFF_WEIGHTS = (
    ("coinpower", 3),
    ("basepower", 3),
    ("finalpower", 3),
    ("clashpower", 3),
    ("offenselevel", 1),
)
POWER_DEBUFF_KEYS = tuple(keyword for keyword, _ in POWER_DEBUFF_WEIGHTS)
# 「Defense Skill ×× Power」表示这项威力只加给防御技能，对规避评估没有意义，数值按 0 计算。
# 卡片文字规范化后它紧贴在关键词前面，形如 defenseskillfinalpower1；OCR 也可能读成 Defence。
DEFENSE_SKILL_PREFIXES = ("defenseskill", "defenceskill")
# 只有「×× Power」会有 Defense Skill 修饰，offense level 不参与这个判断
DEFENSE_SCOPED_KEYS = tuple(keyword for keyword in POWER_DEBUFF_KEYS if keyword.endswith("power"))
# 【中文界面】Run 734 现场：四张卡片没有手形图标，卡片标题行是「获得E.G.O饰品」（中心 x≈303/568/832/1096）；
# 每张卡下方是「追加的苦难」板块（y≈410~535），内容形如
# 「敌方等级增加 +1 / 追加的苦难 / 基础威力增幅 +1 / 基础威力+1，体力上限 +2.5%」。
# 因此中文界面改用标题行中心推导卡片列，trial 文字固定取 y≈410~535 这一横带。
CN_TITLE_REGION = {"x": 150, "y": 140, "width": 1000, "height": 50}
CN_TITLE_WORDS = ("获得", "饰品")
CN_CARD_FALLBACK_X = (303, 568, 832, 1096)
CN_CARD_CLICK_Y = 300
CN_TRIAL_TOP = 410
CN_TRIAL_BOTTOM = 535
CN_TRIAL_HALF_WIDTH = 140
# 中文界面右下角「选择 0/2」的可选上限
CN_CAPACITY_REGION = {"x": 1130, "y": 550, "width": 110, "height": 60}
# 中文界面 Mounting Trials／Enemy Level 的写法
CN_TRIAL_MARKERS = ("追加的苦难", "敌方等级增加")
# 中文 debuff 名称 → 设置页使用的英文规范化关键词（开发者给定：威力=power、攻击等级=offence level、
# 体力上限=Max HP）。同一个关键词可以对应多种中文写法，按顺序尝试
CN_DEBUFF_LABELS = {
    "coinpower": ("硬币威力",),
    "clashpower": ("拼点威力",),
    "basepower": ("基础威力",),
    "finalpower": ("最终威力",),
    "offenselevel": ("攻击等级",),
    "defenselevel": ("防御等级",),
    "maxhp": ("体力上限",),
    "damagedealt": ("造成的伤害",),
    "damagetaken": ("受到的伤害", "受到伤害"),
}
# 中文「防御技能」与英文 Defense Skill 同义：只加防御技能的威力项数值按 0 计算
CN_DEFENSE_SKILL = "防御技能"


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
    """去掉空白和符号并转小写，避免 OCR 断行或断字影响标题匹配。"""
    return normalize_match_text(text)


def _avoid_priority(ctx: RunContext) -> tuple[str, ...]:
    """
    读取镜牢设置页保存的 debuff 规避顺序，返回规范化后的关键词元组（越靠前越先规避）。
    字段存在时以页面为准：空列表表示不规避任何 debuff，直接返回空元组；
    字段缺失或全部条目都规范化不出内容时退回页面默认顺序，并记一条日志说明用的是兜底值。
    """
    settings = ctx.run_state.settings or {}
    page = settings.get(MIRROR_PAGE_ID)
    raw = page.get(FLOOR_DEBUFFS_KEY) if isinstance(page, dict) else None
    if not isinstance(raw, list):
        ctx.log(
            f"设置里没有 {MIRROR_PAGE_ID}.{FLOOR_DEBUFFS_KEY}，按默认 debuff 规避顺序 "
            f"{list(DEFAULT_AVOID_DEBUFF_PRIORITY)} 处理",
            level="info",
        )
        return DEFAULT_AVOID_DEBUFF_PRIORITY
    priority: list[str] = []
    for item in raw:
        keyword = _norm(item)
        if keyword and keyword not in priority:
            priority.append(keyword)
    if raw and not priority:
        ctx.log(
            f"设置里的 debuff 规避顺序 {raw!r} 全部无法转成关键词，按默认顺序 "
            f"{list(DEFAULT_AVOID_DEBUFF_PRIORITY)} 处理",
            level="warning",
        )
        return DEFAULT_AVOID_DEBUFF_PRIORITY
    return tuple(priority)


def _region_text(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> str:
    """对当前帧指定区域做 OCR，返回合并后的规范化小写文本；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    items = result.get("items") or []
    joined = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return _norm(joined)


def _region_text_cn(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> str:
    """对当前帧指定区域做 OCR，返回合并后的原始文字（保留中文）；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    items = result.get("items") or []
    return " ".join(str(item.get("text", "")) for item in items if item.get("text"))


def _gift_get(ctx: RunContext) -> bool:
    """退出信号：只用素材 mirror/ego_gift_get 匹配标题横幅，不再用标题文字兜底。"""
    return bool(
        ctx.action(
            "observe.match_asset",
            asset=GIFT_GET_ASSET,
            region=GIFT_GET_REGION,
            threshold=GIFT_GET_THRESHOLD,
        )
    )


def _decline_popup(ctx: RunContext, frame_ocr: dict) -> bool:
    """当前帧是否叠着中文「确定不选择E.G.O饰品，直接继续吗？」放弃确认弹窗。不截图。"""
    return CN_DECLINE_TEXT in _region_text_cn(ctx, frame_ocr, CN_DECLINE_REGION)


def _cancel_point(ctx: RunContext, frame_ocr: dict) -> tuple[int, int] | None:
    """在弹窗按钮区找中文「取消」按钮中心；找不到返回 None。不截图。"""
    result = _frame_ocr(ctx, frame_ocr, CN_CANCEL_REGION) or {}
    for item in result.get("items") or []:
        if CN_CANCEL_TEXT not in str(item.get("text", "")):
            continue
        center = item.get("centerxy") or ()
        if len(center) >= 2:
            return int(center[0]), int(center[1])
    return None


def _hands(ctx: RunContext) -> list[dict]:
    """匹配当前帧的全部手形图标，按从上到下、从左到右排序；命中数由业务决定逐个点击。"""
    matches = list(ctx.action("observe.match_asset", asset=HAND_ASSET) or [])
    matches.sort(
        key=lambda item: (
            int((item.get("centerxy") or (0, 0))[1]),
            int((item.get("centerxy") or (0, 0))[0]),
        )
    )
    return matches


def _on_page(ctx: RunContext, frame_ocr: dict, hands: list[dict]) -> bool:
    """仍在本页：手形图标命中，或标题文字（英文 Acquire E.G.O Gift／中文「获得E.G.O饰品」）命中。"""
    if hands:
        return True
    if TITLE_KEYWORD in _region_text(ctx, frame_ocr, TITLE_REGION):
        return True
    return CN_TITLE_KEYWORD in _region_text_cn(ctx, frame_ocr, TITLE_REGION)


def _norm_cn(text: str) -> str:
    """保留汉字、字母、数字与小数点的规范化文本，供中文界面匹配 debuff 名称与数值。"""
    # debuff 数值（0.5 这类）要保留小数点，不能改用 normalize_match_text（alnum_only 会删点）
    return re.sub(r"[^0-9a-z\u4e00-\u9fff.]", "", str(text).lower())


def _region_raw(items: list[dict], region: dict[str, int]) -> str:
    """从整屏 OCR 结果里取中心落在该区域的原始文字（保留中文）；不刷新截图。"""
    left = int(region["x"])
    top = int(region["y"])
    right = left + int(region["width"])
    bottom = top + int(region["height"])
    parts: list[str] = []
    for item in items:
        center = item.get("centerxy")
        if not center:
            continue
        x, y = int(center[0]), int(center[1])
        if left <= x <= right and top <= y <= bottom:
            text = str(item.get("text") or "").strip()
            if text:
                parts.append(text)
    return " ".join(parts)


def _cn_debuff_value(raw: str, keyword: str) -> tuple[float, bool] | None:
    """
    中文界面取该项 debuff 的数值：在中文标签后面最多隔 6 个非数字字符的位置取数字
    （例如「基础威力+1」「体力上限 +2.5%」「攻击等级+3」），返回（数值, 是否只加防御技能）。
    标签正前面紧邻「防御技能」时与英文 Defense Skill 一致，按数值 0 计算。
    """
    for label in CN_DEBUFF_LABELS.get(keyword, ()):
        for match in re.finditer(re.escape(label) + r"[^0-9]{0,6}(\d+(?:\.\d+)?)", raw):
            prefix = raw[max(0, match.start() - 4) : match.start()]
            if keyword in DEFENSE_SCOPED_KEYS and CN_DEFENSE_SKILL in prefix:
                return 0.0, True
            return float(match.group(1)), False
    return None


def _targets(ctx: RunContext, frame_ocr: dict, hands: list[dict]) -> list[dict]:
    """
    本次要逐个点一遍的卡片目标，每项带点击中心（centerxy）与 trial 文字区域（trial 矩形）：
    - 英文界面：用手形图标位置，trial 区域按图标底边下方一段推算，与旧实现一致；
    - 中文界面：卡片没有手形图标，用「获得E.G.O饰品」标题行的中心推导卡片列，读不到标题时用固定槽位；
      trial 区域固定取卡片下方的「追加的苦难」板块。
    """
    if hands:
        targets: list[dict] = []
        for hand in hands:
            center = hand.get("centerxy") or (0, 0)
            x = int(center[0])
            bottom = int(hand.get("y") or 0) + int(hand.get("height") or 0)
            targets.append(
                {
                    "centerxy": [x, int(center[1])],
                    "trial": {
                        "x": x - CARD_LEFT_MARGIN,
                        "y": bottom + TRIAL_TOP_OFFSET,
                        "width": CARD_LEFT_MARGIN + CARD_RIGHT_MARGIN,
                        "height": TRIAL_BOTTOM_OFFSET - TRIAL_TOP_OFFSET,
                    },
                }
            )
        return targets
    result = _frame_ocr(ctx, frame_ocr, CN_TITLE_REGION) or {}
    centers = sorted(
        int((item.get("centerxy") or (0, 0))[0])
        for item in (result.get("items") or [])
        if all(word in str(item.get("text", "")) for word in CN_TITLE_WORDS)
    )
    if not centers:
        centers = list(CN_CARD_FALLBACK_X)
    slots: list[dict] = []
    for x in centers:
        slots.append(
            {
                "centerxy": [x, CN_CARD_CLICK_Y],
                "trial": {
                    "x": max(0, x - CN_TRIAL_HALF_WIDTH),
                    "y": CN_TRIAL_TOP,
                    "width": CN_TRIAL_HALF_WIDTH * 2,
                    "height": CN_TRIAL_BOTTOM - CN_TRIAL_TOP,
                },
            }
        )
    return slots


def _cn_capacity(ctx: RunContext, frame_ocr: dict) -> int:
    """中文界面右下角「选择 0/2」里的可选上限；读不到返回 0（按只选最轻一张处理）。"""
    result = _frame_ocr(ctx, frame_ocr, CN_CAPACITY_REGION) or {}
    for item in result.get("items") or []:
        match = re.search(r"(\d+)\s*/\s*(\d+)", str(item.get("text", "")))
        if not match:
            continue
        value = int(match.group(2))
        if 1 <= value <= 9:
            return value
    return 0


def _debuff_value(text: str, keyword: str) -> tuple[int, bool] | None:
    """
    从规范化后的卡片文字里取该 debuff 的数值幅度（忽略负号／正号），返回（数值, 是否只被 Defense Skill 修饰）。
    规范化后的文字形如 coinpower3basepower2，所以只接受关键词后面紧邻的 1~3 位数字，
    避免把下一项 debuff 的数字算到前一项上；关键词后没有紧邻数字时返回 None。
    关键词正前面紧邻 Defense Skill 时（如 defenseskillfinalpower1）表示这项威力只加给防御技能，
    规避评估按 0 计算：跳过这处出现，继续找同一关键词的其他出现；全被 Defence Skill 修饰时返回 (0, True)。
    """
    matches = list(re.finditer(re.escape(keyword) + r"(\d{1,3})", text))
    defense_only = False
    for match in matches:
        if keyword in DEFENSE_SCOPED_KEYS and text[: match.start()].endswith(DEFENSE_SKILL_PREFIXES):
            defense_only = True
            continue
        return int(match.group(1)), False
    return (0, True) if defense_only else None


def _power_profile(
    text: str, raw: str, hits: list[str]
) -> tuple[float, dict[str, float], list[str]]:
    """
    计算这张卡的「威力类 debuff」加权分：coin／base／Final／clash power 的数值乘 3，offense level 乘 1，
    同一张卡命中多项（复合文本）时全部相加。返回（加权总分, 各项数值, 按 0 计算的防御技能项）；
    数值先按英文文本解析，解析不到再按中文标签解析（中文界面「基础威力+1」「攻击等级+3」）；
    解析不到数值的项记 0；威力只加给防御技能（Defense Skill／防御技能）的项同样记 0，并列入第三项用于日志。
    """
    values: dict[str, float] = {}
    defense_only: list[str] = []
    total = 0.0
    for keyword, weight in POWER_DEBUFF_WEIGHTS:
        if keyword not in hits:
            continue
        parsed = _debuff_value(text, keyword)
        if parsed is None:
            parsed = _cn_debuff_value(raw, keyword)
        value = float(parsed[0]) if parsed else 0.0
        values[keyword] = value
        if parsed and parsed[1]:
            defense_only.append(keyword)
        total += value * weight
    return total, values, defense_only


def _other_score(text: str, raw: str, hits: list[str]) -> float:
    """
    威力类之外（体力上限、防御等级、伤害等）的数值合计，只用来打破威力分相同时的排序：
    同一组同为 3 分时仍要能区分「体力上限 +2.5%」与「+7.5%」。数值同样先试英文文本、再试中文标签。
    """
    total = 0.0
    for keyword in hits:
        if keyword in POWER_DEBUFF_KEYS:
            continue
        parsed = _debuff_value(text, keyword)
        if parsed is None:
            parsed = _cn_debuff_value(raw, keyword)
        if parsed:
            total += float(parsed[0])
    return total


def _click_order(ctx: RunContext, frame_ocr: dict, targets: list[dict], priority: tuple[str, ...]) -> list[dict]:
    """
    整屏 OCR 一次读出本页全部文字，给出本次点击手形图标的顺序（始终把全部手形图标点一遍）：
    - 文字里没有 Mounting Trials／Enemy Level → 返回原顺序（从上到下、从左到右）；
    - 有 trial → 命中规避列表的卡先点，未命中的卡保持原顺序排在后面；
      每张卡的分组取它命中项里在设置中最靠前（最需要规避）的那一项，五项威力类 debuff 共用同一个组，
      威力组内部再按加权分降序：coin／base／Final／clash power 的数值乘 3、offense level 乘 1，
      同一张卡复合命中时相加，分数高的先点，最后落在分数最低（debuff 最轻）的卡上；
      加权分相同时按该卡威力项在设置里的位置决胜（越靠后越晚点，拼点威力排在攻击等级后面时，
      拼点威力卡就落在攻击等级卡之后）；仍相同再比「其他 debuff 合计」；
      卡片还顺带 max hp 这类靠后的 debuff 时，不因为它在列表里更靠后就把整张卡降到后面的分组；
      其中「Defense Skill ×× Power」表示这项威力只加给防御技能，该数值按 0 计算（算作最轻，排在同组最后）；
    - 有 trial 但没有任何卡命中规避列表（含顺序为空）→ 返回原顺序，并记一条 info 日志。
    卡片一次只能选一张、后点的覆盖先点的，所以先点要规避的卡、最后落在分数最低的卡上。
    每张卡的文字、命中项、各项数值与加权分用 debug 日志记录。
    """
    result = _frame_ocr(ctx, frame_ocr) or {}
    items = list(result.get("items") or [])
    raw_all = " ".join(str(item.get("text") or "") for item in items)
    markers = [marker for marker in TRIAL_MARKERS if marker in _norm(raw_all)]
    # 中文界面：Mounting Trials 是「追加的苦难」，Enemy Level 是「敌方等级增加」
    markers += [marker for marker in CN_TRIAL_MARKERS if marker in raw_all]
    if not markers:
        ctx.log(
            "整屏 OCR 没有 Mounting Trials／Enemy Level／追加的苦难，按原顺序逐个点全部卡片",
            level="info",
        )
        return list(targets)

    power_positions = [priority.index(keyword) for keyword in POWER_DEBUFF_KEYS if keyword in priority]
    power_group = min(power_positions) if power_positions else None
    unranked = len(priority)
    # 每项是 (排序键, 卡片序号, 目标)：序号单独存放，日志与回查统一用 details[entry[1]]，
    # 不再从排序键里按下标取（Run 736 曾误取 -其他合计，得到 KeyError: -7.5）。
    entries: list[tuple[tuple[int, float, int, float, int], int, dict]] = []
    details: dict[int, str] = {}
    for index, target in enumerate(targets):
        raw = _region_raw(items, target["trial"])
        text = _norm(raw)
        # 命中判定：英文关键词（规范化文本）或中文标签（原文含汉字）任一命中即算
        hits = [
            keyword
            for keyword in priority
            if keyword in text
            or any(label in raw for label in CN_DEBUFF_LABELS.get(keyword, ()))
        ]
        score, values, defense_only = _power_profile(text, raw, hits)
        other = _other_score(text, raw, hits)
        # 分组取命中项里最靠前（最需要规避）的一项：五项威力类 debuff 共用 power_group，
        # 其余 debuff 用自己在设置里的位置。不能只看非威力命中——卡片常顺带 max hp，
        # 按它的位置分组会把整张威力卡推到后面（Run 676：威力卡因 max hp 落在第 8 组，
        # defense level + max hp 的卡反而在第 7 组被最先点，与「最后落在 debuff 最轻的卡上」相反）。
        groups = [
            priority.index(keyword)
            if keyword not in POWER_DEBUFF_KEYS
            else (power_group if power_group is not None else unranked)
            for keyword in hits
        ]
        group = min(groups) if groups else unranked
        ctx.log(
            f"第{index + 1}张卡 trial 检测：文字 {raw!r}，命中 {hits}，威力数值 {values}，"
            f"加权分 {score}，其他 debuff 合计 {other}，只加防御技能按 0 的项 {defense_only}，"
            f"分组 {group}（{unranked} 表示不规避）",
            level="debug",
        )
        # 排序键 (分组, -加权分, 威力项设置位置, -其他合计)：加权分相同才轮到设置位置，
        # 越靠后越晚点（拼点威力排在攻击等级后面时，拼点威力卡落在攻击等级卡之后）；
        # 仍相同才比「其他 debuff 合计」（如体力上限%）。
        power_order = min(
            (priority.index(keyword) for keyword in hits if keyword in POWER_DEBUFF_KEYS),
            default=unranked,
        )
        entries.append(((group, -score, power_order, -other, index), index, target))
        defense_note = f"；{'、'.join(defense_only)} 只加防御技能按 0" if defense_only else ""
        order_note = f"，威力项设置位置 {power_order}" if power_order < unranked else ""
        details[index] = (
            f"x={int((target.get('centerxy') or (0, 0))[0])}"
            f"（{'、'.join(hits) or '无数值'}；加权分 {score}，其他 {other}"
            f"{defense_note}{order_note}）"
        )
    avoided = [entry for entry in entries if entry[0][0] < unranked]
    others = [entry for entry in entries if entry[0][0] >= unranked]
    if not avoided:
        ctx.log(
            f"识别到 Mounting Trials（标记 {markers}），没有卡片命中规避列表 {list(priority)}，"
            "按原顺序逐个点击",
            level="info",
        )
        return list(targets)
    avoided.sort(key=lambda entry: entry[0])
    ordered_entries = avoided + others
    order_parts = "、".join(details[entry[1]] for entry in ordered_entries)
    other_note = f"，再点其余 {len(others)} 张不命中规避列表的卡" if others else ""
    ctx.log(
        f"识别到 Mounting Trials（标记 {markers}），按规避策略的点击顺序 {order_parts}{other_note}；"
        f"最后落在 {details[ordered_entries[-1][1]]}",
        level="info",
    )
    return [target for _, _, target in ordered_entries]


def _confirm_center(ctx: RunContext, frame_ocr: dict) -> tuple[int, int] | None:
    """对弹窗区域做一次 OCR，返回 Confirm／中文「确认」按钮中心；识别不到时返回 None。"""
    result = _frame_ocr(ctx, frame_ocr, POPUP_REGION) or {}
    for item in result.get("items") or []:
        text = str(item.get("text", ""))
        if _norm(text) != CONFIRM_LABEL and CN_CONFIRM_WORD not in text:
            continue
        center = item.get("centerxy")
        if center:
            return (int(center[0]), int(center[1]))
    return None


def _click_confirm_if_still_popup(ctx: RunContext, frame_ocr: dict) -> bool:
    """
    Enter 之后的补点：重新截图确认 E.G.O Gift GET! 弹窗标题是否还在，
    还在就用鼠标点击 Confirm 关闭弹窗并等待页面响应，返回是否执行了点击。
    这是 Enter 没有生效时的安全补点，属于正常兜底路径，日志记 info。
    """
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if not _gift_get(ctx):
        return False
    center = _confirm_center(ctx, frame_ocr)
    if center:
        ctx.log(
            f"按 Enter 后 E.G.O Gift GET! 弹窗标题仍在，改用鼠标点击 Confirm @ {center}",
            level="info",
            screenshot=True,
        )
        ctx.action("control.click", centerxy=(int(center[0]), int(center[1])))
    else:
        ctx.log(
            "按 Enter 后 E.G.O Gift GET! 弹窗标题仍在但未识别到 Confirm 文本，"
            f"点击回退坐标 {CONFIRM_FALLBACK}",
            level="info",
            screenshot=True,
        )
        ctx.action("control.click", x=CONFIRM_FALLBACK[0], y=CONFIRM_FALLBACK[1])
    ctx.action("observe.wait", seconds=CONFIRM_WAIT_SECONDS)
    return True


@step
def execute(ctx: RunContext) -> None:
    """
    处理镜牢楼层通关后的 Acquire E.G.O Gift 页面，一次只做一组动作：
    - 既没有手形图标、Acquire E.G.O Gift 标题，也没有 E.G.O Gift GET! 弹窗时零输入返回；
    - E.G.O Gift GET! 弹窗已在时按一次 Enter（仍看到弹窗标题时用鼠标点一次 Confirm 兜底）后交回；
    - 否则先整屏 OCR 一次，整理出点手形图标的顺序（始终把当前帧匹配到的手形图标全点一遍）：
      卡片上出现 Mounting Trials／Enemy Level 时，按镜牢设置页保存的 debuff 规避列表
      （settings["mirror.settings"]["floor_gift_debuffs"]，未配置时用默认顺序）先点带规避 debuff 的卡、
      其余卡后点，让要规避的 debuff 被后面的点击覆盖下去；每张卡按命中项里最靠前的一项分组，
      顺带的 max hp 之类的靠后 debuff 不会把整张卡挤到后面的分组；
      其中五项威力类 debuff 共用一个组、不按列表顺序比较，
      而是把卡片上的数值加权求和（coin／base／Final／clash power 数值×3、offense level 数值×1，
      同一张卡复合命中时相加），按加权分降序点击，最后落在分数最低的卡上；
      加权分相同时按该项在设置里的位置决胜（越靠后越晚点）；
      其中「Defense Skill ×× Power」（如 Defense Skill Final Power）表示这项威力只加给防御技能，
      该项数值按 0 计算，不因为给防御技能加威力而被算成更重的 debuff；
      没有 trial 或没有卡命中规避列表时保持原顺序（从上到下、从左到右）；
      最后点一次右下角固定坐标的 Select，等固定 1.2 秒后交回。
    选择前只保留一条初始画面 info 日志（附开头那一帧截图，此时尚未点击、未做 trial 策略判断）；
    trial 策略的逐卡文字、命中项、各 debuff 数值与加权分记 debug 日志，结论记一条 info 日志。
    是否拿到饰品、页面是否切换由 task.mirror 下一轮重新观察，本步不轮询退出信号、不重点 Select。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if _decline_popup(ctx, frame_ocr):
        point = _cancel_point(ctx, frame_ocr)
        ctx.log(
            f"中文「确定不选择E.G.O饰品，直接继续吗？」弹窗在，点击「取消」{point} 回到卡片页重新选择"
        )
        if point is not None:
            ctx.action("control.click", centerxy=point)
        else:
            ctx.action("control.key_press", key="esc")
        ctx.action("observe.wait", seconds=ENTER_WAIT_SECONDS)
        return
    if _gift_get(ctx):
        ctx.log("识别到 E.G.O Gift GET! 弹窗，按一次 Enter 确认")
        ctx.action("control.key_press", key="enter")
        ctx.action("observe.wait", seconds=ENTER_WAIT_SECONDS)
        _click_confirm_if_still_popup(ctx, frame_ocr)
        return

    hands = _hands(ctx)
    if not _on_page(ctx, frame_ocr, hands):
        ctx.log(
            "当前既没有手形图标、Acquire E.G.O Gift／获得E.G.O饰品 标题，也没有 E.G.O Gift GET! 弹窗，"
            "本步不做任何点击",
            level="warning",
            screenshot=True,
        )
        return

    # 选择前先记录一次初始画面：此时还没点过任何卡片，也没有做 trial 策略判断，
    # 附的是 execute 开头 capture_screen 的那一帧，用来回看本次选择的原始页面
    targets = _targets(ctx, frame_ocr, hands)
    ctx.log(
        f"楼层饰品选择页初始画面：可点击卡片 {len(targets)} 处（手形图标 {len(hands)} 处），"
        "尚未选择、未做 trial 策略判断",
        level="info",
        screenshot=True,
    )

    if targets:
        ordered = _click_order(ctx, frame_ocr, targets, _avoid_priority(ctx))
        if not hands:
            # 中文界面没有手形图标，卡片是「最多可选 N 张」的多选：只点 debuff 最轻的 N 张，
            # 避免先点最重的卡把它选进最终结果（英文界面的手形图标是单选，后点覆盖先点）
            capacity = _cn_capacity(ctx, frame_ocr)
            keep = min(capacity, len(ordered)) if capacity else 1
            ctx.log(
                f"中文界面按可选上限 {capacity or '未知'} 只点 debuff 最轻的 {keep} 张卡片"
                f"（共 {len(ordered)} 张）"
            )
            ordered = ordered[-keep:]
        for item in ordered:
            center = item.get("centerxy") or (0, 0)
            x, y = int(center[0]), int(center[1])
            ctx.log(f"点击饰品卡片 ({x}, {y})")
            ctx.action("control.click", centerxy=(x, y))
            ctx.action("observe.wait", seconds=CLICK_WAIT_SECONDS)
        ctx.log(f"已点击 {len(ordered)} 处饰品卡片")
    else:
        ctx.log("本页没有可点击的卡片目标，仍按约定点击一次右下角 Select", level="warning", screenshot=True)

    ctx.log(f"点击右下角 Select {SELECT_POINT}，等 {SELECT_WAIT_SECONDS} 秒后交回")
    ctx.action("control.click", x=SELECT_POINT[0], y=SELECT_POINT[1])
    ctx.action("observe.wait", seconds=SELECT_WAIT_SECONDS)
