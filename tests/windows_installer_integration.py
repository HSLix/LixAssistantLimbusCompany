"""Windows 更新安装与回滚集成测试，普通权限下运行，跳过 UAC 提权交互。

uv run --frozen pytest -q tests/windows_installer_integration.py
"""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows directory and process behavior")
@pytest.mark.parametrize("legacy, ready", [(True, True), (False, False)])
def test_windows_installer_in_place_and_rollback(legacy, ready, tmp_path):
    powershell = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]
    target = tmp_path / "old installation"
    payload = tmp_path / "staged package"
    target.mkdir()
    payload.mkdir()
    old_exe = target / ("LixAssistantLimbusCompany.exe" if legacy else "LALC.exe")
    old_exe.write_bytes(b"previous program")
    if not legacy:
        (target / "build-info.json").write_text("{}")
    exe = payload / "LALC.exe"
    for name in ("LALC-console.exe", "install-update.ps1"):
        (payload / name).touch()
    (payload / "build-info.json").write_text(json.dumps({"version": "6.0.1"}), encoding="utf-8")
    (payload / "_internal").mkdir()
    if ready:
        helper = r'''
$code = @'
using System;
using System.Threading;
public class Program {
    public static int Main(string[] args) {
        foreach (var arg in args) {
            if (arg.StartsWith("--update-ready=")) {
                using (var ready = EventWaitHandle.OpenExisting(@"Local\LALC-update-" + arg.Substring(15))) {
                    ready.Set();
                    return 0;
                }
            }
        }
        return 1;
    }
}
'@
Add-Type -TypeDefinition $code -OutputAssembly $env:LALC_TEST_UPDATE_EXE -OutputType ConsoleApplication
'''
        compiler = tmp_path / "compile.ps1"
        compiler.write_text(helper, encoding="utf-8")
        subprocess.run([*powershell, "-File", str(compiler)], check=True,
                       env={**os.environ, "LALC_TEST_UPDATE_EXE": str(exe)}, timeout=30)
        assert exe.is_file()
    else:
        exe.write_bytes(b"invalid executable")
    harness = tmp_path / "launch.ps1"
    harness.write_text(r"""
param($installer, $payload, $target, [switch]$legacy)
function Start-Process($FilePath, $WorkingDirectory, $ArgumentList, [switch]$PassThru, $Verb) {
    # Launch only the local test fixture directly, without shell dialogs or elevation.
    $info = [Diagnostics.ProcessStartInfo]::new($FilePath, $ArgumentList)
    $info.WorkingDirectory = $WorkingDirectory
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    try {
        [Diagnostics.Process]::Start($info)
    } catch {
        $cause = $_.Exception.GetBaseException()
        if ($cause -is [ComponentModel.Win32Exception] -and $cause.NativeErrorCode -in @(193, 216)) {
            Write-Host 'INVALID_TEST_EXECUTABLE'
        }
        throw
    }
}
& $installer -Source $payload -Target $target -Legacy:$legacy
exit $LASTEXITCODE
""", encoding="utf-8")
    script = Path(__file__).parents[1] / "packaging/install-update.ps1"
    result = subprocess.run(
        [*powershell, "-File", str(harness), str(script), str(payload), str(target),
         *(["-Legacy"] if legacy else [])],
        cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, timeout=65,
    )
    assert result.returncode == (0 if ready else 1), (result.stdout, result.stderr)
    backups = list(tmp_path.glob(target.name + ".backup-*"))
    if ready:
        assert (target / "LALC.exe").read_bytes() == exe.read_bytes()
        assert old_exe.read_bytes() == exe.read_bytes()
        assert len(backups) == 1 and (backups[0] / old_exe.name).read_bytes() == b"previous program"
    else:
        assert b"INVALID_TEST_EXECUTABLE" in result.stdout, (result.stdout, result.stderr)
        assert b"previous installation has been restored" in result.stdout
        assert old_exe.read_bytes() == b"previous program" and not backups


@pytest.mark.skipif(sys.platform != "win32", reason="Windows directory sharing behavior")
@pytest.mark.parametrize("release", [True, False])
def test_staged_file_in_use(tmp_path, release):
    """用真实文件句柄阻止暂存目录改名，验证重试和超时恢复，无需提权。"""
    target = tmp_path / "old"
    payload = tmp_path / "package"
    target.mkdir()
    (payload / "_internal").mkdir(parents=True)
    for folder in (target, payload):
        (folder / "LALC.exe").write_text(folder.name)
        (folder / "build-info.json").write_text('{"version":"6.0.1"}')
    for name in ("LALC-console.exe", "install-update.ps1"):
        (payload / name).touch()

    harness = tmp_path / "lock.ps1"
    harness.write_text(r"""
param($installer, [int]$release)
function Copy-Item($LiteralPath, $Destination, [switch]$Recurse) {
    Microsoft.PowerShell.Management\Copy-Item @PSBoundParameters
    $global:held = [IO.File]::OpenRead((Join-Path $Destination 'LALC.exe'))
}
function Start-Sleep($Milliseconds) {
    if ($release) { $global:held.Dispose() }
    Microsoft.PowerShell.Utility\Start-Sleep -Milliseconds $Milliseconds
}
function Start-Process {
    # Signal readiness without launching an executable or prompting for UAC.
    $null = $ready.Set()
}
& $installer -Source "$PWD\package" -Target "$PWD\old"
exit $LASTEXITCODE
""", encoding="utf-8")
    script = Path(__file__).parents[1] / "packaging/install-update.ps1"
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(harness), str(script), str(int(release))],
        cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
    )
    assert result.returncode == (0 if release else 1), (result.stdout, result.stderr)
    backups = list(tmp_path.glob("old.backup-*"))
    if release:
        assert (target / "LALC.exe").read_text() == "package"
        assert len(backups) == 1 and (backups[0] / "LALC.exe").read_text() == "old"
        assert not list(tmp_path.glob(".lalc-update-*"))
    else:
        assert b"previous installation has been restored" in result.stdout
        assert (target / "LALC.exe").read_text() == "old" and not backups
