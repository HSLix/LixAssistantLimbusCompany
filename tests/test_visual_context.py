"""覆盖工作流单结果、颜色、比例区域、等待与点击留证。

在仓库根目录运行 python -m pytest -q tests/test_visual_context.py
"""

from types import SimpleNamespace

import pytest

from lalc import RunContext
from lalc.recognition import checked_region, color_ratio, detect_template
from test_assets import entry, finish, screenshot, template, matching
from lalc.assets import AssetLibrary
from test_workflow_observability import make_service


def test_current_frame_and_click_evidence(tmp_path):
    """真实执行器下的快捷调用仍经过动作权限及证据保存。"""
    service, window, manifest = make_service(tmp_path, """
    frame = ctx.capture()
    w, h = frame["width"], frame["height"]
    hits = ctx.match_all("ui/claim")
    button = ctx.match("ui/claim")
    assert len(hits) == 2 and button == hits[0]
    assert ctx.match("ui/claim", region=(6/w, 4/h, 1, 1))["centerxy"] == (9, 6)
    assert ctx.match("ui/claim", region=(0, 4/h, 6/w, 1)) is None
    assert ctx.color_ratio("#E63C14", region=(0, 0, 6/w, 4/h)) == 1 / 24
    ctx.click(button)
    assert ctx.wait_for_appear("ui/claim", settle=0)
    assert ctx.wait_for_disappear(lambda: ctx.color_ratio("#FFFFFF") > 0, settle=0)
""")
    entry(tmp_path, "ui/claim")
    state = finish(service, service.start("steps.drive", {}, manifest_id=manifest))
    assert state["result"]["status"] == "success", str(state["result"].get("failure_message"))
    assert window.captures == 3
    trace = state["trace"]
    assert [e["observation"] for e in trace if e["event"] == "screenshot_saved"] == [1]
    click = next(e for e in trace if e.get("logical_name") == "control.click" and e["event"] == "trusted_action_started")
    assert click["debug_image"]["observation"] == 1
    assert click["inputs"]["centerxy"] == [3, 2]


def test_region_and_color():
    assert checked_region((0.1, 0.1, 0.9, 0.9), 13, 11) == dict(x=1, y=1, width=11, height=9)
    frame = bytes([0, 3, 255, 0, 0, 4, 255, 255])
    assert color_ratio(frame, (2, 1), "#FF0000", None, 3) == 0.5
    for region in [(0, 0, 0, 1), (-1, 0, 1, 1), (0, 0, 1, float("nan")), (0, 0, 1)]:
        with pytest.raises(ValueError):
            checked_region(region, 13, 11)
    for color, tolerance in [("#zzz", 0), ("#FFFFFF", -1), ("#FFFFFF", 256)]:
        with pytest.raises(ValueError):
            color_ratio(frame, (2, 1), color, None, tolerance)


def test_best_only_matches_sorted_results():
    image = screenshot()
    image[1, 2] = 0
    for threshold in (0, .9, 1):
        hits = detect_template(image, template(), threshold=threshold)
        assert detect_template(image, template(), threshold=threshold, best_only=True) == hits[:1]


def test_wait_budget_and_settle(monkeypatch):
    clock = [0.]
    waits = []
    captures = []

    def action(name, args):
        if name == "observe.wait":
            waits.append(args["seconds"])
            clock[0] += args["seconds"]
        else:
            assert name == "observe.capture_screen" and not args["save"]
            captures.append(clock[0])

    monkeypatch.setattr("lalc.run_context.time", SimpleNamespace(monotonic=lambda: clock[0]))
    ctx = RunContext(SimpleNamespace(trusted_action=action))
    assert ctx.wait_for_appear(lambda: len(captures) == 2)
    assert waits == [.15, .5]
    assert ctx.wait_for_disappear(lambda: False, settle=.25)
    assert waits[-1] == .25
    waits.clear()
    assert not ctx.wait_for_disappear(lambda: True, timeout=.2)
    assert waits == pytest.approx([.15, .05])
    assert ctx.wait_for_appear(lambda: True, timeout=0, settle=0)
    assert len(waits) == 2
    for params in [dict(interval=0), dict(timeout=-1), dict(settle=float("inf"))]:
        with pytest.raises(ValueError):
            ctx.wait_for_appear("foo", **params)


def test_global_best_across_templates(tmp_path):
    """最佳结果应跨模板按分数选取，同分保持原排序。"""
    first = template()
    first[0, 0, 0] += 5
    entry(tmp_path, "ui/claim", first)
    entry(tmp_path, "ui/claim", template())
    library = AssetLibrary(tmp_path)
    hits, _ = matching(library)
    best, _ = matching(library, best_only=True)
    assert len(hits) == 2 and best == hits[:1]
