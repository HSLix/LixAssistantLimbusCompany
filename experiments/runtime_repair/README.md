# 镜牢运行中修复评测框架

这个目录与正式 LALC 包分开。批次数据保存在 Windows 当前用户的 LALC 数据目录下的 `work/runtime-repair-evaluation/<批次名>/`，不会改动 Default Manifest。

从项目根目录启动窗口：

```powershell
uv run --frozen --extra gui --extra automation python -m experiments.runtime_repair
```

窗口的“导入案例清单”接受 UTF-8 JSON：

```json
{
  "name": "mirror-20261207",
  "baseline_manifest_id": "填入已确认的正常 Manifest UUID",
  "recovery_manifest_id": "填入已确认的恢复 Manifest UUID",
  "cases": [
    {"id": "C01", "manifest_id": "填入单故障 Manifest UUID", "fault": "简短的单故障说明"}
  ]
}
```

准备好正常、恢复和故障 Manifest 后，导入清单，再点击“备份当前资源”。快照只包含 `assets/`、`skills/` 和 `knowledge/`。窗口可比较当前环境；手动从快照恢复会先给出覆盖警告。恢复时保留与快照不同的旧文件，失败时回滚；正式 Manifest、组件、运行日志和 Agent History 不在恢复范围内。批次已有尝试后，必须新建批次才能更新快照。

结果表按每个故障的五种条件轮换排列。重跑追加尝试记录，表和 CSV 读取最新尝试；旧尝试在选中行的详情中保留。选中单元后点击“查看截图序列”，可切换修复、独立运行和旧尝试的 Run，按事件序号分页看本地缩略图并点击放大。页面进度由人查看，框架不自动判定检查点。完整 Agent History 的通用统计也可独立使用：

工作流不需要实验专用标记；沿用 `ctx.action("observe.capture_screen")` 默认的保存行为即可。没有保存到该 Run 的画面不会出现在序列里。

```powershell
uv run --frozen python -m lalc.agent_metrics "<LALC 数据目录>\developer-sessions\<会话 ID>\log\events.jsonl"
```

目前完成的是批次、快照、报告和截图浏览框架。真实游戏调度、运行中修复的逐条件权限和专用恢复工作流接入，需在 Windows 上确认基础工作流与故障集后继续实现和验收；窗口现在不提供“开始实验”按钮，避免把未验收的执行路径误当成可运行。
