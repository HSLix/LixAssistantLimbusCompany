"""event 循环的 Enter 推进 Step：按一下 Enter 让文本或动画继续（sub_workflow.event 的 unknown 分支已不再调用）。"""
from lalc import RunContext, step


@step
def execute(ctx: RunContext, *, note: str = "") -> None:
    """
    按一下 Enter 键推进一次，然后直接返回；动作后的等待由调用方循环顶部统一负责。
    note 只用于把调用方的语义写进日志。
    本步不判断当前页面状态，也不声明事件已经推进，页面是否变化由调用方重新截图观察；
    不向调用方返回任何局部结果。
    """
    # TODO: 事件 Enter 推进尚无入口保护；遇到对应叙述或判定动画情景时，尝试提取独特特征并补入口与已完成检查。
    ctx.action("control.key_press", key="enter")
    ctx.log(note or "按 Enter 推进 event 页面")
