"""兼容旧的只读过渡检测入口，统一使用等待 Step 的判据。"""

from lalc import RunContext, step


@step
def execute(
    ctx: RunContext,
    *,
    width: int,
    height: int,
    ocr_texts: list[str] | None = None,
    ocr_centers: list[list[int]] | None = None,
) -> bool:
    """查询当前帧是否需要通用等待。"""
    return bool(ctx.condition(
        "step.wait_normal_transition", width=width, height=height,
        ocr_texts=ocr_texts, ocr_centers=ocr_centers,
    ))
