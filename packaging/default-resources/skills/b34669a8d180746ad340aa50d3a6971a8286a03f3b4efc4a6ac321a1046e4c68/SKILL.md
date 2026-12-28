---
name: publish-and-trial
description: 修改 LALC Workflow 后校验发布、试运行验证，或编写单个 Step 点击、按键以推进游戏到后续开发所需状态时使用。区分静态校验、发布、现场操作和真实游戏验收。
---
# 验证与试运行

1. GUI Agent、Runtime 和远程 MCP 必须调用 `validate_and_publish(summary="本次发布说明")`，由宿主在校验前整段覆盖 `AdditionalMessage`。默认说明本次实际变更和要点；用户指定摘要内容时按其要求，例如评测版本仅写案例编号。用户明确要求不写附加信息时传 `summary="None"`。CLI Repair 仍在发布前用 `edit` 整段覆盖 Candidate 的 `AdditionalMessage`。校验失败后若改动范围变化，重试发布前同步修订说明。完整校验通过后才保存不可变版本。
2. 开发时可直接调用 `trial_run` 校验试跑当前草稿，也可指定已发布的 manifest_id。运行修复通过 `report_status` 简述进展。用 `resume` 交还执行权，execute 可指定 manifest_id、logical_name 和 inputs，默认沿用当前版本和原调用。已经完成操作时选择 return 并提供符合原签名的 value，避免重复操作。发布不改变版本偏好。
3. Developer trial_run 的 use_saved_config 默认 true，采用已保存页面配置及启用任务次数；设为 false 才使用显式 run_state（task_repetitions、settings），省略为空。inputs 只承载普通 Component 参数，Plan 无业务入口参数。试运行失败交回当前 Developer Session，不启动 Runtime Agent。
4. 按改动范围验证，不要求每次完整游戏实跑：核对调用方与业务数据，检查分支切换重计、前三次执行、第四次不执行与总预算耗尽，识别试验核对命中与误识别。可用无游戏输入的局部检查时先利用；替身检查不等于游戏验收。完整路径仅按用户要求或变更需要运行。
5. 大部分现场只有一次低成本试运行机会：操作可能不可逆，再次验证需重置副本重新推进或人工协助，成本很高。运行前明确起点、要验证的变化、终点／输出及应保留的证据，根据当前画面确认起点；不为强行多次试跑擅自结束探索、消耗资源或要求人工复位。确需复位时先明确后果并依据已有授权，缺必要授权再请求；这不是绝对只准运行一次。
6. 高试运行成本不是堆砌状态检测的理由。优先复用现有 Asset，选择标题、特色按钮等少量易识别且较少误判的特征，允许根据新现场逐步改善；不能凭共有导航标志判断起点就绪。试运行期间等待工具结果，不并行修改或操作游戏。
7. 启动拒绝没有 Run ID，不能当作已运行。结束后利用实际日志与截图对照起点、变化和输出；已在终点零动作返回只证明该入口行为，不能替代完整路径验证；恢复后成功也不证明原路径顺利完成。先分析已保留证据，不无依据反复重试；用户停止后总结并等待新指示。
8. 总结实际修改、静态校验、已发布版本、真实运行和仍待确认的适用情景；区分只读识别试验、替身测试和游戏输入路径。TODO 不等于保护已实现，单页／同图命中不等于跨场景稳定。按常驻最终 JSON 契约判定 revise_success，用户明确要求成功试运行时，未运行或失败不能报告修订任务已完成。

## 用单个 Step 推进开发现场

- Developer 试运行也是 Agent 在任务授权范围内主动操作游戏的工具，不限于验证已有 Workflow。为了到达下一段开发需要的画面，可以自行新建或编辑一个操作 Step：点击当前截图中的明确坐标，匹配已有模板后点击命中目标的 `centerxy`，或执行键盘操作。先查询 `action_contracts`，通过 `ctx.action()` 调用实际可用的 Trusted Action，不直接调用输入后端。
- 明确本次推进目标并观察当前画面，编写满足目标的最小操作；使用该 Step 的 `logical_name` 直接调用 `trial_run`，只运行这个 Step，不必运行整个 Workflow／Plan，也不要求将它接入正式流程。操作 Step 是一次局部执行，正常返回仅报告实际动作／输出，不冒充后续 Workflow 完成。
- 等待试运行结束，再根据运行日志和新截图确认实际落点，继续下一段开发。坐标只依据当前现场，模板命中也需核对目标；失败、过渡或部分输入后先重新观察，不盲目重放。消耗资源、结束探索或复位等操作仍受任务授权及前述现场保护规则约束；Runtime 无独立 `trial_run`，不能套用这条操作路径。

## 首次观察后补充上层验收

- 可独立试运行带可靠入口保护的单次动作，再对照日志和新截图观察落点。根据实际证据补上 Workflow 的验收和分派，不把提示消失、未知画面或暂时遮挡当成业务完成。
- 核对入口失配时 Step 零输入正常返回，以及上层看到预期状态、等待或异常时的分派。不要为收集证据重放不可逆动作。

## 同帧分析与离线用例

使用 screenshot 获取 frame_id。run_probe 支持可信 Python，例如 `f=probe.frame("帧编号"); print(f.ocr()); probe.show(f, grid=True)`。probe.capture() 取新图，f.crop(region)、f.color("#ffffff")、f.match("ui/start") 复用原图。仅在需要时调用 probe.click、probe.key_press、probe.drag 或 probe.sleep。每次输入后重新观察。

用 tests(action='list') 查关联组件，tests(action='read') 可从 run_id 和 call_id 提取起点，缺图时补 frame_id。外部 MCP 对应 tests 的 list、read、save、history。tests(action='save') 提交 case_id 和如下 case。图片来自同一工作台的最近 16 帧，保存后复用 image。例中 P 键与区域点击都能完成目标。

```json
{"logical_name":"steps.winrate","inputs":{},"run_state":{},"start":"before","scenes":{
  "before":{"frame_id":"起始帧","transitions":[{"key":"p","to":"after"},{"click":[10,20,40,30],"to":"after"}]},
  "after":{"frame_id":"完成帧","goal":true}}}
```

拖动使用 drag 和两个像素区域，等待使用 after 秒。多次截图不会推进。可用 expected_return 检查返回值。run_test 默认回放草稿，也可指定已发布版本。保留真实游戏验证与离线结果的区别。
