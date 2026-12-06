"""从项目根目录启动独立评测窗口：uv run --extra gui --extra automation python -m experiments.runtime_repair。"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from lalc.application import default_data_root

from .window import EvaluationWindow


def main():
    app = QApplication(sys.argv)
    window = EvaluationWindow(default_data_root())
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
