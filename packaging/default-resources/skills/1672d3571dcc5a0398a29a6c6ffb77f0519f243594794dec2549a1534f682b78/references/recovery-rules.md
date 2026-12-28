# Recovery Rule 编写与排查

需要文字的规则使用以下签名。执行器在本轮首个需要文字的 detect 中截图并做一次整屏 OCR，随后向每条声明该参数的规则传入独立副本。空的 items 也表示识别已完成。

```python
from lalc import recovery_ocr, ocr_items_in_region

def detect(ctx, *, global_ocr: dict | None = None) -> bool:
    result = recovery_ocr(ctx, global_ocr)
    items = ocr_items_in_region(result, (380, 270, 520, 150))
    return any("服务器发生错误" in item["text"] for item in items)
```

传入的字典与 `observe.ocr` 返回值相同。仅当参数为 None 时，`recovery_ocr` 才自行截图并识别。需要区域判断时按 1280×720 基准框筛选文字中心，不再裁图识别。detect 使用共享结果时不要刷新当前帧。无需文字的规则和窗口规则仍用 `detect(ctx) -> bool`。在 `recover(ctx) -> None` 里用 `recovery_ocr(ctx)` 获取新帧，同一轮轮询内复用该帧的结果。

- 正常 Connecting／Combat Tips／Now Loading 在 Workflow 集中等待，见同目录 `dispatch-and-wait.md`。Recovery Rule 处理正常业务之外的错误弹窗等外部中断，不把正常加载未完成一律变成异常。
- detect 依据目标异常的独特特征，防止正常画面误触发和不同异常互相误匹配。外观相似、靠文案区分的弹窗优先考虑 OCR；共有背景和 Confirm 按钮不足以区分异常。
- recover 只做当前匹配状态的一次有意义推进，如点击或一段有界等待，留出状态变化时间。不要在规则里循环到整条异常链彻底消失；内部轮询同样必须有界，耗尽可记录当前情况并返回，交执行器重新调用业务入口验证。
- 执行器连续恢复次数默认上限 10，可配置。规则正常返回后计数加一，再重新调用中断入口；再次失败才重新检测。Step 正常返回或 Agent 介入时清零；该上限不能限制尚未返回的 recover 内部循环。
- 唯一匹配才执行规则；歧义、规则自身错误或首次业务失败零匹配会交可用的 Agent，否则结束恢复。不要承诺“没匹配到规则就一定重试”。修复版本 resume 的具体交接遵循当前 Runtime 契约。
- 规则可能改变现场。排查反复失败时查看实际规则介入及截图，不默认既有规则一定正确；已确认误匹配才最小修正。保留取消、环境错误和原始异常，不转换为普通业务未达成。
- 游戏启动前缺失目标窗口或运行中窗口消失、已绑定进程退出，可由同一条 Manifest 规则恢复。登记[窗口恢复规则](recovery.game_window.py)，并在源码中声明 `RECOVERY_SCOPE = "game_window"`。执行器只在这些信号下检测该类规则，只有唯一匹配的规则可以在 recover 中调用一次 `control.start_game`。规则无需截图。动作等待已有进程的窗口，确认无进程时才启动一次，默认最多等待 180 秒，人工暂停和键鼠空闲等待不计入。没有登记该类规则的 Manifest 继续使用原有的运行中闪退恢复。
