# LALC 的 LLC_BABEL Windows 助手

这个目录用于构建独立的 Windows x64 辅助程序。当前交付包括固定版本的 LLC_BABEL 模型源码、构建脚本和许可证。LALC 的 Trusted Action 和扩展页另行接入。

## 在 Windows 上构建

打开本目录的 PowerShell。普通权限即可。先从固定的 LLC_BABEL 提交取回测速程序，或从上一份发行 ZIP 提取同名文件。构建脚本会核对它的 SHA-256。

```powershell
Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/LocalizeLimbusCompany/LLC_BABEL/7958b43676afccbd5f38a47583da27907cabdabd/CFST/cfst.exe' -OutFile '.\CFST\cfst.exe'
```

再检查 SDK：

```powershell
dotnet --list-sdks
```

只要列表包含以 `10.0.` 开头的 **SDK** 就可以继续。如果列表为空，或只安装了 .NET Runtime，需要先安装 [.NET 10 SDK](https://dotnet.microsoft.com/download/dotnet/10.0)。无需 Visual Studio 或 Go。首次构建需要能访问 NuGet，以下载 win-x64 运行时包。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\build-windows.ps1
```

脚本先校验 CloudflareSpeedTest，再发布自带 .NET 运行时的 Windows x64 程序，使用本目录 `work` 下的测试文件验证部分应用、备份轮换、无变化、无测速结果、文件被锁定和残缺标记块。自测不联网，不修改系统 hosts。通过后，本目录会生成：

- `lalcbabel-win-x64.zip`
- `lalcbabel-win-x64.zip.sha256`

更新仓库中的预编译归档时，统一 ZIP 中的路径分隔符为 `/`，再计算新的 SHA-256。最终用户运行助手时无需另装 .NET SDK 或 Runtime。

## 后续供 LALC 接入的接口

`LALC.BabelHelper.exe --optimize <已存在的工作目录>` 会实际测速并在 Windows 上写入系统 hosts，需要调用方已有管理员权限。助手在标准输出写一行 JSON。标准错误用于诊断；退出码 3 表示取消。重定向标准输入时，保持管道打开，发送 `cancel` 或关闭管道可在提交前取消操作。测速 CSV 放在调用方指定的工作目录。

`LALC.BabelHelper.exe --dry-run <已存在的工作目录>` 执行相同的三路网络选址，只输出拟更新地址和保留原因，不写入系统 hosts；无需管理员权限。

调用和权限由 LALC 的 `control.optimize_limbus_network` 负责。随包工具的来源、版本和许可见 `licenses/UPSTREAM.txt`。

从源码运行 LALC 时，将仓库自带的 `babel_resources/lalcbabel-win-x64.zip` 保留在原位，并安装启用网络优化页面和任务。每次调用会校验归档摘要，自动更新仓库 `work/babel/` 中的助手并保留该目录；无需手动安装助手。归档缺失或校验失败时不会运行助手。更新归档时须同步更新 `src/lalc/limbus_network.py` 中的固定 SHA-256。
