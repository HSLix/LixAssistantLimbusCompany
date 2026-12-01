"""《边狱公司》网络优选权限与手动撤销说明。"""

from PySide6.QtWidgets import QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CheckBox, FluentIcon, HyperlinkButton, TitleLabel

PAGE_ID = "limbus.network"
PAGE_NAME = "Limbus Network Optimization"
PAGE_NAMES = {"zh_CN": "网络优选", "en_US": "Limbus Network Optimization"}
PAGE_ICON = FluentIcon.GLOBE
TASKS = []


class LimbusNetworkPage(QWidget):
    """只提供本机授权开关，由宿主在现有页面保存流程中提交。"""

    def __init__(self, context):
        super().__init__()
        tr = context.translate
        layout = QVBoxLayout(self)
        layout.addWidget(TitleLabel(tr("网络优选", "Limbus Network Optimization")))
        self.enabled = CheckBox(tr("允许工作流优选游戏连接", "Allow workflows to optimize game connections"))
        self.enabled.setChecked(context.load().get("enabled", True) is True)
        layout.addWidget(self.enabled)

        description = BodyLabel(tr(
            "都市零协会的 LLC_BABEL 实现测速。获准调用时，LALC 会测试游戏资源下载、游戏 API 和公告 API，"
            "并把可用地址写入 Windows 的 hosts 受管区块。关闭开关会停止后续测速和写入。",
            "LLC_BABEL by Localize Limbus Company implements the speed tests. An authorized call tests game downloads, "
            "the game API, and the notices API, then writes usable addresses to managed sections of the Windows hosts file. "
            "Turn off the switch to prevent future tests and writes.",
        ))
        description.setWordWrap(True)
        layout.addWidget(description)
        layout.addWidget(HyperlinkButton(FluentIcon.LINK, "https://github.com/LocalizeLimbusCompany/LLC_BABEL",
                                         tr("查看 LLC_BABEL 项目", "View the LLC_BABEL project")), stretch=0)

        undo = BodyLabel(tr(
            r"手动撤销时，先关闭开关，再用管理员权限打开 C:\Windows\System32\drivers\etc\hosts。"
            "在 LLC-BABEL-CF 和 LLC-BABEL-AMAZON 标记块中删除要撤销的游戏域名映射，保留其他内容。"
            "同目录的 hosts.llcbabel.bak 保存最近一次写入前的内容。",
            r"To undo, turn off the switch and open C:\Windows\System32\drivers\etc\hosts as an administrator. "
            "Remove the game domain entries you want to undo from the LLC-BABEL-CF and LLC-BABEL-AMAZON blocks. "
            "Keep other entries. The hosts.llcbabel.bak file in the same folder contains the previous contents.",
        ))
        undo.setWordWrap(True)
        layout.addWidget(undo)
        layout.addStretch()

    def submit(self):
        """保存当前网络优选开关。"""
        return {"enabled": self.enabled.isChecked()}


def create_page(context):
    """创建独立配置页，不登记循环任务。"""
    return LimbusNetworkPage(context)
