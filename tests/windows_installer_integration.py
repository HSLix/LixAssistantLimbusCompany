"""Windows 更新安装与回滚集成测试，需在管理员终端中显式运行。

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
    import ctypes

    if not ctypes.windll.shell32.IsUserAnAdmin():
        pytest.skip("Installer test needs an elevated Windows test runner")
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
    script = Path(__file__).parents[1] / "packaging/install-update.ps1"
    result = subprocess.run([*powershell, "-File", str(script), "-Source", str(payload), "-Target", str(target),
                             *(["-Legacy"] if legacy else [])], cwd=tmp_path, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=65)
    assert result.returncode == (0 if ready else 1), (result.stdout, result.stderr)
    backups = list(tmp_path.glob(target.name + ".backup-*"))
    if ready:
        assert (target / "LALC.exe").read_bytes() == exe.read_bytes()
        assert old_exe.read_bytes() == exe.read_bytes()
        assert len(backups) == 1 and (backups[0] / old_exe.name).read_bytes() == b"previous program"
    else:
        assert old_exe.read_bytes() == b"previous program" and not backups
