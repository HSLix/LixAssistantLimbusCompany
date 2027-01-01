# Third-party notices

The LALC project license remains in LICENSE. This file identifies bundled libraries;
it does not replace their original license texts or grant a separate commercial license.
The packaged application includes the following distributions' metadata and license files.

- PySide6 6.11.2, including Essentials and Addons: Qt for Python, The Qt Company.
  Original distribution metadata contains the applicable licenses.
  https://www.qt.io/qt-for-python
- PySide6-Fluent-Widgets 1.11.3: Copyright © 2021 by zhiyiYo. Distribution metadata
  specifies GPLv3. The maintainer separately offers commercial licensing.
  https://github.com/zhiyiYo/PyQt-Fluent-Widgets/tree/PySide6
- PySideSix-Frameless-Window 0.8.2: zhiyiYo, LGPLv3 per distribution metadata.
  https://github.com/zhiyiYo/PyQt-Frameless-Window/tree/PySide6
- darkdetect 0.8.0: original license and copyright notice are included in its metadata.
  https://github.com/albertosottile/darkdetect

The bundled page-development skill also includes the upstream PySide6 Gallery
examples as offline reference material under `references/gallery/`, at commit
`d6f5a01f7f3fe285c6900e476349467810267839`. The original GPLv3 license text is
included alongside the examples in `gallery/LICENSE`.

Platform libraries, Python, and other runtime dependencies retain their original
licenses and notices. Refer to the corresponding distributions and packaged metadata.

Local OCR includes RapidOCR 3.10.0 (Apache-2.0), its converted PP-OCRv6 Small
detection and recognition models (upstream Baidu/PaddleOCR rights holders,
Apache-2.0), and ONNX Runtime (Microsoft, MIT), with version 1.24.4 and DirectML
in the Windows x64 build. Their distribution metadata,
license texts and RapidOCR MODEL_LICENSES.md are included in the packaged application.
The recognition dictionary is embedded in the model; no separate font is bundled
for OCR rendering. Sources: https://github.com/RapidAI/RapidOCR and
https://github.com/microsoft/onnxruntime.

Game-version inspection includes UnityPy 1.25.4 (MIT) and its offline type-tree
resource. UnityPy and its dependencies retain their original licenses; their
distribution metadata and license files are collected with the packaged application.
Source: https://github.com/K0lb3/UnityPy.

Remote MCP uses the official MCP Python SDK (MIT) and its HTTP/runtime dependencies.
Their distribution metadata and license files are collected with the packaged application.
Source: https://github.com/modelcontextprotocol/python-sdk.

The optional with-pi ZIP also contains the complete official Windows x64 pi 1.4.0
release under `pi/`, including its runtime resources, documentation and metadata.
Pi is Copyright (c) 2025 Mario Zechner, under the MIT license reproduced in
`pi/LICENSE.txt` (source: `packaging/pi-LICENSE.txt`). Upstream source and release:
https://github.com/earendil-works/pi/releases/tag/v1.4.0
Bundled upstream dependencies retain their respective licenses. The plain LALC ZIP
does not contain the pi runtime; this notice does not imply it is installed.


### OpenCC

Traditional Chinese UI conversion uses [opencc-python-reimplemented](https://github.com/yichen0831/opencc-python)
and [OpenCC](https://github.com/BYVoid/OpenCC) dictionaries, distributed under the Apache License 2.0.

- windows-capture 2.0.1 (MIT), Windows Graphics Capture for child sessions. See the bundled LICENCE.
