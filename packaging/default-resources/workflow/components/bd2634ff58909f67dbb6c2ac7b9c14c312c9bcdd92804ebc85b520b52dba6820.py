"""镜牢商店融合子流程：购买循环结束后执行一次 Fuse Gifts。

融合耗材名单（开发者要求）：取「饰品配置 shop_gifts.preferences」里的 mirror/gift/<流派>/<名字> 条目
（键就是素材逻辑名），流派只取素材目录段、名字只取目录名，条目里没有名称标签；这份配置由页面每次按
素材目录重建，手工直接加进素材库的饰品也在里面（饰品图鉴资源已退役，不再读它）。
名单按三步算（开发者要求）：① 先按「商店购买饰品流派」（队伍配置 teams[].shop_keywords，缺该键时与
商店购买逻辑一致退回 gift_keyword）排除整个流派的饰品，不再按队伍自己的初始流派做任何额外排除；
② 再排除「饰品配置」里设为「优先获取」（preferences=prefer）的饰品，保证它们不被融合消耗；
③ 最后把设为「优先消耗」（preferences=consume）的饰品整件加回来：即使在商店购买流派里、或被流派过滤
排除，也一定算融合耗材，保证「优先消耗」不会留在背包里。
另外并入本次 Run 的临时新增饰品字典 mirror.runtime.new_gifts（step.mirror_sell_gift_slot 保存的、
「饰品配置」里还没有的饰品，按 default 偏好参与，仍受本队流派与「优先获取」过滤）：
页面重建前刚收录的饰品因此也能在本次 Run 的后续商店参与融合，跨 Run 仍需页面重建。
名单使用总池：不按界面语言区分名称池，素材全集＝全部语言名称池
mirror/gift/_names/<locale>/<名字> 指向的主素材 ∪「饰品配置」条目 ∪ 本次 Run 临时新增饰品；
中英文各自收录的副本都会留在名单里，偏好按「饰品配置」里各自的条目生效，融合前不再按语言过滤。
配置里没有条目时仍会打开融合页：现成融合（Fusion Available）不依赖耗材名单。

每轮（对应开发者步骤 1~4）：
- 先处理 Fusion - Keyword Selection 弹窗与 Select a Keyword 提示，按本队流派选关键词；
- 有 Fusion Available → 由 step.mirror_shop_fuse_pick 按五个固定落点从左往右逐张尝试：
  每点一个落点就点一次 Fuse，出现融合确认弹窗才算这张可融合，成功融合后本区仍在就从头再来；
  五个落点都点不出确认弹窗时记一条带截图的 warning，本次会话不再处理 Fusion Available，
  直接进入下面的耗材路径（开发者要求）；
- 没有现成融合 → 检查左侧 final_fuse_place 空位：空位还在就一次匹配右侧列表里的耗材卡并逐个点入，
  每点一张复查空位；空位消失就 Fuse＋确认；空位本来就不在（已点满）也直接 Fuse＋确认；
- 本帧没有耗材 → 向下滚动右侧列表；滚动条到底或消失说明没有更多屏。
- 融合成功率（开发者新增条件）：不在每轮开头读；step.mirror_shop_fuse_pick 每点入一张耗材后，
  与 final_fuse_place 模板复查在同一帧做一次全屏 OCR，取 (420,440)~(500,490) 的百分比数字，
  达到 99% 就直接 Fuse＋确认（不再等 final_fuse_place 消失）；
  右侧列表已到底、可选耗材都选完时，成功率 ≥90% 仍然确认融合（由本子流程传 mode="percent_exit" 做收尾判断）。
- 采样与通用分流（开发者要求）：每轮只做一次全屏 OCR，页面类别（到手弹窗／关键词弹窗／融合页／商店页）
  与 Select a Keyword 提示都从这同一份 items 按区域筛出来，不再分别做局部 OCR；整帧文字命中
  CONNECTING／连接中／加载 等过渡关键词时按过渡分支有界等待（MAX_TRANSITION_RETRIES），
  不与未知画面一起直接退出融合流程。
- 融合确认后会弹出 E.G.O Gift GET! 到手弹窗（盖住融合页）：用素材 mirror/ego_gift_get 做
  原尺寸模板匹配识别，交 step.mirror_gift_get_confirm 按一次 Enter 确认后回到融合循环；
  这是「遇到就处理」：确认后不等验收、不判成功失败（开发者要求），
  仍在融合页就继续推进，处于联网/加载过渡或确认弹窗未消失时就等待。

退出条件（开发者步骤 5）：用完耗材（本帧与滚动后都没有可点的耗材卡）、final_fuse_place 仍存在，
且右侧滚动条消失或已到滑轨底部；达到这一步时先按开发者新条件复查融合成功率（≥90% 则确认融合并
继续循环，低于 90% 或读不到才真正退出）。退出前统一调用 step.mirror_shop_fuse_close 关闭融合弹窗，
把商店页交回上层做最后的饰品自维护与离开商店。任何一步都不点 Sell、不卖饰品。
同一动作连续命中超过 MAX_REPEAT_HITS 次仍在原地时抛 workflow_branch_limit 交恢复规则处理。
"""
import re
import unicodedata
from typing import Literal

from lalc import ocr_condition_args, ExecutionFailure, RunContext, sub_workflow

# 商店页标识（与购买循环一致）
# 融合页标题（开发者要求：不再用素材模板，只读标题区 OCR 文字）：
# 英文界面标题 Fuse E.G.O Gift 归一化后同时含 fuse 与 gift；
# 中文界面是「合成E.G.O饰品」（Run 713 现场文字中心 (641,106)），同时含「合成」与「饰品」。
FUSE_TITLE_REGION = {"x": 390, "y": 55, "width": 500, "height": 90}
FUSE_TITLE_KEYWORDS_EN = ("fuse", "gift")
FUSE_TITLE_KEYWORDS_ZH = ("合成", "饰品")
FUSE_KEYWORD_TITLE_REGION = {"x": 380, "y": 70, "width": 520, "height": 60}
FUSE_KEYWORD_TITLE_KEYWORD = "fusionkeywordselection"
# 中文标题是「合成 - 关键词选择」（Run 713 现场文字中心 (641,101)）
FUSE_KEYWORD_TITLE_KEYWORDS_ZH = ("关键词",)
FUSE_KEYWORD_PROMPT_REGION = {"x": 730, "y": 350, "width": 250, "height": 60}
FUSE_KEYWORD_PROMPT = "selectakeyword"
# 中文提示是「请选择关键词。」（Run 713 现场文字中心 (847,386)）
FUSE_KEYWORD_PROMPT_ZH = "选择关键词"
# 融合确认弹窗：确认按钮区域读到 Confirm／确认 即认为弹窗还在
# （此时不点 Fuse、不重复确认，只等待它自己消失或被处理）。
CONFIRM_REGION = {"x": 300, "y": 300, "width": 680, "height": 300}
CONFIRM_WORDS = ("confirm", "确认")
# 融合确认后的 E.G.O Gift GET! 到手弹窗：用素材 mirror/ego_gift_get（430x34 标题横幅）做原尺寸模板匹配，
# 不再读标题文字；搜索区域按 1280x720 现场标题位置放宽，保证能完整容纳模板。
GIFT_GET_ASSET = "mirror/ego_gift_get"
GIFT_GET_REGION = {"x": 380, "y": 130, "width": 520, "height": 110}
GIFT_GET_THRESHOLD = 0.85
# 页面配置（饰品镜像与队伍配置）
MIRROR_PAGE_ID = "mirror.settings"
SHOP_GIFTS_KEY = "shop_gifts"
GIFT_PREFERENCE_KEY = "preferences"
PREFERENCE_PREFER = "prefer"
PREFERENCE_CONSUME = "consume"
TEAM_PAGE_ID = "sinners.team_presets"
TEAMS_KEY = "teams"
SHOP_KEYWORDS_KEY = "shop_keywords"
INITIAL_KEYWORD_KEY = "gift_keyword"
DEFAULT_TEAM = 1
MAX_TEAMS = 40
KEYWORD_NONE = "none"
RUNTIME_KEY = "mirror.runtime"
TEAM_USED_KEY = "team_used"
# 本次 Run 临时新增饰品字典：{饰品逻辑名: 收录来源}，由 step.mirror_sell_gift_slot 在保存成功后写入，
# 存的是「已入库但「饰品配置」里还没有」的饰品；融合名单计算时并入，按 default 偏好参与，
# 仍受商店购买流派与「优先获取」过滤（新收录的饰品还没有偏好，不会被「优先消耗」加回），
# 且只在本次 Run 内有效（跨 Run 需要页面按素材目录重建）。
NEW_GIFTS_KEY = "new_gifts"
GIFT_PREFIX = "mirror/gift/"
# 全部语言名称池的根目录：mirror/gift/_names/<locale>/<名字> 是别名，target 是主素材。
# 融合名单用总池（所有 locale 合并），不按界面语言过滤。
GIFT_NAME_POOL_ROOT = "mirror/gift/_names"
# 同一个动作连续命中太多次仍未推进时，在执行前抛错
MAX_ROUNDS = 60
MAX_REPEAT_HITS = 15
# 连续滚动这么多次仍没有点入任何耗材，说明滚动不生效或耗材识别持续失败
MAX_STALLED_SCROLLS = 20
# 不在商店页/融合页时（融合动画、切换过渡）有界重试几次
MAX_PAGE_RETRIES = 3
# 联网/加载过渡（整帧 OCR 命中 CONNECTING／连接中／加载 等关键词）比未知画面多等几轮：
# Run 862 融合确认后遇到一次 CONNECTING，单帧不能当成业务失败直接退出融合
MAX_TRANSITION_RETRIES = 6
PAGE_RETRY_SECONDS = 1.0
# 融合名单 debug 日志每行最多列多少个饰品逻辑名
GIFT_LOG_CHUNK = 12


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，保留所有语言的字母，避免中文 OCR 断字影响文字匹配。"""
    return normalize_match_text(text)


def _ocr_items(ctx: RunContext) -> list:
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


def _text_excerpt(items: list, limit: int = 12) -> str:
    """把整帧文字截前几项拼成一段，用于过渡/未知画面的证据日志。"""
    texts = [str(item.get("text", "")) for item in items if item.get("text")]
    if not texts:
        return "（无文字）"
    head = texts[:limit]
    more = "…" if len(texts) > limit else ""
    return ", ".join(head) + more


def _transition_hint(items: list) -> str:
    """通用过渡态检测：整帧文字里命中的联网/加载关键词，未命中返回空串（只用于分流，不点击）。"""
    text = _norm(" ".join(str(item.get("text", "")) for item in items if item.get("text")))
    for word in TRANSITION_KEYWORDS:
        if word in text:
            return word
    return ""


def _fuse_popup_open(items: list) -> bool:
    """当前帧是否在 Fuse E.G.O Gift 弹窗上：只读标题区文字（英文 Fuse E.G.O Gift／中文「合成」「饰品」）。"""
    title = _items_text(items, FUSE_TITLE_REGION)
    if all(word in title for word in FUSE_TITLE_KEYWORDS_EN):
        return True
    return all(word in title for word in FUSE_TITLE_KEYWORDS_ZH)


def condition(
    ctx: RunContext,
    *,
    kind: Literal["page", "keyword_popup"] = "page",
    ocr_texts: list[str] | None = None,
    ocr_centers: list[list[int]] | None = None,
) -> bool:
    """融合页观察函数（融合页判据的唯一来源），按 kind 提供两种判据（都只识别、不点击）：

    - page（默认）：Fuse E.G.O Gift／中文「合成E.G.O饰品」标题；
    - keyword_popup：Fusion - Keyword Selection 弹窗与 Select a Keyword 提示
      （与 _keyword_popup_open 同一份实现），供上层把这个流派选择弹窗也按融合页分派，
      不再各自维护标题区域与关键词表。
    调用方本帧已有全屏 OCR（`**ocr_condition_args({"items": items})`）时直接复用，不重复识别；
    没传就自己读一次当前帧（不刷新截图、不做任何输入）。标题区域与中英文关键词只在本文件维护。
    """
    if ocr_texts is None or ocr_centers is None or len(ocr_texts) != len(ocr_centers):
        items = _ocr_items(ctx)
    else:
        items = [
            {"text": text, "centerxy": point}
            for text, point in zip(ocr_texts, ocr_centers) if len(point) == 2
        ]
    if kind == "keyword_popup":
        return _keyword_popup_open(items)
    return _fuse_popup_open(items)


def _keyword_popup_open(items: list) -> bool:
    """当前帧是否叠着 Fusion - Keyword Selection 弹窗（英文或用中文「关键词」判定）。"""
    title = _items_text(items, FUSE_KEYWORD_TITLE_REGION)
    # 商店「关键词刷新」弹窗的标题同样含「关键词」（Run 828 中文现场「商店 - 关键词刷新」）：
    # 带「刷新／refresh」时不是融合的流派选择，留给商店流程处理，避免误按确认白花 Cost
    if "刷新" in title or "refresh" in title:
        return False
    if FUSE_KEYWORD_TITLE_KEYWORD in title:
        return True
    return any(word in title for word in FUSE_KEYWORD_TITLE_KEYWORDS_ZH)


def _keyword_prompt(items: list) -> bool:
    """融合页右侧是否还显示 Select a Keyword／请选择关键词。"""
    prompt = _items_text(items, FUSE_KEYWORD_PROMPT_REGION)
    return FUSE_KEYWORD_PROMPT in prompt or FUSE_KEYWORD_PROMPT_ZH in prompt


def _confirm_dialog_open(items: list) -> bool:
    """当前帧是否还叠着融合确认弹窗（确认按钮区域读到 Confirm／确认）：出现时只等待，不重复点 Fuse。"""
    for item in _items_in(items, CONFIRM_REGION):
        if any(word in _norm(item.get("text", "")) for word in CONFIRM_WORDS):
            return True
    return False


def _gift_get_popup(ctx: RunContext) -> bool:
    """当前帧是否叠着融合确认后的 E.G.O Gift GET! 到手弹窗：只用素材 mirror/ego_gift_get 匹配标题横幅（含 zh 图）。"""
    return bool(
        ctx.action(
            "observe.match_asset",
            asset=GIFT_GET_ASSET,
            region=GIFT_GET_REGION,
            threshold=GIFT_GET_THRESHOLD,
        )
    )


def _settings(ctx: RunContext) -> dict:
    """RunState.settings；不可用时按空字典处理。"""
    settings = ctx.run_state.settings
    return settings if isinstance(settings, dict) else {}


def _team_index(ctx: RunContext) -> int:
    """本场镜牢实际使用的队伍序号：只读 mirror.runtime.team_used；缺失时按第 1 个队伍处理。"""
    runtime = _settings(ctx).get(RUNTIME_KEY)
    used = runtime.get(TEAM_USED_KEY) if isinstance(runtime, dict) else None
    if type(used) is int and 1 <= used <= MAX_TEAMS:
        return used
    ctx.log(
        f"没有可用的本场队伍记录 {TEAM_USED_KEY}={used!r}，按第{DEFAULT_TEAM}个队伍处理",
        level="warning",
    )
    return DEFAULT_TEAM


def _archetype(value: str) -> str:
    """把图鉴流派归一成与队伍配置同一个键：sink/sinking → sinking，general/keywordless/none → keywordless。"""
    key = _norm(value)
    if key in ("sink", "sinking"):
        return "sinking"
    if key in ("general", "keywordless", "none"):
        return "keywordless"
    return key


def _shop_keywords(ctx: RunContext) -> set[str]:
    """读取本场队伍在队伍配置页勾选的「商店购买饰品流派」：融合名单唯一的流派排除依据（与商店购买 Step 同一份配置）。"""
    settings = _settings(ctx)
    team_index = _team_index(ctx)
    teams_page = settings.get(TEAM_PAGE_ID) or {}
    teams = teams_page.get(TEAMS_KEY) if isinstance(teams_page, dict) else None
    if not isinstance(teams, list) or not 1 <= team_index <= len(teams):
        ctx.log(f"队伍配置里没有第{team_index}个队伍，按没有购买流派处理（所有流派饰品都算耗材）",
                level="warning")
        return set()
    entry = teams[team_index - 1]
    if not isinstance(entry, dict):
        return set()
    raw = entry.get(SHOP_KEYWORDS_KEY)
    if isinstance(raw, list):
        return {_archetype(value) for value in raw if str(value).strip()}
    keyword = str(entry.get(INITIAL_KEYWORD_KEY) or "").strip()
    return set() if not keyword or _norm(keyword) == KEYWORD_NONE else {_archetype(keyword)}


def _preferences(ctx: RunContext) -> dict[str, str]:
    """读取「饰品配置」里每件饰品的获取偏好（键是饰品逻辑名 mirror/gift/<流派>/<名字>）。"""
    page = _settings(ctx).get(MIRROR_PAGE_ID) or {}
    gifts = page.get(SHOP_GIFTS_KEY) if isinstance(page, dict) else None
    raw = gifts.get(GIFT_PREFERENCE_KEY) if isinstance(gifts, dict) else None
    return dict(raw) if isinstance(raw, dict) else {}


def _log_gift_group(ctx: RunContext, title: str, assets: list[str]) -> None:
    """按组用 debug 级别记录饰品逻辑名；条目多时每行 GIFT_LOG_CHUNK 个，便于逐屏核对名单。"""
    if not assets:
        ctx.log(f"融合名单 {title}：0 件", level="debug")
        return
    for start in range(0, len(assets), GIFT_LOG_CHUNK):
        part = assets[start:start + GIFT_LOG_CHUNK]
        ctx.log(
            f"融合名单 {title} [{start + 1}-{start + len(part)}/{len(assets)}]："
            + ", ".join(part),
            level="debug",
        )


def _gift_leaf(key) -> str:
    """饰品逻辑名必须是 mirror/gift/<流派>/<名字>；形状不符时返回空串（旧格式条目直接丢弃）。"""
    text = str(key)
    if not text.startswith(GIFT_PREFIX):
        return ""
    parts = text.split("/")
    return parts[-1] if len(parts) in (3, 4) and parts[-1] else ""


def _new_gifts(ctx: RunContext) -> dict[str, str]:
    """
    本次 Run 的临时新增饰品字典：{饰品逻辑名: 收录来源}，由 step.mirror_sell_gift_slot 在保存成功后写入。
    字典缺失、非字典或空时返回空字典（配置镜像仍是唯一来源，行为与改动前一致）。
    """
    runtime = _settings(ctx).get(RUNTIME_KEY)
    record = runtime.get(NEW_GIFTS_KEY) if isinstance(runtime, dict) else None
    if not isinstance(record, dict):
        return {}
    return {str(name): str(source) for name, source in record.items()}


def _name_pool_gifts(ctx: RunContext) -> dict[str, set[str]]:
    """
    读取全部语言名称池 mirror/gift/_names/<locale>/<名字>，返回 {locale: 主素材逻辑名集合}。
    名称池只是别名目录：别名路径本身不是饰品，target 才是 mirror/gift/<流派>/<名字> 主素材。
    融合名单用总池，所以这里把每个 locale 的主素材合并使用，不区分当前界面语言；
    某个语言池缺失时只少那一份，不影响其他来源。
    """
    aliases = ctx.action("observe.list_asset_aliases", group=GIFT_NAME_POOL_ROOT) or {}
    if not isinstance(aliases, dict):
        return {}
    pools: dict[str, set[str]] = {}
    for alias, target in aliases.items():
        parts = str(alias).split("/")
        if len(parts) != 5 or parts[:3] != ["mirror", "gift", "_names"]:
            continue
        if not _gift_leaf(target):
            continue
        pools.setdefault(parts[3], set()).add(str(target))
    return pools


def _asset_gifts(ctx: RunContext, pools: dict[str, set[str]]) -> set[str]:
    """
    融合名单的饰品全集（总池）= 全部语言名称池指向的主素材 ∪「饰品配置」里的饰品逻辑名
    ∪ 本次 Run 临时新增饰品字典。
    - 名称池部分：mirror/gift/_names/<locale>/<名字> 的 target，覆盖所有语言，不按界面语言过滤；
    - 配置部分：页面「饰品配置」每次都按素材目录 mirror/gift/<流派>/<名字> 重建（手工直接加进素材库的
      饰品也会带一条 default 偏好），所以 preferences 的键就是素材库现有饰品；
    - 临时字典部分：自维护刚收录、页面还没重建的饰品（本 Run 内有效），补上配置镜像的滞后；
    工作流无法直接枚举素材库，三者合起来就是本步能知道的所有饰品。形状不符的键一律丢弃。
    """
    assets = {str(name) for name in _preferences(ctx) if _gift_leaf(name)}
    assets.update(name for name in _new_gifts(ctx) if _gift_leaf(name))
    for names in pools.values():
        assets.update(name for name in names if _gift_leaf(name))
    return assets


def _consumables(ctx: RunContext) -> list[str]:
    """
    融合耗材名单：总池（全部语言名称池指向的主素材 ∪「饰品配置」条目 ∪ 本次 Run 临时新增饰品）里的
    所有 mirror/gift/<流派>/<名字> 条目，不按界面语言过滤，按开发者要求三步算：
    1. 先按「商店购买饰品流派」排除整个流派（与商店购买 Step 同一份配置，旧配置缺多选键时退回
       gift_keyword）；不再按队伍自己的初始流派做任何额外排除；
    2. 再排除「优先获取」（prefer）的饰品，保证它们不会被融合消耗；
    3. 最后把「优先消耗」（consume）的饰品整件加回来，即使在商店购买流派里也一定参与融合。
    返回按逻辑名排序、去重的素材名列表。
    饰品配置的键由页面按素材目录重建，所以手工直接加进素材库的饰品也在里面；
    饰品图鉴资源已退役，本流程不再读写它。
    流派只取素材目录段、名字取最后一段，条目没有名称标签，所以这里没有第二份名字数据要对。
    整理过程按开发者要求用 debug 级别记录总饰品、商店购买流派饰品、优先获取饰品、
    优先消耗饰品，最后记录实际参与融合的耗材饰品名字。
    """
    pools = _name_pool_gifts(ctx)
    pool_total = set().union(*pools.values()) if pools else set()
    ctx.log(
        "融合名单 语言名称池总池（全部语言合并，不按界面语言过滤）："
        + (
            "、".join(f"{locale} {len(names)} 件" for locale, names in sorted(pools.items()))
            or "无"
        )
        + f"；合计去重 {len(pool_total)} 件",
        level="debug",
    )
    assets = _asset_gifts(ctx, pools)
    if not assets:
        ctx.log(
            "「饰品配置」里没有 mirror/gift/<流派>/<名字> 条目，融合耗材名单为空"
            "（仍会打开融合页处理现成融合）",
            level="warning",
        )
        return []
    configured = {str(name) for name in _preferences(ctx) if _gift_leaf(name)}
    merged = {name for name in _new_gifts(ctx) if _gift_leaf(name)}
    added = sorted(merged - configured)
    pool_only = sorted(pool_total - configured - merged)
    ctx.log(
        f"融合名单 来源：总池 {len(assets)} 件（语言名称池去重 {len(pool_total)} 件、"
        f"「饰品配置」{len(configured)} 件、本次 Run 临时新增 {len(merged)} 件；"
        f"名称池里有而配置里没有、按 default 参与的 {len(pool_only)} 件）",
        level="debug",
    )
    _log_gift_group(
        ctx, "本次 Run 临时新增饰品（配置镜像里还没有，按 default 参与融合）", added
    )
    keywords = _shop_keywords(ctx)
    preferences = _preferences(ctx)
    ctx.log(
        f"融合名单 商店购买饰品流派（唯一的流派排除依据）：{sorted(keywords) or '无'}",
        level="debug",
    )
    total: list[str] = []
    shop_archetype: list[str] = []
    prefer: list[str] = []
    consume: list[str] = []
    revived: list[str] = []
    result: set[str] = set()
    index = ctx.action("page_resource.read_json", page_id=MIRROR_PAGE_ID, name="gift_ocr") or {}
    types = index.get("types", {})
    for asset in sorted(assets):
        parts = asset.split("/")
        archetype = _archetype(types.get(asset, parts[2]))
        if not archetype:
            continue
        total.append(asset)
        preference = preferences.get(asset)
        # 第三步的「加回」先判：优先消耗的饰品不受流派排除影响，一定参与融合
        if preference == PREFERENCE_CONSUME:
            consume.append(asset)
            result.add(asset)
            if archetype in keywords:
                revived.append(asset)
            continue
        # 第一步：按商店购买饰品流派整批排除（不再单独按队伍初始流派排除）
        if archetype in keywords:
            shop_archetype.append(asset)
            continue
        # 第二步：排除优先获取的饰品，保证它们不会被融合消耗
        if preference == PREFERENCE_PREFER:
            prefer.append(asset)
            continue
        result.add(asset)
    _log_gift_group(ctx, "总饰品", sorted(total))
    _log_gift_group(ctx, "商店购买流派饰品（默认不参与融合）", sorted(shop_archetype))
    _log_gift_group(ctx, "优先获取饰品（不参与融合）", sorted(prefer))
    _log_gift_group(ctx, "优先消耗饰品（强制参与融合）", sorted(consume))
    names = sorted(result)
    _log_gift_group(ctx, "融合耗材饰品", names)
    ctx.log(
        f"融合耗材名单：{len(names)} 件（按商店购买流派 {sorted(keywords)} 排除 {len(shop_archetype)} 件，"
        f"「优先获取」排除 {len(prefer)} 件，「优先消耗」加回 {len(consume)} 件"
        f"（其中 {len(revived)} 件原本属于商店购买流派），本次 Run 临时新增饰品并入 {len(added)} 件）"
    )
    return names


def _page_state(ctx: RunContext, items: list) -> str:
    """当前页面类别：gift_get / keyword / confirm / fuse / shop / transition / other（判据共用这一帧的 OCR）。"""
    if _gift_get_popup(ctx):
        return "gift_get"
    if _keyword_popup_open(items):
        return "keyword"
    if _confirm_dialog_open(items):
        return "confirm"
    if _fuse_popup_open(items):
        return "fuse"
    if ctx.condition("sub_workflow.mirror_shop", **ocr_condition_args({"items": items})):
        return "shop"
    if _transition_hint(items):
        return "transition"
    return "other"


@sub_workflow
def execute(ctx: RunContext) -> dict[str, str | bool]:
    """
    购买循环结束后执行一次融合：
    先算耗材名单，再按「选流派 → 现成融合（五个固定落点）/ 点耗材 → 滚动列表」的有界循环推进；
    融合确认后出现的 E.G.O Gift GET! 到手弹窗由 step.mirror_gift_get_confirm 确认后回到本循环；
    退出时关闭融合弹窗回到商店页。返回 completed、reason、fused（成功融合次数）、consumables（名单件数）。
    不在商店页/融合页（可能已离开商店或页面异常）时返回 completed=False，不做任何输入。
    """
    consumables = _consumables(ctx)
    names = "|".join(consumables)
    fused = 0
    result_reason = "done"
    stalled_scrolls = 0
    previous = ""
    consecutive = 0

    def hit(action: str) -> None:
        """同一动作连续命中超过 MAX_REPEAT_HITS 次时在执行前抛错。"""
        nonlocal previous, consecutive
        consecutive = consecutive + 1 if action == previous else 1
        previous = action
        if consecutive > MAX_REPEAT_HITS:
            raise ExecutionFailure(
                "workflow_branch_limit",
                f"融合流程连续 {MAX_REPEAT_HITS + 1} 次停在动作 {action}",
            )

    for round_index in range(1, MAX_ROUNDS + 1):
        ctx.action("observe.capture_screen")
        items = _ocr_items(ctx)
        state = _page_state(ctx, items)
        if state in ("transition", "confirm", "other"):
            # 通用分流：联网/加载过渡、融合确认弹窗还没处理完、未知画面共用一个有界等待预算，
            # 都不在被动画/弹窗盖住的画面上点任何东西，也不会因一帧 CONNECTING 直接退出融合流程。
            attempt = 0
            while state in ("transition", "confirm", "other") and attempt < MAX_TRANSITION_RETRIES:
                attempt += 1
                if state == "transition":
                    label = f"联网/加载过渡画面（{_transition_hint(items)}）"
                elif state == "confirm":
                    label = "融合确认弹窗还开着（不重复点 Fuse，等它消失）"
                else:
                    label = "既不在商店页也不在融合页"
                ctx.log(
                    f"第{round_index}轮：{label}，第{attempt}/{MAX_TRANSITION_RETRIES}次等待后重新观察",
                    level="warning" if state == "other" else "info",
                    screenshot=(attempt == 1),
                )
                ctx.action("observe.wait", seconds=PAGE_RETRY_SECONDS)
                ctx.action("observe.capture_screen")
                items = _ocr_items(ctx)
                state = _page_state(ctx, items)
            if state in ("transition", "confirm", "other"):
                ctx.log(
                    "融合流程等待后仍没有回到商店页/融合页，停止并交回上层；同帧 OCR 文本："
                    + _text_excerpt(items),
                    level="warning",
                    screenshot=True,
                )
                # 沿用原有失败 reason 保持上层分派不变；过渡与未知只在日志与 state 上区分。
                reason = "fuse_page_missing"
                return {"completed": False, "reason": reason, "fused": str(fused),
                        "consumables": str(len(consumables)), "closed": ""}

        if state == "gift_get":
            hit("gift_get")
            confirm = ctx.call("step.mirror_gift_get_confirm") or {}
            action = str(confirm.get("action") or "")
            ctx.log(f"第{round_index}轮：E.G.O Gift GET! 到手弹窗处理返回 {action}")
            if action == "confirmed":
                # 到手弹窗已关闭：融合格与右侧列表都已重排，下一轮重新观察融合页
                previous = ""
                consecutive = 0
            continue

        if state in ("keyword", "shop") or (state == "fuse" and _keyword_prompt(items)):
            hit("open")
            result = ctx.call("step.mirror_shop_fuse_open") or {}
            action = str(result.get("action") or "")
            ctx.log(f"第{round_index}轮：融合弹窗/流派推进返回 {action}")
            if action == "no_keyword":
                ctx.log("本队没有可用的融合流派关键词，本次不做融合，关闭弹窗", level="warning")
                break
            if action in ("not_in_shop", "open_failed"):
                ctx.log(f"融合弹窗打不开（{action}），停止融合", level="warning", screenshot=True)
                return {"completed": False, "reason": "fuse_open_failed", "fused": str(fused),
                        "consumables": str(len(consumables)), "closed": ""}
            continue

        if state != "fuse":
            break

        hit("pick")
        pick = ctx.call("step.mirror_shop_fuse_pick", consumables=names) or {}
        action = str(pick.get("action") or "")
        ctx.log(f"第{round_index}轮：融合动作 {action}（{pick}）")
        if action == "fused":
            fused += 1
            stalled_scrolls = 0
            previous = ""
            consecutive = 0
            continue
        if action == "materials_added":
            stalled_scrolls = 0
            previous = ""
            consecutive = 0
            continue
        if action == "transition":
            ctx.log("融合页当前是联网/加载过渡画面，本步零输入，交回循环等待后重新观察", level="warning")
            previous = ""
            consecutive = 0
            continue
        if action == "keyword_required":
            previous = ""
            consecutive = 0
            continue
        if action == "not_fuse_popup":
            previous = ""
            consecutive = 0
            continue
        if action != "no_consumable":
            ctx.log(f"未知融合动作 {action!r}，停止融合交回上层", level="warning", screenshot=True)
            break

        hit("scroll")
        scroll = ctx.call("step.mirror_shop_fuse_scroll") or {}
        scroll_action = str(scroll.get("action") or "")
        ctx.log(f"第{round_index}轮：滚动右侧列表返回 {scroll_action}（{scroll}）")
        if scroll_action in ("at_bottom", "no_scrollbar"):
            # 开发者新增条件：划到最底且可选耗材都选完时，融合成功率仍达到 90% 就确认融合；
            # 低于 90%（或读不到成功率）才按原来的退出条件结束融合。
            exit_check = (
                ctx.call("step.mirror_shop_fuse_pick", consumables=names, mode="percent_exit") or {}
            )
            exit_action = str(exit_check.get("action") or "")
            ctx.log(
                f"第{round_index}轮：右侧列表到底，融合成功率收尾判断返回 {exit_action}（{exit_check}）"
            )
            if exit_action == "fused":
                fused += 1
                stalled_scrolls = 0
                previous = ""
                consecutive = 0
                continue
            ctx.log(
                "本帧没有可点的融合耗材，右侧列表已到底或没有滚动条，final_fuse_place 仍在、"
                "融合成功率不足 → 按开发者退出条件结束融合"
            )
            break
        if scroll_action == "scrolled":
            stalled_scrolls += 1
            if stalled_scrolls > MAX_STALLED_SCROLLS:
                raise ExecutionFailure(
                    "workflow_branch_limit",
                    f"融合列表连续滚动 {MAX_STALLED_SCROLLS + 1} 次仍没有点入任何耗材",
                )
            continue
        if scroll_action in ("not_fuse_popup", "keyword_popup"):
            previous = ""
            consecutive = 0

    closed = ctx.call("step.mirror_shop_fuse_close") or {}
    ctx.log(
        f"融合流程结束：成功融合 {fused} 次、耗材名单 {len(consumables)} 件，"
        f"关闭返回 {closed.get('action')}"
    )
    return {
        "completed": True,
        "reason": result_reason,
        "fused": str(fused),
        "consumables": str(len(consumables)),
        "closed": str(closed.get("action") or ""),
    }

GIFT_LAYOUT = 3
