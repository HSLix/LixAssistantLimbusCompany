"""镜牢 reward card 页提交一次 Enter：让已选卡片生效，或触发未选择奖励的确认弹窗。"""
from lalc import RunContext, step

# 按 Enter 后的固定等待，再由上层重新观察
WAIT_SECONDS = 1.0
# 中文界面右下角是「确认」按钮（Run 724 现场文字中心 (820,528)）：
# 优先点它，读不到才按 Enter
CN_CONFIRM_REGION = {"x": 700, "y": 495, "width": 220, "height": 65}
CN_CONFIRM_TEXT = "确认"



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


@step
def execute(ctx: RunContext) -> None:
    """
    在 Select Encounter Reward Card 页面按一次 Enter：已选到卡片时确认并离开本页；
    没有选到卡片时游戏会弹出 “You have not selected a reward yet.” 确认弹窗。
    本步只负责这一次按键与固定 1 秒等待，不判断页面是否已经离开：
    页面是否已切换、是否弹出确认弹窗由 sub_workflow.mirror_reward_card 下一轮重新观察。
    """
    frame_ocr = {}
    ctx.log(f"reward card 页面提交一次（优先中文「确认」按钮），等 {WAIT_SECONDS} 秒后交回上层重新观察")
    result = _frame_ocr(ctx, frame_ocr, CN_CONFIRM_REGION) or {}
    point = None
    for item in result.get("items") or []:
        if CN_CONFIRM_TEXT not in str(item.get("text", "")):
            continue
        center = item.get("centerxy") or ()
        if len(center) >= 2:
            point = (int(center[0]), int(center[1]))
            break
    if point is not None:
        ctx.log(f"点击中文「确认」按钮 {point}")
        ctx.action("control.click", centerxy=point)
    else:
        ctx.action("control.key_press", key="enter")
    ctx.action("observe.wait", seconds=WAIT_SECONDS)
