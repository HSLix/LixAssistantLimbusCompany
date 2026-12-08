"""日常事项处理：每次 plan 开始时在 Window／Drive 页尝试处理琐事。

目前包含两项：邮件领取（右上角信封红点 → Mailbox → Claim All → Close）与体力转换。
处理范围只有 Window（主界面）与 Drive（驾驶席）页：其它页面一律零输入交回，不做导航。
因此本 Task 可以安全放在 plan 最前面，不会改变后续任务从哪一页开始。
体力读数复用本轮整屏 OCR，是否需要转换统一由 sub_workflow.stamina_convert.condition 判断
（它内部复用只读 step.check_stamina_overflow：读数可采信、超过溢出阈值、脑啡肽模块未满），
只有确实需要转换时才调用 sub_workflow.stamina_convert。
"""
from lalc import RunContext, task_workflow, ocr_condition_args

# 处理范围：sub_workflow.mirror_enter.condition 对 Window 主界面返回 main，对 Drive 页返回 drive
WINDOW_PAGE = "main"
DRIVE_PAGE = "drive"
IN_SCOPE_PAGES = (WINDOW_PAGE, DRIVE_PAGE)
# 只等刚落地的正常过渡与邮件返回：最多 6 轮；不是业务轮询，超时就按当前页交回
MAX_OBSERVE_ROUNDS = 6


def _screen_items(ctx: RunContext) -> list[dict]:
    """对当前帧整屏 OCR 一次，返回全部条目；本轮页面与体力判据都从这份结果里取。"""
    return list((ctx.action("observe.ocr") or {}).get("items") or [])


@task_workflow
def execute(ctx: RunContext) -> dict[str, str]:
    """在有界观察内确认当前页是 Window／Drive，先尝试邮件领取，再按体力读数决定是否转换一次。"""
    page = ""
    mail_checked = False
    for round_index in range(1, MAX_OBSERVE_ROUNDS + 1):
        meta = ctx.action("observe.capture_screen")
        items = _screen_items(ctx)
        ocr = ocr_condition_args({"items": items})
        # 登录／切换页面的正常过渡先处理：过渡帧上的模板与文字都不可靠，等一帧再看
        if ctx.condition(
            "step.wait_normal_transition",
            width=meta["width"],
            height=meta["height"],
            **ocr,
        ):
            ctx.log(f"日常事项第{round_index}轮：识别到正常加载／联网过渡，等待后重新观察")
            ctx.call("step.wait_normal_transition")
            continue
        # 复用镜牢入口的页面判据：Window 主界面 → main，Drive 页 → drive；其它页面不在处理范围
        page = ctx.condition("sub_workflow.mirror_enter", **ocr) or ""
        if page not in IN_SCOPE_PAGES:
            ctx.log(
                f"日常事项：当前页面判为 {page or 'unknown'}，不在 Window／Drive 处理范围，"
                "本 Task 零输入交回"
            )
            return {"handled": "false", "page": page or "unknown", "reason": "out_of_scope"}

        # 邮件领取只在本次 Task 调用里尝试一次：红点存在时交给子流程打开 Mailbox 并 Claim All，
        # 领取后邮件页会盖住主界面，所以回到循环顶部重新截图，再判断体力
        if not mail_checked:
            mail_checked = True
            if ctx.condition(
                "sub_workflow.mail_claim", width=meta["width"], height=meta["height"]
            ):
                ctx.log("日常事项：信封按钮右上角出现红点，进入邮件领取")
                mail = ctx.call("sub_workflow.mail_claim") or {}
                ctx.log(f"日常事项：邮件领取结果 {mail}")
                continue
            ctx.log("日常事项：信封按钮右上角没有红点，跳过邮件领取")

        # 是否需要转换只由 sub_workflow.stamina_convert.condition 判断（它内部复用同一个只读
        # step.check_stamina_overflow），本层不再重复 readable／module_full／overflow 三条判据；
        # 这里的读数只用于日志与原因码，与镜牢任务使用同一份判据
        stamina = ctx.call("step.check_stamina_overflow", **ocr) or {}
        ctx.log(
            f"日常事项：在{'Window' if page == WINDOW_PAGE else 'Drive'}页读到体力 "
            f"{stamina.get('current')}/{stamina.get('max')}（readable={stamina.get('readable')}，"
            f"比例 {stamina.get('ratio')}，overflow={stamina.get('overflow')}，"
            f"模块 {stamina.get('modules')}，module_full={stamina.get('module_full')}）"
        )
        if not ctx.condition("sub_workflow.stamina_convert", **ocr):
            if not stamina.get("readable"):
                ctx.log("日常事项：体力读数不可采信，本轮不转换，交回 plan", level="warning")
                return {"handled": "false", "page": page, "reason": "stamina_unreadable"}
            if stamina.get("module_full"):
                ctx.log("日常事项：脑啡肽模块已满，没有兑换余量，跳过体力转换")
                return {"handled": "false", "page": page, "reason": "module_full"}
            ctx.log("日常事项：体力未超过溢出阈值，不需要转换")
            return {"handled": "false", "page": page, "reason": "stamina_below_threshold"}

        ctx.log("日常事项：体力满足转换条件（超过溢出阈值且脑啡肽模块未满），执行一次体力转换")
        converted = ctx.call("sub_workflow.stamina_convert") or {}
        ctx.log(f"日常事项：体力转换结果 {converted}")
        if str(converted.get("completed")).casefold() == "true":
            return {"handled": "true", "page": page, "reason": "stamina_converted"}
        ctx.log(
            "日常事项：体力转换未完成，已交回 plan；本 Task 不重复点击",
            level="warning",
            screenshot=True,
        )
        return {"handled": "false", "page": page, "reason": "stamina_convert_incomplete"}

    ctx.log(
        f"日常事项：{MAX_OBSERVE_ROUNDS} 轮内都处于正常过渡，未确认页面，交回 plan",
        level="warning",
    )
    return {"handled": "false", "page": page or "unknown", "reason": "transition_timeout"}
