"""从本机 Unity 缓存生成饰品页离线资料。用法 python scripts/build_gift_catalog.py 游戏安装目录 输出.json"""

import json
import re
import struct
import sys
from pathlib import Path


def decompress(data, size):
    """仅解析本地 UnityFS 的 LZ4 块，限制解压长度。"""
    out = bytearray()
    pos = 0

    def length(n):
        nonlocal pos
        if n == 15:
            while True:
                extra = data[pos]
                pos += 1
                n += extra
                if extra < 255:
                    break
        return n

    while pos < len(data):
        token = data[pos]
        pos += 1
        count = length(token >> 4)
        out.extend(data[pos:pos + count])
        pos += count
        if pos >= len(data):
            break
        distance = int.from_bytes(data[pos:pos + 2], "little")
        pos += 2
        count = length(token & 15) + 4
        if not 0 < distance <= len(out) or len(out) + count > size:
            raise ValueError("无效的压缩块")
        start = len(out) - distance
        chunk = out[start:start + count]
        out.extend((chunk * ((count + distance - 1) // distance))[:count])
    if len(out) != size or pos != len(data):
        raise ValueError("解压长度不符")
    return out


def static_data():
    """按当前 Addressables 索引选取缓存，遇到未知格式停止生成。"""
    root = Path.home() / "AppData/LocalLow"
    index = root / "ProjectMoon/LimbusCompany/com.unity.addressables/catalog_S1.bin"
    digest = re.search(rb"static_s1_0_assets_all_([a-f0-9]{32})\.bundle", index.read_bytes())
    if not digest:
        raise ValueError("未找到静态数据包")
    cache = root / "Unity/ProjectMoon_LimbusCompany"
    path, = cache.glob(f"*/{digest[1].decode()}/__data")
    data = path.read_bytes()
    size, packed, raw, flags = struct.unpack_from(">QIII", data, 24)
    if not data.startswith(b"UnityFS\0\0\0\0\x08") or flags != 0x243 or size != len(data) or raw > 2**22:
        raise ValueError("未知 UnityFS 格式")
    meta = decompress(data[48:48 + packed], raw)
    count = struct.unpack_from(">I", meta, 16)[0]
    offset = (48 + packed + 15) // 16 * 16
    result = bytearray()
    for i in range(count):
        raw, packed, flags = struct.unpack_from(">IIH", meta, 20 + 10 * i)
        codec = flags & 63
        if codec not in (0, 2, 3) or len(result) + raw > 256 << 20:
            raise ValueError("不支持的静态数据块")
        block = data[offset:offset + packed]
        result.extend(decompress(block, raw) if codec else block)
        offset += packed
    return result


def generate(game):
    """保留全部有品级的记录，以当前镜牢引用消歧，不按掉落池删除档案。"""
    data = static_data()

    def read(name):
        key = name.encode()
        start = data.index(struct.pack("<I", len(key)) + key)
        pos = (start + len(key) + 7) // 4 * 4
        size = struct.unpack_from("<I", data, pos)[0]
        return json.loads(data[pos + 4:pos + 4 + size].decode("utf-8-sig"))

    files = {r["dataClass"]: r["fileList"] for r in read("static-data-info")["dataList"]}
    common = read(files["mirror-dungeon-common-data"][0])
    pool = read(files["mirrordungeon-egogift-droppool"][0])["list"][0]
    if pool["dungeonId"] != common["currentDungeonId"]:
        raise ValueError("镜牢版本不一致")
    active = set(pool["egoGifts"]) | set(common["pieceEgoGiftIds"])
    recipes = common["egoGiftCombineFixedTable"]
    for recipe in recipes["combineFixed"]:
        active.update(recipe["requiredEgoGiftIds"])
        active.add(recipe["resultEgoGiftId"])
    keywords = dict(Combustion="burn", Laceration="bleed", Vibration="tremor", Burst="rupture",
                    Sinking="sink", Breath="poise", Charge="charge", Hit="blunt", Slash="slash",
                    Penetrate="pierce")
    names = {}
    for lang, folder, prefix in [("en", "Assets/Resources_moved/Localize/en", "EN_"),
                                 ("zh_CN", "Lang/LLC_zh-CN", "")]:
        for path in sorted((game / "LimbusCompany_Data" / folder).glob(prefix + "EGOgift_*.json")):
            for row in json.loads(path.read_text("utf-8-sig")).get("dataList", []):
                if row.get("name"):
                    names.setdefault(row["id"], {})[lang] = row["name"]
    gifts = {}
    for file in files["ego-gift-mirrordungeon"]:
        for row in read(file)["list"]:
            tiers = [v[5:] for v in row.get("tag", []) if v.startswith("TIER_")]
            if not tiers:
                continue
            uid = row["id"]
            entry = dict(names=names.get(uid, {}), current=uid in active,
                         archetype=keywords.get(row.get("keyword"), "keywordless"),
                         tier="EX" if "EX" in tiers else tiers[0], price=row["price"],
                         attribute=row["attributeType"], tags=row["tag"],
                         upgrades=[r["localizeID"] for r in row.get("upgradeDataList", []) if r["upgradeLevel"]])
            if gifts.setdefault(uid, entry) != entry:
                raise ValueError(f"重复定义 {uid}")
    if not active or active - gifts.keys() or any(not gifts[i]["names"].get("en") for i in active):
        raise ValueError("镜牢配置或英文数据不完整")
    return dict(dungeon=pool["dungeonId"], gifts=gifts, pool=pool, recipes=recipes,
                costs=common["egoGiftUpgradeCostTable"], starting=common["startEgoGiftPools"])


if __name__ == "__main__":
    payload = generate(Path(sys.argv[1]))
    Path(sys.argv[2]).write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), "utf8")

