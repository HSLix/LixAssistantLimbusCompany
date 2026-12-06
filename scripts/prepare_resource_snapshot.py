"""从维护者本机正式数据准备仓库默认资源快照。"""

from datetime import datetime, timezone
from pathlib import Path

from lalc.application import default_data_root
from lalc.default_resources import export_default_resources
from lalc.process_lock import ProcessLock
from lalc.resource_version import RESOURCE_VERSION_FORMAT
from lalc.work_files import WorkDirectory
from scripts.resource_snapshot import SNAPSHOT, prepare_snapshot

ROOT = Path(__file__).resolve().parents[1]


def main():
    """完整导出并验证后替换仓库快照。"""
    parent = ROOT / "packaging"
    with ProcessLock("default-resource-export"), WorkDirectory(dir=parent, prefix=".resource-export-") as work:
        archive = Path(work) / "default-resources.zip"
        counts = export_default_resources(default_data_root(), archive)
        version = datetime.now(timezone.utc).strftime(RESOURCE_VERSION_FORMAT)
        prepare_snapshot(archive, parent / SNAPSHOT, version)
    print(f"默认资源快照已准备好：{parent / SNAPSHOT} {counts}")
    print(f"默认资源导出版本：{version}")


if __name__ == "__main__":
    main()
