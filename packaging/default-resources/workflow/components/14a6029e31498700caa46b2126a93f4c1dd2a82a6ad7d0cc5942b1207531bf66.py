"""镜牢商店购买循环：先补完技能替换，再一次性处理饰品商品；商品都处理完、需要刷新时，Cost 高于阈值才刷新，不高于阈值就不再刷新并停止（全部买下同样停止）交回上层离开商店；买商品不受阈值限制。
另外「停止刷新的剩余技能或饰品栏位」（默认 1）限制刷新：未买下的技能替换栏位与未买下的饰品栏位
（读得到名字但没买的卡与 Not Enough Cost 的卡）合计只剩不多于设置值个时，即使 Cost 高于阈值也不再刷新。
刷新方式按技能替换的状态选择：技能替换还有未买下的位置时用右上角普通 Refresh；
技能替换已经买完（没有位置了）而饰品还有未买下的位置时，改用在普通 Refresh 右边的 Keyword Refresh
（step.mirror_shop_keyword_refresh 一次调用走完 打开弹窗 → 按本队流派选关键词 → 点弹窗 Refresh，弹窗一出现就立即处理）。
技能替换不再只靠弹窗识别：step.mirror_shop_skill_replace 先从商品卡名字读出罪人，本场队伍没勾选就不开弹窗。
饰品买不买在排队之前一次算完：step.mirror_shop_gift_decision 只看商品名与设置（不截图、不做任何输入），
一次调用就把这一屏所有饰品分成买与不买；本循环只把结论为「买」的商品排进队列，
判过不买的当场写进已处理记录，既不派发、也不再截图识别。判定规则是——
名字与图鉴里的饰品目录名（mirror/gift/<流派>/<名字> 的最后一段）完全相等按图鉴判断，
没有完全相等、但与某条目录名只差不超过两次字符修改时只记 warning，不再按最近的名字纠正判定；
镜牢设置页「饰品配置」里设为「优先获取」的饰品不受流派限制，流派不在本队购买流派里也照买；
镜牢设置页「商店设置」里打开「优先购买未记录饰品」后，名字不在图鉴里的商品也照买（默认关闭）；
购买后商品会移到最后，同一行／同列里被买走位置后面的卡片会整体前移（Run 487 实测右侧卡片左移一格），
同一帧预计算的下一个坐标因此可能落到已买过的卡片上。所以本循环不再「买一件就重新检测整屏」，
而是维护一个待处理队列：队列为空时先用 step.mirror_shop_gift_decision 把这一屏饰品一次判完，
再把要处理的商品排成处理顺序（技能替换商品在前、饰品在后；两类内部都按位置从后往前——
先买 y 大的行、同一行里先买 x 大的列，先买走靠后的商品，其余坐标才仍然有效），
之后每轮只从队列 pop 一件，把名字与坐标交给对应 Step 直接点击并走完购买流程（Step 不再扫描商品区），
每件商品仍然单独占一轮：购买结算要走网络，需要通用等待，下一轮也会重新读 Cost（可能已经买不起）。
直到队列空了再重新检测。买走一件后排在它后面（更靠下／同行更靠右）的坐标会失效，直接从队列丢掉，
重新检测时再补回来；坐标已失效、详情没打开或处理记录没有增加时清空队列重新检测。
已买过的卡片被再点一次时游戏弹出的只读 E.G.O Gift Info 弹窗
（只有 Confirm）盖住商店页、使商店判据全部失效，本循环先识别它并交饰品 Step 关掉，不当作已离开商店。
饰品 Step 点过 Purchase 后在同一次调用里确认 E.G.O Gift GET! 到手弹窗，并把是否确认到写进返回值；
漏确认的到手弹窗由本循环下一轮重新观察并交同一步确认，并按「上一轮刚派发的那次购买」归因——
买走时已经作废了会前移的坐标，所以队列继续有效，不再整队清空重新扫屏（Run 1026 两次分别丢了 5 件、3 件）。
商品被买走／重掷后商品区位置会变，所以队列处理完或清空之后重新 OCR 商品区。
已处理记录按名字核对；队列派发时 Step 用的就是本循环那次检测读到的名字，
不再存在两次 OCR 写法不同导致同一张卡被反复当成待处理的问题。
商品区的商品名与 Purchased 标签由一次区域 OCR 同时读出，刷新之前复用；Server Error 交给 step.detect_normal_transition 统一拦截。

超级商店（Super Shop）与普通商店的区别只在右侧饰品列表的长度：超级商店一屏加载不完，
所以本屏商品都处理过时先向下滚动一次 20 格（step.mirror_shop_scroll，单次动作最多 10 格、分两批发送）看第二屏，再重新识别并购买；
第二屏也处理完、仍满足刷新条件时，刷新前先向上滚回列表最上面再刷新，避免在列表中间位置刷新。
滚动让所有卡片的屏幕坐标整体位移，技能替换按坐标的已处理记录随之清空重评；
饰品记录按名字保存、不受滚动影响，继续保留，避免第二屏同名商品被重复评估。
滚动只发生一次：滚动后若没有出现任何新的饰品名字，说明列表只有一屏或已经到底，刷新前不再回顶。

技能替换商品的价格图标（??）是动画帧，模板匹配分数会在阈值附近抖动（Run 692 同一张人格技能观测卡
从 0.995 掉到不足 0.9，本循环因此认为秒能替换已处理完，转去买了饰品）：商品区一次 OCR 已经读到
所有商品卡名字，所以技能替换商品还按名字行（Replace <罪人>'s Skill 与人格技能观测）补识别，
名字行反推出的位置与模板命中共用同一套 Purchased／已处理几何。"""
import re
import unicodedata
from typing import Literal

from lalc import ExecutionFailure, RunContext, sub_workflow, ocr_condition_args

# 商店页标识（三条判据取或，任一成立就算商店页）：
# ① 右上角普通 Refresh 按钮模板命中；② 右上角 Keyword Refresh 按钮模板命中；
# ③ 左上角 Shop 标题文字。单个按钮模板在遮挡／动画帧下可能只命中一个，短标题 OCR 也会偶发漏识别，
# 取或之后任一条成立即可继续购买，不会被误判成「已离开商店」提前返回。
# 不再要求右下角 Leave 文字：Run 415 里同一帧 Shop 标题读到、Leave 区域却返回空条目。
# 左上角 Shop 标题：1280x720 实测文字中心 (256, 122)、宽约 70；
# 区域只包标题横幅，避开下方 Shop Mirror Dungeon 海报里的 Shop 字样（y≈180 起）与右侧 Cost 数字
SHOP_TITLE_REGION = {"x": 150, "y": 92, "width": 280, "height": 58}
SHOP_TITLE_KEYWORD = "shop"
SHOP_TABS_REGION = {"x": 130, "y": 360, "width": 330, "height": 60}
# 超级商店（Super Shop）与普通商店用同一块左上角标题区域区分：英文界面现场 1280x720 OCR 读到
# "Super Shop"（文字中心 (256, 122)、宽约 140），归一化后是 supershop；中文界面标题是「特殊商店」
# （Run 857 现场 1280x720：文字中心 (256,124)、score 0.9998，与 step.mirror_shop_skill_replace 同一口径），
# 普通商店只有 Shop／商店。旧写法「超级商店」不是游戏里的实际文案，只作兼容保留。
# 两种商店都算商店页，这个判据只决定要不要滚动第二屏看饰品。
SUPER_SHOP_TITLE_KEYWORD = "supershop"
SUPER_SHOP_TITLE_KEYWORDS_ZH = ("特殊商店", "超级商店")
# 超级商店右侧饰品列表一屏加载不完：本屏商品都处理过时只向下滚动一次看第二屏；
# 第二屏也处理完、仍满足刷新条件时，刷新前先向上滚回列表最上面。
# 每次滚动 20 格（step.mirror_shop_scroll 内部按 control.scroll 单次最多 10 格分两批发送）。
SUPER_SHOP_SCROLL_DOWN_STEPS = 20
SUPER_SHOP_SCROLL_UP_STEPS = 20
# 当前持有 Cost：Shop 标题右侧硬币图标后面的数字
COST_REGION = {"x": 540, "y": 100, "width": 120, "height": 60}
# 技能替换弹窗标题：弹窗会盖住 Cost 区域，先处理弹窗再看 Cost。
# 窄区域做局部 OCR 会把长标题断成两段并漏掉两端，因此按整条标题横幅取区域。
SKILL_POPUP_REGION = {"x": 175, "y": 95, "width": 570, "height": 78}
SKILL_POPUP_KEYWORDS = ("replace", "skill")
# 中文界面标题是「替换<罪人>的技能」（Run 709 实测，商店左上角「商店」、弹窗标题中心 (391,138)），
# 按钮是「取消」「确认」或成交确认页的「取消」「购买」；标题与按钮都按中英两种写法取或
SKILL_POPUP_KEYWORDS_ZH = ("替换", "技能")
# 标题 OCR 偶发漏字时的后备判据：弹窗底部的取消／确认类按钮在商店页不会同时出现
SKILL_POPUP_ACTION_REGION = {"x": 400, "y": 505, "width": 520, "height": 70}
SKILL_POPUP_ACTION_KEYWORDS = ("cancel", "confirm")
SKILL_POPUP_CANCEL_WORDS = ("cancel", "取消")
SKILL_POPUP_CONFIRM_WORDS = ("confirm", "确认", "购买")
# 技能替换商品的价格图标与商品区（自 step.mirror_shop_skill_replace 复制，用于观察未购买商品）
SKILL_ITEM_ASSET = "mirror/shop/question_mark_price"
SHOP_ITEM_REGION = {"x": 505, "y": 175, "width": 700, "height": 390}
# 已买过的商品卡上方会显示 Purchased：价格图标仍在但点不开弹窗。
# 标签位置不再逐张卡做局部 OCR，只按几何关系判断；饰品名字行与技能替换价格图标中心共用一套区间。
# 实测 1280x720：名字行 y≈341、价格图标中心 y≈317、Purchased 标签中心 y≈228，
# 即标签比名字行高约 113 像素、比价格图标高约 89 像素；商品卡行距约 153 像素。
# 因此取 -150~-60：技能替换原来的 -140~-90 正好漏掉 -89，把已买过的技能替换商品当成未处理；
# 相邻一行的标签相对本行是约 +64 或 -243 像素，落不进这个区间，不会被算到别的卡片头上。
PURCHASED_TOLERANCE_X = 90
PURCHASED_TOP = -150
PURCHASED_BOTTOM = -60
# Cost 阈值来自镜牢设置页「商店设置」，键名与页面保持一致；阈值只限制刷新，不影响购买：
# 只有「商品都处理完、需要刷新」时才看它——当前 Cost 不高于阈值就不再刷新，直接退出购买循环
# 交回上层离开商店；属于本队且买得起的商品照常在退出前买完（Run 474：刷新后 Cost 太低就退出，
# 把还剩的可买商品一并丢了）。页面把下限抬到 MIN_SHOP_COST（300），所以缺失、非法或低于下限时
# 按 300 处理（旧配置里的 0 等更小值在运行时抬到 300），高于上限时也按 300 处理。
SETTINGS_PAGE_ID = "mirror.settings"
SHOP_COST_KEY = "shop_cost_threshold"
MIN_SHOP_COST = 300
DEFAULT_SHOP_COST = MIN_SHOP_COST
MAX_SHOP_COST = 99999
# 商店自动动作开关：由镜牢设置页「商店设置」保存（默认开启）。
# 技能替换关闭时不再购买技能替换商品、也不为它普通 Refresh；购买饰品关闭时不再点开饰品商品、
# 也不为找饰品刷新或使用 Keyword Refresh；两者都已关闭时商店只交回上层做离开前的事务。
SHOP_SKILL_REPLACE_KEY = "shop_skill_replace"
SHOP_BUY_GIFTS_KEY = "shop_buy_gifts"
# 「停止刷新的剩余技能或饰品栏位」：商店里未买下的技能替换栏位与未买下的饰品栏位合计只剩不多于这个数时，
# 即使 Cost 高于阈值也不再刷新（刷新只会重掷这几格），直接退出购买循环交回上层离开商店
# （镜牢设置页「商店设置」保存，默认 1）。技能替换栏位也计入，不再要求「刷新只为了饰品」。
# 0 表示不按这条规则提前停止，仍只由 Cost 阈值决定是否刷新。
# 设置键名沿用 shop_stop_gift_slots：页面已保存的旧值继续有效，只改显示名与含义。
SHOP_STOP_GIFT_SLOTS_KEY = "shop_stop_gift_slots"
MIN_STOP_GIFT_SLOTS = 0
DEFAULT_STOP_GIFT_SLOTS = 1
MAX_STOP_GIFT_SLOTS = 8
# 购买循环轮数上限：每轮至少推进一个动作（处理一个弹窗、打开一个商品详情或刷新一次）；
# 每次普通 Refresh 后要重新逐件查看商品（每个饰品占“打开详情 + 判断”两轮），
# 按 Cost 从高位花到阈值需要二十多次刷新估算，留足余量
MAX_ROUNDS = 600
# 同一分支的重复命中上限：技能替换弹窗、Keyword Refresh 弹窗、刷新决策与饰品商品停滞
# 四个分支各自计数，连续命中超过这个次数仍然是同一分支时，在该次动作执行之前抛
# workflow_branch_limit（即允许连续命中 15 次、第 16 次报错）。
# 按开发者要求由原来的 3（连续三次允许、第四次报错）放宽到 15，给现场多留推进余量。
MAX_REPEAT_HITS = 15
# 刷新是否生效的容许次数：刷新前记下商品区签名（Cost、饰品名字集合、Purchased 与买不起位置数），
# 下一次重新识别时签名完全不变就说明这一轮刷新没有改变商品列表。连续这么多轮都没变化时停止购买循环，
# 交回上层离开商店——不再在同一个商品列表上来回决策到 MAX_ROUNDS。
# 现场依据：Run 720 里 step.mirror_shop_refresh 在中文界面把商店页判成「不是商店页」零输入，
# 14 轮 Cost 905 与 5 张饰品卡完全不变，刷新分支反复命中（刷新各分支的连续计数因为后面
# 又处理了一轮商品被重置，原有上限拦不住）。
MAX_NO_EFFECT_REFRESH = 2
# 商店饰品商品：名字行 OCR 的最低分与最短长度
GIFT_NAME_MIN_SCORE = 0.85
GIFT_NAME_MIN_LENGTH = 3
# 技能替换商品的名字形如 Replace X's Skill，饰品商品据此排除
GIFT_SKILL_NAME_KEYWORD = "replace"
# 特殊商店（Super Shop）的「人格技能观测」也是商品卡（同样带 ?? 价格图标），由 step.mirror_shop_skill_replace 处理：
# 它的名字里没有 replace，只能按卡名排除，否则会被当成饰品名字行交给购买饰品，
# 点开后弹出的是底部罪人自选而不是 E.G.O Gift 详情。
# 中文卡名是「人格技能观测」（现场 OCR 实测），英文按 Identity Skill Observation；
# 旧的 skillsearch／技能搜索 是错误译名，只作兼容。
GIFT_SKILL_OBSERVATION_KEYWORDS = (
    "identityskillobservation",
    "skillobservation",
    "人格技能观测",
    "技能观测",
    "skillsearch",
    "技能搜索",
)
# Purchased 标签本身也在商品列表区域里且能通过名字行过滤，不能把它当成一件商品
GIFT_PURCHASED_LABEL_KEYWORD = "purchased"
# 中文界面同一标签是「已购买」（Run 751 现场 1280x720 实测：标签中心 y≈229、名字行 y≈341，
# 与下面这套几何一致）；两种写法都算已买过，不当作商品、也不算未买下。
GIFT_PURCHASED_LABEL_KEYWORDS_ZH = ("已购买",)
# 买不起的商品卡不再显示商品名，而是在同一行（卡片上方）显示 Not Enough Cost 状态标签。
# Run 487 把这个标签当成饰品商品名字行：把它当成未记录饰品反复点开详情，卡片根本点不开、
# 已处理记录也不增加，最后撞上饰品分支的停滞保护。OCR 会读成 Not-Enough-Cost／Not EnoughaCost／
# Not Enough Cost 等变体，因此只按稳定的 notenough 片段识别，并单独记成「买不起」的位置。
GIFT_UNAFFORDABLE_KEYWORDS = ("notenough", "enoughcost")
# 中文界面的同一状态标签是「经费不足」（Run 751 现场 1280x720 实测：标签中心 y≈228、名字行 y≈341，
# 与 Purchased 同一套几何）；旧代码只认英文写法，把「经费不足」当成饰品商品名交给购买。
# 旧写法「费用不足／费用不够」只作兼容。
GIFT_UNAFFORDABLE_KEYWORDS_ZH = ("经费不足", "经费不够", "费用不足", "费用不够")
# 同一张卡片的名字较长时 OCR 会拆成上下两行：横向／纵向都在这个范围内算同一张卡
SAME_CARD_TOLERANCE_X = 60
SAME_CARD_TOLERANCE_Y = 25
# 已处理记录：技能替换与饰品商品各一份，普通 Refresh 后一起清空。
# 技能替换按坐标记录；饰品商品按名字记录（商品被买走后下方商品会上移，名字不变、位置会变），
# 名字为空的旧记录只能按半径判断位置。
RUNTIME_KEY = "mirror.runtime"
SKILL_HANDLED_KEY = "shop_skill_handled"
GIFT_HANDLED_KEY = "shop_gift_handled"
SAME_ITEM_RADIUS = 40
# 技能替换商品卡的名字行比价格图标中心低约 24 像素（1280x720 实测：第一行图标 y≈317、名字 y≈341，
# 第二行 471／495）。价格图标上的 ?? 是动画帧，模板匹配分数会在 0.9 附近抖动（Run 692 同一张
# 人格技能观测卡同一位置从 0.995 掉到不足 0.9，本循环因此把它当成不存在，改去买了饰品），
# 所以本循环同时按商品卡名字行（Replace <罪人>'s Skill 与人格技能观测）识别技能替换商品：
# 名字行反推出的位置与模板命中共用同一套 Purchased／已处理几何。
SKILL_NAME_TO_ICON_DY = 24
# 已处理记录按名字核对：本循环读的是整屏 OCR、step.mirror_shop_gift_pick 读的是商品区局部 OCR，
# 两次独立识别对同一张卡可能只差一两个字母（Run 626：'Plushle' 与 'Plushie'）。记录里存的是
# Step 的写法，本循环的名字永远对不上，同一张已决定不买的卡被反复当成待处理，连续 16 次没有进展后
# 撞上停滞保护。完全相等匹配不上时，允许与记录名字最多差 MAX_NAME_EDITS 次字符修改
# （与 Step 匹配图鉴名字同一档）；太短的名字只按完全相等匹配，避免同名误配。
MAX_NAME_EDITS = 2
MIN_NEAR_NAME_LENGTH = 5
# 饰品商品详情弹窗：标题 Purchase E.G.O Gifts 用素材 mirror/shop/purchase_ego_gifts（351x25）匹配，
# 不再检测底部 Cancel／Purchase 按钮（购买按钮改为固定坐标，见 step.mirror_shop_gift_pick）
DETAIL_TITLE_ASSET = "mirror/shop/purchase_ego_gifts"
DETAIL_TITLE_REGION = {"x": 340, "y": 140, "width": 420, "height": 60}
DETAIL_TITLE_THRESHOLD = 0.85
# 中文界面标题是「购买E.G.O饰品」（Run 713 现场文字中心 (546,168)），模板不命中时
# 按标题区同时含「购买」「饰品」判定
DETAIL_TITLE_KEYWORDS_ZH = ("购买", "饰品")
# 购买后的到手弹窗 E.G.O Gift GET!：用素材 mirror/ego_gift_get（430x34 的标题横幅）做原尺寸模板匹配，
# 不再读标题文字（也不再整屏 OCR 兜底）；区域与阈值跟 task.mirror 的 gift_get 判定保持一致
GIFT_GET_ASSET = "mirror/ego_gift_get"
GIFT_GET_REGION = {"x": 380, "y": 130, "width": 520, "height": 110}
GIFT_GET_THRESHOLD = 0.85
# 已买过（Purchased）的商品卡被再点一次时，游戏弹的是只读的 E.G.O Gift Info 弹窗（只有 Confirm）：
# 它压暗商店页，刷新按钮模板与 Shop 标题都会失效，旧实现直接返回「已不是商店页」（Run 487），
# task.mirror 却每轮仍判为商店，连续 4 次后撞上分支上限。标题区与按钮区与
# step.mirror_shop_gift_pick 保持一致：按钮区只覆盖 y>=500 的 Confirm，
# 购买弹窗的 Cancel／Purchase 在 y≈468~497，不会被误判。
GIFT_INFO_TITLE_REGION = {"x": 520, "y": 160, "width": 240, "height": 46}
GIFT_INFO_TITLE_KEYWORD = "egogiftinfo"
# 中文界面标题是「E.G.O饰品信息」一类写法，标题区同时出现「饰品」与「信息」即算命中
GIFT_INFO_TITLE_KEYWORDS_ZH = ("饰品", "信息")
GIFT_INFO_BUTTON_REGION = {"x": 430, "y": 500, "width": 400, "height": 70}
GIFT_INFO_CONFIRM_LABEL = "confirm"
# 中文界面按钮是「确认」
GIFT_INFO_CONFIRM_WORDS = ("confirm", "确认")
# Keyword Refresh 弹窗（与技能替换弹窗一样盖住 Shop 标题、Cost 与商品区）：
# 标题与底部按钮都从本轮那一次整屏 OCR 的结果里按区域过滤，不再用标题模板
# mirror/shop/shop_keyword_refresh（素材只带 en 标签，中文界面不命中；Run 828 因此把中文弹窗
# 当成「已离开商店」退出购买循环，弹窗最后被融合流程误当成流派选择确认了一次）。
# 中文标题是「商店 - 关键词刷新」（Run 828 现场文字中心 (530,128)）、底部按钮「取消」「刷新」；
# 融合页的关键词选择弹窗标题含「选择」、底部是「取消／确认」，不会命中这里。
KEYWORD_POPUP_TITLE_REGION = {"x": 200, "y": 95, "width": 860, "height": 70}
KEYWORD_POPUP_BUTTON_REGION = {"x": 350, "y": 535, "width": 600, "height": 65}
# Server Error 弹窗与右上角 Connecting 等加载过渡都不在这里单独识别：
# step.detect_normal_transition 已按同一区域判定，错误交恢复规则 recovery.popup_server_error，
# 加载过渡交 step.wait_normal_transition 等待；循环里不再维护第二份特征表。


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，避免 OCR 断行或断字影响文字匹配。"""
    return normalize_match_text(text)


def _screen_items(ctx: RunContext) -> list[dict]:
    """对当前帧整屏 OCR 一次，返回全部条目；本轮区域文字判断都从这份结果里过滤。"""
    return list((ctx.action("observe.ocr") or {}).get("items") or [])


def _in_region(item: dict, region: dict[str, int]) -> bool:
    """该 OCR 条目的中心是否落在给定区域。"""
    center = item.get("centerxy") or (0, 0)
    x, y = int(center[0]), int(center[1])
    return (
        int(region["x"]) <= x <= int(region["x"]) + int(region["width"])
        and int(region["y"]) <= y <= int(region["y"]) + int(region["height"])
    )


def _items_text(items: list[dict], region: dict[str, int]) -> str:
    """从整屏 OCR 结果里挑出中心落在该区域的条目，返回规范化小写文本。"""
    texts = [str(item.get("text", "")) for item in items if _in_region(item, region)]
    return _norm(" ".join(text for text in texts if text))


def _region_text(ctx: RunContext, region: dict[str, int]) -> str:
    """兼容旧调用：没有整屏结果时自己识别当前帧一次；循环里统一改用 _items_text。"""
    return _items_text(_screen_items(ctx), region)


def _items(
    ctx: RunContext,
    ocr_texts: list[str] | None,
    ocr_centers: list[list[int]] | None,
) -> list[dict]:
    """把调用方同一帧的 OCR 文字／中心点还原成条目；没传就自己读一次当前帧（不刷新截图）。"""
    if ocr_texts is None or ocr_centers is None or len(ocr_texts) != len(ocr_centers):
        return _screen_items(ctx)
    return [
        {"text": text, "centerxy": point}
        for text, point in zip(ocr_texts, ocr_centers) if len(point) == 2
    ]


def condition(
    ctx: RunContext,
    *,
    kind: Literal["page", "keyword_popup"] = "page",
    title: str | None = None,
    tabs: str | None = None,
    ocr_texts: list[str] | None = None,
    ocr_centers: list[list[int]] | None = None,
) -> bool:
    """商店页观察函数，按 kind 提供两种判据（都只识别、不点击）：

    - page（默认）：左上角 Shop 标题 + 左下角至少两类页签才算商店，不把刷新按钮作为页面依据；
    - keyword_popup：Keywords Refresh 弹窗（与 _keyword_popup_open 同一份实现），供上层把
      「商店 - 关键词刷新」也按商店页分派，不再各自维护标题区域与关键词表。
    调用方本帧已有整屏 OCR 时传 ocr_texts／ocr_centers 复用，不重复识别。
    """
    if kind == "keyword_popup":
        return _keyword_popup_open(_items(ctx, ocr_texts, ocr_centers))
    if title is None or tabs is None:
        items = _items(ctx, ocr_texts, ocr_centers)
        title = _items_text(items, SHOP_TITLE_REGION)
        tabs = _items_text(items, SHOP_TABS_REGION)
    title, tabs = _norm(title), _norm(tabs)
    tab_count = sum(
        any(word in tabs for word in labels)
        for labels in (("enhance", "强化"), ("fuse", "合成"), ("sell", "售卖"))
    )
    return (SHOP_TITLE_KEYWORD in title or "商店" in title) and tab_count >= 2


def _super_shop(items: list[dict]) -> bool:
    """
    当前帧是否为超级商店（Super Shop）：左上角标题区域读到 supershop（英文）或「特殊商店」（中文）。
    普通商店的标题只有 Shop／商店，因此这一条只在超级商店成立；区域与普通商店标题相同，
    都用本轮整屏 OCR 的结果过滤，不额外识别一帧。
    中文标题必须是「特殊商店」：早期按猜测写成「超级商店」，中文界面永远匹配不上，
    滚动第二屏的分支因此从未触发（Run 857 现场标题 OCR 为「特殊商店」）。
    """
    title = _items_text(items, SHOP_TITLE_REGION)
    return SUPER_SHOP_TITLE_KEYWORD in title or any(
        word in title for word in SUPER_SHOP_TITLE_KEYWORDS_ZH
    )


def _popup_open(items: list[dict]) -> bool:
    """
    当前帧是否已打开技能替换弹窗（它会盖住 Cost 显示与刷新按钮）。
    中文界面的标题是「替换<罪人>的技能」、按钮是「取消」加「确认」或成交确认页的「购买」
    （Run 709 实测），因此标题与按钮都按中英两种写法判断。
    """
    text = _items_text(items, SKILL_POPUP_REGION)
    if all(word in text for word in SKILL_POPUP_KEYWORDS):
        return True
    if all(word in text for word in SKILL_POPUP_KEYWORDS_ZH):
        return True
    actions = _items_text(items, SKILL_POPUP_ACTION_REGION)
    has_cancel = any(word in actions for word in SKILL_POPUP_CANCEL_WORDS)
    has_confirm = any(word in actions for word in SKILL_POPUP_CONFIRM_WORDS)
    return has_cancel and has_confirm


def _keyword_popup_open(items: list[dict]) -> bool:
    """
    本轮整屏 OCR 是否读到商店的关键词刷新弹窗：标题区同时含「关键词」与「刷新」
    （英文 keyword／refresh）为主，底部按钮区同时读到「取消」与「刷新」（英文 Cancel／Refresh）为后备。
    融合页的关键词选择弹窗标题含「选择」、底部是「取消／确认」，两个判据都不命中。
    """
    title = _items_text(items, KEYWORD_POPUP_TITLE_REGION)
    if ("关键词" in title and "刷新" in title) or ("keyword" in title and "refresh" in title):
        return True
    actions = _items_text(items, KEYWORD_POPUP_BUTTON_REGION)
    has_cancel = "取消" in actions or "cancel" in actions
    has_commit = "刷新" in actions or "refresh" in actions
    return has_cancel and has_commit


def _cost(items: list[dict]) -> int | None:
    """从本轮整屏 OCR 结果里读当前持有的 Cost：把硬币右侧的数字按横向顺序拼起来；读不到返回 None。"""
    parts: list[tuple[int, str]] = []
    for item in items:
        if not _in_region(item, COST_REGION):
            continue
        digits = re.sub(r"[^0-9]", "", str(item.get("text", "")))
        if digits:
            parts.append((int(item["centerxy"][0]), digits))
    if not parts:
        return None
    parts.sort()
    text = "".join(digits for _, digits in parts)
    return int(text) if text.isdigit() else None


def _threshold(ctx: RunContext) -> int:
    """读取镜牢设置页「商店设置」里的 Cost 阈值；它只限制刷新，不限制买商品。
    需要刷新而当前 Cost 不高于它时就不再刷新、退出购买循环；
    页面下限是 MIN_SHOP_COST（300）：缺失、非法或低于 300 时按 300 处理，高于上限时也按 300 处理。
    """
    page = (ctx.run_state.settings or {}).get(SETTINGS_PAGE_ID)
    raw = page.get(SHOP_COST_KEY) if isinstance(page, dict) else None
    text = str(raw if raw is not None else DEFAULT_SHOP_COST).strip()
    if not text.isdigit():
        ctx.log(
            f"商店设置的 Cost 阈值 {raw!r} 不是非负整数，按 {DEFAULT_SHOP_COST} 处理",
            level="warning",
        )
        return DEFAULT_SHOP_COST
    value = int(text)
    if value < MIN_SHOP_COST:
        ctx.log(
            f"商店设置的 Cost 阈值 {value} 低于下限 {MIN_SHOP_COST}，按 {MIN_SHOP_COST} 处理",
            level="warning",
        )
        return MIN_SHOP_COST
    if value > MAX_SHOP_COST:
        ctx.log(
            f"商店设置的 Cost 阈值 {value} 超出上限 {MAX_SHOP_COST}，按 {DEFAULT_SHOP_COST} 处理",
            level="warning",
        )
        return DEFAULT_SHOP_COST
    return value


def _switch(ctx: RunContext, key: str) -> bool:
    """读取镜牢设置页「商店设置」的自动动作开关；缺失或非布尔值时按开启处理（保持原有行为）。"""
    page = (ctx.run_state.settings or {}).get(SETTINGS_PAGE_ID)
    raw = page.get(key) if isinstance(page, dict) else None
    return raw if isinstance(raw, bool) else True


def _stop_slots(ctx: RunContext) -> int:
    """读取镜牢设置页「商店设置」的「停止刷新的剩余技能或饰品栏位」。

    这个值同时约束技能替换与饰品两种栏位；缺失、非法或超过上限时按默认值 1 处理
    （0 合法，表示不提前停止）。
    """
    page = (ctx.run_state.settings or {}).get(SETTINGS_PAGE_ID)
    raw = page.get(SHOP_STOP_GIFT_SLOTS_KEY) if isinstance(page, dict) else None
    text = str(raw if raw is not None else DEFAULT_STOP_GIFT_SLOTS).strip()
    if not text.isdigit():
        ctx.log(
            f"商店设置的停止刷新剩余技能或饰品栏位 {raw!r} 不是非负整数，"
            f"按 {DEFAULT_STOP_GIFT_SLOTS} 处理",
            level="warning",
        )
        return DEFAULT_STOP_GIFT_SLOTS
    value = int(text)
    if value > MAX_STOP_GIFT_SLOTS:
        ctx.log(
            f"商店设置的停止刷新剩余技能或饰品栏位 {value} 超出上限 {MAX_STOP_GIFT_SLOTS}，"
            f"按 {DEFAULT_STOP_GIFT_SLOTS} 处理",
            level="warning",
        )
        return DEFAULT_STOP_GIFT_SLOTS
    return value


def _labeled(labels: list[tuple[int, int]], center) -> bool:
    """
    参照点（商品名字行或技能替换价格图标中心）上方是否读到 Purchased 标签。
    labels 是商品区那一次 OCR 读到的全部 Purchased 标签中心，这里只做几何比对、不再单独 OCR；
    两种参照点共用 PURCHASED_TOLERANCE_X／PURCHASED_TOP／PURCHASED_BOTTOM 一套区间；
    参照点缺失时按已买过处理，避免对未知位置重复输入。
    """
    if not center:
        return True
    x, y = int(center[0]), int(center[1])
    return any(
        abs(label_x - x) <= PURCHASED_TOLERANCE_X
        and PURCHASED_TOP <= label_y - y <= PURCHASED_BOTTOM
        for label_x, label_y in labels
    )


def _gift_info_open(items: list[dict]) -> bool:
    """
    当前帧是否叠着只读的 E.G.O Gift Info 弹窗（点已买过的商品卡会弹出）。
    标题 E.G.O Gift Info／中文「E.G.O饰品信息」为主；标题漏识别时用按钮区的 Confirm／确认 兜底。
    该按钮区只覆盖 y>=500，购买弹窗的 Cancel／Purchase 在 y≈468~497，且详情弹窗不再检测按钮，
    因此不会再被误判成这个弹窗。
    """
    title = _items_text(items, GIFT_INFO_TITLE_REGION)
    if GIFT_INFO_TITLE_KEYWORD in title:
        return True
    if all(word in title for word in GIFT_INFO_TITLE_KEYWORDS_ZH):
        return True
    labels = {
        _norm(item.get("text", "")) for item in items if _in_region(item, GIFT_INFO_BUTTON_REGION)
    }
    return any(word in label for word in GIFT_INFO_CONFIRM_WORDS for label in labels)


def _record(ctx: RunContext, key: str) -> list:
    """读取镜牢运行时状态里的一类已处理位置记录；缺失时返回空列表。"""
    runtime = (ctx.run_state.settings or {}).get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        return []
    record = runtime.get(key)
    return record if isinstance(record, list) else []


def _reset_skill_positions(ctx: RunContext) -> None:
    """
    商品列表滚动后清空技能替换的按坐标记录：滚动让所有卡片的屏幕坐标整体位移，
    旧坐标会落到别的卡片上（把未处理的卡当成已处理而漏买，或让已处理的卡被重复派发）。
    饰品记录按名字保存、不受滚动影响，因此不动它。
    """
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法清空滚动后的技能替换坐标记录", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        return
    previous = runtime.get(SKILL_HANDLED_KEY)
    runtime[SKILL_HANDLED_KEY] = []
    ctx.log(
        f"商品列表已滚动，技能替换按坐标的已处理记录由 {previous} 清空重新评估"
        "（饰品记录按名字保存，不受滚动影响，继续保留）"
    )


def _recorded(record: list, center) -> bool:
    """该位置是否已在记录里：商品被消费后下方商品会上移，因此按坐标半径判断。"""
    if not center:
        return True
    for item in record:
        if not isinstance(item, dict) or item.get("x") is None or item.get("y") is None:
            continue
        if (
            abs(int(center[0]) - int(item["x"])) <= SAME_ITEM_RADIUS
            and abs(int(center[1]) - int(item["y"])) <= SAME_ITEM_RADIUS
        ):
            return True
    return False


def _count(value) -> int:
    """把 Step 返回的计数字符串（'0'、'2'）解析成整数；缺失或不是整数字符串时按 0 处理。"""
    text = str(value if value is not None else "").strip()
    if not text.lstrip("-").isdigit():
        return 0
    return int(text)


# 待处理队列：一次商品区检测后，把这一屏要处理的商品排成处理顺序放进队列，逐轮 pop 一件处理，
# 队列空了才重新检测。技能替换商品排在前、饰品排在后（开发者要求）；两类内部都按商品区位置从后往前——
# 商品被买走后它后面的卡片会整体前移，先处理位置靠后的卡片，队列里其余（更靠前）的坐标才仍然有效。
QUEUE_KIND_SKILL = "skill"
QUEUE_KIND_GIFT = "gift"
# 判断「排在已买走商品后面」的行容差：同一行的卡片 y 基本相同，相邻一行差约 153 像素
QUEUE_ROW_TOLERANCE = 30


def _queue_stack(
    pending_skill: list, pending_gift: list[tuple[int, int, str, bool]]
) -> list[dict]:
    """
    把这一帧要处理的商品排成队列（栈：最后一个元素是下一件要处理的）。
    处理顺序由开发者规定：技能替换商品在前、饰品在后；两类内部都按商品区位置从后往前——
    先买 y 坐标大的行（行后），同一行里先买 x 坐标大的列（列后），行内也是从右往左。
    这样先买走靠后的商品，队列里其余（更靠前）的坐标才仍然有效。
    传进来的饰品已经过 step.mirror_shop_gift_decision 判定，只有结论为「买」的才会入队。
    """
    skills = sorted(
        (hit for hit in pending_skill if hit.get("centerxy")),
        key=lambda hit: (int(hit["centerxy"][1]), int(hit["centerxy"][0])),
        reverse=True,
    )
    gifts = sorted(pending_gift, key=lambda card: (int(card[1]), int(card[0])), reverse=True)
    order = [
        {
            "kind": QUEUE_KIND_SKILL,
            "x": int(hit["centerxy"][0]),
            "y": int(hit["centerxy"][1]),
            "name": "",
        }
        for hit in skills
    ] + [
        {"kind": QUEUE_KIND_GIFT, "x": int(x), "y": int(y), "name": str(text)}
        for x, y, text, _ in gifts
    ]
    # 栈：pop() 取到的是 order 的第一个元素，也就是处理顺序里的下一件
    return list(reversed(order))


def _drop_shifted(pending: list[dict], x: int, y: int) -> int:
    """
    买入一件商品后，商品会移到最后、它后面的卡片整体前移：队列里排在它后面（更靠下，或同行更靠右）
    的坐标已经不可信，直接丢掉，等队列空了重新检测商品区时再补回来；更靠前的坐标不受影响。
    返回丢掉的数量。
    """
    kept = [
        entry
        for entry in pending
        if not (
            int(entry["y"]) > y + QUEUE_ROW_TOLERANCE
            or (
                abs(int(entry["y"]) - y) <= QUEUE_ROW_TOLERANCE
                and int(entry["x"]) > x
            )
        )
    ]
    dropped = len(pending) - len(kept)
    pending[:] = kept
    return dropped


def _clear_queue(ctx: RunContext, pending: list[dict], reason: str) -> None:
    """清空待处理队列并记录原因：商品列表重掷／滚动或坐标失效后，队列里的位置不再可信。"""
    if not pending:
        return
    dropped = len(pending)
    pending.clear()
    ctx.log(
        f"{reason}：清空待处理队列（丢弃 {dropped} 件未处理的坐标），下一轮重新检测商品区"
    )


def _shelf_signature(
    cards: list[tuple[int, int, str, bool]],
    labels: list[tuple[int, int]],
    skill_hits: list,
    blocked: list[tuple[int, int]],
    cost: int,
) -> tuple:
    """
    商品区签名：Cost、饰品名字集合（按名字排序）、Purchased 标签数、Not Enough Cost 位置数、
    技能替换商品数。刷新前后签名完全相同就说明刷新没有改变商品列表（商品位置会变，所以不用坐标）。
    """
    names = sorted(_norm(text) for _, _, text, _ in cards)
    return (int(cost), tuple(names), len(labels), len(skill_hits), len(blocked))


def _edit_distance(left: str, right: str, limit: int) -> int | None:
    """有界编辑距离：返回把 left 改成 right 需要的最少字符增删改次数，超过 limit 时返回 None。"""
    if abs(len(left) - len(right)) > limit:
        return None
    previous = list(range(len(right) + 1))
    for row, left_char in enumerate(left, start=1):
        current = [row]
        for column, right_char in enumerate(right, start=1):
            cost = 0 if left_char == right_char else 1
            current.append(
                min(previous[column] + 1, current[column - 1] + 1, previous[column - 1] + cost)
            )
        previous = current
        if min(previous) > limit:
            # 这一行已经全部超过阈值，往下只会更差
            return None
    best = previous[-1]
    return best if best <= limit else None


def _near_record_name(names: dict[str, int], name: str) -> tuple[str, int] | None:
    """
    在已处理记录里找同一件商品的另一种 OCR 写法，返回 (记录里的名字, 字符修改次数) 或 None。
    本循环整屏 OCR 与 Step 的商品区局部 OCR 是两次独立识别，同一张卡可能差一两个字母
    （Run 626：'Little and To-be-Naughty Plushle' 对记录里的 '...Plushie'），完全相等匹配不上
    就会把已经决定过的卡片反复当成待处理。名字太短时只按完全相等匹配，避免误配。
    """
    if len(name) < MIN_NEAR_NAME_LENGTH:
        return None
    best: tuple[int, str] | None = None
    for candidate, count in names.items():
        if count <= 0 or len(candidate) < MIN_NEAR_NAME_LENGTH:
            continue
        distance = _edit_distance(candidate, name, MAX_NAME_EDITS)
        if distance is None:
            continue
        if best is None or distance < best[0]:
            best = (distance, candidate)
    return (best[1], best[0]) if best else None


def _pending_gifts(
    ctx: RunContext, cards: list[tuple[int, int, str, bool]]
) -> list[tuple[int, int, str, bool]]:
    """
    本次商店还没处理过的饰品商品。饰品商品按名字核对已处理记录：商品被买走后下方商品会上移，
    名字不变、位置会变；同名商品各算一次，避免一件买走后同名的另一件被跳过；
    名字为空的旧记录只能按坐标核对；完全相等匹配不上时再按 OCR 变体（最多差 MAX_NAME_EDITS
    次字符修改）核对，避免两次 OCR 的写法差异让同一张卡被反复当成待处理。
    返回的卡片保持商品区的从上到下、从左到右顺序。
    """
    names: dict[str, int] = {}
    legacy: list[dict] = []
    for item in _record(ctx, GIFT_HANDLED_KEY):
        if not isinstance(item, dict):
            continue
        name = _norm(item.get("name") or "")
        if name:
            names[name] = names.get(name, 0) + 1
        else:
            legacy.append(item)
    pending: list[tuple[int, int, str, bool]] = []
    for x, y, text, purchased in cards:
        name = _norm(text)
        if name and names.get(name, 0) > 0:
            names[name] = names[name] - 1
            continue
        if name:
            near = _near_record_name(names, name)
            if near is not None:
                names[near[0]] = names[near[0]] - 1
                # 两次 OCR 的写法差异属正常识别细节，按 debug 记录（开发者要求）
                ctx.log(
                    f"饰品商品 {text!r} 与已处理记录里的 {near[0]!r} 只差 {near[1]} 次字符修改，"
                    "按同一件已决定过的商品跳过（整屏 OCR 与商品区局部 OCR 的写法不同）",
                    level="debug",
                )
                continue
        if not name and _recorded(legacy, (x, y)):
            continue
        pending.append((x, y, text, purchased))
    return pending


def _mark_gift_handled(ctx: RunContext, name: str, x: int, y: int, reason: str) -> None:
    """
    记录一件「已经判定过、不买」的饰品商品：与 step.mirror_shop_gift_pick 购买时写的记录同一份
    （同一个 RunState 键与同一套字段），按名字核对，所以这件商品之后重新扫到也不会被派发。
    reason 只作现场依据保存，不参与匹配。
    """
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法记录商店饰品判定结果", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    record = runtime.get(GIFT_HANDLED_KEY)
    if not isinstance(record, list):
        record = []
    record.append(
        {
            "name": str(name or ""),
            "x": int(x),
            "y": int(y),
            "bought": False,
            "reason": str(reason),
        }
    )
    runtime[GIFT_HANDLED_KEY] = record
    settings[RUNTIME_KEY] = runtime


def _decide_gifts(
    ctx: RunContext, pending: list[tuple[int, int, str, bool]]
) -> list[tuple[int, int, str, bool]]:
    """
    排队之前先把这一屏待处理的饰品一次判完：把全部名字交给 step.mirror_shop_gift_decision
    （纯文字判定，不截图、不做输入），只把结论为「买」的商品留在队列里。
    结论为「不买」的立即写进已处理记录（与 Step 购买时写的是同一份记录），既不派发、也不再截图识别——
    这些卡片本来就不产生任何输入，过去每件都要一次截图加四次识别，纯属白花（Run 1026 实测）。
    返回要买的卡片，保持商品区原来的顺序（真正的处理顺序由 _queue_stack 决定）。
    """
    if not pending:
        return []
    result = ctx.call(
        "step.mirror_shop_gift_decision", names=[str(text) for _, _, text, _ in pending]
    ) or {}
    decisions = [str(value) for value in (result.get("decisions") or [])]
    reasons = [str(value) for value in (result.get("reasons") or [])]
    if len(decisions) != len(pending) or len(reasons) != len(pending):
        # 判定结果与商品数对不上属于实现错误：这一屏全部按不买处理，宁可不买也不乱花 Cost
        ctx.log(
            f"饰品判定返回 {len(decisions)} 个结论／{len(reasons)} 条原因，与待处理 {len(pending)} 件不符："
            "这一屏全部按不买处理，不派发任何购买",
            level="error",
            screenshot=True,
        )
        decisions = ["skip"] * len(pending)
        reasons = ["判定结果与商品数量不符"] * len(pending)
    buys: list[tuple[int, int, str, bool]] = []
    for index, (x, y, text, purchased) in enumerate(pending):
        if decisions[index] == "buy":
            buys.append((x, y, text, purchased))
            continue
        _mark_gift_handled(ctx, text, x, y, reasons[index])
    if buys:
        ctx.log(
            f"饰品判定完成：{len(pending)} 件里要买 {len(buys)} 件（"
            + "、".join(f"{text!r}@({x},{y})" for x, y, text, _ in buys)
            + f"），不买 {len(pending) - len(buys)} 件已记入已处理记录、不再派发"
        )
    else:
        ctx.log(
            f"饰品判定完成：{len(pending)} 件都不买，全部记入已处理记录、不再派发（本屏不产生购买输入）"
        )
    return buys


def _scan_shelf(
    ctx: RunContext, items: list[dict]
) -> tuple[list[tuple[int, int, str, bool]], list[tuple[int, int]], list[tuple[int, int]]]:
    """
    对当前帧商品区做一次局部 OCR，同时读出饰品商品名字行与卡片上方的状态标签：
    - 名字行只保留有字母且长度、分数达标的文字，价格数字与单字符噪声因此被过滤；
      Replace … Skill 属于技能替换商品，Purchased 标签本身也不能当成一件商品，两者都排除；
      Super Shop 的「人格技能观测」也是技能替换类商品（点开是底部署人自选），同样排除；
    - Purchased 标签只记中心坐标，用来判断某张卡或某个价格图标是否已买过；
    - Not Enough Cost 标签买不起的商品卡名字行常被状态标签挡住，读不出商品名、也点不开详情，
      单独记成「买不起」的位置，既不当作商品名，也不当作待处理商品；
      名字行仍然读得出来时（标签就在名字行正上方，与 Purchased 同一套几何关系）也按买不起处理，
      否则子流程会反复派它去购买，每次只弹只读的 E.G.O Gift Info（Run 487）；
    - 名字行与 Purchased 标签按几何位置配对，不再对每张卡各做一次局部 OCR。
    返回 ([(名字行中心 x, 名字行中心 y, 文字, 是否已买过)], [Purchased 标签中心 ...],
    [买不起标签中心 ...])，都按坐标排序。
    """
    cards: list[tuple[int, int, str]] = []
    labels: list[tuple[int, int]] = []
    blocked: list[tuple[int, int]] = []
    for item in items:
        if not _in_region(item, SHOP_ITEM_REGION):
            continue
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        flat = _norm(text)
        center = item.get("centerxy") or (0, 0)
        x, y = int(center[0]), int(center[1])
        if GIFT_PURCHASED_LABEL_KEYWORD in flat or any(
            word in flat for word in GIFT_PURCHASED_LABEL_KEYWORDS_ZH
        ):
            labels.append((x, y))
            continue
        if any(
            keyword in flat
            for keyword in (*GIFT_UNAFFORDABLE_KEYWORDS, *GIFT_UNAFFORDABLE_KEYWORDS_ZH)
        ):
            # 买不起的商品卡：名字行被 Not Enough Cost 状态标签取代，不能当成商品名
            blocked.append((x, y))
            continue
        if len(flat) < (2 if any(ord(c) > 127 for c in flat) else GIFT_NAME_MIN_LENGTH):
            continue
        if float(item.get("score") or 0.0) < GIFT_NAME_MIN_SCORE:
            continue
        if not any(char.isalpha() for char in text):
            continue
        if GIFT_SKILL_NAME_KEYWORD in flat or ("替换" in flat and "技能" in flat):
            continue
        if any(word in flat for word in GIFT_SKILL_OBSERVATION_KEYWORDS):
            # 人格技能观测是技能替换类商品（由 step.mirror_shop_skill_replace 处理），不能当饰品买
            continue
        if any(
            abs(x - kept[0]) <= SAME_CARD_TOLERANCE_X and abs(y - kept[1]) <= SAME_CARD_TOLERANCE_Y
            for kept in cards
        ):
            # 同一张卡的名字被 OCR 拆成上下两行：拼成一条，锚点保留最上面那一行
            for index, kept in enumerate(cards):
                if (
                    abs(x - kept[0]) <= SAME_CARD_TOLERANCE_X
                    and abs(y - kept[1]) <= SAME_CARD_TOLERANCE_Y
                ):
                    if y < kept[1]:
                        cards[index] = (x, y, f"{text} {kept[2]}")
                    else:
                        cards[index] = (kept[0], kept[1], f"{kept[2]} {text}")
                    break
            continue
        cards.append((x, y, text))
    labels.sort()
    blocked.sort()
    # 买不起的商品卡：状态标签就在名字行正上方，与 Purchased 同一套几何关系。
    # 这类卡的名字行仍读得出来时（Run 487 的 Thunderbranch）不能当成待买饰品，
    # 否则本循环每轮都派它去购买，点开只弹只读的 E.G.O Gift Info，已处理记录不增加。
    # 它们仍保留在 blocked 里：既不算待处理饰品，也不算「全部买下」，刷新决策照旧考虑买不起的位置。
    unaffordable = [(x, y, text) for x, y, text in cards if _labeled(blocked, (x, y))]
    if unaffordable:
        # 买不起的商品卡属正常识别细节，按 debug 记录（开发者要求）
        ctx.log(
            "商品区这些名字行上方是 Not Enough Cost（Cost 不够买），按买不起处理、不派购买："
            + "; ".join(f"{text!r}@({x},{y})" for x, y, text in unaffordable),
            level="debug",
        )
        cards = [(x, y, text) for x, y, text in cards if not _labeled(blocked, (x, y))]
    paired = [(x, y, text, _labeled(labels, (x, y))) for x, y, text in cards]
    paired.sort(key=lambda entry: (entry[1], entry[0]))
    return paired, labels, blocked


def _is_skill_card_name(flat: str) -> bool:
    """
    已规范化的商品卡名字是否属于技能替换类商品：英文 Replace <罪人>'s Skill／Identity Skill Observation，
    中文「替换<罪人>的技能」／「人格技能观测」。本循环靠它把技能替换商品从饰品商品里排除。
    """
    if any(word in flat for word in GIFT_SKILL_OBSERVATION_KEYWORDS):
        return True
    if GIFT_SKILL_NAME_KEYWORD in flat and "skill" in flat:
        return True
    return "替换" in flat and "技能" in flat


def _skill_name_hits(items: list[dict]) -> list[dict]:
    """
    从本轮整屏 OCR 结果里按商品卡名字找出技能替换商品（Replace <罪人>'s Skill 与人格技能观测），
    返回与价格图标模板命中同形状的列表（centerxy 是按名字行反推的价格图标中心）。
    名字行是同一张卡更稳定的判据：价格图标是动画帧，模板匹配会偶发掉到阈值以下（Run 692）。
    """
    hits: list[dict] = []
    for item in items:
        if not _in_region(item, SHOP_ITEM_REGION):
            continue
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        flat = _norm(text)
        if not _is_skill_card_name(flat):
            continue
        center = item.get("centerxy") or (0, 0)
        hits.append({"centerxy": [int(center[0]), int(center[1]) - SKILL_NAME_TO_ICON_DY]})
    return hits


def _merge_skill_hits(matched: list[dict], named: list[dict]) -> list[dict]:
    """把按名字行反推的命中并入模板命中；同一张卡（SAME_ITEM_RADIUS 内）只保留模板命中。"""
    merged = [hit for hit in matched if hit.get("centerxy")]
    for hit in named:
        if any(
            abs(int(hit["centerxy"][0]) - int(kept["centerxy"][0])) <= SAME_ITEM_RADIUS
            and abs(int(hit["centerxy"][1]) - int(kept["centerxy"][1])) <= SAME_ITEM_RADIUS
            for kept in merged
        ):
            continue
        merged.append(hit)
    return merged


def _detail_open(ctx: RunContext, items: list[dict]) -> bool:
    """当前帧是否已打开饰品商品详情：英文标题横幅模板，或中文标题区同时含「购买」「饰品」。
    文字判据用调用方本轮那份整屏 OCR 结果，不再自己整屏识别一次（没弹窗时那一帧是白花的）。"""
    if ctx.action(
        "observe.match_asset",
        asset=DETAIL_TITLE_ASSET,
        region=DETAIL_TITLE_REGION,
        threshold=DETAIL_TITLE_THRESHOLD,
    ):
        return True
    title = _items_text(items, DETAIL_TITLE_REGION)
    return all(word in title for word in DETAIL_TITLE_KEYWORDS_ZH)


def _gift_get(ctx: RunContext) -> bool:
    """当前帧是否叠着购买后的 E.G.O Gift GET! 到手弹窗：只用素材 mirror/ego_gift_get 匹配标题横幅（含 zh 图）。"""
    return bool(
        ctx.action(
            "observe.match_asset",
            asset=GIFT_GET_ASSET,
            region=GIFT_GET_REGION,
            threshold=GIFT_GET_THRESHOLD,
        )
    )


def _gift_round(ctx: RunContext, state: dict[str, int]) -> None:
    """
    饰品商品分支的停滞保护：已处理商品数没有增加、连续命中超过 MAX_REPEAT_HITS 次时在执行前报错。
    每件饰品本来就各占一轮（完全符合的直接买或排除，模糊命中的多一轮详情复核），
    所以不能只用分支计数，要看已处理商品数是否真的增加了。
    """
    current = len(_record(ctx, GIFT_HANDLED_KEY)) + len(_record(ctx, SKILL_HANDLED_KEY))
    if current == state.get("progress"):
        state["hits"] = int(state.get("hits", 0)) + 1
    else:
        state["hits"] = 1
    state["progress"] = current
    if state["hits"] > MAX_REPEAT_HITS:
        raise ExecutionFailure(
            "workflow_branch_limit",
            f"饰品商品连续 {MAX_REPEAT_HITS + 1} 次命中但已处理位置没有增加",
        )


def _detail_branch(ctx: RunContext, round_index: int, state: dict[str, int]) -> None:
    """
    详情页残留分支：买不买已经在商品区按名字决定过（本步不再用详情复核名字），
    所以这里只让 Step 按一次 Enter 退出详情。
    """
    _gift_round(ctx, state)
    ctx.log(
        f"第{round_index}轮：饰品商品详情还开着（本次调用没有待处理的商品），"
        "交给 Step 按一次 Enter 退出"
    )
    ctx.call("step.mirror_shop_gift_pick")


@sub_workflow
def execute(ctx: RunContext) -> dict[str, str | bool]:
    """
    观察驱动的商店购买循环：每轮先截图，再按当前画面选一个动作，动作后重新观察。
    商品处理是「检测一次 → 队列逐个处理」：队列为空时用这一次商品区检测把待处理商品排成队列
    （技能替换商品在前、饰品在后，各自按位置从后往前），之后每轮从队列 pop 一件交给对应 Step：
    step.mirror_shop_skill_replace（先从商品卡名字读出罪人，本场队伍没勾选就不开弹窗）与
    step.mirror_shop_gift_pick（按图鉴名字决定买与不买，没有完全相等、只差不超过两次字符修改时
    只记 warning，不纠正判定）直接按队列给的名字与坐标点击，不再自己扫描商品区；
    队列空了才重新检测商品区、重新排队列。队列派发的买入在同一次调用里确认到手弹窗，
    买走一件后队列里排在它后面的坐标会失效，直接从队列移除，等重新检测时补回来。
    - Server Error 弹窗由 step.detect_normal_transition 统一识别并抛错，本循环不重复识别；
    - 不在商店页且没有技能替换弹窗、饰品详情 → completed=False（商店页缺失）；
    - 购买后的 E.G.O Gift GET! 到账弹窗、饰品详情残留开着 → 调一次 shop_gift_pick
      （确认到账弹窗，或按一次 Enter 退出没有待处理目标的详情）；
      队列派发时 Step 已在同一次调用里确认到手弹窗，这条分支只处理漏确认的弹窗；
    - 只读的 E.G.O Gift Info 弹窗开着（点已买过的商品卡会弹出，会压暗商店页）→
      同样调一次 shop_gift_pick 点一次 Confirm 关掉，不当作已离开商店；
    - 技能替换弹窗开着（上一次调用没走完）→ 调一次 skill_replace 继续推进到成交；
    - Keyword Refresh 弹窗开着（上一次调用没走完）→ 调一次 keyword_refresh：按本队流派选关键词、
      再点一次弹窗里的 Refresh（已点过就不再点，避免重复扣 Cost）；该步一次调用也会走完
      「打开弹窗 → 选关键词 → 提交」，正常不会把弹窗留到下一轮；
    - Cost 读不到 → 停止（cost_unreadable）；刷新是否生效不用 Cost 验收，重掷后由下一轮重新观察商品区，
      过渡状态交通用等待处理；
    - 商品都处理完、需要刷新时先看阈值：Cost 不高于阈值 → 不再刷新，停止（threshold）并交回上层离开商店；
      Cost 阈值只限制刷新，不影响继续购买商品（买得起且属于本队的商品会在退出前买完）；
    - 未买下的技能替换栏位与未买下的饰品栏位合计只剩不多于设置值
      （镜牢设置页「商店设置」的「停止刷新的剩余技能或饰品栏位」，默认 1；0 表示不启用）个 →
      即使 Cost 高于阈值也不再刷新，停止（slot_limit）并交回上层离开商店；
    - 商品区一次 OCR 同时给出饰品名字行、全部 Purchased／已购买标签、买不起（经费不足／
      Not Enough Cost）位置与技能替换价格图标，只在商品区变化（Refresh、滚动、买入商品）后重新识别；
    - 队列为空而商品区还有未处理的技能替换商品或饰品商品 → 先用 step.mirror_shop_gift_decision
      把这一屏饰品一次判完（不截图），再排成处理队列（技能替换在前、饰品在后，各自位置靠后优先：
      y 大的行先买、行内 x 大的列先买）；判过不买的饰品写进已处理记录、不进队列；队列非空 → pop 一件：
      技能替换交 skill_replace、饰品交 shop_gift_pick，并直接传名字与坐标，不重新扫描商品区；
      买走一件后丢弃队列里排在它后面（已前移）的坐标，队列空了重新检测；
    - 当前商店的商品都处理过且还有未买下的位置时，按技能替换状态选刷新方式：
      还有未买下的技能替换位置 → 普通 Refresh 重掷；技能替换已买完、饰品还有未买下的位置 →
      Keyword Refresh（打开弹窗 → 按本队流派选关键词 → 点弹窗 Refresh），弹窗打不开或没配流派时退回普通 Refresh；
      一个都不剩（全部 Purchased）→ 停止（all_purchased）。
    所有停止原因都返回 completed=True 交回 task.mirror 执行离开商店；保留 MAX_ROUNDS 轮上限。
    同一分支（技能替换弹窗、Keyword Refresh 弹窗、刷新决策、饰品商品停滞）连续命中超过
    MAX_REPEAT_HITS（15）次时，在该次动作执行之前抛 workflow_branch_limit 交恢复规则处理。
    """
    threshold = _threshold(ctx)
    stop_slots = _stop_slots(ctx)
    buy_skills = _switch(ctx, SHOP_SKILL_REPLACE_KEY)
    locale = ctx.run_state.settings.get(RUNTIME_KEY, {}).get("shop_gift_language")
    buy_gifts = _switch(ctx, SHOP_BUY_GIFTS_KEY) and locale in ("en", "zh_CN")
    if not locale:
        ctx.log("未确认商店语言，跳过饰品购买。", level="warning")
    ctx.log(
        f"镜牢商店购买循环开始：技能替换开关 {buy_skills}、购买饰品开关 {buy_gifts}；"
        f"Cost 阈值 {threshold} 只限制刷新——商品都处理完需要刷新时，"
        "Cost 不高于它就不再刷新并退出购买循环；买商品不受它限制；"
        f"停止刷新的剩余技能或饰品栏位 {stop_slots}（未买下的技能替换与饰品栏位合计只剩不多于该值时，"
        "即使 Cost 高于阈值也不再刷新）"
    )
    refreshed = 0
    # 超级商店右侧饰品列表的滚动状态：0=顶部第一屏、1=已下滑到第二屏、2=刷新前已回顶
    # （或滚动后没有出现新名字、列表只有一屏／已到底，不必再回顶）。普通商店恒为 0，不参与滚动。
    shelf_depth = 0
    # 本次列表已经识别过的饰品名字（规范化）：滚动一次后没有出现新名字，说明列表只有一屏或已到底
    super_seen_names: set[str] = set()
    # 第一屏扫描时的未买下／买不起栏位数：看第二屏时第一屏不可见，判断「全部买下」与
    # 「剩余饰品栏位」要把这份统计并入，避免只看第二屏就提前停止刷新。
    super_first_unbought = 0
    super_first_blocked = 0
    # 第二屏是否已确认存在（滚动后看到过新名字）：买走商品后重扫时 fresh 会变空，
    # 没有这个标记就会把第二屏误判成「只有一屏」而不回顶。
    super_second_confirmed = False
    # 技能替换弹窗分支的连续命中数：合并成一次调用后弹窗正常应当一轮就关掉
    skill_popup_hits = 0
    # Keyword Refresh 弹窗分支的连续命中数：选关键词到提交正常两轮内关闭
    keyword_popup_hits = 0
    # 刷新决策分支的连续命中数：真正重掷后商品会变化，连续超过 MAX_REPEAT_HITS 次没有变化说明刷新没生效
    refresh_hits = 0
    # 只读 E.G.O Gift Info 弹窗分支的连续命中数：饰品 Step 一次调用就会点 Confirm 关掉
    gift_info_hits = 0
    # 饰品商品分支的停滞计数：每件饰品各占一轮，靠已处理商品数判断是否真没进展
    gift_state: dict[str, int] = {}
    # 待处理队列（栈：最后一个元素是下一件要处理的商品）：为空时先用判定 Step 把这一屏饰品一次判完，
    # 再排好处理顺序；非空时每轮 pop 一件直接处理，处理完之前不再重新决定这一屏商品的买与不买（开发者要求）
    queue: list[dict] = []
    # 上一次派发、但到手弹窗在同一次调用里没有确认到的饰品购买位置（名字行中心与名字）：
    # 迟到的 E.G.O Gift GET! 弹窗按它归因，队列继续有效，不再整队清空重新扫屏
    pending_confirm: tuple[int, int, str] | None = None
    # 商品区识别结果（名字行 / Purchased 标签 / 技能替换价格图标命中）：进入本 Subworkflow 后只在
    # 第一次、普通 Refresh 之后、买入商品之后与每处理完一件饰品之后重新识别；
    # 只关闭残留详情、等待过渡等不改变商品区的动作都复用这份结果
    shelf: (
        tuple[
            list[tuple[int, int, str, bool]], list[tuple[int, int]], list, list[tuple[int, int]]
        ]
        | None
    ) = None
    # 做这份商品区识别时的 Cost：之后读到更小的 Cost 就说明期间买入过东西，商品区要重新识别
    shelf_cost: int | None = None
    # 上一轮刷新前的商品区签名（只在刚点过刷新时非空）与连续没生效的刷新次数：
    # 签名不变说明刷新没有改变商品列表，连续 MAX_NO_EFFECT_REFRESH 次就停止购买循环，
    # 避免在同一个商品列表上来回「决策 → 刷新 → 再决策」直到轮数上限
    refresh_signature: tuple | None = None
    no_effect_refreshes = 0
    for round_index in range(1, MAX_ROUNDS + 1):
        meta = ctx.action("observe.capture_screen")
        # 每轮只做一次整屏 OCR：Server Error、弹窗、Cost 与商品区的文字判据都从这份结果里按区域过滤
        items = _screen_items(ctx)
        # 超级商店判定同样用这份整屏 OCR 的左上角标题：Super Shop 与普通商店共用同一块标题区域
        super_shop = _super_shop(items)

        if ctx.condition(
            "step.wait_normal_transition",
            width=meta["width"],
            height=meta["height"],
            **ocr_condition_args({"items": items}),
        ):
            # 等待 Step 在预算内自行复查，这里不累计任何分支的连续命中，
            # 并把业务分支的连续计数复位到 1 起点，避免长时间加载被误判成分支卡死
            skill_popup_hits = 0
            keyword_popup_hits = 0
            refresh_hits = 0
            gift_info_hits = 0
            gift_state = {}
            ctx.call("step.wait_normal_transition")
            continue
        # 购买后的到手弹窗与饰品详情都盖在商店页之上，必须先处理，
        # 否则会把被盖住的商品卡或按钮当成可点目标
        if _gift_get(ctx):
            ctx.log(f"第{round_index}轮：购买后出现 E.G.O Gift GET! 弹窗，确认一次")
            ctx.call("step.mirror_shop_gift_pick")
            if pending_confirm is None:
                # 队列之外出现的到手弹窗：不知道买走的是哪一件，队列里的坐标已不可信
                _clear_queue(ctx, queue, "队列之外确认了到手弹窗（买入商品的位置未知）")
            else:
                bought_x, bought_y, bought_name = pending_confirm
                pending_confirm = None
                ctx.log(
                    f"到手弹窗归因到上一轮派发的购买 {bought_name!r}@({bought_x}, {bought_y})："
                    "买走时已经按位置把排在它后面会前移的坐标移出队列，队列继续有效"
                    f"（剩余 {len(queue)} 件），下一轮重新识别商品区核对 Purchased 状态"
                )
            # 商品区的 Purchased 状态已变，下一轮重新识别
            shelf = None
            continue

        # Keyword Refresh 弹窗盖住 Shop 标题与商品区：必须先按弹窗标题识别并推进（选流派 → 提交 Refresh），
        # 否则 _in_shop 不成立，会把正在提交的弹窗当成「已离开商店」
        if _keyword_popup_open(items):
            keyword_popup_hits += 1
            if keyword_popup_hits > MAX_REPEAT_HITS:
                ctx.log(
                    f"Keyword Refresh 弹窗连续 {MAX_REPEAT_HITS + 1} 次命中仍未关闭，"
                    "报错交恢复规则处理",
                    level="error",
                    screenshot=True,
                )
                raise ExecutionFailure(
                    "workflow_branch_limit",
                    f"Keyword Refresh 弹窗连续 {MAX_REPEAT_HITS + 1} 次命中仍未关闭",
                )
            ctx.log(
                f"第{round_index}轮：Keyword Refresh 弹窗仍开着，本次按本队流派选关键词并提交一次"
            )
            ctx.call("step.mirror_shop_keyword_refresh")
            continue
        keyword_popup_hits = 0

        # 只读的 E.G.O Gift Info 弹窗（点已买过的商品卡会弹出）会压暗商店页，使上面的商店判据全部失效：
        # 先交给饰品 Step 点一次 Confirm 关掉，再由下一轮重新观察商店页，不当作「已离开商店」返回
        if _gift_info_open(items):
            gift_info_hits += 1
            if gift_info_hits > MAX_REPEAT_HITS:
                ctx.log(
                    f"E.G.O Gift Info 弹窗连续 {MAX_REPEAT_HITS + 1} 次命中仍未关闭，"
                    "报错交恢复规则处理",
                    level="error",
                    screenshot=True,
                )
                raise ExecutionFailure(
                    "workflow_branch_limit",
                    f"E.G.O Gift Info 弹窗连续 {MAX_REPEAT_HITS + 1} 次命中仍未关闭",
                )
            ctx.log(
                f"第{round_index}轮：只读的 E.G.O Gift Info 弹窗还开着（点已买过的商品卡会弹出），"
                "本次交饰品 Step 点一次 Confirm 关闭，不做购买输入"
            )
            ctx.call("step.mirror_shop_gift_pick")
            continue
        gift_info_hits = 0

        popup = _popup_open(items)
        detail = _detail_open(ctx, items)
        if not popup and not detail and not ctx.condition(
            "sub_workflow.mirror_shop",
            title=_items_text(items, SHOP_TITLE_REGION),
            tabs=_items_text(items, SHOP_TABS_REGION),
        ):
            ctx.log("当前已不是镜牢商店页，购买循环无法继续", level="warning", screenshot=True)
            return {
                "completed": False,
                "reason": "mirror_shop_page_missing",
                "refreshed": str(refreshed),
            }

        if popup:
            skill_popup_hits += 1
            if skill_popup_hits > MAX_REPEAT_HITS:
                ctx.log(
                    f"技能替换弹窗连续 {MAX_REPEAT_HITS + 1} 次命中仍未关闭，报错交恢复规则处理",
                    level="error",
                    screenshot=True,
                )
                raise ExecutionFailure(
                    "workflow_branch_limit",
                    f"技能替换弹窗连续 {MAX_REPEAT_HITS + 1} 次命中仍未关闭",
                )
            ctx.log(
                f"第{round_index}轮：技能替换弹窗仍在（上一次调用没有走完），本次继续推进到成交"
            )
            ctx.call("step.mirror_shop_skill_replace")
            # 弹窗之外推进成交时不知道买走的是哪一格，队列里的坐标已不可信
            _clear_queue(ctx, queue, "队列之外推进了技能替换弹窗（成交后卡片位置未知）")
            # 成交会扣 Cost，下一次读到更小的 Cost 时再重新识别商品区；没成交就继续复用它
            continue
        skill_popup_hits = 0

        if detail:
            _detail_branch(ctx, round_index, gift_state)
            # 只是关闭残留详情不改变商品区，继续复用这份识别结果
            continue

        if not buy_skills and not buy_gifts:
            # 两个自动购买开关都关闭：不处理商品也不刷新，直接交回上层做离开前的事务
            ctx.log(
                "商店设置的技能替换与购买饰品都已关闭：本次商店不处理商品、也不刷新，"
                "直接交回上层做饰品自维护并离开商店"
            )
            return {
                "completed": True,
                "reason": "商店购买已按设置关闭",
                "stop": "purchases_disabled",
                "refreshed": str(refreshed),
            }

        cost = _cost(items)
        if cost is None:
            ctx.log(
                "没有读到当前持有的 Cost，停止购买并交回上层，避免继续消耗",
                level="warning",
                screenshot=True,
            )
            return {
                "completed": True,
                "reason": "商店 Cost 读不到，已停止购买",
                "stop": "cost_unreadable",
                "refreshed": str(refreshed),
            }
        ctx.log(f"第{round_index}轮：当前 Cost {cost}，阈值 {threshold}（只限制刷新），继续处理商品")

        # 买入商品（技能替换或饰品）一定扣 Cost：比做这次商品区识别时更低就重新识别一次；
        # 只是打开/关闭详情、取消替换、等待过渡等不改变商品区的轮次继续复用这份结果
        if shelf is not None and shelf_cost is not None and cost < shelf_cost:
            ctx.log(
                f"第{round_index}轮：当前 Cost {cost} 低于上次识别商品区时的 {shelf_cost}，"
                "期间买入过商品，重新识别商品区"
            )
            shelf = None

        # 商品区一次 OCR 同时拿到饰品名字行与其 Purchased 标签，技能替换价格图标也用同一批标签判断；
        # 只在进入本 Subworkflow 的第一次、普通 Refresh 之后、买入商品之后、饰品批次处理完之后重新识别
        if shelf is None:
            cards, labels, blocked = _scan_shelf(ctx, items)
            skill_hits = [
                hit
                for hit in (
                    ctx.action("observe.match_asset", asset=SKILL_ITEM_ASSET, region=SHOP_ITEM_REGION)
                    or []
                )
                if hit.get("centerxy")
            ]
            # 价格图标是动画帧、模板匹配会偶发掉到阈值以下（Run 692）：名称行稳定可读，按它补上
            skill_hits = _merge_skill_hits(skill_hits, _skill_name_hits(items))
            shelf = (cards, labels, skill_hits, blocked)
            shelf_cost = cost
            ctx.log(
                f"第{round_index}轮：商品区一次 OCR 读出 {len(cards)} 张商品卡、"
                f"{len(labels)} 个 Purchased／已购买标签、"
                f"{len(blocked)} 个买不起（经费不足／Not Enough Cost）标签、"
                f"{len(skill_hits)} 个技能替换商品（价格图标或名字行），"
                "Refresh 或买入商品之前复用这份结果"
            )
            # 刚点过刷新的轮次：重新识别出的商品区签名不变，说明刷新没有改变商品列表
            if refresh_signature is not None:
                current_signature = _shelf_signature(cards, labels, skill_hits, blocked, cost)
                if current_signature == refresh_signature:
                    no_effect_refreshes += 1
                    ctx.log(
                        f"第{round_index}轮：刷新后商品区签名与刷新前完全一致"
                        f"（Cost {cost}、饰品 {len(cards)} 张、技能替换 {len(skill_hits)} 个、"
                        f"已购买 {len(labels)} 个、买不起 {len(blocked)} 个），"
                        f"连续 {no_effect_refreshes} 次刷新没有改变商品列表",
                        level="warning",
                        screenshot=True,
                    )
                    if no_effect_refreshes >= MAX_NO_EFFECT_REFRESH:
                        ctx.log(
                            f"连续 {no_effect_refreshes} 次刷新都没有改变商品列表："
                            "不再重复刷新，停止购买循环交回上层离开商店",
                            level="warning",
                            screenshot=True,
                        )
                        return {
                            "completed": True,
                            "reason": "刷新没有改变商品列表，已停止刷新并退出购买循环",
                            "stop": "refresh_no_effect",
                            "refreshed": str(refreshed),
                        }
                else:
                    if no_effect_refreshes:
                        ctx.log(
                            f"第{round_index}轮：刷新后商品区签名已变化，"
                            f"复位连续无变化计数（原 {no_effect_refreshes} 次）"
                        )
                    no_effect_refreshes = 0
                    refresh_hits = 0
                refresh_signature = None
            if blocked:
                # 买不起的位置每帧都可能出现，属于正常识别细节，按 debug 记录（开发者要求）
                ctx.log(
                    f"商品区有 {len(blocked)} 个位置显示经费不足／Not Enough Cost（Cost 不够买），"
                    "这些卡读不出商品名、也点不开详情，本次不当作待处理商品",
                    level="debug",
                )
        cards, labels, skill_hits, blocked = shelf

        # 未买下的技能替换位置（不管是否处理过）是自动刷新的依据之一；开关关闭时不再看它
        # 未买下的技能替换位置：已买过（Purchased／已购买）与买不起（经费不足／Not Enough Cost）都不算。
        # 买不起的卡点开后也成交不了，交给本步按「买不起」计入刷新决策，不派给技能替换 Step，
        # 否则它会每轮点一次、弹窗也推不到成交（Run 751 的商品区里就有这种卡）。
        unbought_skill = (
            [
                hit
                for hit in skill_hits
                if not _labeled(labels, hit["centerxy"])
                and not _labeled(blocked, hit["centerxy"])
            ]
            if buy_skills
            else []
        )
        skill_record = _record(ctx, SKILL_HANDLED_KEY)
        pending_skill = [
            hit for hit in unbought_skill if not _recorded(skill_record, hit["centerxy"])
        ]

        unbought_gift = [card for card in cards if buy_gifts and not card[3]]
        pending_gift = _pending_gifts(ctx, unbought_gift)

        # 第二屏：滚动后出现没识别过的新名字，才说明确实翻到了第二屏；一个都没有说明列表只有一屏
        # （或已经到底），刷新前不必回顶。这条检测要在处理第二屏商品之前做：第二屏有商品时先记下
        # 名字，买完后再判断是否需要回顶（super_second_confirmed 记住「已确认有第二屏」，
        # 买走商品后的重扫不会因为 fresh 变空而误判成只有一屏）。
        if super_shop and buy_gifts and shelf_depth == 1 and not super_second_confirmed:
            fresh = {_norm(card[2]) for card in cards if _norm(card[2])} - super_seen_names
            super_seen_names |= fresh
            if fresh:
                super_second_confirmed = True
                ctx.log(
                    f"第{round_index}轮：超级商店第二屏出现 {len(fresh)} 个新的饰品名字，"
                    "本屏商品都处理过、需要刷新时先回到列表最上面"
                )
            else:
                shelf_depth = 2
                ctx.log(
                    "超级商店滚动后没有出现新的饰品名字，列表只有一屏（或已经到底），"
                    "刷新前不再回顶"
                )

        # 待处理队列为空时才把这一帧的检测结果排成队列（技能替换在前、饰品在后，各自位置靠后优先）；
        # 队列非空时不再重新决定这一屏商品，直接取下一件处理
        if not queue:
            # 排队之前先把饰品一次判完（纯文字判定）：只有结论为「买」的才进队列，
            # 判过不买的当场写进已处理记录，不再派发、也不再截图识别
            buy_gift = _decide_gifts(ctx, pending_gift)
            queue = _queue_stack(pending_skill, buy_gift)
            if queue:
                ctx.log(
                    f"第{round_index}轮：排成处理队列 {len(queue)} 件"
                    f"（要买的技能替换 {len(pending_skill)} 件在前、要买的饰品 {len(buy_gift)} 件在后；"
                    "两类内部都按商品区位置从后往前：y 大的行先买、行内 x 大的列先买，"
                    "买走一件后其余坐标才不会失效），每轮只买一件，逐件处理"
                )

        if queue:
            refresh_hits = 0
            entry = queue.pop()
            kind, target_x, target_y = entry["kind"], int(entry["x"]), int(entry["y"])
            if kind == QUEUE_KIND_SKILL:
                ctx.log(
                    f"第{round_index}轮：从队列取出一件技能替换商品 @({target_x}, {target_y})"
                    f"（队列剩余 {len(queue)} 件），交 Step 直接点击这个坐标并推进到成交，不重新扫描商品区"
                )
                before = len(_record(ctx, SKILL_HANDLED_KEY))
                result = ctx.call(
                    "step.mirror_shop_skill_replace", target_x=target_x, target_y=target_y
                ) or {}
                action = str(result.get("action") or "")
                ctx.log(f"第{round_index}轮：技能替换商品 Step 返回 {action}")
                if action == "purchased":
                    dropped = _drop_shifted(queue, target_x, target_y)
                    if dropped:
                        ctx.log(
                            f"技能替换已成交，队列里排在它后面（更靠下／同行更靠右）的 {dropped} 件"
                            "坐标会随商品前移失效，已从队列移除，重新检测商品区时再补回来"
                        )
                elif len(_record(ctx, SKILL_HANDLED_KEY)) == before:
                    ctx.log(
                        f"技能替换商品 @({target_x}, {target_y}) 没有推进（处理记录没有增加，"
                        f"结果 {action}）：队列里的坐标已不可信，清空队列重新检测商品区",
                        level="warning",
                        screenshot=True,
                    )
                    queue.clear()
            else:
                _gift_round(ctx, gift_state)
                ctx.log(
                    f"第{round_index}轮：从队列取出一件饰品商品 {entry['name']!r} "
                    f"@({target_x}, {target_y})（队列剩余 {len(queue)} 件），"
                    "交 Step 直接按这个名字决定买不买并点击这个坐标，不重新扫描商品区"
                )
                result = ctx.call(
                    "step.mirror_shop_gift_pick",
                    target_x=target_x,
                    target_y=target_y,
                    target_name=str(entry["name"]),
                    # 买不买已经由判定 Step 给出，本步只负责买；每次购买仍然单独占一轮，
                    # 留给结算动画与网络等待，也让下一轮重新读 Cost（可能已经买不起了）
                    target_buy=True,
                ) or {}
                action = str(result.get("action") or "")
                ctx.log(
                    f"第{round_index}轮：饰品商品 Step 返回 {action}"
                    f"（买入 {result.get('bought')}、不买 {result.get('excluded')}、"
                    f"待买 {result.get('pending')}）"
                )
                if _count(result.get("bought")) > 0:
                    dropped = _drop_shifted(queue, target_x, target_y)
                    if dropped:
                        ctx.log(
                            f"饰品已买入，队列里排在它后面（更靠下／同行更靠右）的 {dropped} 件"
                            "坐标会随商品前移失效，已从队列移除，重新检测商品区时再补回来"
                        )
                    if str(result.get("gift_get") or "") == "confirmed":
                        pending_confirm = None
                    else:
                        # 到手弹窗这一轮还没出现：下一轮再看到它时按这次购买归因，
                        # 不把队列整队清空（买走时已经作废了会前移的坐标）
                        pending_confirm = (target_x, target_y, str(entry["name"]))
                        ctx.log(
                            f"这一件 {entry['name']!r} 已经买走，但到手弹窗不在同一次调用里："
                            "记下这次购买的位置，下一轮用它归因"
                        )
                elif _count(result.get("pending")) > 0:
                    ctx.log(
                        f"队列里的饰品商品 {entry['name']!r} 没有买成（详情没有打开或坐标已过期）："
                        "清空队列重新检测商品区",
                        level="warning",
                        screenshot=True,
                    )
                    queue.clear()
            # 买入与已处理记录都会改变商品区：下一轮重新识别一次；队列非空就继续按队列处理
            shelf = None
            continue

        # 超级商店（Super Shop）的右侧饰品列表一屏加载不完：本屏商品都处理过时，只向下滚动一次看第二屏。
        # 滚动让所有卡片的屏幕坐标整体位移，技能替换按坐标的已处理记录随之清空重评；
        # 饰品记录按名字保存，不受滚动影响，继续保留。
        if super_shop and buy_gifts and shelf_depth == 0:
            super_first_unbought = len(unbought_gift)
            super_first_blocked = len(blocked)
            super_seen_names = {_norm(card[2]) for card in cards if _norm(card[2])}
            ctx.log(
                f"第{round_index}轮：超级商店（Super Shop）第一屏商品都处理过，"
                f"向下滚动 {SUPER_SHOP_SCROLL_DOWN_STEPS} 格查看第二屏的饰品商品"
                f"（第一屏未买下 {len(unbought_gift)} 个、Not Enough Cost {len(blocked)} 个）"
            )
            ctx.call(
                "step.mirror_shop_scroll",
                direction="down",
                steps=SUPER_SHOP_SCROLL_DOWN_STEPS,
            )
            # 滚动让所有卡片的屏幕坐标整体位移，队列里的坐标全部失效
            _clear_queue(ctx, queue, "商品列表已向下滚动")
            _reset_skill_positions(ctx)
            shelf = None
            shelf_depth = 1
            continue

        # 超级商店看第二屏时第一屏不可见：判断「全部买下」与「剩余饰品栏位」把第一屏统计并入；
        # 回顶后当前扫到的就是第一屏，不再叠加，避免重复计数。
        remaining_unbought_gift = len(unbought_gift)
        remaining_blocked = len(blocked)
        if super_shop and buy_gifts and shelf_depth == 1:
            remaining_unbought_gift += super_first_unbought
            remaining_blocked += super_first_blocked

        # 当前商店的商品都处理过：一个都不剩（全部 Purchased）时不必再花 Cost 刷新；
        # 只剩买不起（Not Enough Cost）的位置没有买下时也不能算全部买下，继续走刷新决策
        if not unbought_skill and remaining_unbought_gift == 0 and remaining_blocked == 0:
            ctx.log(
                f"当前商店没有需要继续处理的商品（技能替换 {len(skill_hits)} 个、饰品 {len(cards)} 个；"
                f"技能替换开关 {buy_skills}、购买饰品开关 {buy_gifts}），"
                "没有未买下的位置需要刷新，停止购买交回上层"
            )
            return {
                "completed": True,
                "reason": "商店商品已处理完",
                "stop": "all_purchased",
                "refreshed": str(refreshed),
            }

        # 技能替换没有未买下的位置（或开关已关闭），且购买饰品已关闭：没有需要继续购买的商品，不再刷新
        if not unbought_skill and not buy_gifts:
            ctx.log(
                "技能替换没有未买下的位置，且购买饰品已关闭：没有需要继续购买的商品，"
                "不再刷新，停止购买交回上层"
            )
            return {
                "completed": True,
                "reason": "没有需要继续购买的商品（购买饰品已关闭），不再刷新",
                "stop": "purchases_disabled",
                "refreshed": str(refreshed),
            }

        # 只有走到这里才需要花 Cost 刷新：阈值只在这里起作用，Cost 不高于阈值就不再刷新、退出
        if cost <= threshold:
            ctx.log(
                f"第{round_index}轮：当前商店的商品都处理过、需要刷新，但 Cost {cost} 不高于阈值 "
                f"{threshold}，不再刷新，退出购买循环交回上层"
                + (f"（另有 {len(blocked)} 个位置因 Cost 不够显示 Not Enough Cost）" if blocked else ""),
                screenshot=True,
            )
            return {
                "completed": True,
                "reason": "需要刷新但 Cost 不高于阈值，已停止刷新并退出购买循环",
                "stop": "threshold",
                "refreshed": str(refreshed),
            }

        # 「停止刷新的剩余技能或饰品栏位」：未买下的技能替换栏位（已买过与买不起的都不算）
        # 与未买下的饰品栏位（读得到名字但没买的卡＋Not Enough Cost 的卡）合计只剩不多于设置值个就停止——
        # 刷新只会重掷这几格，即使 Cost 高于阈值也不再花 Cost 重掷，直接退出购买循环交回上层离开商店。
        # 购买饰品关闭时饰品栏位不计入（这些卡本就不买）；技能替换关闭时 unbought_skill 已为空。
        remaining_skill_slots = len(unbought_skill)
        remaining_gift_slots = (
            remaining_unbought_gift + remaining_blocked if buy_gifts else 0
        )
        remaining_slots = remaining_skill_slots + remaining_gift_slots
        if stop_slots > 0 and remaining_slots <= stop_slots:
            ctx.log(
                f"第{round_index}轮：当前商店的商品都处理过、需要刷新，"
                f"但未买下的技能或饰品栏位只剩 {remaining_slots} 个"
                f"（技能替换 {remaining_skill_slots} 个；饰品未买 {remaining_unbought_gift} 个、"
                f"Not Enough Cost {remaining_blocked} 个），不高于设置的停止刷新栏位 {stop_slots}，"
                f"即使 Cost {cost} 高于阈值 {threshold} 也不再刷新，退出购买循环交回上层",
                screenshot=True,
            )
            return {
                "completed": True,
                "reason": "剩余未买下的技能或饰品栏位不高于设置值，已停止刷新并退出购买循环",
                "stop": "slot_limit",
                "refreshed": str(refreshed),
                "remaining_slots": str(remaining_slots),
                "remaining_skill_slots": str(remaining_skill_slots),
                "remaining_gift_slots": str(remaining_gift_slots),
            }
        # 超级商店：第二屏商品都处理过、并且仍满足刷新条件时，刷新前先向上滚回列表最上面，
        # 避免在列表中间位置刷新；回顶后重新识别一次顶部商品，下一轮再真正刷新。
        if super_shop and buy_gifts and shelf_depth == 1:
            ctx.log(
                f"第{round_index}轮：超级商店第二屏商品都处理过，Cost {cost} 高于阈值 {threshold}、"
                f"剩余技能或饰品栏位 {remaining_slots} 个（技能替换 {remaining_skill_slots} 个、"
                f"饰品 {remaining_gift_slots} 个），仍满足刷新条件；"
                f"刷新前先向上滚动 {SUPER_SHOP_SCROLL_UP_STEPS} 格回到列表最上面"
            )
            ctx.call(
                "step.mirror_shop_scroll",
                direction="up",
                steps=SUPER_SHOP_SCROLL_UP_STEPS,
            )
            # 滚动让所有卡片的屏幕坐标整体位移，队列里的坐标全部失效
            _clear_queue(ctx, queue, "商品列表已向上滚动")
            _reset_skill_positions(ctx)
            shelf = None
            shelf_depth = 2
            continue

        refresh_hits += 1
        if refresh_hits > MAX_REPEAT_HITS:
            raise ExecutionFailure(
                "workflow_branch_limit",
                f"连续 {MAX_REPEAT_HITS + 1} 次进入刷新分支，商品仍没有被重掷",
            )
        if unbought_skill:
            # ① 技能替换还有未买下的位置：用便宜的普通 Refresh 重掷
            refreshed += 1
            # 刷新前记下商品区签名，下一次重新识别时用它判断刷新是否真的改变了商品列表
            refresh_signature = _shelf_signature(cards, labels, skill_hits, blocked, cost)
            ctx.log(
                f"第{round_index}轮：当前商店的商品都处理过，还有 {len(unbought_skill)} 个未买下的"
                f"技能替换位置（未买下的饰品 {len(unbought_gift)} 个），Cost {cost} 高于阈值 "
                f"{threshold}，点击一次普通 Refresh 重掷"
            )
            ctx.call("step.mirror_shop_refresh")
            # 商品列表已重掷：清空本次商店已处理的位置记录，避免新商品沿用旧位置被跳过
            ctx.call("step.mirror_refresh_shop_state", in_shop=True)
            # 商品区换了一批：队列里按位置记的待处理商品也不再适用
            _clear_queue(ctx, queue, "商品列表已重掷（普通 Refresh）")
            # 列表已重掷：超级商店的滚动状态回到第一屏（刷新前已回顶）
            shelf_depth = 0
            super_seen_names = set()
            super_first_unbought = 0
            super_first_blocked = 0
            super_second_confirmed = False
            # 商品列表已重掷：下一次必须重新做一次商品区 OCR
            shelf = None
            continue

        # ② 技能替换已经买完（没有位置了），饰品还有未买下的位置：用 Keyword Refresh
        # 按本队流派重掷，抬升本流派饰品出现的概率。第一段只打开弹窗，第二段选关键词并提交一次
        result = ctx.call("step.mirror_shop_keyword_refresh") or {}
        action = str(result.get("action") or "")
        if action == "refresh_clicked":
            refreshed += 1
            # 关键词刷新同样重掷整个商品列表：清空已处理位置记录并重新识别商品区，
            # 免费刷新不扣 Cost，因此不按 Cost 变化验收刷新是否生效
            ctx.call("step.mirror_refresh_shop_state", in_shop=True)
            _clear_queue(ctx, queue, "商品列表已重掷（关键词刷新）")
            # 列表已重掷：超级商店的滚动状态回到第一屏（刷新前已回顶）
            shelf_depth = 0
            super_seen_names = set()
            super_first_unbought = 0
            super_first_blocked = 0
            super_second_confirmed = False
            shelf = None
            continue
        if action in ("popup_opened", "popup_closed", "refresh_unconfirmed"):
            # 弹窗刚打开但本次没提交、选关键词后弹窗反而关掉、或已经点过弹窗里的 Refresh：
            # 都不再重复输入，下一轮重新观察弹窗与 Cost
            ctx.log(
                f"第{round_index}轮：Keyword Refresh 弹窗状态 {action}，本次不重复输入，下一轮重新观察"
            )
            continue
        # 没有可用流派关键词、弹窗没打开或被别的弹窗挡住：退回普通 Refresh 继续买，不让购买停在这里
        ctx.log(
            f"第{round_index}轮：Keyword Refresh 不可用（{action}），改点一次普通 Refresh 重掷",
            level="warning",
            screenshot=True,
        )
        refreshed += 1
        # 刷新前记下商品区签名，下一次重新识别时用它判断刷新是否真的改变了商品列表
        refresh_signature = _shelf_signature(cards, labels, skill_hits, blocked, cost)
        ctx.call("step.mirror_shop_refresh")
        ctx.call("step.mirror_refresh_shop_state", in_shop=True)
        _clear_queue(ctx, queue, "商品列表已重掷（退回普通 Refresh）")
        # 列表已重掷：超级商店的滚动状态回到第一屏（刷新前已回顶）
        shelf_depth = 0
        super_seen_names = set()
        super_first_unbought = 0
        super_first_blocked = 0
        super_second_confirmed = False
        shelf = None
        continue

    ctx.log(
        f"购买循环达到 {MAX_ROUNDS} 轮上限，停止购买交回上层（刷新 {refreshed} 次）",
        level="warning",
        screenshot=True,
    )
    return {
        "completed": True,
        "reason": "购买轮数达上限，已停止购买",
        "stop": "rounds",
        "refreshed": str(refreshed),
    }
