"""镜牢商店：饰品商品「买 / 不买」的纯判定（一次调用判完整屏，不截图、不做任何输入）。

sub_workflow.mirror_shop 在商品区那一次 OCR 之后调用本步一次，把这一屏所有待处理的饰品名字一起传进来；
本步只看文字与设置（队伍购买流派、图鉴名字、饰品配置偏好、商店设置开关），给出每件买不买。
判定不需要画面，所以整屏商品只花这一次调用，不再为「不买」的商品各自截图识别一遍。

买不买按队伍配置页「镜牢饰品偏好」下方「商店购买饰品流派」的多选判断：饰品在图鉴里的流派落在
该队伍选中的流派集合里就买，可以同时买多个流派；集合为空时只买镜牢设置页「饰品配置」里设为
「优先获取」的饰品。「优先获取」不受流派限制；「优先消耗」一律不买（留给商店融合当耗材）。
名字与图鉴完全相等才按图鉴判断；只差 1 次字符修改时记 warning（几乎肯定是同一件饰品被 OCR 读错），
差 2 次只按 debug 留证据，都不按最近的名字纠正判定；差距更大按「不在图鉴里」处理。
镜牢设置页「商店设置」的「优先购买未记录饰品」（默认关闭）打开后，名字不在图鉴里的商品也照买。

返回与输入等长的两串结论：decisions（buy／skip）与 reasons（简短原因，供上层写进已处理记录与汇总日志）。
上层只把 buy 的商品排进购买队列；skip 的由上层写进已处理记录，既不派发、也不再截图识别。
本步不写已处理记录、不判断商品位置，也不关心队列顺序（顺序由上层按商品区位置从后往前决定）。
"""
import re

from lalc import RunContext, normalize_match_text, step

# 本次商店的运行时状态（与饰品购买 Step 共用同一份键）：本步只读取设置，不写记录
RUNTIME_KEY = "mirror.runtime"
# 本场镜牢实际使用的队伍记在 mirror.runtime.team_used 里（task.mirror 进场时写入，已是游戏队伍槽位号）：
# 镜牢队伍逐场轮换，设置页的 mirror_team 只是循环里的第一支，因此优先按 team_used 取本队配置
TEAM_USED_KEY = "team_used"
# 购买流派取自队伍配置页的 teams[].shop_keywords（多选）；旧配置没有这个键时退回单选的初始饰品流派
MIRROR_PAGE_ID = "mirror.settings"
TEAM_PAGE_ID = "sinners.team_presets"
TEAMS_KEY = "teams"
SHOP_KEYWORDS_KEY = "shop_keywords"
INITIAL_KEYWORD_KEY = "gift_keyword"
DEFAULT_TEAM = 1
MAX_TEAMS = 40
KEYWORD_NONE = "none"
# 镜牢设置页「饰品配置」只保存获取偏好：{饰品逻辑名: prefer|default|consume}
SHOP_GIFTS_KEY = "shop_gifts"
# 素材库镜像的饰品键形状：mirror/gift/<流派>/<名字>；名字就是素材目录名（最后一段）
GIFT_ID_PATTERN = re.compile(r"mirror/gift/(?:g[0-9]+|custom_[0-9a-f]+|[a-zA-Z_][a-zA-Z0-9_-]*/[a-zA-Z_][a-zA-Z0-9_-]*)")
GIFT_PREFERENCE_KEY = "preferences"
PREFERENCE_PREFER = "prefer"
PREFERENCE_CONSUME = "consume"
# 「优先购买未记录饰品」：镜牢设置页「商店设置」里的复选框，缺失或非布尔值时按关闭处理
SHOP_UNRECORDED_KEY = "shop_buy_unrecorded_gifts"
DEFAULT_SHOP_UNRECORDED = False
# 名字匹配档位：完全相等／只差 1 次字符修改／只差 2 次／差距过大
TIER_EXACT = "exact"
TIER_SIMILAR = "similar"
TIER_NEAR = "near"
TIER_UNKNOWN = "unknown"
MAX_NAME_EDITS = 2
WARN_NAME_EDITS = 1
MIN_SIMILAR_LENGTH = 3
# 判定结论
DECISION_BUY = "buy"
DECISION_SKIP = "skip"


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，保留所有语言的字母，避免 OCR 断字影响文字匹配。"""
    return normalize_match_text(text)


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
        f"没有可用的本场队伍记录 {TEAM_USED_KEY}={used!r}，按第{DEFAULT_TEAM}个队伍判断购买流派",
        level="warning",
    )
    return DEFAULT_TEAM


def _archetype_key(value: str) -> str:
    """把图鉴流派与页面上的多选标签归一到同一个键。

    - 沉沦：图鉴与现场识别里 sink／sinking 两种写法都算 sinking；
    - 泛用：页面标签用 general，图鉴里无流派饰品记的是 keywordless（镜牢设置页把 keywordless 显示为「泛用」），
      三种写法统一成 keywordless，页面勾选「泛用」就能买到无流派饰品。
    """
    key = _norm(value)
    if key in ("sink", "sinking"):
        return "sinking"
    if key in ("general", "keywordless", "none"):
        return "keywordless"
    return key


def _shop_keywords(ctx: RunContext) -> set[str]:
    """读取本场镜牢使用队伍勾选的「商店购买饰品流派」，返回归一化后的键集合。

    优先用队伍配置页的 teams[].shop_keywords（多选）；旧配置没有这个键时退回单选的初始饰品流派
    gift_keyword，让旧队伍的购买范围与改动前一致。没有队伍条目、集合为空或只有「不选择流派」时
    返回空集合，调用方据此只买「优先获取」的饰品。
    """
    settings = _settings(ctx)
    team_index = _team_index(ctx)
    teams_page = settings.get(TEAM_PAGE_ID) or {}
    teams = teams_page.get(TEAMS_KEY) if isinstance(teams_page, dict) else None
    if not isinstance(teams, list) or not 1 <= team_index <= len(teams):
        ctx.log(f"队伍配置里没有第{team_index}个队伍，本次不按流派购买饰品", level="warning")
        return set()
    entry = teams[team_index - 1]
    if not isinstance(entry, dict):
        return set()
    raw = entry.get(SHOP_KEYWORDS_KEY)
    if isinstance(raw, list):
        return {_archetype_key(value) for value in raw if str(value).strip()}
    keyword = str(entry.get(INITIAL_KEYWORD_KEY) or "").strip().casefold()
    if not keyword or keyword == KEYWORD_NONE:
        return set()
    ctx.log(
        f"队伍配置里没有「商店购买饰品流派」多选，退回初始饰品流派 {keyword!r}"
        "（与改动前一致；在队伍配置页勾选标签后按多选判断）"
    )
    return {_archetype_key(keyword)}


def _gift_mirror(ctx: RunContext) -> dict[str, str]:
    """素材库镜像里的饰品名单：键是 mirror/gift/<流派>/<名字>，值是该饰品的获取偏好。

    镜牢设置页「饰品配置」每次显示／保存都按素材目录重建，手工直接加进素材库的饰品也会带一条
    default 偏好；工作流无法直接枚举素材库，所以这里以这份配置为准。形状不符的旧键一律忽略。
    """
    page = _settings(ctx).get(MIRROR_PAGE_ID) or {}
    gifts = page.get(SHOP_GIFTS_KEY) if isinstance(page, dict) else None
    raw = gifts.get(GIFT_PREFERENCE_KEY) if isinstance(gifts, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {
        str(name): str(value) for name, value in raw.items()
        if isinstance(value, str) and GIFT_ID_PATTERN.fullmatch(str(name))
    }


def _gift_name(gift_id: str) -> str:
    """饰品的名字就是素材目录名（mirror/gift/<流派>/<名字> 的最后一段）；不是这个形状时返回空串。"""
    parts = str(gift_id or "").split("/")
    return parts[-1] if len(parts) in (3, 4) else ""


def _gift_archetype(gift_id: str) -> str:
    """流派只取素材目录段（mirror/gift/<流派>/<名字> 的第三段）；不是这个形状时返回空串。"""
    parts = str(gift_id or "").split("/")
    return parts[2] if len(parts) == 4 else ""


def _buy_unrecorded(ctx: RunContext) -> bool:
    """读取「优先购买未记录饰品」开关：缺失或非法时按关闭处理，购买范围与改动前一致。"""
    page = _settings(ctx).get(MIRROR_PAGE_ID) or {}
    raw = page.get(SHOP_UNRECORDED_KEY) if isinstance(page, dict) else None
    if raw is None:
        return DEFAULT_SHOP_UNRECORDED
    if isinstance(raw, bool):
        return raw
    ctx.log(
        f"商店设置的「优先购买未记录饰品」取值 {raw!r} 不是布尔值，按关闭处理",
        level="warning",
    )
    return DEFAULT_SHOP_UNRECORDED


def _tokens(text: str) -> list[str]:
    """按非字母数字切分并转小写，得到名字里的词；只用于识别 OCR 把同一个名字的词序读反。"""
    return [token for token in re.split(r"[\W_]+", str(text).casefold()) if token]


def _edit_distance(left: str, right: str, limit: int) -> int | None:
    """有界编辑距离：返回把 left 改成 right 需要的最少字符增删改次数，超过 limit 时返回 None。"""
    if abs(len(left) - len(right)) > limit:
        return None
    previous = list(range(len(right) + 1))
    for row, left_char in enumerate(left, start=1):
        current = [row]
        for column, right_char in enumerate(right, start=1):
            cost = 0 if left_char == right_char else 1
            current.append(
                min(previous[column] + 1, current[column - 1] + 1, previous[column - 1] + cost)
            )
        previous = current
        if min(previous) > limit:
            # 这一行已经全部超过阈值，往下只会更差
            return None
    best = previous[-1]
    return best if best <= limit else None


def _ocr_catalog(ctx: RunContext, locale: str, aliases: dict, preferences: dict) -> tuple[dict, dict]:
    """补全当前语言，现场别名优先；没有模板时只带入明确设置的偏好。"""
    if locale not in ("en", "zh_CN"):
        return {}, {}
    index = ctx.action("page_resource.read_json", page_id=MIRROR_PAGE_ID, name="gift_ocr") or {}
    types = index.get("types", {})
    raw = (_settings(ctx).get(MIRROR_PAGE_ID) or {}).get(SHOP_GIFTS_KEY, {}).get(GIFT_PREFERENCE_KEY, {})
    # 已入库的官方饰品只用图鉴名；旧引用可能是 OCR 错字，不能参与购买判断。
    official = index.get("official", {})
    for alias in list(aliases):
        if (aliases[alias] in official and aliases[alias] not in
                index.get(locale, {}).get(_norm(alias.rsplit("/", 1)[-1]), [])):
            del aliases[alias]
    explicit = {_norm(path.rsplit("/", 1)[-1]) for path in aliases}
    extra = {}
    for text, keys in index.get(locale, {}).items():
        if text in explicit:
            continue
        for key in keys:
            if key.startswith("official:"):
                if raw.get(key) not in ("prefer", "consume"):
                    continue
                preferences[key] = raw[key]
            elif not GIFT_ID_PATTERN.fullmatch(key):
                continue
            extra.setdefault(text, []).append(key)
    return extra, types


def _ocr_matches(text: str, catalog: list, extra: dict, types: dict) -> tuple:
    """精确命中才使用别名；普通近似、乱序和库外判定沿用原流程。"""
    hits = extra.get(_norm(text))
    if hits:
        return TIER_EXACT, "图鉴别名", [(key, types.get(key, _gift_archetype(key)), text) for key in hits]
    tier, note, matches = _name_match(catalog, text)
    return tier, note, [(key, types.get(key, kind), label) for key, kind, label in matches]


def _name_match(
    catalog: list[tuple[str, str]], name: str
) -> tuple[str, str, list[tuple[str, str, str]]]:
    """
    把商品区的名字与当前语言的名称池比对，返回 (匹配档位, 说明, 命中的条目)：
    - TIER_EXACT：去掉符号小写后完全相等；OCR 把同一个名字的词序读反（词集合一致）也算这一档；
    - TIER_SIMILAR：没有完全相等，但与某个饰品目录名只差 WARN_NAME_EDITS 次字符修改（记 warning）；
    - TIER_NEAR：没有完全相等，但与某个饰品目录名差 2～MAX_NAME_EDITS 次字符修改（只留证据）；
    - TIER_UNKNOWN：差距更大或名字太短，按不在名单里（素材库没有这件饰品）处理。
    命中的条目是 (饰品逻辑名, 流派, 饰品目录名)，按匹配程度只返回最好的一批。
    """
    wanted = _norm(name)
    if not wanted:
        return TIER_UNKNOWN, "名字为空", []
    wanted_tokens = _tokens(name)
    exact: list[tuple[str, str, str]] = []
    reordered: list[tuple[str, str, str]] = []
    nearest: list[tuple[int, tuple[str, str, str]]] = []
    for leaf, gift_id in catalog:
        flat = _norm(leaf)
        if not flat:
            continue
        entry_hit = (str(gift_id), _gift_archetype(gift_id), leaf)
        if flat == wanted:
            exact.append(entry_hit)
            continue
        leaf_tokens = _tokens(leaf)
        if len(leaf_tokens) >= 2 and sorted(leaf_tokens) == sorted(wanted_tokens):
            reordered.append(entry_hit)
            continue
        if len(flat) < MIN_SIMILAR_LENGTH or len(wanted) < MIN_SIMILAR_LENGTH:
            continue
        distance = _edit_distance(flat, wanted, MAX_NAME_EDITS)
        if distance is not None:
            nearest.append((distance, entry_hit))
    if exact:
        return TIER_EXACT, "完全相等", exact
    if reordered:
        return TIER_EXACT, "词序不同但用词完全一致", reordered
    if nearest:
        best = min(distance for distance, _ in nearest)
        records = [record for distance, record in nearest if distance == best]
        tier = TIER_SIMILAR if best <= WARN_NAME_EDITS else TIER_NEAR
        return tier, f"最近差 {best} 次字符修改", records
    return TIER_UNKNOWN, f"与图鉴名字差距超过 {MAX_NAME_EDITS} 次字符修改", []


def _judge(
    ctx: RunContext,
    name: str,
    catalog: list[tuple[str, str]],
    keywords: set[str],
    preferences: dict[str, str],
    buy_unrecorded: bool,
    extra: dict,
    types: dict,
) -> tuple[str, str]:
    """对一件饰品商品给出 (buy|skip, 简短原因)：只读文字与设置，不做任何输入。"""
    if not _norm(name):
        return DECISION_SKIP, "名字为空"
    if not catalog and not extra:
        return DECISION_SKIP, "当前语言的饰品名字池为空"
    tier, note, matches = _ocr_matches(name, catalog, extra, types)
    if tier == TIER_SIMILAR:
        nearest = "；".join(
            f"{label!r}（{gift_id} / {archetype}）" for gift_id, archetype, label in matches
        )
        ctx.log(
            f"饰品商品 {name!r} 与名单里的名字都不完全相等，最近的是 {nearest}（{note}）；"
            "只当现场证据记录，不按最近名字纠正判定",
            level="warning",
        )
    elif tier == TIER_NEAR:
        ctx.log(
            f"饰品商品 {name!r} 与名单里的名字都不完全相等（{note}），按未记录饰品处理",
            level="debug",
        )
    if tier in (TIER_SIMILAR, TIER_NEAR, TIER_UNKNOWN):
        if buy_unrecorded:
            return DECISION_BUY, "未记录饰品，「优先购买未记录饰品」已打开"
        return DECISION_SKIP, "未记录饰品，按设置不买"
    unique = {item[0]: item for item in matches}
    if len(unique) > 1:
        return DECISION_SKIP, "同时匹配多个图鉴条目"
    if any(preferences.get(item[0]) == PREFERENCE_CONSUME for item in unique.values()):
        return DECISION_SKIP, "优先消耗（留给商店融合）"
    own = [item for item in unique.values() if _archetype_key(item[1]) in keywords]
    if own:
        return DECISION_BUY, f"流派 {_archetype_key(own[0][1])} 在购买范围内"
    if any(preferences.get(item[0]) == PREFERENCE_PREFER for item in unique.values()):
        return DECISION_BUY, "优先获取（不受流派限制）"
    if matches:
        return DECISION_SKIP, f"流派 {matches[0][1]} 不在购买范围内"
    return DECISION_SKIP, "没有匹配到图鉴条目"


@step
def execute(ctx: RunContext, *, names: list[str]) -> dict[str, list[str]]:
    """
    对传入的饰品商品名字逐件给出「买 / 不买」结论，返回与输入等长的 decisions 与 reasons。
    - 设置只读一次（队伍购买流派、饰品配置偏好、未记录饰品开关、当前语言的名称池）；
    - 每件商品只做文字匹配，不截图、不点击、不读写已处理记录；
    - 结论为 buy／skip，reason 是写进上层日志与已处理记录的简短原因。
    """
    keywords = _shop_keywords(ctx)
    preferences = _gift_mirror(ctx)
    locale = _settings(ctx).get(RUNTIME_KEY, {}).get("shop_gift_language")
    aliases = (
        ctx.action("observe.list_asset_aliases", group=f"mirror/gift/_names/{locale}")
        if locale in ("en", "zh_CN")
        else {}
    ) or {}
    extra, types = _ocr_catalog(ctx, locale, aliases, preferences)
    catalog = [(alias.rsplit("/", 1)[-1], gift) for alias, gift in aliases.items()]
    # 未命中完整名称时，保留原有乱序比对和近似日志。
    catalog.extend((name, gift) for name, keys in extra.items() for gift in keys)
    if locale == "en":
        # 英文名字池也兼容尚未登记显式英文引用的旧素材名
        registered = set(aliases.values()) | set(types)
        catalog += [
            (leaf, gift) for gift in preferences if gift not in registered
            if not re.fullmatch(r"gift_[0-9a-f]{20}", leaf := _gift_name(gift))
        ]
    preferred_ids = [key for key, value in preferences.items() if value == PREFERENCE_PREFER]
    consume_ids = [key for key, value in preferences.items() if value == PREFERENCE_CONSUME]
    buy_unrecorded = _buy_unrecorded(ctx)
    ctx.log(
        f"饰品判定开始：名字池 {len(catalog)} 条（语言 {locale}）、"
        f"选中购买流派 {sorted(keywords) if keywords else '空（只买优先获取）'}、"
        f"优先获取 {len(preferred_ids)} 件、优先消耗 {len(consume_ids)} 件、"
        f"优先购买未记录饰品 {'开' if buy_unrecorded else '关'}"
    )
    if not catalog and not extra:
        ctx.log("当前语言的饰品名字池为空，本次判定全部按不买处理", level="warning")

    decisions: list[str] = []
    reasons: list[str] = []
    buys: list[str] = []
    skips: list[str] = []
    for name in names:
        decision, reason = _judge(ctx, str(name), catalog, keywords, preferences, buy_unrecorded, extra, types)
        decisions.append(decision)
        reasons.append(reason)
        (buys if decision == DECISION_BUY else skips).append(f"{name!r}（{reason}）")
    if names:
        ctx.log(
            f"商品区一次判定 {len(names)} 件饰品：要买 {len(buys)} 件"
            + (f" {'、'.join(buys)}" if buys else "")
            + f"；不买 {len(skips)} 件" + (f" {'、'.join(skips)}" if skips else "")
        )
    return {"decisions": decisions, "reasons": reasons}

GIFT_LAYOUT = 3
