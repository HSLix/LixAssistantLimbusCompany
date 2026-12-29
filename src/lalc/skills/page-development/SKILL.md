---
name: page-development
description: 开发、修改和预览 LALC Business Settings Page 时使用，涵盖整包草稿、资源、配置兼容和 Plan 接线。页面操作要求当前入口具备页面权限，安装仍需专用人工审批。
---
# 页面开发

1. 明确新建或修改目标，检查已有页面、配置和相关 Plan，确认字段及业务用途；仅分析无需创建草稿。页面独立于 Workflow Candidate 和 Manifest，使用当前入口启用的页面工具及页面范围。
2. 保留稳定 PAGE_ID／各任务 id 和已有配置，核对字段变化及 Plan 参数。破坏兼容前必须取得开发者明确授权；通过已启用的 request_feedback 请求授权时参考 `../human-feedback/SKILL.md`，Skip 不授权。
3. 无需设置页的任务直接在 Plan 模块级声明，例如 `PLAN_TASKS = [{"id": "stamina", "name": "Convert stamina", "names": {"zh_CN": "体力转换"}, "show_task_count": False}]`。使用字面量列表，字段规则同页面 TASKS。发布后由用户选择该版本即可使用，无需安装页面或重复填写 SUPPORTED_TASK_IDS。Plan 的 execute 仍需读取 ctx.run_state.task_repetitions 并调度任务。与旧页面 ID 重叠时以 PLAN_TASKS 为准，只显示一个入口且没有设置按钮。limbus.network 仅用于页面授权。
   页面通过模块级 TASKS 列表注册零到多个任务。每项必须包含非空字符串 id、name 和布尔 show_task_count；可选 names={"zh_CN": "名称", "en_US": "Name"}。纯设置页使用空列表或省略 TASKS。旧 TASK_ID 和页面级 SHOW_TASK_COUNT 已移除，不能混用。任务 ID 在页内和全部已安装页面间唯一，停用页面仍占用 ID。Plan 的模块级字面量字符串列表 SUPPORTED_TASK_IDS 必须包含对应任务 id；配置从 ctx.run_state.settings[PAGE_ID] 读取，次数从 ctx.run_state.task_repetitions[任务id] 读取。各任务 show_task_count=False 隐藏次数控件，匹配且勾选传 1，否则传 0；旧保存次数保留。Dashboard 逐任务显示名称，设置按钮指向所属页面。安装、Publish、用户选择 Default 相互独立；Agent 不设置 Default。
4. 通过 pages(action='create') 新建草稿或复制已安装整包。GUI Construct 用 edit(scope="page_draft", path="sample.py", edits=[{oldText, newText}]) 局部修改当前草稿入口，每个片段须在原文唯一匹配且不重叠；整份替换用 source。受控远程 MCP 沿用 pages(action='update')。满足 PAGE_ID、PAGE_NAME、create_page(context)、返回 QWidget 的 submit() 契约。
5. 页面必须显式设置与业务主题相关的 PAGE_ICON，使用 qfluentwidgets.FluentIcon 的有效成员。新建或修改页面时检查图标与主题是否相符；不要省略 PAGE_ICON、设为 None 或使用默认的 FluentIcon.APPLICATION，不臆造枚举成员。
6. pages(action='list', filename=...) 列举包内文件。GUI Construct 用 read(scope="page_draft" 或 "page_installed", filename="sample.py") 读入口，可指定包内 path 和 image=true 查看图片；用 read(scope="page_settings") 查看保存的配置。受控远程 MCP 沿用 pages(action='read')。pages(action='resource') 只改当前草稿资源。图片通过 context.resource_path("assets/banner.png") 定位。源码和资源共同构成批准版本。
7. 如果当前入口提供 pages(action='render')，修改可见布局或样式后分别用 pages(action='render', filename, theme="light") 和 pages(action='render', filename, theme="dark") 获取默认值截图；可用 width=640 复查窄窗口。核对标签、控件、分隔线和状态色在两种主题下的可读性及裁切，问题修正后重拍。省略 theme 时沿用应用当前主题。只验证截图可见的状态，不把它当配置兼容性验证或审批。
   需要人工审查或安装时，调用 pages(action='preview') 并提供简洁修改说明。渲染或预览失败时按工具错误修正草稿；加载成功不表示配置兼容或业务验证通过。
8. 安装必须经过 pages(action='preview') 的专用人工审批，其他反馈不构成批准。等待结果：installed 表示固定内容版本已安装；关闭或跳过不安装，可继续修改；取消轮次则停止。草稿改变后重新预览和审批。
9. 总结页面修改、兼容性影响、预览和安装状态及未验证业务行为。试填配置不会随安装保存；提醒开发者主动重启应用以应用变更，安装不会自动重启。Workflow 修改和运行另读 `../publish-and-trial/SKILL.md`。
10. pages(action='list', scope="installed") 包含启用及停用页面，enabled 表示重启后采用的保存状态。通过实际启用的 pages(action='set_enabled', filename, enabled, summary) 请求启用/停用，必须等待专用弹窗的真实确认；普通反馈、历史确认、关闭或取消不授权。GUI Construct 与受控远程 MCP 可提供页面工具，按当前入口权限判断；没有页面永久删除工具，不新增管理入口。
11. 停用保留源码、资源、页面配置和任务勾选/次数，重启后隐藏页面及其全部任务，关联任务传 0；重新启用恢复原设置，但仍受 Plan 支持列表约束。更新、覆盖安装及 Sharing 不改变本机启停状态。启停与安装一样在轮次结束并清理后统一提示重启；未重启前不改变当前页面或运行任务。

## 配置页设计

选控件前优先查本地 [Fluent Gallery 参考](references/fluent-gallery.md)，复用与操作含义匹配的 QFluentWidgets 组件，不必联网搜索常见控件。

- **统一样式，不强制统一布局。** 沿用 LALC 的 Fluent 样式，统一标题层级、间距、分组与控件反馈；同一套页面和布局同时支持浅色及深色。说明仅保留影响操作或结果的信息。可以改进页内操作，但不随视觉改版改变配置含义、默认值或任务行为。
- **主题由宿主统一管理。** 优先使用 QFluentWidgets 标准控件，原生 Qt 控件和自绘内容可读取 `QPalette`。不要在页面调用 `setTheme()` 或设置应用调色板，也不要写死白底、黑字或单色图标。图标优先直接传 `FluentIcon`，让控件在绘制时选色。确有自定义样式时用 `setCustomStyleSheet(widget, light_qss, dark_qss)`，状态文字可用 Fluent 标签的 `setTextColor(light, dark)`。自绘按当前调色板取色，缓存的富文本、颜色或图片通过 `qconfig.themeChangedFinished` 或 Qt 的调色板变更事件刷新，切换时保持用户编辑和页面状态。浅深两色与双语同属页面验收要求；没有截图工具时报告未验证的主题。
- **从当前控件取色。** LALC 将当前主题设置到 `QApplication`，页面里的 `QWidget` 通过自己的 `palette()` 继承颜色。标准 Fluent 控件直接使用。自绘时在 `paintEvent` 中从当前控件读取颜色，例如窗口底色用 `self.palette().color(QPalette.ColorRole.Window)`（从 `PySide6.QtGui` 导入 `QPalette`）。内容表面用 `Base`，正文用 `Text`，链接用 `Link`。在 Qt 样式表中可直接写 `background-color: palette(base); color: palette(text);`。需要自绘 Fluent 交互强调色时使用 `qfluentwidgets.themeColor()`。业务状态色需要自定义时成对验证深浅主题的对比度；游戏截图和素材保留原色。
- **编辑细节可收起，运行关键信息要可见。** 简单页直接展示设置，不强加总览或折叠。复杂页可用默认总览和摘要卡，卡片直达对应编辑位置；较复杂的编辑倾向用标签页，能独立完成的编辑可用弹窗。跨页编辑指定对象时，直接选中该对象并打开主要编辑区，不要求用户再次查找。
- **优先自动保存，不另设整页「保存」。** 开关和下拉选定后保存；文本或数字在编辑完成后保存；拖动在放下后保存。多步弹窗可用「确定／取消」：确定后保存，取消不改。正常保存不弹提示；失败时就地标明「未保存」，保留改动供重试。不改变当前运行已取用的配置。
- **先定文字方案，再确认视觉预览。** 涉及可见布局改版时，先逐页确认要改什么，再出图供确认；按需要展示窄窗口、空状态或错误状态。设计预览不代表正式页面已实现或验证，也不替代专用安装审批。

## 配置分组

需要支持按组分享时，可在页面模块声明字面量 `PAGE_SETTINGS_GROUPS`。组 ID 保持稳定。每组提供中英文名称和它负责的顶层配置字段。同一字段只属于一组。未分组的已保存字段显示为「其他配置」。

```python
PAGE_SETTINGS_GROUPS = {
    "starlight": {
        "names": {"zh_CN": "星光强化", "en_US": "Starlight"},
        "fields": {"star_levels": [], "star_selected": None},
    },
    "theme_packs": {
        "names": {"zh_CN": "主题包", "en_US": "Theme packs"},
        "fields": {"theme_packs": ["preferences"]},
    },
}
```

`None` 表示用分享包的整个字段值，例如一份有序名单。`[]` 表示在该字段的对象下按键覆盖条目。`["preferences"]` 表示到字段内的 `preferences` 对象下按键覆盖。包里有这个键时采用包里的完整条目，缺少时保留本机条目。
