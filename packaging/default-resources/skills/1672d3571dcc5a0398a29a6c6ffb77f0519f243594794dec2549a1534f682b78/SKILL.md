---
name: workflow-conventions
description: LALC Workflow 的共用编写规范。创建、修改或审查 Plan、Task Workflow、Subworkflow、Step、Recovery Rule 时读取，涵盖调用边界、恢复职责、完成证据和日志。
---
# Workflow 编写规范

- 遵守 Python Plan → TaskWorkflow → Subworkflow → Step 的调用边界；通过 ctx.call 调用 Component、ctx.action 调用应用注册的 Trusted Action，Recovery Rule 保持 detect/recover 契约。
- Plan 使用 execute(ctx)，不再接收 task_repetitions、settings 参数；配置和必要业务进度通过 ctx.run_state.task_repetitions / settings 共享。业务代码自行决定状态含义、更新时间与重调入口后的行为，修改立即共享，失败不回滚；普通调用参数仍是独立快照，不随 RunState 自动重算。框架 recovery_count 只读，不可自行清零。
- Plan／Workflow／Step 各自调度或执行失败可在本层入口修复后重新调用；不能依赖失败帧的局部变量或任意行续跑。非必要不修改调用约定，避免破坏仍在等待的调用者；这是编写建议，不是旧新签名一致的强制校验。
- Subworkflow 和 Step 可各定义一个公开观察函数 `condition(ctx, *, ...) -> ...`。Task Workflow、Subworkflow 和 Step 用 `ctx.condition("step.example", ...)` 显式查询；可查自己、跨层查询或在 condition 内组合其他 condition，禁止循环嵌套调用。Plan 和 Recovery Rule 不调用它。参数独立于 execute，返回值沿用普通 Component 约束；简单判据优先用 bool，需要时返回观察证据。False 是普通返回值，异常由调用方处理。进入和恢复 Step 时执行器不自动调用 condition。
- condition 通过 ctx.action 调用观察类能力，不能调用控制动作或 ctx.call；可读 RunState，观察时不修改业务进度。调用方自行安排截图、共享 OCR 结果和局部补识别；框架不自动刷新或缓存识别结果。
- 需要把同帧 OCR 的文字和中心点传给接收 `ocr_texts`／`ocr_centers` 的组件时，用 `from lalc import ocr_condition_args`，再传 `**ocr_condition_args(result)`，不手拆列表。它不截图、不调用 OCR，也不转换坐标；需要置信度、文本框等字段时保留原结果。
- 页面、按钮、弹窗等文字匹配用 `from lalc import normalize_match_text`，OCR 原文和关键词用相同参数。默认 `form="NFKD"`、`alnum_only=True`，例如 `normalize_match_text("Ｒｙōｓｈū 租借")` 得到 `"ryoshu租借"`；音标需要区分时用 `form="NFKC"`。只有比较需要保留标点或空白时才传 `alnum_only=False`；它仍做 Unicode 归一化和大小写折叠，也保留 NFKD 拆出的组合标记。
- 归一化结果只用于匹配。保留日志和显示原文；数值与时间解析、素材 ID、别名路径和已有持久键不迁移到此函数。特殊判据可保留本地实现并说明原因；多个目标归一化后相同，不自动选第一个。修改已有判据时检查正反例，不顺手改阈值或业务分支。
- 动作 Step 是一次局部尝试：重新观察并复查输入条件，适用才执行一次动作或一组固定动作，然后用 `-> None` 返回。入口失配直接零输入返回。需要与分流共享判据时，Step 在输入前通过 ctx.condition 显式复查。纯观察 Step 可返回有实际用途的识别数据。
- 动作 Step 不轮询或承诺业务完成；Workflow 用新画面验收并决定后续动作。购买等不可安全重复的输入，未确认之前不能因分支重复命中而重放。变更旧接口前检查所有调用方。
- Task Workflow 负责完整分派；Subworkflow 默认有限编排，需要时可用有界循环。联网循环每轮都先处理确认的错误弹窗和正常过渡，再选业务或未知分支。通用等待和未知也是分支；同一分支允许连续执行三次，第四次仍命中则在执行前抛 ExecutionFailure；总预算不重置。局内战斗可保留有界循环，注明回合及动画不依赖网络，进出战斗的加载仍由外层处理。详见 [分派与等待](references/dispatch-and-wait.md)。
- 点击返回或固定等待结束不证明业务完成。完成证据可以是特征出现、可靠消失、OCR 或其他可靠状态，不限定必须使用某种识别方式。
- 先读 action_contracts 和已有 Component 签名，按实际参数与返回契约复用能力，避免重复实现；Action 参数不能直接套给签名不同的 Step 包装。
- 匹配保留完整返回结果。多个命中不自动失败、不视为无目标，也不要求全部动作；业务 Step 决定选择和动作，有歧义时用 ctx.log 记录 warning 语义及依据，不随意丢字段或认定完成。
- Plan 调用 Task 后记录逻辑名、当前／总循环次数及 status；失败记录原始 failure_code、failure_message，成功记录有意义的 output，不统一降为 unknown。普通 Task 失败仍可继续调度；取消和不可恢复环境故障向外传播，不吞掉或改写为普通失败。
- ctx.log(message) 可记录语义日志并附已有截图，不重新截图。Python 模块和关键函数使用简洁中文 docstring。
- 已发布 Manifest／源码及 Trusted Actions 不可修改。新增源码走专用创建工具，不自动登记未引用文件；不生成绕过 ctx 的文件操作、网络、子进程、顶层副作用或后台调用。
- 允许的轮询必须有明确边界；总预算不能被“仍在已知页面”重置，外层上限也约束不了尚未返回的 Step。动作 Step 不在内部重试业务输入。
- Recovery Rule 只处理独特特征确认的外部异常，不在每个正常轮询中遍历错误弹窗；规则只推进当前异常，有界等待后可交回，不需内部循环到整条异常链结束。编写或排查规则时读取 [references/recovery-rules.md](references/recovery-rules.md)。
- 有界等待的普通轮询用 ctx.capture() 更新内存帧。关键节点需要留证时用 ctx.capture(save=True)，或在判断失败后用 ctx.log("未找到目标", screenshot=True) 保存当前帧，不为留证重拍。
- 当前帧默认用 ctx.match(asset) 取最高分或 None，计数、消歧和位置排序用 ctx.match_all(asset)。ctx.click(button) 保留点击前截图。模板、OCR、ctx.color_ratio("#RRGGBB", tolerance=10) 支持 region=(左, 上, 右, 下) 比例元组或原像素字典，区域由调用方指定。
- ctx.wait_for_appear 和 ctx.wait_for_disappear 接受素材名或无参判定函数，每轮刷新内存截图。成功后默认额外等待 0.5 秒，settle=0 可关闭。超时返回 False，不追加等待。判定函数应只读当前帧。动画结束后若还要定位，重新取帧。
- match_asset／match_feature／ocr 和 observe.wait 都不刷新画面。同轮纯判断共用一帧，先匹配再按需 OCR。动作、等待或子流程返回后，重新截图并重新计算派生状态。
- 同一帧需要读取多个区域的文字时，建议调用一次 `observe.ocr` 做全屏识别（省略 `region`），再用返回的 `items` 中的 `box` 或 `centerxy` 按区域筛选并复用结果。逐个传入 `region` 做多次局部 OCR，累计耗时通常比一次全屏 OCR 更长。若全屏 OCR 在目标区域漏检或误识别，可用 `region` 对该区域补做局部 OCR，局部识别有时更准确。
- 修改已有 Candidate 文件时，用 `edit(path, edits=[{oldText, newText}])` 只提交要改的片段。同一文件内独立且不重叠的修改可放进同一次调用，每个 oldText 都从同一份原文选取短且唯一的片段。匹配失败时重读再修正。oldText／newText 可直接使用中文。
- 选状态特征时先查询现有 Asset，优先复用标题、特色按钮等少量易识别且较少误判的特征，不凭共有 Confirm／Enter 或导航标志推断页面。允许根据多次现场证据逐步改进，不要求首次找齐或堆砌检测；TODO 记录待采集的情景和特征，不等于已实现保护。素材及只读识别试验见 `../asset-management/SKILL.md`，验证和试运行统一见 `../publish-and-trial/SKILL.md`。

## Component 类型示例

以下规则适用于普通 execute、condition 的关键字参数和 Task Workflow 返回注解；它们按源码中的类型表达式校验，不支持用自定义别名替代：

- 基本类型：`str`、`int`、`float`、`bool`、`None`。
- 递归容器：`list[str]`、`list[list[int]]`、`dict[str, int]`、`dict[str, list[dict[str, float]]]`；dict 键必须是 str。
- 可空类型：`str | None`、`list[int] | None`；这是受限的可空联合，不支持 `str | int`、`Optional[str]` 或 `Union[str, None]` 写法。
- 字面量：从 typing 导入 `Literal` 后可写 `Literal["team", "path"]`；Literal 的值限字符串、整数、浮点数、布尔值或 None。
- 不接受 `object`、`Any`、`dict[str, object]`、裸 `dict`／`list`、`dict[int, str]`、`tuple[int, int]`、TypedDict 或自定义类型。Plan 返回注解另允许 Any，但实际结果仍须为 JSON 数据；不要把该例外套给 Task 返回值或普通输入。

例如 Task 可写 `def execute(ctx: RunContext, *, names: list[str], limit: int | None = None) -> dict[str, list[str]]:`，返回 `{"names": names}`。嵌套 JSON 不需要转成字符串。

运行值也须符合注解：bool 不当作 int，int 可用于 float，浮点数必须有限；容器递归检查且 dict 键必须为字符串。Subworkflow／Step 的返回注解不套用上述 Task 白名单，但返回值仍按实际注解规范化；不要据此假设任意 Python 对象都可返回。

可交回 Step 的 completed 布尔值和 reason 字符串保持原类型，不为迁就 `dict[str, str]` 而字符串化，也不把这种异构返回约定直接套入 Task 的注解白名单。
