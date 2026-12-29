"""进入主页后按最大数量转换一次体力。"""
from lalc import ExecutionFailure, RunContext, ocr_condition_args, task_workflow

STAMINA_PER_MODULE = 20


@task_workflow
def execute(ctx: RunContext) -> dict[str, str]:
    """复用镜牢的主页识别与转换操作，主动执行时无需达到溢出阈值。"""
    for _ in range(15):
        meta = ctx.action("observe.capture_screen")
        ocr = ocr_condition_args(ctx.action("observe.ocr") or {})
        if ctx.condition("step.wait_normal_transition", width=meta["width"], height=meta["height"], **ocr):
            ctx.call("step.wait_normal_transition")
            continue
        if ctx.action("observe.match_asset", asset="luxcavation/title"):
            ctx.call("step.luxcavation_back_to_main")
            continue
        page = ctx.condition("sub_workflow.mirror_enter", **ocr)
        if page in ("main", "drive"):
            stamina = ctx.call("step.check_stamina_overflow", **ocr) or {}
            if stamina.get("module_full"):
                ctx.log("脑啡肽模块已满，结束体力转换")
                return {"reason": "module_full"}
            if stamina.get("readable"):
                if int(stamina["current"]) < STAMINA_PER_MODULE:
                    ctx.log("体力不足以合成一个模块，结束体力转换")
                    return {"reason": "insufficient_stamina"}
                result = ctx.call("sub_workflow.stamina_convert") or {}
                if not result.get("completed"):
                    raise ExecutionFailure("stamina_convert_failed", str(result.get("reason") or "体力转换未完成"))
                return {"reason": "converted"}
        ctx.action("observe.wait", seconds=1.0)
    raise ExecutionFailure("stamina_home_timeout", "未能在主页读取体力")
