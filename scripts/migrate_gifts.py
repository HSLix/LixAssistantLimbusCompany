"""离线预览、执行或撤回饰品配置迁移。运行 python scripts/migrate_gifts.py --help。"""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from lalc.user_pages import PageContext, UserSettings
from lalc import gift_migration_v2 as module


def main():
    """旧配置离线预览和回退，直接复用内置转换器，不执行页面代码。"""
    parser = argparse.ArgumentParser(description="迁移 LALC 饰品档案，默认只预览。")
    parser.add_argument("data_root", type=Path, help="含 assets 或 user-settings.json 的 LALC 数据目录")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="备份并写入饰品配置")
    mode.add_argument("--restore", type=Path, help="恢复指定备份中的饰品配置")
    args = parser.parse_args()
    root = args.data_root.resolve(strict=True)
    if not ((root / "assets").is_dir() or (root / "user-settings.json").is_file()):
        parser.error("未找到 LALC 数据。")
    import hashlib
    folder = ROOT / "packaging/default-resources/pages" / hashlib.sha256(b"mirror.py").hexdigest()
    ctx = PageContext(UserSettings(root), module.PAGE_ID, folder)
    if args.restore:
        module.restore_gifts(ctx, args.restore)
        print("已恢复饰品配置。")
    else:
        print(json.dumps(module.migrate_gifts(ctx, apply=args.apply), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

