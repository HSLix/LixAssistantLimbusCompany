# 开发者指南

## 发布 LALC 框架

需要调整基础版本时，用 `uv version --bump patch --no-sync` 更新补丁版本，也可以用 `uv version 6.1.0 --no-sync` 指定版本。提交版本改动后，打开 GitHub 的 **Actions → Publish LALC → Run workflow**，选择分支和 `release` 模式。

- **`build-only`** 将构建结果留在当次运行的 Artifacts。
- **`beta`** 从所选分支构建，使用 Actions 运行编号生成标签，例如 `v6.0.0-beta.12`。提交中有默认资源快照时，构建会校验并组装资源，将其内置到两个 Windows ZIP，并把同一份资源按导出时间命名后附到 GitHub Pre-release。缺包时仍可发布，发布说明顶部会提示中英文用户另行获取资源。
- **`stable`** 从 `master` 的发版提交读取默认资源快照。快照不存在时醒目警告并构建纯框架版；快照存在但校验失败时停止。组装通过的 ZIP 会内置到两个 Windows 包，并按导出时间命名后附到正式 Release 草稿。草稿也包含供 5.x 迁移的 `lalc.zip`。维护者检查后手动发布并标为最新正式版。

发布完成后，检查 Windows 构建记录和 Release。两种发布都会从上一个正式版开始汇总贡献记录。

新代码首次合入 `master` 时，合并提交需要同时保留两边的历史，并以新版分支的文件树为基础。正式发版使用新版的 **Publish LALC** 工作流。

当前两条分支的历史独立。可以在准备好的新版分支上运行 `git merge -s ours --allow-unrelated-histories origin/master`，再将 `master` 快进到该合并提交。这个方向会保留旧版的提交与标签，并采用新版文件树。

### 在 Windows 准备默认资源

在存有正式资源的 Windows 机器上运行仓库根目录的 `prepare_resource_snapshot.cmd`。脚本从 `%LOCALAPPDATA%\LALC` 导出并校验完整资源，然后更新 `packaging/default-resources/` 快照。目录包含资源文件与记录导出时间、对象和文件摘要的 `snapshot.json`。把整个目录的新增、修改和删除一起提交并推送。每次准备会替换完整快照，目录中的手工修改不会保留；导出失败时保留旧快照。

快照中的 Workflow Manifest 位于 `workflow/manifests/`，组件位于固定的 `workflow/components/`。发布新 Manifest 时，共用的组件继续使用原路径。

首次使用新流程时，运行该命令生成快照并提交；旧版 ZIP 不会自动迁移。快照缺失时构建仅发出醒目警告并生成纯框架包，快照存在但不完整、内容不符或无效时构建停止。

默认包包括最新已发布 Workflow、Assets、已安装扩展页面和 Skills，以及镜牢已保存的饰品配置、星光强化和主题包配置。缺少的内置 Skill 使用程序随附版本。已有用户可在导入预览中分别勾选这三组，导入会保留该页面的其他字段。Agent 对话历史和其他页面配置留在本机。

需要在 Windows 本机构建时，运行 `uv run --locked --all-extras python scripts/build_windows.py`，默认使用仓库快照并打印其路径；可用 `--default-resources 路径` 显式指定数据目录或已核对的资源 ZIP。

## 单独更新官方资源包

准备并推送上述快照后，在 **Actions → Publish LALC Resources → Run workflow** 选择含有该提交的分支，再选择目标 Release。

- **最新正式版** 使用 GitHub 标为最新的正式 Release。
- **最新 Beta** 使用最近发布的 Beta Release。
- **指定 Release** 需要填写 `target_release`，可指定已发布的正式版或 Beta 标签。

CI 从所选提交的快照组装资源；缺少或损坏快照时停止。CI 会在日志中显示选中的标签，并追加 `default-resources-20261125T103045Z.zip` 这类附件。同名且摘要一致时重跑成功，同名但摘要不一致时停止。目标 Release 必须允许追加附件。

客户端从最新正式 Release 和 Mirror 酱 stable 分别检查资源，按导出时间选择较新版本；旧格式不参与自动更新。正式 Release 自带或独立追加的资源附件同步到 Mirror 酱，Beta 附件仅供手动下载。准备下一次正式框架发布时，确认发版提交包含最新已发布的正式资源。
