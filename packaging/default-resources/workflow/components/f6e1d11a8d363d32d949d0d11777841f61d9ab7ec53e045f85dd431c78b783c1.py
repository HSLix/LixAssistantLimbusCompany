"""镜牢商店「自维护饰品」子流程：购买循环开始前，把 Sell E.G.O Gift 弹窗里还没存过的饰品按流派存进素材库。

格子定位靠「价格行给标称位置 + 角标给精确矩形」两级：现场（1280x720）实测卡片宽 68、高 73，
第 1 列卡片左边 645、列距 92（不是整百）、行距 107，价格数字中心 y 比卡片顶边低 89
（卡片顶 215 → 价格 304、顶 322 → 价格 411）。列距按固定 100 算会让第 5 列偏 32 像素，
所以这里只用价格行反推「这一屏有哪些完整可见的行、每行的标称顶边」，真正的整卡裁剪由
step.mirror_sell_gift_slot 在点击之前用卡片框左下角的角标 mirror/shop/ego_corner 倒推：
命中角标就按角标定位，匹配不到才退回标称几何。价格行同时用于行级去重与到底判据。
（Run 437/438 的结论仍成立：拿角标在整片格区做 0.5 阈值聚类是噪声灾难，卡片被选中后边框高亮
也会破坏角标；这里只在单格窗口内、点击之前按高阈值匹配。）
开发者也说明弹窗最多只完整显示两行、也就是十个饰品，并且贴近列表上沿、被裁掉大半的残行连卡片
都截不全，必须忽略（留一点缓冲）。

流程（每轮先截图，所有识别都来自本次截图）：
- 弹窗没开 → 调 step.mirror_sell_gift_popup 点一次商店页的 Sell Gifts 按钮；仍打不开就返回 completed=False；
- 每一屏：先按价格数字聚行、反推卡片顶边，只保留完整可见的行（顶边不低于首行 215 减 8 像素缓冲，
  且卡片底边不超过列表下沿 535）；再对格区按「每格一个搜索窗口」做 mirror/gift 识别：
  窗口由本屏行顶边与固定列几何生成，卡片宽高上下各放宽 CELL_PAD 像素，交给
  observe.match_asset_group_in_regions 在同一帧里分别匹配（模板只读、解码一次；
  阈值显式传 GIFT_GROUP_THRESHOLD＝0.95，开发者要求从 Action 默认的 0.9 收紧），
  窗口不可用时退回一次整块 match_asset_group；
  命中中心落在格子里的视为已保存、不点，并把命中结果按「行从上到下、行内从左到右」逐条写进日志；
  其余格子按从上到下、从左到右逐个调 step.mirror_sell_gift_slot（一格只点一次，点击前用角标倒推
  整卡矩形再暂存裁剪，读到名字与流派后才保存成 mirror/gift/<流派>/<名字>）。开发者要求：整组匹配
  达不到 0.95 阈值（GIFT_GROUP_THRESHOLD）的格子一律纳入收录范围，不再用 0.75 放宽阈值复核判成「已存过」——无论这格是新饰品，
  还是已入库但当前外观与现有模板差得较多（换皮肤、缩放漂移、残留选中态等），都要在点选后补一张裁剪
  （已入库的饰品追加到原逻辑名下，新饰品才按流派建目录），下次才能按 0.95 阈值命中；只有点击后名字与点击前不同的格子才会保存——
  点空格子或点到本来就处于选中态的卡片时名字不变，这类裁剪可能带选中高亮，Run 472 就是因此把
  mirror/gift/keywordless/perversion 存成了同名第二张图（高亮态模板，与干净态 d8b268… 并存）；
- 点选前先在该格的搜索窗口里匹配卡片框左下角的暗角标 mirror/shop/ego_corner_dark：命中说明这个位置的
  饰品选中不了、无法维护（现场点击后左侧名字横幅不变），按开发者要求直接跳过——不点选、不收录，
  也不记 warning；这类格子不计入「进入点选收录」的数量，只在日志里单独给出暗角标跳过数；
- 同一批窗口里再匹配一次卡片框左下角的高光角标 mirror/shop/ego_corner_highlight：命中说明这一格正是
  弹窗打开时处于选中态的饰品（上一轮留下的选中高亮），按开发者要求同样忽略——不点选、不收录、
  不记 warning，单独给出高光角标跳过数；这条判据只在每屏开始的那一帧上算一次，本轮自己点出来的高亮
  不会被当成跳过对象；
- 一屏处理完后统一交给 step.mirror_sell_gift_scroll 判定滚动条（开发者要求与饰品合成
  step.mirror_shop_fuse_scroll 同一套口径：把判定做进 Step、先判后滚）：滑块没命中 → 按列表
  没有更多屏处理，不滚动直接结束扫描；滑块中心 y 到滑轨底部（实测底端 466±6）→ 到底，结束扫描；
  命中且没到底 → 才把格区往下滚 5 格继续处理下一屏，最多 MAX_SCREENS 屏；
- 收到 dry_run=True 时整条链路只做识别与日志，不写共享素材库（用于现场验证几何与名字/流派识别是否准确）；
- 结束时调 step.mirror_sell_gift_close 关掉弹窗，关不掉再试一次。
只点饰品格与 Close，绝不点弹窗里的 Sell 按钮；任何识别失败都只记 warning 并跳过该饰品，
不让自维护拖住后面的购买循环。
检测明细集中在 debug 级别（info 只留每屏一行摘要）：这一屏反推出的卡片行几何、命中的饰品、
未命中的格子都逐条记录，命中按「行从上到下、行内从左到右」排好，未命中另起一条日志单独记录，
两类都带行号／列号与画面坐标（命中给真实匹配中心，未命中给格子标称中心），便于对照整屏核对哪一格还没入库。
日志口径：saved 统计的是「本轮写入素材的个数」，不是图鉴新增饰品数（同名素材已存在但本次裁剪哈希不同时
会新增一张图并计数），所以最终日志同时给出「涉及几个饰品名」和「同名重复写入几次」。
"""
import re

from lalc import ocr_condition_args, RunContext, sub_workflow

# 右侧饰品列表区域（1280x720 实测：卡片 x=645+92*列，列表右边界 ≈1120）
GRID_REGION = {"x": 615, "y": 195, "width": 505, "height": 345}
# 逐格匹配（开发者要求：复用本流程的格子截取，但卡片宽高上下各多 CELL_PAD 像素）：
# 每格把卡片矩形四周各放宽 CELL_PAD 像素作为搜索窗口，再用
# observe.match_asset_group_in_regions 在同一帧里分别匹配各窗口（模板只读、解码一次）。
# 窗口内可匹配位置从整块区域的上万个降到几十个；现场实测整块匹配（505x345）单次约 11 秒。
CELL_PAD = 10
# 已保存饰品图鉴组：整组匹配显式传 GIFT_GROUP_THRESHOLD——开发者要求从 Action 默认的 0.9 收紧到 0.95
# （比原来 0.85 的自定义阈值也更严）。达不到该阈值的格子一律进入点选收录：
# 无论它是新饰品还是已入库但外观与现有模板差得较多，都要补一张裁剪，下次才能按该阈值命中。
GIFT_GROUP = "mirror/gift"
# 组模板匹配阈值（开发者要求：自维护饰品的整组匹配从默认 0.9 改为 0.95）
GIFT_GROUP_THRESHOLD = 0.95
# 卡片框左下角的暗色角标：素材 mirror/shop/ego_corner_dark。命中说明该位置的饰品选中不了、无法维护
# （现场表现：点击后左侧名字横幅不变）。开发者要求这种格子直接跳过——不点选、不收录，也不记 warning。
# 搜索窗口与逐格 mirror/gift 匹配共用同一套格子几何，阈值与 step.mirror_sell_gift_slot 的角标一致。
DARK_CORNER_ASSET = "mirror/shop/ego_corner_dark"
DARK_CORNER_THRESHOLD = 0.8
# 卡片框左下角的高光角标：素材 mirror/shop/ego_corner_highlight（现场 18x18）。命中说明这一格正是
# 弹窗打开时处于选中态的饰品（上一轮留下的选中高亮）——点它读到的名字不会变、裁剪还会带选中高亮，
# 所以与暗角标一样直接忽略：不点选、不收录、不记 warning。只在每屏起始帧上算一次，
# 本轮自己点出来的高亮不会被误当成跳过对象。
HIGHLIGHT_CORNER_ASSET = "mirror/shop/ego_corner_highlight"
HIGHLIGHT_CORNER_THRESHOLD = 0.8
# 命中中心与格子中心的横纵偏差在这个范围内就算同一个格子
SAME_CELL_RADIUS = 40
# 卡片几何（与 step.mirror_sell_gift_slot 保持一致，1280x720 现场实测）：
# 第 1 列卡片左边 645、列距 92（不是整百）、卡宽 68、卡高 73；行距 107
COLUMNS = 5
COLUMN_LEFT = 645
COL_STEP = 92
CARD_WIDTH = 68
CARD_HEIGHT = 73
# 每列卡片中心的标称 x（列号 0 起），只用于 debug 日志里说明这一屏扫到了哪些格子位置
COLUMN_CENTERS = [COLUMN_LEFT + COL_STEP * column + CARD_WIDTH // 2 for column in range(COLUMNS)]
# 价格数字中心 y 比卡片顶边低 89（现场复核：卡片顶 215 的价格在 304、顶 322 的价格在 411）
PRICE_TOP_DELTA = 89
# 同一行的价格数字 y 相差不超过这么多像素
ROW_TOLERANCE = 8
# 一行至少要有这么多个价格数字才算真实的卡片行（单条数字是等级字样与图标噪声）
MIN_ROW_PRICES = 2
# 开发者现场说明：弹窗最多只完整显示两行（十个）；首行卡片顶边实测 215，
# 高于首行再减 TOP_BUFFER 的价格行属于被列表上沿裁切的残行，连卡片都截不到，一律忽略。
FIRST_ROW_TOP = 215
TOP_BUFFER = 8
# 列表底边：卡片底边超过这里就算被裁切（实测列表区域下沿约 535）
LIST_BOTTOM = 535
# 滚动条判定与滚动动作都集中在 step.mirror_sell_gift_scroll 里（开发者要求与饰品合成
# step.mirror_shop_fuse_scroll 统一口径：把判定做进 Step、先判后滚——滚动条不存在就不滚，
# 直接按「没有更多屏」结束）。本层不再自己匹配滑块模板，也不再传滚动格数。
# 最多处理几屏：每屏至多两行十个，防止滚动不生效时空转
MAX_SCREENS = 4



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


def _cell_center(row_top: int, column: int):
    """卡片标称顶边 + 列号 → 标称卡片中心（仅作为角标搜索基准，实际裁剪由角标倒推）。"""
    left = COLUMN_LEFT + COL_STEP * column
    return (left + CARD_WIDTH // 2, row_top + CARD_HEIGHT // 2)


def _rows(ctx: RunContext, frame_ocr: dict) -> list:
    """
    从格区价格数字反推这一屏的卡片行：价格中心 y 按 8 像素聚行，行顶边 = 价格 y - 89。
    只保留完整可见的行：顶边不低于首行基线 215 再减 8 像素缓冲，且卡片底边不超过列表下沿；
    滚动后贴在列表上沿、被裁掉大半的残行一律忽略——这类行既截不到完整卡片，点它也选不中饰品
    （开发者补充的现场说明）。返回 [(行顶边, 该行价格数字列表), ...]，按行顶边从上到下。
    """
    result = _frame_ocr(ctx, frame_ocr, GRID_REGION) or {}
    clusters: list = []
    for item in result.get("items") or []:
        digits = re.sub(r"[^0-9]", "", str(item.get("text", "")))
        center = item.get("centerxy")
        if len(digits) < 2 or not center:
            continue
        y = int(center[1])
        for cluster in clusters:
            if abs(cluster[0] - y) <= ROW_TOLERANCE:
                cluster[1].append(digits)
                break
        else:
            clusters.append([y, [digits]])
    rows = []
    for y, prices in clusters:
        if len(prices) < MIN_ROW_PRICES:
            continue
        top = y - PRICE_TOP_DELTA
        if top < FIRST_ROW_TOP - TOP_BUFFER:
            ctx.log(
                f"价格行 y={y} 反推的卡片顶边 {top} 高于首行 {FIRST_ROW_TOP}，"
                "按被裁切的残行忽略（截不到完整卡片）"
            )
            continue
        if top + CARD_HEIGHT > LIST_BOTTOM:
            ctx.log(
                f"价格行 y={y} 反推的卡片底边 {top + CARD_HEIGHT} 超出列表下沿 {LIST_BOTTOM}，忽略"
            )
            continue
        rows.append((top, prices))
    rows.sort()
    return rows


def _rows_report(title: str, rows: list, cells: dict) -> str:
    """
    把命中格子排成一条日志文案：行从上到下，行内从左到右。
    rows 是本次识别到的完整卡片行（顺序即屏内行序）；cells 的键是 (行顶边, 0 起列号)，
    值是 (素材逻辑名, 匹配分数, 哈希, 命中中心)。没命中的行也写出来，方便对照整屏核对。
    """
    lines = []
    for index, (top, _prices) in enumerate(rows, start=1):
        parts = [
            f"第{column + 1}列 {name or '(同名素材)'}（score {score}）"
            for (cell_top, column), (name, score, _sha256, _center) in sorted(
                cells.items(), key=lambda item: item[0][1]
            )
            if cell_top == top
        ]
        lines.append(f"第{index}行（卡片顶边 {top}）：" + ("；".join(parts) if parts else "未命中"))
    return (
        f"{title}命中 {len(cells)} 个已存过的饰品（按行从上到下、行内从左到右）："
        + " ｜ ".join(lines)
    )


def _layout_report(
    ctx: RunContext, title: str, rows: list, cells: dict, dark: dict, highlight: dict
) -> None:
    """
    debug 级别记录本屏检测明细：命中的饰品按「行从上到下、行内从左到右」排好，
    未命中的格子与暗角标格子另起一条日志单独记录，都带格子位置（行号／列号）与画面坐标。
    rows 是本次识别到的完整卡片行（顺序即屏内行序）；cells 的键是 (行顶边, 0 起列号)，
    值是 (素材逻辑名, 匹配分数, 哈希, 命中中心)；dark 的键同样是 (行顶边, 0 起列号)，
    值是暗角标 mirror/shop/ego_corner_dark 的最高分（这些位置的饰品无法维护、不点选）；
    highlight 同理，值是高光角标 mirror/shop/ego_corner_highlight 的最高分
    （这些位置正是当前选中的饰品，同样不点选）。
    命中中心取真实匹配位置，未命中只能给出格子的标称中心，便于对照整屏核对哪一格还没入库。
    """
    matched_lines = []
    missing = []
    dark_cells = []
    highlight_cells = []
    for index, (top, _prices) in enumerate(rows, start=1):
        parts = []
        for column in range(COLUMNS):
            cx, cy = _cell_center(top, column)
            cell = cells.get((top, column))
            if cell is None:
                if (top, column) in dark:
                    dark_cells.append(
                        f"第{index}行第{column + 1}列@({cx},{cy}) score {dark[(top, column)]}"
                    )
                    parts.append(
                        f"第{column + 1}列 暗角标（无法维护，score {dark[(top, column)]}）"
                    )
                    continue
                if (top, column) in highlight:
                    highlight_cells.append(
                        f"第{index}行第{column + 1}列@({cx},{cy}) score {highlight[(top, column)]}"
                    )
                    parts.append(
                        f"第{column + 1}列 高光角标（当前选中，score {highlight[(top, column)]}）"
                    )
                    continue
                missing.append(f"第{index}行第{column + 1}列@({cx},{cy})")
                continue
            name, score, _sha256, center = cell
            hit_center = center or (cx, cy)
            parts.append(
                f"第{column + 1}列 {name or '(同名素材)'}"
                f"（score {score}，命中中心 {hit_center[0]},{hit_center[1]}）"
            )
        matched_lines.append(
            f"第{index}行（卡片顶边 {top}）：" + ("；".join(parts) if parts else "本行没有命中")
        )
    ctx.log(
        f"{title}：命中 {len(cells)} 个饰品，按行从上到下、行内从左到右排列 → "
        + " ｜ ".join(matched_lines),
        level="debug",
    )
    ctx.log(
        f"{title}：未命中 {len(missing)} 个格子（行／列／标称中心）→ "
        + ("、".join(missing) if missing else "无")
        + f"；暗角标 {len(dark_cells)} 个格子（无法维护、跳过、不记 warning）→ "
        + ("、".join(dark_cells) if dark_cells else "无")
        + f"；高光角标 {len(highlight_cells)} 个格子（当前选中的饰品、跳过、不记 warning）→ "
        + ("、".join(highlight_cells) if highlight_cells else "无"),
        level="debug",
    )


def _nearest_cell(hit: dict, rows: list):
    """整块匹配兜底时把命中中心归到最近的格子（格子中心 ±SAME_CELL_RADIUS 内）；归不到返回 None。"""
    center = hit.get("centerxy")
    if not center:
        return None
    x, y = int(center[0]), int(center[1])
    best = None
    for top, _prices in rows:
        for column in range(COLUMNS):
            cx, cy = _cell_center(top, column)
            if abs(x - cx) <= SAME_CELL_RADIUS and abs(y - cy) <= SAME_CELL_RADIUS:
                distance = abs(x - cx) + abs(y - cy)
                if best is None or distance < best[0]:
                    best = (distance, top, column)
    return None if best is None else (best[1], best[2])


def _cell_windows(ctx: RunContext, rows: list) -> list:
    """
    每格一个搜索窗口（开发者要求：复用本流程的格子截取，但卡片宽高上下各多 CELL_PAD 像素）：
    用第 1 列左边 645、列距 92、卡片 68x73 的现场几何生成卡片矩形，四周各放宽 CELL_PAD 像素，
    再夹在格区区域内；夹完小于卡片的格子不参与匹配（整卡已不可见）。
    返回 [(窗口, 行顶边, 0 起列号), ...]，按「行从上到下、行内从左到右」。
    """
    windows: list = []
    x_max = GRID_REGION["x"] + GRID_REGION["width"]
    y_max = GRID_REGION["y"] + GRID_REGION["height"]
    for top, _prices in rows:
        for column in range(COLUMNS):
            left = COLUMN_LEFT + COL_STEP * column
            x0 = max(left - CELL_PAD, GRID_REGION["x"])
            y0 = max(top - CELL_PAD, GRID_REGION["y"])
            x1 = min(left + CARD_WIDTH + CELL_PAD, x_max)
            y1 = min(top + CARD_HEIGHT + CELL_PAD, y_max)
            if x1 - x0 < CARD_WIDTH or y1 - y0 < CARD_HEIGHT:
                ctx.log(
                    f"第{column + 1}列（卡片顶边 {top}）的搜索窗口夹到格区后小于卡片，跳过这一格",
                    level="warning",
                )
                continue
            windows.append(
                ({"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}, top, column)
            )
    return windows


def _corner_cells(ctx: RunContext, windows: list, asset: str, threshold: float) -> dict:
    """
    逐格识别卡片框左下角的一种角标（asset/threshold 由调用方传入）：在调用方刚截的同一帧上，
    对每个格子用与逐格 mirror/gift 匹配相同的窗口（卡片四周各放宽 CELL_PAD 像素，再夹在格区区域内）
    匹配一次。两种角标含义不同、处理相同：
    - mirror/shop/ego_corner_dark：该位置的饰品选中不了、无法维护（现场点击后左侧名字横幅不变）；
    - mirror/shop/ego_corner_highlight：该位置正是当前处于选中态的饰品（上一轮留下的选中高亮）。
    两类格子上层都直接跳过——不点选、不收录、不记 warning。
    窗口夹到格区后小于卡片的格子不在 windows 里（整卡不可见，本来也不会被点选）。
    返回 {(行顶边, 0 起列号): 最高 score}，按「行从上到下、行内从左到右」逐个窗口匹配。
    """
    found: dict = {}
    for window, top, column in windows:
        hits = (
            ctx.action(
                "observe.match_asset",
                asset=asset,
                region=window,
                threshold=threshold,
            )
            or []
        )
        scores = [float(hit.get("score") or 0.0) for hit in hits if hit.get("centerxy")]
        if scores:
            found[(top, column)] = round(max(scores), 3)
    return found


def _saved_cells(
    ctx: RunContext, windows: list, rows: list, dark: dict, highlight: dict
) -> dict:
    """
    对当前帧的格区按「每格一个搜索窗口」做 mirror/gift 图鉴组识别：窗口由本屏价格行反推的行顶边
    与固定列几何生成，卡片宽高上下各放宽 CELL_PAD 像素，交给 observe.match_asset_group_in_regions
    在同一帧里分别匹配（模板只读、解码一次；阈值显式传 GIFT_GROUP_THRESHOLD＝0.95）；
    窗口不可用时退回一次整块 match_asset_group（同样传该阈值，结果按最近的格子归属）。
    返回 {命中格子(行顶边, 列号): (素材逻辑名, score, sha256, 命中中心)}；
    本屏最终的命中／未命中明细由 _layout_report 在 debug 级别按行列写清。
    落在这些格子里的饰品说明素材库里已经存过，本次不再点选、也不重复保存；
    只有没命中的格子才进入逐个点选、读名字、判流派、存档的循环。
    整组识别是唯一判据：开发者要求取消原来 0.75 的放宽阈值复核，并把阈值从 Action 默认的 0.9
    收紧到 GIFT_GROUP_THRESHOLD＝0.95——低于这个阈值的格子不能判成「已存过」，
    无论它是新饰品还是已入库但当前外观与现有模板差得较多（换皮肤、缩放漂移、残留选中态），
    都交给点选收录补一张裁剪，这样图鉴下次才能按 0.95 阈值命中同一件饰品。
    windows 是调用方按本屏行几何算好的逐格搜索窗口（与暗角标／高光角标共用同一套几何）。
    dark 是调用方先行识别的暗角标格子（键 (行顶边, 0 起列号)）：这些位置的饰品无法维护；
    highlight 是命中高光角标的格子：这些位置正是当前处于选中态的饰品。
    两类都不进入点选收录，只在计数与 debug 明细里单独列出，不记 warning。
    """
    pairs: list = []
    if windows:
        groups = (
            ctx.action(
                "observe.match_asset_group_in_regions",
                group=GIFT_GROUP,
                regions=[window for window, _top, _column in windows],
                threshold=GIFT_GROUP_THRESHOLD,
                nms=False,
            )
            or []
        )
        for index, (_window, top, column) in enumerate(windows):
            window_hits = groups[index] if index < len(groups) else []
            for hit in window_hits or []:
                pairs.append((hit, (top, column)))
        ctx.log(
            f"本屏按格子逐窗匹配：{len(windows)} 个窗口（卡片四周各放宽 {CELL_PAD} 像素），"
            f"共命中 {len(pairs)} 条"
        )
    else:
        ctx.log(
            "本屏没有可用的格子窗口，退回一次整块匹配（较慢，结果按最近的格子归属）",
            level="warning",
            screenshot=True,
        )
        whole = (
            ctx.action(
                "observe.match_asset_group",
                group=GIFT_GROUP,
                region=GRID_REGION,
                threshold=GIFT_GROUP_THRESHOLD,
                nms=False,
            )
            or []
        )
        pairs = [(hit, _nearest_cell(hit, rows)) for hit in whole]
    cells: dict = {}
    for hit, cell in pairs:
        center = hit.get("centerxy")
        if not center:
            continue
        x, y = int(center[0]), int(center[1])
        if cell is None:
            ctx.log(
                f"mirror/gift 命中 {hit.get('logical_name')} @{center} 但中心落在格子外"
                "（多在被裁切的残行上），忽略"
            )
            continue
        cx, cy = _cell_center(cell[0], cell[1])
        if abs(x - cx) > SAME_CELL_RADIUS or abs(y - cy) > SAME_CELL_RADIUS:
            ctx.log(
                f"mirror/gift 命中 {hit.get('logical_name')} @{center} 偏离第{cell[1] + 1}列"
                f"（卡片顶边 {cell[0]}）的格子中心 ({cx},{cy}) 超过 {SAME_CELL_RADIUS} 像素，忽略"
            )
            continue
        candidate = (str(hit.get("logical_name") or ""), round(float(hit.get("score", 0.0)), 3),
                     str(hit.get("sha256") or ""), (x, y))
        old = cells.get(cell)
        if old is None:
            cells[cell] = candidate
        elif old[0] and old[0] != candidate[0]:
            cells[cell] = ("", 0.0, "", (x, y))
    ctx.log(
        _rows_report(f"本屏 mirror/gift 全组匹配（阈值 {GIFT_GROUP_THRESHOLD}）", rows, cells)
    )
    # 不再有 0.75 放宽阈值的第二遍复核：没达到阈值 0.95 的格子全部留给上层点选收录
    # （命中暗角标 mirror/shop/ego_corner_dark 或高光角标 mirror/shop/ego_corner_highlight 的格子除外：
    # 前者饰品无法维护、后者正是当前选中的饰品，都由上层直接跳过）
    dark_only = sum(1 for cell in dark if cell not in cells)
    highlight_only = sum(
        1 for cell in highlight if cell not in cells and cell not in dark
    )
    unmatched = len(rows) * COLUMNS - len(cells) - dark_only - highlight_only
    ctx.log(
        f"本屏 {len(rows) * COLUMNS} 个格子里 {len(cells)} 个按阈值 {GIFT_GROUP_THRESHOLD} 命中已存过，"
        f"{dark_only} 个命中暗角标 {DARK_CORNER_ASSET}（饰品无法维护、跳过、不记 warning），"
        f"{highlight_only} 个命中高光角标 {HIGHLIGHT_CORNER_ASSET}（当前选中的饰品、跳过、不记 warning），"
        f"其余 {unmatched} 个格子无论新老饰品都进入点选收录"
    )
    # 本屏最终的命中／未命中明细：命中按行列排好，未命中、暗角标与高光角标各起一行，全部带位置（debug 级）
    _layout_report(ctx, "本屏 mirror/gift 检测明细", rows, cells, dark, highlight)
    return cells


# 商店页标题与左下角三个页签：与 task.mirror／step.mirror_sell_gift_popup 使用同一套区域。
# 既用于「只在商店里才动手」的保护，也用于按画面 OCR 判定界面语言（不依赖 RunState 旧记录、不用人工名单）。
SHOP_TITLE_REGION = {"x": 150, "y": 92, "width": 280, "height": 58}
SHOP_TABS_REGION = {"x": 130, "y": 360, "width": 330, "height": 60}
# 三个页签的中英写法：只用来数命中个数，不把某一个译名当成定论
RUNTIME_KEY = "mirror.runtime"


def _ocr_items(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> list:
    """对当前帧指定区域做一次局部 OCR，返回全部条目；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    return list(result.get("items") or [])


def _items_text(items: list) -> str:
    """把一组 OCR 条目拼成规范化小写文本（去符号，保留中文），与 _popup_open 的口径一致。"""
    joined = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return re.sub(r"[^\w]", "", joined.lower())


def _dump_ocr(ctx: RunContext, frame_ocr: dict, label: str, region: dict[str, int]) -> str:
    """
    排查用：把该区域的 OCR 原文逐条写进 debug 日志（文字、中心、分数），并返回规范化文本。
    中文界面适配只能靠现场记录判断哪块区域读到了什么，所以这里不过滤任何条目。
    """
    items = _ocr_items(ctx, frame_ocr, region)
    detail = "；".join(
        f"{str(item.get('text', '')).strip()}@({int((item.get('centerxy') or [0, 0])[0])},"
        f"{int((item.get('centerxy') or [0, 0])[1])}) s={round(float(item.get('score') or 0.0), 3)}"
        for item in items
    )
    ctx.log(f"[排查] {label} {region} OCR 原文：{detail or '无条目'}", level="debug")
    return _items_text(items)


def _locale_from_screen(ctx: RunContext, frame_ocr: dict) -> tuple[str, str]:
    """
    只按当前画面的 OCR 判定商店界面语言，返回 (语言, 依据)。
    先看左上角标题「商店」/shop 是否互斥命中；标题不足以区分时看左下角页签横带：
    含汉字即 zh_CN，只含 ASCII 字母即 en。不写死任何中文译名，也不使用人工提供的名单。
    """
    title = _items_text(_ocr_items(ctx, frame_ocr, SHOP_TITLE_REGION))
    chinese = "商店" in title
    english = "shop" in title
    if chinese != english:
        return ("zh_CN" if chinese else "en"), f"标题 {title!r}"
    band = _items_text(_ocr_items(ctx, frame_ocr, SHOP_TABS_REGION))
    if any("\u4e00" <= char <= "\u9fff" for char in band):
        return "zh_CN", f"页签含汉字 {band!r}"
    if any(char.isascii() and char.isalpha() for char in band):
        return "en", f"页签只含 ASCII 字母 {band!r}"
    return "", f"标题与页签都读不到可区分文字（title={title!r} band={band!r}）"


def _ensure_locale(ctx: RunContext, frame_ocr: dict) -> str:
    """
    取得本次自维护要用的界面语言：优先用 task.mirror 已记录的 shop_gift_language；
    没有记录（试跑、恢复重入、换楼层被复位）时用当前画面 OCR 现场判定并写回 RunState，
    这样名称池 mirror/gift/_names/<locale> 完全靠现场证据建立，不依赖人工名单或翻译。
    """
    settings = ctx.run_state.settings
    runtime = settings.get(RUNTIME_KEY) if isinstance(settings, dict) else None
    if not isinstance(runtime, dict):
        runtime = {}
        if isinstance(settings, dict):
            settings[RUNTIME_KEY] = runtime
    recorded = runtime.get("shop_gift_language")
    if recorded in ("en", "zh_CN"):
        ctx.log(f"沿用已记录的商店界面语言 {recorded}")
        return str(recorded)
    locale, note = _locale_from_screen(ctx, frame_ocr)
    if locale:
        runtime["shop_gift_language"] = locale
        ctx.log(f"按当前画面 OCR 判定商店界面语言为 {locale}（依据 {note}），已写回 RunState")
        return locale
    ctx.log(f"无法判定商店界面语言（{note}），本次不做饰品自维护", level="warning", screenshot=True)
    return ""


@sub_workflow
def execute(ctx: RunContext, *, dry_run: bool = False, max_slots: int = 0) -> dict[str, str | bool]:
    """
    自维护饰品主流程：打开 Sell E.G.O Gift 弹窗 → 逐屏逐格识别未保存的饰品并按流派存档 → 关闭弹窗。
    dry_run=True 时只识别与记录日志、不写共享素材库；max_slots>0 时最多处理这么多个格子（0 表示不限制）。
    界面语言优先用 task.mirror 的记录，没有记录时按当前画面 OCR 现场判定（标题「商店」/shop 与页签汉字），
    因此试跑或恢复重入也能自维护；名称池合并当前语言索引与现场别名。
    只在商店页或弹窗已开着时动手，不在别的页面盲点坐标（不满足时返回 reason=not_in_shop）。
    返回 completed（是否走完关闭弹窗）、reason、saved（写入素材的张数）、distinct（涉及几个饰品名）、
    skipped、empty、dark、highlight、screens 计数；dark 是命中暗角标 mirror/shop/ego_corner_dark、
    饰品无法维护而跳过的格子数；highlight 是命中高光角标 mirror/shop/ego_corner_highlight、
    即当前处于选中态而跳过的格子数（两类格子都不点选、不收录，也不记 warning）。
    任何识别失败都不抛错，最多返回 completed=False，让购买循环继续；
    标题、页签、弹窗标题与名字区的 OCR 原文按 debug 记录（[排查] 前缀），供中文适配核对。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    # 只在商店页（或弹窗已经开着）时动手：试跑、恢复重入时若停在别的页面，一律不点固定坐标
    if not ctx.condition("step.mirror_sell_gift_close", **ocr_condition_args(_frame_ocr(ctx, frame_ocr))) and not ctx.condition("sub_workflow.mirror_shop", **ocr_condition_args(_frame_ocr(ctx, frame_ocr))):
        ctx.log(
            "当前画面既不是商店页、也没有 Sell E.G.O Gift 弹窗，跳过饰品自维护（不做任何输入）",
            level="warning",
            screenshot=True,
        )
        return {
            "completed": False,
            "reason": "not_in_shop",
            "saved": "0",
            "skipped": "0",
            "empty": "0",
            "dark": "0",
            "highlight": "0",
            "screens": "0",
        }
    locale = _ensure_locale(ctx, frame_ocr)
    if locale not in ("en", "zh_CN"):
        return {"completed": False, "reason": "unknown_shop_language"}
    pool = f"mirror/gift/_names/{locale}"
    named = set(ctx.action("observe.list_asset_aliases", group=pool).values())
    aliases = len(named)
    gift_index = ctx.action("page_resource.read_json", page_id="mirror.settings", name="gift_ocr") or {}
    for targets in gift_index.get(locale, {}).values():
        named.update(targets)
    ctx.log(
        f"名称池 {pool} 别名覆盖 {aliases} 件，合并当前语言索引后覆盖 {len(named)} 件"
        "（缺名称的格子在本层按现场读到的名字补别名，不靠人工名单）"
    )
    opened = ctx.call("step.mirror_sell_gift_popup") or {}
    status = str(opened.get("status") or "")
    if status not in ("opened", "already_open"):
        ctx.log(
            "Sell E.G.O Gift 弹窗打不开，本次跳过饰品自维护（不影响后续购买）",
            level="warning",
            screenshot=True,
        )
        return {
            "completed": False,
            "reason": "sell_gift_popup_missing",
            "saved": "0",
            "skipped": "0",
            "empty": "0",
            "dark": "0",
            "highlight": "0",
            "screens": "0",
        }

    checked_assets = set()
    handled: list = []
    # 本轮写入过的素材逻辑名，用于在日志里区分「写入几张图」与「涉及几个饰品名」
    written_assets: list = []
    saved = 0
    skipped = 0
    empty = 0
    # 命中暗角标 mirror/shop/ego_corner_dark、饰品无法维护而跳过的格子数（不点选、不收录、不记 warning）
    dark_count = 0
    # 命中高光角标 mirror/shop/ego_corner_highlight、即当前处于选中态而跳过的格子数（同样不点选、不收录）
    highlight_count = 0
    processed = 0
    screens = 0
    # 已处理过的卡片行签名（该行价格数字集合）：滚动后与上一屏重叠的行不再重复点选
    seen_rows: set = set()
    for screen_index in range(1, MAX_SCREENS + 1):
        frame_ocr.clear()
        ctx.action("observe.capture_screen")
        if not ctx.condition("step.mirror_sell_gift_close", **ocr_condition_args(_frame_ocr(ctx, frame_ocr))):
            ctx.log(
                f"第{screen_index}屏：Sell E.G.O Gift 弹窗已不在，结束扫描",
                level="warning",
                screenshot=True,
            )
            break
        screens = screen_index
        rows = _rows(ctx, frame_ocr)
        if not rows:
            ctx.log(f"第{screen_index}屏：格区里没有完整可见的卡片行，结束扫描")
            break
        fresh_rows = [
            (top, prices)
            for top, prices in rows
            if tuple(sorted(prices)) not in seen_rows
        ]
        if not fresh_rows:
            ctx.log(f"第{screen_index}屏：识别到的卡片行都已经处理过，结束扫描")
            break
        rows = fresh_rows
        # 角标识别与 mirror/gift 整组匹配都基于本屏起始帧（这些调用之间没有任何动作，不刷新截图）：
        # 命中 mirror/shop/ego_corner_dark 的格子说明该位置的饰品选中不了、无法维护；
        # 命中 mirror/shop/ego_corner_highlight 的格子说明那一格正是当前处于选中态的饰品。
        # 两类格子上层都直接跳过（不点选、不收录、不记 warning）。
        windows = _cell_windows(ctx, rows)
        dark = _corner_cells(ctx, windows, DARK_CORNER_ASSET, DARK_CORNER_THRESHOLD)
        highlight = _corner_cells(
            ctx, windows, HIGHLIGHT_CORNER_ASSET, HIGHLIGHT_CORNER_THRESHOLD
        )
        already = _saved_cells(ctx, windows, rows, dark, highlight)
        geometry = "；".join(
            f"第{index}行 卡片顶边 {top}、价格中心 y={sorted(prices)}、"
            f"列中心 x={COLUMN_CENTERS}"
            for index, (top, prices) in enumerate(rows, start=1)
        )
        ctx.log(f"第{screen_index}屏格区几何：{geometry}", level="debug")
        pending = [
            (top, column)
            for top, _prices in rows
            for column in range(COLUMNS)
            if ((top, column) not in already or (
                already[(top, column)][0] and already[(top, column)][0] not in named
            ))
            and (top, column) not in dark
            and (top, column) not in highlight
        ]
        ctx.log(
            f"第{screen_index}屏：按价格行反推出 {len(rows)} 个未处理过的完整卡片行"
            f"（卡片顶边 {[top for top, _prices in rows]}），"
            f"mirror/gift 整组命中 {len(already)} 个已存过的格子，"
            f"{len(dark)} 个格子命中暗角标 {DARK_CORNER_ASSET}（饰品无法维护，跳过、不记 warning），"
            f"{len(highlight)} 个格子命中高光角标 {HIGHLIGHT_CORNER_ASSET}（当前选中的饰品，跳过、不记 warning），"
            f"待点选 {len(pending)} 格（图像未匹配或缺当前语言名称）"
        )
        limit_reached = False
        for row_number, (top, _prices) in enumerate(rows, start=1):
            seen_rows.add(tuple(sorted(_prices)))
            for column in range(COLUMNS):
                column_number = column + 1
                known_cell = already.get((top, column))
                known_asset = known_cell[0] if known_cell else ""
                if (top, column) in dark:
                    # 暗角标格子的饰品选中不了、无法维护：不点选、不收录，按开发者要求也不记 warning
                    dark_count += 1
                    ctx.log(
                        f"第{row_number}行第{column_number}列：命中暗角标 {DARK_CORNER_ASSET}"
                        f"（score {dark[(top, column)]}），该位置的饰品无法维护，跳过（不记 warning）"
                    )
                    continue
                if (top, column) in highlight:
                    # 高光角标格子正是当前选中的饰品：点它名字不会变、裁剪还会带高亮，同样不点选、不收录
                    highlight_count += 1
                    ctx.log(
                        f"第{row_number}行第{column_number}列：命中高光角标 {HIGHLIGHT_CORNER_ASSET}"
                        f"（score {highlight[(top, column)]}），该格子是当前选中的饰品，跳过（不记 warning）"
                    )
                    continue
                if known_cell and (not known_asset or known_asset in named):
                    skipped += 1
                    if not known_asset:
                        ctx.log("同一格命中多个饰品主素材，跳过收录。", level="warning", screenshot=True)
                    continue
                if max_slots > 0 and processed >= max_slots:
                    ctx.log(f"已达到本次处理的格子上限 {max_slots}，提前结束扫描")
                    limit_reached = True
                    break
                cx, cy = _cell_center(top, column)
                processed += 1
                scan_reason = (
                    f"图像命中 {known_asset}，缺少 {locale} 名称，点选核对"
                    if known_asset else f"mirror/gift 未达阈值 {GIFT_GROUP_THRESHOLD}，进入点选收录"
                )
                ctx.log(
                    f"第{row_number}行第{column_number}列：{scan_reason}"
                    f"（格子标称中心 {cx},{cy}）",
                    level="debug",
                )
                result = (
                    ctx.call(
                        "step.mirror_sell_gift_slot",
                        row=row_number,
                        col=column_number,
                        cx=cx,
                        cy=cy,
                        handled="|".join(handled),
                        dry_run=dry_run,
                        known_asset=known_asset,
                    )
                    or {}
                )
                slot_status = str(result.get("status") or "")
                name = str(result.get("name") or "")
                if slot_status == "known":
                    named.add(result["asset"])
                    skipped += 1
                    ctx.log(f"已确认 {name} 对应 {result['asset']}，无需补录", level="debug")
                    continue
                if slot_status in ("saved", "alias_added", "dry_run"):
                    if slot_status in ("saved", "alias_added"):
                        named.add(str(result["asset"]))
                    if slot_status == "alias_added":
                        skipped += 1
                        if name:
                            handled.append(name)
                        continue
                    if slot_status == "saved":
                        checked_assets.add(result["asset"])
                    saved += 1
                    written_assets.append(str(result.get("asset") or name))
                    if name:
                        handled.append(name)
                elif slot_status in ("keyword_unknown", "name_conflict"):
                    skipped += 1
                    if name:
                        handled.append(name)
                elif slot_status == "unchanged":
                    # 点击前后左侧名字相同：这一击没有换选中项（空格子，或该卡本来就是选中态、裁剪带高亮）
                    empty += 1
                elif slot_status in ("empty", "duplicate"):
                    empty += 1
                    if name:
                        handled.append(name)
                else:
                    ctx.log(
                        f"第{row_number}行第{column_number}列返回未知状态 {slot_status!r}，按跳过处理",
                        level="warning",
                    )
                    skipped += 1
            if limit_reached:
                break
        ctx.log(
            f"第{screen_index}屏处理完：写入素材 {saved} 个（涉及 {len(set(written_assets))} 个饰品名）、"
            f"跳过 {skipped}、空格 {empty}、暗角标跳过 {dark_count}、高光角标跳过 {highlight_count}"
            f"（演练模式 {dry_run}）"
        )
        # 滚动判定与滚动动作都交给 step.mirror_sell_gift_scroll（与饰品合成同一口径：先判后滚）：
        # 滑块没命中 → 按列表没有更多屏处理，不滚、直接结束；滑块到底 → 结束；
        # 只有「滑块存在且没到底」才真的往下滚一屏。最后一屏不再探测（本来也不会再滚）。
        if max_slots > 0 and processed >= max_slots:
            break
        if screen_index < MAX_SCREENS:
            scroll = ctx.call("step.mirror_sell_gift_scroll") or {}
            scroll_action = str(scroll.get("action") or "")
            if scroll_action == "scrolled":
                ctx.log(
                    f"第{screen_index}屏处理完，已往下滚一屏继续找下一屏"
                    f"（滚动前滑块 y={scroll.get('thumb_y')}）"
                )
            elif scroll_action == "at_bottom":
                ctx.log(
                    f"第{screen_index}屏：滚动条滑块已到滑轨底部"
                    f"（y={scroll.get('thumb_y')}），列表到底，结束扫描"
                )
                break
            elif scroll_action == "no_scrollbar":
                ctx.log(
                    f"第{screen_index}屏：右侧没有匹配到滚动条滑块，按列表没有更多屏处理，"
                    "不滚动、结束扫描（若滑块模板在现场失效，后续屏不会被扫描）"
                )
                break
            elif scroll_action == "not_popup":
                ctx.log(
                    f"第{screen_index}屏：Sell E.G.O Gift 弹窗已不在，结束扫描",
                    level="warning",
                    screenshot=True,
                )
                break
            else:
                ctx.log(
                    f"第{screen_index}屏：滚动步骤返回未知动作 {scroll_action!r}，结束扫描",
                    level="warning",
                    screenshot=True,
                )
                break

    closed = ctx.call("step.mirror_sell_gift_close") or {}
    if str(closed.get("status") or "") == "still_open":
        ctx.log("第一次没能关掉 Sell E.G.O Gift 弹窗，再点一次 Close", level="warning")
        ctx.call("step.mirror_sell_gift_close")
    distinct_assets = len(set(written_assets))
    ctx.log(
        f"饰品自维护结束：扫描 {screens} 屏、处理 {processed} 个格子；"
        f"{'演练识别' if dry_run else '写入素材'} {saved} 个（涉及 {distinct_assets} 个饰品名，"
        f"同名重复写入 {max(0, saved - distinct_assets)} 次）、跳过 {skipped}、空格 {empty}、"
        f"暗角标跳过 {dark_count}、高光角标跳过 {highlight_count}"
        f"（演练模式 {dry_run}）；写入数是本轮写入素材的格子数，不是图鉴新增饰品数"
    )
    return {
        "completed": True,
        "reason": "dry_run" if dry_run else "done",
        "saved": str(saved),
        "distinct": str(distinct_assets),
        "skipped": str(skipped),
        "empty": str(empty),
        "dark": str(dark_count),
        "highlight": str(highlight_count),
        "screens": str(screens),
    }
