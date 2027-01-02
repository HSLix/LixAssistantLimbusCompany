"""无控制台启动子会话代理，记录实际会话及启动失败阶段。"""

import os
from pathlib import Path
import sys


def main():
    """从源码目录加载子会话代理。"""
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    sys.path.insert(0, str(root / "src"))
    from lalc.child_boot import start_agent
    return start_agent(int(sys.argv[1]) if len(sys.argv) > 1 else None)


if __name__ == "__main__":
    raise SystemExit(main())
