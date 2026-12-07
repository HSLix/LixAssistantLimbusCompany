"""覆盖日志双向分页、快照尾行、筛选定位、延迟图片和动作标注。

从项目根目录运行：
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_run_logs.py
"""

import json
import time
from threading import Event

import pytest

from lalc.run_logs import image_path, lines, read_page, snapshot


def write_logs(root, count=2000):
    path = root / 'traces' / '1.jsonl'
    path.parent.mkdir(exist_ok=True)
    records = [dict(event='component_log', sequence=i + 1, level='info', logical_name='steps.example',
                    recorded_at=f'2026-11-06T12:{i // 60:02}:{i % 60:02}Z',
                    message=f'中文日志 {i} ' + 'x' * (i % 127)) for i in range(count)]
    path.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in records), encoding="utf-8")
    return path, records


def test_component_timing_rankings_sort_before_rounding_and_format_long_durations():
    from lalc.run_logs import component_timing_text

    text = component_timing_text({"steps.a": (1, 3_723_004_000_000), "steps.b": (3, 6_000_000_000_000),
                                  "steps.c": (1, 999_600_000), "steps.d": (1, 1_000_100_000)})
    average, total = text.split("按总耗时降序")
    assert average.index("steps.a") < average.index("steps.b")
    assert total.index("steps.b") < total.index("steps.a")
    assert average.index("steps.d") < average.index("steps.c")
    assert "steps.c · 1次 · 总耗时 1秒000毫秒 · 平均耗时 1秒000毫秒" in text
    assert "总耗时 1时2分3秒004毫秒 · 平均耗时 1时2分3秒004毫秒" in text
    assert "总耗时 1时40分0秒000毫秒 · 平均耗时 33分20秒000毫秒" in text


def test_chunk_boundaries_and_reverse_forward_agree(tmp_path):
    path, records = write_logs(tmp_path)
    end = path.stat().st_size
    forward = list(lines(path, 0, end, False, Event()))
    backward = list(lines(path, 0, end, True, Event()))
    assert backward == forward[::-1]
    assert [json.loads(raw) for _, _, raw in forward] == records
    boundary = snapshot(tmp_path, 1)
    newest = read_page(tmp_path, 1, boundary)['rows']
    assert [r['record']['sequence'] for r in newest] == list(range(2000, 1940, -1))
    older = read_page(tmp_path, 1, boundary, end=newest[-1]['offset'])['rows']
    assert older[0]['record']['sequence'] == 1940
    newer = read_page(tmp_path, 1, boundary, start=older[0]['end'], reverse=False)['rows']
    assert [r['offset'] for r in newer] == [r['offset'] for r in newest]


def test_snapshot_ignores_partial_tail_and_retains_old_boundary(tmp_path):
    path, _ = write_logs(tmp_path, 2)
    old = snapshot(tmp_path, 1)
    with path.open('ab') as stream:
        stream.write(b'{"event":"component_log", "level":"info", "message":"new"')
    partial = snapshot(tmp_path, 1)
    assert partial[2] == old[2]
    assert len(read_page(tmp_path, 1, partial)['rows']) == 2
    with path.open('ab') as stream:
        stream.write(b'}\n')
    current = snapshot(tmp_path, 1)
    assert len(read_page(tmp_path, 1, old)['rows']) == 2
    added = read_page(tmp_path, 1, current, start=old[2])['rows']
    assert [r['text'] for r in added] == ['new']
    path.write_text('', encoding="utf-8")
    with pytest.raises(ValueError, match='truncated'):
        read_page(tmp_path, 1, current)


def test_full_text_filters_and_damaged_records(tmp_path):
    path, _ = write_logs(tmp_path, 2)
    action = dict(event='trusted_action_returned', logical_name='observe.ocr', inputs={},
                  return_value={'items': [{'text': 'buried result'}]})
    with path.open('a', encoding="utf-8") as stream:
        stream.write('{broken}\n' + json.dumps(action) + '\n')
    boundary = snapshot(tmp_path, 1)
    assert len(read_page(tmp_path, 1, boundary)['rows']) == 2
    result = read_page(tmp_path, 1, boundary, levels=('debug',), keyword='BURIED')
    assert len(result['rows']) == 1 and result['damaged'] == 1
    assert not read_page(tmp_path, 1, boundary, keyword='absent')['rows']
    assert len(read_page(tmp_path, 1, boundary, keyword='STEPS.EXAMPLE')['rows']) == 2


def test_image_evidence_stays_in_run_and_dimensions_are_reserved(tmp_path):
    from PIL import Image
    path, _ = write_logs(tmp_path, 1)
    folder = tmp_path / 'evidence' / '1'
    folder.mkdir(parents=True)
    Image.new('RGB', (160, 90)).save(folder / '1.png')
    image_record = dict(event='component_log', level='info', message='image', evidence_id='1/1')
    with path.open('a', encoding="utf-8") as stream:
        stream.write(json.dumps(image_record) + '\n')
    rows = read_page(tmp_path, 1, snapshot(tmp_path, 1), images=True)['rows']
    assert len(rows) == 1 and rows[0]['dimensions'] == (160, 90)
    assert image_path(tmp_path, 1, {'logical_name': 'observe.capture_screen',
                                   'return_value': {'evidence_id': '1/1'}}) == folder / '1.png'
    assert image_path(tmp_path, 1, {'evidence_id': '2/1'}) is None
    assert image_path(tmp_path, 1, {'evidence_path': '/etc/passwd'}) is None
    (folder / '1.png').unlink()
    (folder / '1.png').symlink_to(path)
    assert image_path(tmp_path, 1, image_record) is None


@pytest.fixture
def log_page(tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication
    from lalc.run_log_gui import RunLogPage
    app = QApplication.instance() or QApplication([])
    path, _ = write_logs(tmp_path, 320)
    page = RunLogPage(tmp_path)
    page.resize(1100, 700)
    page.show()
    def until(predicate):
        end = time.monotonic() + 8
        while not predicate() and time.monotonic() < end:
            app.processEvents()
            time.sleep(.005)
        assert predicate()
    until(lambda: bool(page.model.rows) and not page.loading)
    yield app, page, path, until
    page.invalidate()
    page.close()
    app.processEvents()


def test_selection_checks_for_updates_without_moving_view(log_page):
    app, page, path, until = log_page
    original = page.model.rows[0]['record']['sequence']
    with path.open('a', encoding="utf-8") as stream:
        stream.write(json.dumps(dict(event='component_log', level='info', message='new', sequence=321)) + '\n')
    app.processEvents()
    assert not page.new_logs.isVisible()
    assert page.model.rows[0]['record']['sequence'] == original
    page.select_run(page.runs.item(0))
    until(lambda: page.new_logs.isVisible())
    assert page.model.rows[0]['record']['sequence'] == original
    page.accept_new()
    until(lambda: not page.loading and page.model.rows[0]['text'] == 'new')
    assert page.view.verticalScrollBar().value() == 0


def test_auto_open_shows_loading_then_rows_before_manifest_details(log_page, monkeypatch):
    """首屏显示加载状态，版本读取变慢或切换失败时仍能正确更新右侧。"""
    from threading import Event
    import lalc.run_log_gui as gui

    _, _, path, until = log_page
    second = path.with_name('2.jsonl')
    second.write_text(json.dumps(dict(event='component_log', level='info', message='older',
                                      recorded_at='2026-11-01T12:00:00Z')) + '\n', encoding='utf-8')
    reading_page, reading_manifest = Event(), Event()
    release_page, release_manifest = Event(), Event()

    def read(root, identity, boundary, **options):
        if identity == 2:
            raise ValueError('test read failure')
        reading_page.set()
        assert release_page.wait(5)
        return read_page(root, identity, boundary, **options)

    def manifest(*args, **kwargs):
        reading_manifest.set()
        assert release_manifest.wait(5)
        return 'old version', None

    monkeypatch.setattr(gui, 'read_page', read)
    monkeypatch.setattr(gui, 'run_manifest_ids', manifest)
    page = gui.RunLogPage(path.parent.parent)
    page.resize(1100, 700)
    page.show()
    try:
        until(reading_page.is_set)
        assert page.selected_key == 1 and page.loading_ring.isVisible()
        assert page.loading_label.isVisible() and not page.model.rows and not reading_manifest.is_set()
        release_page.set()
        until(reading_manifest.is_set)
        assert len(page.model.rows) == 40 and not page.loading_ring.isVisible()
        assert not page.copy_details.isEnabled()

        page.select_run(page.runs.item(1))
        until(lambda: not page.loading)
        assert page.selected_key == 2 and not page.model.rows
        assert not page.loading_ring.isVisible() and 'test read failure' in page.status.text()
        release_manifest.set()
        until(lambda: not page.tasks)
        assert 'old version' not in page.run_metadata.text()
    finally:
        release_page.set()
        release_manifest.set()
        page.invalidate()
        page.close()


def test_manifest_header_updates_when_run_finishes_without_a_visible_log_row(log_page):
    _, page, path, until = log_page
    start = {'event': 'run_started', 'base_manifest_id': 'base-version'}
    path.write_text(json.dumps(start) + '\n' + path.read_text(encoding='utf-8'), encoding='utf-8')
    page.boundary = None
    page.select_run(page.runs.item(0))
    until(lambda: 'Based on Manifest: base-version' in page.run_metadata.text() and not page.loading)
    assert 'Final Manifest' not in page.run_metadata.text()
    with path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps({'event': 'run_finished', 'working_manifest_id': 'final-version'}) + '\n')
    page.select_run(page.runs.item(0))
    until(lambda: 'Final Manifest: final-version' in page.run_metadata.text() and not page.loading)
    assert not page.new_logs.isVisible()


def test_wheel_step_stays_small_with_tall_logs(log_page):
    """长日志改变行高后，普通滚轮仍按小像素步长滚动。"""
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    app, page, _, _ = log_page
    for row in page.model.rows:
        row.update(text='detail\n' * 80, expanded=True)
    page.view.doItemsLayout()
    app.processEvents()
    bar = page.view.verticalScrollBar()
    assert bar.singleStep() == 20
    bar.setValue(0)
    event = QWheelEvent(QPointF(20, 20), QPointF(20, 20), QPoint(), QPoint(0, -120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    app.sendEvent(page.view.viewport(), event)
    assert 0 < bar.value() <= 120


def test_filter_retains_anchor_and_collapsed_text_is_searchable(log_page):
    app, page, path, until = log_page
    index = page.model.index(20)
    page.view.scrollTo(index, page.view.ScrollHint.PositionAtTop)
    app.processEvents()
    anchor = page.anchor()
    page.search.setText('中文日志')
    until(lambda: not page.debounce.isActive() and not page.loading)
    app.processEvents()
    assert page.anchor()[0] == anchor[0]
    row = page.model.rows[0]
    row['text'] = 'first\nsecond\nthird\nburied result'
    _, collapsed, toggle, _ = page.delegate.geometry(row, 500, page.font())
    assert toggle
    row['expanded'] = True
    _, expanded, _, _ = page.delegate.geometry(row, 500, page.font())
    assert expanded > collapsed


@pytest.mark.parametrize('return_to_results', [True, False])
def test_view_nearby_uses_clicked_result_and_keeps_one_return_point(log_page, return_to_results):
    """从真实搜索结果鼠标跳转，覆盖一次返回和原地关闭。"""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QStyleOptionViewItem

    app, page, _, until = log_page
    page.search.setText('中文日志 31')
    until(lambda: not page.debounce.isActive() and not page.loading)
    anchor = page.anchor()
    index = page.model.index(5)
    offset = page.model.rows[index.row()]['offset']
    assert offset != anchor[0]
    option = QStyleOptionViewItem()
    option.initFrom(page.view)
    option.rect = page.view.visualRect(index)
    assert page.view.viewport().rect().contains(option.rect.center())
    levels = page.options()['levels']
    QTest.mouseClick(page.view.viewport(), Qt.MouseButton.LeftButton,
                     pos=page.delegate.nearby_rect(option).center().toPoint())

    until(lambda: not page.loading)
    assert page.search.text() == ''
    assert page.options()['levels'] == levels
    assert not page.only_images.isChecked()
    assert page.return_bar.isVisible()
    assert page.return_keyword.text() == '“中文日志 31”'
    assert page.context_offset == offset
    assert any('中文日志 31' not in row['text'] for row in page.model.rows)
    target = next(i for i, row in enumerate(page.model.rows) if row['offset'] == offset)
    center = page.view.visualRect(page.model.index(target)).center().y()
    assert abs(center - page.view.viewport().rect().center().y()) <= 2

    if return_to_results:
        page.levels['debug'].setChecked(True)
        QTest.mouseClick(page.return_bar.layout().itemAt(0).widget(), Qt.MouseButton.LeftButton)
        until(lambda: not page.loading)
        assert page.search.text() == '中文日志 31'
        assert 'debug' in page.display_options['levels']
        assert page.anchor() == anchor
        assert page.model.rows[page.view.currentIndex().row()]['offset'] == offset
        assert page.context_offset is None
        assert page.nearby_focus == offset
    else:
        context_anchor = page.anchor()
        QTest.mouseClick(page.return_bar.layout().itemAt(2).widget(), Qt.MouseButton.LeftButton)
        app.processEvents()
        assert page.search.text() == ''
        assert page.anchor() == context_anchor
        assert page.context_offset == offset

    assert page.search_return is None
    assert not page.return_bar.isVisible()

    if return_to_results:
        QTest.keyClick(page.view, Qt.Key.Key_Return)
        until(lambda: not page.loading)
        assert page.context_offset == offset and page.return_bar.isVisible()
        page.search.setText('新搜索')
        assert page.search_return is None
        assert not page.return_bar.isVisible()


def test_view_nearby_keeps_images_only_and_log_levels(log_page):
    from PIL import Image

    _, page, path, until = log_page
    image = path.parent.parent / 'evidence' / '1' / '1.png'
    image.parent.mkdir(parents=True)
    Image.new('RGB', (64, 1)).save(image)
    with path.open('a', encoding='utf-8') as stream:
        for level, message, evidence_id in (
            ('info', 'before', '1/1'), ('info', 'needle', '1/1'), ('info', 'text only', None),
            ('debug', 'debug image', '1/1'), ('info', 'after', '1/1'),
        ):
            stream.write(json.dumps(dict(event='component_log', level=level, message=message,
                                         evidence_id=evidence_id)) + '\n')
    page.select_run(page.runs.item(0))
    until(lambda: page.new_logs.isVisible())
    page.accept_new()
    until(lambda: not page.loading)
    page.only_images.setChecked(True)
    page.search.setText('needle')
    until(lambda: not page.debounce.isActive() and not page.loading)
    assert [row['text'] for row in page.model.rows] == ['needle']

    page.show_nearby(page.model.index(0))
    until(lambda: not page.loading)
    assert page.only_images.isChecked()
    assert [row['text'] for row in page.model.rows] == ['after', 'needle', 'before']


def test_search_debounces_cancels_and_publishes_each_direction(log_page, monkeypatch):
    """首条命中不等两侧扫描完成，继续输入后旧批次不能替换可见结果。"""
    import lalc.run_log_gui as gui

    _, page, _, until = log_page
    page.view.scrollTo(page.model.index(20), page.view.ScrollHint.PositionAtTop)
    origin = page.anchor()
    older_batch, newer_batch, release = Event(), Event(), Event()
    started = []

    def read(root, identity, boundary, **options):
        if options['keyword'] == '中文日志':
            started.append(time.monotonic())
            if options['limit'] > 1 and options.get('reverse', True):
                older_batch.set()
                assert release.wait(5)
            if options['limit'] > 1 and not options.get('reverse', True):
                newer_batch.set()
                assert release.wait(5)
        return read_page(root, identity, boundary, **options)

    monkeypatch.setattr(gui, 'read_page', read)
    try:
        page.search.setText('中文')
        assert page.debounce.isActive()
        page.search.setText('中文日志')
        typed = time.monotonic()
        until(lambda: older_batch.is_set() and newer_batch.is_set())
        assert started[0] - typed >= .98
        assert page.loading
        rows = page.model.rows[:]
        assert len(rows) == 3
        assert [row['offset'] for row in rows] == sorted((row['offset'] for row in rows), reverse=True)
        assert rows[1]['offset'] == origin[0]

        old_search = page.cancelled
        page.search.setText('no match')
        assert old_search.is_set() and page.debounce.isActive()
        release.set()
        until(lambda: not page.tasks)
        assert page.debounce.isActive()
        assert page.model.rows == rows and page.display_options['keyword'] == '中文日志'
        until(lambda: not page.debounce.isActive() and not page.loading)
        assert not page.model.rows and 'No matching logs' in page.status.text()
    finally:
        release.set()


def test_highlight_ranges_follow_casefold_and_qt_offsets():
    from lalc.run_log_gui import log_highlights

    matches = log_highlights('🙂Straße SS', 'SS')
    assert [(part.start, part.length) for part in matches] == [(6, 1), (9, 2)]
    assert log_highlights('🙂Straße SS', 'SS', visible=6) == []


def test_annotation_interface_scales_without_changing_original(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter
    from lalc.image_annotations import action_annotations, paint_annotations
    image = QImage(200, 100, QImage.Format.Format_RGB32)
    image.fill(0xffffff)
    original = image.copy()
    painter = QPainter(image)
    annotations = action_annotations({'logical_name': 'control.click', 'inputs': {'centerxy': [50, 25]}})
    paint_annotations(painter, QRectF(0, 0, 200, 100), (100, 50), annotations)
    painter.end()
    assert image.pixelColor(100, 50).red() > image.pixelColor(100, 50).green()
    assert original.pixelColor(100, 50).name() == '#ffffff'


def test_browsing_evicts_old_pages_and_can_read_them_again(log_page):
    app, page, path, until = log_page
    assert [row['record']['sequence'] for row in page.model.rows] == list(range(320, 280, -1))
    page.view.doItemsLayout()
    page.view.scrollToBottom()
    until(lambda: not page.loading)
    assert [row['record']['sequence'] for row in page.model.rows] == list(range(300, 260, -1))
    while not page.older_done:
        page.loading = True
        page.view.scrollToBottom()
        page.more(True)
        until(lambda: not page.loading)
        assert len(page.model.rows) <= 40
    assert len(page.model.rows) == 40
    assert page.model.rows[-1]['record']['sequence'] == 1
    assert not page.newer_done
    page.view.scrollToTop()
    until(lambda: not page.loading)
    assert [row['record']['sequence'] for row in page.model.rows] == list(range(60, 20, -1))


def test_browsing_can_advance_when_entire_window_fits(log_page):
    """所有条目都可见时，继续滚动仍可向两个方向移动窗口。"""
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent

    app, page, _, until = log_page
    page.resize(1100, 4200)
    app.processEvents()
    assert page.view.verticalScrollBar().maximum() == 0
    for delta, expected in [(-120, 319), (120, 320)]:
        event = QWheelEvent(QPointF(20, 20), QPointF(20, 20), QPoint(), QPoint(0, delta),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        app.sendEvent(page.view.viewport(), event)
        until(lambda: not page.loading)
        assert len(page.model.rows) == 40
        assert page.model.rows[0]['record']['sequence'] == expected


@pytest.mark.parametrize('older', [True, False])
def test_paging_preserves_latest_position_even_at_eviction_edge(log_page, monkeypatch, older):
    """补页期间继续滚向远端，返回时仍保留最新阅读行及像素偏移。"""
    app, page, _, _ = log_page
    rows = read_page(page.read_root, page.run_id, page.boundary, limit=320)['rows']
    page.loading = True
    page.model.replace(rows[:40] if older else rows[-40:])
    page.view.doItemsLayout()
    page.view.scrollTo(page.model.index(30 if older else 2), page.view.ScrollHint.PositionAtTop)
    app.processEvents()
    pending = []
    monkeypatch.setattr(page, 'submit', lambda operation, done, **_: pending.append((operation, done)))
    page.more(older)
    page.view.scrollTo(page.model.index(2 if older else 30), page.view.ScrollHint.PositionAtTop)
    bar = page.view.verticalScrollBar()
    bar.setValue(bar.value() + 17)
    anchor = page.anchor()
    operation, done = pending.pop()
    done(operation())
    app.processEvents()
    assert page.anchor() == anchor
    assert len(page.model.rows) == 40
    assert not pending
    assert not (page.older_done if older else page.newer_done)


def test_warning_then_info_and_small_scroll_keeps_reading_position(log_page):
    """稀疏 Warning 扩大到 Info 后，小幅滚动补页仍停在 Warning 附近。"""
    app, page, path, until = log_page
    records = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
    for record in records:
        if record['sequence'] in (80, 200):
            record['level'] = 'warning'
    path.write_text(''.join(json.dumps(record, ensure_ascii=False) + '\n' for record in records), encoding='utf-8')
    page.boundary = snapshot(page.read_root, page.run_id)
    for level, check in page.levels.items():
        check.setChecked(level == 'warning')
    until(lambda: not page.debounce.isActive() and not page.loading)
    assert page.model.rows[0]['record']['sequence'] == 200
    page.levels['info'].setChecked(True)
    until(lambda: not page.debounce.isActive() and not page.loading)
    for _ in range(6):
        bar = page.view.verticalScrollBar()
        bar.setValue(bar.value() + 20)
        anchor = page.anchor()
        until(lambda: not page.loading)
        app.processEvents()
        assert page.anchor() == anchor


def test_restore_does_not_trigger_paging_or_leave_deferred_movement(log_page, monkeypatch):
    """程序恢复位置不触发补页，也不在后续事件循环覆盖用户滚动。"""
    app, page, _, _ = log_page
    page.newer_done = False
    calls = []
    monkeypatch.setattr(page, 'more', lambda older: calls.append(older))
    row = page.model.rows[0]
    page.restore((row['offset'], row['end'], -20))
    bar = page.view.verticalScrollBar()
    bar.setValue(200)
    anchor = page.anchor()
    app.processEvents()
    assert not calls
    assert page.anchor() == anchor


def test_resize_keeps_reading_anchor(log_page):
    """同步位置恢复仍兼容窗口宽度变化引起的正文重新折行。"""
    app, page, _, _ = log_page
    page.view.scrollTo(page.model.index(20), page.view.ScrollHint.PositionAtTop)
    bar = page.view.verticalScrollBar()
    bar.setValue(bar.value() + 17)
    anchor = page.anchor()
    page.resize(900, 600)
    app.processEvents()
    assert page.anchor() == anchor


def test_decoding_image_does_not_change_reserved_row_height(log_page):
    from PIL import Image
    app, page, path, until = log_page
    image = path.parent.parent / 'evidence' / '1' / '1.png'
    image.parent.mkdir(parents=True)
    Image.new('RGB', (640, 360)).save(image)
    row = page.model.rows[0]
    row['image'], row['dimensions'] = image, (640, 360)
    page.model.replace([row])
    _, text, toggle, height = page.delegate.geometry(row, 800, page.font())
    page.request_image(row)
    until(lambda: str(image) in page.images)
    assert page.delegate.geometry(row, 800, page.font())[1:] == (text, toggle, height)


def test_matching_annotation_numbers_follow_return_order():
    from lalc.image_annotations import action_annotations
    record = {'logical_name': 'observe.match_asset', 'return_value': [
        dict(x=30, y=20, width=12, height=8, score=.98),
        dict(x=2, y=1, width=12, height=8, score=.91)]}
    annotations = action_annotations(record)
    assert [(item['number'], item['x']) for item in annotations] == [(1, 30), (2, 2)]
    assert action_annotations({'logical_name': 'control.drag', 'inputs': {
        'x': 1, 'y': 2, 'end_x': 20, 'end_y': 30}})[0]['kind'] == 'arrow'


def test_ocr_annotation_uses_only_text_boxes_from_its_record():
    from lalc.image_annotations import action_annotations

    record = {'logical_name': 'observe.ocr', 'return_value': {'items': [
        {'text': 'Connecting', 'box': {'x': 100, 'y': 10, 'width': 90, 'height': 20}},
    ]}}
    assert action_annotations(record) == [
        {'kind': 'box', 'text': 'Connecting', 'x': 100, 'y': 10, 'width': 90, 'height': 20},
    ]
    assert action_annotations({**record, 'return_value': {'items': []}}) == []


def test_image_resource_failure_finishes_as_unavailable(log_page, monkeypatch):
    """解码资源不足不能让占位一直停在加载中。"""
    import lalc.run_log_gui as gui
    app, page, path, until = log_page
    row = {**page.model.rows[0], 'image': path.parent / 'missing.png'}
    def unavailable(*_):
        raise MemoryError('test memory shortage')
    monkeypatch.setattr(gui, 'image_preview', unavailable)
    page.request_image(row)
    until(lambda: str(row['image']) in page.images)
    assert page.images[str(row['image'])] is None
    assert str(row['image']) not in page.pending_images


def test_collapsing_partially_visible_long_entry_keeps_entry_visible(log_page):
    app, page, path, until = log_page
    row = page.model.rows[0]
    row['text'], row['expanded'] = 'detail\n' * 200, True
    page.model.replace(page.model.rows[:])
    app.processEvents()
    page.view.verticalScrollBar().setValue(1200)
    app.processEvents()
    assert page.anchor()[0] == row['offset']
    page.toggle_details(page.model.index(0))
    app.processEvents()
    assert page.anchor()[0] == row['offset']


@pytest.mark.parametrize('text', [
    'VISIBLE ONE\nVISIBLE TWO\nVISIBLE THREE\nHIDDEN FOUR\nHIDDEN FIVE',
    'VISIBLE ' * 100,
], ids=['explicit-newlines', 'automatic-wrap'])
def test_collapsed_paint_matches_first_three_expanded_lines(log_page, text):
    """比较真实绘制像素，隐藏内容不得重叠到前三行；覆盖换行与自动折行。"""
    from math import ceil
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QStyleOptionViewItem
    app, page, path, until = log_page
    row = {**page.model.rows[0], 'text': text, 'image': None, 'expanded': True}
    page.model.replace([row])
    option = QStyleOptionViewItem()
    option.initFrom(page.view)
    option.font = page.font()

    def painted():
        _, height, _, _ = page.delegate.geometry(row, 500, option.font)
        option.rect = QRect(0, 0, 500, ceil(height) + 100)
        image = QImage(option.rect.size(), QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.white)
        painter = QPainter(image)
        page.delegate.paint(painter, option, page.model.index(0))
        painter.end()
        return image

    expanded = painted()
    page.toggle_details(page.model.index(0))
    _, visible_height, toggle, _ = page.delegate.geometry(row, 500, option.font)
    assert toggle and not row['expanded']
    body = QRect(12, 32, 476, ceil(visible_height))
    assert painted().copy(body) == expanded.copy(body)
    collapsed = painted().copy(body)
    page.display_options['keyword'] = 'HIDDEN' if '\n' in text else 'VISIBLE'
    assert (painted().copy(body) == collapsed) == ('\n' in text)
    page.toggle_details(page.model.index(0))
    assert row['expanded']
    assert painted() != expanded
    page.display_options['keyword'] = ''
    assert painted() == expanded
    page.toggle_details(page.model.index(0))
    assert painted().copy(body) == expanded.copy(body)


@pytest.mark.parametrize('value,expected', [
    ('2026-11-07T12:34:56.789', '2026-11-07 12:34:56'),
    (None, '—'), ('invalid', '—'),
])
def test_log_time_displays_seconds_without_inventing_missing_time(value, expected):
    from lalc.run_log_gui import log_time
    assert log_time(value) == expected


@pytest.mark.parametrize('level', ['info', 'warning', 'error', 'debug'])
def test_log_delegate_paints_shared_level_background(log_page, level):
    """检查实际绘制的色块像素；四个等级均复用运行窗口配色。"""
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QStyleOptionViewItem
    import lalc.run_log_gui as gui
    app, page, path, until = log_page
    row = {**page.model.rows[0], 'level': level, 'image': None}
    page.model.replace([row])
    option = QStyleOptionViewItem()
    option.initFrom(page.view)
    option.font = page.font()
    option.rect = QRect(0, 0, 800, 160)
    image = QImage(option.rect.size(), QImage.Format.Format_RGB32)
    image.fill(QColor('white'))
    painter = QPainter(image)
    try:
        page.delegate.paint(painter, option, page.model.index(0))
    finally:
        painter.end()
    background, foreground = gui.log_colors(level)
    assert image.pixelColor(6, 6) == QColor(background)
    assert QColor(background) != QColor(foreground)


@pytest.mark.parametrize("expanded", [False, True])
def test_log_copy_click_and_keyboard_include_complete_text(log_page, expanded):
    """鼠标复制及快捷键复制保留完整正文和标题，不受折叠影响。"""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QKeySequence
    from PySide6.QtTest import QTest
    from lalc.run_log_gui import log_time
    app, page, path, until = log_page
    row = {**page.model.rows[0], "text": "参数\n中文正文\n第三行\n完整 traceback 最后一行", "expanded": expanded}
    page.model.replace([row])
    app.processEvents()
    index = page.model.index(0)
    rect = page.view.visualRect(index)
    record = row["record"]
    expected = f"{log_time(record.get('recorded_at'))}  [{row['level'].upper()}]  {record.get('logical_name', '')}\n" + row["text"]
    app.clipboard().clear()
    QTest.mouseClick(page.view.viewport(), Qt.MouseButton.LeftButton,
                     pos=QPoint(rect.right() - 50, rect.top() + 18))
    assert app.clipboard().text() == expected
    assert row["expanded"] is expanded
    app.clipboard().clear()
    page.view.setCurrentIndex(index)
    page.view.setFocus()
    app.processEvents()
    QTest.keySequence(page.view, QKeySequence(QKeySequence.StandardKey.Copy))
    assert app.clipboard().text() == expected
    page.copy_log(page.model.index(-1))
    assert app.clipboard().text() == expected
