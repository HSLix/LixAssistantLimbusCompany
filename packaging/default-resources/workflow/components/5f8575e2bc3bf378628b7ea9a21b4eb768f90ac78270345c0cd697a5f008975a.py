"""镜牢情景判定：观测当前页面，判断任务此刻处于镜牢的哪个情景，只识别、不做任何点击。"""
import re

from lalc import RunContext, task_workflow, sub_workflow, ExecutionFailure, ocr_condition_args

# 进副本前的镜牢队伍准备页：和战斗前准备页外观相近，必须先用这个模板区分
TEAM_ASSET = "mirror/team_select"
# 中文界面的同页标识：右下角「星芒奖励」（英文模板 mirror/team_select 是 Starlight Bonus），
# 中文界面不再命中英文模板，用这块区域的文字兜底（现场中心 (1182,538)）
TEAM_BONUS_REGION = {"x": 1080, "y": 500, "width": 200, "height": 62}
TEAM_BONUS_KEYWORD = "星芒奖励"
STAR_ASSET = "mirror/star"
# star 页点一次 Enter 后会弹出 Select Grace of Stars 确认框（Continue with selected effects?）。
# 该弹窗压暗并盖住 star 页，mirror/star 模板此时不再命中（Run 352 连续四轮 unknown 的原因），
# 因此必须先按弹窗文案单独识别，再交 step.mirror_star_bonus 的弹窗分支点一次 Confirm，
# 否则只会在弹窗上反复累计未知轮，等分支上限耗尽才失败。
STAR_DIALOG_REGION = {"x": 500, "y": 150, "width": 300, "height": 105}
# 中文界面：选卡确认弹窗标题「选择星之恩惠」与提问「要选择此效果吗？」（现场文字中心 (639,179)/(635,225)）
STAR_DIALOG_KEYWORDS = (
    "selectgraceofstars",
    "continuewithselectedeffects",
    "选择星之恩惠",
    "要选择此效果吗",
)
# 外部中断：The weekly record has been reset. / Moving over to the Window.（Run 639 第 99~102 轮现场）
# 该通知盖在寻路页等业务页之上，压暗后的页面模板（含 mirror/train_head）都不再命中，
# 只能落到 unknown，连续第四次就撞分支上限失败。用两句文案单独识别，交 step.mirror_weekly_reset_cancel
# 点一次 Cancel 留在当前探索；Confirm 会离开本次探索转到 Window，不采用。
GIFT_ASSET = "mirror/gift_select"
# E.G.O Gift Search 饰品搜索页（入口页打开 ActivateGiftSearch 后出现）：左上角标题 E.G.O Gift Search
# 是本页独有文案（1280x720 现场实测文字中心 (243,46)）。它与饰品选择页共用右侧 Selected E.G.O Gift
# 横幅（素材 mirror/gift_select 两页都会命中），搜索页卡片上还有与楼层饰品页相同的手形图标，
# 所以必须在 floor_gift／gift 之前单独判定，否则会被当成饰品选择页去点流派／饰品，或当成楼层饰品页去点卡片。
GIFT_SEARCH_TITLE_REGION = {"x": 130, "y": 20, "width": 260, "height": 55}
GIFT_SEARCH_TITLE_KEYWORD = "egogiftsearch"
# 中文界面标题是「E.G.O饰品观测」（现场文字中心 (234,45)），同样按饰品观测／搜索页拒绝退出
GIFT_SEARCH_TITLE_KEYWORD_ZH = "饰品观测"
# 点 Refuse Gift 后的放弃确认弹窗（现场 Run 661 实测标题 "Forgo E.G.O Gift Search?"）会压暗搜索页、
# 标题可能读不到：用弹窗文案兜底，同样交 step.mirror_gift_search_refuse 点一次 Confirm；
# 饰品选择页的放弃弹窗（Continue without selecting…）也是同一步只点一次 Confirm，
# 与 step.mirror_gift_submit 的弹窗分支行为一致。
GIFT_SEARCH_POPUP_REGION = {"x": 330, "y": 160, "width": 630, "height": 410}
GIFT_SEARCH_POPUP_KEYWORDS = ("forgoegogiftsearch", "continuewithoutselecting", "withoutselecting")
# 楼层通关后的 Acquire E.G.O Gift 页面：每张饰品卡各有一个手形图标
FLOOR_GIFT_ASSET = "mirror/acquire_ego_gift_hand"
# 三张饰品卡上方的 Acquire E.G.O Gift 标题，手形模板漏识别时用它兜底
FLOOR_GIFT_TITLE_REGION = {"x": 350, "y": 140, "width": 700, "height": 50}
FLOOR_GIFT_TITLE_KEYWORD = "acquireegogift"
# 中文界面卡片标题是「获得E.G.O饰品」（Run 733 现场文字中心 (301,164)/(1097,164)，两处都在英文区域之外），
# 单独用一条更宽的中文区域判定
FLOOR_GIFT_TITLE_REGION_ZH = {"x": 150, "y": 140, "width": 1000, "height": 50}
FLOOR_GIFT_TITLE_KEYWORD_ZH = "获得E.G.O饰品"
# E.G.O Gift GET! 弹窗：会盖在寻路页等下层页面之上，先识别它，避免把下层页面当成当前业务页继续操作。
# 用素材 mirror/ego_gift_get（430x34 的标题横幅）做原尺寸模板匹配，不再读标题文字；
# 搜索区域按 1280x720 现场标题位置放宽，保证能完整容纳模板。
GIFT_GET_ASSET = "mirror/ego_gift_get"
GIFT_GET_REGION = {"x": 380, "y": 130, "width": 520, "height": 110}
GIFT_GET_THRESHOLD = 0.85
# 【只用模板】不再用 OCR 兜底：旧实现把「本区域同时含『获得』『饰品』」当作到手弹窗命中，
# Run 735 的 735/5 证据就是楼层饰品页：四张卡片标题「获得E.G.O饰品」中心在
# (303,164)/(568,164)/(832,164)/(1096,164)，其中 (568,164)/(832,164) 正落在 GIFT_GET_REGION 里，
# 于是第 1、2、4 轮把楼层饰品页误判成 gift_get，按 Enter 并点回退坐标操作了错误的页面。
# 开发者要求不使用 OCR，改为纯模板：中文到手弹窗的标题横幅已按现场裁剪，作为
# mirror/ego_gift_get 的第二张带 zh 标签的图（208x44，标题「获得E.G.O饰品!」），
# 中英文到手弹窗都由这一份模板命中，不再用标题文字判定。
# 火车头模板同样由 plan 传入（path_train_asset），本层不再复制素材名
# 商店页标识改用左下角三个页签（Enhance Gifts／Fuse Gifts／Sell Gifts），不再用右上角两个 Refresh 按钮模板：
# 三个页签始终排在左下方同一横带里，任意识别到两颗就按商店页分派。
# 区域与坐标取自 Run 642 现场（642/254~642/256 与开发者现场截图）：Enhance+Gifts 中心 (177,385)/(177,399)、
# Fuse+Gifts (296,386)/(295,399)、Sell+Gifts (414,385)/(414,399)；横带只包这一行标签，
# 避开下方 Not Enough Cost 与右侧商品区。
# 保留左上角 Shop 标题 OCR 作为独立兜底（页签被压暗到读不出时标题通常仍在）；
# 不再要求右下角 Leave 文字：Run 415 里同一帧 Shop 标题正常、Leave 区域却返回空条目，
# 购买循环因此误判「已不是商店页」提前返回。
SHOP_TABS_REGION = {"x": 130, "y": 360, "width": 330, "height": 60}
# 左上角 Shop 标题：1280x720 实测文字中心 (256, 122)、宽约 70；
# 区域只包标题横幅，避开下方 Shop Mirror Dungeon 海报里的 Shop 字样（y≈180 起）与右侧 Cost 数字
SHOP_TITLE_REGION = {"x": 150, "y": 92, "width": 280, "height": 58}
# 超级商店（Super Shop）与普通商店共用这块左上角标题区域：英文界面现场 1280x720 OCR 读到
# "Super Shop"（中心 (256, 122)、宽约 140），归一化后是 supershop；中文界面标题是「特殊商店」
# （Run 857 现场：中心 (256,124)）；普通商店只有 Shop／商店。
# 这里只用于让日志依据区分两种商店：两种都按 shop 情景分派，购买循环内部再按
# supershop／特殊商店 决定要不要滚动看第二屏饰品。
# 商店的技能替换弹窗会盖住商店页（左上角 Shop 标题被挡住），用弹窗标题 Replace <罪人>'s Skill 单独识别
SHOP_SKILL_TITLE_REGION = {"x": 180, "y": 105, "width": 430, "height": 60}
SHOP_SKILL_TITLE_KEYWORDS = ("replace", "skill")
# 商店的 Keyword Refresh 弹窗（Shop - Keyword Refresh）同样盖住 Shop 标题与商品区：
# 英文标题用素材 mirror/shop/shop_keyword_refresh（388x37）模板识别，中文标题用文字兜底；
# 否则 Run 中途停在弹窗上会落到 unknown 无法回到购买循环
SHOP_KEYWORD_TITLE_ASSET = "mirror/shop/shop_keyword_refresh"
SHOP_KEYWORD_TITLE_REGION = {"x": 300, "y": 100, "width": 620, "height": 52}
SHOP_KEYWORD_TITLE_THRESHOLD = 0.85
# 中文界面标题是「商店 - 关键词刷新」（Run 828 现场 1280x720 文字中心 (530,128)），英文模板不命中：
# 标题区同时含「关键词」与「刷新」（英文 keyword／refresh）也算商店情景。这一条必须排在
# 融合页的「关键词」判定之前，否则中文弹窗会被误判成 Fusion - Keyword Selection、
# 交给融合流程按流派确认，白花一次关键词刷新的 Cost（Run 828 现场）。
SHOP_KEYWORD_TITLE_KEYWORDS = (("关键词", "刷新"), ("keyword", "refresh"))
# 已买过的商店卡片被再点一次时，游戏弹的是只读的 E.G.O Gift Info 弹窗（只有 Confirm）：它压暗商店页，
# 刷新按钮模板与 Shop 标题都不再可靠（Run 487 就是靠漏网的 Shop 标题反复判成商店）。
# 单独识别它并交 step.mirror_shop_gift_pick 关掉，避免在本层反复重入商店子流程直到撞分支上限。
GIFT_INFO_TITLE_REGION = {"x": 520, "y": 160, "width": 240, "height": 46}
GIFT_INFO_TITLE_KEYWORD = "egogiftinfo"
# 中文界面标题是「E.G.O饰品信息」一类写法，标题区同时出现「饰品」与「信息」即算命中
GIFT_INFO_TITLE_KEYWORDS_ZH = ("饰品", "信息")
# 商店的 Fuse E.G.O Gift 融合页与 Fusion - Keyword Selection 流派弹窗都会盖住商店页：
# 分别识别为融合情景，交 sub_workflow.mirror_shop_fuse 继续或关闭，避免落到 unknown。
# 融合页判据只由 sub_workflow.mirror_shop_fuse.condition 维护（标题区域与中英文关键词都在那里）：
# 本层只查 condition 并复用本帧 OCR，不再复制一套标题文字判定。
FUSE_KEYWORD_TITLE_REGION = {"x": 380, "y": 70, "width": 520, "height": 60}
FUSE_KEYWORD_TITLE_KEYWORD = "fusionkeywordselection"
# 中文标题是「合成 - 关键词选择」（Run 713 现场文字中心 (641,101)）
FUSE_KEYWORD_TITLE_KEYWORDS_ZH = ("关键词",)
# 对局内战斗准备页判据：右下角 Clear Selection 模板命中即算。
# 不再要求右侧三个页签模板，也不用 OCR 文案兜底：页签是队伍／罪人选择页的标签，
# 放到对局内准备页会被队伍数量、贴边与皮肤影响而低于阈值（Run 646 三个页签模板全空返回、
# 只有 clear_selection 命中 0.934）。
# 中文界面右下角是「重置选择」（Run 722 现场文字中心 (1165,479)），英文素材不命中；
# 区域只包这颗按钮，避开下方「开始战斗」与上方「参战人数」
CN_PREPARE_REGION = {"x": 1100, "y": 452, "width": 180, "height": 48}
# 战斗界面素材由 plan 统一定义后传入（battle_assets），本层不再复制素材名
# 事件判定选人页：底部成功率档次标签（与 sub_workflow.event 的 PASS_TIER_ASSETS 一致）
# 任意一档命中就交给通用 event 子流程推进。选中罪人后标签仍在，不依赖右下角 SKIP／Commence 文案
PASS_TIER_ASSETS = (
    "event/pass/veryhigh",
    "event/pass/high",
    "event/pass/normal",
    "event/pass/low",
    "event/pass/verylow",
)
# 五档成功率标签统一使用 0.8 的模板匹配阈值（observe.match_asset 默认 0.9，更严格）；
# _hit 还服务其他素材，所以这里单独传阈值，不改 _hit 的默认行为
PASS_TIER_THRESHOLD = 0.8
# 战斗失败结算页标识：右上角 Defeat 横幅（battle/defeat 同时登记 en「Defeat」与 zh「战斗失败」模板）。
# Victory 结算页有独立分支，且它的 Confirm 按钮也会命中 battle/confirm，
# 因此这里只用 Defeat 标识判定，不靠 Confirm 区分两个结算页
DEFEAT_ASSET = "battle/defeat"
# Victory 结算页标识：右上角 Victory 横幅。battle/victory 同时登记 en「Victory」与
# zh「战斗胜利」两张模板，match_asset 默认尝试全部模板，中文界面的胜利结算页同样命中
VICTORY_ASSET = "battle/victory"
# 【优先级】Rewards Acquired 到账弹窗盖在 Exploration Complete 结算页之上，
# task.mirror 必须先判本分支再判 exploration_complete，否则会把被弹窗盖住的结算页当成业务页，
# 误点下层的 Claim Rewards。
REWARDS_ACQUIRED_REGION = {"x": 480, "y": 220, "width": 320, "height": 70}
# OCR 会把标题切成 "Rewards" 与 "s Acquired"，按两个词分别匹配，不要求整句
# OCR 会把标题切成 "Rewards" 与 "s Acquired"，按两个词分别匹配，不要求整句；
# 中文界面标题按「已获得奖励」兑底（本轮结算现场未出现该弹窗，待现场确认）
# 【优先级】Pass Level Up 弹窗同样盖在 Exploration Complete 结算页之上，
# 也必须在 exploration_complete 之前判定。标题区域只包住标题行，避免读到下方 Pass Level / Battle Pass XP。
# 中文现场实测标题为「通行证等级提升」（文字中心 (638,250)）
PASS_LEVEL_UP_REGION = {"x": 480, "y": 220, "width": 320, "height": 70}
# 中文界面用「通行证」兑底，同一块区域
# 【优先级】Exploration Complete 结算页必须排在 Rewards Acquired 之后：
# 只有没有到账弹窗时才按结算页判定。识别用左上角标题 + 右下角 Claim Rewards 按钮。
EXPLORATION_TITLE_REGION = {"x": 140, "y": 80, "width": 200, "height": 95}
EXPLORATION_TITLE_KEYWORD = "explorationcomplete"
# 中文界面标题是「探索完成」（现场文字中心 (236,128)）
EXPLORATION_TITLE_KEYWORDS_ZH = ("探索完成",)
EXPLORATION_BUTTON_REGION = {"x": 1030, "y": 555, "width": 210, "height": 90}
EXPLORATION_BUTTON_KEYWORDS = ("claim", "rewards")
# 中文界面右下角按钮是「领取奖励」（现场文字中心 (1149,599)）
EXPLORATION_BUTTON_KEYWORDS_ZH = ("领取奖励",)
# 主题包选择页标题 SELECT FLOOR n THEME PACK
PACK_HEADER_REGION = {"x": 470, "y": 92, "width": 340, "height": 56}
# 寻路页面判定统一用 sub_workflow.mirror_pathfind 的 condition：右上角三颗按钮 + 齿轮共 4 个标识，
# 命中 3 个及以上才算寻路页；素材名由 plan 传入，本层不再自己数按钮，也不再保留区域与阈值副本。
# 不再用左上角 Exploring 文字，那段文字会忽明忽暗闪烁
# 中文寻路页：左上角「正在探索第N层」（Run 721 现场文字中心 (140,104)）是寻路页独有文案。
# 点开节点后右侧节点面板打开，右上角三个按钮被面板遮住不再命中，而三份按钮素材带 en 标签
# 本来也不命中中文界面；只看素材与按钮数会把寻路页落到 unknown（Run 721 第 4~7 轮就是这一帧）
CN_PATH_REGION = {"x": 20, "y": 78, "width": 300, "height": 52}
CN_PATH_KEYWORD = "正在探索"
# 战斗后的 Select Encounter Reward Card 页面：标题条；被未选择奖励的确认弹窗压暗时用弹窗文案兜底
REWARD_TITLE_REGION = {"x": 270, "y": 100, "width": 540, "height": 70}
REWARD_TITLE_KEYWORD = "encounterrewardcard"
# 中文界面标题是「选择遭遇战奖励卡」（Run 724 现场文字中心 (534,134)），
# 未选择奖励的确认弹窗是「未选择奖励」类写法：英文关键词在中文界面为空中，用中文兑底
REWARD_TITLE_KEYWORD_ZH = "遭遇战奖励卡"
REWARD_POPUP_KEYWORDS_ZH = ("未选择奖励", "不选择奖励", "尚未选择奖励")
REWARD_POPUP_REGION = {"x": 340, "y": 180, "width": 600, "height": 350}
REWARD_POPUP_KEYWORDS = ("notselectedareward", "withoutchoosingareward")

# 普通／灰化 SKIP 按钮模板的匹配区域（1280x720 客户区），与 event／battle 子流程一致。
# 灰化 SKIP 模板是整颗按钮的裁剪（240x95），宽度正好等于原来的按钮区域 240：搜索区域没有横向余量时
# 模板只有唯一一个可放置位置，按钮相对裁剪位置偏几个像素就永远匹配不到（Run 540 第 40~43 轮在镜牢
# 事件叙述页连续 unknown，证据 540/566 就是那一帧灰化 SKIP）。因此改用带余量的右下角区域，
# 让普通／灰化两个模板都能按按钮在画面里的实际位置滑动匹配。
EVENT_BUTTON_REGION = {"x": 980, "y": 560, "width": 300, "height": 160}
# 事件判定结算页（Check Passed／Check Failed 等）右下角按钮是 Continue，既没有 Result 标题横幅，
# 也没有可用 SKIP，本层原先把这类帧判成 unknown。Run 659 证据 659/6 就是这一帧：
# 右上角「Sloth/Envy Advantage」+ Threshold/Outcome + Check Passed、下方台词、右下角 Continue (1131,647)。
# sub_workflow.event 自己的结算页分支也按右下角 CONTINUE 文字判定，这里用同一块按钮区文字过滤后
# 交回 event 子流程推进，不重复实现点击
EVENT_CONTINUE_KEYWORD = "continue"
# 中文界面事件页标题（与 sub_workflow.event 的中文判据一致）：选项页「选项」、结果页「结果」
EVENT_CN_TITLE_REGION = {"x": 690, "y": 96, "width": 140, "height": 60}
EVENT_CN_TITLE_WORDS = ("选项", "结果")
# 页面切换和加载有延迟，一次判定落空时有界重试
MAX_ATTEMPTS = 3
POLL_SECONDS = 1.0


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，避免 OCR 断行或断字影响文字匹配；保留中文与数字。"""
    return normalize_match_text(text)


def _hit(ctx: RunContext, assets: list[str] | tuple[str, ...]) -> str:
    """按同一帧依次匹配素材，返回第一个命中的逻辑名；都没有命中返回空字符串。"""
    for asset in assets:
        if ctx.action("observe.match_asset", asset=asset):
            return asset
    return ""


def _region_text(ctx: RunContext, region: dict[str, int]) -> str:
    """对当前帧指定区域做一次局部 OCR，返回规范化小写文本；不刷新截图。"""
    result = ctx.action("observe.ocr", region=region) or {}
    items = result.get("items") or []
    joined = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return _norm(joined)


def _screen_items(ctx: RunContext) -> list[dict]:
    """对当前帧整屏 OCR 一次，返回全部条目；本轮情景判定需要的区域文案都从这份结果里过滤。"""
    result = ctx.action("observe.ocr") or {}
    return list(result.get("items") or [])


def _text_in(items: list[dict], region: dict[str, int], *, raw=False) -> str:
    """从整屏 OCR 结果里挑出中心落在该区域的条目，合并成规范化小写文本；不刷新截图。"""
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
    text = " ".join(parts)
    return text if raw else _norm(text)


def _all_text(items: list[dict]) -> str:
    """整屏 OCR 结果的整体规范化文本，用于未知页面的 Server Error 兑底确认。"""
    return _norm(" ".join(str(item.get("text", "")) for item in items if item.get("text")))


def _shop_locale(shop_title: str, items: list[dict]) -> str:
    """
    判定商店界面语言，供饰品名称池（mirror/gift/_names/<locale>）与饰品自维护使用。
    先按左上角标题里的「商店」／shop 排他判定；标题两种写法都读到或都读不到时，
    用左下角三个页签横带里的文字兜底：含汉字就是中文界面（zh_CN），只含 ASCII 字母就是英文界面（en）。
    中文页签的具体文案不写死，只按「是否含汉字」判断，不把未验证的译名当成判据。
    两种依据都读不到可区分文字时返回空串（语言未知）。
    """
    text = str(shop_title or "")
    chinese = "商店" in text
    english = "shop" in text.casefold()
    if chinese != english:
        return "zh_CN" if chinese else "en"
    if chinese and english:
        return ""
    band = _text_in(items, SHOP_TABS_REGION)
    if any("\u4e00" <= char <= "\u9fff" for char in band):
        return "zh_CN"
    if any(char.isascii() and char.isalpha() for char in band):
        return "en"
    return ""


def _scaled(meta: dict, region: dict[str, int]) -> dict[str, int]:
    """把 1280x720 基准坐标的观察区域按当前客户区缩放，避免换分辨率后区域错位。"""
    width, height = int(meta["width"]), int(meta["height"])
    return {
        "x": region["x"] * width // 1280,
        "y": region["y"] * height // 720,
        "width": max(1, region["width"] * width // 1280),
        "height": max(1, region["height"] * height // 720),
    }


def _server_error(ctx: RunContext, meta: dict) -> bool:
    """对当前帧的居中弹窗区域做一次局部 OCR，判断是否出现 Server Error 弹窗；不刷新截图。"""
    return SERVER_ERROR_KEYWORD in _region_text(ctx, _scaled(meta, SERVER_ERROR_REGION))


def _server_error_fullscreen(items: list[dict]) -> bool:
    # 复用调用方那一次整屏 OCR 的结果，不再额外识别一次
    """居中区域漏识别时对当前帧整屏 OCR 兜底；不刷新截图。"""
    return SERVER_ERROR_KEYWORD in _all_text(items)


def _raise_server_error(ctx: RunContext) -> None:
    """把 Server Error 弹窗报给恢复规则：主循环只抛 ExecutionFailure，不自行点 Retry。"""
    ctx.log(
        "镜牢主循环检测到 Server Error 弹窗，报错交恢复规则 recovery.popup_server_error 处理",
        level="error",
        screenshot=True,
    )
    raise ExecutionFailure("mirror_server_error", "镜牢主循环检测到 Server Error 弹窗")


def _title_screen(ctx: RunContext, items: list[dict]) -> bool:
    """标题界面判定：英文模板 restart/clear_all_caches 优先，中文界面按同一按钮的中文文案兜底。"""
    if ctx.action("observe.match_asset", asset=TITLE_ASSET):
        return True
    text = _all_text(items)
    return any(word in text for word in TITLE_TEXT_KEYWORDS)


def _title_persists(ctx: RunContext) -> bool:
    """
    标题特征命中后做有界宽限观察：每轮等待后重新截图，用新一帧的整屏 OCR 交给通用过渡检测。
    期间出现正常加载／联网过渡，或标题特征已经消失，返回 False（当前不是静止停在标题界面）；
    整段宽限都停在标题界面才返回 True，由调用方报错交恢复规则 recovery.title_to_main。
    """
    for _ in range(TITLE_GRACE_POLLS):
        ctx.action("observe.wait", seconds=TITLE_GRACE_SECONDS)
        meta = ctx.action("observe.capture_screen")
        items = _screen_items(ctx)
        if ctx.condition(
            "step.wait_normal_transition",
            width=meta["width"],
            height=meta["height"],
            **ocr_condition_args({"items": items}),
        ):
            return False
        if not _title_screen(ctx, items):
            return False
    return True


def _pick(
    ctx: RunContext,
    items: list[dict],
    battle_assets: list[str],
    path_train_asset: str,
    path_icon_assets: list[str],
    event_assets: list[str],
    event_skip_assets: list[str],
    shop_title: str = "",
    entrance: str | None = None,
) -> tuple[str, str]:
    """
    按当前帧判定情景，返回 (情景名, 判定依据)。先匹配素材，再用本轮那一次整屏 OCR 的结果补充：
    所有区域文案都从 items 里按区域过滤（_text_in），不再对同一帧反复裁切识别；
    E.G.O Gift GET! 弹窗与 Select Grace of Stars 确认框都盖在下层页面之上，优先识别；
    进副本前的队伍准备页排在战斗前准备页之前，避免两者外观相近时误判。
    """

    # 【优先级】每周记录重置通知盖在所有镜牢页面之上：先按两句文案识别，交上层点一次 Cancel 留在当前探索，
    # 不把它当成未知页面空转，也不让被压暗的寻路页继续按其它分支误判
    screen_text = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    if ctx.condition("step.mirror_weekly_reset_cancel", screen_text=screen_text):
        return "weekly_reset", "weekly record reset notice"
    # E.G.O Gift GET! 弹窗会盖在寻路页等页面之上：先按标题横幅模板识别它，
    # 命中就走 gift_get 分支，不把被盖住的下层页面当成当前业务页继续操作
    if ctx.action(
        "observe.match_asset",
        asset=GIFT_GET_ASSET,
        region=GIFT_GET_REGION,
        threshold=GIFT_GET_THRESHOLD,
    ):
        return "gift_get", GIFT_GET_ASSET
    # 商店的技能替换弹窗盖在商店页之上并挡住 Shop 标题，必须先按弹窗标题识别，
    # 否则会落到 unknown 无法分派
    if all(word in _text_in(items, SHOP_SKILL_TITLE_REGION) for word in SHOP_SKILL_TITLE_KEYWORDS):
        return "shop_skill", "replace skill popup"
    # 商店的 Keyword Refresh 弹窗也盖住 Shop 标题：同样按商店情景分派，
    # 交给购买循环里的关键字刷新分支按本队流派选关键词并提交；英文用模板，中文按标题文字
    if ctx.action(
        "observe.match_asset",
        asset=SHOP_KEYWORD_TITLE_ASSET,
        region=SHOP_KEYWORD_TITLE_REGION,
        threshold=SHOP_KEYWORD_TITLE_THRESHOLD,
    ):
        return "shop", SHOP_KEYWORD_TITLE_ASSET
    shop_keyword_title = _text_in(items, SHOP_KEYWORD_TITLE_REGION)
    if any(
        all(word in shop_keyword_title for word in words)
        for words in SHOP_KEYWORD_TITLE_KEYWORDS
    ):
        return "shop", "关键词刷新弹窗标题（中文／英文）"
    # 只读的 E.G.O Gift Info 弹窗（点已买过的商品卡会弹出）：它压暗商店页，
    # 单独识别后交 step.mirror_shop_gift_pick 关闭，不交给购买循环（那里只看商品区）
    if GIFT_INFO_TITLE_KEYWORD in _text_in(items, GIFT_INFO_TITLE_REGION):
        return "shop_info", "ego gift info popup"
    if all(word in _text_in(items, GIFT_INFO_TITLE_REGION) for word in GIFT_INFO_TITLE_KEYWORDS_ZH):
        return "shop_info", "中文「饰品信息」弹窗"
    # 融合页与 Fusion - Keyword Selection 弹窗同样盖住商店页：先识别为融合情景，
    # 交融合子流程继续推进或关闭，不能落到 unknown 后反复空转。
    # 标题只读文字（开发者要求：不再用素材模板）：英文 Fuse E.G.O Gift／中文「合成E.G.O饰品」
    if ctx.condition(
        "sub_workflow.mirror_shop_fuse", **ocr_condition_args({"items": items})
    ):
        return "shop_fuse", "融合页标题（sub_workflow.mirror_shop_fuse.condition）"
    # 商店的关键词刷新弹窗标题也含「关键词」：带「刷新／refresh」时不是融合的流派选择，
    # 不交给融合流程（Run 828：中文弹窗被融合流程当成流派选择并按了确认，白花一次刷新 Cost）
    fuse_keyword_title = _text_in(items, FUSE_KEYWORD_TITLE_REGION)
    is_shop_refresh_title = "刷新" in fuse_keyword_title or "refresh" in fuse_keyword_title
    if not is_shop_refresh_title and FUSE_KEYWORD_TITLE_KEYWORD in fuse_keyword_title:
        return "shop_fuse", "fusion keyword selection popup"
    if not is_shop_refresh_title and any(
        word in fuse_keyword_title for word in FUSE_KEYWORD_TITLE_KEYWORDS_ZH
    ):
        return "shop_fuse", "中文「关键词选择」弹窗"
    # star 页按 Enter 后出现的 Select Grace of Stars 确认框会压暗 star 页，素材模板不再命中：
    # 先按弹窗文案识别，交 step.mirror_star_bonus 的弹窗分支点 Confirm
    if any(word in _text_in(items, STAR_DIALOG_REGION) for word in STAR_DIALOG_KEYWORDS):
        return "star_confirm", "select grace of stars dialog"
    # 饰品搜索页按标题 E.G.O Gift Search 单独判定，必须排在使用共享横幅的 gift 与手形模板的 floor_gift 之前
    if GIFT_SEARCH_TITLE_KEYWORD in _text_in(items, GIFT_SEARCH_TITLE_REGION):
        return "gift_search", "ego gift search title"
    # 中文界面：「E.G.O饰品观测」标题（现场中心 (234,45)），按搜索页拒绝退出、不做挑选
    if GIFT_SEARCH_TITLE_KEYWORD_ZH in _text_in(items, GIFT_SEARCH_TITLE_REGION):
        return "gift_search", "中文「E.G.O饰品观测」标题"
    # 点 Refuse Gift 后的放弃确认弹窗压暗本页、标题可能读不到：用弹窗文案兜底，
    # 同样交 gift_search 分支点一次 Confirm，不落到 unknown 累计无效轮
    if any(
        word in _text_in(items, GIFT_SEARCH_POPUP_REGION)
        for word in GIFT_SEARCH_POPUP_KEYWORDS
    ):
        return "gift_search", "refuse confirm popup"
    asset = _hit(ctx, (TEAM_ASSET,))
    if asset:
        return "team", asset
    # 中文界面：英文模板 mirror/team_select 的 Starlight Bonus 不命中，用右下角「星芒奖励」兜底
    if TEAM_BONUS_KEYWORD in _text_in(items, TEAM_BONUS_REGION):
        return "team", "中文「星芒奖励」按钮"
    asset = _hit(ctx, (STAR_ASSET,))
    if asset:
        return "star", asset
    # 楼层通关后的 Acquire E.G.O Gift 页面：手形图标模板优先，漏识别时用卡片上方的标题文字兜底
    asset = _hit(ctx, (FLOOR_GIFT_ASSET,))
    if asset:
        return "floor_gift", asset
    if FLOOR_GIFT_TITLE_KEYWORD in _text_in(items, FLOOR_GIFT_TITLE_REGION):
        return "floor_gift", "acquire ego gift"
    # _text_in 返回的是规范化文本（小写、去符号、保留汉字），关键词必须先按同一规则规范化再比较：
    # 「获得E.G.O饰品」带着大写字母与点，直接用原文比较永远匹配不上（Run 734 的 unknown 就是这个原因）
    if _norm(FLOOR_GIFT_TITLE_KEYWORD_ZH) in _text_in(items, FLOOR_GIFT_TITLE_REGION_ZH):
        return "floor_gift", "中文「获得E.G.O饰品」卡片标题"
    asset = _hit(ctx, (GIFT_ASSET,))
    if asset:
        return "gift", asset
    asset = _hit(ctx, (path_train_asset,))
    if asset:
        return "path", asset
    if ctx.condition(
        "step.confirm_team_battle", clear_text=_text_in(items, CN_PREPARE_REGION),
    ):
        return "prepare", "Clear Selection／重置选择"
    # 战斗后的奖励卡片页：标题栏 Select Encounter Reward Card 是独有文案；
    # 弹窗压暗时标题可能读不到，用弹窗里的 not selected a reward / without choosing a reward 兜底
    if REWARD_TITLE_KEYWORD in _text_in(items, REWARD_TITLE_REGION):
        return "reward_card", "select encounter reward card"
    if REWARD_TITLE_KEYWORD_ZH in _text_in(items, REWARD_TITLE_REGION):
        return "reward_card", "中文「选择遭遇战奖励卡」标题"
    reward_popup = _text_in(items, REWARD_POPUP_REGION)
    if any(keyword in reward_popup for keyword in REWARD_POPUP_KEYWORDS):
        return "reward_card", "not selected reward popup"
    if any(keyword in reward_popup for keyword in REWARD_POPUP_KEYWORDS_ZH):
        return "reward_card", "中文「未选择奖励」弹窗"
    battle_hits = ctx.condition("sub_workflow.battle_till_end", battle_assets=battle_assets)
    if battle_hits:
        return "battle", battle_hits[0]
    if ctx.condition("step.mirror_defeat_confirm"):
        return "defeat", DEFEAT_ASSET
    if entrance in ("main", "entry", "reward", "progress", "confirm"):
        return entrance, "镜牢入口判据"
    pack = _text_in(items, PACK_HEADER_REGION).replace(" ", "")
    if "selectfloor" in pack and "themepack" in pack:
        return "themepack", "select floor theme pack"
    # 中文界面：标题是「选择3层主题卡包」（Run 726 现场文字中心 (640,118)）
    if "主题卡包" in _text_in(items, PACK_HEADER_REGION):
        return "themepack", "中文「选择N层主题卡包」标题"
    if ctx.condition(
        "sub_workflow.mirror_shop", title=shop_title, tabs=_text_in(items, SHOP_TABS_REGION),
    ):
        return "shop", "商店标题与页签"
    # Drive 页判据只是右上区域的 inferno／地狱文字兜底，商店页的饰品名「地狱蝶之梦」也落在那块区域
    # （Run 888：商店页被判成 drive，task.mirror 紧接着重调镜牢入口子流程，连续四轮撞分支上限）。
    # 商店／主题包等镜牢内页面先判定，drive 放到这里兜底，不再抢在真实页面之前返回。
    if entrance == "drive":
        return "drive", "镜牢入口判据（Drive 页文字兜底）"
    if ctx.condition("sub_workflow.mirror_pathfind", icon_assets=path_icon_assets):
        return "path", "寻路页 condition（三颗按钮＋齿轮命中≥3）"
    if CN_PATH_KEYWORD in _text_in(items, CN_PATH_REGION):
        return "path", "左上角「正在探索」寻路页文案"
    if _hit(ctx, event_assets):
        # 事件选项／结果页标题模板：素材名由 plan 传入，与各 task／event 子流程共用
        return "event", "event 选项／结果页模板"
    # 中文界面：事件选项页标题是「选项」、结果页标题是「结果」（Run 729/730 现场文字中心 (756,128)/(758,127)），
    # 英文标题模板和右下角 continue／skip 模板都不命中，不补这条会把事件页落到 unknown
    if any(word in _text_in(items, EVENT_CN_TITLE_REGION) for word in EVENT_CN_TITLE_WORDS):
        return "event", "中文事件选项／结果页标题"
    if any(
        ctx.action("observe.match_asset", asset=asset, threshold=PASS_TIER_THRESHOLD)
        for asset in PASS_TIER_ASSETS
    ):
        # 事件判定选人页：右下角可能已经变成亮色 Commence（不再是 SKIP 文案），
        # 只靠 SKIP 文字会落到 unknown；先用档次标签模板识别，交给 event 子流程继续选人／开始判定
        return "event", "skill check select"
    for asset in event_skip_assets:
        if ctx.action("observe.match_asset", asset=asset, region=EVENT_BUTTON_REGION):
            # 叙述页右下角 SKIP：普通与灰化都用模板匹配，不读 OCR 文案；
            # 依据里带上命中的素材名，日志可以直接区分普通 SKIP 与灰化 SKIP
            return "event", f"skip {asset}"
    # 事件判定结算页右下角只有 Continue（Run 659 证据 659/6）：event/result 的 Result 标题横幅不在这类帧上，
    # SKIP 模板也不命中，只剩这里能识别。判定依据与 sub_workflow.event 的结算页分支一致（按钮区 CONTINUE 文字），
    # 命中后交回 event 子流程，由它点一次 Continue 推进，本层不直接点击
    if EVENT_CONTINUE_KEYWORD in _text_in(items, EVENT_BUTTON_REGION):
        return "event", "continue 按钮"
    # 【优先级】先判 Rewards Acquired 到账弹窗：它盖在 Exploration Complete 结算页之上，
    # 不先判就会误点被盖住的 Claim Rewards。
    if ctx.condition("step.mirror_rewards_acquired", title=_text_in(items, REWARDS_ACQUIRED_REGION, raw=True)):
        return "rewards_acquired", "rewards acquired popup／中文「已获得奖励」"
    # 【优先级】再判 Pass Level Up 弹窗：同样盖在结算页之上，必须早于 exploration_complete
    if ctx.condition("step.mirror_pass_level_up", title=_text_in(items, PASS_LEVEL_UP_REGION, raw=True)):
        return "pass_level_up", "pass level up popup／中文「通行证等级提升」"
    # 【优先级】Exploration Complete 结算页排在 Rewards Acquired 之后，只在没有到账弹窗时判定
    exploration_title = _text_in(items, EXPLORATION_TITLE_REGION)
    if EXPLORATION_TITLE_KEYWORD in exploration_title or any(
        word in exploration_title for word in EXPLORATION_TITLE_KEYWORDS_ZH
    ):
        exploration_button = _text_in(items, EXPLORATION_BUTTON_REGION)
        if all(
            word in exploration_button for word in EXPLORATION_BUTTON_KEYWORDS
        ) or any(
            word in exploration_button for word in EXPLORATION_BUTTON_KEYWORDS_ZH
        ):
            return "exploration_complete", "exploration complete title + claim rewards"
    # Victory 结算页优先级最低：前面的镜牢情景都不成立时才按胜利结算页判定（中英模板都参与）
    if ctx.condition("step.mirror_victory_confirm"):
        return "victory", VICTORY_ASSET
    return "unknown", ""




# 单场镜牢共用一个有界大循环：每轮观测情景并推进一个状态。
# 实测一场三层推进（含战斗、事件、商店子流程）要 50 轮上下，Run 415 在第 50 轮才进商店、
# 子流程返回时预算已耗尽直接失败；这里把预算提高到 999，仍是有界上限（同一分支连续超过
# MAX_BRANCH_HITS 次命中依旧先报错）。
MAX_ROUNDS = 999
# 同一分支的连续命中上限：同一分支连续可执行 MAX_BRANCH_HITS 次，第 MAX_BRANCH_HITS+1 次连续命中时
# 在输入前报 workflow_branch_limit，避免在一个画面上原地空转消耗整场预算。
MAX_BRANCH_HITS = 6
# 镜牢设置页（sinners.team_presets 保存每个队伍的罪人顺序；队伍顺序只存在页面资源 team_order）
MIRROR_PAGE_ID = "mirror.settings"
# 唯一的队伍顺序配置：页面资源 team_order。页面显示、页面保存、本场选队与轮换写回都只用这一份
ORDER_RESOURCE = "team_order"
ORDER_TEAMS_KEY = "teams"
# 资源读取状态：整份缺失（读到 None，通常是页面资源目录被删除或清空）与内容非法分开记日志；
# 两种情况的兜底动作相同（按第 DEFAULT_TEAM 个队伍），但提示必须能区分，否则分不清是数据丢了还是内容写坏
ORDER_STATE_OK = "ok"
ORDER_STATE_MISSING = "missing"
ORDER_STATE_INVALID = "invalid"
# 本场实际使用的队伍序号（1 起）：进场时写入，step.mirror_team_rotate 用它核对轮换对象
TEAM_USED_KEY = "team_used"
DEFAULT_TEAM = 1
MAX_TEAMS = 40
# 本场镜牢是否已经选过出战顺序：记在 RunState.settings 的独立键下，同一 Run 内共享
RUNTIME_KEY = "mirror.runtime"
TEAM_SELECTED_KEY = "battle_team_selected"
# 战斗准备页连续读不到开始战斗／Battle 的次数：此时 Step 不按 Enter、先尝试 Clear Selection 重置，
# 本层复位出战顺序标记后下一轮重选罪人；连续超过 MAX_PREPARE_MISSES 次报错，避免重置与重选无限交替
PREPARE_MISSES_KEY = "prepare_submit_misses"
MAX_PREPARE_MISSES = 3
# 本场镜牢「队伍全灭待终止」标记：由 step.wait_battle_end 在处理全灭失败弹窗时写入
# （只在本任务传入 terminate_on_team_wipe=True 时才写），本层一旦读到就优先终止本场探索；
# 镜牢的队伍可以不全选，全灭后游戏不会自动走到 Defeat 结算，而是回到寻路页继续，
# 因此需要主动终止（齿轮 → Dungeon Progress → Forfeit）。
# 复位点：step.mirror_defeat_confirm 读到 Defeat 结算时（自己终止也会走到那里），以及回到镜牢外的页面时。
TEAM_WIPE_KEY = "team_wipe"
# 本场镜牢是否已经点选过星光：由 step.mirror_star_bonus 写入，新一场镜牢开始时复位，
# 避免上一场的记录让下一场跳过星光点选；点击会消耗星光，因此只在确认新一场开始时复位
STAR_CONFIGURED_KEY = "star_configured"
# 本场镜牢刚完成状态：由 step.mirror_exploration_complete 置位，收尾判定读取；新一场镜牢开始时复位
EXPLORATION_COMPLETE_KEY = "exploration_complete"
# 本场镜牢刚结算结果：由 step.mirror_victory_confirm 与 step.mirror_defeat_confirm 写入，
# 结算规则据此决定是否领取奖励；plan 进入 task.mirror 前刷新为 unknown，新一场镜牢开始时同样复位
LAST_RESULT_KEY = "last_result"
RESULT_UNKNOWN = "unknown"
# 本楼层商店已处理过的技能替换商品：由 step.mirror_refresh_shop_state 在主题包选择成功、开始新楼层时清空；
# 同一楼层的商店重入时保留，避免重复购买或重复取消
SHOP_SKILL_HANDLED_KEY = "shop_skill_handled"
# Server Error 弹窗（A server error has occurred. / Please try again in a moment.）是盖在所有页面之上的
# 居中模态：主循环每轮优先识别，命中立即抛 ExecutionFailure 交恢复规则 recovery.popup_server_error
# 点击 Retry，不在被盖住的业务页上继续点 Close／Leave／商品。区域按 1280x720 设计，判定时按实际客户区缩放。
SERVER_ERROR_REGION = {"x": 380, "y": 270, "width": 520, "height": 150}
SERVER_ERROR_KEYWORD = "servererror"
# 服务端维护通知（Server is under Scheduled Maintenance. / You will be able to login after 12:00 (KST)）
# 盖在所有镜牢页面之上：下层页面被压暗，但融合页标题横幅等特征仍然命中，主循环会把被盖住的业务页
# 当成当前页面反复输入（Run 639 第 99~102 轮就在融合页连点 Close，第四次撞分支上限失败）。
# 文案直接复用本轮整屏 OCR 的结果判定；维护期内点掉通知会让客户端弹出 Cannot operate the game.
# 并退回标题界面（Run 639 证据 639/12961），所以本层不输入也不空转，命中即报错交恢复规则
# recovery.popup_server_maintenance：按弹窗里的“after HH:MM (KST)”等待维护结束，多等 1 分钟再关通知。
MAINTENANCE_KEYWORD = "scheduledmaintenance"
# 无法操作通知（Cannot operate the game. / Shutting down now.）盖在融合页等业务页之上：游戏准备关闭，
# 主循环点它不会推进任何业务（Run 639 现场 639/12961 就是关掉维护通知后出现的这一帧）。
# 命中即抛 ExecutionFailure 交恢复规则 recovery.popup_cannot_operate 重启游戏，不在正要退出的画面上
# 累计 4 次 unknown 后报成误导性的分支上限。
# 中文界面的同一弹窗是「游戏无法运行。即将关闭游戏。」（Run 803 证据 803/3581：镜牢第 114~117 轮
# 连续 unknown、第四次撞分支上限失败），英文关键词在中文界面读不到，必须按中文文案兜底；
# 关键词用元组，命中任一即按同一失败码交恢复规则
CANNOT_OPERATE_KEYWORDS = ("cannotoperatethegame", "游戏无法运行", "即将关闭游戏")
# 客户端与服务端状态不同步的提示弹窗（Run 867 证据 867/1975）：
# 「This request has already been processed.」「Please restart the game to synchronize.」，下方一个 Close。
# 它压暗下层页面，但下层模板仍然命中：主循环把被盖住的楼层饰品页（Acquire E.G.O Gift）当成业务页，
# 连续四轮点卡片与 Select（第 20~23 轮）后撞分支上限，报成误导性的「连续第四次命中分支：floor_gift」。
# 点 Close 只关提示、不消除不同步，游戏自己要求重启，所以命中即抛 ExecutionFailure，
# 交恢复规则 recovery.popup_request_already_processed 重启客户端同步，不在被盖住的页面上继续输入。
# 中文界面文案本轮没有现场证据，暂只按英文文案识别（待补中文关键字）。
REQUEST_PROCESSED_KEYWORDS = (
    "thisrequesthasalreadybeenprocessed",
    "pleaserestartthegametosynchronize",
)
# 游戏标题界面（TOUCH TO START）：左下角 Clear all caches 是最独特的稳定特征（恢复规则
# recovery.title_to_main 也用同一素材）。镜牢情景只能在游戏内分派，停在标题界面（例如服务端维护
# 期间客户端退回登录前，现场 639/12961 之后就是这一页）时本任务无法推进：连续 4 轮 unknown
# 只会报出误导性的分支上限，因此这里直接报错交恢复规则 title_to_main 处理。
# 右上角 Connecting 的登录过渡仍先由 step.detect_normal_transition 处理，不在加载中途报错。
TITLE_ASSET = "restart/clear_all_caches"
# 中文界面标题界面左下角同位置是「清除所有缓存」（Run 803 现场证据 803/3610，文字中心 (257,655)），
# 英文模板 restart/clear_all_caches 带 en 标签、在中文界面不命中；重启后停在标题界面时任务会一直落到
# unknown，第 4 轮撞分支上限失败（本轮 call 29617：镜牢第 1~4 轮连续 unknown）。
# 标题判定改成「英文模板 + 中文文案」两条依据，命中任一即按标题界面报错交恢复规则。
TITLE_TEXT_KEYWORDS = ("clearallcaches", "清除所有缓存")
# 标题特征命中后先做有界宽限观察（Run 642 第 12 轮现场 642/203→642/208）：更新下载结束后
# 客户端自己重连，Connecting 消失到画面切到 Now Loading 之间约 2 秒仍只显示标题页
# （Clear all caches 在，TOUCH TO START 与 Connecting 都不在）。此时直接报错会让恢复规则
# 在同一画面上反复重入，最终被判成「同一入口反复失败」而交给人修复。宽限期内只要标题特征
# 消失或出现正常过渡就按过渡继续，整段都停在标题界面才报错交 recovery.title_to_main。
TITLE_GRACE_POLLS = 5
TITLE_GRACE_SECONDS = 1.0
# 本场镜牢是否已经进过商店并做完离开商店前的事务（技能替换等）：记在 RunState.settings 的
# mirror.runtime 里，跨 Step／失败重入都保留。True 时再判定为商店页就直接执行离开商店，不重复处理商品。
# 刷新点①：购买循环 sub_workflow.mirror_shop 完成（离开前事务做完）时置 True；
# 刷新点②：主题包选择成功后由 step.mirror_refresh_shop_state 复位为 False，新楼层的商店要重新处理事务。
SHOP_VISITED_KEY = "shop_visited"
# 商店设置的融合饰品开关（mirror.settings: shop_fuse_gifts，默认开启）：
# 关闭时购买结束后不做融合，遇到融合弹窗也只关闭它。
SHOP_FUSE_SWITCH_KEY = "shop_fuse_gifts"
# 商店设置的「饰品自维护」时点（mirror.settings: shop_gift_maintain_timing，默认融合后）：
# 融合前＝购买循环结束、融合开始前先跑一次 Sell 饰品自维护；融合后＝融合结束、离开商店前自维护。
# 两种时点共用 SELL_GIFT_MAINTAINED_KEY，同一楼层只打开一次 Sell 弹窗。
# 旧配置里的布尔键 shop_fuse_maintain_gifts 仍按兼容读取（True→融合前、False→融合后）。
SHOP_MAINTAIN_TIMING_KEY = "shop_gift_maintain_timing"
SHOP_MAINTAIN_BEFORE_FUSE = "before_fuse"
SHOP_MAINTAIN_AFTER_FUSE = "after_fuse"
SHOP_FUSE_MAINTAIN_LEGACY_KEY = "shop_fuse_maintain_gifts"


def _saved_order(ctx: RunContext) -> tuple[list[int], str]:
    """
    读取页面 team_order 资源里保存的队伍顺序，返回 (队伍顺序, 状态)。
    状态 ok 表示读到可用顺序；missing 表示资源整份不存在（读到 None）；invalid 表示资源在但内容不合形状。
    后两种都返回空顺序，由调用方分别记日志，便于区分「资源丢了」与「内容写坏」。
    """
    value = ctx.action("page_resource.read_json", page_id=MIRROR_PAGE_ID, name=ORDER_RESOURCE)
    raw = value.get(ORDER_TEAMS_KEY) if isinstance(value, dict) else None
    teams: list[int] = []
    if isinstance(raw, list):
        for item in raw:
            text = str(item).strip()
            if not text.isdigit():
                continue
            team = int(text)
            if 1 <= team <= MAX_TEAMS and team not in teams:
                teams.append(team)
    if teams:
        return teams, ORDER_STATE_OK
    if value is None:
        _create_empty_order(ctx)
        return [], ORDER_STATE_MISSING
    return [], ORDER_STATE_INVALID


def _create_empty_order(ctx: RunContext) -> None:
    """
    页面资源整份不存在时按规范空形状创建：写入会立即建立这份资源文件（数据目录不存在时由宿主一并创建），
    让资源不再停在「文件不存在」状态；具体队伍顺序仍要在镜牢设置页选好后点「确定」，由页面写入。
    """
    ctx.action(
        "page_resource.write_json",
        page_id=MIRROR_PAGE_ID,
        name=ORDER_RESOURCE,
        value={ORDER_TEAMS_KEY: []},
    )
    ctx.log(f"页面资源 {ORDER_RESOURCE} 不存在，已按空顺序创建（{ORDER_TEAMS_KEY}=[]）")


def _team_index(ctx: RunContext) -> int:
    """
    本场镜牢要用的队伍序号（1 起）：唯一来源是页面资源 team_order 的第一支。
    资源缺失或内容非法时记 warning 并按第 DEFAULT_TEAM 个队伍处理，
    不再读页面 settings 里的历史字段，也不再往 RunState 写第二份顺序。
    """
    teams, state = _saved_order(ctx)
    if not teams:
        reason = (
            f"页面资源 {ORDER_RESOURCE} 不存在（读到 None：可能是页面资源被删除或清空）"
            if state == ORDER_STATE_MISSING
            else f"页面资源 {ORDER_RESOURCE}.{ORDER_TEAMS_KEY} 内容非法"
        )
        ctx.log(
            f"{reason}，按第{DEFAULT_TEAM}个队伍处理（请在镜牢设置页重新选择队伍顺序并点「确定」）",
            level="warning",
        )
        return DEFAULT_TEAM
    team = teams[0]
    ctx.log(f"镜牢队伍：使用第{team}个队伍（当前顺序 {teams}，每场领取奖励后整份顺序轮换一格）")
    return team


def _set_team_used(ctx: RunContext, team: int) -> None:
    """记录本场镜牢实际使用的队伍序号，供 plan 在领取奖励后按它推导下一支队伍。"""
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法记录本场镜牢使用的队伍", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[TEAM_USED_KEY] = team
    settings[RUNTIME_KEY] = runtime


def _team_selected(ctx: RunContext) -> bool:
    """本场镜牢是否已经选过出战顺序；没有记录时按还没选过处理。"""
    runtime = (ctx.run_state.settings or {}).get(RUNTIME_KEY)
    return isinstance(runtime, dict) and runtime.get(TEAM_SELECTED_KEY) is True


def _set_team_selected(ctx: RunContext, selected: bool) -> None:
    """
    记录本场镜牢的出战顺序状态；新一场镜牢开始时复位为 False。
    首次写入时 RunState 里还没有这个记录，拿到的是空 dict，
    必须写回 settings 并立即赋值，否则记录不生效，下一场战斗准备仍会被当成没选过而再清空一次。
    """
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法记录本场镜牢的出战顺序状态", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[TEAM_SELECTED_KEY] = selected
    settings[RUNTIME_KEY] = runtime
    ctx.log(f"记录本场镜牢出战顺序状态 {TEAM_SELECTED_KEY}={selected}")


def _prepare_misses(ctx: RunContext) -> int:
    """本场镜牢连续在战斗准备页读不到提交按钮的次数；没有记录时按 0 处理。"""
    runtime = (ctx.run_state.settings or {}).get(RUNTIME_KEY)
    if isinstance(runtime, dict):
        value = runtime.get(PREPARE_MISSES_KEY)
        if isinstance(value, int) and value >= 0:
            return value
    return 0


def _set_prepare_misses(ctx: RunContext, value: int) -> None:
    """记录本场镜牢连续读不到提交按钮的次数；成功提交或页面变化时由本层清零。"""
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法更新战斗准备页提交失败次数", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[PREPARE_MISSES_KEY] = value
    settings[RUNTIME_KEY] = runtime


def _team_wipe_pending(ctx: RunContext) -> bool:
    """本场镜牢是否已经检测到队伍全灭、等待终止探索；没有记录时按没有全灭处理。"""
    runtime = (ctx.run_state.settings or {}).get(RUNTIME_KEY)
    return isinstance(runtime, dict) and runtime.get(TEAM_WIPE_KEY) is True


def _set_team_wipe(ctx: RunContext, pending: bool) -> None:
    """
    记录／复位本场镜牢的队伍全灭待终止标记。
    置位由 step.wait_battle_end 在执行器里完成；本层只在「镜牢已结束」的情况下复位，
    不把“结束探索”当成完成，是否已到结算页仍交给下一轮重新观察。
    """
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法更新队伍全灭待终止标记", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[TEAM_WIPE_KEY] = pending
    settings[RUNTIME_KEY] = runtime
    ctx.log(f"记录本场镜牢队伍全灭待终止标记 {TEAM_WIPE_KEY}={pending}")


def _set_star_configured(ctx: RunContext, configured: bool) -> None:
    """记录／复位本场镜牢的星光点选状态；新一场镜牢开始时复位为 False，避免跳过本场的星光点选。"""
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法更新星光点选状态", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[STAR_CONFIGURED_KEY] = configured
    settings[RUNTIME_KEY] = runtime
    ctx.log(f"记录本场镜牢星光点选状态 {STAR_CONFIGURED_KEY}={configured}")


def _set_exploration_complete(ctx: RunContext, completed: bool) -> None:
    """记录／复位本场镜牢刚完成状态；新一场镜牢开始时复位为 False，避免上一场的完成状态误触发收尾。"""
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法更新镜牢刚完成状态", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[EXPLORATION_COMPLETE_KEY] = completed
    settings[RUNTIME_KEY] = runtime
    ctx.log(f"记录本场镜牢刚完成状态 {EXPLORATION_COMPLETE_KEY}={completed}")


def _set_last_result(ctx: RunContext, value: str) -> None:
    """复位本场镜牢刚结算结果；新一场镜牢开始时置回 unknown，避免上一场的胜利／失败残留。"""
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法复位镜牢刚结算结果", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[LAST_RESULT_KEY] = value
    settings[RUNTIME_KEY] = runtime
    ctx.log(f"复位本场镜牢刚结算结果 {LAST_RESULT_KEY}={value}")


# 本次商店是否已经跑过「自维护饰品」（打开 Sell E.G.O Gift 弹窗，把还没存过的饰品存进素材库）：
# 同一楼层只跟一次，避免购买循环重入时反复开弹窗；新楼层由 step.mirror_refresh_shop_state 复位。
SELL_GIFT_MAINTAINED_KEY = "sell_gift_maintained"


def _shop_visited(ctx: RunContext) -> bool:
    """本楼层是否已经进过商店并做完离开商店前的事务；没有记录时按还没进过商店处理。"""
    runtime = (ctx.run_state.settings or {}).get(RUNTIME_KEY)
    return isinstance(runtime, dict) and runtime.get(SHOP_VISITED_KEY) is True


def _set_shop_visited(ctx: RunContext, visited: bool) -> None:
    """
    记录本楼层是否已进过商店并做完离开商店前的事务（含义同 SHOP_VISITED_KEY）。
    刷新点：购买循环 sub_workflow.mirror_shop 结束时置 True，之后再判定为商店页就直接离开；
    复位为 False 由 step.mirror_refresh_shop_state 在主题包选择成功后统一执行。
    """
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法更新本场镜牢已进过商店标记", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[SHOP_VISITED_KEY] = visited
    settings[RUNTIME_KEY] = runtime
    ctx.log(f"记录本楼层已进过商店标记 {SHOP_VISITED_KEY}={visited}")


def _sell_gift_maintained(ctx: RunContext) -> bool:
    """本次商店是否已经跑过饰品自维护；没有记录时按还没跑过处理。"""
    runtime = (ctx.run_state.settings or {}).get(RUNTIME_KEY)
    return isinstance(runtime, dict) and runtime.get(SELL_GIFT_MAINTAINED_KEY) is True


def _set_sell_gift_maintained(ctx: RunContext, maintained: bool) -> None:
    """
    记录本次商店是否已跑过饰品自维护（含义同 SELL_GIFT_MAINTAINED_KEY）。
    购买循环与融合结束后、离开商店前置 True，之后同一楼层重入商店不再重复开 Sell E.G.O Gift 弹窗；
    新楼层由 step.mirror_refresh_shop_state 复位为 False。
    """
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法更新饰品自维护标记", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[SELL_GIFT_MAINTAINED_KEY] = maintained
    settings[RUNTIME_KEY] = runtime
    ctx.log(f"记录本次商店饰品自维护标记 {SELL_GIFT_MAINTAINED_KEY}={maintained}")


# 本次商店是否已经跑过融合（Fuse Gifts）：购买循环结束后跑一次，完成后置 True；
# 中途失败/被打断时保持 False，下一轮按 shop_fuse 或商店分支继续；新楼层由
# step.mirror_refresh_shop_state 复位为 False。
SHOP_FUSED_KEY = "shop_fused"


def _shop_fused(ctx: RunContext) -> bool:
    """本楼层商店是否已经跑过融合；没有记录时按还没跑过处理。"""
    runtime = (ctx.run_state.settings or {}).get(RUNTIME_KEY)
    return isinstance(runtime, dict) and runtime.get(SHOP_FUSED_KEY) is True


def _set_shop_fused(ctx: RunContext, fused: bool) -> None:
    """记录本楼层商店是否已跑过融合（含义同 SHOP_FUSED_KEY）；新楼层由刷新步骤复位。"""
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法更新商店融合标记", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[SHOP_FUSED_KEY] = fused
    settings[RUNTIME_KEY] = runtime
    ctx.log(f"记录本楼层商店融合标记 {SHOP_FUSED_KEY}={fused}")


def _shop_fuse_enabled(ctx: RunContext) -> bool:
    """读取镜牢设置页「商店设置」的融合饰品开关；缺失或非布尔值时按开启处理。"""
    page = (ctx.run_state.settings or {}).get(MIRROR_PAGE_ID)
    raw = page.get(SHOP_FUSE_SWITCH_KEY) if isinstance(page, dict) else None
    return raw if isinstance(raw, bool) else True


def _shop_maintain_timing(ctx: RunContext) -> str:
    """读取镜牢设置页「商店设置」的「饰品自维护」时点：融合前／融合后。

    新键 shop_gift_maintain_timing 优先；缺失或不是已知取值时回退旧开关
    shop_fuse_maintain_gifts（True→融合前、False→融合后）；两者都没有时按融合后处理
    （与旧版默认一致：只在融合结束后、离开商店前自维护一次）。
    """
    page = (ctx.run_state.settings or {}).get(MIRROR_PAGE_ID)
    if not isinstance(page, dict):
        return SHOP_MAINTAIN_AFTER_FUSE
    raw = page.get(SHOP_MAINTAIN_TIMING_KEY)
    value = str(raw or "").strip().casefold()
    if value in (SHOP_MAINTAIN_BEFORE_FUSE, SHOP_MAINTAIN_AFTER_FUSE):
        return value
    legacy = page.get(SHOP_FUSE_MAINTAIN_LEGACY_KEY)
    if isinstance(legacy, bool):
        return SHOP_MAINTAIN_BEFORE_FUSE if legacy else SHOP_MAINTAIN_AFTER_FUSE
    if raw is not None:
        ctx.log(
            f"商店设置的饰品自维护时点 {raw!r} 不是已知取值，按融合后处理",
            level="warning",
        )
    return SHOP_MAINTAIN_AFTER_FUSE






# 标题界面（TOUCH TO START）不在 mirror 的处理范围内：本层不再自行点击屏幕中间，
# 也不再在标题分支里判断下载询问弹窗，命中即抛 ExecutionFailure，
# 交恢复规则 recovery.title_to_main（点击屏幕中间进入游戏）与标题界面上的弹窗规则
# （recovery.popup_download_notice、popup_failed_login_steam、popup_server_error 等）处理；
# 恢复完成后由外层按新帧重入本任务重新观察，本层不承担「重启→标题→推进」的职责。


@task_workflow
def execute(
    ctx: RunContext,
    *,
    battle_assets: list[str],
    path_train_asset: str,
    path_icon_assets: list[str],
    event_choices_asset: str,
    event_result_asset: str,
    event_skip_asset: str,
    event_grey_skip_asset: str,
    gift_get_asset: str,
) -> dict[str, str]:
    """优先等待正常过渡，再有界分派；停在标题界面时只报错交恢复规则，不自行点击，
    同一分支连续超过 MAX_BRANCH_HITS 次命中或总预算耗尽时失败。"""
    # 本场要用的队伍：直接取队伍顺序的第一支（真实轮换后的顺序），进场时算一次，本场中途重入不变
    team = _team_index(ctx)
    _set_team_used(ctx, team)
    ctx.log(f"task.mirror 开始：使用第{team}个队伍")
    # 战斗、事件与寻路标识都由 plan 统一定义后传入：本层只用它们做情景分派，不再维护自己的素材表
    event_assets = [event_choices_asset, event_result_asset]
    event_skip_assets = [event_skip_asset, event_grey_skip_asset]
    # 镜牢入口队伍页分两轮推进：先按设置页的队伍序号点中左侧列表行 → 再点 Confirm
    entry_team_clicked = False
    # 队伍列表是否已用拖拽拉回顶部：与点击选队分开，每次重新进入队伍页时先做一遍上划
    team_list_reset = False
    previous_branch = ""
    consecutive_hits = 0
    # 主界面日常事项（邮件领取／体力转换）在本次任务调用里的记录：
    # 邮件每次进入本任务只查一次；体力转换失败后本次任务不再重试，避免在同一画面上反复点击
    mail_checked = False
    stamina_convert_blocked = False

    def hit(branch: str) -> None:
        """同一分支可连续执行 MAX_BRANCH_HITS 次，超过时在输入前报错。"""
        nonlocal previous_branch, consecutive_hits
        consecutive_hits = consecutive_hits + 1 if branch == previous_branch else 1
        previous_branch = branch
        if consecutive_hits > MAX_BRANCH_HITS:
            raise ExecutionFailure(
                "workflow_branch_limit",
                f"连续第{MAX_BRANCH_HITS + 1}次命中分支：{branch}",
            )

    for round_index in range(1, MAX_ROUNDS + 1):
        meta = ctx.action("observe.capture_screen")
        # 情景判定前只做一次整屏 OCR：所有区域文案判据都从这份条目里按区域过滤，
        # 不再对同一帧分别裁切识别（未知页的 Server Error 兜底也复用同一份结果）
        items = _screen_items(ctx)
        ocr = ocr_condition_args({"items": items})
        # 【最高优先级】Server Error 弹窗盖住过渡提示和所有业务页，只有恢复规则点 Retry 才能消除：
        # 先于正常过渡、收尾与页面分派识别，命中立即抛 ExecutionFailure 进入恢复，
        # 不在被盖住的页面上继续点 Close／Leave／商品，也不把它当成未知页面累计无效轮
        if SERVER_ERROR_KEYWORD in _text_in(items, _scaled(meta, SERVER_ERROR_REGION)):
            _raise_server_error(ctx)
        # 【高优先级】服务端维护通知盖住所有业务页：维护期内点掉它只会让客户端弹出
        # Cannot operate the game. 并退回标题界面（Run 639 证据 639/12961），所以本层不输入、不空转，
        # 直接交恢复规则 recovery.popup_server_maintenance：按弹窗里的“after HH:MM (KST)”等待维护结束，
        # 多等 1 分钟再关通知，然后重新进入本任务
        if MAINTENANCE_KEYWORD in _all_text(items):
            ctx.log(
                f"第{round_index}轮：检测到服务端维护通知，交恢复规则 "
                f"recovery.popup_server_maintenance 等待维护结束后重试",
                level="error",
                screenshot=True,
            )
            raise ExecutionFailure(
                "server_maintenance", "服务端维护通知仍在，交恢复规则等待维护结束后重试"
            )
        # 【高优先级】Cannot operate the game.／Shutting down now.：游戏准备关闭，点它没有任何推进作用，
        # 命中即交恢复规则重启游戏，不把正要退出的画面当成未知页空转
        cannot_operate_text = _all_text(items)
        if any(word in cannot_operate_text for word in CANNOT_OPERATE_KEYWORDS):
            ctx.log(
                f"第{round_index}轮：检测到 Cannot operate the game 弹窗（游戏准备关闭），"
                f"交恢复规则 recovery.popup_cannot_operate 处理",
                level="error",
                screenshot=True,
            )
            raise ExecutionFailure("game_cannot_operate", "检测到 Cannot operate the game 弹窗，游戏准备关闭")
        # 【高优先级】客户端与服务端状态不同步的提示弹窗同样盖在业务页之上：只能靠重启客户端同步，
        # 点 Close 不会消除不同步。这里复用本轮整屏 OCR 的结果判定，命中立即交恢复规则重启，
        # 不在被盖住的楼层饰品页上反复点卡片与 Select，也不把它累计成无效的 floor_gift 分支
        if any(word in cannot_operate_text for word in REQUEST_PROCESSED_KEYWORDS):
            ctx.log(
                f"第{round_index}轮：检测到 This request has already been processed 弹窗"
                f"（客户端与服务端不同步），交恢复规则 "
                f"recovery.popup_request_already_processed 重启客户端同步后重试",
                level="error",
                screenshot=True,
            )
            raise ExecutionFailure(
                "client_request_already_processed",
                "检测到 This request has already been processed 弹窗，客户端需重启同步",
            )
        # 【优先级】正常加载／联网过渡先于业务分派：Run 637 里确认 Enter 后客户端进入 CONNECTING，
        # 入口页模板与右上角信息栏仍在，业务分支会继续命中并对同一画面重复输入，第 4 次撞上分支上限。
        # 这里复用本轮整屏 OCR（文字＋中心点），不再让检测 Step 重复识别；只清零同一分支的连续计数，
        # 不重置总轮次预算。
        if ctx.condition(
            "step.wait_normal_transition",
            width=meta["width"],
            height=meta["height"],
            **ocr,
        ):
            previous_branch = ""
            consecutive_hits = 0
            ctx.call("step.wait_normal_transition")
            continue
        # 标题界面（TOUCH TO START）不是镜牢情景，也不在 mirror 的处理范围内：本层不点击屏幕中间、
        # 不判断标题界面上的下载询问弹窗，只保留有界宽限观察（仅观察，用于排除登录过渡尾帧，
        # Run 642 第 12 轮）；整段宽限都仍在标题界面时直接抛 ExecutionFailure，
        # 交恢复规则 recovery.title_to_main 与标题界面上的弹窗规则处理，恢复后由外层重入本任务
        if _title_screen(ctx, items):
            if _title_persists(ctx):
                ctx.log(
                    f"第{round_index}轮：检测到游戏停在标题界面（TOUCH TO START），不在镜牢内；"
                    "本任务不自行点击，直接报错交恢复规则"
                    "（recovery.title_to_main 与标题界面弹窗规则）处理",
                    level="error",
                    screenshot=True,
                )
                raise ExecutionFailure(
                    "mirror_game_not_started", "游戏停在标题界面（TOUCH TO START），不在镜牢内"
                )
            previous_branch = ""
            consecutive_hits = 0
            ctx.log(
                f"第{round_index}轮：标题特征只出现在登录过渡的尾帧，游戏已自行离开标题界面，"
                "回到循环顶部重新观测"
            )
            continue
        # 收尾判定放在最前面：本场镜牢领奖完成后重新回到主界面，直接结束整个 mirror 任务
        finished = ctx.condition("step.mirror_finished")
        if finished["completed"]:
            ctx.log(f"镜牢收尾：{finished}")
            return {"status": "finished", "page": str(finished.get("page", "main"))}
        shop_title = _text_in(items, _scaled(meta, SHOP_TITLE_REGION), raw=True)
        page, evidence = _pick(
            ctx,
            items,
            battle_assets,
            path_train_asset,
            path_icon_assets,
            event_assets,
            event_skip_assets,
            shop_title,
            ctx.condition("sub_workflow.mirror_enter", **ocr),
        )
        ctx.log(f"镜牢第{round_index}轮：{page}，依据 {evidence}")
        # 【队伍全灭】镜牢的队伍可以不全选，本场队伍全灭后游戏不会自动走到 Defeat 结算：
        # 全灭失败弹窗按 Accept results 接受结果后回到寻路页继续，带着已经全灭的队伍重新进战斗。
        # 这里读到 step.wait_battle_end 记下的全灭标记后，优先在寻路页终止本场探索
        # （齿轮 → Dungeon Progress → Forfeit），由游戏自己给出 Defeat 结算；
        # 结算页、放弃奖励与收尾仍走既有分支，不在本层另写一套。
        # 标记复位：step.mirror_defeat_confirm 读到 Defeat 结算时复位；如果标记还在但已经回到镜牢外的
        # 页面（本场探索已结束），也在这里复位，避免下一场被误当成需要终止。
        if _team_wipe_pending(ctx):
            popup_open = "dungeonprogress" in _all_text(items)
            if page == "path" or popup_open:
                hit("sub_workflow.mirror_forfeit")
                ctx.log(
                    f"第{round_index}轮：本场队伍已全灭（{TEAM_WIPE_KEY}=True），不再继续推进寻路，"
                    "改为终止本场镜牢探索（Dungeon Progress → Forfeit）",
                    level="warning",
                )
                ctx.call("sub_workflow.mirror_forfeit")
                continue
            if page in ("main", "drive", "entry", "reward", "progress", "confirm"):
                ctx.log(
                    f"第{round_index}轮：全灭标记还在，但当前已在镜牢外的 {page} 页面，"
                    "说明本场探索已经结束，复位全灭标记后按原流程分派",
                    level="warning",
                )
                _set_team_wipe(ctx, False)
        # 居中区域漏识别时的兜底：未知页面再整屏确认一次 Server Error，
        # 否则只会累计无效轮，等三次耗尽才进恢复，期间还可能在被盖住的页面上误点
        if page == "unknown" and _server_error_fullscreen(items):
            _raise_server_error(ctx)
        if page != "team":
            entry_team_clicked = False
            team_list_reset = False
        # 【主界面日常事项】只靠 plan 开头的 task.daily_chores 不够：那一帧若还没到 Window 主界面
        # （Run 984 现场：刚由 recovery.game_window 启动游戏，画面仍是 PROJECT MOON 启动 Logo），
        # 它按 out_of_scope 零输入交回，整轮 Run 不再补做，邮件与体力转换都没有机会执行。
        # 镜牢任务经常回到主界面，这里用同一套实现补做两件事：
        # 邮件直接用 sub_workflow.mail_claim.condition（信封红点，与 task.daily_chores 同一判据）；
        # 体力直接用 sub_workflow.stamina_convert.condition（内部复用只读 step.check_stamina_overflow：
        # 读数可采信、超过溢出阈值、脑啡肽模块未满），条件成立才调一次 sub_workflow.stamina_convert。
        # 两件都是辅助事项：本层不因未完成而改变镜牢分派，只把结果记入日志；邮件本任务只查一次，
        # 体力转换未完成时本任务不再重试，避免在同一画面上反复点击或撞分支上限。
        # 组件内不能捕获异常，子流程自身的 ExecutionFailure 仍按本层既有约定向外传播，
        # 由执行器与恢复规则处理。
        if page == "main":
            if not mail_checked:
                mail_checked = True
                if ctx.condition(
                    "sub_workflow.mail_claim",
                    width=int(meta["width"]),
                    height=int(meta["height"]),
                ):
                    hit("sub_workflow.mail_claim")
                    ctx.log(f"第{round_index}轮：主界面信封按钮右上角出现红点，进入邮件领取")
                    mail = ctx.call("sub_workflow.mail_claim") or {}
                    ctx.log(f"第{round_index}轮：邮件领取结果 {mail}")
                    # 邮件页会盖住主界面，回到循环顶部重新截图后再判断体力
                    previous_branch = ""
                    consecutive_hits = 0
                    continue
                ctx.log(f"第{round_index}轮：主界面信封按钮没有红点，跳过邮件领取")
            # 是否需要转换由 sub_workflow.stamina_convert.condition 判定：内部复用只读的
            # step.check_stamina_overflow（读数可采信、超过溢出阈值、脑啡肽模块未满），
            # 传入本帧 OCR 不额外截图；条件不成立时只记一条调试日志，不在主界面空转
            if not stamina_convert_blocked:
                if ctx.condition("sub_workflow.stamina_convert", **ocr):
                    hit("sub_workflow.stamina_convert")
                    ctx.log(
                        f"第{round_index}轮：体力满足转换条件（超过溢出阈值且脑啡肽模块未满），"
                        "执行一次体力转换"
                    )
                    converted = ctx.call("sub_workflow.stamina_convert") or {}
                    ctx.log(f"第{round_index}轮：体力转换结果 {converted}")
                    if str(converted.get("completed")).casefold() != "true":
                        stamina_convert_blocked = True
                        ctx.log(
                            f"第{round_index}轮：体力转换未完成（{converted.get('reason')}）；"
                            "本次镜牢任务不再重试，继续镜牢流程",
                            level="warning",
                            screenshot=True,
                        )
                    # 转换后画面会回到主界面，回到循环顶部重新截图后再继续入口流程
                    previous_branch = ""
                    consecutive_hits = 0
                    continue
                ctx.log(
                    f"第{round_index}轮：主界面不满足体力转换条件"
                    "（未超阈值／模块已满／读数不可采信），跳过",
                    level="debug",
                )
        if page in ("main", "drive", "entry", "reward", "progress", "confirm"):
            hit("sub_workflow.mirror_enter")
            ctx.call("sub_workflow.mirror_enter")
        elif page == "team":
            _set_team_selected(ctx, False)
            # 新一场镜牢开始：复位上一场的刚完成状态、刚结算结果与星光点选记录
            _set_exploration_complete(ctx, False)
            _set_last_result(ctx, RESULT_UNKNOWN)
            _set_star_configured(ctx, False)
            if not team_list_reset:
                # 上划阶段：只用拖拽把列表拉回顶部，每次拖拽后由子流程截图并做一次通用等待检测；
                # 与下面的点击阶段分开，避免拖拽途中的突发弹窗干扰选队
                hit("sub_workflow.team_list_drag_top")
                reset = ctx.call("sub_workflow.team_list_drag_top") or {}
                ctx.log(f"队伍列表上划结果：{reset}")
                if str(reset.get("completed")) == "true":
                    team_list_reset = True
                continue
            if not entry_team_clicked:
                # 点击阶段：先对点击前的一帧再做一次通用等待检测，弹窗未清就不要点队伍行
                click_meta = ctx.action("observe.capture_screen")
                if ctx.condition(
                    "step.wait_normal_transition",
                    width=int(click_meta["width"]),
                    height=int(click_meta["height"]),
                ):
                    previous_branch = ""
                    consecutive_hits = 0
                    ctx.call("step.wait_normal_transition")
                    continue
                # 该页左侧是同一种可选队伍列表，选中哪一行整场镜牢就用哪个队伍；
                # 不先点中目标队伍时 Confirm 只会沿用游戏里上一次选中的队伍
                hit("step.select_team_by_index")
                ctx.call("step.select_team_by_index", team_index=team)
                entry_team_clicked = True
            else:
                hit("step.mirror_confirm_team")
                ctx.call("step.mirror_confirm_team")
        elif page in ("star", "star_confirm"):
            _set_team_selected(ctx, False)
            # star_confirm 是 star 页 Enter 后的确认弹窗：同一步骤的弹窗分支只点一次固定坐标确认
            # （不再识别弹窗文字），点完由下一轮重新观察是否已进入饰品选择页
            hit("step.mirror_star_bonus")
            ctx.call("step.mirror_star_bonus")
        elif page == "weekly_reset":
            # 每周记录重置通知：只点一次 Cancel 留在当前探索，不点 Confirm（会离开本次探索转到 Window）；
            # 通知是否已关闭由下一轮重新观察
            hit("step.mirror_weekly_reset_cancel")
            ctx.call("step.mirror_weekly_reset_cancel")
        elif page == "gift":
            hit("sub_workflow.mirror_gift_select")
            ctx.call("sub_workflow.mirror_gift_select")
        elif page == "gift_search":
            # 饰品搜索页（ActivateGiftSearch 开启时出现）：按开发者要求完全不做挑选，
            # 只点一次右下角 Refuse Gift，再对出现的确认弹窗点一次 Confirm 退出；
            # 后续页面（饰品选择页／主题包页等）由下一轮重新观察后分派，本层不猜落点
            hit("step.mirror_gift_search_refuse")
            refused = ctx.call("step.mirror_gift_search_refuse") or {}
            ctx.log(
                f"饰品搜索页处理结果：{refused.get('action')}"
                f"（弹窗 {refused.get('popup')}）"
            )
        elif page in ("floor_gift", "gift_get"):
            # gift_get 的 E.G.O Gift GET! 弹窗同样由 floor_gift Step 的入口分支按 Enter 确认
            hit(page)
            ctx.call("step.mirror_floor_gift_select")
        elif page == "themepack":
            # 情景名 themepack：SELECT FLOOR n THEME PACK 主题包选择页（原情景名 left）
            # 收录与选择都交给主题包子流程：先等 2 秒让页面动画结束，把没收录的主题包按弹窗标题
            # 裁成 mirror/theme_pack/<名字>（新收录按默认选择等级处理），再按 优先 → 默认 → 尽量不选
            # 的偏好下拉选择；没有优先选择时先点一次右上角 Refresh 重掷，再收录、再按同一顺序选。
            hit("sub_workflow.mirror_theme_pack")
            selected = ctx.call("sub_workflow.mirror_theme_pack") or {}
            ctx.log(
                f"主题包选择结果：{selected.get('reason')}"
                f"（page={selected.get('page')}，completed={selected.get('completed')}）"
            )
            # 主题包下拉即开始新楼层探索：紧接着按新楼层刷新一次商店运行时记录（不读其返回）
            hit("step.mirror_refresh_shop_state")
            ctx.call("step.mirror_refresh_shop_state")
        elif page == "shop_info":
            # 只读的 E.G.O Gift Info 弹窗：交饰品 Step 点一次 Confirm 关掉，落点由下一轮重新观察
            hit("step.mirror_shop_gift_pick")
            ctx.call("step.mirror_shop_gift_pick")
        elif page == "shop":
            locale = _shop_locale(shop_title, items)
            runtime = ctx.run_state.settings.setdefault("mirror.runtime", {})
            if not isinstance(runtime, dict):
                runtime = {}
                ctx.run_state.settings["mirror.runtime"] = runtime
            if locale:
                runtime["shop_gift_language"] = locale
                ctx.log(
                    f"商店界面语言判为 {locale}，饰品名称池用 mirror/gift/_names/{locale}"
                )
            else:
                # 标题与页签都读不到可区分文字：不自作猜测，也不删已有记录之外的东西，
                # 宁可让本楼层跳过饰品自维护与饰品购买，也不要拿错语言的名称池去匹配
                runtime.pop("shop_gift_language", None)
                ctx.log(
                    "商店界面语言无法确定（左上角标题与左下页签都没有可区分的文字），"
                    "本楼层不做饰品自维护与饰品购买",
                    level="warning",
                )
            if _shop_visited(ctx):
                # 本楼层已经在商店做过离开前的事务：不再重复处理商品，直接执行离开商店
                ctx.log(f"本楼层已进过商店（{SHOP_VISITED_KEY}=True），直接执行离开商店")
                hit("step.mirror_shop_leave")

                ctx.call("step.mirror_shop_leave")
            else:
                # 购买循环：技能替换有要的就买，买不到要的罪人就普通 Refresh 重掷商品；
                # 停止条件由子流程观察 Cost、阈值与 Purchased 商品后返回 completed
                hit("sub_workflow.mirror_shop")
                shop = ctx.call("sub_workflow.mirror_shop")
                if shop["completed"]:
                    # 开发者要求：商店设置「饰品自维护」选「融合前」时，融合开始前先跑一次 Sell 自维护；
                    # 选「融合后」时保持原流程，等融合结束、离开商店前再自维护。
                    # 与离开商店前的自维护共用 SELL_GIFT_MAINTAINED_KEY，同一楼层只跑一次；
                    # 自维护失败只记结果，不阻止融合（融合页异常会由融合子流程自己返回 completed=False）。
                    maintain_timing = _shop_maintain_timing(ctx)
                    ctx.log(
                        "商店设置的饰品自维护时点："
                        + (
                            "融合前"
                            if maintain_timing == SHOP_MAINTAIN_BEFORE_FUSE
                            else "融合后"
                        )
                    )
                    if (
                        maintain_timing == SHOP_MAINTAIN_BEFORE_FUSE
                        and not _shop_fused(ctx)
                        and _shop_fuse_enabled(ctx)
                        and not _sell_gift_maintained(ctx)
                    ):
                        _set_sell_gift_maintained(ctx, True)
                        ctx.log("融合前饰品自维护：按 0.9 匹配模板，补齐当前语言名称及缺失的图片")
                        before_fuse = ctx.call("sub_workflow.mirror_sell_gift_maintain") or {}
                        ctx.log(
                            f"融合前自维护结束：{before_fuse.get('reason')}"
                            f"（写入素材 {before_fuse.get('saved')} 张、涉及 {before_fuse.get('distinct')} 个饰品名、"
                            f"跳过 {before_fuse.get('skipped')}、空格 {before_fuse.get('empty')}、"
                            f"暗角标跳过 {before_fuse.get('dark')}、高光角标跳过 {before_fuse.get('highlight')}、"
                            f"屏数 {before_fuse.get('screens')}；写入数不是图鉴新增饰品数）"
                        )
                    # 购买循环结束后先做融合（Fuse Gifts，位置在购买循环后面）：
                    # 现成融合优先，否则点本队购买流派之外的耗材；融合页由子流程自己关闭。
                    if not _shop_fused(ctx) and not _shop_fuse_enabled(ctx):
                        # 融合开关关闭：跳过融合并记为已跑过，本楼层不再重复判断；
                        # 后续饰品自维护与离开商店照旧执行
                        ctx.log("商店设置的融合饰品已关闭，跳过购买结束后的融合，继续饰品自维护与离开商店")
                        _set_shop_fused(ctx, True)
                    if not _shop_fused(ctx):
                        hit("sub_workflow.mirror_shop_fuse")
                        fused = ctx.call("sub_workflow.mirror_shop_fuse") or {}
                        ctx.log(
                            f"融合结果：{fused.get('reason')}（成功融合 {fused.get('fused')} 次、"
                            f"耗材名单 {fused.get('consumables')} 件、关闭 {fused.get('closed')}）"
                        )
                        if not fused.get("completed"):
                            # 融合页/商店页异常：本轮不继续自维护与离开，下一轮重新观察后再处理
                            ctx.log(
                                "融合没有完成，本轮不做饰品自维护与离开商店，交下一轮重新观察",
                                level="warning",
                                screenshot=True,
                            )
                            continue
                        # 融合子流程已整轮跑过（无论成功融合几次）就记为已跑过：
                        # 即使弹窗没关掉，下一轮也只关闭弹窗，不会重复消耗礼物
                        _set_shop_fused(ctx, True)
                        if str(fused.get("closed") or "") == "still_open":
                            ctx.log(
                                "融合弹窗没有关掉，本轮不做饰品自维护与离开商店，"
                                "下一轮按 shop_fuse 继续关闭",
                                level="warning",
                                screenshot=True,
                            )
                            continue
                    # 离开商店前用当前语言补名或收录图片；只点选详情。
                    # 时点为「融合前」时这一步通常已经跑过（同一楼层只跑一次）；
                    # 融合开关关闭或融合未执行时仍在这里补上一次自维护。
                    if not _sell_gift_maintained(ctx):
                        _set_sell_gift_maintained(ctx, True)
                        ctx.log(
                            "离开商店前自维护（饰品自维护时点 "
                            f"{maintain_timing}）：按 0.9 匹配模板，补齐当前语言名称及缺失的图片"
                        )
                        maintained = ctx.call("sub_workflow.mirror_sell_gift_maintain") or {}
                        ctx.log(
                            f"自维护饰品结束：{maintained.get('reason')}"
                            f"（写入素材 {maintained.get('saved')} 张、涉及 {maintained.get('distinct')} 个饰品名、"
                            f"跳过 {maintained.get('skipped')}、空格 {maintained.get('empty')}、"
                            f"暗角标跳过 {maintained.get('dark')}、高光角标跳过 {maintained.get('highlight')}、"
                            f"屏数 {maintained.get('screens')}；写入数不是图鉴新增饰品数）"
                        )
                    # 购买阶段已结束：立即记进 RunState，离开失败重入时直接离开，不再花 Cost
                    _set_shop_visited(ctx, True)
                    hit("step.mirror_shop_leave")

                    ctx.call("step.mirror_shop_leave")
        elif page == "shop_fuse":
            # 融合弹窗（或 Fusion - Keyword Selection 弹窗）开着：交融合子流程继续推进或关闭；
            # 本楼层商店事务已做完或融合已跑过时只关闭弹窗，不重复购买/融合
            if _shop_visited(ctx) or _shop_fused(ctx) or not _shop_fuse_enabled(ctx):
                hit("step.mirror_shop_fuse_close")
                ctx.call("step.mirror_shop_fuse_close")
            else:
                hit("sub_workflow.mirror_shop_fuse")
                ctx.call("sub_workflow.mirror_shop_fuse")
        elif page == "shop_skill":
            # 技能替换弹窗已经打开：本楼层已做过商店事务就只处理弹窗，否则回到购买循环
            if _shop_visited(ctx):
                hit("step.mirror_shop_skill_replace")
                ctx.call("step.mirror_shop_skill_replace")
            else:
                hit("sub_workflow.mirror_shop")
                ctx.call("sub_workflow.mirror_shop")
        elif page == "reward_card":
            hit("sub_workflow.mirror_reward_card")
            ctx.call("sub_workflow.mirror_reward_card")
        elif page == "path":
            hit("sub_workflow.mirror_pathfind")
            pathfind = ctx.call("sub_workflow.mirror_pathfind")
            if pathfind.get("page") == "exit":
                # 找不到火车头：不判「不在寻路页」，统一退出镜牢（To Window）回主界面，
                # 之后由入口分支（main/drive/entry）重新进入镜牢，换一张新地图继续
                ctx.log("寻路流程找不到火车头，执行退出镜牢（To Window）流程，之后由入口分支重新进入")
                ctx.call("sub_workflow.mirror_exit")
        elif page == "event":
            # event 处理是通用的：镜牢与 Luxcavation 共用同一个子流程，用 entry 标明本任务是 mirror 入口，
            # 子流程据此在事件结束后把寻路页／奖励卡片页／楼层饰品页／E.G.O Gift GET! 到手弹窗（gift_get_asset）
            # 当退出信号交回本层，由本层的 gift_get 分支按 Enter 确认弹窗
            hit("sub_workflow.event")
            ctx.call(
                "sub_workflow.event",
                entry="mirror",
                event_choices_asset=event_choices_asset,
                event_result_asset=event_result_asset,
                event_skip_asset=event_skip_asset,
                event_grey_skip_asset=event_grey_skip_asset,
                path_train_asset=path_train_asset,
                gift_get_asset=gift_get_asset,
            )
        elif page == "prepare":
            # 【页面区分】局内战斗准备页左侧只有本场这一张 Preset 卡，没有 TEAMS 队伍列表（Run 380）：
            # 本场队伍在进镜牢前的队伍页（page == "team"）已经选定，这里不能再用 step.select_team_by_index，
            # 否则会把战斗准备页当成队伍选择页去滚列表、按行点击。这里只按配置重排出战顺序，再确认出战。
            # 两项都是动作 Step：是否生效由下一轮重新观察后分流
            if not _team_selected(ctx):
                hit("step.select_team_sinners")
                ctx.call("step.select_team_sinners", team_index=team, first_clear_selection=True)
                _set_team_selected(ctx, True)
            else:
                hit("step.confirm_team_battle")
                confirmed = ctx.call("step.confirm_team_battle") or {}
                ctx.log(f"战斗准备页提交结果：{confirmed}")
                reason = str(confirmed.get("reason") or "")
                if str(confirmed.get("submitted")) == "true":
                    _set_prepare_misses(ctx, 0)
                elif reason == "submit_text_unreadable":
                    misses = _prepare_misses(ctx) + 1
                    _set_prepare_misses(ctx, misses)
                    ctx.log(
                        f"战斗准备页未读到开始战斗／Battle（第{misses}次）：不按 Enter；"
                        "Step 已尝试 Clear Selection 重置，下一轮按队伍配置重新选择罪人顺序",
                        level="warning",
                    )
                    if misses >= MAX_PREPARE_MISSES:
                        raise ExecutionFailure(
                            "prepare_submit_unreadable",
                            f"连续{misses}次在战斗准备页读不到开始战斗／Battle，重置选择后仍无法提交",
                        )
                    _set_team_selected(ctx, False)
                else:
                    ctx.log(f"战斗准备页未提交（{reason}），本轮不动作，交下一轮重新观察")
        elif page == "battle":
            hit("sub_workflow.battle_till_end")
            ctx.call(
                "sub_workflow.battle_till_end",
                battle_assets=battle_assets,
                path_asset=path_train_asset,
                event_assets=event_assets,
                event_skip_assets=event_skip_assets,
                terminate_on_team_wipe=True,
            )
        elif page == "victory":
            # 胜利结算页：只点一次右下角 Confirm 并写 last_result，落点由下一轮重新观察
            hit("step.mirror_victory_confirm")
            ctx.call("step.mirror_victory_confirm")
        elif page == "defeat":
            # 失败结算页：同样只点一次右下角 Confirm 并写 last_result
            hit("step.mirror_defeat_confirm")
            ctx.call("step.mirror_defeat_confirm")
        elif page == "rewards_acquired":
            # 到账弹窗：点一次 Confirm 关闭，分派优先级在 _pick 中已高于 exploration_complete
            hit("step.mirror_rewards_acquired")
            ctx.call("step.mirror_rewards_acquired")
        elif page == "pass_level_up":
            # Battle Pass 升级弹窗：同样点一次 Confirm 关闭
            hit("step.mirror_pass_level_up")
            ctx.call("step.mirror_pass_level_up")
        elif page == "exploration_complete":
            # 结算页：按 reward_rules 与刚结算结果选择领取或放弃（子流程返回契约不变）
            hit("sub_workflow.mirror_reward_settlement")
            ctx.call("sub_workflow.mirror_reward_settlement")
        else:
            hit("unknown")
            ctx.log(f"第{round_index}轮：未识别到可推进的镜牢情景，等待后重新观察")
            ctx.action("observe.wait", seconds=1.0)
    raise ExecutionFailure("workflow_rounds_exhausted", "总推进预算耗尽，未完成当前流程")
