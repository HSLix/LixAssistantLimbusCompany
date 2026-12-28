"""镜牢主题包自维护：对一个还没收录的主题包点一次详情，把封面裁成 mirror/theme_pack/<名字> 模板。

一次调用只处理一张卡片：封面由上层在点开任何弹窗之前、基于同一帧统一预剪切好，
本步只负责「逐个看名字、用给定的 crop_id 存素材」（与商店饰品自维护同一套做法）：
1) 先重新截图，用上层给出的详情图标中心在附近复验 mirror/theme_pack_detail（28~29 像素的放大镜），
   图标不在就零输入返回 missing_detail，并丢弃上层预剪切的裁剪，避免占用暂存额度；
2) 点一次详情图标，等固定时间让弹窗与标题淡入；
3) 整屏 OCR 一次，只留中心落在标题带（y 120~180、x 240~840）的单词／短语与数字——
   标题按区域定位就够：页头 SELECT FLOOR n THEME PACK 中心 y≈118、右侧 Effective Affinities
   中心 x≈891、难度标签在右上角，都在这条带之外（868 日志 590／591／593 帧实测），
   所以不另做固定文案黑名单；
   剩下的条目按「同一行从左到右、行与行从上到下」用空格拼成主题包名
   （Line + 3 → Line 3，再按 _leaf 折成 line_3）；
   数字不能当噪声跳过：Line 3 的 3 没有 Unicode 字母，按字母数先过滤会让标题只剩 Line；
   中文界面标题是汉字，ASCII 规范化后会变成空串，所以「像不像标题」要按 Unicode 字母统计；
   第一次没读到（标题还在淡入）时固定等待后再读一次，仍读不到就不写素材库；
4) 名字转成素材目录名（小写、非字母数字转下划线，中文等本地化标题原样保留，
   数字开头的标题也直接使用，不补任何前缀；
   只有名字为空、超过 200 字节或撞上 Windows 保留名时才退回哈希目录名），用上层给的 crop_id
   把预剪切的封面存成 mirror/theme_pack/<名字>，最后按 Esc 关掉弹窗。
新收录的主题包由上层按「默认选择」等级的偏好处理；本步只负责收录素材，不改页面配置。
"""
import hashlib
from pathlib import PureWindowsPath
import re
import unicodedata

from lalc import RunContext, step

DETAIL_ASSET = "mirror/theme_pack_detail"
# 详情图标复验窗口：上层给的是本轮观察到的图标中心，这里在附近按默认阈值再匹配一次
DETAIL_SEARCH_PAD = 40
# 收录目录：主题包模板都放在 mirror/theme_pack/<名字>
PACK_ROOT = "mirror/theme_pack"
# 弹窗标题带（1280x720 基准）：整屏 OCR 之后只保留中心落在这条带里的单词／短语与数字，
# 即 y 120~180、x 240~840。页头 SELECT FLOOR n THEME PACK（中心 y≈118）、
# 右侧 Effective Affinities（中心 x≈891）与右上角难度标签都在带外，靠区域就能排除，
# 不再维护固定文案黑名单（868 日志：黑名单把 Abnormal Seismic Zone 误杀成了 title_unknown）。
TITLE_X_MIN = 240
TITLE_X_MAX = 840
TITLE_Y_MIN = 120
TITLE_Y_MAX = 180
TITLE_MIN_SCORE = 0.5
# 同一标题行的 OCR 条目中心 y 会差几个像素：分行时取这个容差，行内再按 x 从左到右排序，
# 避免「Line」和「3」因中心 y 差 1 像素被拆成两行或被倒序拼成「3 Line」
TITLE_ROW_TOLERANCE = 12
# 拼出来的名字至少要有这么多个字母（汉字也算一个），避免把残留噪声当成名字。
# 下限取 2：中文短标题只有两个汉字也会出现（Run 842 的「3号线」＝ Line 3，_letters 只有 2），
# 按 3 判会把这种真实标题整条丢掉；单个残余字符仍被这条下限挡住
TITLE_MIN_LETTERS = 2
# 点开详情后的固定等待：弹窗与标题有淡入动画
POPUP_SETTLE_SECONDS = 1.5
# 第一次没读到标题时的第二次等待
TITLE_RETRY_SECONDS = 0.8
# 按 Esc 关掉弹窗后的固定等待
CLOSE_SETTLE_SECONDS = 0.8


def _letters(text: str) -> int:
    """统计文字里的字母／汉字个数；标题是否算有效文字按 Unicode 字母判定。"""
    return sum(1 for char in text if unicodedata.category(char).startswith("L"))


def _alnum(text: str) -> int:
    """统计字母、汉字与数字的个数：标题里的数字也是标题（Line 3），只有整条没内容时才跳过。"""
    return sum(1 for char in text if char.isalnum())


def _leaf(name: str) -> tuple[str, bool]:
    """
    把主题包名转成素材目录名，返回 (目录名, 是否退回哈希)。
    素材库逻辑名支持 Unicode，数字开头也可以直接用（mirror/theme_pack/4号线_-_第3区段
    就是这样存的），所以中文标题直接保留汉字，只把空白、标点等非字母数字折成下划线；
    只有名字被折成空串、超过 200 字节或撞上 Windows 保留名时才退回哈希目录名。
    """
    text = unicodedata.normalize("NFKC", name).strip()
    slug = re.sub(
        r"_+",
        "_",
        "".join(char if char.isalnum() or char in "_-" else "_" for char in text.lower()),
    ).strip("_-")
    # 素材逻辑名支持数字开头的 Unicode 段（mirror/theme_pack/4号线_-_第3区段 可直接寻址），
    # 标题原样作为目录名，不补 pack_ 或下划线前缀，也不再为数字开头退回哈希
    folded = slug
    if not folded or len(folded.encode("utf-8")) > 200 or PureWindowsPath(folded).is_reserved():
        # 哈希必须用原文（只去掉空白）：素材目录名要靠名字区分，
        # 归一化后的名字可能把不同标题折成同一串，不能用来做目录键
        key = re.sub(r"\s+", "", text.lower())
        return f"pack_{hashlib.sha256(key.encode()).hexdigest()[:20]}", True
    return folded, False


def _detail_hit(ctx: RunContext, cx: int, cy: int):
    """在 (cx, cy) 附近的窗口里按默认阈值复验详情图标，返回离该中心最近的一处命中。"""
    region = {
        "x": max(0, cx - DETAIL_SEARCH_PAD),
        "y": max(0, cy - DETAIL_SEARCH_PAD),
        "width": DETAIL_SEARCH_PAD * 2,
        "height": DETAIL_SEARCH_PAD * 2,
    }
    hits = ctx.action("observe.match_asset", asset=DETAIL_ASSET, region=region) or []
    if not hits:
        return None

    def distance(hit: dict) -> int:
        center = hit.get("centerxy") or (0, 0)
        return abs(int(center[0]) - cx) + abs(int(center[1]) - cy)

    return min(hits, key=distance)


def _row_order(
    picked: list[tuple[int, int, str, float]],
) -> list[tuple[int, int, str, float]]:
    """
    把标题带里的条目排成「同一行从左到右、行与行从上到下」：
    先按中心 y 分行（相差不超过 TITLE_ROW_TOLERANCE 算同一行），行内再按中心 x 排序。
    """
    rows: list[list[tuple[int, int, str, float]]] = []
    for entry in sorted(picked, key=lambda item: (item[0], item[1])):
        if rows and entry[0] - rows[-1][0][0] <= TITLE_ROW_TOLERANCE:
            rows[-1].append(entry)
        else:
            rows.append([entry])
    ordered: list[tuple[int, int, str, float]] = []
    for row in rows:
        ordered.extend(sorted(row, key=lambda item: item[1]))
    return ordered


def _title(ctx: RunContext) -> tuple[str, str]:
    """
    整屏 OCR 一次，只留中心落在标题带（y 120~180、x 240~840）的单词／短语与数字，
    再过滤低分条目（纯区域判定，不做固定文案黑名单），
    剩下的条目按「同一行从左到右、行与行从上到下」用空格拼成名字。
    返回 (名字, 明细)；明细里带每条文字、中心与分数，标题读不到时用它排查现场。
    """
    result = ctx.action("observe.ocr") or {}
    picked: list[tuple[int, int, str, float]] = []
    dropped: list[str] = []
    for item in result.get("items") or []:
        text = str(item.get("text", "")).strip()
        center = item.get("centerxy") or (0, 0)
        x, y = int(center[0]), int(center[1])
        if not (TITLE_X_MIN <= x <= TITLE_X_MAX and TITLE_Y_MIN <= y <= TITLE_Y_MAX):
            continue
        # 标题可以含数字（Line 3 的 3），只有整条完全没有字母／汉字／数字时才跳过
        if not _alnum(text):
            continue
        score = float(item.get("score") or 0.0)
        if score < TITLE_MIN_SCORE:
            dropped.append(f"{text}@({x},{y})低分 {round(score, 3)}")
            continue
        picked.append((y, x, text, score))
    ordered = _row_order(picked)
    name = " ".join(entry[2] for entry in ordered).strip()
    used = "; ".join(
        f"{text}@({x},{y})s={round(score, 3)}" for y, x, text, score in ordered
    )
    detail = f"采用 {used or '无'}；丢弃 {('；'.join(dropped)) or '无'}"
    letters = _letters(name)
    if letters < TITLE_MIN_LETTERS:
        # 明确区分「标题带里什么都没读到」和「读到了但字母数不够」，
        # 否则日志只写「采用 xxx」却返回空名字，排查时看不出是被下限挡掉的
        return "", f"候选 {name or '无'} 只有 {letters} 个字母（下限 {TITLE_MIN_LETTERS}）；{detail}"
    return name, detail


@step
def execute(
    ctx: RunContext,
    *,
    detail_cx: int = 0,
    detail_cy: int = 0,
    crop_id: str = "",
    index: int = 0,
) -> dict[str, str]:
    """
    收录一张卡片：复验详情图标 → 点一次详情 → 读弹窗标题 → 用上层预剪切的 crop_id 存素材 →
    按 Esc 关弹窗。封面裁剪由上层在点开弹窗之前基于同一帧统一预剪切，本步不再自己截图裁剪。
    detail_cx／detail_cy 是上层观察到的详情图标中心；crop_id 是上层暂存的 150x240 封面裁剪；
    index 只用于日志（本帧第几张卡片）。复验失败时零输入返回 missing_detail 并丢弃该裁剪。
    返回 status（collected／missing_detail／title_unknown）与名字、素材逻辑名。
    """
    if not isinstance(detail_cx, int) or not isinstance(detail_cy, int):
        raise ValueError("detail_cx、detail_cy 必须是整数坐标")
    if detail_cx <= 0 or detail_cy <= 0:
        raise ValueError("detail_cx、detail_cy 必须是详情图标中心的正整数坐标")
    if not isinstance(crop_id, str) or not crop_id:
        raise ValueError("crop_id 必须是上层预剪切得到的非空字符串")

    label = f"第{index}张卡片" if index else "卡片"
    ctx.action("observe.capture_screen")
    hit = _detail_hit(ctx, detail_cx, detail_cy)
    if hit is None:
        ctx.action("observe.discard_asset_crop", crop_id=crop_id)
        ctx.log(
            f"{label}：({detail_cx},{detail_cy}) 附近没复验到详情图标 {DETAIL_ASSET}，"
            "可能弹窗还开着或页面已变化，本次不收录并丢弃预剪切的封面",
            level="warning",
            screenshot=True,
        )
        return {"status": "missing_detail"}

    center = hit.get("centerxy") or (0, 0)
    hit_center = (int(center[0]), int(center[1]))
    ctx.log(
        f"{label}：详情图标命中 ({hit.get('x')},{hit.get('y')},"
        f"{hit.get('width')}x{hit.get('height')}) score={round(float(hit.get('score', 0.0)), 3)}，"
        f"点它读标题（封面用上层预剪切的 {crop_id}）"
    )

    ctx.action("control.click", centerxy=hit_center)
    ctx.action("observe.wait", seconds=POPUP_SETTLE_SECONDS)
    ctx.action("observe.capture_screen")
    name, detail = _title(ctx)
    if not name:
        ctx.action("observe.wait", seconds=TITLE_RETRY_SECONDS)
        ctx.action("observe.capture_screen")
        name, detail = _title(ctx)
    if not name:
        ctx.action("observe.discard_asset_crop", crop_id=crop_id)
        ctx.log(
            f"详情弹窗顶部没有读到主题包名（{detail}），本次不收录；按 Esc 关掉弹窗",
            level="warning",
            screenshot=True,
        )
        ctx.action("control.key_press", key="esc")
        ctx.action("observe.wait", seconds=CLOSE_SETTLE_SECONDS)
        return {"status": "title_unknown"}

    leaf, hashed = _leaf(name)
    asset = f"{PACK_ROOT}/{leaf}"
    saved = ctx.action("observe.save_asset_crop", crop_id=crop_id, asset=asset)
    ctx.log(
        f"主题包 {name} 已收录为素材 {asset}（sha256 {saved.get('sha256')}；标题来源：{detail}），"
        "按默认选择等级的偏好处理",
        level="info",
    )
    if hashed:
        ctx.log(
            f"标题 {name} 没法安全转成素材目录名（折成空串、超过 200 字节或撞上 Windows 保留名），"
            f"退回哈希目录名 {asset}：页面上没法按名字给这个素材配偏好，本次按默认选择处理",
            level="warning",
        )
    elif not name.isascii():
        ctx.log(
            f"标题 {name} 是本地化文字（当前界面语言不是英文），素材按标题原样存成 {asset}："
            "主题包偏好直接用这个素材逻辑名配置，下次匹配到这个素材就会生效；"
            "英文界面下的同名主题包是另一个素材名字，两者不自动对应",
            level="info",
        )
    ctx.action("control.key_press", key="esc")
    ctx.action("observe.wait", seconds=CLOSE_SETTLE_SECONDS)
    return {"status": "collected", "name": name, "asset": asset}
