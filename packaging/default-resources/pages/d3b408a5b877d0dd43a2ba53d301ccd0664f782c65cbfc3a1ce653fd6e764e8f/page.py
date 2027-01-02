"""镜牢设置页：队伍顺序、星光强化、结算、商店设置、饰品、主题包与楼层饰品 debuff 规避。

队伍顺序只有一份配置：页面资源 team_order.teams。工作流每场领取奖励后直接把轮换后的完整顺序
写回这份资源，页面按同一份显示，运行也按同一份取第一支队伍；不再有 rotation／next_team 指针，
也不保存「轮换中」标记。分页在可见时每秒跟随该资源刷新，所以工作流改动后页面会同步。

饰品列表按官方图鉴和主素材共同生成，每行汇总各语言名称。名称引用来自共享素材库，偏好按主素材路径保存。

饰品列表按批创建：首屏只建一批，真正划到列表底部才补下一批；行图标始终取该素材目录的第一张图，
缺图（素材库里没有这张图、读不出或校验不符）的行在图标最左端显示黄色三角形「！」；
多图候选（同一饰品存了多张图）是正常状态，不画警告符号，只用文字说明并可用「多图候选」筛选项单独查看。

主题包由素材库 mirror/theme_pack/<名字> 派生。页面用本地零协会映射合并中英文素材，
未匹配素材保留独立偏好；卡片按批创建，封面在创建卡片时才从素材库读取。

楼层 Acquire E.G.O Gift 页的 Mounting Trials debuff 规避顺序由本页独立的「楼层饰品」标签配置
（settings 键 floor_gift_debuffs，存游戏内英文关键词原文），工作流按这份顺序先点要规避的卡片。
"""
from copy import deepcopy
from datetime import datetime, timezone
from functools import partial
import hashlib
from http.client import HTTPException
from io import BytesIO
from pathlib import Path, PureWindowsPath
import json
import re
import unicodedata
import uuid
from urllib.parse import urlsplit
from urllib.request import Request
from zipfile import BadZipFile, ZipFile

from lalc import normalize_match_text
from lalc.gift_catalog import (
    GIFT_ASSET_GROUP, GIFT_PREFERENCES, GIFT_PREFERENCE_DEFAULT, GIFT_SCHEMA,
    SHOP_GIFTS_KEY, THEME_MAPPING_RESOURCE, SOURCE_ERRORS, _GiftModel, _catalog_with_assets,
    _check_gift_config, _gift_alias_label, _gift_aliases, _gift_keyword_key, _gift_label_key,
    _gift_library, _gift_main_groups, _gift_names, _gift_ocr_index, _gift_settings,
    _local_game, _read_gift_assets, _read_official_gifts, _restore_gift_preferences, _unique_hashes,
)
from lalc.assets import ASSET_REF, GIFT_NAMES, AssetLibrary, asset_name, game_language
from lalc.framework_update import _json, _mirror, _read_cdk, urlopen
from lalc.gift_asset_merge import commit_gift_merge, gift_merge_plan
from lalc.process_lock import ProcessLock
from lalc.runtime import atomic_write_json
from lalc.user_pages import UserSettings
from lalc.work_files import create_work_directory
from lalc.game_version import discover_steam_roots, installation, load_steam_root


from PySide6.QtCore import QEvent, QModelIndex, QSignalBlocker, QUrl, QObject, QRectF, QSize, QThreadPool, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPainterPath, QPen, QPixmap, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCompleter,
    QDialog,
    QFrame,
    QHBoxLayout,
    QGridLayout,
    QLayout,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTabWidget,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    DoubleSpinBox,
    FluentIcon,
    IconWidget,
    EditableComboBox,
    LineEdit,
    Pivot,
    PrimaryPushButton,
    PushButton,
    SpinBox,
    StrongBodyLabel,
    SwitchButton,
    TitleLabel,
    CustomStyleSheet,
    qconfig,
    setCustomStyleSheet,
)

PAGE_ID = "mirror.settings"
PAGE_NAME = "Mirror Dungeons"
PAGE_NAMES = {"zh_CN": "镜牢", "en_US": "Mirror Dungeons"}
PAGE_SETTINGS_GROUPS = {
    "gifts": {"names": {"zh_CN": "饰品配置", "en_US": "Gift settings"},
              "fields": {"shop_gifts": ["preferences"]}},
    "theme_packs": {"names": {"zh_CN": "主题包", "en_US": "Theme packs"},
                    "fields": {"theme_packs": ["preferences"],
                               "theme_pack_prefer_unexplored": None}},
    "starlight": {"names": {"zh_CN": "星光强化", "en_US": "Starlight"},
                  "fields": {"star_levels": [], "star_selected": None}},
    "floor_debuffs": {"names": {"zh_CN": "楼层 DEBUFF", "en_US": "Floor debuffs"},
                      "fields": {"floor_gift_debuffs": None}},
    "shop": {"names": {"zh_CN": "商店设置", "en_US": "Shop settings"},
             "fields": {"shop_cost_threshold": None, "shop_stop_gift_slots": None,
                        "shop_buy_unrecorded_gifts": None,
                        "shop_skill_replace": None, "shop_buy_gifts": None,
                        "shop_gift_maintain_timing": None,
                        "shop_fuse_maintain_gifts": None, "shop_fuse_gifts": None}},
    "difficulty": {"names": {"zh_CN": "难度", "en_US": "Difficulty"},
                   "fields": {"difficulty": None}},
}
# 页面图标：镜牢副本探索（肉鸽玩法），使用 qfluentwidgets 的 Game 图标
PAGE_ICON = FluentIcon.GAME

# 任务 ID 必须出现在 Plan 模块级字面量 SUPPORTED_TASK_IDS 中，Dashboard 才会显示
TASKS = [
    {
        "id": "mirror",
        "name": "Mirror Dungeons",
        "show_task_count": True,
        "names": {"zh_CN": "镜牢（Mirror Dungeons）", "en_US": "Mirror Dungeons"},
    },
]

# 结算弹窗处理方式：最右 Claim（领取） / 最左 Give Up Rewards（不领取）
REWARD_MODES = (
    ("claim", "领取奖励（Claim）", "Claim rewards"),
    ("give_up", "不领取奖励（Give Up Rewards）", "Give Up Rewards (do not claim)"),
)
# 结算规则按「本场镜牢的结算结果」分三种条件保存；默认值：胜利领取，失败与未知不领取
SETTLEMENT_RULES_KEY = "reward_rules"
SETTLEMENT_CONDITIONS = (
    ("victory", "胜利结算（Victory）", "Just won (Victory)", "claim"),
    ("defeat", "失败结算（Defeat）", "Just lost (Defeat)", "give_up"),
    ("unknown", "未检测到胜利或失败（Unknown）", "No just-win / just-loss detected (Unknown)", "give_up"),
)

# 镜牢难度：普通／困难（游戏内显示为 NORMAL／HARD）。页面只保存这里的选择；工作流在主题包选择页核对右上角的
# ///NORMAL 或 ///HARD 标签，与这里不一致时点一次难度胶囊的箭头切换，这两种状态本质是同一按钮的两种形态。
DIFFICULTY_KEY = "difficulty"
DIFFICULTY_VALUES = (
    ("normal", "普通", "Normal"),
    ("hard", "困难", "Hard"),
)
DIFFICULTY_DEFAULT = "normal"

# 队伍数量与「队伍配置」页一致：那边编辑每个队伍的罪人与镜牢饰品配置，这里只选使用顺序
MAX_TEAMS = 40
# 队伍顺序的唯一存储：页面资源 team_order.teams。页面显示、页面保存与运行选队都只读写这一份；
# 旧的 mirror_teams／mirror_team 设置键已彻底删除，避免页面保存再覆盖工作流的轮换结果。
ORDER_RESOURCE = "team_order"
ORDER_TEAMS_KEY = "teams"

# 商店 Cost 阈值只用于商品处理完后决定是否刷新，工作流沿用原设置键。
# 开发者要求最低 300：输入框与恢复逻辑都把更小的值（含旧配置里的 0）按 300 处理。
SHOP_COST_KEY = "shop_cost_threshold"
MIN_SHOP_COST = 300
DEFAULT_SHOP_COST = MIN_SHOP_COST
MAX_SHOP_COST = 99999
# 商店设置「停止刷新的剩余技能或饰品栏位」：商店里未买下的技能替换栏位与未买下的饰品栏位合计
# 只剩不多于这么多个时，即使 Cost 高于阈值也不再刷新，直接退出购买循环（默认 1）。
# 0 表示不启用这条规则，仍只按 Cost 阈值决定是否刷新。
# 设置键名沿用 shop_stop_gift_slots：已保存的旧值继续有效，只改显示名与含义。
SHOP_STOP_GIFT_SLOTS_KEY = "shop_stop_gift_slots"
MIN_SHOP_STOP_GIFT_SLOTS = 0
DEFAULT_SHOP_STOP_GIFT_SLOTS = 1
MAX_SHOP_STOP_GIFT_SLOTS = 8
# 商店设置「优先购买未记录饰品」：名字不在饰品图鉴里的商品也购买，默认关闭。
SHOP_UNRECORDED_KEY = "shop_buy_unrecorded_gifts"
DEFAULT_SHOP_UNRECORDED = False
# 商店自动动作开关：工作流按这些键跳过对应动作，其余流程不变。
# 技能替换＝自动购买技能替换商品；购买饰品＝自动购买本队流派／优先获取的饰品；
# 融合饰品＝购买循环结束后在商店执行一次 Fuse Gifts。
SHOP_SKILL_REPLACE_KEY = "shop_skill_replace"
SHOP_BUY_GIFTS_KEY = "shop_buy_gifts"
SHOP_FUSE_GIFTS_KEY = "shop_fuse_gifts"
DEFAULT_SHOP_SWITCH = True
SHOP_SWITCHES = (
    (SHOP_SKILL_REPLACE_KEY, "技能替换", "Skill replace",
     "打开后按「队伍配置」自动购买技能替换商品；关闭后不再打开技能替换弹窗，商店里只处理饰品。",
     "When enabled, skill replacements configured per team are bought automatically; when off, "
     "no replace popup is opened and only gifts are handled."),
    (SHOP_BUY_GIFTS_KEY, "购买饰品", "Buy gifts",
     "打开后按队伍流派与「饰品配置」自动购买饰品；关闭后不再点开饰品商品，也不为找饰品刷新。",
     "When enabled, gifts are bought by team archetype and gift preferences; when off, gift "
     "offers are neither opened nor refreshed for."),
    (SHOP_FUSE_GIFTS_KEY, "融合饰品", "Fuse gifts",
     "打开后购买结束仍会在商店执行一次 Fuse Gifts；关闭后跳过融合，按「饰品自维护」设置处理后离开商店。",
     "When enabled, one Fuse Gifts pass runs after buying; when off, fusion is skipped and the "
     "shop is left after gift self-maintenance, if that is enabled."),
)
# 商店设置「饰品自维护」时点：融合前＝购买结束、融合开始前先跑一次 Sell 饰品自维护；
# 融合后＝融合结束、离开商店前自维护（默认，与旧版「融合前自维护」关闭时的流程一致）。
# 关闭＝完全跳过自维护，不打开 Sell 弹窗、不收录新饰品，已收录的饰品照常识别。
# 同一楼层只自维护一次，两种时点共用工作流的 SELL_GIFT_MAINTAINED 标记。
# 新键是 shop_gift_maintain_timing；旧布尔键 shop_fuse_maintain_gifts 继续读写做兼容
# （True 对应融合前、False 对应融合后），旧配置首次打开页面时按它迁移。
SHOP_MAINTAIN_TIMING_KEY = "shop_gift_maintain_timing"
SHOP_MAINTAIN_BEFORE_FUSE = "before_fuse"
SHOP_MAINTAIN_AFTER_FUSE = "after_fuse"
SHOP_MAINTAIN_OFF = "off"
SHOP_MAINTAIN_TIMINGS = (
    (SHOP_MAINTAIN_BEFORE_FUSE, "融合前", "Before fusion"),
    (SHOP_MAINTAIN_AFTER_FUSE, "融合后", "After fusion"),
    (SHOP_MAINTAIN_OFF, "关闭", "Off"),
)
SHOP_MAINTAIN_TIMING_DEFAULT = SHOP_MAINTAIN_AFTER_FUSE
SHOP_FUSE_MAINTAIN_KEY = "shop_fuse_maintain_gifts"
THEME_PACKS_KEY = "theme_packs"
# 总览最后一张「主题包」卡片编辑按钮左边的选项：优先探索还没有探索过的主题卡包，默认关闭。
# 单独保存顶层键（工作流按 settings["mirror.settings"]["theme_pack_prefer_unexplored"] 读取）；
# 页面只保存这个选择，什么算「未探索」由工作流判定。
THEME_PACK_UNEXPLORED_KEY = "theme_pack_prefer_unexplored"
DEFAULT_THEME_PACK_UNEXPLORED = False
THEME_PACK_ASSET_GROUP = "mirror/theme_pack"
THEME_PACK_PREFERENCES_KEY = "preferences"
THEME_ID_PREFIX = "@llc:"
THEME_AUTO_ATTEMPT = "mirrorThemeMappingAutoAttempted"
THEME_PACK_PREFERENCES = (
    ("default", "默认选择", "Default"),
    ("prefer", "优先选择", "Prioritize"),
    ("avoid", "尽量不选", "Avoid if possible"),
)
THEME_PACK_PREFERENCE_DEFAULT = "default"
# 卡片固定三列；首屏只建一批，真正划到底部才补下一批，封面在创建卡片时读取
THEME_PACK_BATCH = 12
# 封面显示尺寸（等比缩放）
THEME_PACK_COVER_WIDTH = 140
THEME_PACK_COVER_HEIGHT = 162

# 饰品获取偏好：「优先获取」用于商店里优先买入，「优先消耗」用于优先消耗掉，其余按默认处理。
# 键是素材逻辑名（mirror/gift/<ID>），工作流按同一个 id 读取。
GIFT_PREFERENCE_KEY = "preferences"
# 饰品列表分批渲染：首屏只建 20 行，真正划到列表底部才补下一批（一次到底只补一批）
GIFT_PAGE_SIZE = 20
# 行图标尺寸与缺图行右侧饰品图的尺寸：缺图行把图标左端留给黄色三角形「！」，其余行（含多图候选）铺满
GIFT_ICON_SIZE = 48
GIFT_ART_SIZE = 32
# 流派目录名 → 中文显示名（页面显示用，不影响工作流判断）
GIFT_KEYWORDS_ZH = {
    "bleed": "流血", "burn": "烧伤", "rupture": "破裂", "poise": "呼吸法",
    "tremor": "震颤", "blunt": "打击", "pierce": "突刺", "slash": "斩击",
    "charge": "充能", "sinking": "沉沦", "sink": "沉沦",
    "keywordless": "泛用", "vestige": "痕迹",
}

# 楼层 Acquire E.G.O Gift 页的 Mounting Trials debuff 规避顺序：
# 越靠前的 debuff 越先被规避——工作流先点带它的卡片，再用后面的点击把选择覆盖下去。
# 存储的是游戏内英文关键词原文（设置键 floor_gift_debuffs），
# 工作流按「去掉空白与符号、转小写」的规则匹配卡片上的 trial 文字。
FLOOR_DEBUFFS_KEY = "floor_gift_debuffs"
# 规避顺序的最大条数：只用于限制数据量，不参与业务判断
FLOOR_DEBUFFS_MAX = 24
# 已知的 trial debuff：第一项是英文关键词（存储值），后两项只用于本页显示
FLOOR_DEBUFF_CATALOG = (
    ("coin power", "硬币威力（Coin Power）", "Coin Power"),
    ("clash power", "拼点威力（Clash Power）", "Clash Power"),
    ("base power", "基础威力（Base Power）", "Base Power"),
    ("offense level", "攻击等级（Offense Level）", "Offense Level"),
    ("final power", "最终威力（Final Power）", "Final Power"),
    ("damage dealt", "造成伤害（Damage Dealt）", "Damage Dealt"),
    ("damage taken", "承受伤害（Damage Taken）", "Damage Taken"),
    ("defense level", "防御等级（Defense Level）", "Defense Level"),
    ("max hp", "最大生命（Max HP）", "Max HP"),
)
# 默认规避顺序：Coin Power → Clash Power → Base Power → Offense Level → Final Power，
# 后面追加 Damage Dealt → Damage Taken → Defense Level → Max HP
FLOOR_DEBUFFS_DEFAULT = tuple(keyword for keyword, _, _ in FLOOR_DEBUFF_CATALOG)

# 寻路节点权重：七类节点分数（0-99，允许同分）与从相邻行进入时的成本系数；
# 三列寻路按节点分数之和比较第一列各候选，分数越低越优先。
PATH_WEIGHTS_KEY = "path_node_weights"
PATH_WEIGHT_KEYS = ("shop", "event", "regular", "elite", "focused", "abnormality", "boss")
PATH_WEIGHT_LABELS = {
    "shop": ("商店（shop）", "Shop"),
    "event": ("事件（event）", "Event"),
    "regular": ("普通遭遇（regular encounter）", "Regular Encounter"),
    "elite": ("精英遭遇（elite encounter）", "Elite Encounter"),
    "focused": ("集中遭遇（focused encounter）", "Focused Encounter"),
    "abnormality": ("异想体遭遇（abnormality encounter）", "Abnormality Encounter"),
    "boss": ("首领（boss）", "Boss"),
}
PATH_WEIGHT_DEFAULTS = {
    "shop": 0,
    "event": 1,
    "regular": 3,
    "elite": 6,
    "focused": 9,
    "abnormality": 15,
    "boss": 15,
}
PATH_WEIGHT_MIN = 0
PATH_WEIGHT_MAX = 99
PATH_INTERLEAVE_DEFAULT = 1.5
PATH_INTERLEAVE_MIN = 0.5
PATH_INTERLEAVE_MAX = 10.0

# 星光强化每张卡两个独立维度：档位（x=0 / +=1 / ++=2）与启用对勾；
# 重复点击已生效的 + / ++ 只把档位退回 0，不改动对勾与 x；
# x 与对勾重复点击不会取消，整体取消统一走 x；
# 档位沿用旧字段 star_levels，启用状态另存 star_selected，旧配置没有该字段时按档位 > 0 推断
STAR_LEVELS_KEY = "star_levels"
STAR_ENABLED_KEY = "star_selected"
# 星光卡片排列：固定两行、每行 5 张
STAR_COLUMNS = 5

# 键按游戏卡片从左至右、从上至下固定，图片编号与用户提供的资源一致。
STAR_CARDS = (
    ("star_of_the_beginning", "起始之星", "Star of the Beginning"),
    ("cumulating_starcloud", "积聚星云", "Cumulating Starcloud"),
    ("interstellar_travel", "星际旅行", "Interstellar Travel"),
    ("star_shower", "流星雨", "Star-shower"),
    ("binary_star_shop", "双星商店", "Binary Star-shop"),
    ("moon_star_shop", "月星商店", "Moon Star-shop"),
    ("favor_of_the_nebulae", "星云眷顾", "Favor of the Nebulae"),
    ("starlight_guidance", "星光指引", "Starlight Guidance"),
    ("chance_comet", "机遇彗星", "Chance Comet"),
    ("perfected_possibility", "完美可能性", "Perfected Possibility"),
)


def _restore_star_levels(raw):
    """仅接受已知卡片的整数目标档位；旧配置默认全部不选。"""
    raw = raw if isinstance(raw, dict) else {}
    return {key: raw[key] if type(raw.get(key)) is int and raw[key] in (0, 1, 2) else 0
            for key, _, _ in STAR_CARDS}


def _restore_star_enabled(raw, levels):
    """读取对勾（启用）状态：只接受已知卡片键；旧配置没有该字段时按档位 > 0 推断。"""
    if isinstance(raw, list):
        known = {key for key, _, _ in STAR_CARDS}
        return {str(item) for item in raw if str(item) in known}
    return {key for key, level in levels.items() if level > 0}


def _restore_settlement_rules(raw):
    """只接受 victory／defeat／unknown 三个条件的已知取值；缺失或非法时按各自默认值处理。"""
    raw = raw if isinstance(raw, dict) else {}
    restored = {}
    for key, _, _, default in SETTLEMENT_CONDITIONS:
        value = str(raw.get(key) or "").strip().lower()
        restored[key] = value if value in ("claim", "give_up") else default
    return restored


def _restore_difficulty(raw) -> str:
    """读取镜牢难度：只接受 normal／hard，缺失或非法时按普通处理（游戏默认就是普通）。"""
    value = str(raw or "").strip().lower()
    allowed = {item[0] for item in DIFFICULTY_VALUES}
    return value if value in allowed else DIFFICULTY_DEFAULT


def _restore_shop_cost(raw) -> int:
    """读取商店刷新使用的 Cost 阈值；缺失、非法、低于下限或越界时退回 300。"""
    text = str(raw if raw is not None else DEFAULT_SHOP_COST).strip()
    if not text.isdigit():
        return DEFAULT_SHOP_COST
    cost = int(text)
    return cost if MIN_SHOP_COST <= cost <= MAX_SHOP_COST else DEFAULT_SHOP_COST


def _restore_shop_stop_gift_slots(raw) -> int:
    """读取「停止刷新的剩余技能或饰品栏位」；缺失、非非负整数或超出上限时按默认值 1 处理。"""
    text = str(raw if raw is not None else DEFAULT_SHOP_STOP_GIFT_SLOTS).strip()
    if not text.isdigit():
        return DEFAULT_SHOP_STOP_GIFT_SLOTS
    slots = int(text)
    return (
        slots
        if MIN_SHOP_STOP_GIFT_SLOTS <= slots <= MAX_SHOP_STOP_GIFT_SLOTS
        else DEFAULT_SHOP_STOP_GIFT_SLOTS
    )


def _restore_shop_unrecorded(raw) -> bool:
    """读取「优先购买未记录饰品」开关；只接受布尔值，缺失或非法时按关闭处理。"""
    return raw if isinstance(raw, bool) else DEFAULT_SHOP_UNRECORDED


def _restore_shop_switch(raw, default: bool = DEFAULT_SHOP_SWITCH) -> bool:
    """读取商店自动动作开关；只接受布尔值，缺失或非法时按 default 处理（原有开关默认开启）。"""
    return raw if isinstance(raw, bool) else default


def _restore_shop_maintain_timing(raw, legacy=None) -> str:
    """
    读取「饰品自维护」时点：只接受融合前／融合后／关闭。
    新键缺失或非法时按旧开关 shop_fuse_maintain_gifts 迁移（True→融合前、False→融合后），
    两者都没有时按融合后处理，与旧版默认流程一致。
    """
    allowed = {item[0] for item in SHOP_MAINTAIN_TIMINGS}
    value = str(raw or "").strip().casefold()
    if value in allowed:
        return value
    if isinstance(legacy, bool):
        return SHOP_MAINTAIN_BEFORE_FUSE if legacy else SHOP_MAINTAIN_AFTER_FUSE
    return SHOP_MAINTAIN_TIMING_DEFAULT


def _restore_theme_pack_preferences(raw):
    """只接受三个已知取值；旧配置里的名称标签与固定 id 图鉴一律丢弃。"""
    raw = raw if isinstance(raw, dict) else {}
    allowed = {value for value, _, _ in THEME_PACK_PREFERENCES}
    return {str(key): str(value) for key, value in raw.items() if str(value) in allowed}


def _restore_theme_pack_unexplored(raw) -> bool:
    """读取「优先探索未探索卡包」开关；只接受布尔值，缺失或非法时按关闭处理。"""
    return raw if isinstance(raw, bool) else DEFAULT_THEME_PACK_UNEXPLORED


def _choice_index(mode: str) -> int:
    """返回结算处理方式对应的下拉序号，未知值退回第一条。"""
    for index, (value, _, _) in enumerate(REWARD_MODES):
        if value == mode:
            return index
    return 0


def _team_name(context, team: int) -> str:
    """队伍显示名，与「队伍配置」页保持一致（队伍 1 ~ 队伍 40）。"""
    return context.translate(f"队伍 {team}", f"Team {team}")


def _team_number(value) -> int:
    """把配置里的队伍值转成 1~MAX_TEAMS 的整数，非法值返回 0。"""
    text = str(value).strip()
    if not text.isdigit():
        return 0
    team = int(text)
    return team if 1 <= team <= MAX_TEAMS else 0


def _debuff_key(text) -> str:
    """把 debuff 关键词规范成可比较形式：去掉空白与符号并转小写，与工作流匹配规则一致。"""
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def _restore_floor_debuffs(raw) -> list[str]:
    """
    读取楼层饰品的 debuff 规避顺序：按原顺序去重，只保留能规范化出内容的条目。
    字段缺失（旧配置）时用默认顺序；显式保存的空列表表示不规避任何 debuff。
    """
    if not isinstance(raw, list):
        return list(FLOOR_DEBUFFS_DEFAULT)
    restored: list[str] = []
    keys = set()
    for item in raw:
        text = str(item).strip()
        key = _debuff_key(text)
        if not key or key in keys:
            continue
        keys.add(key)
        restored.append(text)
    return restored[:FLOOR_DEBUFFS_MAX]


def _restore_path_weights(raw) -> dict:
    """读取寻路节点权重与可能交错线路成本；缺失或非法值逐项回落默认值。"""
    raw = raw if isinstance(raw, dict) else {}
    saved = raw.get("weights") if isinstance(raw.get("weights"), dict) else {}
    weights = {}
    for kind in PATH_WEIGHT_KEYS:
        value = saved.get(kind)
        weights[kind] = (
            value
            if isinstance(value, int) and not isinstance(value, bool)
            and PATH_WEIGHT_MIN <= value <= PATH_WEIGHT_MAX
            else PATH_WEIGHT_DEFAULTS[kind]
        )
    cost = raw.get("interleave_cost")
    cost = (
        float(cost)
        if isinstance(cost, (int, float)) and not isinstance(cost, bool)
        and PATH_INTERLEAVE_MIN <= float(cost) <= PATH_INTERLEAVE_MAX
        else PATH_INTERLEAVE_DEFAULT
    )
    return {"weights": weights, "interleave_cost": cost}


def _path_weight_name(context, kind) -> str:
    """节点类型的中英文显示名；未知类型直接显示键名。"""
    zh, en = PATH_WEIGHT_LABELS.get(kind, (kind, kind))
    return context.translate(zh, en)


def _debuff_label(context, keyword) -> str:
    """已知 debuff 显示中英文名，自定义关键词直接显示原文。"""
    key = _debuff_key(keyword)
    for catalog_keyword, zh, en in FLOOR_DEBUFF_CATALOG:
        if _debuff_key(catalog_keyword) == key:
            return context.translate(zh, en)
    return str(keyword).strip()


def _list_style(widget: QListWidget) -> None:
    """让原生列表使用宿主表面与 Fluent 选中色。"""
    style = (
        "QListWidget { border: 1px solid palette(mid); border-radius: 8px;"
        " background-color: palette(base); }"
        "QListWidget::item { padding: 5px 8px; }"
        "QListWidget::item:selected { background-color: --ThemeColorPrimary; color: #101820; }"
    )
    CustomStyleSheet(widget).setCustomStyleSheet(style, style).apply(widget)


def _paint_warning_mark(painter: QPainter) -> None:
    """在图标左端画黄色三角形「！」：只在缺图行显示，多图候选不画警告符号。"""
    triangle = QPainterPath()
    triangle.moveTo(7.0, 1.2)
    triangle.lineTo(14.0, 14.2)
    triangle.lineTo(0.0, 14.2)
    triangle.closeSubpath()
    painter.setPen(QPen(QColor("#8a5a00"), 1.0))
    painter.setBrush(QColor("#f5c542"))
    painter.drawPath(triangle)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#3a2a06"))
    painter.drawRoundedRect(QRectF(6.1, 5.2, 1.8, 4.8), 0.9, 0.9)
    painter.drawEllipse(QRectF(6.1, 11.0, 1.8, 1.8))


class TeamPickerDialog(QDialog):
    """双栏队伍选择器：左侧可用队伍（可搜索、点击勾选），右侧已选队伍（可拖拽排序）。"""

    def __init__(self, context, selected, parent=None):
        super().__init__(parent)
        self._context = context
        self._teams: list[int] = list(selected)
        self.setWindowTitle(context.translate("选择队伍", "Select teams"))
        self.setMinimumSize(760, 560)
        self._build_ui()
        self._render_available()
        for team in self._teams:
            self._append_order_item(team)
        self._sync_from_order()

    # ---------- 构建界面 ----------
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(10)

        head = QHBoxLayout()
        title = BodyLabel(
            self._context.translate(
                "选择参与镜牢的队伍，并调整使用顺序", "Pick teams for Mirror Dungeons and set the order"
            )
        )
        head.addWidget(title, 1)
        self._counter = CaptionLabel("")
        head.addWidget(self._counter, 0)
        root.addLayout(head)

        columns = QHBoxLayout()
        columns.setSpacing(14)
        columns.addLayout(self._build_available_column(), 1)
        columns.addLayout(self._build_order_column(), 1)
        root.addLayout(columns, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        cancel = PushButton(self._context.translate("取消", "Cancel"))
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        confirm = PrimaryPushButton(self._context.translate("确定", "OK"))
        confirm.clicked.connect(self.accept)
        footer.addWidget(confirm)
        root.addLayout(footer)

    def _build_available_column(self):
        """左栏：可用队伍，搜索框 + 可滚动列表，点击行即勾选/取消。"""
        column = QVBoxLayout()
        column.setSpacing(6)
        column.addWidget(BodyLabel(self._context.translate("可用队伍", "Available teams")))
        self._search = LineEdit(self)
        self._search.setPlaceholderText(
            self._context.translate("按编号或名称搜索…", "Search by number or name…")
        )
        self._search.textChanged.connect(self._render_available)
        column.addWidget(self._search)

        self._available_list = QListWidget(self)
        _list_style(self._available_list)
        self._available_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._available_list.setMinimumHeight(360)
        self._available_list.itemClicked.connect(self._toggle_team)
        column.addWidget(self._available_list, 1)

        hint = CaptionLabel(
            self._context.translate(
                "点击队伍即加入右侧；再次点击取消。",
                "Click a team to add it on the right; click again to remove it.",
            )
        )
        hint.setWordWrap(True)
        column.addWidget(hint)
        return column

    def _build_order_column(self):
        """右栏：已选队伍，按使用顺序展示，可拖拽、上移/下移、移除或清空。"""
        column = QVBoxLayout()
        column.setSpacing(6)

        head = QHBoxLayout()
        head.addWidget(
            BodyLabel(self._context.translate("已选队伍（循环设置）", "Selected teams (configured cycle)"))
        )
        head.addStretch(1)
        self._clear_button = PushButton(self._context.translate("清空", "Clear"))
        self._clear_button.clicked.connect(self._clear_all)
        head.addWidget(self._clear_button)
        column.addLayout(head)

        self._order_list = QListWidget(self)
        _list_style(self._order_list)
        self._order_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._order_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self._order_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._order_list.setDropIndicatorShown(True)
        self._order_list.setMinimumHeight(360)
        self._order_list.model().rowsMoved.connect(self._on_rows_moved)
        self._order_list.currentRowChanged.connect(self._update_buttons)
        column.addWidget(self._order_list, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self._up_button = PushButton(self._context.translate("↑ 上移", "↑ Up"))
        self._up_button.clicked.connect(lambda: self._move_current(-1))
        buttons.addWidget(self._up_button)
        self._down_button = PushButton(self._context.translate("↓ 下移", "↓ Down"))
        self._down_button.clicked.connect(lambda: self._move_current(1))
        buttons.addWidget(self._down_button)
        self._remove_button = PushButton(self._context.translate("移除", "Remove"))
        self._remove_button.clicked.connect(self._remove_current)
        buttons.addWidget(self._remove_button)
        buttons.addStretch(1)
        column.addLayout(buttons)

        hint = CaptionLabel(
            self._context.translate(
                "可直接拖拽调整顺序，或用上移/下移精调；移除只影响本次镜牢使用顺序。",
                "Drag to reorder, or fine-tune with Up/Down. Removing only affects this mirror run order.",
            )
        )
        hint.setWordWrap(True)
        column.addWidget(hint)
        return column

    # ---------- 左栏：可用队伍 ----------
    def _available_text(self, team: int) -> str:
        """左侧一行文字：已选队伍前面带勾选标记，未选留出同样宽度。"""
        marker = "✓" if team in self._teams else "　"
        return f"{marker}  {_team_name(self._context, team)}"

    def _matches_query(self, team: int, query: str) -> bool:
        """按编号或名称匹配：纯数字按编号包含匹配，其余按中英文名称匹配。"""
        if not query:
            return True
        if query.isdigit():
            return query in str(team)
        name = _team_name(self._context, team).lower()
        return query in name or query in str(team)

    def _style_available_item(self, item: QListWidgetItem, selected: bool) -> None:
        """已选队伍加粗，配合勾选标记一起表示选中状态。"""
        font = item.font()
        font.setBold(selected)
        item.setFont(font)

    def _render_available(self, *args):
        """按搜索词重建左侧列表；搜索变化时滚动位置可以回到顶部。"""
        query = self._search.text().strip().lower()
        self._available_list.clear()
        for team in range(1, MAX_TEAMS + 1):
            if not self._matches_query(team, query):
                continue
            item = QListWidgetItem(self._available_text(team))
            item.setData(Qt.ItemDataRole.UserRole, team)
            self._style_available_item(item, team in self._teams)
            self._available_list.addItem(item)

    def _refresh_available_marks(self):
        """只刷新左侧文字的勾选标记，不重建列表，保持滚动位置。"""
        for row in range(self._available_list.count()):
            item = self._available_list.item(row)
            team = int(item.data(Qt.ItemDataRole.UserRole))
            item.setText(self._available_text(team))
            self._style_available_item(item, team in self._teams)

    def _toggle_team(self, item: QListWidgetItem):
        """点击左侧队伍：未选则追加到执行顺序末尾，已选则从右侧移除。"""
        team = int(item.data(Qt.ItemDataRole.UserRole))
        if team in self._teams:
            row = self._order_row(team)
            if row >= 0:
                self._order_list.takeItem(row)
        else:
            self._append_order_item(team)
        self._sync_from_order()

    # ---------- 右栏：已选队伍 ----------
    def _append_order_item(self, team: int):
        """把一个队伍追加到右侧列表末尾，序号由 _renumber_order 统一刷新。"""
        item = QListWidgetItem(_team_name(self._context, team))
        item.setData(Qt.ItemDataRole.UserRole, team)
        self._order_list.addItem(item)

    def _order_row(self, team: int) -> int:
        """返回队伍在右侧列表中的行号，找不到返回 -1。"""
        for row in range(self._order_list.count()):
            if int(self._order_list.item(row).data(Qt.ItemDataRole.UserRole)) == team:
                return row
        return -1

    def _renumber_order(self):
        """按当前行序刷新「1. 队伍 N」前缀。"""
        for row in range(self._order_list.count()):
            item = self._order_list.item(row)
            team = int(item.data(Qt.ItemDataRole.UserRole))
            item.setText(f"{row + 1}. {_team_name(self._context, team)}")

    def _on_rows_moved(self, *args):
        """拖拽完成后延后同步，避免在模型移动过程中改文字。"""
        QTimer.singleShot(0, self._sync_from_order)

    def _move_current(self, delta: int):
        """把当前行上移或下移一位并保持选中。"""
        row = self._order_list.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < self._order_list.count():
            return
        item = self._order_list.takeItem(row)
        self._order_list.insertItem(target, item)
        self._order_list.setCurrentRow(target)
        self._sync_from_order()

    def _remove_current(self):
        """移除右侧当前选中的队伍。"""
        row = self._order_list.currentRow()
        if row < 0:
            return
        self._order_list.takeItem(row)
        if self._order_list.count():
            self._order_list.setCurrentRow(min(row, self._order_list.count() - 1))
        self._sync_from_order()

    def _clear_all(self):
        """清空已选队伍，左侧勾选状态同步取消。"""
        if self._order_list.count() == 0:
            return
        self._order_list.clear()
        self._sync_from_order()

    def _sync_from_order(self):
        """以右侧列表的实际顺序为准，同步已选队伍、序号、计数与按钮可用状态。"""
        self._teams = [
            int(self._order_list.item(row).data(Qt.ItemDataRole.UserRole))
            for row in range(self._order_list.count())
        ]
        self._renumber_order()
        self._refresh_available_marks()
        self._counter.setText(
            self._context.translate(
                f"{len(self._teams)} / {MAX_TEAMS} 已选择", f"{len(self._teams)} / {MAX_TEAMS} selected"
            )
        )
        self._update_buttons()

    def _update_buttons(self, *args):
        """按当前行位置决定上移/下移/移除/清空是否可用。"""
        row = self._order_list.currentRow()
        count = self._order_list.count()
        self._up_button.setEnabled(row > 0)
        self._down_button.setEnabled(0 <= row < count - 1)
        self._remove_button.setEnabled(row >= 0)
        self._clear_button.setEnabled(count > 0)

    def selected_teams(self) -> list[int]:
        """返回用户确认后的有序队伍列表。"""
        return list(self._teams)


class FloorDebuffDialog(QDialog):
    """楼层饰品 debuff 规避顺序：左侧候选（已知 debuff 与自定义关键词），右侧按优先顺序排列。

    右侧列表的顺序就是工作流的点击依据：越靠前越先点带该 debuff 的卡片，让后面的点击覆盖下去。
    只有点「确定」才采用新顺序，取消或关闭保持页面原配置。
    """

    def __init__(self, context, selected, parent=None):
        super().__init__(parent)
        self._context = context
        self._selected: list[str] = [str(item) for item in selected]
        self.setWindowTitle(context.translate("楼层 DEBUFF", "Floor debuffs"))
        self.setMinimumSize(720, 540)
        self._build_ui()
        for keyword in self._selected:
            self._append_item(keyword)
        self._sync_from_order()

    # ---------- 构建界面 ----------
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(10)

        title = BodyLabel(
            self._context.translate(
                "拖动调整规避顺序。硬币、基础、最终、拼点威力 ×3，攻击等级 ×1；同卡相加，同组取最低分。"
                "只影响防御技能的威力按 0 算。",
                "Drag to reorder. Coin, Base, Final, and Clash Power count ×3; Offense Level counts ×1. "
                "Add the values on each card and prefer the lowest score within the group. Defense-only Power counts as 0.",
            )
        )
        title.setWordWrap(True)
        root.addWidget(title)

        columns = QHBoxLayout()
        columns.setSpacing(14)
        columns.addLayout(self._build_available_column(), 1)
        columns.addLayout(self._build_order_column(), 1)
        root.addLayout(columns, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        cancel = PushButton(self._context.translate("取消", "Cancel"))
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        confirm = PrimaryPushButton(self._context.translate("确定", "OK"))
        confirm.clicked.connect(self.accept)
        footer.addWidget(confirm)
        root.addLayout(footer)

    def _build_available_column(self):
        """左栏：已知 debuff 列表（点击加入右侧）+ 自定义关键词输入框。"""
        column = QVBoxLayout()
        column.setSpacing(6)
        column.addWidget(BodyLabel(self._context.translate("可用的 debuff", "Available debuffs")))
        self._search = LineEdit(self)
        self._search.setPlaceholderText(self._context.translate("搜索…", "Search…"))
        self._search.textChanged.connect(self._render_available)
        column.addWidget(self._search)

        self._available_list = QListWidget(self)
        _list_style(self._available_list)
        self._available_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._available_list.setMinimumHeight(300)
        self._available_list.itemClicked.connect(self._toggle_known)
        column.addWidget(self._available_list, 1)

        custom_row = QHBoxLayout()
        custom_row.setSpacing(6)
        self._custom = LineEdit(self)
        self._custom.setPlaceholderText(
            self._context.translate("自定义关键词（游戏内英文原文）", "Custom keyword (in-game English text)")
        )
        custom_row.addWidget(self._custom, 1)
        add = PushButton(self._context.translate("添加", "Add"))
        add.clicked.connect(self._add_custom)
        custom_row.addWidget(add)
        column.addLayout(custom_row)

        hint = CaptionLabel(
            self._context.translate(
                "点击左侧 debuff 加入右侧；自定义关键词按游戏内英文原文填写，参与匹配的只有字母与数字。",
                "Click a debuff to add it on the right. Type custom keywords as they appear in game; "
                "only letters and digits take part in matching.",
            )
        )
        hint.setWordWrap(True)
        column.addWidget(hint)
        return column

    def _build_order_column(self):
        """右栏：规避顺序，可拖拽、上移/下移、移除或清空。"""
        column = QVBoxLayout()
        column.setSpacing(6)

        head = QHBoxLayout()
        head.addWidget(
            BodyLabel(self._context.translate("规避顺序（越靠前越优先）", "Avoidance order (top first)"))
        )
        head.addStretch(1)
        self._clear_button = PushButton(self._context.translate("清空", "Clear"))
        self._clear_button.clicked.connect(self._clear_all)
        head.addWidget(self._clear_button)
        column.addLayout(head)

        self._order_list = QListWidget(self)
        _list_style(self._order_list)
        self._order_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._order_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self._order_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._order_list.setDropIndicatorShown(True)
        self._order_list.setMinimumHeight(300)
        self._order_list.model().rowsMoved.connect(self._on_rows_moved)
        self._order_list.currentRowChanged.connect(self._update_buttons)
        column.addWidget(self._order_list, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self._up_button = PushButton(self._context.translate("↑ 上移", "↑ Up"))
        self._up_button.clicked.connect(lambda: self._move_current(-1))
        buttons.addWidget(self._up_button)
        self._down_button = PushButton(self._context.translate("↓ 下移", "↓ Down"))
        self._down_button.clicked.connect(lambda: self._move_current(1))
        buttons.addWidget(self._down_button)
        self._remove_button = PushButton(self._context.translate("移除", "Remove"))
        self._remove_button.clicked.connect(self._remove_current)
        buttons.addWidget(self._remove_button)
        buttons.addStretch(1)
        column.addLayout(buttons)

        hint = CaptionLabel(
            self._context.translate(
                "可直接拖拽调整顺序，或用上移/下移精调；清空后工作流不再规避任何 debuff。",
                "Drag to reorder or fine-tune with Up/Down. With an empty list the workflow avoids "
                "no debuff at all.",
            )
        )
        hint.setWordWrap(True)
        column.addWidget(hint)
        return column

    # ---------- 左栏：可用 debuff ----------
    def _is_selected(self, keyword) -> bool:
        """按规范化后的关键词判断该项是否已在右侧顺序里。"""
        key = _debuff_key(keyword)
        return any(_debuff_key(item) == key for item in self._selected)

    def _render_available(self, *args):
        """按搜索词重建左侧候选；已加入右侧的候选加粗并带勾选标记。"""
        query = _debuff_key(self._search.text())
        self._available_list.clear()
        for keyword, zh, en in FLOOR_DEBUFF_CATALOG:
            name = self._context.translate(zh, en)
            if query and query not in _debuff_key(name) and query not in _debuff_key(keyword):
                continue
            chosen = self._is_selected(keyword)
            item = QListWidgetItem(f"{'✓' if chosen else '　'}  {name}")
            item.setData(Qt.ItemDataRole.UserRole, keyword)
            font = item.font()
            font.setBold(chosen)
            item.setFont(font)
            self._available_list.addItem(item)

    def _toggle_known(self, item: QListWidgetItem):
        """点击左侧已知 debuff：未加入则追加到顺序末尾，已加入则从右侧移除。"""
        keyword = str(item.data(Qt.ItemDataRole.UserRole))
        key = _debuff_key(keyword)
        for row in range(self._order_list.count()):
            if _debuff_key(self._order_list.item(row).data(Qt.ItemDataRole.UserRole)) == key:
                self._order_list.takeItem(row)
                self._sync_from_order()
                return
        if len(self._selected) < FLOOR_DEBUFFS_MAX:
            self._append_item(keyword)
        self._sync_from_order()

    def _add_custom(self):
        """追加一个自定义关键词；规范化后为空或已存在时忽略并清空输入框。"""
        text = self._custom.text().strip()
        if not _debuff_key(text) or self._is_selected(text) or len(self._selected) >= FLOOR_DEBUFFS_MAX:
            self._custom.clear()
            return
        self._append_item(text)
        self._custom.clear()
        self._sync_from_order()

    # ---------- 右栏：规避顺序 ----------
    def _append_item(self, keyword):
        """把一项加入右侧列表末尾，序号由 _renumber_order 统一刷新。"""
        item = QListWidgetItem(_debuff_label(self._context, keyword))
        item.setData(Qt.ItemDataRole.UserRole, str(keyword))
        self._order_list.addItem(item)

    def _renumber_order(self):
        """按当前行序刷新「1. 名称」前缀。"""
        for row in range(self._order_list.count()):
            item = self._order_list.item(row)
            item.setText(
                f"{row + 1}. {_debuff_label(self._context, item.data(Qt.ItemDataRole.UserRole))}"
            )

    def _on_rows_moved(self, *args):
        """拖拽完成后延后同步，避免在模型移动过程中改文字。"""
        QTimer.singleShot(0, self._sync_from_order)

    def _move_current(self, delta: int):
        """把当前行上移或下移一位并保持选中。"""
        row = self._order_list.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < self._order_list.count():
            return
        item = self._order_list.takeItem(row)
        self._order_list.insertItem(target, item)
        self._order_list.setCurrentRow(target)
        self._sync_from_order()

    def _remove_current(self):
        """移除右侧当前选中的一项。"""
        row = self._order_list.currentRow()
        if row < 0:
            return
        self._order_list.takeItem(row)
        if self._order_list.count():
            self._order_list.setCurrentRow(min(row, self._order_list.count() - 1))
        self._sync_from_order()

    def _clear_all(self):
        """清空规避顺序：表示不规避任何 debuff。"""
        if self._order_list.count() == 0:
            return
        self._order_list.clear()
        self._sync_from_order()

    def _sync_from_order(self):
        """以右侧列表的实际顺序为准，同步已选顺序、序号、左侧勾选与按钮可用状态。"""
        self._selected = [
            str(self._order_list.item(row).data(Qt.ItemDataRole.UserRole))
            for row in range(self._order_list.count())
        ]
        self._renumber_order()
        self._render_available()
        self._update_buttons()

    def _update_buttons(self, *args):
        """按当前行位置决定上移/下移/移除/清空是否可用。"""
        row = self._order_list.currentRow()
        count = self._order_list.count()
        self._up_button.setEnabled(row > 0)
        self._down_button.setEnabled(0 <= row < count - 1)
        self._remove_button.setEnabled(row >= 0)
        self._clear_button.setEnabled(count > 0)

    def selected_debuffs(self) -> list[str]:
        """返回用户确认后的规避顺序（英文关键词原文，可能为空列表）。"""
        return list(self._selected)


class PathWeightsDialog(QDialog):
    """寻路节点权重弹窗：七类节点分数 0-99（允许同分，按分数降序排列）与可能交错线路成本。"""

    def __init__(self, context, current, parent=None):
        super().__init__(parent)
        self._context = context
        restored = _restore_path_weights(current)
        self._weights = dict(restored["weights"])
        self._interleave = float(restored["interleave_cost"])
        self.setWindowTitle(context.translate("寻路节点权重", "Path node weights"))
        self.setMinimumSize(620, 460)
        root = QVBoxLayout(self)
        root.setSpacing(8)
        intro = BodyLabel(
            context.translate(
                "分数越低越优先，允许同分；七行按当前分数降序排列。",
                "Lower scores are preferred and ties are allowed; rows are sorted by the current score "
                "in descending order.",
            )
        )
        intro.setWordWrap(True)
        root.addWidget(intro)
        self._rows_box = QVBoxLayout()
        self._rows_box.setSpacing(4)
        root.addLayout(self._rows_box)
        self._rows = []
        for kind in PATH_WEIGHT_KEYS:
            row = QWidget(self)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(BodyLabel(_path_weight_name(context, kind)), 1)
            spin = SpinBox(row)
            spin.setKeyboardTracking(False)
            spin.setRange(PATH_WEIGHT_MIN, PATH_WEIGHT_MAX)
            spin.setValue(self._weights[kind])
            spin.setMinimumWidth(125)
            spin.editingFinished.connect(lambda: QTimer.singleShot(0, self._reorder))
            layout.addWidget(spin)
            self._rows.append((kind, row, spin))
        self._reorder()

        cost_row = QWidget(self)
        cost_layout = QHBoxLayout(cost_row)
        cost_layout.setContentsMargins(0, 0, 0, 0)
        cost_label = BodyLabel(
            context.translate(
                "可能交错线路成本（从相邻行进入时乘以该系数）",
                "Possible interleaved-route cost (multiplier when entering from an adjacent row)",
            )
        )
        cost_label.setWordWrap(True)
        self._cost = DoubleSpinBox(cost_row)
        self._cost.setRange(PATH_INTERLEAVE_MIN, PATH_INTERLEAVE_MAX)
        self._cost.setSingleStep(0.1)
        self._cost.setDecimals(2)
        self._cost.setValue(self._interleave)
        self._cost.setMinimumWidth(125)
        cost_layout.addWidget(cost_label, 1)
        cost_layout.addWidget(self._cost)
        root.addWidget(cost_row)

        note = CaptionLabel(context.translate(
            "从相邻行进入时，节点分数乘以上面的交错线路成本。",
            "Entering from an adjacent row multiplies that node’s score by the interleaved cost.",
        ))
        note.setWordWrap(True)
        root.addWidget(note)
        root.addStretch(1)

        footer = QHBoxLayout()
        reset = PushButton(context.translate("恢复默认", "Restore defaults"))
        reset.clicked.connect(self._restore_defaults)
        footer.addWidget(reset)
        footer.addStretch(1)
        cancel = PushButton(context.translate("取消", "Cancel"))
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        confirm = PrimaryPushButton(context.translate("确定", "OK"))
        confirm.clicked.connect(self.accept)
        footer.addWidget(confirm)
        root.addLayout(footer)

    def _restore_defaults(self):
        for kind, _, box in self._rows:
            box.setValue(PATH_WEIGHT_DEFAULTS[kind])
        self._cost.setValue(PATH_INTERLEAVE_DEFAULT)
        self._reorder()

    def _reorder(self):
        """按当前分数降序排列七行；同分按固定类型顺序。"""
        ordered = sorted(
            self._rows,
            key=lambda item: (-item[2].value(), PATH_WEIGHT_KEYS.index(item[0])),
        )
        for index, (_, row, _) in enumerate(ordered):
            self._rows_box.insertWidget(index, row)

    def selected_weights(self) -> dict:
        """返回确认后的权重与交错成本；只有点「确定」才由调用方采用。"""
        return {
            "weights": {kind: int(spin.value()) for kind, _, spin in self._rows},
            "interleave_cost": float(self._cost.value()),
        }


class _CatalogRead(QObject):
    """在线程池读取素材，只将数据送回 GUI 线程。"""

    finished = Signal(object, bool)

    def start(self, read, force):
        def run():
            try:
                result = read()
            except Exception as error:
                result = error
            try:
                self.finished.emit(result, force)
            except RuntimeError:
                # 应用关闭时 Qt 可能已销毁信号对象。
                pass

        QThreadPool.globalInstance().start(run)


def _gift_alias_leaf(value):
    """与工作流收录的目录格式一致，并保留字符匹配结果。"""
    leaf = re.sub(r"[^\w]+", "_", unicodedata.normalize("NFC", value)).strip("_")
    if not leaf or normalize_match_text(leaf) != normalize_match_text(value):
        raise ValueError("请输入能保存为饰品识别名的名称。")
    if not leaf[0].isalpha() or PureWindowsPath(leaf).is_reserved():
        leaf = "_" + leaf
    return asset_name(leaf)


def _gift_check_alias(library, alias, expected, *, leaf=None, target=None):
    """保存前重新核对来源、同语言名称与目标，给出可处理的同语言冲突。"""
    groups = _gift_main_groups(library)
    category = alias.rsplit("/", 1)[0]
    states = _gift_aliases(library, groups, category)
    if alias not in states or states[alias] != expected:
        raise ValueError("名称或素材已变化，请刷新后重试。")
    if expected[1] == "unsupported":
        raise ValueError("名称目录含其他内容，不能在此编辑。")
    if target is not None and target not in groups:
        raise ValueError("请选择仍有候选图片的主素材。")
    name = leaf if leaf is not None else alias.rsplit("/", 1)[-1]
    for other in states:
        if other == alias:
            continue
        other_name = other.rsplit("/", 1)[-1]
        if (normalize_match_text(other_name, form="NFKC") == normalize_match_text(name, form="NFKC")
                or normalize_match_text(other_name) == normalize_match_text(name)):
            raise ValueError(f"同一语言已有识别名「{_gift_alias_label(other)}」。")
    if target is not None:
        for other, (owner, issue, _) in states.items():
            if other != alias and not issue and owner == target:
                return other
    return None


def _gift_rename_alias(library, alias, expected, leaf):
    """在同一语言池改名，大小写单独变化时也保留原引用。"""
    _gift_check_alias(library, alias, expected, leaf=leaf)
    old = library.directory(alias)
    new = library.directory(alias.rsplit("/", 1)[0] + "/" + leaf)
    if old.name == new.name:
        return
    if any(child.name != old.name and child.name.casefold() == new.name.casefold()
           for child in old.parent.iterdir()):
        raise FileExistsError(f"饰品名称已存在：{leaf}")
    if old.name.casefold() != new.name.casefold():
        old.rename(new)
        return
    stage = Path(create_work_directory(dir=old.parent, prefix=".gift-name-"))
    saved = stage / "original"
    try:
        old.rename(saved)
        try:
            saved.rename(new)
        except OSError:
            saved.rename(old)
            raise
    finally:
        if not saved.exists():
            stage.rmdir()


def _gift_bind_alias(library, alias, expected, target):
    """原子更新名称的引用文件，不移动两端的任何图片。"""
    conflict = _gift_check_alias(library, alias, expected, target=target)
    if conflict is not None:
        raise ValueError(f"目标已有同语言的识别名「{_gift_alias_label(conflict)}」。如果是同一件饰品，请使用合并。")
    atomic_write_json(library.directory(alias) / ASSET_REF, {"target": target})


class _GiftSearch(LineEdit):
    """在输入框下方显示饰品结果，确认后交给详情或目标选择。"""

    selection_changed = Signal(str)
    browse_requested = Signal()

    def __init__(self, empty_text, *, pick_target=False):
        super().__init__()
        self.setClearButtonEnabled(True)
        self._empty_text = empty_text
        self._pick_target = pick_target
        self._selection = ""
        self._model = QStandardItemModel(self)
        self._suggestions = QCompleter(self._model, self)
        self._suggestions.setWidget(self)
        self._suggestions.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self._suggestions.setMaxVisibleItems(7)
        self._suggestions.activated[QModelIndex].connect(self._activate)
        self.textChanged.connect(self._reset_selection)

    def currentData(self):
        return self._selection

    def _reset_selection(self, _text):
        if self._selection:
            self._selection = ""
            self.selection_changed.emit("")

    def set_target(self, identity, title):
        """更新选中的目标，输入框再次编辑时要求重新选择。"""
        self._suggestions.popup().hide()
        with QSignalBlocker(self):
            self.setText(title)
        self.clearButton.setVisible(self.hasFocus() and bool(title))
        self.setCursorPosition(0)
        self._selection = identity
        self.selection_changed.emit(identity)

    def show_results(self, rows, *, browse=False):
        """保留本页已完成的筛选，只展示当前输入对应的命中项。"""
        popup = self._suggestions.popup()
        if not self.hasFocus() or (not browse and (self._selection or not _gift_label_key(self.text()))):
            popup.hide()
            return
        self._model.clear()
        for identity, title in rows:
            item = QStandardItem(title)
            item.setEditable(False)
            item.setData(identity, Qt.ItemDataRole.UserRole)
            item.setData(identity, Qt.ItemDataRole.ToolTipRole)
            self._model.appendRow(item)
        if not self._model.rowCount():
            item = QStandardItem(self._empty_text)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self._model.appendRow(item)
        self._suggestions.complete()
        if self._model.index(0, 0).data(Qt.ItemDataRole.UserRole):
            popup.setCurrentIndex(popup.model().index(0, 0))

    def keyPressEvent(self, event):
        popup = self._suggestions.popup()
        key = event.key()
        if popup.isVisible():
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._activate(popup.currentIndex())
            elif key == Qt.Key.Key_Escape:
                popup.hide()
            elif key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                step = 1 if key == Qt.Key.Key_Down else -1
                row = max(0, min(popup.currentIndex().row() + step, popup.model().rowCount() - 1))
                popup.setCurrentIndex(popup.model().index(row, 0))
                popup.scrollTo(popup.currentIndex())
            else:
                super().keyPressEvent(event)
                return
            event.accept()
            return
        if self._pick_target and key == Qt.Key.Key_Down:
            self.browse_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def _activate(self, index):
        identity = index.data(Qt.ItemDataRole.UserRole)
        if not identity:
            return
        self._suggestions.popup().hide()
        if self._pick_target:
            self.set_target(identity, index.data(Qt.ItemDataRole.DisplayRole))
        else:
            self.selection_changed.emit(identity)






def _link_custom(config, path, key, entry):
    """转换单个已确认的库外档案，拒绝静默合并或覆盖相反的倾向。"""
    updated = deepcopy(config)
    items = updated["items"]
    sources = [uid for uid, row in items.items() if row["asset"] == path and not row["official"]]
    if len(sources) != 1 or items.get(key, {}).get("asset") or key != "official:" + entry["official"]:
        raise ValueError("档案已变化，请刷新。 / Catalog changed. Refresh first.")
    prefs = updated["preferences"]
    active = {prefs.get(k) for k in (path, key)} & {"prefer", "consume"}
    if len(active) > 1:
        raise ValueError("两边倾向冲突，请先修改。 / Resolve conflicting preferences first.")
    prefs[path] = next(iter(active), "default")
    prefs.pop(key, None)
    del items[sources[0]]
    items[key] = dict(official=entry["official"], asset=path, names=entry["names"],
                      archetype=entry["archetype"], preference=prefs[path])
    return updated


class ShopGiftsPage(QWidget, _GiftModel):
    """按素材库镜像 mirror/gift/<ID> 展示饰品，并保存每件饰品的获取偏好。

    列表由后台读取的图鉴与素材目录生成；偏好仍以主素材路径保存。
    每件饰品展示一张卡，搜索覆盖在素材库登记的全部名称。
    列表每次只建一批行，真正划到底部才补下一批；行图标固定取素材目录的第一张图。
    缺图（没有素材、读不出或校验不符）的行在图标最左端显示黄色三角形「！」；
    多图候选是正常状态，不画警告符号，只用文字说明，并可由「多图候选」筛选单独查看。
    """

    def __init__(self, context, config):
        super().__init__()
        self._context = context
        self._tr = context.translate
        config = config if isinstance(config, dict) else {}
        _check_gift_config(config)
        self._config = deepcopy(config)
        saved = config.get("catalog")
        # 旧配置里的图鉴快照：只用来把旧 id 的获取偏好按名字迁移到素材目录 id，不再用于名称
        self._official = {}
        self._saved = saved if isinstance(saved, dict) else {}
        self._preferences = _restore_gift_preferences(config.get(GIFT_PREFERENCE_KEY))
        self._legacy_ids = {}
        self._compact = None
        self._in_detail_dialog = False
        self._selected_images = {}
        self.on_change = lambda: None
        self._active_gift = None
        self._alias_states = {}
        self._aliases_by_gift = {}
        self._repair_rows = None
        self._reload_after_edit = False
        self._items = {}
        self._image_states = {}
        qconfig.themeChangedFinished.connect(self._refresh_placeholders)
        self._asset_groups = {}
        self._snapshot = None
        self._catalog_pending = False
        self._catalog_read = _CatalogRead()
        self._catalog_read.finished.connect(self._receive_catalog, Qt.ConnectionType.QueuedConnection)
        self.on_catalog_change = lambda: None
        self._issue = ""
        self._gifts = {}
        self._ordered = []
        self._matched = []
        self._rendered = 0
        self._appending = False
        self._built = False
        self._detail_gift = ""
        layout = QVBoxLayout(self)
        self._filters = QGridLayout()
        self._filters.setColumnStretch(0, 1)
        self._search = _GiftSearch(self._tr("没有匹配的饰品", "No matching gifts"))
        self._search.setPlaceholderText(self._tr("搜索饰品名字", "Search gift names"))
        self._search.selection_changed.connect(self._select_result)
        self._search.setAccessibleName(self._search.placeholderText())
        self._archetype = ComboBox()
        self._archetype.setAccessibleName(self._tr("流派筛选", "Archetype filter"))
        self._multi_only = CheckBox(self._tr("多图候选", "Multi-candidate"))
        self._missing_only = CheckBox(self._tr("只看缺图", "Missing images only"))
        self._refresh_button = PushButton(self._tr("刷新列表", "Refresh list"))
        self._tier = ComboBox()
        self._tier.addItem(self._tr("全部品级", "All tiers"), userData="")
        for value, label in zip(("1", "2", "3", "4", "5", "EX"),
                                ("I", "II", "III", "IV", "V", "EX")):
            self._tier.addItem(label, userData=value)
        self._intent = ComboBox()
        self._intent.addItem(self._tr("全部倾向", "All preferences"), userData="")
        for value, zh, en in GIFT_PREFERENCES:
            self._intent.addItem(self._tr(zh, en), userData=value)
        self._tier.currentIndexChanged.connect(self._filter)
        self._intent.currentIndexChanged.connect(self._filter)
        self._manage = PushButton(self._tr("管理", "Manage"))
        self._manage.setCheckable(True)
        self._layout_filters()
        layout.addLayout(self._filters)

        self._list = QScrollArea()
        self._list.setAccessibleName(self._tr("饰品列表", "Gift list"))
        self._list.setWidgetResizable(True)
        self._list.setFrameShape(QFrame.Shape.NoFrame)
        self._grid = QGridLayout()
        body = QWidget()
        body.setLayout(self._grid)
        self._grid.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(8)
        self._columns = 3
        for column in range(self._columns):
            self._grid.setColumnStretch(column, 1)
        self._list.setWidget(body)
        self._detail = self._create_detail()
        self._detail.hide()

        self._count = BodyLabel()
        self._count.setWordWrap(True)
        count_row = QHBoxLayout()
        count_row.addWidget(self._count, 1)
        self._repairs = PushButton(self._tr("待修复名称 0", "Names to repair 0"))
        self._repairs.clicked.connect(self._open_gift_repairs)
        self._scope = ComboBox()
        for key, zh, en in (("", "全部记录", "All records"), ("custom", "库外饰品", "Unlisted"),
                            ("duplicate", "疑似重复", "Duplicates"), ("conflict", "信息冲突", "Conflicts")):
            self._scope.addItem(self._tr(zh, en), userData=key)
        self._scope.currentIndexChanged.connect(self._filter)
        self._tools = QWidget()
        tools = QGridLayout(self._tools)
        tools.setContentsMargins(0, 0, 0, 0)
        for index, widget in enumerate((self._scope, self._multi_only, self._missing_only,
                                        self._refresh_button, self._repairs)):
            tools.addWidget(widget, index // 3, index % 3)
        self._tools.hide()
        self._manage.toggled.connect(self._toggle_tools)
        layout.addWidget(self._tools)
        layout.addLayout(count_row)
        layout.addWidget(self._list, 1)
        self._search.textChanged.connect(self._filter)
        self._archetype.currentIndexChanged.connect(self._filter)
        self._multi_only.toggled.connect(self._filter)
        self._missing_only.toggled.connect(self._filter)
        self._list.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self._refresh_button.clicked.connect(lambda: self._request_catalog(force=True))

    def _toggle_tools(self, enabled):
        """关闭维护模式时清除专用筛选，避免隐藏条件。"""
        self._tools.setVisible(enabled)
        if not enabled:
            self._scope.setCurrentIndex(0)
            self._multi_only.setChecked(False)
            self._missing_only.setChecked(False)
        self._filter(force=True)

    def _layout_filters(self):
        """窄窗口把搜索移到独立一行，保留全部筛选入口。"""
        widgets = (
            self._search,
            self._archetype,
            self._tier,
            self._intent,
            self._manage,
        )
        for widget in widgets:
            self._filters.removeWidget(widget)
        if self._compact:
            self._filters.addWidget(self._search, 0, 0, 1, 4)
            for column, widget in enumerate(widgets[1:]):
                self._filters.addWidget(widget, 1, column)
        else:
            for column, widget in enumerate(widgets):
                self._filters.addWidget(widget, 0, column)

    def _create_detail(self):
        """构建可以在分栏和窄窗口详情弹窗之间复用的详情。"""
        detail = QScrollArea()
        detail.setWidgetResizable(True)
        detail.setMinimumWidth(225)
        body = QWidget()
        detail.setWidget(body)
        layout = QVBoxLayout(body)
        self._detail_title = BodyLabel()
        self._detail_title.setTextFormat(Qt.TextFormat.PlainText)
        self._detail_title.setWordWrap(True)
        layout.addWidget(self._detail_title)
        self._detail_status = BodyLabel()
        self._detail_status.setWordWrap(True)
        layout.addWidget(self._detail_status)
        self._language_names = QWidget()
        self._language_rows = QGridLayout(self._language_names)
        self._language_rows.setContentsMargins(0, 0, 0, 0)
        self._language_rows.setColumnStretch(1, 1)
        layout.addWidget(self._language_names)

        self._preview = QLabel()
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setFixedHeight(168)
        self._preview.setAccessibleName(self._tr("饰品图片预览", "Gift image preview"))
        layout.addWidget(self._preview)
        self._zoom = PushButton(self._tr("查看大图", "View full image"))
        self._zoom.clicked.connect(self._open_image)
        layout.addWidget(self._zoom, 0, Qt.AlignmentFlag.AlignHCenter)
        self._candidates = QListWidget()
        self._candidates.setAccessibleName(self._tr("候选图片", "Candidate images"))
        self._candidates.setViewMode(QListWidget.ViewMode.IconMode)
        self._candidates.setFlow(QListWidget.Flow.LeftToRight)
        self._candidates.setWrapping(False)
        self._candidates.setMovement(QListWidget.Movement.Static)
        self._candidates.setIconSize(QSize(56, 56))
        self._candidates.setGridSize(QSize(86, 88))
        self._candidates.setFixedHeight(108)
        self._candidates.currentItemChanged.connect(self._show_candidate)
        self._candidates.itemActivated.connect(self._open_image)
        layout.addWidget(self._candidates)

        self._path_detail = BodyLabel()
        self._path_detail.setTextFormat(Qt.TextFormat.PlainText)
        self._path_detail.setWordWrap(True)
        layout.addWidget(self._path_detail)
        self._associate = PushButton(self._tr("关联官方档案…", "Link to catalog…"))
        self._associate.clicked.connect(self._associate_gift)
        layout.addWidget(self._associate, 0, Qt.AlignmentFlag.AlignLeft)
        self._merge_button = PushButton(self._tr("合并饰品…", "Merge gifts…"))
        self._merge_button.clicked.connect(lambda: self._gift_merge_dialog())
        layout.addWidget(self._merge_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch(1)
        return detail

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = event.size().width() < 730
        if compact != self._compact:
            self._compact = compact
            self._layout_filters()
        columns = max(1, min(6, (event.size().width() - 20) // 245))
        if columns != self._columns:
            for column in range(self._columns):
                self._grid.setColumnStretch(column, 0)
            self._columns = columns
            for column in range(columns):
                self._grid.setColumnStretch(column, 1)
            for index, item in enumerate(self._items.values()):
                self._grid.addWidget(item[0], index // columns, index % columns)

    def _select_result(self, gift_id):
        if self._manage.isChecked() and gift_id in self._asset_groups:
            self._open_detail(gift_id)
        elif gift_id in self._gifts:
            self._search.clearFocus()
            self._search.setText(self._gifts[gift_id]["name"])

    def _open_detail(self, gift_id):
        """从饰品卡打开现有详情，保留候选图与放大操作。"""
        if self._in_detail_dialog:
            return
        self._detail_gift = ""
        self._active_gift = gift_id
        self._sync_detail()
        dialog = QDialog(self)
        dialog.setWindowTitle(self._tr("饰品详情", "Gift details"))
        dialog.resize(430, 570)
        layout = QVBoxLayout(dialog)
        self._in_detail_dialog = True
        layout.addWidget(self._detail)
        self._detail.show()
        try:
            dialog.exec()
        finally:
            self._detail.hide()
            self._detail.setParent(self)
            self._in_detail_dialog = False
            dialog.deleteLater()

    def _gift_locale(self, locale):
        return {"zh_CN": self._tr("简体中文", "Simplified Chinese"),
                "en": self._tr("英语", "English"),
                "ja_JP": self._tr("日语", "Japanese")}.get(locale, locale)

    def _gift_identity(self, name):
        entry = self._gifts.get(name)
        if entry is None:
            return name
        return f'{entry["name"]} · {self._keyword(entry["archetype"])} · {name}'

    def _gift_asset_dialog(self, title, action, parent=None):
        dialog = QDialog(parent or self.window())
        dialog.setWindowTitle(title)
        dialog.resize(480, 120)
        layout = QVBoxLayout(dialog)
        fields = QVBoxLayout()
        layout.addLayout(fields)
        feedback = BodyLabel()
        feedback.setTextFormat(Qt.TextFormat.PlainText)
        feedback.setWordWrap(True)
        layout.addWidget(feedback)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = PushButton(self._tr("取消", "Cancel"))
        cancel.clicked.connect(dialog.reject)
        submit = PrimaryPushButton(action)
        row.addWidget(cancel)
        row.addWidget(submit)
        layout.addLayout(row)
        return dialog, fields, feedback, submit

    def _gift_asset_field(self, layout, title, widget=None):
        label = BodyLabel(title)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(label)
        if widget is not None:
            widget.setAccessibleName(title)
            layout.addWidget(widget)
        return label

    def _associate_gift(self):
        """手工关联空档案；已有素材的目标仍走合并预览。"""
        path = self._selected_gift()
        if path not in self._asset_groups or self._gifts[path].get("official"):
            return
        dialog, fields, feedback, submit = self._gift_asset_dialog(
            self._tr("关联官方档案", "Link to catalog"), self._tr("确认关联", "Confirm link"),
            self._detail.window())
        self._gift_asset_field(fields, self._gift_identity(path))
        choices = self._gift_target_filter(fields, self._tr(
            "选择缺图档案。已有图片的饰品请使用合并。", "Choose an empty entry. Use Merge for existing images."),
            empty_only=True)
        submit.setEnabled(False)
        choices.selection_changed.connect(lambda key: submit.setEnabled(bool(key)))

        def commit():
            key = choices.currentData()
            try:
                with ProcessLock("game"):
                    if key not in self._gifts or not key.startswith("official:"):
                        raise ValueError(self._tr("请选择官方饰品。", "Choose a catalog gift."))
                    library = _gift_library(self._context)
                    if library is None or library._image_hashes(path) != self._asset_groups[path]:
                        raise ValueError(self._tr("图片已变更，请刷新。", "Images changed. Refresh first."))
                    updated = _link_custom(self.submit(), path, key, self._gifts[key])
                    current = self._context.load()
                    self._context.save({**current, SHOP_GIFTS_KEY: updated})
                    self._config = updated
                    self._preferences = dict(updated["preferences"])
            except (ValueError, OSError, RuntimeError) as error:
                feedback.setText(str(error))
                return
            dialog.accept()
            self._gift_asset_edit_done()

        submit.clicked.connect(commit)
        dialog.exec()
        dialog.deleteLater()

    def _gift_target_filter(self, layout, label, exclude="", initial="", *, empty_only=False):
        """输入名称、流派或路径时直接列出主素材，选中结果才设置目标。"""
        search = _GiftSearch(self._tr("没有匹配的饰品", "No matching gifts"), pick_target=True)
        self._gift_asset_field(layout, label, search)
        search.setPlaceholderText(self._tr("搜索饰品名字或素材目录", "Search name or asset folder"))
        names = []
        for name, entry in self._gifts.items():
            if empty_only:
                if not name.startswith("official:"):
                    continue
            elif name == exclude or name not in self._asset_groups:
                continue
            title = self._gift_identity(name)
            index = [_gift_label_key(value) for value in (_gift_names(entry) + [title])]
            names.append((name, title, index))
        names.sort(key=lambda row: row[1].casefold())

        def filter_targets(text):
            query = _gift_label_key(text)
            matches = [(name, title) for name, title, keys in names if any(query in key for key in keys)]
            search.show_results(matches)

        if initial and initial != exclude and initial in self._gifts:
            search.set_target(initial, self._gift_identity(initial))
            search.selectAll()
        search.textChanged.connect(filter_targets)
        search.browse_requested.connect(lambda: search.show_results(
            [(name, title) for name, title, _ in names], browse=True
        ))
        return search

    def _gift_asset_edit_done(self):
        """如果旧快照仍在读取，丢弃它并在完成后重新发起读取。"""
        if self._refresh_button.isEnabled():
            self._request_catalog(force=True)
        else:
            self._reload_after_edit = True

    def _gift_edit_name(self, alias, *, bind=False):
        """只允许直接操作当前快照里的名称，确认时复核文件。"""
        expected = self._alias_states.get(alias)
        library = _gift_library(self._context)
        if library is None or expected is None:
            return
        owner, issue, _revision = expected
        parent = self._repair_rows.parentWidget().window() if self._repair_rows is not None else self._detail.window()
        action = (self._tr("绑定主素材", "Bind to asset") if issue else self._tr("改映射", "Change mapping")
                  ) if bind else self._tr("改识别名", "Rename recognition name")
        button = (self._tr("绑定", "Bind") if issue else self._tr("保存映射", "Save mapping")
                  ) if bind else self._tr("保存识别名", "Save name")
        dialog, fields, feedback, submit = self._gift_asset_dialog(action, button, parent)
        locale = alias.split("/")[3]
        self._gift_asset_field(fields, self._gift_locale(locale) + "  " + _gift_alias_label(alias))
        merge_target = ""
        if bind:
            choices = self._gift_target_filter(fields, self._tr("目标主素材", "Target asset"), exclude=owner or "")
            merge = PushButton(self._tr("使用合并…", "Merge instead…"))
            fields.addWidget(merge)

            def update(*_):
                nonlocal merge_target
                target = choices.currentData()
                conflict = next((name for name, (gift, problem, _) in self._alias_states.items()
                                 if name != alias and name.split("/")[3] == locale
                                 and target and gift == target and not problem), "")
                merge_target = target if conflict and not issue and owner in self._gifts else ""
                merge.setVisible(bool(merge_target))
                submit.setEnabled(bool(target) and not conflict)
                message = ""
                if conflict:
                    message = self._tr("目标已有同语言识别名「{0}」。", 'Target already has the name “{0}” in this language.').format(
                        _gift_alias_label(conflict)
                    )
                    if merge_target:
                        message += self._tr(" 如果是同一件饰品，请使用合并。", " If these are the same gift, use Merge.")
                feedback.setText(message)

            merge.clicked.connect(lambda: dialog.done(2))
            choices.selection_changed.connect(update)
        else:
            name = LineEdit()
            name.setText(_gift_alias_label(alias))
            self._gift_asset_field(fields, self._tr("新识别名", "New recognition name"), name)
            name.selectAll()

            def update(*_):
                value = name.text().strip()
                label = _gift_alias_label(alias)
                if value == label or not value:
                    feedback.clear()
                    submit.setEnabled(False)
                    return
                try:
                    leaf = _gift_alias_leaf(value)
                except ValueError as error:
                    feedback.setText(str(error))
                    submit.setEnabled(False)
                    return
                submit.setEnabled(leaf != alias.rsplit("/", 1)[-1])
                warning = not issue and normalize_match_text(leaf) != normalize_match_text(label)
                feedback.setText(self._tr("商店会用新名称匹配商品。请核对游戏内原文。",
                                          "The shop will match the new name. Check the in-game spelling.") if warning else "")

            name.textChanged.connect(update)

        def commit():
            try:
                if self._context.requires_reload:
                    raise ValueError(self._tr("请重载页面后再修改素材。", "Reload the page before editing assets."))
                with ProcessLock("game"):
                    if bind:
                        _gift_bind_alias(library, alias, expected, choices.currentData())
                    else:
                        _gift_rename_alias(library, alias, expected, _gift_alias_leaf(name.text().strip()))
            except (OSError, ValueError) as error:
                feedback.setText(str(error))
                return
            self._gift_asset_edit_done()
            dialog.accept()

        update()
        submit.clicked.connect(commit)
        result = dialog.exec()
        dialog.deleteLater()
        if result == 2 and merge_target:
            self._gift_merge_dialog(merge_target)

    def _open_gift_repairs(self):
        """在卡片网格之外修复空名称、失效引用和无效引用文件。"""
        dialog = QDialog(self)
        dialog.setWindowTitle(self._tr("待修复名称", "Names to repair"))
        dialog.resize(480, 350)
        layout = QVBoxLayout(dialog)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        self._repair_rows = QVBoxLayout(body)
        self._repair_rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(body)
        layout.addWidget(scroll)
        self._sync_gift_repairs()
        try:
            dialog.exec()
        finally:
            self._repair_rows = None
            dialog.deleteLater()

    def _sync_gift_repairs(self):
        """重新列出待修复名称，成功绑定后移出列表。"""
        entries = [(alias, issue) for alias, (_target, issue, _revision) in self._alias_states.items() if issue]
        self._repairs.setText(self._tr("待修复名称 {0}", "Names to repair {0}").format(len(entries)))
        layout = self._repair_rows
        if layout is None:
            return
        while layout.count():
            widget = layout.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        if not entries:
            self._gift_asset_field(layout, self._tr("没有待修复的名称。", "No names to repair."))
        reasons = {
            "unbound": self._tr("没有映射", "No mapping"),
            "missing": self._tr("映射的主素材已失效", "Mapped asset is unavailable"),
            "invalid": self._tr("映射文件无效", "Invalid mapping file"),
            "unsupported": self._tr("目录含其他内容，需人工处理", "Folder contains other files"),
        }
        for alias, issue in entries:
            card = CardWidget()
            row = QVBoxLayout(card)
            self._gift_asset_field(row, _gift_alias_label(alias))
            row.addWidget(CaptionLabel(self._gift_locale(alias.split("/")[3]) + " · " + reasons[issue]))
            if issue != "unsupported":
                actions = QHBoxLayout()
                rename = PushButton(self._tr("改名", "Rename"))
                bind = PushButton(self._tr("绑定主素材", "Bind to asset"))
                rename.clicked.connect(lambda _checked=False, value=alias: self._gift_edit_name(value))
                bind.clicked.connect(lambda _checked=False, value=alias: self._gift_edit_name(value, bind=True))
                actions.addWidget(rename)
                actions.addWidget(bind)
                actions.addStretch(1)
                row.addLayout(actions)
            layout.addWidget(card)

    def _gift_merge_dialog(self, initial=""):
        """预览主素材合并、显示两边图片，确认后调用已有事务及回滚。"""
        current = self._selected_gift()
        library = _gift_library(self._context)
        if library is None or not current:
            return
        dialog, fields, feedback, submit = self._gift_asset_dialog(
            self._tr("合并饰品", "Merge gifts"), self._tr("确认合并", "Confirm merge"), self._detail.window()
        )
        self._gift_asset_field(fields, self._tr("当前饰品", "Current gift") + "  " + self._gift_identity(current))
        other = self._gift_target_filter(fields, self._tr("与当前饰品合并", "Merge with"), exclude=current, initial=initial)
        options = QVBoxLayout()
        fields.addLayout(options)
        pair = []
        keep = ComboBox()
        self._gift_asset_field(options, self._tr("保留主素材", "Keep asset"), keep)
        choices_panel = QWidget()
        choices_layout = QVBoxLayout(choices_panel)
        choices_layout.setContentsMargins(0, 0, 0, 0)
        options.addWidget(choices_panel)
        selection = {}
        pref_choice = None
        baseline = None
        preference_names = {value: self._tr(zh, en) for value, zh, en in GIFT_PREFERENCES}

        def selected_plan():
            target = keep.currentData()
            source = next(name for name in pair if name != target)
            names = {locale: combo.currentData() for locale, combo in selection.items()}
            preference = pref_choice.currentData() if pref_choice else None
            return source, target, names, preference

        def update(*_):
            if baseline is None:
                submit.setEnabled(False)
                return
            source, target, names, preference = selected_plan()
            ready = all(names.values()) and (pref_choice is None or bool(preference))
            submit.setEnabled(ready)
            count = len(set(baseline["assets"][source]["hashes"]) | set(baseline["assets"][target]["hashes"]))
            feedback.setText(self._tr(
                "合并后共 {0} 张候选图，保留「{1}」流派。旧素材路径将退役：{2}",
                "{0} distinct images after merge. Keeps the {1} archetype. The old path will be retired: {2}",
            ).format(count, self._keyword(self._gifts[target]["archetype"]), source))

        def build_choices(*_):
            nonlocal selection, pref_choice, baseline
            baseline = pref_choice = None
            selection = {}
            target = other.currentData()
            pair[:] = [current, target] if target else []
            keep.blockSignals(True)
            keep.clear()
            while choices_layout.count():
                widget = choices_layout.takeAt(0).widget()
                widget.hide()
                widget.deleteLater()
            if not target:
                keep.setEnabled(False)
                keep.blockSignals(False)
                feedback.clear()
                update()
                return
            keep.setEnabled(True)
            for gift in pair:
                keep.addItem(self._gift_identity(gift), userData=gift)
            keep.setCurrentIndex(0)
            keep.blockSignals(False)
            try:
                baseline = gift_merge_plan(library, target, current)
            except (OSError, ValueError) as error:
                feedback.setText(str(error))
                update()
                return
            for gift in pair:
                hashes = baseline["assets"][gift]["hashes"]
                photo = QLabel()
                photo.setAccessibleName(self._gift_identity(gift))
                pixmap = self._read_pixmap(gift, hashes[0])
                if not pixmap.isNull():
                    photo.setPixmap(pixmap.scaled(QSize(48, 48), Qt.AspectRatioMode.KeepAspectRatio,
                                                  Qt.TransformationMode.SmoothTransformation))
                self._gift_asset_field(choices_layout, self._gift_identity(gift), photo)

            locales = {}
            for alias in baseline["aliases"]:
                if alias.startswith(GIFT_NAMES + "/"):
                    locales.setdefault(alias.split("/")[3], []).append(alias)
            for locale, aliases in sorted(locales.items()):
                if len(aliases) < 2:
                    continue
                combo = ComboBox()
                combo.addItem(self._tr("请选择", "Select"), userData="")
                for alias in aliases:
                    combo.addItem(_gift_alias_label(alias), userData=alias)
                selection[locale] = combo
                self._gift_asset_field(choices_layout, self._tr("保留{0}识别名", "Keep name for {0}").format(
                    self._gift_locale(locale)), combo)
                combo.currentIndexChanged.connect(update)
            active = {self._preferences.get(gift) for gift in pair} & {"prefer", "consume"}
            if len(active) > 1:
                pref_choice = ComboBox()
                pref_choice.addItem(self._tr("请选择", "Select"), userData="")
                for value in sorted(active):
                    pref_choice.addItem(preference_names[value], userData=value)
                self._gift_asset_field(choices_layout, self._tr("保留获取偏好", "Keep acquisition preference"), pref_choice)
                pref_choice.currentIndexChanged.connect(update)
            update()

        def commit():
            source, target, names, preference = selected_plan()
            try:
                if self._context.requires_reload:
                    raise ValueError(self._tr("请重载页面后再合并。", "Reload the page before merging."))
                with ProcessLock("game"):
                    fresh = UserSettings(library.data_root)
                    saved = fresh.value["pages"].get(PAGE_ID)
                    if saved != self._context._mirror_settings:
                        raise ValueError(self._tr("页面设置已变化，请重载后再合并。", "Settings changed. Reload before merging."))
                    pending = (saved or {}).get(SHOP_GIFTS_KEY, {}).get(GIFT_PREFERENCE_KEY, {})
                    for gift in pair:
                        effective = pending.get(gift, pending.get(self._legacy_ids.get(gift)))
                        if (effective or GIFT_PREFERENCE_DEFAULT) != self._preferences.get(gift, GIFT_PREFERENCE_DEFAULT):
                            raise ValueError(self._tr("获取偏好尚未保存，请保存后再合并。", "Save acquisition preferences before merging."))
                    if gift_merge_plan(library, pair[1], current) != baseline:
                        raise ValueError(self._tr("素材或偏好已变化，请重新预览。", "Assets or preferences changed. Preview again."))
                    plan = gift_merge_plan(library, source, target, names, preference)
                    if preference is None:
                        effective = {self._preferences.get(gift) for gift in pair} & {"prefer", "consume"}
                        plan["preference"] = next(iter(effective), GIFT_PREFERENCE_DEFAULT)
                    commit_gift_merge(library, plan)
                    saved = UserSettings(library.data_root).value["pages"][PAGE_ID]
                    # 同步本页面的比较版本，后续切页或启动工作流不会回写已退役饰品。
                    self._context.store.value["pages"][PAGE_ID] = saved
                    self._context._mirror_settings = deepcopy(saved)
                    self._config = deepcopy(saved[SHOP_GIFTS_KEY])
                    self._preferences = _restore_gift_preferences(self._config[GIFT_PREFERENCE_KEY])
            except (OSError, ValueError) as error:
                feedback.setText(str(error))
                return
            self._active_gift = target
            self._gift_asset_edit_done()
            dialog.accept()

        keep.currentIndexChanged.connect(update)
        other.selection_changed.connect(build_choices)
        submit.clicked.connect(commit)
        build_choices()
        dialog.exec()
        dialog.deleteLater()

    def _keyword(self, archetype):
        """流派显示名：已知流派用中文/英文对照，未知流派直接显示目录名。"""
        return self._tr(GIFT_KEYWORDS_ZH.get(str(archetype).casefold(), archetype), archetype)

    # ---------- 图鉴：官方数据与素材库 ----------
    def _request_catalog(self, *, force=False):
        """首次加载给出提示，重读时继续显示上一份可用目录。"""
        if not self._refresh_button.isEnabled():
            return
        self._refresh_button.setEnabled(False)
        if self._snapshot is None:
            self._count.setText(self._tr("正在读取饰品…", "Loading gifts…"))
        context = self._context
        self._catalog_read.start(lambda: (*_read_gift_assets(context), _read_official_gifts(context)), force)

    @Slot(object, bool)
    def _receive_catalog(self, snapshot, force):
        """仅在数据改变或手动刷新时更新卡片，隐藏时推迟构建卡片。"""
        self._refresh_button.setEnabled(True)
        if self._reload_after_edit:
            self._reload_after_edit = False
            self._request_catalog(force=True)
            return
        if isinstance(snapshot, Exception):
            self._issue = self._tr("无法读取饰品素材目录。", "Unable to read gift asset folders.")
            self._update_count()
            self.on_catalog_change()
            return
        if not force and snapshot == self._snapshot and not self._issue:
            return
        self._snapshot = snapshot
        self._issue = ""
        self._official = snapshot[2] if len(snapshot) > 2 else {}
        if not self._official:
            self._issue = self._tr("未加载官方图鉴，仅显示素材。", "Catalog unavailable. Showing assets only.")
        self._index_asset_groups(*snapshot[:2])
        self._gifts = self._merge()
        if self._official and self._context.store.page_resources.root is not None:
            try:
                mapping = _gift_ocr_index(self._gifts, self._aliases_by_gift)
                if self._context.read_resource_json("gift_ocr") != mapping:
                    self._context.write_resource_json("gift_ocr", mapping)
            except (OSError, ValueError, RuntimeError):
                self._issue = self._tr("识别名称同步失败，请刷新重试。", "OCR sync failed. Refresh to retry.")
        self._sync_gift_repairs()
        self._migrate_preferences(self._gifts)
        if self._official and self._config.get("schema") == GIFT_SCHEMA:
            updated = self.submit()
            if updated != self._config and isinstance(self._context.store, UserSettings):
                self.on_change()
                self._config = updated
        self._catalog_pending = True
        self.on_catalog_change()
        if self.isVisible():
            self._rebuild_catalog()
        if self._in_detail_dialog:
            self._detail_gift = ""
            self._sync_detail()

    def _rebuild_catalog(self):
        """在可见时构建首批卡片，保留筛选和偏好。"""
        self._catalog_pending = False
        current_filter = self._archetype.currentData()
        self._archetype.blockSignals(True)
        self._archetype.clear()
        self._archetype.addItem(self._tr("全部流派", "All archetypes"), userData="")
        archetypes = {}
        for entry in self._gifts.values():
            name = entry["archetype"]
            archetypes.setdefault(_gift_keyword_key(name), name)
        for key, name in sorted(archetypes.items()):
            self._archetype.addItem(self._keyword(name), userData=key)
        if current_filter in archetypes:
            self._archetype.setCurrentIndex(self._archetype.findData(current_filter))
        self._archetype.blockSignals(False)
        # 先展示已有图的档案，官方编号顺序不受语言切换影响。
        def order(key):
            entry = self._gifts[key]
            uid = entry.get("official")
            return (not self._asset_groups.get(key), not uid, int(uid or 0), entry["name"].casefold())

        self._ordered = sorted(self._gifts, key=order)
        # 每次刷新只保留图片状态缓存为空，行与图标在需要时再逐步建立
        self._image_states = {}
        self._detail_gift = ""
        self._built = True
        self._filter(force=True)

    def showEvent(self, event):
        super().showEvent(event)
        if self._catalog_pending:
            self._rebuild_catalog()

    # ---------- 按需加载图片 ----------
    def _read_pixmap(self, logical_name, digest):
        """加载并校验一张图。缺失、哈希不符或解码失败时返回空图。"""
        pixmap = QPixmap()
        try:
            image = self._context.read_asset_image(logical_name, digest)
            if image:
                pixmap.loadFromData(image, "PNG")
        except (OSError, ValueError):
            pass
        return pixmap

    def _ensure_state(self, gift_id, entry=None):
        """按需解析一件饰品的候选图片（只查索引，不读图片），重复调用复用同一状态。"""
        state = self._image_states.get(gift_id)
        if state is not None:
            return state
        entry = entry if entry is not None else (self._gifts.get(gift_id) or {})
        reference = entry.get("asset") or {}
        logical_name = str(reference.get("logical_name") or "")
        hashes = list(self._asset_groups.get(logical_name) or [])
        registered = reference.get("sha256") if hashes else None
        state = {
            "logical_name": logical_name,
            # 候选顺序就是素材库里的顺序：第一张是列表与详情默认显示的图，已登记哈希只用于标注
            "hashes": hashes,
            "registered": registered,
            "unreadable": set(),
            "issue": "" if hashes else (self._issue or self._tr(
                "素材库里没有这张图。", "No image for this gift in the asset library."
            )),
            "representative": None,
            "pixmap": None,
            "missing": False,
            "multi": False,
            "loaded": False,
        }
        self._image_states[gift_id] = state
        return state

    def _row_pixmap(self, pixmap, missing: bool) -> QPixmap:
        """行图标：缺图行在 48×48 图标的左端画黄色三角形「！」，饰品图缩到右侧；其余行（含多图候选）铺满。"""
        frame = QPixmap(GIFT_ICON_SIZE, GIFT_ICON_SIZE)
        frame.fill(Qt.GlobalColor.transparent)
        painter = QPainter(frame)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        size = GIFT_ART_SIZE if missing else GIFT_ICON_SIZE
        left = GIFT_ICON_SIZE - size
        top = (GIFT_ICON_SIZE - size) // 2
        if pixmap is not None and not pixmap.isNull():
            art = pixmap.scaled(QSize(size, size), Qt.AspectRatioMode.KeepAspectRatio,
                                Qt.TransformationMode.SmoothTransformation)
            painter.drawPixmap(left + (size - art.width()) // 2, top + (size - art.height()) // 2, art)
        else:
            # 没有素材图时用占位图标，位置与异常行的三角形保持一致
            painter.setOpacity(0.45)
            art = FluentIcon.PHOTO.icon().pixmap(size - 8, size - 8)
            painter.drawPixmap(left + 4, top + 4, art)
        if missing:
            _paint_warning_mark(painter)
        painter.end()
        return frame

    def _refresh_placeholders(self):
        """重画当前缺图占位图标，保留已载入素材和列表选择。"""
        for gift_id, (_, icon, _) in self._items.items():
            state = self._image_states.get(gift_id)
            if state and state["pixmap"] is None:
                icon.setPixmap(self._row_pixmap(None, state["missing"]))

    def _ensure_image(self, gift_id):
        """首次解码第一张代表图；行是重建出来的，所以每次都用缓存的第一张图重画行图标。"""
        state = self._ensure_state(gift_id)
        if not state["loaded"]:
            state["loaded"] = True
            for digest in state["hashes"]:
                pixmap = self._read_pixmap(state["logical_name"], digest)
                if pixmap.isNull():
                    state["unreadable"].add(digest)
                    continue
                state["representative"] = digest
                state["pixmap"] = pixmap
                break
        self._update_status(gift_id)
        return state

    def _preference_combo(self, gift_id):
        combo = ComboBox()
        for value, zh, en in GIFT_PREFERENCES:
            combo.addItem(self._tr(zh, en), userData=value)
        combo.setCurrentIndex(max(0, combo.findData(
            self._preferences.get(gift_id, GIFT_PREFERENCE_DEFAULT)
        )))
        combo.setAccessibleName(self._tr("{0}的获取偏好", "Acquisition preference for {0}").format(
            self._gifts[gift_id]["name"]
        ))
        def update_style():
            value = combo.currentData()
            light, dark = {"prefer": ("#d4f6ef", "#174b45"), "consume": ("#fff0cd", "#594320")}.get(
                value, ("#ffffff", "#383838"))
            setCustomStyleSheet(combo, "ComboBox {background-color:" + light + ";}",
                                "ComboBox {background-color:" + dark + ";}")

        update_style()
        combo.currentIndexChanged.connect(update_style)
        combo.currentIndexChanged.connect(
            lambda index: self._set_preference(gift_id, combo.itemData(index))
        )
        return combo

    def _set_preference(self, gift_id, value):
        """记录并保存有效的饰品获取偏好。"""
        allowed = {item[0] for item in GIFT_PREFERENCES}
        self._preferences[gift_id] = value if value in allowed else GIFT_PREFERENCE_DEFAULT
        self.on_change()
        if self._intent.currentData():
            QTimer.singleShot(0, self, self._filter)

    def _update_status(self, gift_id):
        """缺图才收敛成行图标最左端的黄色三角形；缺图原因与多图候选都只在详情里用文字说明。"""
        state = self._ensure_state(gift_id)
        count = len(state["hashes"]) - len(state["unreadable"])
        issue = state["issue"]
        missing = not state["logical_name"] or not state["hashes"]
        if state["unreadable"]:
            message = self._tr("{0} 张图片缺失或无法读取。", "{0} images are missing or unreadable.").format(
                len(state["unreadable"])
            )
            issue = f"{issue} {message}".strip()
        labels = []
        if missing:
            labels.append(self._tr("缺图（素材库里没有这张图）", "Missing (no image in the asset library)"))
        if count > 1:
            labels.append(self._tr("多图候选：共 {0} 张，默认显示第一张",
                                   "Multi-candidate: {0} images, the first one is shown").format(count))
        if issue and not missing:
            labels.append(self._tr("缺图：{0}", "Missing: {0}").format(issue))
        text = " · ".join(dict.fromkeys(labels))
        # 缺图（没有素材、读不出或校验不符）才画警告符号；多图候选是正常状态，只做文字说明与筛选
        state["missing"] = missing or bool(state["unreadable"])
        state["multi"] = count > 1
        item = self._items.get(gift_id)
        if item is not None:
            _, icon, label = item
            icon.setPixmap(self._row_pixmap(state.get("pixmap"), state["missing"]))
            icon.setToolTip(issue or text)
            entry = self._gifts[gift_id]
            parts = [self._keyword(entry["archetype"])]
            if entry.get("tier"):
                parts.append(self._tier.itemText(self._tier.findData(entry["tier"])))
            else:
                parts.append(self._tr("库外", "Unlisted"))
            if self._manage.isChecked():
                if entry.get("duplicate"):
                    parts.append(self._tr("疑似重复", "Duplicate"))
                if entry.get("conflict"):
                    parts.append(self._tr("信息冲突", "Conflict"))
                    if entry.get("expected"):
                        parts.append(self._tr("官方", "Official") + " " + self._keyword(entry["expected"]))
            if state["missing"]:
                parts.append(self._tr("缺图", "Missing image"))
            if state["multi"] and self._manage.isChecked():
                parts.append(self._tr("多图候选", "Multiple images"))
            label.setText(" · ".join(parts))
        return text, issue

    def _selected_gift(self):
        return self._active_gift if self._active_gift in self._gifts else None

    def _matched_gifts(self):
        """在素材目录派生的清单上按名字、流派与两个图片筛选项计算命中集，保持 _ordered 的顺序。"""
        phrase = _gift_label_key(self._search.text())
        archetype = self._archetype.currentData()
        multi_only = self._multi_only.isChecked()
        missing_only = self._missing_only.isChecked()
        matched = []
        for gift_id in self._ordered:
            entry = self._gifts[gift_id]
            if archetype and archetype != _gift_keyword_key(entry["archetype"]):
                continue
            tier = self._tier.currentData()
            if tier and tier != entry.get("tier"):
                continue
            intent = self._intent.currentData()
            if intent and intent != self._preferences.get(gift_id, GIFT_PREFERENCE_DEFAULT):
                continue
            scope = self._scope.currentData()
            if scope == "custom" and entry.get("official"):
                continue
            if scope in ("duplicate", "conflict") and not entry.get(scope):
                continue
            labels = _gift_names(entry) + entry.get("aliases", []) + [entry.get("official", "")]
            labels.extend(entry.get("former_ids", []))
            if phrase and not any(phrase in _gift_label_key(label) for label in labels):
                continue
            if multi_only or missing_only:
                if not missing_only and len(self._asset_groups.get(gift_id, ())) < 2:
                    continue
                state = self._ensure_image(gift_id)
                # 同时勾选两项时按「或」列出：多图候选与缺图的行都算命中
                if not (multi_only and state["multi"]) and not (missing_only and state["missing"]):
                    continue
            matched.append(gift_id)
        return matched

    def _append_row(self, gift_id):
        """渲染一张饰品卡，沿用原缩略图、偏好和详情。"""
        entry = self._gifts[gift_id]
        card = CardWidget()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)
        card.setMinimumHeight(110)
        header = QHBoxLayout()
        icon = QLabel()
        icon.setFixedSize(GIFT_ICON_SIZE, GIFT_ICON_SIZE)
        header.addWidget(icon)
        title = StrongBodyLabel(entry["name"])
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        title.setToolTip(entry["name"] + ("  #" + entry["official"] if entry.get("official") else ""))
        title.setMinimumWidth(0)
        title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        names = QVBoxLayout()
        names.setSpacing(1)
        names.addWidget(title)
        display_names = _gift_names(entry)
        if len(display_names) > 1:
            secondary = CaptionLabel(display_names[1])
            secondary.setTextFormat(Qt.TextFormat.PlainText)
            secondary.setWordWrap(True)
            secondary.setToolTip(display_names[1])
            secondary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            names.addWidget(secondary)
        header.addLayout(names, 1)
        layout.addLayout(header)
        label = CaptionLabel()
        label.setWordWrap(True)
        names.addWidget(label)
        footer = QHBoxLayout()
        combo = self._preference_combo(gift_id)
        combo.setMinimumHeight(32)
        footer.addWidget(combo, 1)
        if self._manage.isChecked() and gift_id in self._asset_groups:
            detail = PushButton(self._tr("素材", "Assets"))
            detail.setMinimumHeight(32)
            detail.clicked.connect(lambda checked=False: self._open_detail(gift_id))
            footer.addWidget(detail)
        layout.addLayout(footer)
        index = self._rendered
        self._items[gift_id] = (card, icon, label)
        self._grid.addWidget(card, index // self._columns, index % self._columns)
        self._ensure_image(gift_id)

    def _render_more(self):
        """追加下一批命中行；已建满命中集时什么都不做。"""
        # 添加行和下拉框时 Qt 可能同步更新滚动条，不能重复构建当前批次。
        if self._appending:
            return
        self._appending = True
        try:
            stop = min(self._rendered + GIFT_PAGE_SIZE, len(self._matched))
            for gift_id in self._matched[self._rendered:stop]:
                self._append_row(gift_id)
                self._rendered += 1
        finally:
            self._appending = False


    def _ensure_scrollable(self):
        """列表还没撑出滚动条（窗口很高）时补到能滚动为止，否则后面的批次永远划不到。"""
        bar = self._list.verticalScrollBar()
        if self.isVisible() and self._rendered < len(self._matched) and bar.maximum() <= 0:
            self._render_more()
            self._grid.activate()
            QTimer.singleShot(0, self, self._ensure_scrollable)

    def _on_scroll(self, *_):
        """只有真正划到列表底部时才补下一批；一次到底只补一批，不会一下滑就铺开全部饰品。"""
        if self._rendered >= len(self._matched):
            return
        bar = self._list.verticalScrollBar()
        if bar.maximum() <= 0 or bar.value() < bar.maximum():
            return
        self._render_more()

    def _filter(self, *_, force=False):
        """更新即时结果，只在筛选结果或素材快照变化时重建网格。"""
        if not self._built:
            return
        matched = self._matched_gifts()
        query = _gift_label_key(self._search.text())
        rows = []
        if query and self._search.hasFocus():
            for name in matched:
                entry = self._gifts[name]
                labels = _gift_names(entry)
                alias = next((label for label in labels if query in _gift_label_key(label)), labels[0])
                details = list(dict.fromkeys((alias, entry["name"], self._keyword(entry["archetype"]))))
                rows.append((name, " · ".join(details)))
        self._search.show_results(rows)
        if not force and matched == self._matched:
            return
        self._matched = matched
        bar = self._list.verticalScrollBar()
        bar.blockSignals(True)
        try:
            while self._grid.count():
                item = self._grid.takeAt(0)
                widget = item.widget()
                widget.hide()
                widget.deleteLater()
            self._items = {}
            self._rendered = 0
            bar.setValue(0)
            self._render_more()
            self._grid.activate()
        finally:
            bar.blockSignals(False)
        QTimer.singleShot(0, self, self._ensure_scrollable)
        self._update_count()

    def _update_count(self):
        text = self._tr("{0} 件饰品", "{0} gifts").format(len(self._matched))
        self._count.setText(f"{text}  {self._issue}" if self._issue else text)

    def _sync_detail(self, *_):
        """汇总已登记的语言名称，并读取候选图供放大查看。"""
        gift_id = self._selected_gift()
        if gift_id == self._detail_gift:
            return
        self._detail_gift = gift_id
        self._detail_title.setToolTip("")
        self._selected_images = {}
        self._candidates.clear()
        self._preview.clear()
        self._preview.hide()
        self._zoom.hide()
        self._path_detail.clear()
        while self._language_rows.count():
            widget = self._language_rows.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        self._language_names.hide()
        self._associate.setVisible(gift_id in self._asset_groups and not self._gifts[gift_id].get("official"))
        self._merge_button.setVisible(gift_id in self._asset_groups and len(self._asset_groups) > 1)
        self._detail_status.clear()
        self._detail_status.hide()
        self._candidates.hide()
        if not gift_id:
            self._detail_title.setText(self._tr("选择一件饰品", "Select a gift"))
            return

        entry = self._gifts[gift_id]
        self._detail_title.setText(f'{entry["name"]} · {self._keyword(entry["archetype"])}')
        aliases = self._aliases_by_gift.get(gift_id, ())
        aliases = sorted(aliases, key=lambda alias: (alias.split("/")[3] not in entry["names"],
                                                    alias.split("/")[3] != next(iter(entry["names"]), ""), alias))
        for row, alias in enumerate(aliases):
            locale = CaptionLabel(self._gift_locale(alias.split("/")[3]))
            text = BodyLabel(_gift_alias_label(alias))
            text.setTextFormat(Qt.TextFormat.PlainText)
            text.setWordWrap(True)
            rename = PushButton(self._tr("改名", "Rename"))
            bind = PushButton(self._tr("改映射", "Change mapping"))
            rename.clicked.connect(lambda _checked=False, value=alias: self._gift_edit_name(value))
            bind.clicked.connect(lambda _checked=False, value=alias: self._gift_edit_name(value, bind=True))
            for column, widget in enumerate((locale, text, rename, bind)):
                self._language_rows.addWidget(widget, row, column)
        self._language_names.setVisible(bool(aliases))
        self._path_detail.setText(
            self._tr("素材目录 {0}", "Asset folder {0}").format(
                (entry.get("asset") or {}).get("logical_name") or self._tr("尚未收录图片", "No image yet")
            )
        )
        state = self._ensure_state(gift_id)
        if state["logical_name"]:
            self._detail_title.setToolTip(state["logical_name"])
            for index, digest in enumerate(state["hashes"]):
                pixmap = self._read_pixmap(state["logical_name"], digest)
                if pixmap.isNull():
                    state["unreadable"].add(digest)
                    continue
                state["unreadable"].discard(digest)
                self._selected_images[digest] = pixmap
                if index == 0:
                    text = self._tr("默认（第一张）", "Default (first)")
                elif digest == state["registered"]:
                    text = self._tr("已登记", "Registered")
                else:
                    text = digest[:8]
                item = QListWidgetItem(QIcon(pixmap), text)
                item.setData(Qt.ItemDataRole.UserRole, digest)
                item.setToolTip(digest)
                self._candidates.addItem(item)
            if self._selected_images:
                self._candidates.setCurrentRow(0)
                self._candidates.setVisible(len(self._selected_images) > 1)
        status, issue = self._update_status(gift_id)
        if issue:
            self._detail_status.setTextColor("#7a4b00", "#ffd078")
        else:
            self._detail_status.setTextColor()
        self._detail_status.setText(status)
        self._detail_status.setVisible(bool(status))

    def _show_candidate(self, item, *_):
        digest = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        pixmap = self._selected_images.get(digest)
        self._preview.setVisible(pixmap is not None)
        self._zoom.setVisible(pixmap is not None)
        if pixmap is not None:
            self._preview.setPixmap(pixmap.scaled(QSize(168, 168), Qt.AspectRatioMode.KeepAspectRatio,
                                                   Qt.TransformationMode.SmoothTransformation))

    def _open_image(self, *_):
        """放大查看选中的候选图，并显示它的完整哈希。"""
        item = self._candidates.currentItem()
        digest = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        pixmap = self._selected_images.get(digest)
        if pixmap is None:
            return
        dialog = QDialog(self._detail.window())
        dialog.setWindowTitle(self._tr("候选图片", "Candidate image"))
        layout = QVBoxLayout(dialog)
        image = QLabel()
        image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        image.setPixmap(pixmap.scaled(QSize(480, 480), Qt.AspectRatioMode.KeepAspectRatio))
        layout.addWidget(image)
        identity = BodyLabel(digest)
        identity.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        identity.setWordWrap(True)
        layout.addWidget(identity)
        dialog.exec()
        dialog.deleteLater()

    def submit(self) -> dict:
        """提交获取偏好，并保留尚未找到主素材的旧偏好供之后迁移。"""
        if not self._official or not self._gifts:
            return deepcopy(self._config)
        return _gift_settings(self._config, self._gifts, self._asset_groups,
                              self._preferences, self._legacy_ids)


REPOSITORY = "LocalizeLimbusCompany/LocalizeLimbusCompany"
THEME_FILE = "MirrorDungeonTheme-1.json"
CHINESE_MEMBER = f"LimbusCompany_Data/Lang/LLC_zh-CN/{THEME_FILE}"
ENGLISH_PATH = f"LimbusCompany_Data/Assets/Resources_moved/Localize/en/EN_{THEME_FILE}"
ENGLISH_URL = f"https://github.com/{REPOSITORY}/blob/main/EN/{THEME_FILE}"
MAX_JSON = 1024 * 1024
MAX_ARCHIVE = 24 * MAX_JSON


def _names(payload):
    """读取有界名称表；拒绝无效类型、空表和重复游戏 ID。"""
    if len(payload) > MAX_JSON:
        raise ValueError("Theme mapping is too large")
    data = json.loads(payload.decode("utf-8-sig"))
    rows = data.get("dataList") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("Theme mapping is empty")
    names = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid theme mapping row")
        game_id, name = row.get("id"), row.get("name")
        if (type(game_id) is not int or game_id <= 0 or str(game_id) in names
                or not isinstance(name, str) or not name.strip() or len(name) > 250):
            raise ValueError("Invalid or repeated theme ID")
        names[str(game_id)] = name.strip()
    return names


def _fetch(url, limit):
    """有界读取 HTTPS 内容；凭证查询沿用框架的跳转保护。"""
    if not isinstance(url, str) or urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
        raise ValueError("Theme source requires HTTPS")
    with urlopen(Request(url, headers={"User-Agent": "LALC"}), timeout=15) as response:
        payload = response.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("Theme source is too large")
    return payload


def _chinese_archive(url, digest, size=None, *, gifts=None):
    """验证下载摘要，只在内存读取固定名称的 JSON。"""
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise ValueError("Missing theme archive checksum")
    if size is not None and (type(size) is not int or not 0 < size <= MAX_ARCHIVE):
        raise ValueError("Invalid theme archive size")
    payload = _fetch(url, size or MAX_ARCHIVE)
    if (size is not None and len(payload) != size) or hashlib.sha256(payload).hexdigest() != digest.lower():
        raise ValueError("Theme archive checksum mismatch")
    with ZipFile(BytesIO(payload)) as archive:
        entries = [entry for entry in archive.infolist() if entry.filename == CHINESE_MEMBER]
        if len(entries) != 1 or not 0 < entries[0].file_size <= MAX_JSON:
            raise ValueError("Missing or ambiguous theme mapping in archive")
        if gifts is not None:
            files = [e for e in archive.infolist() if re.fullmatch(
                r"LimbusCompany_Data/Lang/LLC_zh-CN/EGOgift_[^/]+\.json", e.filename)]
            if not files or sum(e.file_size for e in files) > MAX_ARCHIVE:
                raise ValueError("Missing or oversized LLC gift data")
            parsed = {}
            for file in files:
                if not 0 < file.file_size <= 4 * MAX_JSON:
                    raise ValueError("Invalid LLC gift file size")
                for row in json.loads(archive.read(file).decode("utf-8-sig"))["dataList"]:
                    name = row.get("name")
                    if name and type(row.get("id")) is int and isinstance(name, str) and name.strip():
                        parsed[str(row["id"])] = name.strip()
            if not parsed:
                raise ValueError("Empty LLC gift data")
            gifts.clear()
            gifts.update(parsed)
        with archive.open(entries[0]) as stream:
            return _names(stream.read(MAX_JSON + 1))


def _latest_release():
    """固定到零协会最新正式发行版的唯一 ZIP 附件。"""
    try:
        release = _json(f"https://api.github.com/repos/{REPOSITORY}/releases/latest")
    except SOURCE_ERRORS:
        return _release_from_page()
    version = release.get("tag_name")
    if (not isinstance(version, str) or not re.fullmatch(r"v?[0-9]{10}", version)
            or release.get("draft") or release.get("prerelease")):
        raise ValueError("Unexpected localization release")
    name = f"LimbusLocalize_{version.removeprefix('v')}.zip"
    assets = [asset for asset in release.get("assets", []) if isinstance(asset, dict)
              and asset.get("name") == name and asset.get("state") == "uploaded"]
    if len(assets) != 1:
        raise ValueError("Missing or ambiguous localization ZIP")
    asset = assets[0]
    digest = asset.get("digest")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
        raise ValueError("Missing localization ZIP checksum")
    return version, name, digest[7:].lower(), asset.get("size")


def _release_from_page():
    """API 限流时从正式发行页和附件列表读取同一个 ZIP 的摘要。"""
    base = f"https://github.com/{REPOSITORY}/releases"
    with urlopen(Request(f"{base}/latest", headers={"User-Agent": "LALC"}), timeout=8) as response:
        destination = urlsplit(response.geturl())
    match = re.fullmatch(rf"/{re.escape(REPOSITORY)}/releases/tag/(v?[0-9]{{10}})", destination.path)
    if destination.scheme != "https" or destination.netloc != "github.com" or not match:
        raise ValueError("Unexpected localization release page")
    version = match[1]
    name = f"LimbusLocalize_{version.removeprefix('v')}.zip"
    assets = _fetch(f"{base}/expanded_assets/{version}", MAX_JSON).decode("utf-8")
    digests = re.findall(
        rf'<clipboard-copy\b[^>]*\baria-label="Copy to clipboard digest for {re.escape(name)}"'
        r'[^>]*\bvalue="sha256:([0-9a-fA-F]{64})"', assets
    )
    if len(digests) != 1:
        raise ValueError("Missing or ambiguous localization ZIP checksum")
    return version, name, digests[0].lower(), None


def _local_english(data_root):
    game = _local_game(data_root)
    if not game:
        return {}
    with (game / ENGLISH_PATH).open("rb") as stream:
        return _names(stream.read(MAX_JSON + 1))


def read_theme_mapping(data_root, cached, *, sync_gifts=False):
    """按游戏 ID 合并发行版中文和本机英文，保留下载渠道和补充来源。"""
    version, name, release_digest, size = _latest_release()
    release_url = f"https://github.com/{REPOSITORY}/releases/tag/{version}"
    chinese = {key: names["zh"] for key, names in cached.get("packs", {}).items() if names.get("zh")}
    channel = cached.get("chinese_channel")
    gift_names = dict(cached.get("gift_names", {}))
    needs_gifts = sync_gifts and not gift_names
    if needs_gifts or not chinese or cached.get("release") != version or cached.get("release_digest") != release_digest:
        chinese = {}
        gift_names = {}
        kwargs = {"gifts": gift_names} if sync_gifts or "gift_names" in cached else {}
        try:
            if cdk := _read_cdk(data_root):
                mirror = _mirror({"rid": "LLC"}, cdk)
                if (str(mirror.get("version_name", "")).removeprefix("v") == version.removeprefix("v")
                        and mirror.get("update_type") == "full"):
                    chinese = _chinese_archive(mirror.get("url"), mirror.get("sha256"), **kwargs)
                    channel = "mirror"
        except (*SOURCE_ERRORS, BadZipFile, RuntimeError, NotImplementedError):
            pass
        if not chinese:
            url = f"https://github.com/{REPOSITORY}/releases/download/{version}/{name}"
            chinese = _chinese_archive(url, release_digest, size, **kwargs)
            channel = "github"

    try:
        local = _local_english(data_root)
    except SOURCE_ERRORS:
        local = {}
    supplement = {}
    if chinese.keys() - local.keys():
        try:
            supplement = _names(_fetch(
                f"https://raw.githubusercontent.com/{REPOSITORY}/main/EN/{THEME_FILE}", MAX_JSON))
        except SOURCE_ERRORS:
            pass
    cached_english = {key: names["en"] for key, names in cached.get("packs", {}).items()
                      if names.get("en") and key in chinese}
    english = {**cached_english, **supplement, **local}
    packs = {key: {**({"zh": chinese[key]} if key in chinese else {}),
                   **({"en": english[key]} if key in english else {})}
             for key in sorted(chinese.keys() | english.keys(), key=int)}
    snapshot = {"release": version, "release_url": release_url, "release_digest": release_digest,
                "chinese_channel": channel, "english_local": len(local),
                "english_repository": len(supplement.keys() - local.keys()),
                "english_cached": len(cached_english.keys() - local.keys() - supplement.keys()), "packs": packs}
    if gift_names:
        snapshot["gift_names"] = gift_names
    if {key: value for key, value in cached.items() if key != "updated_at"} == snapshot:
        return cached
    return {**snapshot, "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def _theme_name_index(packs):
    """归一化名称后保留全部候选 ID，遇到跨 ID 重名时不自动归类。"""
    index = {}
    for game_id, names in packs.items():
        for name in names.values():
            if key := _gift_label_key(name):
                index.setdefault(key, set()).add(game_id)
    return index


class ThemePacksPage(QWidget):
    """用游戏 ID 合并卡片，并为现有工作流展开素材目录对应的倾向。"""

    def __init__(self, context, config):
        super().__init__()
        self._context = context
        tr = self._tr = context.translate
        config = config if isinstance(config, dict) else {}
        self._preferences = _restore_theme_pack_preferences(config.get(THEME_PACK_PREFERENCES_KEY))
        bindings = config.get("bindings")
        self._bindings = {
            path: game_id for path, game_id in bindings.items()
            if path.startswith(THEME_PACK_ASSET_GROUP + "/")
            and isinstance(game_id, str) and re.fullmatch(r"[1-9][0-9]*", game_id)
        } if isinstance(bindings, dict) else {}
        self._auto_enabled = config.get("auto_update") is not False
        self._live = context.store.page_resources.root is not None
        self._mapping_error = False
        try:
            self._mapping = context.read_resource_json(THEME_MAPPING_RESOURCE) or {}
            packs = self._mapping.get("packs")
            if self._mapping and (not isinstance(packs, dict) or not packs
                    or any(not re.fullmatch(r"[1-9][0-9]*", key) or not isinstance(names, dict)
                           or not names or any(code not in {"en", "zh"} or not isinstance(name, str)
                                              for code, name in names.items()) for key, names in packs.items())):
                raise ValueError("无效的本地主题包映射")
        except (OSError, ValueError):
            self._mapping = {}
            self._mapping_error = True
        self.on_change = lambda: None
        self._packs = {}
        self._cards = {}
        self._combos = {}
        self._matched = []
        self._rendered = 0
        self._issue = ""
        self._built = False

        layout = QVBoxLayout(self)
        mapping_card = CardWidget()
        mapping_layout = QVBoxLayout(mapping_card)
        actions = QHBoxLayout()
        self._mapping_status = CaptionLabel()
        self._mapping_status.setWordWrap(True)
        actions.addWidget(self._mapping_status, 1)
        self._auto_update = SwitchButton(tr("自动更新", "Auto-update"))
        self._auto_update.setOnText(tr("自动更新", "Auto-update"))
        self._auto_update.setOffText(tr("自动更新", "Auto-update"))
        self._auto_update.setChecked(self._auto_enabled)
        actions.addWidget(self._auto_update)
        self._update_mapping = PushButton(tr("更新映射", "Update mapping"))
        actions.addWidget(self._update_mapping)
        provenance = PushButton(tr("映射溯源", "Mapping source"))
        actions.addWidget(provenance)
        mapping_layout.addLayout(actions)
        layout.addWidget(mapping_card)

        filters = QHBoxLayout()
        self._search = LineEdit()
        self._search.setPlaceholderText(tr("搜索中英文名或 ID", "Search names or game ID"))
        self._search.setAccessibleName(self._search.placeholderText())
        filters.addWidget(self._search, 1)
        self._filter_preference = ComboBox()
        self._filter_preference.setAccessibleName(tr("按选择偏好筛选", "Filter by preference"))
        self._filter_preference.addItem(tr("全部偏好", "All preferences"), userData="")
        for preference, zh, en in THEME_PACK_PREFERENCES:
            self._filter_preference.addItem(tr(zh, en), userData=preference)
        filters.addWidget(self._filter_preference)
        self._refresh_button = PushButton(tr("刷新列表", "Refresh list"))
        filters.addWidget(self._refresh_button)
        layout.addLayout(filters)
        more = QHBoxLayout()
        self._filter_row = filters
        self._filter_overflow = more
        self._compact_filters = True
        self._multi_only = CheckBox(tr("仅多图候选", "Multiple candidates only"))
        more.addWidget(self._multi_only)
        self._unmatched_only = CheckBox(tr("仅未匹配", "Unmatched only"))
        more.addWidget(self._unmatched_only)
        more.addStretch(1)
        layout.addLayout(more)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        self._grid = QGridLayout(body)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(12)
        self._columns = 3
        for column in range(self._columns):
            self._grid.setColumnStretch(column, 1)
        self._scroll.setWidget(body)
        layout.addWidget(self._scroll, 1)

        self._empty = BodyLabel(tr("没有匹配的主题包", "No matching theme packs"))
        self._empty.hide()
        layout.addWidget(self._empty)
        self._count = BodyLabel()
        layout.addWidget(self._count)

        self._search.textChanged.connect(self._filter)
        self._filter_preference.currentIndexChanged.connect(self._filter)
        self._multi_only.toggled.connect(self._filter)
        self._unmatched_only.toggled.connect(self._filter)
        self._auto_update.checkedChanged.connect(self._set_auto_update)
        self._update_mapping.clicked.connect(self._request_mapping)
        provenance.clicked.connect(self._show_mapping_source)
        self._mapping_read = _CatalogRead()
        self._mapping_read.finished.connect(self._receive_mapping, Qt.ConnectionType.QueuedConnection)
        self._update_mapping.setEnabled(self._live)
        self._show_mapping_status()
        self._refresh_button.clicked.connect(lambda: self._request_catalog(force=True))
        self._snapshot = None
        self._catalog_pending = False
        self._catalog_read = _CatalogRead()
        self._catalog_read.finished.connect(self._receive_catalog, Qt.ConnectionType.QueuedConnection)
        self.on_catalog_change = lambda: None
        # 真正划到列表底部时才补下一批卡片，避免一次性解码全部封面
        self._scroll.verticalScrollBar().valueChanged.connect(self._on_scroll)

    def resizeEvent(self, event):
        """按页面宽度重排现有卡片和筛选，保留选择及已加载的封面。"""
        super().resizeEvent(event)
        margins = self.layout().contentsMargins()
        width = event.size().width() - margins.left() - margins.right()
        compact = width < 800
        if compact != self._compact_filters:
            old_row = self._filter_row if compact else self._filter_overflow
            row = self._filter_overflow if compact else self._filter_row
            for index, checkbox in enumerate((self._multi_only, self._unmatched_only)):
                old_row.removeWidget(checkbox)
                row.insertWidget(index if compact else row.count() - 1, checkbox)
            self._compact_filters = compact
        columns = 1 + sum(width >= minimum for minimum in (500, 800, 1200))
        if columns != self._columns:
            for column in range(max(columns, self._columns)):
                self._grid.setColumnStretch(column, int(column < columns))
            self._columns = columns
            for index, card in enumerate(list(self._cards.values())):
                self._grid.addWidget(card, index // columns, index % columns)

    def showEvent(self, event):
        super().showEvent(event)
        if self._catalog_pending:
            self._rebuild_catalog()

        app = QApplication.instance()
        if self._live and not app.property(THEME_AUTO_ATTEMPT):
            app.setProperty(THEME_AUTO_ATTEMPT, True)
            if self._auto_enabled:
                self._request_mapping()

    def _set_auto_update(self, enabled):
        self._auto_enabled = enabled
        self.on_change()

    def _show_mapping_status(self):
        tr = self._tr
        packs = self._mapping.get("packs", {})
        self._unmatched_only.setEnabled(bool(packs))
        if self._mapping_error:
            text = (tr("更新失败，继续使用上次成功的映射。", "Update failed. Using the last successful mapping.")
                    if packs else tr("暂无映射，可手动重试。", "No mapping available. You can retry manually."))
        elif packs:
            text = tr("已加载本地映射 · {0} 个游戏 ID", "Local mapping loaded · {0} game IDs").format(len(packs))
        else:
            text = tr("暂无映射", "No mapping available")
        self._mapping_status.setText(text)

    def _request_mapping(self):
        if not self._update_mapping.isEnabled() or self._context.requires_reload:
            return
        self._update_mapping.setEnabled(False)
        self._mapping_status.setText(self._tr("正在更新映射…", "Updating mapping…"))
        self._mapping_read.start(partial(read_theme_mapping, self._context.store.page_resources.root.parent,
                                         self._mapping), False)

    @Slot(object, bool)
    def _receive_mapping(self, result, _):
        """快照成功落盘后再重新归类；下载和保存失败都保留原映射。"""
        self._update_mapping.setEnabled(self._live)
        if self._context.requires_reload:
            self._show_mapping_status()
            return
        try:
            if isinstance(result, Exception):
                raise result
            if result != self._mapping:
                self._context.write_resource_json(THEME_MAPPING_RESOURCE, result)
        except Exception:
            self._mapping_error = True
        else:
            self._mapping_error = False
            self._preferences = self.submit()[THEME_PACK_PREFERENCES_KEY]
            self._mapping = result
            if self._snapshot is not None:
                self._index_packs(self._snapshot)
                self.on_catalog_change()
                self._catalog_pending = True
                if self.isVisible():
                    self._rebuild_catalog()
        self._show_mapping_status()

    def _show_mapping_source(self):
        tr = self._tr
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("映射溯源", "Mapping source"))
        layout = QVBoxLayout(dialog)
        release = self._mapping.get("release", "")
        revision = self._mapping.get("commit", "")
        release_valid = isinstance(release, str) and bool(re.fullmatch(r"v?[0-9]{10}", release))
        commit_valid = isinstance(revision, str) and bool(re.fullmatch(r"[0-9a-f]{40}", revision))
        link = f"https://github.com/{REPOSITORY}"
        chinese = CardWidget()
        chinese_layout = QVBoxLayout(chinese)
        chinese_layout.addWidget(StrongBodyLabel(tr("中文 · 零协会正式发行包", "Chinese · Localize Limbus Company release")))
        if release_valid:
            chinese_layout.addWidget(BodyLabel(release))
            channel = {"mirror": tr("Mirror 酱", "MirrorChyan"), "github": "GitHub"}.get(
                self._mapping.get("chinese_channel"), tr("未知", "Unknown"))
            chinese_layout.addWidget(CaptionLabel(tr("实际下载渠道：{0}", "Downloaded via: {0}").format(channel)))
            release_button = PushButton(tr("查看 Release", "View release"))
            release_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(f"{link}/releases/tag/{release}")))
            chinese_layout.addWidget(release_button)
        else:
            chinese_layout.addWidget(BodyLabel(
                tr("旧版映射 · {0}", "Previous mapping · {0}").format(revision[:12]) if commit_valid
                else tr("暂无已下载的映射。", "No downloaded mapping.")
            ))
        layout.addWidget(chinese)

        english = CardWidget()
        english_layout = QVBoxLayout(english)
        english_layout.addWidget(StrongBodyLabel(tr("英文 · 游戏文本", "English · Game localization")))
        if self._mapping.get("english_local"):
            english_layout.addWidget(BodyLabel(tr("本机 Steam 游戏文件", "Local Steam game files")))
        if self._mapping.get("english_repository"):
            english_layout.addWidget(BodyLabel(tr("零协会仓库英文表补缺", "Missing entries filled from the repository")))
        if self._mapping.get("english_cached"):
            english_layout.addWidget(BodyLabel(tr("部分英文来自上次保存的映射", "Some English names come from the saved mapping")))
        english_button = PushButton(tr("查看零协会英文文件", "View English repository source"))
        english_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(ENGLISH_URL)))
        english_layout.addWidget(english_button)
        layout.addWidget(english)
        info = CaptionLabel(tr("更新时间 {0}", "Updated {0}").format(self._mapping.get("updated_at", "")))
        info.setTextFormat(Qt.TextFormat.PlainText)
        info.setVisible(bool(self._mapping.get("updated_at")))
        layout.addWidget(info)
        layout.addWidget(CaptionLabel("Localize Limbus Company · CC BY-NC-SA 4.0"))
        close = PushButton(tr("关闭", "Close"))
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()

    def _request_catalog(self, *, force=False):
        """在后台读取主题包素材，保留当前列表。"""
        if not self._refresh_button.isEnabled():
            return
        self._refresh_button.setEnabled(False)
        if self._snapshot is None:
            self._count.setText(self._tr("正在读取主题包…", "Loading theme packs…"))
        self._catalog_read.start(partial(self._context.list_asset_image_groups, THEME_PACK_ASSET_GROUP), force)

    @Slot(object, bool)
    def _receive_catalog(self, groups, force):
        """主题包索引在后台更新，卡片只在可见时构建。"""
        self._refresh_button.setEnabled(True)
        if isinstance(groups, Exception):
            self._issue = self._tr("无法读取主题包素材目录。", "Unable to read theme pack asset folders.")
            self._update_count()
            self.on_catalog_change()
            return
        if not force and groups == self._snapshot and not self._issue:
            return
        self._snapshot = groups
        self._issue = ""
        self._index_packs(groups)
        self._catalog_pending = True
        self.on_catalog_change()
        if self.isVisible():
            self._rebuild_catalog()

    def _index_packs(self, groups):
        """合并本机目录，并按英文优先迁移尚无 ID 倾向的旧配置。"""
        old = self.submit()
        mapping = self._mapping.get("packs", {})
        names = _theme_name_index(mapping)
        packs, legacy = {}, {}
        prefix = THEME_PACK_ASSET_GROUP + "/"
        for path in sorted(set(groups) | {key for key in self._preferences if key.startswith(prefix)}):
            leaf = path.removeprefix(prefix).strip()
            if not path.startswith(prefix) or not leaf or "/" in leaf:
                continue
            game_id = self._bindings.get(path)
            if game_id is None:
                candidates = names.get(_gift_label_key(leaf), set())
                if len(candidates) == 1:
                    game_id = next(iter(candidates))
                    self._bindings[path] = game_id
            if game_id not in mapping:
                game_id = None
            key = THEME_ID_PREFIX + game_id if game_id else path
            labels = mapping.get(game_id, {})
            if game_id and path in self._preferences:
                english = _gift_label_key(labels.get("en", ""))
                rank = 0 if english and english == _gift_label_key(leaf) else 1
                legacy.setdefault(key, []).append((rank, path, self._preferences[path]))
            images = _unique_hashes(groups.get(path, ()))
            if images:
                name = self._tr(labels.get("zh", ""), labels.get("en", ""))
                other = self._tr(labels.get("en", ""), labels.get("zh", ""))
                pack = packs.setdefault(key, {"name": name or other or leaf,
                                              "other": other if name and other != name else "",
                                              "id": game_id, "images": []})
                pack["images"].extend((path, image) for image in images)
        for key, candidates in legacy.items():
            self._preferences.setdefault(key, min(candidates)[2])
        locale = "zh" if self._context.language == "zh_CN" else "en"
        for pack in packs.values():
            preferred = _gift_label_key(mapping.get(pack["id"], {}).get(locale, ""))
            if preferred:
                pack["images"].sort(key=lambda item: _gift_label_key(item[0].rsplit("/", 1)[-1]) != preferred)
        self._packs = packs
        self._issue = "" if packs else self._tr(
            "素材库里还没有主题包图片。", "The asset library has no theme pack images."
        )
        if self.submit() != old:
            self.on_change()

    def _rebuild_catalog(self):
        """用已读取的素材重建卡片，保留偏好和筛选条件。"""
        self._catalog_pending = False
        self._built = True
        self._filter()

    def _preference(self, logical_name) -> str:
        """返回该主题包当前的偏好；缺失或未知取值一律按默认选择处理。"""
        allowed = {value for value, _, _ in THEME_PACK_PREFERENCES}
        value = self._preferences.get(logical_name)
        return value if value in allowed else THEME_PACK_PREFERENCE_DEFAULT

    def _set_preference(self, logical_name, value):
        """记录下拉框选择；未知取值一律按默认选择处理。"""
        allowed = {item[0] for item in THEME_PACK_PREFERENCES}
        self._preferences[logical_name] = (
            value if value in allowed else THEME_PACK_PREFERENCE_DEFAULT
        )

    def _on_preference_changed(self, logical_name, combo, index):
        """偏好改变后记录取值；正在按偏好筛选时延后重建，避免在信号里删掉下拉框。"""
        self._set_preference(logical_name, combo.itemData(index))
        self.on_change()
        if self._filter_preference.currentData():
            QTimer.singleShot(0, self._filter)

    def _filter(self, *_):
        """按搜索词与选择偏好计算命中集，再重建网格的第一批卡片。"""
        if not self._built:
            return
        try:
            phrase = _gift_label_key(self._search.text())
        except RuntimeError:
            # 页面可能已被销毁：延后的重建直接放弃
            return
        preference = self._filter_preference.currentData()
        matched = []
        for logical_name in sorted(
            self._packs, key=lambda key: (self._packs[key]["name"].casefold(), key)
        ):
            pack = self._packs[logical_name]
            keywords = [pack["name"], pack["other"], pack["id"] or "",
                        *(path.rsplit("/", 1)[-1] for path, _ in pack["images"])]
            if phrase and not any(phrase in _gift_label_key(word) for word in keywords):
                continue
            if preference and self._preference(logical_name) != preference:
                continue
            if self._multi_only.isChecked() and len(pack["images"]) < 2:
                continue
            if self._unmatched_only.isEnabled() and self._unmatched_only.isChecked() and pack["id"]:
                continue
            matched.append(logical_name)
        self._matched = matched
        self._rebuild_grid()

    def _rebuild_grid(self):
        """清掉旧卡片，按命中集重建首批卡片，并保证列表能滚动。"""
        for logical_name in list(self._cards):
            card = self._cards.pop(logical_name)
            self._grid.removeWidget(card)
            card.setParent(None)
            card.deleteLater()
        self._combos = {}
        self._rendered = 0
        self._render_more()
        self._ensure_scrollable()
        self._update_count()
        self._empty.setVisible(not self._matched)

    def _update_count(self):
        text = self._tr("{0} 个主题包", "{0} theme packs").format(len(self._matched))
        if self._mapping.get("packs"):
            missing = sum(pack["id"] is None for pack in self._packs.values())
            text += self._tr(" · {0} 个未匹配", " · {0} unmatched").format(missing)
        if self._issue:
            text = f"{text}  {self._issue}"
        self._count.setText(text)

    def _render_more(self):
        """追加下一批命中卡片；已建满命中集时什么都不做。"""
        stop = min(self._rendered + THEME_PACK_BATCH, len(self._matched))
        for index in range(self._rendered, stop):
            self._append_card(self._matched[index], index)
        self._rendered = stop

    def _append_card(self, logical_name, index):
        """创建一张卡片并放到网格；封面只在这里读取一次，未创建的卡片不解码图片。"""
        pack = self._packs[logical_name]
        name = pack["name"]
        card = CardWidget()
        card.setObjectName("mirrorThemePackCard")
        card.setBorderRadius(10)
        card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        stack = QVBoxLayout(card)
        stack.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)

        cover = QLabel()
        cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cover.setFixedHeight(THEME_PACK_COVER_HEIGHT)
        cover.setAccessibleName(self._tr("{0}的封面", "Cover of {0}").format(name))
        corner = QGridLayout(cover)
        corner.setContentsMargins(0, 0, 1, 0)
        pixmap, digest = self._cover(pack["images"])
        if pixmap is None:
            placeholder = IconWidget(FluentIcon.PHOTO, cover)
            placeholder.setFixedSize(48, 48)
            corner.addWidget(placeholder, 0, 0, Qt.AlignmentFlag.AlignCenter)
        else:
            cover.setPixmap(
                pixmap.scaled(
                    THEME_PACK_COVER_WIDTH,
                    THEME_PACK_COVER_HEIGHT,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            cover.setToolTip(digest)
        stack.addWidget(cover)
        if len(pack["images"]) > 1:
            count = CaptionLabel(self._tr("{0} 张", "{0} images").format(len(pack["images"])))
            count.setAccessibleName(self._tr("{0} 张候选图片", "{0} candidate images").format(len(pack["images"])))
            setCustomStyleSheet(
                count,
                "QLabel {background:#f3f4f5; border:1px solid #e1e3e5; border-radius:9px; padding:1px 7px; color:#41454a;}",
                "QLabel {background:#343434; border:1px solid #555; border-radius:9px; padding:1px 7px; color:#eee;}",
            )
            corner.addWidget(count, 0, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)

        title = BodyLabel(name)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        title.setMinimumHeight(23)
        title.setToolTip(logical_name)
        stack.addWidget(title, 1)
        subtitle_text = pack["other"] or (
            self._tr("未匹配", "Unmatched") if not pack["id"] and self._mapping.get("packs") else ""
        )
        if subtitle_text:
            subtitle = CaptionLabel(subtitle_text)
            subtitle.setTextFormat(Qt.TextFormat.PlainText)
            subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
            subtitle.setWordWrap(True)
            stack.addWidget(subtitle)

        combo = ComboBox()
        for preference, zh, en in THEME_PACK_PREFERENCES:
            combo.addItem(self._tr(zh, en), userData=preference)
        combo.setCurrentIndex(max(0, combo.findData(self._preference(logical_name))))
        combo.setAccessibleName(
            self._tr("{0}的选择偏好", "Selection preference for {0}").format(name)
        )
        combo.currentIndexChanged.connect(
            lambda index, key=logical_name, box=combo: self._on_preference_changed(key, box, index)
        )
        footer = QHBoxLayout()
        footer.addWidget(combo, 1)
        detail = PushButton(self._tr("详情", "Details"))
        detail.setAccessibleName(self._tr("{0}的详情", "Details for {0}").format(name))
        detail.clicked.connect(lambda checked=False: self._open_detail(logical_name))
        footer.addWidget(detail)
        stack.addLayout(footer)
        self._combos[logical_name] = combo

        # 状态标签在入布局前可能显示，必须先设定父控件。
        status = CaptionLabel(card)
        status.setWordWrap(True)
        if pixmap is None:
            status.setText(self._tr("缺图：图片无法读取", "Missing: image is unreadable"))
            status.setTextColor("#7a4b00", "#ffd078")
        status.setVisible(bool(status.text()))
        stack.addWidget(status)

        self._grid.addWidget(card, index // self._columns, index % self._columns)
        self._cards[logical_name] = card

    def _open_detail(self, logical_name):
        """按需读取候选图；切换缩略图仅影响本次预览。"""
        pack = self._packs[logical_name]
        dialog = QDialog(self)
        dialog.setWindowTitle(self._tr("主题包详情", "Theme pack details"))
        dialog.resize(484, 500)
        layout = QVBoxLayout(dialog)
        title = StrongBodyLabel(pack["name"])
        title.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(title)
        preview = QLabel()
        preview.setFixedHeight(260)
        preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(preview)
        image_info = BodyLabel()
        image_info.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(image_info)
        choices = QListWidget()
        choices.setAccessibleName(self._tr("候选图片", "Candidate images"))
        choices.setViewMode(QListWidget.ViewMode.IconMode)
        choices.setFlow(QListWidget.Flow.LeftToRight)
        choices.setWrapping(False)
        choices.setMovement(QListWidget.Movement.Static)
        choices.setIconSize(QSize(56, 56))
        choices.setGridSize(QSize(80, 80))
        choices.setFixedHeight(105)
        layout.addWidget(choices)
        buttons = QHBoxLayout()
        buttons.addStretch()
        zoom = PushButton(self._tr("放大", "Zoom"))
        transfer = PushButton(self._tr("迁移所选素材…", "Move selected asset…") if pack["id"]
                              else self._tr("绑定所选素材…", "Bind selected asset…"))
        transfer.setEnabled(bool(self._mapping.get("packs")))
        transfer.clicked.connect(lambda: self._transfer_asset(dialog, logical_name, choices.currentItem()))
        buttons.addWidget(transfer)
        close = PushButton(self._tr("关闭", "Close"))
        buttons.addWidget(zoom)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        images = {}
        for number, (path, digest) in enumerate(pack["images"], 1):
            key = (path, digest)
            pixmap, _ = self._cover([key])
            if pixmap is not None:
                images[key] = pixmap
            item = QListWidgetItem(QIcon(pixmap) if pixmap is not None else QIcon(), str(number))
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setToolTip(path)
            choices.addItem(item)

        def select(item, *_):
            key = tuple(item.data(Qt.ItemDataRole.UserRole)) if item else ()
            pixmap = images.get(key)
            image_info.setText(key[0] if key else "")
            preview.clear()
            if pixmap is None:
                preview.setText(self._tr("图片无法读取", "Image is unreadable"))
            else:
                preview.setPixmap(pixmap.scaled(420, 254, Qt.AspectRatioMode.KeepAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation))
            zoom.setEnabled(pixmap is not None)

        def enlarge(*_):
            item = choices.currentItem()
            pixmap = images.get(tuple(item.data(Qt.ItemDataRole.UserRole))) if item else None
            if pixmap is None:
                return
            full = QDialog(dialog)
            full.setWindowTitle(pack["name"])
            image = QLabel()
            image.setPixmap(pixmap.scaled(640, 640, Qt.AspectRatioMode.KeepAspectRatio,
                                          Qt.TransformationMode.SmoothTransformation))
            QVBoxLayout(full).addWidget(image)
            full.exec()

        choices.currentItemChanged.connect(select)
        choices.itemActivated.connect(enlarge)
        zoom.clicked.connect(enlarge)
        close.clicked.connect(dialog.accept)
        choices.setCurrentRow(0)
        dialog.exec()

    def _transfer_asset(self, parent, origin, item):
        """对照源图、目标封面和原组保留目录后，提交单个目录的归类。"""
        if item is None or origin not in self._packs or self._context.requires_reload:
            return
        tr = self._tr
        path, digest = item.data(Qt.ItemDataRole.UserRole)
        origin_pack = self._packs[origin]
        moving = origin_pack["id"] is not None
        dialog = QDialog(parent)
        dialog.resize(752, 540)
        dialog.setWindowTitle(tr("迁移素材", "Move asset") if moving else tr("绑定素材", "Bind asset"))
        layout = QVBoxLayout(dialog)
        heading = StrongBodyLabel(dialog.windowTitle())
        layout.addWidget(heading)
        cards = QHBoxLayout()

        def panel(title):
            card = CardWidget()
            column = QVBoxLayout(card)
            column.addWidget(StrongBodyLabel(title))
            cards.addWidget(card, 1)
            return column

        def preview(label, images):
            pixmap, _ = self._cover(images)
            if pixmap is None:
                label.setText(tr("无可预览图片", "No preview image"))
            else:
                label.setPixmap(pixmap.scaled(240, 168, Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation))

        def image_label(column):
            label = QLabel()
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setFixedHeight(174)
            column.addWidget(label)
            return label

        left = panel(tr("本次操作的素材目录", "Selected asset folder"))
        origin_label = BodyLabel(origin_pack["name"])
        origin_label.setTextFormat(Qt.TextFormat.PlainText)
        left.addWidget(origin_label)
        preview(image_label(left), [(path, digest)])
        folder = BodyLabel(path.rsplit("/", 1)[-1])
        folder.setTextFormat(Qt.TextFormat.PlainText)
        folder.setWordWrap(True)
        left.addWidget(folder)
        count = sum(candidate == path for candidate, _ in origin_pack["images"])
        hint = CaptionLabel(tr("此目录的 {0} 张候选图一起处理", "All {0} candidate images in this folder move together").format(count))
        hint.setWordWrap(True)
        left.addWidget(hint)

        right = panel(tr("目标卡包", "Destination theme pack"))
        targets = EditableComboBox()
        targets.setPlaceholderText(tr("搜索中英文名或 ID", "Search name or game ID"))
        targets.setAccessibleName(tr("目标卡包", "Destination theme pack"))
        for game_id, names in sorted(self._mapping.get("packs", {}).items(), key=lambda item: int(item[0])):
            if game_id != origin_pack["id"]:
                codes = ("zh", "en") if self._context.language == "zh_CN" else ("en", "zh")
                label = " · ".join([*(names[code] for code in codes if code in names), f"ID {game_id}"])
                targets.addItem(label, userData=game_id)
        targets.setCurrentIndex(-1)
        completer = QCompleter([targets.itemText(i) for i in range(targets.count())], targets)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        targets.setCompleter(completer)
        right.addWidget(targets)
        dest_preview = image_label(right)
        layout.addLayout(cards)

        leftover = list(dict.fromkeys(asset for asset, _ in origin_pack["images"] if asset != path))
        if leftover:
            remaining = BodyLabel(tr("留在原组：{0}", "Stays in the original pack: {0}").format(
                "、".join(asset.rsplit("/", 1)[-1] for asset in leftover)
            ))
            remaining.setTextFormat(Qt.TextFormat.PlainText)
            remaining.setWordWrap(True)
            layout.addWidget(remaining)
        result = BodyLabel()
        result.setWordWrap(True)
        layout.addWidget(result)
        layout.addStretch(1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = PushButton(tr("取消", "Cancel"))
        confirm = PrimaryPushButton(tr("确认迁移所选素材", "Move selected asset") if moving
                                    else tr("确认绑定所选素材", "Bind selected asset"))
        buttons.addWidget(cancel)
        buttons.addWidget(confirm)
        layout.addLayout(buttons)

        def selected():
            index = targets.findText(targets.text().strip())
            return targets.itemData(index) if index >= 0 else None

        def show_destination(*_):
            target_id = selected()
            confirm.setEnabled(bool(target_id))
            key = THEME_ID_PREFIX + target_id if target_id else ""
            preview(dest_preview, self._packs.get(key, {}).get("images", []))
            if not target_id:
                result.setText(tr("请选择目标卡包。", "Choose a destination theme pack."))
                return
            labels = {value: tr(zh, en) for value, zh, en in THEME_PACK_PREFERENCES}
            if key in self._preferences:
                message = tr("使用目标卡包已有倾向：{0}", "Use the destination's preference: {0}")
                value = self._preference(key)
            else:
                message = tr("目标未设倾向，继承所选素材的倾向：{0}", "Destination has no preference. Inherit: {0}")
                value = self._preference(origin)
            result.setText(message.format(labels[value]))

        targets.textChanged.connect(show_destination)
        targets.currentIndexChanged.connect(show_destination)
        cancel.clicked.connect(dialog.reject)
        confirm.clicked.connect(dialog.accept)
        show_destination()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            target_id = selected()
            if (not target_id or self._context.requires_reload
                    or target_id not in self._mapping.get("packs", {})
                    or (path, digest) not in self._packs.get(origin, {}).get("images", [])):
                return
            self._rebind_asset(path, origin, target_id)
            parent.accept()

    def _rebind_asset(self, path, origin, target_id):
        """只改所选目录的归类；目标的显式倾向优先于继承。"""
        target_key = THEME_ID_PREFIX + target_id
        if origin in self._preferences:
            self._preferences.setdefault(target_key, self._preference(origin))
        self._bindings[path] = target_id
        self._index_packs(self._snapshot)
        self.on_change()
        self.on_catalog_change()
        self._rebuild_catalog()

    def _cover(self, images):
        """按素材库顺序读取第一张能解码的封面；都读不出时返回 (None, "")。"""
        for logical_name, digest in images:
            pixmap = QPixmap()
            try:
                image = self._context.read_asset_image(logical_name, digest)
            except (OSError, ValueError):
                continue
            if image and pixmap.loadFromData(image, "PNG") and not pixmap.isNull():
                return pixmap, digest
        return None, ""

    def _ensure_scrollable(self):
        """窗口很高时列表可能撑不出滚动条；只在可见时补一批，避免未打开就解码全部封面。"""
        try:
            visible = self.isVisible()
        except RuntimeError:
            # 页面可能已被销毁：定时补批不再继续
            return
        if not visible or self._rendered >= len(self._matched):
            return
        bar = self._scroll.verticalScrollBar()
        if bar.maximum() > 0:
            return
        self._render_more()
        QTimer.singleShot(0, self._ensure_scrollable)

    def _on_scroll(self, *_):
        """只有真正划到底部才补下一批；一次到底只补一批，不会一下滑就铺开全部主题包。"""
        if self._rendered >= len(self._matched):
            return
        bar = self._scroll.verticalScrollBar()
        if bar.maximum() <= 0 or bar.value() < bar.maximum():
            return
        self._render_more()

    def submit(self) -> dict:
        """按游戏 ID 保存倾向，同时展开现有工作流所读的素材路径。"""
        preferences = dict(self._preferences)
        for path, game_id in self._bindings.items():
            key = THEME_ID_PREFIX + game_id
            if key in preferences and game_id in self._mapping.get("packs", {}):
                preferences[path] = preferences[key]
        return {THEME_PACK_PREFERENCES_KEY: preferences,
                "bindings": dict(self._bindings), "auto_update": self._auto_enabled}


class MirrorPage(QWidget):
    """镜牢设置页，统一提交运行配置、饰品图鉴、主题包偏好与楼层 debuff 规避顺序。"""

    def localization_request(self):
        page = self._theme_packs
        if not page._update_mapping.isEnabled() or page._context.requires_reload:
            raise ValueError("镜牢资料正在更新，请稍后重试。 / Mirror data busy.")
        return partial(read_theme_mapping, page._context.store.page_resources.root.parent,
                       deepcopy(page._mapping), sync_gifts=True)

    def apply_localization(self, mapping):
        page = self._theme_packs
        page._receive_mapping(mapping, True)
        if page._mapping_error or page._context.requires_reload:
            raise ValueError("汉化数据保存失败。 / Cannot save localization.")
        gifts = self._shop_gifts
        if gifts._refresh_button.isEnabled():
            gifts._request_catalog(force=True)
        else:
            gifts._reload_after_edit = True

    def __init__(self, context):
        super().__init__()
        self._context = context
        config = context.load(
            {
                SETTLEMENT_RULES_KEY: None,
                DIFFICULTY_KEY: DIFFICULTY_DEFAULT,
                SHOP_COST_KEY: DEFAULT_SHOP_COST,
                SHOP_STOP_GIFT_SLOTS_KEY: DEFAULT_SHOP_STOP_GIFT_SLOTS,
                SHOP_UNRECORDED_KEY: DEFAULT_SHOP_UNRECORDED,
                SHOP_SKILL_REPLACE_KEY: DEFAULT_SHOP_SWITCH,
                SHOP_BUY_GIFTS_KEY: DEFAULT_SHOP_SWITCH,
                SHOP_MAINTAIN_TIMING_KEY: SHOP_MAINTAIN_TIMING_DEFAULT,
                SHOP_FUSE_GIFTS_KEY: DEFAULT_SHOP_SWITCH,
                FLOOR_DEBUFFS_KEY: None,
                PATH_WEIGHTS_KEY: None,
                THEME_PACK_UNEXPLORED_KEY: DEFAULT_THEME_PACK_UNEXPLORED,
            }
        )
        self._settlement_rules = _restore_settlement_rules(config.get(SETTLEMENT_RULES_KEY))
        # 难度只在总览顶部提供选择：工作流在主题包选择页按它核对并切换游戏难度
        self._difficulty = _restore_difficulty(config.get(DIFFICULTY_KEY))
        # 队伍顺序只读页面资源 team_order：页面显示、页面保存与运行选队共用同一份
        self._teams = self._read_saved_order()
        self._order_timer = QTimer(self)
        self._order_timer.setInterval(1000)
        self._order_timer.timeout.connect(self._refresh_order)
        self._shop_cost = _restore_shop_cost(config.get(SHOP_COST_KEY))
        self._shop_stop_gift_slots = _restore_shop_stop_gift_slots(
            config.get(SHOP_STOP_GIFT_SLOTS_KEY)
        )
        self._shop_unrecorded = _restore_shop_unrecorded(config.get(SHOP_UNRECORDED_KEY))
        # 商店自动动作开关：旧配置缺键时按开启处理
        self._shop_switches = {
            key: _restore_shop_switch(config.get(key)) for key, *_ in SHOP_SWITCHES
        }
        # 商店设置「饰品自维护」时点：新键优先，缺失时按旧开关 shop_fuse_maintain_gifts 迁移
        self._shop_maintain_timing = _restore_shop_maintain_timing(
            config.get(SHOP_MAINTAIN_TIMING_KEY),
            config.get(SHOP_FUSE_MAINTAIN_KEY),
        )
        self._star_levels = _restore_star_levels(config.get(STAR_LEVELS_KEY))
        self._star_enabled = _restore_star_enabled(config.get(STAR_ENABLED_KEY), self._star_levels)
        self._star_buttons = {}
        # 楼层饰品 debuff 规避顺序：旧配置没有该字段时用页面默认顺序
        self._floor_debuffs = _restore_floor_debuffs(config.get(FLOOR_DEBUFFS_KEY))
        # 寻路节点权重：旧配置没有该字段时用默认分数与交错成本
        self._path_weights = _restore_path_weights(config.get(PATH_WEIGHTS_KEY))
        # 总览「主题包」卡片上的选项：优先探索未探索卡包，旧配置没有该键时按关闭处理
        self._theme_pack_unexplored = _restore_theme_pack_unexplored(
            config.get(THEME_PACK_UNEXPLORED_KEY)
        )

        tr = self._context.translate
        self._pending = {}
        self._pending_order = None
        self._summaries = {}
        self._routes = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 12, 20, 10)
        root.addWidget(TitleLabel(tr("镜牢", "Mirror Dungeons")))
        self._pivot = Pivot()
        root.addWidget(self._pivot)
        self._save_error = CardWidget()
        warning = QHBoxLayout(self._save_error)
        warning.addWidget(BodyLabel(tr("修改未保存。当前仍用上次保存值。", "Changes not saved. The last saved values still apply.")), 1)
        retry = PushButton(tr("重试", "Retry"))
        retry.clicked.connect(self._retry_save)
        warning.addWidget(retry)
        root.addWidget(self._save_error)
        self._save_error.hide()
        self._tabs = QStackedWidget()
        root.addWidget(self._tabs, 1)
        self._shop_gifts = ShopGiftsPage(context, config.get(SHOP_GIFTS_KEY))
        self._shop_gifts.on_change = lambda: self._save_changes(SHOP_GIFTS_KEY)
        self._theme_packs = ThemePacksPage(context, config.get(THEME_PACKS_KEY))
        self._theme_packs.on_change = lambda: self._save_changes(THEME_PACKS_KEY)
        self._shop_gifts.on_catalog_change = self._refresh_overview
        self._theme_packs.on_catalog_change = self._refresh_overview
        for key, zh, en, page in (
            ("overview", "总览", "Overview", self._build_overview()),
            ("teams", "队伍轮换", "Team rotation", self._build_team_card()),
            ("stars", "星光强化", "Starlight", self._build_star_tab()),
            ("shop", "商店设置", "Shop settings", self._build_shop_tab()),
            ("gifts", "饰品配置", "Gift settings", self._shop_gifts),
            ("themes", "主题包", "Theme packs", self._theme_packs),
        ):
            self._routes[key] = self._tabs.addWidget(page)
            self._pivot.addItem(key, tr(zh, en), lambda checked, route=key: self._select_tab(route))
        self._pivot.setCurrentItem("overview")
        self._refresh_team_section()
        self._refresh_overview()

    def _select_tab(self, key):
        self._pivot.setCurrentItem(key)
        self._tabs.setCurrentIndex(self._routes[key])
        self._refresh_overview()

    def _build_overview(self):
        """按单列展示八组运行摘要，不在总览重复提供编辑控件。"""
        tr = self._context.translate
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 4, 3, 4)
        layout.setSpacing(6)
        # 难度选择放在总览最上面：它属于每场镜牢的运行参数，工作流在主题包选择页按它核对并切换难度
        difficulty = ComboBox()
        for value, value_zh, value_en in DIFFICULTY_VALUES:
            difficulty.addItem(tr(value_zh, value_en), userData=value)
        difficulty.setCurrentIndex(max(0, difficulty.findData(self._difficulty)))
        difficulty.setAccessibleName(tr("镜牢难度", "Mirror Dungeon difficulty"))
        difficulty.currentIndexChanged.connect(self._set_difficulty)
        self._difficulty_combo = difficulty
        layout.addWidget(self._setting_card(tr("难度", "Difficulty"), difficulty))
        for key, zh, en, callback in (
            ("teams", "队伍轮换", "Team rotation", None),
            ("path", "寻路节点权重", "Path node weights", self._open_path_dialog),
            ("debuff", "楼层 DEBUFF", "Floor debuffs", self._open_debuff_dialog),
            ("stars", "星光强化", "Starlight", None),
            ("rewards", "结算设置", "Rewards", self._open_rewards_dialog),
            ("shop", "商店设置", "Shop settings", None),
            ("gifts", "饰品配置", "Gift settings", None),
            ("themes", "主题包", "Theme packs", None),
        ):
            summary = CaptionLabel()
            summary.setTextFormat(Qt.TextFormat.PlainText)
            summary.setWordWrap(key != "path")
            if key == "path":
                summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                summary.installEventFilter(self)
            self._summaries[key] = summary
            edit = PushButton(tr("编辑", "Edit"))
            edit.setAccessibleName(tr("编辑 ", "Edit ") + tr(zh, en))
            edit.clicked.connect(callback if callback is not None else lambda checked=False, route=key: self._select_tab(route))
            control = edit
            if key == "themes":
                # 开发者要求：最后一张「主题包」卡片在编辑按钮左边加一个选项，默认关闭
                self._theme_unexplored_check = CheckBox(
                    tr("优先探索未探索卡包", "Prefer unexplored theme packs")
                )
                self._theme_unexplored_check.setChecked(self._theme_pack_unexplored)
                self._theme_unexplored_check.setAccessibleName(
                    tr("优先探索未探索卡包", "Prefer unexplored theme packs")
                )
                self._theme_unexplored_check.setToolTip(tr(
                    "打开后，选择主题包时优先选还没有探索过的卡包；默认关闭。",
                    "When on, theme pack selection prefers packs you have not explored yet. "
                    "Off by default.",
                ))
                self._theme_unexplored_check.toggled.connect(self._set_theme_pack_unexplored)
                control = QWidget()
                control_row = QHBoxLayout(control)
                control_row.setContentsMargins(0, 0, 0, 0)
                control_row.setSpacing(10)
                control_row.addWidget(self._theme_unexplored_check, 0, Qt.AlignmentFlag.AlignVCenter)
                control_row.addWidget(edit, 0, Qt.AlignmentFlag.AlignVCenter)
            layout.addWidget(self._setting_card(tr(zh, en), control, summary))
        layout.addStretch(1)
        scroll.setWidget(panel)
        return scroll

    def _set_difficulty(self, index):
        """难度下拉改变后立即保存：只接受 normal／hard，其余值按普通处理。"""
        value = self._difficulty_combo.itemData(index)
        allowed = {item[0] for item in DIFFICULTY_VALUES}
        self._difficulty = value if value in allowed else DIFFICULTY_DEFAULT
        self._save_changes(DIFFICULTY_KEY)

    def _set_shop_maintain_timing(self, index):
        """「饰品自维护」时点改变后立即保存：只接受融合前／融合后／关闭，其余值按融合后处理。"""
        value = self._shop_maintain_combo.itemData(index)
        allowed = {item[0] for item in SHOP_MAINTAIN_TIMINGS}
        self._shop_maintain_timing = value if value in allowed else SHOP_MAINTAIN_TIMING_DEFAULT
        self._save_changes(SHOP_MAINTAIN_TIMING_KEY)

    def _set_theme_pack_unexplored(self, checked):
        """总览的主题包选项改变后立即保存：只接受布尔值，其余按关闭处理。"""
        self._theme_pack_unexplored = bool(checked)
        self._save_changes(THEME_PACK_UNEXPLORED_KEY)

    def _setting_card(self, title, control, detail=None):
        card = CardWidget()
        row = QHBoxLayout(card)
        row.setContentsMargins(13, 8, 13, 8)
        labels = QVBoxLayout()
        labels.setSpacing(2)
        heading = StrongBodyLabel(title)
        heading.setWordWrap(True)
        labels.addWidget(heading)
        if detail is not None:
            labels.addWidget(detail)
        row.addLayout(labels, 1)
        row.addWidget(control)
        return card

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and watched is self._summaries.get("path"):
            self._elide_weights()
        return super().eventFilter(watched, event)

    def _elide_weights(self):
        label = self._summaries["path"]
        label.setText(label.fontMetrics().elidedText(label.toolTip(), Qt.TextElideMode.ElideRight, label.width()))

    def _refresh_overview(self):
        tr = self._context.translate
        weights = self._path_weights["weights"]
        order = sorted(PATH_WEIGHT_KEYS, key=lambda kind: -weights[kind])
        self._summaries["path"].setToolTip(" · ".join(
            f"{_path_weight_name(self._context, kind).split('（', 1)[0]} {weights[kind]}" for kind in order
        ))
        self._elide_weights()
        self._summaries["teams"].setText(
            tr("下一支：{0} · 共 {1} 支轮换", "Next: {0} · {1} teams").format(_team_name(self._context, self._teams[0]), len(self._teams))
            if self._teams else tr("未选择队伍 · 使用队伍 1", "No teams selected · using Team 1")
        )
        names = {key: tr(zh, en).split("（", 1)[0] for key, zh, en in FLOOR_DEBUFF_CATALOG}
        debuffs = " → ".join(names.get(key, key) for key in self._floor_debuffs[:3])
        if len(self._floor_debuffs) > 3:
            debuffs += tr(" · 另有 {0} 项", " · {0} more").format(len(self._floor_debuffs) - 3)
        self._summaries["debuff"].setText(debuffs or tr("未设置规避项", "No avoidance rules"))
        stars = [
            tr(zh, en) + (" " + "+" * self._star_levels[key] if self._star_levels[key] else "")
            for key, zh, en in STAR_CARDS if key in self._star_enabled
        ]
        self._summaries["stars"].setText(" · ".join(stars) or tr("未选择强化", "No enhancements selected"))
        rewards = (("victory", tr("胜利", "Win")), ("defeat", tr("失败", "Loss")), ("unknown", tr("未识别胜负", "Unknown")))
        self._summaries["rewards"].setText(" · ".join(
            label + ": " + (tr("领取", "Claim") if self._settlement_rules[key] == "claim" else tr("不领取", "Do not claim"))
            for key, label in rewards
        ))
        shop = " · ".join(
            tr(zh, en) + ": " + (tr("开", "On") if self._shop_switch_checks[key].isChecked() else tr("关", "Off"))
            for key, zh, en, *_ in SHOP_SWITCHES
        )
        maintain = {value: tr(zh, en) for value, zh, en in SHOP_MAINTAIN_TIMINGS}.get(
            self._shop_maintain_timing, tr("融合后", "After fusion")
        )
        shop += tr(" · 饰品自维护", " · Gift self-maintenance") + ": " + maintain
        self._summaries["shop"].setText(shop + tr(" · 刷新阈值 {0} Cost", " · Refresh cutoff {0} Cost").format(self._shop_cost_value()))
        for key, catalog, entries, label in (
            ("gifts", self._shop_gifts, self._shop_gifts._gifts, tr("共 {0} 个饰品", "{0} gifts")),
            ("themes", self._theme_packs, self._theme_packs._packs, tr("共 {0} 个主题包", "{0} theme packs")),
        ):
            summary = (
                label.format(len(entries)) + tr(
                    " · 运行时自动补充新条目", " · New entries found during runs are added automatically"
                )
                if catalog._snapshot is not None else catalog._issue or tr("正在读取素材…", "Loading assets…")
            )
            self._summaries[key].setText(summary)

    def _save_changes(self, *keys):
        """只自动保存已完成的改动，不覆盖其他配置。"""
        candidate = self.submit()
        self._pending.update((key, candidate[key]) for key in keys)
        self._refresh_overview()
        self._retry_save()

    def _retry_save(self):
        """保存错误时保留页面内的编辑供重试。"""
        if self._pending:
            try:
                self._context.save({**self._context.load(), **self._pending})
            except (OSError, ValueError, RuntimeError):
                pass
            else:
                self._pending.clear()
        if self._pending_order is not None:
            try:
                self._save_order(self._pending_order)
            except (OSError, ValueError, RuntimeError):
                pass
            else:
                self._pending_order = None
        self._save_error.setVisible(bool(self._pending) or self._pending_order is not None)

    def _open_path_dialog(self):
        dialog = PathWeightsDialog(self._context, self._path_weights, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._path_weights = dialog.selected_weights()
            self._save_changes(PATH_WEIGHTS_KEY)

    def _open_rewards_dialog(self):
        tr = self._context.translate
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("结算设置", "Rewards"))
        dialog.setMinimumWidth(380)
        layout = QVBoxLayout(dialog)
        choices = {}
        for key, zh, en, _ in SETTLEMENT_CONDITIONS:
            combo = ComboBox()
            for _, label_zh, label_en in REWARD_MODES:
                combo.addItem(tr(label_zh, label_en))
            combo.setCurrentIndex(_choice_index(self._settlement_rules[key]))
            choices[key] = combo
            layout.addWidget(self._setting_card(tr(zh, en), combo))
        actions = QHBoxLayout()
        actions.addStretch(1)
        cancel = PushButton(tr("取消", "Cancel"))
        cancel.clicked.connect(dialog.reject)
        accept = PrimaryPushButton(tr("确定", "OK"))
        accept.clicked.connect(dialog.accept)
        actions.addWidget(cancel)
        actions.addWidget(accept)
        layout.addLayout(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._settlement_rules = {key: REWARD_MODES[box.currentIndex()][0] for key, box in choices.items()}
            self._save_changes(SETTLEMENT_RULES_KEY)

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_order()
        self._refresh_team_section()
        self._select_tab("overview")
        self._shop_gifts._request_catalog()
        self._theme_packs._request_catalog()
        self._order_timer.start()

    def hideEvent(self, event):
        self._order_timer.stop()
        super().hideEvent(event)

    # ---------- 队伍顺序：唯一一份配置 team_order ----------
    def _read_saved_order(self) -> list[int]:
        """读取页面资源 team_order 里的队伍顺序；资源缺失或内容非法时返回空列表。"""
        try:
            value = self._context.read_resource_json(ORDER_RESOURCE)
        except (OSError, ValueError):
            return []
        raw = value.get(ORDER_TEAMS_KEY) if isinstance(value, dict) else None
        teams: list[int] = []
        if isinstance(raw, list):
            for item in raw:
                team = _team_number(item)
                if team and team not in teams:
                    teams.append(team)
        return teams[:MAX_TEAMS]

    def _refresh_order(self) -> None:
        """页面可见时跟随 team_order 刷新显示：工作流轮换写回新顺序后，这里同步成同一份。"""
        teams = self._read_saved_order()
        if self._pending_order is not None or teams == self._teams:
            return
        self._teams = teams
        self._refresh_team_section()

    def _save_order(self, teams: list[int]) -> None:
        """按共享资源的当前版本保存轮换，不由 submit 写回。"""
        previous = self._context.read_resource_json(ORDER_RESOURCE)
        if isinstance(previous, dict) and previous.get(ORDER_TEAMS_KEY) == teams:
            return
        self._context.commit_resource_json(ORDER_RESOURCE, previous, {ORDER_TEAMS_KEY: list(teams)})

    def _build_star_tab(self):
        """按游戏顺序展示十张卡：两行、每行 5 张，卡内左侧图标与名字、右侧堆叠四个按钮。"""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)

        head = QHBoxLayout()
        head.setSpacing(10)
        self._star_count = BodyLabel()
        head.addWidget(self._star_count, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        clear = PushButton(self._context.translate("清空选择", "Clear selection"))
        clear.clicked.connect(self._clear_stars)
        head.addWidget(clear, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        layout.addLayout(head)

        note = CaptionLabel(self._context.translate(
            "✓ 仅选用；+／++ 设档并选用，再点同档只撤销档位；× 不选。",
            "✓ selects only. + / ++ select and set the tier; press the same tier again to clear it. × deselects.",
        ))
        note.setWordWrap(True)
        layout.addWidget(note)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        # 五列等宽，保证两行五张排列整齐
        for column in range(STAR_COLUMNS):
            grid.setColumnStretch(column, 1)
        for index, (key, zh, en) in enumerate(STAR_CARDS):
            card = CardWidget()
            card_row = QHBoxLayout(card)
            card_row.setContentsMargins(8, 8, 8, 8)
            card_row.setSpacing(6)

            # 左侧：图片在上、名字在下
            info = QVBoxLayout()
            info.setSpacing(4)
            icon = QLabel()
            pixmap = QPixmap(str(self._context.resource_path(f"assets/stars/{index + 1}.png")))
            if not pixmap.isNull():
                icon.setPixmap(pixmap.scaled(48, 48, Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation))
            icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            info.addWidget(icon)
            title = BodyLabel(self._context.translate(zh, en))
            title.setWordWrap(True)
            title.setAlignment(Qt.AlignmentFlag.AlignCenter)
            info.addWidget(title)
            info.addStretch(1)
            card_row.addLayout(info, 1)

            # 右侧：x / 对勾 / + / ++ 上下堆叠
            buttons_column = QVBoxLayout()
            buttons_column.setSpacing(3)
            buttons = {}
            for name, caption, accessible in (
                ("x", "x", self._context.translate("不选", "Off")),
                ("check", "✓", self._context.translate("启用", "Enabled")),
                ("plus", "+", "+"),
                ("plus2", "++", "++"),
            ):
                button = PushButton(caption)
                button.setCheckable(True)
                button.setFixedWidth(40)
                style = (
                    "QPushButton:checked { background-color: --ThemeColorPrimary;"
                    " color: #101820; border-radius: 6px; font-weight: bold; }"
                )
                setCustomStyleSheet(button, style, style)
                button.setAccessibleName(self._context.translate(zh, en) + " " + accessible)
                button.clicked.connect(
                    lambda checked=False, k=key, n=name: self._star_button_clicked(k, n)
                )
                buttons_column.addWidget(button)
                buttons[name] = button
            self._star_buttons[key] = buttons
            card_row.addLayout(buttons_column, 0)
            # 每行 STAR_COLUMNS 张：第一行 1~5，第二行 6~10
            grid.addWidget(card, index // STAR_COLUMNS, index % STAR_COLUMNS)
        layout.addLayout(grid)
        layout.addStretch(1)
        scroll.setWidget(body)
        self._refresh_stars()
        return scroll

    def _build_shop_tab(self):
        """商店开关与刷新阈值在一次有效操作完成后保存。"""
        tr = self._context.translate
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(7)

        def add_switch(key, label, enabled):
            switch = SwitchButton()
            switch.setOnText(tr("开", "On"))
            switch.setOffText(tr("关", "Off"))
            switch.setChecked(enabled)
            switch.setAccessibleName(label)
            switch.checkedChanged.connect(lambda checked: self._save_changes(key))
            layout.addWidget(self._setting_card(label, switch))
            return switch

        def add_number(key, label, value, bounds, detail=None):
            box = SpinBox()
            box.setRange(*bounds)
            box.setValue(value)
            box.setKeyboardTracking(False)
            box.setAccessibleName(label)
            box.setMinimumWidth(125)
            box.valueChanged.connect(lambda value: self._save_changes(key))
            layout.addWidget(self._setting_card(label, box, detail))
            return box

        self._shop_switch_checks = {
            key: add_switch(key, tr(zh, en), self._shop_switches[key]) for key, zh, en, *_ in SHOP_SWITCHES
        }
        maintain_note = CaptionLabel(tr(
            "同一楼层只自维护一次：融合前＝购买结束后、融合开始前先补齐饰品；"
            "融合后＝融合结束后、离开商店前自维护；关闭＝不扫描也不收录新饰品，已收录的照常识别。",
            "Self-maintenance runs once per floor: before fusion it runs right after buying and "
            "before Fusion starts; after fusion it runs before the shop is left. "
            "Off: new gifts are neither scanned nor recorded; recorded gifts are still recognized.",
        ))
        maintain_note.setWordWrap(True)
        self._shop_maintain_combo = ComboBox()
        for value, item_zh, item_en in SHOP_MAINTAIN_TIMINGS:
            self._shop_maintain_combo.addItem(tr(item_zh, item_en), userData=value)
        self._shop_maintain_combo.setCurrentIndex(max(
            0, self._shop_maintain_combo.findData(self._shop_maintain_timing)
        ))
        self._shop_maintain_combo.setAccessibleName(tr("饰品自维护", "Gift self-maintenance"))
        self._shop_maintain_combo.currentIndexChanged.connect(self._set_shop_maintain_timing)
        layout.addWidget(self._setting_card(
            tr("饰品自维护", "Gift self-maintenance"), self._shop_maintain_combo, maintain_note
        ))
        self._shop_unrecorded_check = add_switch(
            SHOP_UNRECORDED_KEY, tr("优先购买未记录饰品", "Buy unrecorded gifts first"), self._shop_unrecorded
        )
        self._shop_cost_edit = add_number(
            SHOP_COST_KEY, tr("停止刷新的 Cost 阈值", "Stop refreshing at this Cost"),
            self._shop_cost, (MIN_SHOP_COST, MAX_SHOP_COST),
        )
        note = CaptionLabel(tr(
            "未买下的技能替换栏位与饰品栏位合计不高于该值时不再刷新；填 0 停用这条规则。",
            "Stop refreshing when the remaining skill and gift slots together are at most this many. "
            "Use 0 to disable the rule."
        ))
        note.setWordWrap(True)
        self._shop_stop_gift_slots_spin = add_number(
            SHOP_STOP_GIFT_SLOTS_KEY,
            tr("停止刷新的剩余技能或饰品栏位", "Stop refreshing with this many skill or gift slots left"),
            self._shop_stop_gift_slots, (MIN_SHOP_STOP_GIFT_SLOTS, MAX_SHOP_STOP_GIFT_SLOTS), note,
        )
        layout.addStretch(1)
        scroll.setWidget(tab)
        return scroll

    def _star_button_clicked(self, key, name):
        """x 与对勾互斥；+ / ++ 自动勾上对勾，再次点击已生效的档位只取消档位本身。

        x 幂等（重复点击保持不选），对勾只负责勾上、重复点击不会取消；取消已选中的 + / ++
        不会改动对勾与 x，整体取消统一走 x。
        """
        if name == "x":
            # 不选：清掉档位与对勾，重复点击保持同一状态
            self._star_levels[key] = 0
            self._star_enabled.discard(key)
        elif name == "check":
            # 启用：只勾上，不因为重复点击取消
            self._star_enabled.add(key)
        else:
            target = 1 if name == "plus" else 2
            if self._star_levels[key] == target and key in self._star_enabled:
                # 重复点击同一个已生效的档位：只把档位退回 0，对勾与 x 保持原状
                self._star_levels[key] = 0
            else:
                self._star_levels[key] = target
                self._star_enabled.add(key)
        self._refresh_stars()
        self._save_changes(STAR_LEVELS_KEY, STAR_ENABLED_KEY)

    def _clear_stars(self):
        """清空选择：取消所有对勾，并全部回到 x。"""
        self._star_levels = _restore_star_levels(None)
        self._star_enabled = set()
        self._refresh_stars()
        self._save_changes(STAR_LEVELS_KEY, STAR_ENABLED_KEY)

    def _refresh_stars(self):
        """按启用状态与档位同步按钮勾选，并按对勾数量统计已配置项。"""
        for key, buttons in self._star_buttons.items():
            enabled = key in self._star_enabled
            level = self._star_levels[key]
            buttons["x"].setChecked(not enabled and level == 0)
            buttons["check"].setChecked(enabled)
            buttons["plus"].setChecked(level == 1)
            buttons["plus2"].setChecked(level == 2)
        count = sum(1 for key, _, _ in STAR_CARDS if key in self._star_enabled)
        self._star_count.setText(
            self._context.translate(f"已配置 {count} / 10 项", f"{count} / 10 configured")
        )

    # ---------- 主页队伍卡片 ----------
    def _build_team_card(self):
        """显示共享轮换顺序，并提供逐队编辑入口。"""
        tr = self._context.translate
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)
        select = PushButton(tr("选择队伍…", "Select teams…"))
        select.clicked.connect(self._open_picker)
        note = CaptionLabel(tr("从第一支开始，按顺序轮换。", "Rotate in order, starting with the first team."))
        layout.addWidget(self._setting_card(tr("接下来的队伍顺序", "Upcoming team order"), select, note))
        self._team_rows = QVBoxLayout()
        layout.addLayout(self._team_rows)
        layout.addStretch(1)
        scroll.setWidget(body)
        return scroll

    def _open_team_editor(self, team):
        window = self.window()
        page = window.findChild(QWidget, "sinners.team_presets")
        switch = getattr(window, "switchTo", None)
        focus = getattr(page, "focus_team", None)
        if not callable(switch) or not callable(focus):
            return
        switch(page)
        tabs = getattr(page, "_tabs", None)
        if isinstance(tabs, QTabWidget):
            tabs.setCurrentIndex(0)
        focus(team - 1)

    def _open_debuff_dialog(self):
        """打开 debuff 规避顺序弹窗；只有点「确定」才采用新顺序，取消或关闭保持原配置。"""
        dialog = FloorDebuffDialog(self._context, self._floor_debuffs, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._floor_debuffs = dialog.selected_debuffs()
            self._save_changes(FLOOR_DEBUFFS_KEY)

    def _refresh_team_section(self):
        """根据轮换资源刷新逐队入口和总览。"""
        tr = self._context.translate
        while self._team_rows.count():
            row = self._team_rows.takeAt(0).widget()
            row.hide()
            row.deleteLater()
        window = self.window()
        page = window.findChild(QWidget, "sinners.team_presets")
        available = callable(getattr(window, "switchTo", None)) and callable(getattr(page, "focus_team", None))
        for position, team in enumerate(self._teams or [1], 1):
            edit = PushButton(tr("编辑队伍 {0} ↗", "Edit Team {0} ↗").format(team))
            edit.setEnabled(available)
            edit.clicked.connect(lambda checked=False, number=team: self._open_team_editor(number))
            detail = None
            if position == 1:
                detail = CaptionLabel(tr("下一支", "Next") if self._teams else tr("未选择队伍，默认使用", "Fallback when no teams are selected"))
            self._team_rows.addWidget(self._setting_card(f"{position}. {_team_name(self._context, team)}", edit, detail))
        self._refresh_overview()

    def _open_picker(self):
        """只有点「确定」才保存轮换顺序。"""
        dialog = TeamPickerDialog(self._context, self._teams, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._teams = dialog.selected_teams()
            self._pending_order = list(self._teams)
            self._refresh_team_section()
            self._retry_save()

    def _shop_cost_value(self) -> int:
        return self._shop_cost_edit.value()

    def submit(self) -> dict:
        """提交镜牢原有设置和供 Workflow 读取的饰品、主题包配置与 debuff 规避顺序。

        队伍顺序不在这里写回：team_order 是工作流每场轮换后写回的唯一一份配置，
        页面只在用户点「选择队伍…」并确定时写回（见 _open_picker）。
        以前这里无条件 _save_order(self._teams)，页面实例若在运行前打开过、
        之后隐藏（定时器停止，内存顺序停留在旧值），Run 结束提交设置时就会用旧顺序
        覆盖工作流刚写入的轮换结果（Run 563 写回 [1..6]，Run 564 又读到 [6..5]）。
        页面显示仍由 _refresh_order 在可见时跟随资源刷新。
        """
        return {
            **self._context.load(),
            SETTLEMENT_RULES_KEY: dict(self._settlement_rules),
            DIFFICULTY_KEY: self._difficulty,
            SHOP_COST_KEY: self._shop_cost_value(),
            SHOP_STOP_GIFT_SLOTS_KEY: int(self._shop_stop_gift_slots_spin.value()),
            SHOP_UNRECORDED_KEY: self._shop_unrecorded_check.isChecked(),
            SHOP_SKILL_REPLACE_KEY: self._shop_switch_checks[SHOP_SKILL_REPLACE_KEY].isChecked(),
            SHOP_BUY_GIFTS_KEY: self._shop_switch_checks[SHOP_BUY_GIFTS_KEY].isChecked(),
            SHOP_MAINTAIN_TIMING_KEY: self._shop_maintain_timing,
            SHOP_FUSE_MAINTAIN_KEY: self._shop_maintain_timing == SHOP_MAINTAIN_BEFORE_FUSE,
            SHOP_FUSE_GIFTS_KEY: self._shop_switch_checks[SHOP_FUSE_GIFTS_KEY].isChecked(),
            SHOP_GIFTS_KEY: self._shop_gifts.submit(),
            THEME_PACKS_KEY: self._theme_packs.submit(),
            THEME_PACK_UNEXPLORED_KEY: bool(self._theme_pack_unexplored),
            FLOOR_DEBUFFS_KEY: list(self._floor_debuffs),
            PATH_WEIGHTS_KEY: {
                "weights": dict(self._path_weights["weights"]),
                "interleave_cost": self._path_weights["interleave_cost"],
            },
            STAR_LEVELS_KEY: dict(self._star_levels),
            STAR_ENABLED_KEY: [key for key, _, _ in STAR_CARDS if key in self._star_enabled],
        }


def create_page(context):
    """返回 Mirror Dungeons 设置页实例。"""
    # 只在真实页面发现时执行；页面预览、分享包检查和临时运行设置不写盘。
    if (isinstance(context.store, UserSettings) and context.store.page_resources.root is not None
            and not context.requires_reload):
        config = (context.load() or {}).get(SHOP_GIFTS_KEY, {})
        _check_gift_config(config)
    widget = MirrorPage(context)
    if isinstance(context.store, UserSettings) and not context.requires_reload:
        widget._shop_gifts._request_catalog()
    return widget
