"""从仓库根目录运行 python scripts/benchmark_observation.py，默认只回放本地截图。"""

import argparse
import hashlib
from math import ceil
from pathlib import Path
from statistics import median
from time import perf_counter
from types import SimpleNamespace

import cv2

from lalc.assets import AssetLibrary
from lalc.focused import FocusedAutomationSession, WindowsWindowPlatform
from lalc.process_lock import ProcessLock
from lalc.recognition import client_image, decode_image
from lalc.work_files import WorkDirectory


def measure(name, count, operation):
    """预热一次，输出毫秒中位数及最近秩 P95。"""
    operation()
    samples = []
    for _ in range(count):
        start = perf_counter()
        operation()
        samples.append((perf_counter() - start) * 1000)
    print(f"{name:24} {median(samples):8.2f} {sorted(samples)[ceil(count * .95) - 1]:8.2f}", flush=True)


def replay(root, count, ocr):
    """用固定截图及同图裁块测量匹配开销，隔离素材与证据写入。"""
    fixture = Path(__file__).resolve().parents[1] / "tests/fixtures/feature-matching/mirror-nodes.png"
    image = decode_image(fixture.read_bytes())
    h, w = image.shape[:2]
    pixels = cv2.cvtColor(image, cv2.COLOR_BGR2BGRA).tobytes()
    print(f"Replay {w}x{h}, OpenCV {cv2.__version__}")
    library = AssetLibrary(root)
    folder = library.root / "node"
    folder.mkdir(parents=True)
    content = cv2.imencode(".png", image[278:318, 576:616])[1].tobytes()
    (folder / (hashlib.sha256(content).hexdigest() + ".png")).write_bytes(content)
    info = dict(process_id=1, width=w, height=h, valid=True, visible=True, minimized=False, foreground=True)
    session = FocusedAutomationSession(SimpleNamespace(window_info=lambda hwnd: info), lambda *_: None)
    session.hwnd = session.process_id = 1
    session.image, session.size = pixels, (w, h)

    def match(region=None):
        return library.match("node", pixels, (w, h), run_id=None, observation=1,
                             emit=lambda *_: None, record_usage=False, threshold=.99, region=region)

    region = dict(x=496, y=198, width=200, height=200)
    if not all(any(hit["centerxy"] == (596, 298) for hit in match(area)) for area in (None, region)):
        raise RuntimeError("Reference node not found")
    measure("BGRA to BGR", count, lambda: client_image(pixels, (w, h)))
    measure("Asset full", count, match)
    measure("Asset 200x200", count, lambda: match(region))
    measure("AVIF encode + write", count, lambda: session.save(root / "frame.avif"))
    if ocr:
        from lalc.ocr import OcrService
        service = OcrService()
        def recognize():
            return service.recognize(image, checkpoint=lambda: None, include_backend=True)
        print("OCR backend", recognize()["ocr_backend"])
        measure("OCR full", count, recognize)
        print("OCR final backend", recognize()["ocr_backend"])


def live(count, focus):
    """仅显式要求时置前游戏，不移动鼠标，现场图像随工作目录清理。"""
    with ProcessLock("game"):
        platform = WindowsWindowPlatform()
        windows = platform.find_windows()
        if len(windows) != 1:
            print(f"Live skipped: found {len(windows)} target windows")
            return
        session = FocusedAutomationSession(platform, lambda *_: None)
        if focus:
            session.connect()
        else:
            session.hwnd = windows[0]
            session.process_id = platform.window_info(session.hwnd)["process_id"]
            session.check()

        def capture():
            session.capture(auto_park_cursor=False)

        measure("Live capture", count, capture)
        measure("Live convert", count, lambda: client_image(session.image, session.size))
        with WorkDirectory(prefix="live-bench-") as directory:
            path = Path(directory) / "frame.avif"
            measure("Live AVIF", count, lambda: session.save(path))
            measure("Live capture + save", count, lambda: (capture(), session.save(path)))
        print("Live size", session.size)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-n", type=int, default=20)
    parser.add_argument("--ocr", action="store_true", help="Include local OCR inference")
    parser.add_argument("--live", action="store_true", help="Also time foreground game capture")
    parser.add_argument("--focus", action="store_true", help="Focus game for --live")
    args = parser.parse_args()
    if args.n < 1:
        parser.error("-n must be positive")
    print(f"n={args.n} (ms)                p50      p95")
    if args.live:
        live(args.n, args.focus)
    with WorkDirectory(prefix="observation-") as directory:
        replay(Path(directory), args.n, args.ocr)
