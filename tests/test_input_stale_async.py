"""残留键（stale async key）自动解除的离线单测。

运行命令: python -m pytest tests/test_input_stale_async.py -q
"""

from __future__ import annotations

import types

import pytest

from lalc import windows_input

VK = 0xE7


class _FakeUser32:
    def __init__(self, async_down=(), sync_down=()):
        self.async_down = set(async_down)
        self.sync_down = set(sync_down)

    def GetAsyncKeyState(self, key: int) -> int:
        return -32768 if key in self.async_down else 0

    def GetKeyState(self, key: int) -> int:
        return -32768 if key in self.sync_down else 0


class _FakeUser32WithoutSync(_FakeUser32):
    GetKeyState = None


def _backend(async_down=(), sync_down=(), physical=(), idle=30.0, sync_known=True, hook_ready=True):
    """构造只剩输入查询的替身：断言全部落在判据本身，不碰真实系统调用。"""
    backend = windows_input.WindowsInputBackend.__new__(windows_input.WindowsInputBackend)
    backend.user32 = _FakeUser32(async_down, sync_down) if sync_known else _FakeUser32WithoutSync(async_down)
    backend._physical_keys = set(physical)
    backend._thread_id = 1234 if hook_ready else 0
    backend.idle_value = idle
    backend.released = []
    backend.key = lambda vk, up: backend.released.append((vk, up))
    backend.session_idle_seconds = lambda: backend.idle_value
    return backend


def test_stale_key_released_when_session_idle_enough():
    backend = _backend(async_down=[VK], idle=1.0)
    assert backend.any_pressed(), "会话刚动过，按真实按住处理"
    assert backend.released == []
    backend.idle_value = windows_input.STALE_ASYNC_SECONDS + 0.5
    assert backend.first_pressed_key() is None, "判定残留后不再阻塞输入闸"
    assert backend.released == [(VK, True)], "补发一次 KEYUP"
    assert not backend.any_pressed()
    assert backend.released == [(VK, True)], "残留期内不反复注入"


def test_physical_key_never_released():
    backend = _backend(async_down=[VK], physical=[VK], idle=300.0)
    assert backend.first_pressed_key() == VK, "钩子确认物理按下时永远阻塞"
    assert backend.released == []


@pytest.mark.parametrize("button", [0x01, 0x02, 0x04, 0x05, 0x06])
def test_held_mouse_button_blocks_until_released(button):
    backend = _backend(async_down=[button], idle=windows_input.STALE_ASYNC_SECONDS + 1)

    assert backend.any_pressed()
    assert backend.first_pressed_key() == button
    backend.user32.async_down.clear()
    assert not backend.any_pressed()
    assert backend.released == []


def test_short_idle_keeps_blocking():
    backend = _backend(async_down=[VK], idle=windows_input.STALE_ASYNC_SECONDS - 0.1)
    assert backend.first_pressed_key() == VK
    assert backend.released == []


def test_unknown_idle_keeps_blocking():
    backend = _backend(async_down=[VK], idle=None)
    assert backend.first_pressed_key() == VK
    assert backend.released == []


def test_synchronous_down_blocks_only_without_hook():
    backend = _backend(async_down=[VK], sync_down=[VK], hook_ready=False)
    assert backend.first_pressed_key() == VK, "钩子没跑起来时无法证明没按，保守阻塞"
    assert backend.released == []


def test_synchronous_down_ignored_when_hook_ready():
    backend = _backend(async_down=[VK], sync_down=[VK], hook_ready=True)
    assert backend.first_pressed_key() is None, "钩子未见物理按下即可判定残留"
    assert backend.released == [(VK, True)]


def test_oem_jump_never_blocks_but_is_released():
    backend = _backend(async_down=[windows_input.VK_OEM_JUMP])
    assert not backend.any_pressed(), "#344：未观察到的 OEM 键不阻塞其它键"
    assert backend.released == [(windows_input.VK_OEM_JUMP, True)]


def test_counter_resets_when_async_bit_clears():
    backend = _backend(async_down=[VK], idle=1.0)
    assert backend.first_pressed_key() == VK
    backend.user32.async_down.clear()
    assert backend.first_pressed_key() is None
    since, released = backend._stale_tracking()
    assert since == {} and released == set()
