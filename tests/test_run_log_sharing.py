"""覆盖运行日志 ZIP、局部分卷、隔离导入、安全检查及列表分批加载。

从项目根目录运行：
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_run_log_sharing.py
"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import random
import stat
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from lalc.application import ApplicationService
from lalc.data_maintenance import DataMaintenance
from lalc.file_content import file_operation
from lalc.run_log_sharing import (AI_REPAIR_SUMMARY, export_log, export_log_parts, import_log, import_logs,
                                  list_logs, save_log_archive)
from lalc.run_logs import read_page, snapshot
from test_run_logs import write_logs, log_page


def package(root, destination):
    path, _ = write_logs(root, 2)
    image = root / 'evidence/1/1.png'
    image.parent.mkdir(parents=True)
    Image.new('RGB', (20, 10)).save(image)
    with path.open('a', encoding="utf-8") as stream:
        stream.write(json.dumps(dict(event='component_log', level='info', message='image',
                                    evidence_id='1/1', recorded_at='2026-11-06T12:00:02Z')) + '\n')
    boundary = snapshot(root, 1)
    with path.open('a', encoding="utf-8") as stream:
        stream.write('{"message":"partial')
    export_log(root, 1, destination, boundary)
    return path


def test_roundtrip_snapshot_images_and_same_number(tmp_path):
    root = tmp_path / 'source'
    root.mkdir()
    archive = tmp_path / 'log.zip'
    package(root, archive)
    if os.name != 'nt':
        assert stat.S_IMODE(archive.stat().st_mode) == stat.S_IMODE((root / 'traces/1.jsonl').stat().st_mode)
    target = tmp_path / 'target'
    target.mkdir()
    write_logs(target, 1)
    first, second = import_log(target, archive), import_log(target, archive)
    assert first != second
    entries = list_logs(target)
    assert len(entries) == 3
    assert sum(entry['imported'] for entry in entries) == 2
    assert {entry['run_id'] for entry in entries} == {1, 2, 3}
    assert {entry['original_run_id'] for entry in entries if entry['imported']} == {1}
    assert ApplicationService(target)._allocate_run_id() == 4
    entry = next(entry for entry in entries if entry['key'] == first)
    rows = read_page(entry['root'], 1, snapshot(entry['root'], 1))['rows']
    assert len(rows) == 3
    assert rows[0]['image'].is_file()
    assert entry['started_at'] == '2026-11-06T12:00:00Z'
    export_log(entry['root'], 1, tmp_path / 'again.zip')
    assert len(list(zipfile.ZipFile(tmp_path / 'again.zip').namelist())) == 3


def test_legacy_imports_get_one_persisted_id_each_under_concurrent_listing(tmp_path):
    archive = tmp_path / 'log.zip'
    package(tmp_path, archive)
    keys = [import_log(tmp_path, archive), import_log(tmp_path, archive)]
    for key in keys:
        metadata = tmp_path / 'imported-run-logs' / key / 'run.json'
        legacy = json.loads(metadata.read_text(encoding='utf-8'))
        legacy.pop('local_run_id')
        metadata.write_text(json.dumps(legacy), encoding='utf-8')
    with ThreadPoolExecutor(max_workers=3) as workers:
        first = workers.submit(list_logs, tmp_path)
        local = workers.submit(ApplicationService(tmp_path)._allocate_run_id)
        second = workers.submit(list_logs, tmp_path)
        def imported_ids(entries):
            return {entry['key']: entry['run_id'] for entry in entries if entry['imported']}
        ids = imported_ids(first.result())
        assert ids == imported_ids(second.result()) == imported_ids(list_logs(tmp_path))
        assert set(ids) == set(keys) and len({local.result(), *ids.values()}) == 3
    (tmp_path / 'run-sequence.json').unlink()
    assert ApplicationService(tmp_path)._allocate_run_id() == max(ids.values()) + 1


def test_ai_summary_uses_export_snapshot_and_survives_import(tmp_path):
    trace, _ = write_logs(tmp_path, 1)
    old_result = dict(duration_seconds=1.5, requests=2, compaction_requests=0, status='incomplete')
    new_result = dict(duration_seconds=2.5, requests=1, compaction_requests=1, status='recheck',
                      provider='deepseek', model='deepseek-flash', reported_tokens=23,
                      requests_with_token_usage=2, log_path='local-only')
    records = [
        dict(event='agent_invoked', session_id='first'),
        dict(event='runtime_agent_result', session_id='first', round=1, result=old_result),
        dict(event='agent_invoked', session_id='second'),
        dict(event='runtime_agent_result', session_id='second', round=1, result=new_result),
        dict(event='agent_invoked', session_id='second'),
    ]
    with trace.open('a', encoding='utf-8') as stream:
        for record in records:
            stream.write(json.dumps(record) + '\n')
    boundary = snapshot(tmp_path, 1)
    with trace.open('a', encoding='utf-8') as stream:
        stream.write('{"event":"run_finished"}\n')

    archive = tmp_path / 'with-ai.zip'
    export_log(tmp_path, 1, archive, boundary)
    with zipfile.ZipFile(archive) as bundle:
        assert json.loads(bundle.read('run.json'))['version'] == 2
        content = bundle.read(AI_REPAIR_SUMMARY)
    summary = json.loads(content)
    assert summary['run_id'] == 1 and not summary['run_finished'] and summary['unreported_rounds'] == 1
    assert summary['totals'] == dict(duration_seconds=4, total_requests=4, requests=3, compaction_requests=1,
                                     reported_tokens=23, requests_with_token_usage=2)
    assert not summary['token_usage_complete']
    first, second = summary['rounds']
    assert first['provider'] is first['model'] is first['reported_tokens'] is None
    assert (second['provider'], second['model'], second['round']) == ('deepseek', 'deepseek-flash', 1)
    assert second['session_id'] == 'second' and 'log_path' not in second
    key = import_log(tmp_path, archive)
    imported = tmp_path / 'imported-run-logs' / key
    assert (imported / AI_REPAIR_SUMMARY).read_bytes() == content
    again = tmp_path / 'again.zip'
    export_log(imported, 1, again)
    with zipfile.ZipFile(again) as bundle:
        assert bundle.read(AI_REPAIR_SUMMARY) == content


@pytest.mark.parametrize('problem', ['path', 'hash', 'duplicate', 'size', 'extra', 'format'])
def test_bad_archive_never_commits(tmp_path, problem):
    root = tmp_path / 'source'
    root.mkdir()
    original = tmp_path / 'original.zip'
    package(root, original)
    with zipfile.ZipFile(original) as archive:
        contents = {name: archive.read(name) for name in archive.namelist()}
    metadata = json.loads(contents['run.json'])
    if problem == 'path':
        metadata['files']['../escape'] = metadata['files'].pop('traces/1.jsonl')
        contents['../escape'] = contents.pop('traces/1.jsonl')
    elif problem == 'hash':
        metadata['files']['traces/1.jsonl']['sha256'] = '0' * 64
    elif problem == 'size':
        metadata['files']['traces/1.jsonl']['size'] += 1
    elif problem == 'extra':
        contents['extra'] = b'bad'
    elif problem == 'format':
        metadata['format'] = 'other'
    contents['run.json'] = json.dumps(metadata).encode()
    bad = tmp_path / 'bad.zip'
    with zipfile.ZipFile(bad, 'w') as archive:
        for name, content in contents.items():
            archive.writestr(name, content)
        if problem == 'duplicate':
            with pytest.warns(UserWarning):
                archive.writestr('run.json', contents['run.json'])
    target = tmp_path / 'target'
    with pytest.raises(ValueError):
        import_log(target, bad)
    assert not list((target / 'imported-run-logs').glob('*'))
    assert not (tmp_path / 'escape').exists()


def test_cancelled_import_and_export_clean_up(tmp_path):
    root = tmp_path / 'source'
    root.mkdir()
    archive = tmp_path / 'log.zip'
    package(root, archive)
    for operation in (lambda: import_log(tmp_path / 'target', archive),
                      lambda: export_log(root, 1, tmp_path / 'cancelled.zip')):
        with file_operation(lambda: True):
            with pytest.raises(InterruptedError):
                operation()
    assert not list((tmp_path / 'target/imported-run-logs').glob('*'))
    assert not (tmp_path / 'cancelled.zip').exists()


def test_partial_export_keeps_latest_contiguous_records_and_imports_by_selection(tmp_path, monkeypatch):
    from lalc import run_log_sharing

    trace, _ = write_logs(tmp_path, 1)
    evidence = tmp_path / 'evidence/1'
    evidence.mkdir(parents=True)
    rng = random.Random(1)
    with trace.open('ab') as output:
        for sequence in range(1, 5):
            Image.frombytes('RGB', (20, 20), rng.randbytes(1200)).save(evidence / f'{sequence}.png')
            raw = json.dumps(dict(sequence=sequence, message=f'row-{sequence}', evidence_id=f'1/{sequence}',
                                  recorded_at=f'2026-11-06T12:01:0{sequence}Z'))
            output.write(raw.encode() + b'\n')
        output.write(b'{"unfinished":')
    default = export_log_parts(tmp_path, 1, tmp_path, limit=2400)
    image_writes = []
    copy = run_log_sharing.copy_content

    def track_copy(content, stream, *, name=None):
        if name and name.startswith('evidence/'):
            image_writes.append(name)
        return copy(content, stream, name=name)

    monkeypatch.setattr(run_log_sharing, 'copy_content', track_copy)
    parts = export_log_parts(tmp_path, 1, tmp_path, max_parts=3, limit=2400)
    assert len(default) == 1 and len(parts) == 3
    assert image_writes == ['evidence/1/4.png', 'evidence/1/3.png', 'evidence/1/2.png']
    for sequence, path in zip((4, 4, 3, 2), [*default, *parts]):
        assert path.stat().st_size < 2400
        with zipfile.ZipFile(path) as archive:
            assert json.loads(archive.read('traces/1.jsonl'))['sequence'] == sequence
            assert archive.read(f'evidence/1/{sequence}.png') == (evidence / f'{sequence}.png').read_bytes()

    target = tmp_path / 'import'
    keys = import_logs(target, [parts[2], default[0], parts[0], parts[1], parts[1]])
    assert len(keys) == 2
    entries = {row['key']: row for row in list_logs(target)}
    joined = entries[keys[0]]['root']
    assert [json.loads(raw)['sequence'] for raw in (joined / 'traces/1.jsonl').read_bytes().splitlines()] == [2, 3, 4]
    assert sorted(path.name for path in (joined / 'evidence/1').iterdir()) == ['2.png', '3.png', '4.png']
    assert 'part' not in json.loads((joined / 'run.json').read_bytes())
    gap = import_logs(target, [parts[2], parts[0]])
    assert len(gap) == 2
    assert import_log(target, parts[1]) not in keys + gap
    assert len(list_logs(target)) == 5
    maintenance = DataMaintenance(ApplicationService(target))
    assert maintenance.preview('logs', [keys[0]]).size > 0


def test_partial_export_uses_final_compressed_size(tmp_path):
    trace, _ = write_logs(tmp_path, 1)
    record = json.dumps({'message': 'repeat' * 2000}).encode() + b'\n'
    trace.write_bytes(record * 40)
    paths = export_log_parts(tmp_path, 1, tmp_path, limit=2048, max_parts=9)
    assert len(paths) == 1 and paths[0].stat().st_size < 2048
    with zipfile.ZipFile(paths[0]) as archive:
        assert archive.read('traces/1.jsonl') == trace.read_bytes()


def test_partial_export_stops_if_the_next_record_cannot_fit(tmp_path):
    trace, _ = write_logs(tmp_path, 1)
    oversized = random.Random(2).randbytes(5000).hex()
    trace.write_text('\n'.join(json.dumps({'message': text}) for text in ('old', oversized, 'new')) + '\n')
    paths = export_log_parts(tmp_path, 1, tmp_path, max_parts=3, limit=1024)
    assert len(paths) == 1
    with zipfile.ZipFile(paths[0]) as archive:
        assert json.loads(archive.read('traces/1.jsonl')) == {'message': 'new'}
    trace.write_text(json.dumps({'message': oversized}) + '\n')
    with pytest.raises(ValueError, match='No log records fit'):
        export_log_parts(tmp_path, 1, tmp_path, limit=1024)


def test_partial_import_rejects_conflicting_ranges_before_commit(tmp_path):
    trace, _ = write_logs(tmp_path, 1)
    rng = random.Random(3)
    trace.write_text(''.join(json.dumps({'message': rng.randbytes(900).hex()}) + '\n' for _ in range(3)))
    parts = export_log_parts(tmp_path, 1, tmp_path, max_parts=2, limit=1700)
    assert len(parts) == 2
    bad = tmp_path / 'bad.zip'
    with zipfile.ZipFile(parts[1]) as source, zipfile.ZipFile(bad, 'w') as output:
        for name in source.namelist():
            data = source.read(name)
            if name == 'run.json':
                metadata = json.loads(data)
                metadata['part']['start'] += 1
                metadata['part']['end'] += 1
                data = json.dumps(metadata).encode()
            output.writestr(name, data)
    target = tmp_path / 'import'
    with pytest.raises(ValueError, match='Conflicting ranges'):
        import_logs(target, [parts[0], bad])
    assert not list((target / 'imported-run-logs').iterdir())


def test_gui_local_and_imported_show_numbers_and_manifests(log_page, tmp_path):
    from PySide6.QtCore import Qt
    app, page, path, until = log_page
    original = path.read_text(encoding='utf-8')
    path.write_text(json.dumps(dict(event='run_started', base_manifest_id='base-version',
                                   recorded_at='2026-11-06T12:00:00Z')) + '\n'
                    + original + '\n'.join(json.dumps(row) for row in [
                        dict(event='working_manifest_selected', manifest_id='repaired-version'),
                        dict(event='run_finished', result={'status': 'success'}),
                    ]) + '\n', encoding='utf-8')
    archive = tmp_path / 'log.zip'
    export_log(tmp_path, 1, archive)
    key = import_log(tmp_path, archive)
    page.refresh_runs()
    until(lambda: page.runs.count() == 2)
    imported = next(page.runs.item(i) for i in range(2)
                    if page.runs.item(i).data(Qt.ItemDataRole.UserRole) == key)
    page.select_run(imported)
    until(lambda: not page.loading and bool(page.model.rows) and page.copy_details.isEnabled())
    assert page.read_root == tmp_path / 'imported-run-logs' / key
    assert page.run_id == 2 and page.trace_run_id == 1
    assert 'Imported' in page.run_title.text()
    assert 'Run ID 2' in imported.text() and 'Original Run ID 1' in imported.text()
    assert 'Original Run ID 1' in page.run_metadata.text()
    assert 'Based on Manifest: base-version' in page.run_metadata.text()
    assert 'Final Manifest: repaired-version' in page.run_metadata.text()
    assert page.run_metadata.isHidden()
    page.copy_details.click()
    assert app.clipboard().text() == page.run_title.text() + '\n' + page.run_metadata.text()
    page.details_toggle.click()
    assert page.run_metadata.isVisible()
    page.copy_run_id.click()
    assert app.clipboard().text() == '2'
    page.source_filter.setCurrentItem('local')
    page.select_source('local')
    until(lambda: page.runs.count() == 1 and page.selected_key == 1 and not page.loading
          and page.copy_details.isEnabled())
    assert page.read_root == tmp_path
    assert 'Based on Manifest: base-version' in page.run_metadata.text()
    assert 'Final Manifest: repaired-version' in page.run_metadata.text()
    assert 'Original Run ID' not in page.run_metadata.text()
    assert page.run_metadata.isHidden()
    page.copy_details.click()
    assert app.clipboard().text() == page.run_title.text() + '\n' + page.run_metadata.text()


@pytest.mark.parametrize('limited', [True, False])
def test_gui_export_then_import_without_review(log_page, tmp_path, monkeypatch, limited):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from types import SimpleNamespace
    import lalc.sharing_gui as sharing_gui
    import lalc.log_center as center
    _, page, _, until = log_page
    folder = tmp_path / "Downloads"
    opened = []
    monkeypatch.setattr(center, "download_folder", lambda: folder)
    monkeypatch.setattr(center.QDesktopServices, "openUrl", lambda url: opened.append(Path(url.toLocalFile())) or True)
    monkeypatch.setattr(sharing_gui, "sharing_task", lambda parent, operation, **kw: operation())
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: pytest.fail("unexpected picker"))
    window = SimpleNamespace(service=SimpleNamespace(data_root=tmp_path),
                             limit_logs=SimpleNamespace(isChecked=lambda: limited))
    center.export_for_user(window)
    destination, = folder.glob("*.zip")
    assert opened == [folder]
    assert not hasattr(page, "export_button")
    monkeypatch.setattr(QMessageBox, "information", lambda *_: None)
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_: ([str(destination)], "ZIP"))
    page.import_zip()
    until(lambda: page.runs.count() == 2)
    assert len(list_logs(tmp_path)) == 2


def test_gui_saves_multiple_volumes_together_and_reopens_the_joined_log(log_page, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    import lalc.run_log_gui as log_gui
    import lalc.sharing_gui as sharing_gui

    _, page, trace, until = log_page
    rng = random.Random(4)
    trace.write_text(''.join(json.dumps({'message': rng.randbytes(900).hex(), 'level': 'info'}) + '\n'
                             for _ in range(3)))
    monkeypatch.setattr(sharing_gui, 'sharing_task', lambda parent, operation: operation())
    destination = tmp_path / 'log-1.zip'
    parts = export_log_parts(tmp_path, 1, tmp_path, max_parts=2, limit=1700)
    save_log_archive(parts, destination)
    monkeypatch.setattr(QMessageBox, 'information', lambda *_: None)
    assert destination.is_file()
    with zipfile.ZipFile(destination) as archive:
        assert archive.namelist() == ['part-0001.zip', 'part-0002.zip']
        assert all(info.compress_type == zipfile.ZIP_STORED and info.file_size < 1700
                   for info in archive.infolist())
    monkeypatch.setattr(QFileDialog, 'getOpenFileNames', lambda *args: ([str(destination)], 'ZIP'))
    page.import_zip()
    until(lambda: page.run_id == 2 and not page.loading)
    assert len(list_logs(tmp_path)) == 2
    assert (page.read_root / 'traces/1.jsonl').read_bytes() == b''.join(trace.read_bytes().splitlines(keepends=True)[-2:])


@pytest.mark.parametrize('problem', ['unsafe path', 'different export', 'nested container'])
def test_volume_container_rejects_bad_members_without_importing(tmp_path, problem):
    trace, _ = write_logs(tmp_path, 1)
    rng = random.Random(5)
    trace.write_text(''.join(json.dumps({'message': rng.randbytes(900).hex()}) + '\n' for _ in range(3)))
    parts = export_log_parts(tmp_path, 1, tmp_path, max_parts=2, limit=1700)
    bundle = tmp_path / 'bundle.zip'
    save_log_archive(parts, bundle)
    name = '../escape.zip' if problem == 'unsafe path' else 'part-0002.zip'
    if problem == 'different export':
        replacement = export_log_parts(tmp_path, 1, tmp_path, max_parts=2, limit=1700)[1]
    elif problem == 'nested container':
        replacement = bundle
    else:
        replacement = parts[1]
    bad = tmp_path / 'bad.zip'
    with zipfile.ZipFile(bundle) as valid, zipfile.ZipFile(bad, 'w') as outer:
        outer.comment = valid.comment
        outer.write(parts[0], 'part-0001.zip')
        outer.write(replacement, name)
    target = tmp_path / 'import'
    with pytest.raises(ValueError):
        import_logs(target, [bad])
    assert not list((target / 'imported-run-logs').iterdir())


def test_gui_run_list_loads_ten_at_a_time_and_resets_source(log_page, tmp_path):
    from PySide6.QtCore import Qt
    app, page, path, until = log_page
    archive = tmp_path / 'log.zip'
    # 导入副本早于后续 Run，避免同一时间的 UUID 排序影响批次数量断言。
    path.write_text(path.read_text(encoding="utf-8").replace('2026-11-06T', '2026-11-01T'), encoding="utf-8")
    export_log(tmp_path, 1, archive)
    imported = import_log(tmp_path, archive)
    for identity in range(3, 27):
        (path.parent / f'{identity}.jsonl').write_text(json.dumps(dict(
            event='component_log', level='info', message=str(identity),
            recorded_at=f'2026-11-{identity:02}T12:00:00Z')) + '\n', encoding="utf-8")
    page.refresh_runs()
    until(lambda: page.runs.count() == 10 and page.selected_key == 26 and not page.loading)
    keys = lambda: [page.runs.item(i).data(Qt.ItemDataRole.UserRole) for i in range(page.runs.count())]
    assert keys() == list(range(26, 16, -1))
    assert len(page.entries) == 10
    rows = page.model.rows
    bar = page.runs.verticalScrollBar()
    app.processEvents()
    previous_bottom = bar.maximum()
    bar.setValue(previous_bottom)
    until(lambda: page.runs.count() == 20)
    app.processEvents()
    assert bar.value() == previous_bottom
    assert keys() == list(range(26, 6, -1))
    assert page.selected_key == 26 and page.model.rows is rows
    app.processEvents()
    bar.setValue(bar.maximum())
    until(lambda: page.runs.count() == 26)
    assert len(set(keys())) == 26 and imported in keys()
    page.append_runs()
    assert page.runs.count() == 26
    page.select_run(page.runs.item(19))
    until(lambda: not page.loading)
    page.refresh_runs()
    until(lambda: page.runs.count() == 10 and page.selected_key == 26 and not page.loading)
    page.select_source('imported')
    until(lambda: page.runs.count() == 1 and page.selected_key == imported and not page.loading)
    page.select_source('local')
    until(lambda: page.runs.count() == 10 and page.selected_key == 26 and not page.loading)
    page.select_source('imported')
    page.select_source('local')
    until(lambda: not page.tasks)
    assert keys() == list(range(26, 16, -1))


def test_gui_filters_run_records_by_startup_version(log_page, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    _, page, trace, until = log_page
    base = '9c8274ea-1b38-4685-8640-baa90239f6ab'
    other = 'cb5f5913-1749-4591-91be-56a80e036276'
    def write(identity, day, *events):
        stamp = f'2026-11-{day:02}T12:00:00Z'
        trace.with_name(f'{identity}.jsonl').write_text(
            ''.join(json.dumps(dict(event, recorded_at=stamp)) + '\n' for event in events),
            encoding='utf-8')

    write(1, 6, dict(event='run_started', base_manifest_id=base),
          dict(event='working_manifest_selected', manifest_id=other),
          dict(event='run_finished', working_manifest_id=other))
    write(2, 7, dict(event='run_started', base_manifest_id=other))
    write(3, 8, dict(event='working_manifest_selected', manifest_id=base),
          dict(event='run_finished', working_manifest_id=base))
    imported = {}
    for identity in (1, 3):
        archive = tmp_path / f'log-{identity}.zip'
        export_log(tmp_path, identity, archive)
        imported[identity] = import_log(tmp_path, archive)
    page.list_manifests = lambda: [dict(manifest_id=base, AdditionalMessage='Mirror update')]
    page.refresh_runs()
    until(lambda: page.runs.count() == 5 and not page.loading)
    box = page.manifest_filter
    keys = lambda: {entry['key'] for entry in page.run_entries}
    assert box.count() == 3 and box.currentData() is None

    QTest.mouseClick(box, Qt.MouseButton.LeftButton)
    box.search.setText('MIRROR')
    assert box.results.count() == 1 and box.results.item(0).text() == base
    QTest.keyClick(box.search, Qt.Key.Key_Return)
    assert box.currentData() == base and keys() == {1, imported[1]}
    assert base[:8] in box.text()
    page.source_filter.setCurrentItem('imported')
    until(lambda: keys() == {imported[1]} and not page.loading)

    QTest.mouseClick(box, Qt.MouseButton.LeftButton)
    box.search.setText(other[:8])
    assert box.results.count() == 1 and box.results.item(0).text() == other
    QTest.keyClick(box.search, Qt.Key.Key_Return)
    assert box.currentData() == other and not keys() and page.run_id is None
    assert 'No run logs for this startup version' == page.status.text()
    QTest.mouseClick(box, Qt.MouseButton.LeftButton)
    box.results.setCurrentRow(0)
    QTest.keyClick(box.search, Qt.Key.Key_Return)
    assert box.currentData() is None and keys() == {imported[1], imported[3]}

    box.setCurrentIndex(box.findData(base))
    page.open_log(3)
    until(lambda: page.selected_key == 3 and not page.loading)
    assert box.currentData() is None and page.source_mode == 'all'
    assert keys() == {1, 2, 3, imported[1], imported[3]}


def test_gui_run_list_without_scrollbar_accepts_wheel_and_keyboard(log_page, tmp_path):
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QKeyEvent, QWheelEvent
    app, page, path, until = log_page
    for identity in range(2, 26):
        (path.parent / f'{identity}.jsonl').write_bytes(path.read_bytes())
    page.resize(1100, 2600)
    page.refresh_runs()
    until(lambda: page.runs.count() == 10 and not page.tasks)
    assert page.runs.verticalScrollBar().maximum() == 0
    wheel = QWheelEvent(QPointF(20, 20), QPointF(20, 20), QPoint(), QPoint(0, -120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.NoScrollPhase, False)
    app.sendEvent(page.runs.viewport(), wheel)
    assert page.runs.count() == 20
    app.processEvents()
    assert page.runs.verticalScrollBar().maximum() == 0
    page.runs.setCurrentRow(19)
    app.sendEvent(page.runs, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier))
    assert page.runs.count() == 25


def test_run_log_transfers_report_overall_and_current_file_progress(tmp_path):
    root = tmp_path / 'source'
    root.mkdir()
    original = tmp_path / 'original.zip'
    package(root, original)
    events = []
    with file_operation(details=events.append):
        export_log(root, 1, tmp_path / 'exported.zip')
    assert events[-1].finished and events[-1].completed == events[-1].total
    assert any(event.name.endswith('.jsonl') and event.file_finished for event in events)
    events.clear()
    with file_operation(details=events.append):
        import_log(tmp_path / 'target', original)
    assert events[-1].finished and events[-1].completed == events[-1].total
    assert any(event.name.startswith('evidence/') and event.file_finished for event in events)


@pytest.mark.parametrize("limited", [True, False])
def test_diagnostic_roundtrip(tmp_path, limited):
    from lalc.diagnostic_bundle import export_bundle
    root = tmp_path / "source"
    root.mkdir()
    path = package(root, tmp_path / "one.zip")
    import_log(root, tmp_path / "one.zip")
    (root / "logs").mkdir()
    (root / "logs/lalc-2026-12-29.log").write_bytes(b"example\n")
    (root / "logs/private.log").write_bytes(b"not exported")
    (root / "traces/3.jsonl").write_bytes(path.read_bytes().splitlines(keepends=True)[0])
    archive = export_bundle(root, tmp_path / "out", limited=limited)
    assert archive.stat().st_size < 20_000_000
    with zipfile.ZipFile(archive) as saved:
        assert saved.namelist() == ["lalc-2026-12-29.log", "run-3.zip", "run-1.zip"]
    target = tmp_path / "target"
    keys = import_logs(target, [archive])
    assert len(keys) == 2
    assert next((target / "imported-daily-logs").glob("*/*.log")).read_bytes() == b"example\n"
    assert len(list((target / "imported-run-logs").glob("*/evidence/*/*.png"))) == 1


def test_diagnostic_latest_text_and_invalid_member(tmp_path):
    from lalc.diagnostic_bundle import MAGIC, export_bundle
    import os
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs/lalc-2026-12-29.log").write_bytes(
        b"".join(os.urandom(100).hex().encode() + b"\n" for _ in range(100)) + b"newest\n")
    archive = export_bundle(tmp_path, tmp_path / "dest", limit=2048)
    assert archive.stat().st_size < 2048
    with zipfile.ZipFile(archive) as saved:
        assert saved.read(saved.namelist()[0]).endswith(b"newest\n")
    assert import_logs(tmp_path, [archive]) == []
    with zipfile.ZipFile(archive, "w") as saved:
        saved.comment = MAGIC
        saved.writestr("../lalc-2026-12-29.log", "bad")
    with pytest.raises(ValueError):
        import_logs(tmp_path, [archive])


def test_daily_log_cannot_crowd_out_last_screenshot(tmp_path):
    from lalc.diagnostic_bundle import export_bundle, ScreenshotLimitError
    import io
    package(tmp_path, tmp_path / "example.zip")
    logs = tmp_path / "logs"
    logs.mkdir()
    rng = random.Random(246)
    (logs / "lalc-2026-12-29.log").write_bytes(
        b"".join(rng.randbytes(120).hex().encode() + b"\n" for _ in range(300)) + b"newest\n")
    result = export_bundle(tmp_path, tmp_path / "out", limit=4096)
    assert result.stat().st_size < 4096
    with zipfile.ZipFile(result) as outer:
        assert outer.read("lalc-2026-12-29.log").endswith(b"newest\n")
        with zipfile.ZipFile(io.BytesIO(outer.read("run-1.zip"))) as inner:
            assert "evidence/1/1.png" in inner.namelist()
    with pytest.raises(ScreenshotLimitError):
        export_bundle(tmp_path, tmp_path / "out", limit=500)


@pytest.mark.parametrize("cancel", [False, True])
def test_only_disk_full_prompts_and_retries_in_new_directory(tmp_path, monkeypatch, cancel):
    import errno
    from types import SimpleNamespace
    from lalc import log_center, sharing_gui
    first, second = tmp_path / "Downloads", tmp_path / "Other"
    opened, tried = [], []
    def save(root, folder, *, limited):
        assert not limited
        tried.append(folder)
        if folder == first:
            raise OSError(errno.ENOSPC, "full")
        return folder / "logs.zip"
    monkeypatch.setattr(log_center, "download_folder", lambda: first)
    monkeypatch.setattr(log_center, "export_bundle", save)
    monkeypatch.setattr(sharing_gui, "sharing_task", lambda parent, operation, **kw: operation())
    monkeypatch.setattr(log_center.QFileDialog, "getExistingDirectory", lambda *_: "" if cancel else str(second))
    monkeypatch.setattr(log_center.QDesktopServices, "openUrl", lambda u: opened.append(Path(u.toLocalFile())) or True)
    window = SimpleNamespace(service=SimpleNamespace(data_root=tmp_path),
                             limit_logs=SimpleNamespace(isChecked=lambda: False))
    log_center.export_for_user(window)
    assert tried == ([first] if cancel else [first, second])
    assert opened == ([] if cancel else [second])
