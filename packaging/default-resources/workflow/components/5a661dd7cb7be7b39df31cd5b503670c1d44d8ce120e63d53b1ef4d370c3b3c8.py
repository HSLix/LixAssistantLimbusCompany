"""对已分派的正常加载执行有界复查等待，不输入游戏，也不返回完成标记。

等待期间就地处理盖在加载页上的 Could Not Load Notice 弹窗：识别到文案就立即点 Confirm，
再重新截图复查；Server Error（英文 server error / 中文 服务器发生错误）、网络连接不稳定弹窗
（英文 Unstable Network Connection.）与 Cannot operate the game（中文 游戏无法运行。即将关闭游戏。）
仍抛错交恢复规则，本步不点重试也不点确认。
"""
import time

from lalc import ExecutionFailure, RunContext, step, ocr_condition_args

# 单次调用的等待预算：预算内每秒新截一帧复查，提示消失或预算到期都正常返回
WAIT_BUDGET_SECONDS = 30.0
# 每次复查之间的等待秒数；截图与识别耗时也计入预算，剩余不足一次整秒等待时不再开始新的等待
POLL_SECONDS = 1.0
CONFIRM_LABEL = "confirm"
# Confirm 按钮在 1280x720 客户区中的回退坐标（与 recovery.popup_could_not_load_notice 一致）
CONFIRM_FALLBACK = (650, 500)
# 一次等待调用内最多处理几轮 Notice 弹窗；耗尽后交回上层重新截图分派，不在同一画面上反复点击
MAX_NOTICE_CLICKS = 3


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，避免 OCR 断行或断字影响文字匹配。"""
    return normalize_match_text(text)


DESIGN_WIDTH = 1280
DESIGN_HEIGHT = 720
# 拦截性网络错误弹窗的居中区域
SERVER_ERROR_BOX = (380, 270, 520, 150)
# 弹窗文案随游戏语言变化：英文 server error / 中文 服务器发生错误（实测中心落在 SERVER_ERROR_BOX 内）
SERVER_ERROR_KEYWORDS = ("servererror", "服务器发生错误")
# Could Not Load Notice 弹窗文案：Could not load notices. Please check your network connection.
# 它同样盖在加载页上（或紧接加载失败出现），不归为未知画面，交 step.wait_normal_transition 点 Confirm
NOTICE_KEYWORD = "couldnotload"
# 网络连接不稳定弹窗（Run 843 证据 843/3256：标题界面上「网络连接不稳定。」文字中心 (631,333)、
# 「请检查网络状态。」(632,358)、唯一按钮「确认」(657,498)）；英文界面同一弹窗是
# Unstable Network Connection. / Please check your network status.。
# 该弹窗既非正常加载也不是 Could Not Load Notice，按 Enter／点击「确认」都只会让当前会话反复弹窗，
# 因此与 Cannot operate the game 一样在检测阶段抛错，交 recovery.popup_unstable_network 重启游戏；
# 关键词是那条规则 POPUP_KEYWORDS 的子集（少一个更宽的 checkyournetwork，
# 避免与 Notice 的 please check your network connection 相撞），命中必然也能被该规则 detect 到。
UNSTABLE_NETWORK_KEYWORDS = (
    "网络连接不稳定",
    "请检查网络状态",
    "unstablenetwork",
    "networkconnectionisunstable",
    "checkyournetworkstatus",
)
# Cannot operate the game. Shutting down now. 弹窗：游戏随即自行关闭，按 Enter／点击都不恢复。
# Run 927 现场（1280x720 英文客户端，08:17:35 起）：「Cannot operate the game.」中心 (638,324)、
# 「Shutting down now.」(640,350)，同一帧仍是商店底图，所以按整屏关键词匹配、不依赖固定区域。
# 中文界面同一弹窗是「游戏无法运行。即将关闭游戏。」（与 recovery.popup_cannot_operate 的兑底一致）。
# 通用等待若不拦下它，弹窗文字会被商店步骤当成商品名继续买，恢复规则又因为没有失败而不介入，
# 只能一路空转到用户取消（Run 927 从 08:17:35 到 08:18:35）。
# 因此与 Server Error、网络连接不稳定一样在检测阶段抛错，交 recovery.popup_cannot_operate
# （先尝试网络优化，再重启客户端）处理；关键词是那条规则 POPUP_KEYWORDS 的归一化子集。
CANNOT_OPERATE_KEYWORDS = ("cannotoperate", "游戏无法运行", "即将关闭游戏")
# 正常加载的三处提示区域与关键词；区域与关键词保持不变，
# 只是把原来的四次局部 OCR 合并为一次全屏 OCR，再按区域筛选内容
LOADING_BOXES = (
    ((1000, 0, 250, 120), ("connecting",)),
    ((780, 120, 500, 480), ("combat", "tips")),
    ((900, 600, 380, 120), ("nowloading",)),
)
# 下载中画面的文案标识（按字符合并后的子串匹配：只保留字母、数字与汉字）。
# 现场（1280x720，中文客户端）：左下「DOWNLOADING UPDATE0% 0/1」中心 (180,616)、「0 B/S」(66,591)，
# 右下「NOW LOADING...」(1148,616)。它同时命中 NOW LOADING 加载框，若先按正常加载判定，
# 本步只会 30 秒一片静默等待，recovery.downloading 永远不介入（没有进度日志也没有 10 分钟封顶）；
# 因此先判下载中并抛错，把等待交给该恢复规则。
DOWNLOADING_KEYWORDS = ("downloadingupdate", "downloading", "正在下载", "下载中")
# 下载询问弹窗（当设备空间不足时…／推荐在 Wi-Fi 环境下进行下载）不属于下载中：
# 它的体积行带「下载」，但弹窗本身由 recovery.popup_download_notice 负责点 Confirm，
# 这里命中弹窗文案就不抛下载中，避免抢走弹窗规则的职责
DOWNLOAD_NOTICE_KEYWORDS = (
    "youwillbereturnedtothetitlescreen",
    "insufficientstoragespace",
    "directinternetconnection",
    "wifiisrecommended",
    "当设备空间不足时",
    "将会返回标题界面",
    "推荐在wifi环境下进行下载",
)


def _scaled(box: tuple[int, int, int, int], width: int, height: int) -> dict[str, int]:
    """把 1280×720 设计坐标换算成当前客户端分辨率下的观察区域。"""
    x, y, box_width, box_height = box
    return {
        "x": x * width // DESIGN_WIDTH,
        "y": y * height // DESIGN_HEIGHT,
        "width": max(1, box_width * width // DESIGN_WIDTH),
        "height": max(1, box_height * height // DESIGN_HEIGHT),
    }


def _center(item) -> tuple[float, float]:
    """取一条 OCR 结果的中心坐标：优先用 centerxy，缺省时用 box 推算。"""
    center = item.get("centerxy")
    if center:
        return float(center[0]), float(center[1])
    box = item.get("box") or {}
    return (
        float(box.get("x", 0)) + float(box.get("width", 0)) / 2,
        float(box.get("y", 0)) + float(box.get("height", 0)) / 2,
    )


def _text(items, region: dict[str, int]) -> str:
    """从一次全屏 OCR 结果里筛出中心落在该区域的条目，忽略空白及标点。"""
    left = region["x"]
    top = region["y"]
    right = left + region["width"]
    bottom = top + region["height"]
    texts = []
    for item in items:
        center_x, center_y = _center(item)
        if left <= center_x < right and top <= center_y < bottom:
            texts.append(str(item.get("text", "")))
    return "".join(char for char in "".join(texts).lower() if char.isalnum())


def _all_text(items) -> str:
    """整屏 OCR 结果的整体规范化文本，用于识别可能出现在任意位置的弹窗文案。"""
    return "".join(
        char for item in items for char in str(item.get("text", "")).lower() if char.isalnum()
    )


def _own_items(ctx: RunContext) -> list:
    """自己识别一次：observe.ocr 读当前内存帧，本步不换帧。"""
    return (ctx.action("observe.ocr") or {}).get("items") or []


def _items(ctx: RunContext, texts=None, centers=None) -> list:
    """
    取全屏 OCR 的文字项：上层给了（文字, 中心点）两组平行列表就复用，否则自己识别当前帧一次。
    只在两组长度一致时复用；不一致说明上层拼错了，记 warning 后自己识别，避免把错位坐标当结论。
    """
    if texts is None and centers is None:
        return _own_items(ctx)
    if not isinstance(texts, list) or not isinstance(centers, list) or len(texts) != len(centers):
        ctx.log(
            "传入的 OCR 文字与中心点不是等长列表，本步退回自己识别当前帧",
            level="warning",
        )
        return _own_items(ctx)
    ctx.log("复用上层提供的 OCR 文字与中心点，本步不再重复识别", level="debug")
    items = []
    for text, center in zip(texts, centers):
        if isinstance(center, list) and len(center) >= 2:
            items.append({"text": text, "centerxy": [center[0], center[1]]})
    return items


def condition(
    ctx: RunContext,
    *,
    width: int,
    height: int,
    ocr_texts: list[str] | None = None,
    ocr_centers: list[list[int]] | None = None,
) -> str | None:
    """
    一次全屏 OCR 覆盖原文四处局部识别，按区域与关键词先查错误弹窗，再查 Notice，最后查正常加载。
    弹窗文案（Server Error／网络连接不稳定／Cannot operate the game）直接抛错交恢复规则，本步不点击；
    Could Not Load Notice 也算通用等待分支：由 step.wait_normal_transition 识别到就立即点 Confirm 再复查，
    本步只负责把它从业务／未知分支里拉出来，不在检测阶段点击。

    约定：本 condition 是「过渡中」判据，按约定不并入任何 Subworkflow 的页面 condition。
    过渡帧是暂时不可判定，上层应先判过渡、再判页面（各子流程的 execute 已这样做），
    否则 CONNECTING／Now Loading 帧会把整页判成「不在本页」而误分派、重复输入。
    """
    items = _items(ctx, ocr_texts, ocr_centers)
    error_text = _text(items, _scaled(SERVER_ERROR_BOX, width, height))
    if any(keyword in error_text for keyword in SERVER_ERROR_KEYWORDS):
        raise ExecutionFailure("server_error_popup", "检测到 Server Error 弹窗")
    # 整屏文字查网络连接不稳定弹窗：它可能盖在加载页、标题界面或业务页上，位置不固定，
    # 所以不像 Server Error 那样只筛居中区域，而是用整屏 OCR 结果做子串匹配，
    # 命中就抛错交 recovery.popup_unstable_network，不在本步或上层按 Enter／确认空转
    screen_text = _all_text(items)
    unstable_hits = [keyword for keyword in UNSTABLE_NETWORK_KEYWORDS if keyword in screen_text]
    if unstable_hits:
        ctx.log(
            f"检测到网络连接不稳定弹窗（命中 {unstable_hits}），本步不输入，"
            f"抛错交恢复规则 recovery.popup_unstable_network 处理"
        )
        raise ExecutionFailure("unstable_network_popup", "检测到网络连接不稳定弹窗")
    # Cannot operate the game 出现后游戏会自行关闭，本步与上层都不该继续读这一帧的业务文字，
    # 命中就抛错交 recovery.popup_cannot_operate（网络优化 + 重启客户端），不在弹窗上按 Enter／确认空转
    cannot_hits = [keyword for keyword in CANNOT_OPERATE_KEYWORDS if keyword in screen_text]
    if cannot_hits:
        ctx.log(
            f"检测到 Cannot operate 弹窗（命中 {cannot_hits}），本步不输入，"
            f"抛错交恢复规则 recovery.popup_cannot_operate 处理"
        )
        raise ExecutionFailure("cannot_operate_popup", "检测到 Cannot operate 弹窗")
    if NOTICE_KEYWORD in screen_text:
        return "notice"
    # 下载中画面归 recovery.downloading：它同样带 NOW LOADING...，必须在正常加载判定之前拦下，
    # 否则本步会在下载页上反复静默等待，恢复规则永远不介入；下载询问弹窗的文案命中时不拦，
    # 留给 recovery.popup_download_notice 点 Confirm
    if any(keyword in screen_text for keyword in DOWNLOADING_KEYWORDS) and not any(
        keyword in screen_text for keyword in DOWNLOAD_NOTICE_KEYWORDS
    ):
        ctx.log(
            "检测到下载中画面，本步不当正常加载等待，抛错交恢复规则 recovery.downloading 处理",
            level="warning",
        )
        raise ExecutionFailure("downloading_state", "检测到下载中画面")
    for box, words in LOADING_BOXES:
        text = _text(items, _scaled(box, width, height))
        if all(word in text for word in words):
            return "loading"
    return None


def _confirm_center(items: list[dict]) -> tuple[int, int] | None:
    """找出文字正好是 Confirm 的按钮中心，识别不到时返回 None。"""
    for item in items:
        if _norm(item.get("text", "")) != CONFIRM_LABEL:
            continue
        center = item.get("centerxy")
        if center:
            return int(center[0]), int(center[1])
    return None


def _frame(ctx: RunContext) -> tuple[dict, list[dict]]:
    """新截一帧并整屏识别一次：加载标识、错误弹窗与 Notice 文案都从这一份条目里筛选。"""
    meta = ctx.action("observe.capture_screen")
    items = (ctx.action("observe.ocr") or {}).get("items") or []
    return meta, list(items)


def _click_confirm(ctx: RunContext, meta: dict, items: list[dict], attempt: int) -> None:
    """点掉 Notice 弹窗：优先点识别到的 Confirm，识别不到时按回退坐标点击。"""
    center = _confirm_center(items)
    if center:
        ctx.log(
            f"等待期间检测到 Could Not Load Notice 弹窗，点击识别到的 Confirm @ {center}（第{attempt}次）"
        )
        ctx.action("control.click", centerxy=center)
        return
    width, height = int(meta["width"]), int(meta["height"])
    point = (CONFIRM_FALLBACK[0] * width // 1280, CONFIRM_FALLBACK[1] * height // 720)
    ctx.log(
        f"等待期间检测到 Could Not Load Notice 弹窗，未识别到 Confirm 文本，点击回退坐标 {point}（第{attempt}次）",
        level="warning",
        screenshot=True,
    )
    ctx.action("control.click", x=point[0], y=point[1])


@step
def execute(ctx: RunContext) -> None:
    """
    预算内每秒新截图复查错误弹窗、Notice 与加载标识：
    - 命中正常加载或 Could Not Load Notice 分支时记一条 info「开始等待」，
      本次调用不再命中等待分支（或预算／次数耗尽）时记一条「结束等待」，只写文字不带截图；
    - 先复查当前帧，提示已消失就立即返回，不做无意义等待；
    - 识别到 Could Not Load Notice（Could not load notices. Please check your network connection.）
      就立即点 Confirm，等一秒后重新截图再检测，不把它当成加载完成或未知画面；
    - 仍在加载且剩余预算够一次整秒等待时 observe.wait 一秒后继续复查；
    - 提示消失、预算到期或剩余不足一次整秒等待都正常返回，不抛失败，
      由上层重新截图分派（等待是否结束不由本步的返回值证明）；
    - 等待期间识别到 Server Error、网络连接不稳定或 Cannot operate the game 弹窗立即抛错交恢复规则，不继续等待；
      同一次调用内 Notice 已处理 MAX_NOTICE_CLICKS 次仍未消失时记 error 交回上层。
    """
    started = time.monotonic()
    notice_clicks = 0
    frames = 0
    # 本次调用命中的等待分支；None 表示还没开始等待，用来保证开始／结束各只记一次日志
    wait_branch: str | None = None
    while True:
        meta, items = _frame(ctx)
        frames += 1
        width, height = int(meta["width"]), int(meta["height"])
        state = ctx.condition(
            "step.wait_normal_transition",
            width=width,
            height=height,
            **ocr_condition_args({"items": items}),
        )
        if state == "notice":
            notice_clicks += 1
            if notice_clicks > MAX_NOTICE_CLICKS:
                ctx.log(
                    f"结束等待：Could Not Load Notice 弹窗在本轮等待中已处理 {MAX_NOTICE_CLICKS} 次仍未消失，"
                    f"已等待 {time.monotonic() - started:.1f} 秒，交回上层重新截图分派",
                    level="error",
                    screenshot=True,
                )
                return
            if wait_branch is None:
                wait_branch = "notice"
                ctx.log(
                    f"命中 Could Not Load Notice 弹窗分支，开始等待：先点 Confirm 再复查，"
                    f"预算 {WAIT_BUDGET_SECONDS:.0f} 秒，每 {POLL_SECONDS:.0f} 秒复查一次",
                    level="info",
                )
            _click_confirm(ctx, meta, items, notice_clicks)
            # 点击后重新截图再检测：重试的加载或再次出现的弹窗都由下一轮判断
            ctx.action("observe.wait", seconds=POLL_SECONDS)
            continue
        if state != "loading":
            if wait_branch is None:
                ctx.log(
                    "当前帧既非正常加载也无 Could Not Load Notice 弹窗，本步不需要等待",
                    level="debug",
                )
                return
            ctx.log(
                f"结束等待：正常加载提示已消失，起始分支 {wait_branch}，"
                f"已等待 {time.monotonic() - started:.1f} 秒，共复查 {frames} 帧，交回上层重新截图分派",
                level="info",
            )
            return
        if wait_branch is None:
            wait_branch = "loading"
            ctx.log(
                f"命中正常加载分支，开始等待：预算 {WAIT_BUDGET_SECONDS:.0f} 秒，"
                f"每 {POLL_SECONDS:.0f} 秒重新截图复查",
                level="info",
            )
        elapsed = time.monotonic() - started
        remaining = WAIT_BUDGET_SECONDS - elapsed
        if remaining < POLL_SECONDS:
            ctx.log(
                f"结束等待：正常加载已等待约 {elapsed:.1f} 秒，达到 {WAIT_BUDGET_SECONDS:.0f} 秒等待预算，"
                f"共复查 {frames} 帧，按预算到期正常交回上层重新截图分派",
                level="warning",
                screenshot=True,
            )
            return
        ctx.action("observe.wait", seconds=POLL_SECONDS)

