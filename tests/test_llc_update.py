"""零协安装、校验与失败回滚。在项目根目录运行 uv run --frozen pytest -q tests/test_llc_update.py。"""

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest

from lalc import llc_update as llc


def archive(extra=None):
    out = BytesIO()
    with ZipFile(out, "w") as z:
        z.writestr(llc.PREFIX + "Info/version.json", '{"version": 2027010101}')
        z.writestr(llc.PREFIX + "story.json", "{}")
        if extra:
            z.writestr(extra, "bad")
    return out.getvalue()


@pytest.fixture
def pack(tmp_path, monkeypatch):
    root = llc.config_path(tmp_path).parent / llc.CHINESE
    (root / "Info").mkdir(parents=True)
    (root / "Info/version.json").write_text('{"version": 2026120302}')
    (root / "Font").mkdir()
    (root / "Font/custom.ttf").write_bytes(b"user")
    (root.parent / "config.json").write_text("untouched")
    monkeypatch.setattr(llc, "busy", lambda: False)
    return root


def test_install_keeps_custom_files(tmp_path, pack):
    assert llc.install(tmp_path, 2026120302, 2027010101, archive())
    assert llc.installed(tmp_path) == 2027010101
    assert (pack / "Font/custom.ttf").read_bytes() == b"user"
    assert (pack.parent / "config.json").read_text() == "untouched"


@pytest.mark.parametrize("name", ["../x.json", "x.exe", "Font/evil.json", "story.JSON", "CON.json"])
def test_reject_unexpected_files(tmp_path, pack, name):
    with pytest.raises(ValueError):
        llc.install(tmp_path, 2026120302, 2027010101, archive(llc.PREFIX + name))
    assert llc.installed(tmp_path) == 2026120302


def test_restore_previous_on_swap_failure(tmp_path, pack, monkeypatch):
    original = Path.rename

    def rename(path, dest):
        if path.name.startswith(".lalc-stage-"):
            raise PermissionError("locked")
        return original(path, dest)

    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(PermissionError):
        llc.install(tmp_path, 2026120302, 2027010101, archive())
    assert llc.installed(tmp_path) == 2026120302


def test_defer_while_game_running(tmp_path, pack, monkeypatch):
    monkeypatch.setattr(llc, "busy", lambda: True)
    monkeypatch.setattr(llc, "release", lambda _: {"tag_name": "2027010101"})
    assert llc.update(tmp_path) == ("deferred", 2027010101)


def test_fail_closed_on_bad_digest(monkeypatch):
    monkeypatch.setattr(llc, "urlopen", lambda *a, **kw: BytesIO(b"bad"))
    name = "LimbusLocalize_2027010101.zip"
    url = f"https://github.com/{llc.REPO}/{llc.REPO}/releases/download/2027010101/{name}"
    with pytest.raises(ValueError, match="SHA-256"):
        llc.download({"assets": [dict(name=name, size=3, browser_download_url=url)]}, 2027010101)
