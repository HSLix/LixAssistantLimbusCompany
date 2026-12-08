"""Run 开始时尽量让游戏离开标题界面：停在标题界面就点击屏幕中间，最多三次，之后不校验结果。

这个 Task 只是开场辅助动作，不承担完成判据：登录、加载和进入主界面由后续任务各自的页面判定负责。
因此这里不做截图验收，也不因「标题特征仍在」记 warning 或交回失败，只把调用状态原样交给 plan。
下载询问弹窗这类不能盲点的状态已由 Step 拦下，本 Task 直接停手，交给恢复规则与主流程处理。
"""
from lalc import RunContext, task_workflow

# 最多尝试的点击次数：每次点击前重新调用 Step，由 Step 重新截图判断标题特征是否还在，
# 所以非标题界面不会被盲点。三次之后不再补点、不追加等待，也不校验是否已离开标题界面。
MAX_ATTEMPTS = 3


@task_workflow
def execute(ctx: RunContext) -> dict[str, str]:
    """最多点击三次屏幕中间：Step 确认点击就再判断一次，未点击或到上限即交回，不校验结果。"""
    attempts = 0
    while attempts < MAX_ATTEMPTS:
        info = ctx.call("step.check_game_ready")
        state = (str(info.get("state") or "") if isinstance(info, dict) else "") or "unknown"
        # Step 只在重新截图的帧上确认标题特征后才点击；未点击说明当前不是标题界面，
        # 或者被下载询问弹窗挡住（Step 已自己记 warning）。两种情况都交回，
        # 不在这里二次验图，也不判失败：本 Task 只负责开场这一动作。
        if state != "clicked":
            ctx.log(f"就绪检查 Step 未点击屏幕中间（state={state}），开场动作结束，交回 plan")
            return {"attempts": str(attempts), "state": state}
        attempts += 1
        ctx.log(f"第 {attempts}/{MAX_ATTEMPTS} 次点击屏幕中间；重新截图后由 Step 再判断是否还要点")
    ctx.log(
        f"已点击 {MAX_ATTEMPTS} 次屏幕中间；本 Task 只负责开场这一动作，"
        "不再等待或校验是否已离开标题界面，按当前画面继续调度"
    )
    return {"attempts": str(attempts), "state": "attempts_exhausted"}
