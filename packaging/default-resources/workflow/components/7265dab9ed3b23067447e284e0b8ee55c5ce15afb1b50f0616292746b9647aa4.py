"""事件结果页：识别到 Result 标题后先按三次 Enter（间隔 0.5 秒），再点击右下角固定坐标，最后再按一次 Enter 推进，不再检测 Proceed 文字。"""
from lalc import RunContext, step

# 结果页判据：右上角 Result 标题模板（1280x720 客户区）
# 中文界面：结果页标题是「结果」（Run 729 现场文字中心 (758,127)），英文模板不命中，
# 只认模板会在结果页零输入返回
CN_RESULT_REGION = {"x": 690, "y": 96, "width": 140, "height": 60}
CN_RESULT_KEYWORD = "结果"
# 结果页推进先连续按 Enter RESULT_ENTER_TIMES 次，每次间隔 RESULT_ENTER_SECONDS 秒。
# 次数按开发者要求由 2 次改为 3 次；间隔与其他 event 步骤统一为 0.5 秒
RESULT_ENTER_TIMES = 3
RESULT_ENTER_SECONDS = 0.5
# 按完 Enter 后点击的右下角固定坐标：Proceed / Continue / SKIP 在不同阶段共用同一位置
CLICK_POINT = (1140, 650)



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


def condition(
    ctx: RunContext, *, asset: str = "event/result", title: str | None = None,
) -> bool:
    """当前帧是否显示事件结果页：标题区中文「结果」优先，否则用 Result 标题模板。不读右下角按钮文案。"""
    # 中文标题已经确认时不再全屏匹配模板；英文界面标题文字是 Result，模板匹配照常尝试
    if title is not None and CN_RESULT_KEYWORD in title:
        return True
    if ctx.action("observe.match_asset", asset=asset):
        return True
    if title is not None:
        return False
    frame_ocr = {}
    result = _frame_ocr(ctx, frame_ocr, CN_RESULT_REGION) or {}
    text = " ".join(str(item.get("text", "")) for item in (result.get("items") or []))
    return CN_RESULT_KEYWORD in text


@step
def execute(ctx: RunContext, *, asset: str = "event/result") -> None:
    """
    事件结果页的一次局部尝试：重新截图复查 Result 标题入口，适用时只做一组固定动作，
    先连续按 Enter RESULT_ENTER_TIMES（3）次、每次间隔 RESULT_ENTER_SECONDS（0.5）秒，
    再点击一次右下角固定坐标 CLICK_POINT，最后等待 RESULT_ENTER_SECONDS（0.5）秒后再按一次 Enter，
    不判断结果页是否已经推进。
    入口失配（没有 Result 标题）时零输入返回；是否离开结果页由上层下一轮重新截图验收。
    """
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.event_result_proceed", asset=asset):
        ctx.log("没有识别到 Result 标题，当前不是事件结果页，未按键也未点击", level="warning", screenshot=True)
        return

    ctx.log(
        f"识别到 Result 标题，先连续按 Enter {RESULT_ENTER_TIMES} 次（间隔 {RESULT_ENTER_SECONDS} 秒），"
        f"再点击右下角固定坐标 ({CLICK_POINT[0]}, {CLICK_POINT[1]})，最后再按一次 Enter"
    )
    for index in range(1, RESULT_ENTER_TIMES + 1):
        ctx.action("control.key_press", key="enter")
        ctx.action("observe.wait", seconds=RESULT_ENTER_SECONDS)
        ctx.log(f"第{index}/{RESULT_ENTER_TIMES}次按 Enter 推进事件结果页")
    ctx.action("control.click", centerxy=CLICK_POINT)
    ctx.action("observe.wait", seconds=RESULT_ENTER_SECONDS)
    ctx.action("control.key_press", key="enter")
    ctx.log("点击后再次按一次 Enter 推进事件结果页")
