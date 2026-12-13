"""主界面体力读数：OCR 左下角体力条区域，解析「当前/上限」并计算溢出比例，只识别不点击。"""
import re

from lalc import RunContext, step

# 主界面左下角体力读数区域（1280x720 实测 "21/159" 位于 x362~417、y659~685，"159/159" 位于 x359~421）。
# 只框住「当前/上限」这一行：同一 HUD 上方的 226 计数（x356~392、y627~654）与脑啡肽模块数
# 977（x442~477、y627~654）被一起框进来时，整段 OCR 会拼成 "22697721/159"，
# Run 490 因此把体力解析成 7721/159（4856%）误判成溢出，反复重做体力转换直到分支上限。
STAMINA_REGION = {"x": 340, "y": 656, "width": 100, "height": 46}
# 体力右侧的脑啡肽模块数量（1280x720 实测 "977" 位于 x442~477、y627~654）
MODULE_REGION = {"x": 430, "y": 620, "width": 70, "height": 45}
# 模块上限：达到 999 后没有兑换余量，不再执行体力转换
MODULE_CAP = 999
# 当前体力占上限的比例超过该值就认为体力将要溢出，需要先做体力转换
OVERFLOW_THRESHOLD = 0.7
# OCR 可能把读数识别成 "159/159" 或拆成多段，先去空白再按分隔符解析
STAMINA_PATTERN = re.compile(r"(\d{1,4})[/\\|](\d{1,4})")
# 模块数量是单独的数字（可能带图标噪声），取区域内第一段 1~4 位数字
MODULE_PATTERN = re.compile(r"\d{1,4}")


def _region_items(items: list[dict], region: dict[str, int]) -> list[str]:
    """从全屏 OCR 筛选指定区域的文字。"""
    return [
        re.sub(r"\s+", "", str(item["text"])).lower()
        for item in items if item.get("text") and (point := item.get("centerxy"))
        and region["x"] <= point[0] < region["x"] + region["width"]
        and region["y"] <= point[1] < region["y"] + region["height"]
    ]


def _module_count(text: str) -> int | None:
    """从模块区域文字里取模块数量；读不到数字时返回 None。"""
    match = MODULE_PATTERN.search(text)
    return int(match.group(0)) if match else None


def _read_stamina(texts: list[str]) -> tuple[int, int] | None:
    """
    从体力区域文字里解析（当前, 上限）；解析不出可采信读数时返回 None。
    先按单条 OCR 文本整条匹配，避免相邻数字被拼进同一段；单条都不成立时才拼接兜底。
    采信条件见 _accept：体力读数可以大于上限，只拒绝位数超过上限的拼接噪声。
    """

    def _accept(current_text: str, maximum_text: str) -> tuple[int, int] | None:
        """
        读数可采信时返回（当前, 上限）：上限必须为正，且当前读数的位数不能比上限更多。
        实测体力可以超过上限（Run 1029 连续多帧 210/159，模块 389 未满，仍是主界面 HUD），
        所以不能再用「当前不大于上限」作为采信条件：那样最该转换的溢出画面反而被判成读数不可信，
        体力转换整段被跳过（第 4 轮 main 页「读数不可采信」跳过）。
        只拒绝位数超过上限的读数：那是把相邻计数一起拼进来的结果
        （Run 490 的 7721/159 就是模块数 977 与 226 计数被拼进来的）。
        """
        current, maximum = int(current_text), int(maximum_text)
        if maximum <= 0:
            return None
        if current > maximum and len(current_text) > len(maximum_text):
            return None
        return current, maximum

    for text in texts:
        match = STAMINA_PATTERN.fullmatch(text)
        if match:
            read = _accept(match.group(1), match.group(2))
            if read:
                return read
    joined = "".join(texts)
    for current_text, maximum_text in reversed(STAMINA_PATTERN.findall(joined)):
        read = _accept(current_text, maximum_text)
        if read:
            return read
    return None


def _read(
    ctx: RunContext,
    ocr_texts: list[str] | None,
    ocr_centers: list[list[int]] | None,
) -> dict[str, str | int | float | bool]:
    """
    读取体力条与脑啡肽模块数量（只读，不点击），返回 observation 字典。
    execute 与 condition 共用这一份区域与解析，避免两套判据逐渐不一致；
    调用方传入本帧 OCR 结果时不额外截图。
    """
    if ocr_texts is None or ocr_centers is None:
        ctx.action("observe.capture_screen")
        items = (ctx.action("observe.ocr") or {}).get("items") or []
    else:
        items = [
            {"text": text, "centerxy": point}
            for text, point in zip(ocr_texts, ocr_centers, strict=True) if len(point) == 2
        ]
    texts = _region_items(items, STAMINA_REGION)
    text = "".join(texts)
    module_text = "".join(_region_items(items, MODULE_REGION))
    modules = _module_count(module_text)
    module_full = modules is not None and modules >= MODULE_CAP

    read = _read_stamina(texts)
    if read is None:
        return {
            "readable": False,
            "text": text,
            "current": 0,
            "max": 0,
            "ratio": 0.0,
            "overflow": False,
            "modules": modules if modules is not None else -1,
            "module_full": module_full,
        }

    current, maximum = read
    ratio = current / maximum
    overflow = ratio > OVERFLOW_THRESHOLD
    return {
        "readable": True,
        "text": text,
        "current": current,
        "max": maximum,
        "ratio": ratio,
        "overflow": overflow,
        "modules": modules if modules is not None else -1,
        "module_full": module_full,
    }


def condition(
    ctx: RunContext, *, ocr_texts: list[str] | None = None, ocr_centers: list[list[int]] | None = None,
) -> bool:
    """
    需要体力转换时成立：读数可采信、当前体力占比超过溢出阈值、且脑啡肽模块未满。
    只读观察，不点击也不等待；调用方传入本帧 OCR 结果时复用该帧，不额外截图。
    不成立时按 debug 记录读数与具体原因：上层只记「未超阈值／模块已满／读数不可采信」，
    没有这条日志就分不清是哪个判据挡住了转换（Run 1029 就是读数被拒却看不出原因）。
    """
    read = _read(ctx, ocr_texts, ocr_centers)
    modules = int(read["modules"])
    if not read["readable"]:
        reason = f"体力区域没有可采信的读数（区域文字：{read['text'] or '空'}）"
    elif read["module_full"]:
        reason = f"脑啡肽模块 {modules} 已达上限 {MODULE_CAP}，没有兑换余量"
    elif not read["overflow"]:
        reason = (
            f"体力 {read['current']}/{read['max']} 占比 {float(read['ratio']):.1%} "
            f"未超过 {OVERFLOW_THRESHOLD:.0%} 阈值"
        )
    else:
        return True
    ctx.log(f"不满足体力转换条件：{reason}", level="debug")
    return False


@step
def execute(
    ctx: RunContext, *, ocr_texts: list[str] | None = None, ocr_centers: list[list[int]] | None = None,
) -> dict[str, str | int | float | bool]:
    """
    读取主界面体力条与脑啡肽模块数量，返回 current／max／ratio／overflow／modules／module_full。

    模块数量达到 MODULE_CAP 时 module_full=True，上层据此跳过体力转换（没有兑换余量）。
    读不到「当前/上限」时只记 warning 并返回 readable=False，不把识别失败当成业务失败；
    本步不点击、不等待。
    """
    result = _read(ctx, ocr_texts, ocr_centers)
    modules = int(result["modules"])
    if not result["readable"]:
        ctx.log(
            f"体力区域未读到可采信的「当前/上限」读数，区域文字：{result['text']}；模块读数 {modules}",
            level="warning",
            screenshot=True,
        )
        return result
    ctx.log(
        f"体力读数 {result['current']}/{result['max']}，比例 {float(result['ratio']):.1%}，"
        f"{'超过' if result['overflow'] else '未超过'} {OVERFLOW_THRESHOLD:.0%} 阈值；"
        f"脑啡肽模块 {modules if modules >= 0 else '未读到'}"
        f"（上限 {MODULE_CAP}，{'已满' if result['module_full'] else '未满'}）"
    )
    return result
