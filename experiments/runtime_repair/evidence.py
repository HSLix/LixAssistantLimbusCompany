"""将报告、版本和本批次的运行证据导出到一个 ZIP。"""

from pathlib import Path
from zipfile import ZipFile

from lalc.manifest import ManifestManager
from lalc.process_lock import ProcessLock
from lalc.run_log_sharing import export_log
from lalc.run_logs import trace_records
from lalc.sharing import build_export, save_package
from lalc.work_files import WorkDirectory

from .batch import export_csv, load_attempts, load_plan
from .runner import _sessions
from .snapshot import _io_path


def export_evidence(root, data_root, destination):
    """复用正式分享格式；只导出本批次使用的版本、日志及归档素材。"""
    destination = Path(destination)
    if destination.is_symlink():
        raise ValueError("ZIP 目标不能是符号链接。")
    with ProcessLock("game"), WorkDirectory(dir=destination.parent, prefix=".evidence-") as directory:
        stage = Path(directory)
        plan = load_plan(root)
        versions = {plan["baseline_manifest_id"], plan["recovery_manifest_id"],
                    *(case["manifest_id"] for case in plan["cases"])}
        session_ids, run_ids, archives = set(), set(), set()
        for history in load_attempts(root).values():
            for attempt in history:
                if attempt.get("final_manifest_id"):
                    versions.add(attempt["final_manifest_id"])
                run_ids.update(value for name, value in attempt.items()
                               if name.endswith("_run_id") and type(value) is int)
                for phase in ("recovery_before", "recovery_before_verify", "recovery_after"):
                    if detail := attempt.get(phase):
                        versions.add(detail["manifest_id"])
                for phase in ("resources_after_preparation", "resource_archive"):
                    if archive := attempt.get(phase):
                        archives.add(archive)
        for run_id in sorted(run_ids):
            session_ids.update(_sessions(record for record in trace_records(data_root, run_id) if record is not None
                                         and record.get("event") == "agent_invoked"))
        export_csv(root, stage / "results.csv")
        selection = {"workflow": sorted(versions),
                     "history": [f"developer-sessions/{identity}" for identity in sorted(session_ids)]}
        manager = ManifestManager(data_root)
        with manager.store_lock():
            save_package(build_export(manager, selection), stage / "lalc-sharing.zip")
        with ZipFile(stage / "batch.zip", "w") as bundle:
            for name in ("results.csv", "lalc-sharing.zip"):
                bundle.write(stage / name, name)
            for name in ("plan.json", "attempts.json"):
                bundle.write(Path(root) / name, name)
            for run_id in sorted(run_ids):
                temporary = stage / f"{run_id}.zip"
                export_log(data_root, run_id, temporary)
                bundle.write(temporary, f"runs/{run_id}.zip")
                temporary.unlink()
            batch_path = _io_path(Path(root))
            for relative in sorted(archives):
                archive = batch_path / relative / "assets"
                if not archive.resolve().is_relative_to(batch_path.resolve() / "resource-restores"):
                    raise ValueError("资源归档路径无效。")
                for path in archive.rglob("*"):
                    if path.is_symlink() or path.is_junction():
                        raise ValueError("归档素材不能包含链接。")
                    if path.is_file():
                        bundle.write(path, path.relative_to(batch_path).as_posix())
        (stage / "batch.zip").replace(destination)
    return destination
