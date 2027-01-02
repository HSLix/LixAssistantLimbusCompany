"""镜牢商店「饰品自维护」时点与关闭选项的离线测试。从根目录运行 uv run --frozen pytest -q tests/test_shop_maintain.py。"""

import hashlib
import json
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1] / "packaging/default-resources"
FLOW = ROOT / "workflow"
MANIFEST = json.loads(next((FLOW / "manifests").glob("*.json")).read_text("utf8"))
PAGE = ROOT / "pages" / hashlib.sha256(b"mirror.py").hexdigest() / "page.py"

BUY = "sub_workflow.mirror_shop"
FUSE = "sub_workflow.mirror_shop_fuse"
MAINTAIN = "sub_workflow.mirror_sell_gift_maintain"
LEAVE = "step.mirror_shop_leave"


@pytest.fixture(scope="module")
def task():
    digest = MANIFEST["components"]["task.mirror"]["component_id"].split(":")[1]
    return runpy.run_path(str(FLOW / "components" / (digest + ".py")))


@pytest.mark.parametrize("settings, expected", [
<<<<<<< HEAD
    ({}, [BUY, FUSE, LEAVE]),
    ({"shop_fuse_gifts": False}, [BUY, LEAVE]),
    ({"shop_gift_maintain_timing": "unknown"}, [BUY, FUSE, LEAVE]),
    ({"shop_fuse_maintain_gifts": True}, [BUY, MAINTAIN, FUSE, LEAVE]),
    ({"shop_fuse_maintain_gifts": False}, [BUY, FUSE, MAINTAIN, LEAVE]),
=======
    ({}, [BUY, FUSE, MAINTAIN, LEAVE]),
>>>>>>> 6293b1de3d96b4ab01c589187d8183d903331324
    ({"shop_gift_maintain_timing": "after_fuse"}, [BUY, FUSE, MAINTAIN, LEAVE]),
    ({"shop_gift_maintain_timing": "before_fuse"}, [BUY, MAINTAIN, FUSE, LEAVE]),
    ({"shop_gift_maintain_timing": "off"}, [BUY, FUSE, LEAVE]),
    # 页面在关闭时也会写旧布尔键，不得因此回退到某个时点
    ({"shop_gift_maintain_timing": "off", "shop_fuse_maintain_gifts": False}, [BUY, FUSE, LEAVE]),
    ({"shop_gift_maintain_timing": "after_fuse", "shop_fuse_gifts": False}, [BUY, MAINTAIN, LEAVE]),
    ({"shop_gift_maintain_timing": "off", "shop_fuse_gifts": False}, [BUY, LEAVE]),
])
def test_shop_steps(task, settings, expected):
    calls = []

    def call(name, **_kwargs):
        calls.append(name)
        return {"completed": True, "closed": "closed"}

    ctx = SimpleNamespace(run_state=SimpleNamespace(settings={"mirror.settings": settings}),
                          call=call, log=lambda *_args, **_kwargs: None)
    task["_shop_steps"](ctx)
    assert calls == expected


@pytest.mark.parametrize("raw, legacy, expected", [
    ("off", None, "off"),
    ("off", True, "off"),
<<<<<<< HEAD
    (None, None, "off"),
    ("unknown", None, "off"),
=======
    (None, None, "after_fuse"),
>>>>>>> 6293b1de3d96b4ab01c589187d8183d903331324
    (None, True, "before_fuse"),
    ("unknown", False, "after_fuse"),
])
def test_page_restore(raw, legacy, expected):
    assert runpy.run_path(str(PAGE))["_restore_shop_maintain_timing"](raw, legacy) == expected
