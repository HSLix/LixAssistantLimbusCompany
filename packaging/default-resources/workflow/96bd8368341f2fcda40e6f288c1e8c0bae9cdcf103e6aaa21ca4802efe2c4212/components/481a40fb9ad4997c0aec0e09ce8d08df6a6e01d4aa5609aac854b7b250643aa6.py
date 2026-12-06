"""Run 开始前检查游戏是否已离开标题界面；停在标题界面时按恢复规则的思路点击屏幕中间进入游戏。"""
from lalc import RunContext, normalize_match_text, step

TITLE_ASSET = "restart/clear_all_caches"
# 标题界面上的下载询问弹窗需要人工或弹窗恢复规则处理，本 Step 不盲目点击。
# 判定改用整屏 OCR 正文文案（与 recovery.popup_download_notice 同一组关键字，中英文都覆盖），
# 不再用模板 popup/download_data_notice：共享库里只有英文截图，中文界面匹配不到。
DOWNLOAD_POPUP_KEYWORDS = (
    "youwillbereturnedtothetitlescreen",
    "insufficientstoragespace",
    "directinternetconnection",
    "wifiisrecommended",
    "当设备空间不足时",
    "将会返回标题界面",
    "推荐在wifi环境下进行下载",
)
# 1280x720 客户区中点；标题界面点击此处即进入游戏
CLICK_X = 640
CLICK_Y = 360
# 点击后只固定等一秒让画面响应，是否离开标题界面由 task.check_game_ready 重新截图判断
WAIT_SECONDS = 1.0
# 刚置前后首帧可能是全黑或未渲染帧（Run 638 证据 1），补采两帧再判定不在标题界面
EXTRA_FRAMES = 2
SETTLE_SECONDS = 0.4


def _download_popup(ctx: RunContext) -> bool:
    """对当前帧整屏 OCR 一次，按正文文案判断下载询问弹窗；不刷新截图。"""
    result = ctx.action("observe.ocr") or {}
    items = result.get("items") or []
    text = normalize_match_text(
        " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    )
    return any(keyword in text for keyword in DOWNLOAD_POPUP_KEYWORDS)


def _observe(ctx: RunContext) -> tuple[str, list[dict]]:
    """重新截图并分类当前画面：popup（下载询问弹窗）、title（标题特征命中）或 none。"""
    ctx.action("observe.capture_screen")
    if _download_popup(ctx):
        return "popup", []
    hits = list(ctx.action("observe.match_asset", asset=TITLE_ASSET) or [])
    return ("title" if hits else "none"), hits


@step
def execute(ctx: RunContext) -> dict[str, str]:
    """下载弹窗在时零输入返回；标题特征缺失时先补采帧，命中后点一次屏幕中间并交回。"""
    state, hits = _observe(ctx)
    frame = 1
    while state == "none" and frame <= EXTRA_FRAMES:
        ctx.log(
            f"第 {frame} 帧未检测到 Clear all caches，可能是刚置前的黑帧或未渲染帧，"
            f"等待 {SETTLE_SECONDS} 秒后重新截图"
        )
        ctx.action("observe.wait", seconds=SETTLE_SECONDS)
        state, hits = _observe(ctx)
        frame += 1

    if state == "popup":
        ctx.log("标题界面上仍有下载询问弹窗，本 Step 不点击，交回主流程处理", level="warning")
        return {"state": "download_popup"}
    if state == "none":
        ctx.log(f"连续 {frame} 帧未检测到 Clear all caches，游戏不在标题界面")
        return {"state": "not_title"}
    if len(hits) > 1:
        ctx.log(f"Clear all caches 命中 {len(hits)} 个，存在歧义，仍按固定坐标点击", level="warning")

    ctx.log(f"游戏停在标题界面，点击屏幕中间 {(CLICK_X, CLICK_Y)}")
    ctx.action("control.click", x=CLICK_X, y=CLICK_Y)
    ctx.action("observe.wait", seconds=WAIT_SECONDS)
    return {"state": "clicked"}