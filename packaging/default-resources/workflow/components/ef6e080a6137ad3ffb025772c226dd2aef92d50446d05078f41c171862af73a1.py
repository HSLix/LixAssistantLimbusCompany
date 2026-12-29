"""队伍列表：用一次拖拽把左侧 TEAMS 列表向顶部方向带回，不点击任何队伍行。

原实现用鼠标滚轮向上滚回顶部；滚轮在突发弹窗（如 Could Not Load Notice）出现后会失效，
所以改成拖拽手势。拖拽让列表内容跟着指针走：指针从上往下带 250px，内容随之下移，
露出更靠前的队伍，等价于原来的滚轮向上。
本 Step 只做一次拖拽，不等待、不判断是否已经到顶、不点击队伍；
每次拖拽后的「等 1 秒 → 截图 → 全屏 OCR → 通用检测」与是否继续由 sub_workflow.team_list_drag_top 负责。
镜牢局内战斗准备页左侧只有一张 Preset 卡、没有 TEAMS 列表，入口判定不通过时零输入返回。
"""
import re

from lalc import RunContext, step

# 三种页面都有的右侧页签：只作第一层筛选用，单独它不能证明左侧有可选队伍列表
TEAM_LIST_ASSETS = (
    "prepare_team/all_identities",
    "prepare_team/all_ego",
    "prepare_team/facades",
)
# 镜牢入口队伍页独有标识（右下角 Starlight Bonus）：只用于页面判定兜底，不影响拖拽
MIRROR_TEAM_ASSET = "mirror/team_select"
# 中文界面的同页标识：右下角「星芒奖励」（英文模板是 Starlight Bonus），中文界面英文模板不命中
STAR_BONUS_REGION = {"x": 1080, "y": 500, "width": 200, "height": 62}
STAR_BONUS_KEYWORD = "星芒奖励"
# 左侧队伍列表的实测区域（1280x720）：列表标题 TEAMS 固定在列表上方，行文字是 TEAMS #n；
# 镜牢局内战斗准备页的同一区域只有一张 Preset 卡，读不到 TEAMS；中文界面的列表标题是「编队」
TEAM_LIST_REGION = {"x": 55, "y": 265, "width": 150, "height": 320}
TEAM_LIST_KEYWORD = "teams"
TEAM_LIST_KEYWORD_ZH = "编队"
# 拖拽落点取列表中部，与原来的滚轮落点一致
DRAG_X = 130
DRAG_FROM_Y = 320
# 【开发者要求】每次拖拽位移约 250px、速度约 250px/s；最多几次由上层 sub_workflow.team_list_drag_top 控制
DRAG_DISTANCE = 250
DRAG_SPEED = 250.0
DRAG_SECONDS = DRAG_DISTANCE / DRAG_SPEED


from lalc import normalize_match_text



def _frame_ocr(ctx: RunContext, frame: dict, region: dict | None = None) -> dict:
    """仅在本次调用的同一截图内共享整屏结果。区域使用客户区像素坐标。"""
    if "items" not in frame:
        frame.update(ctx.action("observe.ocr") or {"items": []})
    if region is None:
        return frame
    x, y = region["x"], region["y"]
    return {"items": [item for item in frame["items"]
                      if x <= item["centerxy"][0] < x + region["width"]
                      and y <= item["centerxy"][1] < y + region["height"]]}


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，避免 OCR 断字影响文字匹配。"""
    return normalize_match_text(text)


def _region_raw(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> str:
    """对当前帧指定区域做一次局部 OCR，返回原始合并文本；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    items = result.get("items") or []
    return " ".join(str(item.get("text", "")) for item in items if item.get("text"))


def _on_team_list_page(ctx: RunContext, frame_ocr: dict) -> tuple[bool, str]:
    """
    当前页面左侧是否有可选队伍列表：Luxcavation 战斗准备页与镜牢入口队伍页都算。
    先按右侧页签／Starlight Bonus（中文「星芒奖励」）确认是带队伍选择的页面，
    再用左侧列表区域里的 TEAMS／编队 标题确认列表真的存在；镜牢局内战斗准备页没有队伍列表，不入本 Step。
    """
    mirror_page = bool(ctx.action("observe.match_asset", asset=MIRROR_TEAM_ASSET))
    if not mirror_page:
        mirror_page = STAR_BONUS_KEYWORD in _region_raw(ctx, frame_ocr, STAR_BONUS_REGION)
    if mirror_page:
        # 镜牢入口队伍页的 Starlight Bonus／星芒奖励 只在木页出现，不需要再用局部 OCR 确认列表标题
        return True, _region_raw(ctx, frame_ocr, TEAM_LIST_REGION)
    page_hit = any(ctx.action("observe.match_asset", asset=asset) for asset in TEAM_LIST_ASSETS)
    if not page_hit:
        return False, ""
    text = _region_raw(ctx, frame_ocr, TEAM_LIST_REGION)
    return TEAM_LIST_KEYWORD in _norm(text) or TEAM_LIST_KEYWORD_ZH in text, text


@step
def execute(ctx: RunContext) -> dict[str, str]:
    """
    在左侧队伍列表上做一次从上往下的拖拽（250px、250px/s），把列表内容往顶部方向带回。
    入口不在队伍列表页时零输入返回；拖完立即交回，拖后的「等 1 秒 → 截图 → 全屏 OCR → 通用检测」
    以及是否继续由上层 sub_workflow.team_list_drag_top 统一处理。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    on_list, list_text = _on_team_list_page(ctx, frame_ocr)
    if not on_list:
        ctx.log(
            f"当前页面左侧没有可选队伍列表（列表区域文字 {list_text!r}），本 Step 不拖拽，交回上层",
            level="warning",
            screenshot=True,
        )
        return {"completed": "false", "reason": "no_team_list"}

    end_y = DRAG_FROM_Y + DRAG_DISTANCE
    ctx.action(
        "control.drag",
        x=DRAG_X,
        y=DRAG_FROM_Y,
        end_x=DRAG_X,
        end_y=end_y,
        seconds=DRAG_SECONDS,
    )
    ctx.log(
        f"队伍列表拖拽一次：({DRAG_X}, {DRAG_FROM_Y}) → ({DRAG_X}, {end_y})，"
        f"位移 {DRAG_DISTANCE}px、速度 {DRAG_SPEED:.0f}px/s、时长 {DRAG_SECONDS:.2f} 秒"
    )
    return {
        "completed": "true",
        "reason": "dragged",
        "from_y": str(DRAG_FROM_Y),
        "to_y": str(end_y),
    }
