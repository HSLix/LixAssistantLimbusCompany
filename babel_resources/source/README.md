# LALC 的 LLC_BABEL Windows 助手

这个目录用于构建独立的 Windows x64 辅助程序。当前交付包括固定版本的 LLC_BABEL 模型源码、构建脚本和许可证。LALC 的 Trusted Action 和扩展页另行接入。

## 在 Windows 上构建

在 LALC 仓库根目录打开 PowerShell，普通权限即可。先检查 SDK：

```powershell
dotnet --list-sdks
```

只要列表包含以 `10.0.` 开头的 **SDK** 就可以继续。如果列表为空，或只安装了 .NET Runtime，需要先安装 [.NET 10 SDK](https://dotnet.microsoft.com/download/dotnet/10.0)。无需 Visual Studio 或 Go。首次构建需要能访问 NuGet，以下载 win-x64 运行时包。

已运行过网络优选时，复用 `work/babel/CFST/cfst.exe`；否则从固定的 LLC_BABEL 提交下载。构建脚本会核对测速程序的 SHA-256，并在 `babel_resources/source/` 输出 ZIP 和摘要。

```powershell
$ErrorActionPreference = 'Stop'
$cfst = '.\babel_resources\source\CFST\cfst.exe'
$installed = '.\work\babel\CFST\cfst.exe'
if (Test-Path -LiteralPath $installed) {
    Copy-Item -LiteralPath $installed -Destination $cfst -Force
} elseif (-not (Test-Path -LiteralPath $cfst)) {
    Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/LocalizeLimbusCompany/LLC_BABEL/7958b43676afccbd5f38a47583da27907cabdabd/CFST/cfst.exe' -OutFile $cfst
}
powershell -NoProfile -ExecutionPolicy Bypass -File .\babel_resources\source\build-windows.ps1
if ($LASTEXITCODE -ne 0) { throw 'Babel 打包失败' }
```

脚本先校验 CloudflareSpeedTest，再发布自带 .NET 运行时的 Windows x64 程序，使用本目录 `work` 下的测试文件验证部分应用、备份轮换、无变化、无测速结果、文件被锁定和残缺标记块。自测不联网，不修改系统 hosts。通过后，本目录会生成：

- `lalcbabel-win-x64.zip`
- `lalcbabel-win-x64.zip.sha256`

更新仓库中的预编译归档时，统一 ZIP 中的路径分隔符为 `/`，再计算新的 SHA-256。最终用户运行助手时无需另装 .NET SDK 或 Runtime。

## 后续供 LALC 接入的接口

`LALC.BabelHelper.exe --optimize <已存在的工作目录>` 会实际测速并在 Windows 上写入系统 hosts，需要调用方已有管理员权限。助手在标准输出写一行 JSON。标准错误用于诊断；退出码 3 表示取消。重定向标准输入时，保持管道打开，发送 `cancel` 或关闭管道可在提交前取消操作。测速 CSV 放在调用方指定的工作目录。

`LALC.BabelHelper.exe --dry-run <已存在的工作目录>` 执行相同的三路网络选址，只输出拟更新地址和保留原因，不写入系统 hosts；无需管理员权限。

## 验证新打出的 ZIP

在 LALC 仓库根目录运行以下整块 PowerShell。它校验本目录新 ZIP 的摘要，解包到 `work/` 下独立的工作目录，调用包内的 `--dry-run`，随后清理该工作目录。只测试网络与选址，不写入系统 hosts。

```powershell
$ErrorActionPreference = 'Stop'
$zip = (Resolve-Path -LiteralPath '.\babel_resources\source\lalcbabel-win-x64.zip').Path
$expected = ((Get-Content '.\babel_resources\source\lalcbabel-win-x64.zip.sha256' -Raw).Trim() -split '\s+')[0]
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash -ne $expected) { throw 'Babel ZIP 摘要不匹配' }
$work = (New-Item -ItemType Directory -Path '.\work' -Force).FullName
$preview = Join-Path $work ("babel-package-preview-{0}" -f [guid]::NewGuid().ToString('N'))
try {
    Expand-Archive -LiteralPath $zip -DestinationPath $preview
    $result = & (Join-Path $preview 'LALC.BabelHelper.exe') --dry-run $preview
    if ($LASTEXITCODE -ne 0) { throw 'Babel dry run 失败' }
    if (($result | ConvertFrom-Json).status -ne 'dry_run') { throw 'Babel 未返回 dry run 结果' }
    $result
} finally {
    if (Test-Path -LiteralPath $preview) { Remove-Item -LiteralPath $preview -Recurse -Force }
}
```

调用和权限由 LALC 的 `control.optimize_limbus_network` 负责。随包工具的来源、版本和许可见 `licenses/UPSTREAM.txt`。

从源码运行 LALC 时，将仓库自带的 `babel_resources/lalcbabel-win-x64.zip` 保留在原位，并安装启用网络优化页面和任务。每次调用会校验归档摘要，自动更新仓库 `work/babel/` 中的助手并保留该目录；无需手动安装助手。归档缺失或校验失败时不会运行助手。更新归档时须同步更新 `src/lalc/limbus_network.py` 中的固定 SHA-256。
