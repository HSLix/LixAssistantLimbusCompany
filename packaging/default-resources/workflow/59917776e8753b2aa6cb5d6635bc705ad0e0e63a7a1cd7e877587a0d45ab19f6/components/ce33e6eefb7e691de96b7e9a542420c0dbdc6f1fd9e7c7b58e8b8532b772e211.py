"""处理游戏标题界面（TOUCH TO START）：点击屏幕中间进入游戏，以右上角 Connecting 出现为退出信号。

标题判定为「模板命中 或 全屏 OCR 命中标题文案」：restart/clear_all_caches 已有 en、zh 两份模板，
再用同一帧的整屏 OCR 兜底识别 Clear all caches／清除所有缓存（用户口述也写作「清理所有缓存」），
模板因界面缩放、描边或分辨率变化掉分时仍能识别；
每帧只做一次整屏 OCR，其条目同时供弹窗文案区互斥复用，不再逐个关键字识别。
"""
import re

from lalc import RunContext

STATE_NAME = "游戏标题界面"
# 标题界面左下角的 Clear all caches，是本状态最独特的稳定特征。
# 同一逻辑名下已有 en、zh 两份模板（中文界面是「清除所有缓存」，Run 803 证据 803/3610），
# 模板命中即可判定标题界面；模板漏检时再用同一帧的整屏 OCR 文案兜底（见 TITLE_TEXT_KEYWORDS）。
TITLE_ASSET = "restart/clear_all_caches"
# 标题界面左下角按钮的文字兜底：整屏 OCR 合并文本命中任一关键字也算标题界面。
# 模板仍然是最严格的第一判据，命中时不再做文字判断；只有模板漏检（缩放、描边、分辨率
# 与模板截图不一致导致分数掉到阈值以下）时才用同一帧 OCR 补判。
# 中文界面常见写法是「清除所有缓存」，用户口述也写作「清理所有缓存」，两种都保留。
TITLE_TEXT_KEYWORDS = ("clearallcaches", "清除所有缓存", "清理所有缓存")
# 标题界面上的下载询问弹窗归 recovery.popup_download_notice 处理，本规则不参与；
# 互斥依据改为整屏 OCR 正文文案（与该规则同一组关键字），不再用模板 popup/download_data_notice：
# 共享库里只有一张英文截图，中文界面（「当设备空间不足时，将会返回标题界面」）匹配不到模板，
# 会让两条规则同时命中并报 Multiple Recovery Rules matched。
DOWNLOAD_POPUP_KEYWORDS = (
    "youwillbereturnedtothetitlescreen",
    "insufficientstoragespace",
    "directinternetconnection",
    "wifiisrecommended",
    "当设备空间不足时",
    "将会返回标题界面",
    "推荐在wifi环境下进行下载",
)
# 标题界面上的 Steam 登录失败弹窗归 recovery.popup_failed_login_steam 处理，本规则不参与；
# 用弹窗文案区 OCR 与该规则互斥，避免同一现场两条规则同时命中造成歧义
LOGIN_ERROR_KEYWORD = "failedtologinviasteam"
# 标题界面上的 Server Error 弹窗归 recovery.popup_server_error 处理（点击 Retry），本规则不参与；
# 该弹窗盖在标题界面上时 Clear all caches 特征仍在，必须用同一块文案区 OCR 与它互斥。
# 文案随游戏语言变化，与 recovery.popup_server_error 的关键字保持一致：
#   英文 A server error has occurred. / 中文 服务器发生错误。请稍后再试。
# Run 825 现场（中文标题界面 + 该弹窗，文案中心 (633,322)/(634,349) 落在 POPUP_TEXT_BOX 内）：
# 只写英文关键字时中文弹窗互斥失效，popup_server_error 与 title_to_main 同时命中，
# 运行时直接报 Multiple Recovery Rules matched。
SERVER_ERROR_KEYWORDS = ("servererror", "服务器发生错误")
# 标题界面上的 Cannot operate the game. Shutting down now. 弹窗归 recovery.popup_cannot_operate
# 处理（重启游戏），本规则不参与；该弹窗同样盖在标题界面上、Clear all caches 特征仍在
# （Run 639 现场 639/12961：先关掉服务端维护通知后弹出它），不互斥会让同一现场两条规则
# 同时命中，运行时直接报 Multiple Recovery Rules matched。
# 中文界面同一弹窗是「游戏无法运行。即将关闭游戏。」（Run 803 证据 803/3581），同样要互斥。
CANNOT_OPERATE_KEYWORDS = ("cannotoperate", "游戏无法运行", "即将关闭游戏")
# 网络连接不稳定弹窗（中文「网络连接不稳定。」「请检查网络状态。」，英文 Unstable Network Connection.）
# 归 recovery.popup_unstable_network 处理（重启游戏）；它同样盖在标题界面上、Clear all caches
# 特征仍在（Run 803 现场：标题界面 + 该弹窗），不互斥会与那条规则同时命中，
# 运行时直接报 Multiple Recovery Rules matched。
UNSTABLE_NETWORK_KEYWORDS = (
    "网络连接不稳定",
    "请检查网络状态",
    "unstablenetwork",
    "networkconnectionisunstable",
    "checkyournetwork",
    # Run 867 现场（重启后的标题界面）另一种英文写法：The network is unstable. /
    # Please check your Internet connection.。recovery.popup_unstable_network 已按同一组关键字识别，
    # 这里必须同步补齐，否则本规则会把它当成普通标题界面去点屏幕中间（现场已被弹窗挡住，
    # 点了 3 次仍无 Connecting），两条规则的关键字不允许出现差异
    "thenetworkisunstable",
    "pleasecheckyourinternetconnection",
)
# 标题界面上的 Game client is not up to date. 弹窗归 recovery.popup_client_outdated 处理（重启拉新版本），
# 本规则不参与；该弹窗同样盖在标题界面上、Clear all caches 特征仍在，不互斥会与它同时命中。
CLIENT_OUTDATED_KEYWORD = "gameclientisnotuptodate"
# 追加下载提示（A new download has been added.）归 recovery.popup_new_download 处理（点击 Confirm）；
# 该提示可能盖在标题界面或主界面上，不互斥会与那条规则同时命中，运行时直接报多重恢复规则
NEW_DOWNLOAD_KEYWORD = "newdownloadhasbeenadded"
# 弹窗文案区相对 1280x720 客户区的位置，覆盖 Server Error、Steam 登录失败等弹窗的文案。
# 每帧整屏只识别一次文字，再按本区域筛选条目，全部弹窗关键字共用这一份结果。
POPUP_TEXT_BOX = (380, 270, 520, 150)
# 1280x720 客户区中点；标题界面点击此处即进入游戏
CLICK_X = 640
CLICK_Y = 360
# 每次点击后最多观察 5 轮×1 秒，等待右上角 Connecting 出现
POLL_SECONDS = 1
POLLS_PER_CLICK = 5
MAX_ATTEMPTS = 3
# 右上角 Connecting 提示相对 1280x720 客户区的位置
CONNECTING_BOX = (1000, 0, 250, 120)


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """按 normalize_match_text 折叠大小写并去掉空白与符号，保留汉字，避免 OCR 断字或断行影响匹配。"""
    return normalize_match_text(text)


def _region(meta: dict, box: tuple[int, int, int, int]) -> dict[str, int]:
    """把 1280x720 基准框换算成当前客户区像素矩形。"""
    width, height = int(meta["width"]), int(meta["height"])
    x, y, w, h = box
    return {
        "x": x * width // 1280,
        "y": y * height // 720,
        "width": max(1, w * width // 1280),
        "height": max(1, h * height // 720),
    }


def _connecting(ctx: RunContext, meta: dict) -> bool:
    """在当前帧右上角区域做一次 OCR，命中 Connecting 即认为已进入加载过渡。"""
    result = ctx.action("observe.ocr", region=_region(meta, CONNECTING_BOX)) or {}
    items = result.get("items") or []
    return "connecting" in _norm("".join(str(item.get("text", "")) for item in items))


def _title_visible(ctx: RunContext) -> list[dict]:
    """
    在当前帧匹配标题界面的 Clear all caches 模板，返回全部命中。
    en、zh 两份模板同在一个逻辑名下，中英文界面都可能命中；文字兜底见 _title_ocr_hit，
    保持「非空即命中」的调用契约。
    """
    return list(ctx.action("observe.match_asset", asset=TITLE_ASSET) or [])


def _ocr_items(ctx: RunContext) -> list[dict]:
    """对当前帧做一次整屏 OCR，返回全部文字项；同一份结果供标题文字兜底与弹窗互斥共用。"""
    result = ctx.action("observe.ocr") or {}
    return list(result.get("items") or [])


def _title_ocr_hit(items: list[dict]) -> bool:
    """整屏 OCR 条目合并后的文本是否命中标题界面文案（Clear all caches／清除所有缓存）。

    不按区域筛选：按钮文案本身就是标题界面最独特的特征，整屏其他文字相邻拼接
    也几乎不可能凑出该文案；模板仍在前面做严格判定，命中模板时不会走到这里。
    """
    text = _norm("".join(str(item.get("text", "")) for item in items))
    return any(keyword in text for keyword in TITLE_TEXT_KEYWORDS)


def _title_state_visible(ctx: RunContext, meta: dict) -> bool:
    """模板或整屏 OCR 任一命中即认为当前帧仍在标题界面；模板已命中时跳过 OCR。"""
    if _title_visible(ctx):
        return True
    return _title_ocr_hit(_ocr_items(ctx))


def _popup_text(items: list[dict], meta: dict) -> str:
    """从同一帧的整屏 OCR 条目中筛出弹窗文案区内的文字，合并成规范化文本，供全部弹窗关键字互斥复用。

    同一份 observe.ocr（省略 region，整屏识别）结果同时供 Server Error、Steam 登录失败、
    Cannot operate、网络连接不稳定、客户端版本和追加下载等关键字判断，不再为每个关键字单独识别。
    只保留文字中心落在弹窗文案区内的条目：标题界面其他文字（版本号、公告等）相邻拼接
    可能凑出无关关键字，导致本规则误判为「弹窗仍在」而把标题界面留给别的规则。
    """
    area = _region(meta, POPUP_TEXT_BOX)
    left, top = area["x"], area["y"]
    right, bottom = left + area["width"], top + area["height"]
    texts: list[str] = []
    for item in items:
        center = item.get("centerxy") or ()
        if len(center) < 2:
            continue
        x, y = int(center[0]), int(center[1])
        if left <= x < right and top <= y < bottom:
            texts.append(str(item.get("text", "")))
    return _norm("".join(texts))


def detect(ctx: RunContext) -> bool:
    """只观察标题界面特征，不在检测阶段点击；下载询问、Steam 登录失败或 Server Error 弹窗仍在时不参与。"""
    meta = ctx.action("observe.capture_screen")
    items = _ocr_items(ctx)
    text = _popup_text(items, meta)
    if any(keyword in text for keyword in DOWNLOAD_POPUP_KEYWORDS):
        ctx.log(
            f"下载询问弹窗仍在{STATE_NAME}上，不属于本规则职责，"
            "交给 recovery.popup_download_notice 处理"
        )
        return False
    if LOGIN_ERROR_KEYWORD in text:
        ctx.log(f"Steam 登录失败弹窗仍在{STATE_NAME}上，不属于本规则职责")
        return False
    # Run 935 现场（镜牢 Encounter Reward 选卡页 + Server Error 弹窗）：本分支在判定标题是否可见
    # 之前执行，文案不能断言弹窗「在游戏标题界面上」，只说明检测到弹窗文案、本规则不参与。
    if any(keyword in text for keyword in SERVER_ERROR_KEYWORDS):
        ctx.log(
            "检测到弹窗文案，本规则不参与（Server Error 弹窗交给 recovery.popup_server_error 处理）"
        )
        return False
    if any(keyword in text for keyword in CANNOT_OPERATE_KEYWORDS):
        ctx.log(
            f"Cannot operate 弹窗仍在{STATE_NAME}上，不属于本规则职责，"
            "交给 recovery.popup_cannot_operate 处理"
        )
        return False
    if any(keyword in text for keyword in UNSTABLE_NETWORK_KEYWORDS):
        ctx.log(
            f"网络连接不稳定弹窗仍在{STATE_NAME}上，不属于本规则职责，"
            "交给 recovery.popup_unstable_network 处理"
        )
        return False
    if CLIENT_OUTDATED_KEYWORD in text:
        ctx.log(
            f"客户端版本弹窗仍在{STATE_NAME}上，不属于本规则职责，"
            "交给 recovery.popup_client_outdated 处理"
        )
        return False
    if NEW_DOWNLOAD_KEYWORD in text:
        ctx.log(
            f"追加下载提示仍在{STATE_NAME}上，不属于本规则职责，"
            "交给 recovery.popup_new_download 处理"
        )
        return False
    hits = _title_visible(ctx)
    ocr_hit = _title_ocr_hit(items)
    ctx.log(
        f"检测{STATE_NAME}：命中 {len(hits)} 个 Clear all caches 模板，"
        f"整屏 OCR 命中标题文案={ocr_hit}，判定 {bool(hits) or ocr_hit}"
    )
    return bool(hits) or ocr_hit


def recover(ctx: RunContext) -> None:
    """点击屏幕中间尝试进入游戏：右上角出现 Connecting 即交还主流程，未出现则再点，最多 3 次。

    每次点击后有界观察 Connecting；若同时发现标题特征已经消失，说明确实已离开标题界面，
    不再继续点击，直接交还主流程，避免在未知画面上盲目重复点击。
    """
    for attempt in range(1, MAX_ATTEMPTS + 1):
        ctx.log(f"第{attempt}/{MAX_ATTEMPTS}次点击屏幕中间 {(CLICK_X, CLICK_Y)}，尝试离开{STATE_NAME}")
        ctx.action("control.click", x=CLICK_X, y=CLICK_Y)

        for poll in range(1, POLLS_PER_CLICK + 1):
            ctx.action("observe.wait", seconds=POLL_SECONDS)
            meta = ctx.action("observe.capture_screen")
            if _connecting(ctx, meta):
                ctx.log(f"第{attempt}次点击后右上角出现 Connecting，已离开{STATE_NAME}，交还主流程")
                return
            if not _title_state_visible(ctx, meta):
                ctx.log(
                    f"第{attempt}次点击后未出现 Connecting，但标题特征已消失，"
                    f"认为已离开{STATE_NAME}，交还主流程",
                    level="warning",
                )
                return

        ctx.log(
            f"第{attempt}/{MAX_ATTEMPTS}次点击后 {POLLS_PER_CLICK} 秒内未出现 Connecting，"
            f"仍在{STATE_NAME}",
            level="warning",
        )

    ctx.log(
        f"{STATE_NAME}点击 {MAX_ATTEMPTS} 次后仍未出现 Connecting，交还主流程继续观察",
        level="error",
        screenshot=True,
    )
