# -*- coding: utf-8 -*-
"""画面卡生成：每段一张 1920x1080 PNG（news 深蓝底 + 红色台标条 + 徽标）。

卡片类型：
    hook     片头：栏目名 + 日期 + 期数
    headline 大字标题卡：徽标 + 标题 + 副题 + 要点。
             线索包里已有同单位的一侧来源、一侧自称时，改画左右数字对照
    quote    待核实条目卡：灰徽标 + 「单方说法 待核实」
    map      棋盘示意卡：地区节点关系图（config 固定布局，非地理图）
    china    对华关联卡：金色点缀
    mainline 主线追踪卡
    outro    收尾卡：栏目声明 + 红线字幕

「示意图，非地理图」小字常驻棋盘卡右下角——军事地理内容的自保习惯。
"""
import datetime as _dt
import json
import math
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from src import scriptgen, store, visuals
from src.config import load_config
from src.jsonio import load_json, save_json

ROOT = Path(__file__).resolve().parent.parent
GEO_PATH = ROOT / "assets" / "geo" / "balkans_base.json"

W, H = 1920, 1080
BG = (13, 27, 42)          # 深蓝夜色
BG2 = (19, 38, 58)         # 面板蓝
ACCENT = (217, 4, 41)      # 台标红
INK = (240, 244, 248)      # 主文字
DIM = (148, 163, 184)      # 次文字
GOLD = (233, 196, 106)     # 对华关联点缀金
GRAY = (100, 116, 139)

SEA = (10, 20, 33)         # 海
LAND = (36, 52, 71)        # 陆地
BORDER = (74, 96, 118)     # 国界
LAND_DIM = (27, 41, 56)    # 非焦点陆地（更暗）

# 地图视口（固定取景，观众每期看到同样的版面）——比例对齐左侧画布 870x660
VIEW = (13.0, 39.0, 30.0, 48.2)
MAP_BOX = (170, 290, 1040, 950)

# 核心六国（要标中文名、可被红色高亮）——与 config show.region_nodes 同区
CORE_ISO = {"SRB": "塞尔维亚", "KOS": "科索沃", "BIH": "波黑",
            "MNE": "黑山", "MKD": "北马其顿", "ALB": "阿尔巴尼亚"}

# 标题/文案里的地名 → 国家（含首都与惯用简称）
ALIAS = {"塞尔维亚": "SRB", "科索沃": "KOS", "波黑": "BIH", "波斯尼亚": "BIH",
         "黑山": "MNE", "北马其顿": "MKD", "马其顿": "MKD", "阿尔巴尼亚": "ALB",
         "贝尔格莱德": "SRB", "普里什蒂纳": "KOS", "萨拉热窝": "BIH",
         "波德戈里察": "MNE", "地拉那": "ALB", "斯科普里": "MKD",
         "匈塞": "SRB"}

# 外围行为者：右栏固定标签位（x, y）+ 触发关键词——仅当该段 narration 提及
# 才画 chip 和连线，否则不画（避免把没出场的博弈方画进画面造成误导）
EXTERNAL = [("西方/欧盟", (1120, 380)), ("俄罗斯", (1120, 530)),
            ("土耳其", (1120, 680))]
EXTERNAL_TRIGGERS = {"西方/欧盟": ("欧盟", "西方", "北约"),
                     # 精确称谓：单字「俄」会误触发「俄语资料」等无关词
                     "俄罗斯": ("俄罗斯", "俄方", "俄军", "俄联邦",
                               "克里姆林宫", "莫斯科"),
                     "土耳其": ("土耳其",)}


def external_actors(narration: str) -> list[str]:
    """纯函数：本段口播提及的外围行为者标签（按 EXTERNAL 固定顺序）。"""
    return [label for label, _ in EXTERNAL
            if any(k in narration for k in EXTERNAL_TRIGGERS[label])]

BADGE_COLORS = {"官方": (31, 122, 90), "主流媒体": (42, 90, 168),
                "区域专家": (180, 105, 32), "单方声称待核实": GRAY}

_FONTS: dict[int, ImageFont.FreeTypeFont] = {}


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    key = size * 2 + int(bool(bold))
    if key not in _FONTS:
        from src.fonts import draw_path
        chosen = draw_path(bold)
        if chosen:
            _FONTS[key] = ImageFont.truetype(chosen, size)
        else:
            _FONTS[key] = ImageFont.load_default()
    return _FONTS[key]


def _fit(draw: ImageDraw.ImageDraw, text: str, size: int, max_w: int,
         bold: bool = False) -> ImageFont.FreeTypeFont:
    """按宽度收缩字号。"""
    while size > 20:
        f = _font(size, bold)
        if draw.textlength(text, font=f) <= max_w:
            return f
        size -= 4
    return _font(size, bold)


def _wrap(text: str, f: ImageFont.FreeTypeFont, draw, max_w: int,
          max_lines: int = 3) -> list[str]:
    lines, cur = [], ""
    for ch in text:
        if draw.textlength(cur + ch, font=f) > max_w or len(cur) >= 42:
            lines.append(cur)
            cur = ch
            if len(lines) == max_lines:
                break
        else:
            cur += ch
    if len(lines) < max_lines and cur:
        lines.append(cur)
    return lines


def _wrap_all(text: str, f, draw, max_w: int) -> list[str]:
    """按实测字宽折行，不丢掉任何一个字。"""
    lines, cur = [], ""
    for ch in text:
        if cur and (draw.textlength(cur + ch, font=f) > max_w or len(cur) >= 42):
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def _draw_block(d, texts: list[str], x: int, y: int, max_w: int, max_h: int,
                start: int, color, bold: bool = True, min_size: int = 22) -> int:
    """缩小字号直到每行都在框内，且原文一个字都不丢。"""
    lines_in = [t for t in texts if t]
    size = start
    while size >= min_size:
        font = _font(size, bold)
        wrapped: list[str] = []
        ok = True
        for text in lines_in:
            parts = _wrap_all(text, font, d, max_w)
            if "".join(parts) != text:
                ok = False
                break
            if any(d.textlength(p, font=font) > max_w + 1 for p in parts):
                ok = False
                break
            wrapped.extend(parts)
        line_h = max(int(size * 1.35), size + 8)
        if ok and wrapped and len(wrapped) * line_h <= max_h:
            yy = y
            for ln in wrapped:
                d.text((x, yy), ln, font=font, fill=color)
                yy += line_h
            return yy
        size -= 2
    font = _font(min_size, bold)
    yy = y
    for text in lines_in:
        for ln in _wrap_all(text, font, d, max_w):
            d.text((x, yy), ln, font=font, fill=color)
            yy += max(int(min_size * 1.35), min_size + 8)
    return yy


def _chrome(img: Image.Image, d: ImageDraw.ImageDraw, badge: str = "",
            label: str = "") -> None:
    """公共装饰：顶部台标条 + 徽标 + 右下角栏目名。"""
    d.rectangle([0, 0, W, 12], fill=ACCENT)
    name = label or load_config()["show"]["name"]
    d.text((60, 48), name, font=_font(44, True), fill=DIM)
    if badge:
        m = re.match(r"【(.+?)】", badge)
        tier = m.group(1) if m else badge
        color = BADGE_COLORS.get(tier, GRAY)
        f = _font(36, True)
        tw = d.textlength(tier, font=f)
        x, y = W - 60 - tw - 48, 40
        d.rounded_rectangle([x, y, x + tw + 48, y + 60], 12, fill=color)
        d.text((x + 24, y + 8), tier, font=f, fill=INK)


def _draw_hook(img, d, seg, meta) -> None:
    date = _dt.date.fromisoformat(meta["date"])
    d.rectangle([120, 260, 520, 276], fill=ACCENT)
    d.text((120, 296), f"{date.year}年{date.month}月{date.day}日",
           font=_font(56), fill=DIM)
    d.text((120, 380), meta.get("show_label") or load_config()["show"]["name"],
           font=_font(92, True), fill=INK)
    # 当日钩子句：第一条动态的标题放大上画（没有就跳过）
    y = 540
    hook_line = meta.get("hook_line") or ""
    if hook_line:
        fh = _font(48, True)
        for ln in _wrap(hook_line, fh, d, W - 800, max_lines=2):
            d.text((120, y), ln, font=fh, fill=GOLD)
            y += 74
    n = meta.get("n_items", 0)
    sub = f"本期 {n} 条动态 · 只讲事实和各方说法" if n else "本期动态"
    d.text((120, max(y + 40, 730)), sub, font=_font(40), fill=DIM)
    # 开场地球仪：转到当期主地点（无地点则不画，保持原版式）
    place = meta.get("hook_place")
    if place and _load_world():
        _draw_globe(d, place, R=280, cx=1400, cy=620,
                    focus_iso=place.get("iso") or "")


def _draw_headline(img, d, seg, meta) -> None:
    if NumberCard.offer(img, d, seg, meta):
        return
    card = seg.get("card", {})
    full = [ln for ln in (card.get("full") or []) if ln]
    if full:
        d.rectangle([120, 280, 196, 360], fill=ACCENT)
        _draw_block(d, full, 240, 280, W - 480, 680, 64, INK, bold=True)
        return
    headline = card.get("headline") or seg["narration"][:16]
    d.rectangle([120, 300, 220, 420], fill=ACCENT)
    f = _fit(d, headline, 96, W - 300, bold=True)
    lines = _wrap(headline, f, d, W - 300, max_lines=2)
    y = 300
    for ln in lines:
        d.text((260, y), ln, font=f, fill=INK)
        y += int(f.size * 1.25)
    if card.get("sub"):
        fs = _fit(d, card["sub"], 44, W - 320)
        y += 28
        for ln in _wrap(card["sub"], fs, d, W - 320, max_lines=2):
            d.text((260, y), ln, font=fs, fill=DIM)
            y += int(fs.size * 1.4)
    y = max(y + 40, 700)
    for i, ln in enumerate(card.get("lines", [])[:3]):
        if not ln:
            continue
        fl = _fit(d, "· " + ln, 40, W - 360)
        d.text((260, y), "· " + ln, font=fl, fill=(196, 181, 253))
        y += 64


def _draw_quote(img, d, seg, meta) -> None:
    """待核实条目：大引号 + 灰色徽标（_chrome 已按 tier 配灰）。"""
    card = seg.get("card", {})
    headline = card.get("headline") or "单方说法，尚待核实"
    d.text((120, 260), "“", font=_font(220, True), fill=(51, 65, 85))
    f = _fit(d, headline, 84, W - 420, bold=True)
    y = 480
    for ln in _wrap(headline, f, d, W - 420, max_lines=2):
        d.text((260, y), ln, font=f, fill=INK)
        y += int(f.size * 1.3)
    tag = "单方说法 · 尚待核实"
    d.text((260, y + 60), tag, font=_font(44, True), fill=GRAY)


_GEO_CACHE: list | None = None


def _load_geo() -> list:
    global _GEO_CACHE
    if _GEO_CACHE is None:
        if not GEO_PATH.exists():
            _GEO_CACHE = []
        else:
            _GEO_CACHE = json.loads(GEO_PATH.read_text(encoding="utf-8"))["features"]
    return _GEO_CACHE


def _merc_y(lat: float) -> float:
    return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def _proj(pt: tuple[float, float], box: tuple[int, int, int, int]) -> tuple[int, int]:
    """lon/lat → 像素（Mercator，固定视口 VIEW）。"""
    lon0, lat0, lon1, lat1 = VIEW
    x0, y0, x1, y1 = box
    px = (pt[0] - lon0) / (lon1 - lon0) * (x1 - x0) + x0
    y1m, y0m = _merc_y(lat1), _merc_y(lat0)
    py = (y1m - _merc_y(pt[1])) / (y1m - y0m) * (y1 - y0) + y0
    return int(px), int(py)


def _match_focus(headline: str) -> list[str]:
    """从标题里匹配核心国家 ISO 码（含首都/简称），按出现顺序。"""
    out = []
    for name, iso in ALIAS.items():
        if name in headline and iso not in out:
            out.append(iso)
    return out


# ---- 全球自动定位：地名坐标表 + 动态视口 + 地球仪 ------------------------
# 手工地名表（坐标为示意级精度，卡面标注「底图 Natural Earth」）。
# 刻意不含中国地名：涉华内容走大字卡，不给错误地域暗示。
# entry: (lon, lat, 视野半径°, 类型, 焦点国ISO)；类型 city/country/sea
GAZETTEER = {
    "乌斯季卢加": (28.4, 59.66, 3, "city", "RUS"),
    "圣彼得堡": (30.3, 59.95, 4, "city", "RUS"),
    "芬兰湾": (26.5, 59.8, 6, "sea", None),
    "波罗的海": (19.0, 57.0, 10, "sea", None),
    "立陶宛": (23.9, 55.2, 4, "country", "LTU"),
    "拉脱维亚": (24.9, 56.9, 4, "country", "LVA"),
    "爱沙尼亚": (25.5, 58.7, 4, "country", "EST"),
    "维尔纽斯": (25.28, 54.69, 3, "city", "LTU"),
    "里加": (24.1, 56.95, 3, "city", "LVA"),
    "霍尔木兹": (56.5, 26.6, 5, "sea", None),
    "阿曼湾": (58.8, 24.4, 6, "sea", None),
    "波斯湾": (51.5, 27.0, 8, "sea", None),
    "哈伊马角": (55.95, 25.75, 3, "city", "ARE"),
    "阿联酋": (54.2, 24.0, 5, "country", "ARE"),
    "阿曼": (57.0, 21.5, 6, "country", "OMN"),
    "伊朗": (53.7, 32.4, 9, "country", "IRN"),
    "德黑兰": (51.4, 35.7, 3, "city", "IRN"),
    "以色列": (34.9, 31.4, 4, "country", "ISR"),
    "特拉维夫": (34.78, 32.08, 2.5, "city", "ISR"),
    "红海": (38.0, 20.5, 10, "sea", None),
    "苏伊士": (32.55, 30.0, 3, "city", "EGY"),
    "巴林": (50.5, 26.1, 4, "country", "BHR"),
    "卡塔尔": (51.2, 25.3, 4, "country", "QAT"),
    "伊斯坦布尔": (28.98, 41.0, 3, "city", "TUR"),
    "爱德华兹": (-117.9, 34.9, 3, "city", "USA"),
    "黑海": (34.0, 43.5, 8, "sea", None),
    "乌克兰": (31.5, 49.0, 9, "country", "UKR"),
    "基辅": (30.52, 50.45, 3, "city", "UKR"),
    "敖德萨": (30.73, 46.48, 3, "city", "UKR"),
    "俄罗斯": (40.0, 57.5, 14, "country", "RUS"),
    "莫斯科": (37.62, 55.75, 4, "city", "RUS"),
    "哈萨克斯坦": (67.0, 48.0, 12, "country", "KAZ"),
    "吉尔吉斯斯坦": (74.5, 41.5, 5, "country", "KGZ"),
    "塔吉克斯坦": (71.0, 38.8, 5, "country", "TJK"),
    "亚美尼亚": (45.0, 40.2, 4, "country", "ARM"),
    "土耳其": (35.0, 39.0, 7, "country", "TUR"),
    "安卡拉": (32.85, 39.93, 3, "city", "TUR"),
    "阿根廷": (-64.5, -36.5, 12, "country", "ARG"),
    "布宜诺斯艾利斯": (-58.4, -34.6, 3, "city", "ARG"),
    "英国": (-1.6, 52.8, 7, "country", "GBR"),
    "伦敦": (-0.12, 51.5, 3, "city", "GBR"),
    "米尔德霍尔": (0.49, 52.36, 2.5, "city", "GBR"),
    "Mildenhall": (0.49, 52.36, 2.5, "city", "GBR"),
    "德国": (10.3, 51.2, 7, "country", "DEU"),
    "法国": (2.5, 46.6, 7, "country", "FRA"),
    "北大西洋": (-28.0, 47.0, 15, "sea", None),
    "大西洋网": (-12.0, 54.0, 9, "sea", "GBR"),
    "大西洋": (-32.0, 38.0, 20, "sea", None),
}
_KIND_RANK = {"city": 0, "country": 1, "sea": 2}      # 同长度时 city 优先于 sea

WORLD_GEO_PATH = ROOT / "assets" / "geo" / "world_50m.json"
_WORLD_CACHE: list | None = None


def _load_world() -> list:
    global _WORLD_CACHE
    if _WORLD_CACHE is None:
        _WORLD_CACHE = (json.loads(WORLD_GEO_PATH.read_text(encoding="utf-8"))["features"]
                        if WORLD_GEO_PATH.exists() else [])
    return _WORLD_CACHE


def resolve_place_all(headline: str = "", narration: str = "") -> list[dict]:
    """全部命中候选：标题命中优先，其次长名、city>country>sea。"""
    out: dict[str, dict] = {}
    for via, text in (("标题", headline or ""), ("口播", narration or "")):
        if not text:
            continue
        for name, val in GAZETTEER.items():
            if name in text:
                cand = {"name": name, "lon": val[0], "lat": val[1],
                        "radius": val[2], "kind": val[3], "iso": val[4], "via": via}
                cur = out.get(name)
                if cur is None or (cur["via"] == "口播" and via == "标题"):
                    out[name] = cand
    return sorted(out.values(),
                  key=lambda c: (0 if c["via"] == "标题" else 1,
                                 _KIND_RANK.get(c["kind"], 3), -len(c["name"])))


def resolve_place(headline: str = "", narration: str = "") -> dict | None:
    """最优定位 + 置信度：alternatives=相距>15°的其他命中（异地）；
    near_hits=其余同域命中（一事多国/多地信号，供 PENDING 判定）。"""
    cands = resolve_place_all(headline, narration)
    if not cands:
        return None
    best = cands[0]
    alts = [c["name"] for c in cands[1:]
            if abs(c["lon"] - best["lon"]) > 15 or abs(c["lat"] - best["lat"]) > 15]
    near = [c["name"] for c in cands[1:] if c["name"] not in alts]
    return {**best, "alternatives": alts, "near_hits": near}


def _merc_bbox_viewport(lon: float, lat: float, radius: float,
                        box: tuple) -> tuple:
    """以 (lon,lat) 为中心、纬向半径 radius° 的 Mercator 视口 bbox。"""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    m_c = _merc_y(max(-75.0, min(75.0, lat)))
    half_m = math.radians(radius)
    lat1 = min(80.0, 2 * math.degrees(math.atan(math.exp(min(10.0, m_c + half_m)))) - 90)
    lat0 = max(-80.0, 2 * math.degrees(math.atan(math.exp(max(-10.0, m_c - half_m)))) - 90)
    dlon = min(math.degrees((2 * half_m) * (w / h) / 2), 179.0)
    return lon - dlon, lat0, lon + dlon, lat1


def _proj_view(pt: tuple, view: tuple, box: tuple) -> tuple[int, int]:
    lon0, lat0, lon1, lat1 = view
    m = _merc_y(max(-85.0, min(85.0, pt[1])))
    m0, m1 = _merc_y(lat0), _merc_y(lat1)
    x0, y0, x1, y1 = box
    return (int((pt[0] - lon0) / (lon1 - lon0) * (x1 - x0) + x0),
            int((m1 - m) / (m1 - m0) * (y1 - y0) + y0))


def _globe_project(pt: tuple, lon0: float, lat0: float,
                   R: float, cx: float, cy: float) -> tuple[float, float, float]:
    """正交投影（地球仪）。返回 (screen_x, screen_y, cosc)；cosc<0 为背面。"""
    lam = math.radians(pt[0] - lon0)
    phi = math.radians(pt[1])
    phi0 = math.radians(lat0)
    cosc = math.sin(phi0) * math.sin(phi) + math.cos(phi0) * math.cos(phi) * math.cos(lam)
    x = R * math.cos(phi) * math.sin(lam)
    y = R * (math.cos(phi0) * math.sin(phi) - math.sin(phi0) * math.cos(phi) * math.cos(lam))
    return cx + x, cy - y, cosc


def _limb_point(a: tuple, b: tuple, lon0, lat0, R, cx, cy) -> tuple[float, float]:
    """经纬度两点间二分求地平线交点（a 可见，b 不可见）。"""
    for _ in range(10):
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        _, _, c = _globe_project(mid, lon0, lat0, R, cx, cy)
        if c >= 0:
            a = mid
        else:
            b = mid
    x, y, _ = _globe_project(a, lon0, lat0, R, cx, cy)
    return x, y


def _globe_ring(ring: list, lon0, lat0, R, cx, cy) -> list[tuple[float, float]]:
    """环投影到地球仪：背面点裁掉，跨地平线的边插到地平线上。"""
    pts: list[tuple[float, float]] = []
    prev = None                                     # (lon, lat, vis)
    for pt in ring:
        _, _, c = _globe_project(pt, lon0, lat0, R, cx, cy)
        vis = c >= 0
        if prev is not None and vis != prev[2]:
            a, b = (prev[:2], pt) if prev[2] else (pt, prev[:2])
            pts.append(_limb_point(a, b, lon0, lat0, R, cx, cy))
        if vis:
            x, y, _ = _globe_project(pt, lon0, lat0, R, cx, cy)
            pts.append((x, y))
        prev = (pt[0], pt[1], vis)
    return pts


def _draw_globe(d: ImageDraw.ImageDraw, place: dict, R: float,
                cx: float, cy: float, focus_iso: str = "") -> None:
    """正交投影地球仪：海洋圆盘 + 经纬网 + 陆地 + 焦点标记。"""
    lon0, lat0 = place["lon"], place["lat"]
    d.ellipse([cx - R, cy - R, cx + R, cy + R], fill=SEA, outline=BORDER, width=3)
    # 经纬网（每 30°）
    for mer in range(-180, 180, 30):
        pts = _globe_ring([(mer, lat) for lat in range(-80, 81, 8)],
                          lon0, lat0, R - 2, cx, cy)
        if len(pts) >= 2:
            d.line(pts, fill=(28, 46, 66), width=1)
    for par in range(-60, 81, 30):
        pts = _globe_ring([(lon, par) for lon in range(-180, 181, 8)],
                          lon0, lat0, R - 2, cx, cy)
        if len(pts) >= 2:
            d.line(pts, fill=(28, 46, 66), width=1)
    for feat in _load_world():
        iso = feat["properties"].get("ADM0_A3", "")
        is_focus = iso == focus_iso
        fill = ACCENT if is_focus else (LAND if iso in CORE_ISO else LAND_DIM)
        for poly in feat["geometry"]["coordinates"]:
            for ring in poly:
                pts = _globe_ring(ring, lon0, lat0, R - 2, cx, cy)
                if len(pts) >= 3:
                    d.polygon(pts, fill=fill, outline=BORDER)
    # 焦点标记
    x, y, c = _globe_project((place["lon"], place["lat"]), lon0, lat0, R - 2, cx, cy)
    if c > 0.05:
        d.ellipse([x - 9, y - 9, x + 9, y + 9], fill=ACCENT, outline=(255, 255, 255), width=2)
        fl = _font(30, True)
        d.text((x + 16, y - 40), place["name"], font=fl, fill=INK)


def _centroid(feat) -> tuple[float, float] | None:
    """最大环的点平均（标签定位用，巴尔干六国紧凑形状够用）。"""
    best, best_n = None, 0
    for p in feat["geometry"]["coordinates"]:
        if len(p[0]) > best_n:
            best, best_n = p[0], len(p[0])
    if not best:
        return None
    return (sum(x for x, _ in best) / best_n, sum(y for _, y in best) / best_n)


def map_applicable(headline: str) -> bool:
    """纯函数：本条新闻是否适用巴尔干底图——至少命中一个核心国（含首都别名）。
    波罗的海/中亚/中东等条目命中不了，退回大字卡，不给错误地域暗示。"""
    return bool(_match_focus(headline))


def _confirmed_place(pid: str, seg_id: str) -> tuple[dict | None, dict | None]:
    """人工确认优先于自动定位：CONFIRMED 时用 chosen 解析完整定位
    （坐标/类型/ISO 全套）。chosen 无法解析 → (None, record)——
    调用方必须退非地图卡，不允许静默回退到自动定位。"""
    rec = (load_json(store.project_dir(pid) / "map_confirm.json") or {}).get(seg_id)
    if not rec or rec.get("status") != "CONFIRMED":
        return None, rec
    chosen = str(rec.get("chosen") or rec.get("place") or "")
    if not chosen:
        return None, rec
    return resolve_place(chosen, ""), rec


class IndoPacificMap:
    """印太范围示意。陆海来自已入库的 Natural Earth 50m，不标海域名。"""

    VIEW = (25.0, -48.0, 175.0, 48.0)   # 印度洋到西太平洋，不跨日界线

    @staticmethod
    def paint(img, box: tuple) -> None:
        """把国界画进 box。先画在画布上再贴回，越界的陆地不会盖住标题。"""
        x0, y0, x1, y1 = box
        mw, mh = x1 - x0, y1 - y0
        canvas = Image.new("RGB", (mw, mh), SEA)
        draw = ImageDraw.Draw(canvas)
        view = IndoPacificMap.VIEW
        inner = (0, 0, mw, mh)
        for feat in _load_world():
            for poly in feat["geometry"]["coordinates"]:
                for ring in poly:
                    lons = [pt[0] for pt in ring]
                    lats = [pt[1] for pt in ring]
                    if max(lons) - min(lons) > 180:
                        continue
                    if (max(lons) < view[0] or min(lons) > view[2]
                            or max(lats) < view[1] or min(lats) > view[3]):
                        continue
                    pts = [_proj_view(pt, view, inner) for pt in ring]
                    draw.polygon(pts, fill=LAND, outline=BORDER)
        img.paste(canvas, (x0, y0))

    @staticmethod
    def draw(img, d, seg, meta) -> None:
        """地图卡：底图加合作名称；后一拍才加演习安排，用语沿用字幕。"""
        card = seg.get("card", {})
        phase = card.get("phase") or "name"
        title = card.get("headline") or "印太海上监视合作"
        d.text((140, 200), title, font=_fit(d, title, 56, 1500, bold=True), fill=INK)
        text_w = 560 if phase == "exercise" else 0
        box = (100, 300, W - 100 - text_w, H - 80)
        IndoPacificMap.paint(img, box)
        d.rectangle(list(box), outline=BORDER, width=2)
        credit = "Made with Natural Earth"
        d.text((box[0] + 16, box[3] - 40), credit, font=_font(26), fill=DIM)
        if phase != "exercise":
            return
        lines = [ln for ln in (card.get("lines") or []) if ln]
        if card.get("source"):
            lines = lines + [card["source"]]
        _draw_block(d, lines, box[2] + 28, 320, text_w - 48, 620, 36, INK,
                    bold=True, min_size=22)


def _draw_map(img, d, seg, meta) -> None:
    """真实底图卡：Natural Earth 50m 国界，焦点国家红色高亮，外围行为者
    右栏标签+细线指向焦点。数据缺失时退回棋盘格示意卡（老版）。"""
    if seg.get("card", {}).get("extent") == "印太":
        IndoPacificMap.draw(img, d, seg, meta)
        return
    feats = _load_geo()
    card = seg.get("card", {})
    headline = card.get("headline") or "巴尔干动向"

    if not map_applicable(headline):
        # 人工确认优先：CONFIRMED 用 chosen 绘制；chosen 解析不了 → 明确退大字卡
        place, rec = _confirmed_place(meta["pid"], seg["id"])
        if place is None and rec and rec.get("status") == "CONFIRMED":
            _draw_headline(img, d, seg, meta)
            return
        if place is None:
            place = resolve_place(headline, seg.get("narration", ""))
        if place and _load_world():
            _draw_map_dynamic(img, d, seg, meta, place)
            return
        # 真的没有可定位地名：退回大字卡
        _draw_headline(img, d, seg, meta)
        return

    # 标题条（地图上方，独立区域不与图打架）
    fh = _fit(d, headline, 52, W - 420, bold=True)
    d.text((200, 215), headline, font=fh, fill=INK)

    if not feats:
        _draw_map_chessboard(img, d, seg, meta)
        return

    focus = _match_focus(headline)
    x0, y0, x1, y1 = MAP_BOX
    mw, mh = x1 - x0, y1 - y0

    # 地图画布独立绘制（PIL 自动裁掉越界多边形），再整体贴回卡面
    canvas = Image.new("RGB", (mw, mh), SEA)
    cd = ImageDraw.Draw(canvas)
    for feat in feats:
        iso = feat["properties"].get("ADM0_A3", "")
        is_focus = iso in focus
        fill = ACCENT if is_focus else (LAND if iso in CORE_ISO else LAND_DIM)
        for poly in feat["geometry"]["coordinates"]:
            for ring in poly:
                pts = [_proj(pt, (0, 0, mw, mh)) for pt in ring]
                cd.polygon(pts, fill=fill,
                           outline=(255, 122, 140) if is_focus else BORDER)
    for feat in feats:                       # 标签画在地图画布上（跟随裁剪）
        iso = feat["properties"].get("ADM0_A3", "")
        if iso not in CORE_ISO:
            continue
        c = _centroid(feat)
        if not c or not (VIEW[0] <= c[0] <= VIEW[2] and VIEW[1] <= c[1] <= VIEW[3]):
            continue
        name = CORE_ISO[iso]
        px, py = _proj(c, (0, 0, mw, mh))
        fl = _font(36, True) if iso in focus else _font(30)
        tw = cd.textlength(name, font=fl)
        cd.text((px - tw / 2, py - fl.size * 0.7), name, font=fl,
                fill=INK if iso in focus else (176, 190, 205))
    img.paste(canvas, (x0, y0))
    d.rectangle([x0, y0, x1, y1], outline=BORDER, width=2)

    # 外围行为者：右栏标签 + 细线指向首个焦点国——只画本段口播提及的
    target = None
    for feat in feats:
        if feat["properties"].get("ADM0_A3") == focus[0]:
            c = _centroid(feat)
            target = _proj(c, MAP_BOX) if c else None
    fc = _font(34, True)
    mentioned = external_actors(seg.get("narration", ""))
    for label, (lx, ly) in EXTERNAL:
        if label not in mentioned:
            continue                        # 口播未提及：不画 chip、不画连线
        tw = d.textlength(label, font=fc)
        d.rounded_rectangle([lx - 14, ly - 10, lx + tw + 14, ly + 50], 10,
                            fill=BG2, outline=BORDER, width=2)
        d.text((lx, ly + 2), label, font=fc, fill=DIM)
        if target:                            # 从标签左侧进入地图
            d.line([lx - 14, ly + 20, target[0], target[1]],
                   fill=(88, 110, 134), width=2)

    d.text((1075, 905), "底图 Natural Earth（公有领域）", font=_font(26), fill=GRAY)


def _draw_map_chessboard(img, d, seg, meta) -> None:
    """降级版棋盘示意卡（底图数据缺失时才用）。外围行为者与主路同规则：
    仅当该段 narration 提及才画节点/连线。"""
    cfg = load_config()
    mentioned = set(external_actors(seg.get("narration", "")))
    nodes = {n["label"]: (int(n["x"] * (W - 480)) + 240, int(n["y"] * (H - 420)) + 300)
             for n in cfg["show"].get("region_nodes", [])
             if n["label"] not in EXTERNAL_TRIGGERS or n["label"] in mentioned}
    for a, b in cfg["show"].get("region_edges", []):
        if a in nodes and b in nodes:
            d.line([nodes[a], nodes[b]], fill=(51, 65, 85), width=3)
    focus = seg.get("card", {}).get("headline", "")
    for label, (x, y) in nodes.items():
        fw = _font(38, True)
        tw = d.textlength(label, font=fw)
        pad = 20
        is_focus = focus and (focus[:4] in label or label in focus)
        color = ACCENT if is_focus else BG2
        outline = ACCENT if is_focus else (51, 65, 85)
        d.rounded_rectangle([x - tw / 2 - pad, y - 30, x + tw / 2 + pad, y + 30],
                            14, fill=color, outline=outline, width=2)
        d.text((x - tw / 2, y - 22), label, font=fw,
               fill=INK if is_focus else DIM)
    d.text((W - 560, H - 90), "示意图，非地理图", font=_font(30), fill=GRAY)


def _draw_china(img, d, seg, meta) -> None:
    card = seg.get("card", {})
    headline = card.get("headline") or "对华关联"
    d.rectangle([120, 300, 220, 420], fill=GOLD)
    f = _fit(d, headline, 88, W - 300, bold=True)
    y = 300
    for ln in _wrap(headline, f, d, W - 300, max_lines=2):
        d.text((260, y), ln, font=f, fill=INK)
        y += int(f.size * 1.3)
    if card.get("sub"):
        fs = _fit(d, card["sub"], 44, W - 320)
        y += 30
        for ln in _wrap(card["sub"], fs, d, W - 320, max_lines=2):
            d.text((260, y), ln, font=fs, fill=DIM)
            y += int(fs.size * 1.4)
    d.text((260, max(y + 40, 780)), "相关表述以官方口径为准",
           font=_font(38), fill=GOLD)


def _draw_mainline(img, d, seg, meta) -> None:
    card = seg.get("card", {})
    d.text((120, 260), "主线追踪", font=_font(72, True), fill=INK)
    d.rectangle([120, 380, 360, 394], fill=ACCENT)
    y = 440
    for ln in card.get("lines", [])[:4]:
        if not ln:
            continue
        fl = _fit(d, ln, 42, W - 360)
        d.text((160, y), "▸ " + ln, font=fl, fill=DIM)
        y += 80


def _draw_outro(img, d, seg, meta) -> None:
    name = meta.get("show_label") or load_config()["show"]["name"]
    d.text((W // 2 - len(name) * 55, 380), name, font=_font(110, True), fill=INK)
    lines = ["下期见"]
    y = 580
    for ln in lines:
        f = _font(48)
        tw = d.textlength(ln, font=f)
        d.text(((W - tw) / 2, y), ln, font=f, fill=DIM)
        y += 92


def _label_rect(px: float, py: float, text_w: float, mw: float, mh: float,
                pad: float = 12) -> tuple[float, float, float, float]:
    """纯函数：标记名牌位置。默认在标记点右侧；贴右缘翻到左侧；
    上下夹紧画布内。返回 (lx, ly, lw, lh)。"""
    lw, lh = text_w + 24, 48
    lx = px + pad
    if lx + lw > mw - 8:
        lx = px - pad - lw                      # 翻到标记点左侧
    lx = max(8.0, min(lx, mw - lw - 8))
    ly = max(6.0, min(py - lh / 2, mh - lh - 6))
    return lx, ly, lw, lh


def _draw_map_dynamic(img, d, seg, meta, place: dict) -> None:
    """自动定位地图卡：视口对准口播提到的地方——城市/海峡给近景+标记点，
    国家红色高亮，海/区域给中景。数据缺失时由调用方退大字卡。"""
    card = seg.get("card", {})
    headline = card.get("headline") or place["name"]
    fh = _fit(d, headline, 52, W - 420, bold=True)
    d.text((200, 185), headline, font=fh, fill=INK)
    if card.get("sub"):
        fs = _fit(d, card["sub"], 36, W - 420)
        d.text((200, 244), card["sub"], font=fs, fill=DIM)

    feats = _load_world()
    x0, y0, x1, y1 = MAP_BOX
    mw, mh = x1 - x0, y1 - y0
    view = _merc_bbox_viewport(place["lon"], place["lat"], place["radius"],
                               (0, 0, mw, mh))
    canvas = Image.new("RGB", (mw, mh), SEA)
    cd = ImageDraw.Draw(canvas)
    # 仅国家级焦点才整国涂红；城市级只做标记点（否则大国铺满全屏全是红）
    focus_iso = place.get("iso") if place.get("kind") == "country" else ""
    for feat in feats:
        iso = feat["properties"].get("ADM0_A3", "")
        is_focus = iso == focus_iso
        fill = ACCENT if is_focus else LAND       # 动态视口统一陆色，海陆对比清晰
        for poly in feat["geometry"]["coordinates"]:
            for ring in poly:
                # 视口预筛：环 bbox 与视口不相交就跳过（大幅省时）
                lons = [pt[0] for pt in ring]
                lats = [pt[1] for pt in ring]
                if (max(lons) < view[0] - 2 or min(lons) > view[2] + 2
                        or max(lats) < view[1] - 2 or min(lats) > view[3] + 2):
                    continue
                pts = [_proj_view(pt, view, (0, 0, mw, mh)) for pt in ring]
                cd.polygon(pts, fill=fill, outline=(255, 122, 140) if is_focus else BORDER)
    # 定位依据 + 置信度提示（先算，标记牌要避开这个区域）；宽度超框自动缩字号
    tag = f"定位：{place['name']}（{place.get('via', '标题')}）"
    if place.get("alternatives"):
        tag += " · 另命中 " + "、".join(place["alternatives"][:2]) + "，人工确认"
    ftag = _fit(d, tag, 26, (x1 - x0) - 28)
    tag_right = 14 + d.textlength(tag, font=ftag)
    # 地名标记（城市/海峡/海：红点 + 名称牌；位置由 _label_rect 防越界）
    px, py = _proj_view((place["lon"], place["lat"]), view, (0, 0, mw, mh))
    fl = _font(34, True)
    tw = cd.textlength(place["name"], font=fl)
    cd.ellipse([px - 8, py - 8, px + 8, py + 8], fill=ACCENT,
               outline=(255, 255, 255), width=2)
    lx, ly, lw, lh = _label_rect(px, py, tw, mw, mh)
    # 避开左上角定位依据标签区
    if ly < 60 and lx < tag_right + 12:
        ly = min(mh - lh - 6, 60)
    cd.rounded_rectangle([lx, ly, lx + lw, ly + lh], 8,
                         fill=BG2, outline=BORDER, width=2)
    cd.text((lx + 12, ly + 11), place["name"], font=fl, fill=INK)
    img.paste(canvas, (x0, y0))
    d.rectangle([x0, y0, x1, y1], outline=BORDER, width=2)

    # 右栏：本条要点（来自卡面 lines）
    fy = 330
    for ln in (card.get("lines") or [])[:4]:
        if not ln:
            continue
        fline = _fit(d, "· " + ln, 40, 640)
        d.text((1120, fy), "· " + ln, font=fline, fill=(196, 181, 253))
        fy += 66
    d.text((1075, 905), "底图 Natural Earth（公有领域）", font=_font(26), fill=GRAY)
    d.text((x0 + 14, y0 + 12), tag, font=ftag, fill=DIM)   # 定位依据（宽度已适配）
    return ((x0 + px) / W, (y0 + py) / H)     # 焦点比例：渲染时 zoompan 推向此点


class NumberCard:
    """左右数字对照，只替换本来会画成大字卡的那一镜。

    左、右各一个已经写在线索包里的数；来源和「自称」画在卡片底部。
    两边不是同一单位、缺来源或缺「自称」，或者这一镜口播没有念到那句原话，
    就不画。地图、静帧、引语卡不经过这里。
    """

    _ACTOR = r"[\u4e00-\u9fa5A-Za-z·]"
    _UNIT = "公里|分钟|小时|艘|架|枚|席|人|名|吨|％|%"
    _FIG = re.compile(rf"(约\s*)?(\d+(?:\.\d+)?)(\s*)({_UNIT})")
    _SELF = re.compile(rf"({_ACTOR}{{2,16}})自称")
    _SAID = re.compile(rf"({_ACTOR}{{2,16}})(?:称|表示|宣布|指出|声称)")
    _MIN_FACT = 8
    NUM_Y = 380
    COLS = ((160, 920), (1000, 1760))
    FOOT_Y = (860, 912)

    @staticmethod
    def layout(spec: dict) -> dict:
        """纯函数：左数、右数同一行；来源和自称在更靠下的两行。"""
        left, right = NumberCard.COLS
        return {
            "left": {"x0": left[0], "x1": left[1], "y": NumberCard.NUM_Y,
                     "text": spec["left"]["value"], "unit": spec["left"]["unit"]},
            "right": {"x0": right[0], "x1": right[1], "y": NumberCard.NUM_Y,
                      "text": spec["right"]["value"], "unit": spec["right"]["unit"]},
            "source": {"x": 180, "y": NumberCard.FOOT_Y[0],
                       "text": "来源：" + spec["source"]},
            "self_claim": {"x": 180, "y": NumberCard.FOOT_Y[1],
                           "text": "自称：" + spec["self_actor"]},
        }

    @staticmethod
    def pair(facts: list[dict]) -> dict | None:
        """从线索包原文抽出唯一一对可对照的数。多对、对不上、或要新造，都返回 None。"""
        rows = [f for f in facts or []
                if isinstance(f, dict) and str(f.get("text") or "").strip()]
        if not rows:
            return None
        found = []
        base = 0
        for row in rows:
            text = str(row.get("text") or "")
            found.extend(NumberCard._figures(row, base))
            base += len(text) + 1
        kept: dict[tuple, dict] = {}
        for fig in found:
            key = (fig["digits"], fig["unit"], fig["actor"], fig["kind"])
            old = kept.get(key)
            if old is None or fig["pos"] < old["pos"]:
                kept[key] = fig
        groups: dict[str, list[dict]] = {}
        for fig in kept.values():
            groups.setdefault(fig["unit"], []).append(fig)
        pairs = []
        for group in groups.values():
            if len(group) != 2:
                continue
            a, b = group
            if NumberCard._same(a["digits"], b["digits"]):
                continue
            if {a["kind"], b["kind"]} != {"自称", "来源"}:
                continue
            if not a["actor"] or a["actor"] == b["actor"]:
                continue
            pairs.append((a, b))
        if len(pairs) != 1:
            return None
        a, b = pairs[0]
        left, right = sorted((a, b), key=lambda fig: fig["pos"])
        self_fig = a if a["kind"] == "自称" else b
        src_fig = b if self_fig is a else a
        blob = "\n".join(str(row.get("text") or "") for row in rows)
        names = {str(row.get("source") or "").strip() for row in rows}
        names.discard("")

        def allowed(token: str) -> bool:
            return bool(token) and (token in blob or token in names)

        for token in (left["value"], right["value"], left["unit"], right["unit"],
                      src_fig["actor"], self_fig["actor"]):
            if not allowed(token):
                return None
        if "自称" not in blob:
            return None
        for value in (left["value"], right["value"]):
            if any(n not in blob for n in re.findall(r"\d+(?:\.\d+)?", value)):
                return None
        return {
            "left": {"value": left["value"], "unit": left["unit"]},
            "right": {"value": right["value"], "unit": right["unit"]},
            "source": src_fig["actor"],
            "self_actor": self_fig["actor"],
        }

    @staticmethod
    def for_segment(pid: str, seg: dict) -> dict | None:
        """只读这一镜口播已经覆盖到的那一条线索。读不到线索包就放弃。"""
        from src import store
        brief = load_json(store.ROOT / "projects" / str(pid) / "briefing.json")
        if not isinstance(brief, dict):
            return None
        spoken = str((seg or {}).get("narration") or "")
        for cue in (seg or {}).get("cues") or []:
            if isinstance(cue, dict):
                spoken += str(cue.get("text") or "")
        if not spoken.strip():
            return None
        excluded = set(brief.get("excluded_refs") or [])
        owners = []
        for index, item in enumerate(brief.get("items") or [], 1):
            if not isinstance(item, dict) or index in excluded:
                continue
            hit = [row for row in NumberCard._facts(item)
                   if NumberCard._spoken(spoken, row["text"])]
            if hit:
                owners.append(hit)
        if len(owners) != 1:
            return None
        return NumberCard.pair(owners[0])

    @staticmethod
    def offer(img, d, seg, meta) -> bool:
        """能对照才画。返回 False 时原大字卡照旧。"""
        pid = str((meta or {}).get("pid") or "")
        if not pid:
            return False
        spec = NumberCard.for_segment(pid, seg or {})
        if not spec:
            return False
        NumberCard.draw(img, d, spec)
        return True

    @staticmethod
    def draw(img, d, spec: dict) -> None:
        lay = NumberCard.layout(spec)
        d.line([(960, 320), (960, 820)], fill=ACCENT, width=4)
        for key in ("left", "right"):
            box = lay[key]
            width = box["x1"] - box["x0"] - 48
            font = _fit(d, box["text"], 120, width, bold=True)
            NumberCard._text_centered(d, box["text"], font, box["x0"], box["x1"],
                                      box["y"], INK)
            unit_font = _font(40, True)
            NumberCard._text_centered(d, box["unit"], unit_font, box["x0"], box["x1"],
                                      box["y"] + 150, DIM)
        for key in ("source", "self_claim"):
            box = lay[key]
            font = _fit(d, box["text"], 36, W - 360, bold=True)
            d.text((box["x"], box["y"]), box["text"], font=font, fill=INK)

    @staticmethod
    def _facts(item: dict) -> list[dict]:
        facts = []
        summary = str(item.get("summary") or "").strip()
        if summary:
            facts.append({"text": summary, "source": "", "role": "body"})
        for src in item.get("sources") or []:
            if not isinstance(src, dict):
                continue
            claim = str(src.get("claim") or "").strip()
            if claim:
                facts.append({"text": claim,
                              "source": str(src.get("name") or "").strip(),
                              "role": "claim"})
        return facts

    @staticmethod
    def _spoken(spoken: str, fact: str) -> bool:
        core = re.sub(r"[。！？；，、\s]", "", fact or "")
        if len(core) < NumberCard._MIN_FACT:
            return False
        return NumberCard._compact(fact) in NumberCard._compact(spoken)

    @staticmethod
    def _compact(text: str) -> str:
        return re.sub(r"\s+", "", text or "")

    @staticmethod
    def _clean_actor(raw: str) -> str:
        actor = re.split(r"[年月日]", raw or "")[-1].strip()
        return actor if len(actor) >= 2 else ""

    @staticmethod
    def _attributions(text: str) -> list[dict]:
        found = []
        spans = []
        for cre, kind in ((NumberCard._SELF, "自称"), (NumberCard._SAID, "来源")):
            for m in cre.finditer(text):
                span = m.span()
                if any(not (span[1] <= a or span[0] >= b) for a, b in spans):
                    continue
                actor = NumberCard._clean_actor(m.group(1))
                if not actor:
                    continue
                found.append({"kind": kind, "actor": actor, "end": m.end()})
                spans.append(span)
        return found

    @staticmethod
    def _figures(fact: dict, base: int) -> list[dict]:
        text = str(fact.get("text") or "")
        attrs = NumberCard._attributions(text)
        out = []
        for m in NumberCard._FIG.finditer(text):
            unit = m.group(4)
            value = m.group(0)[:len(m.group(0)) - len(unit)].strip()
            prev = [a for a in attrs if a["end"] <= m.start()]
            if prev:
                attr = max(prev, key=lambda a: a["end"])
                kind, actor = attr["kind"], attr["actor"]
            elif fact.get("role") == "claim" and str(fact.get("source") or "").strip():
                actor = str(fact.get("source") or "").strip()
                kind = "自称" if "自称" in text else "来源"
            else:
                continue
            if not value or len(actor) < 2:
                continue
            out.append({"value": value, "digits": m.group(2), "unit": unit,
                        "kind": kind, "actor": actor, "pos": base + m.start()})
        return out

    @staticmethod
    def _same(a: str, b: str) -> bool:
        try:
            return float(a) == float(b)
        except ValueError:
            return a == b

    @staticmethod
    def _text_centered(d, text: str, font, x0: int, x1: int, y: int, fill) -> None:
        tw = d.textlength(text, font=font)
        d.text((int(x0 + max(0, (x1 - x0 - tw) / 2)), y), text, font=font, fill=fill)


SUBTITLE_SAFE_Y = 840        # 字幕带安全上限：照片/建筑覆层的新闻要点绝不超过此 Y 坐标


def _ellipsize(draw: ImageDraw.ImageDraw, text: str,
               font: ImageFont.FreeTypeFont, max_w: int) -> str:
    """超宽文字收成带省略号的一行，角标不再画出画布左侧。"""
    if max_w <= 0 or not text:
        return ""
    if draw.textlength(text, font=font) <= max_w:
        return text
    ell = "…"
    if draw.textlength(ell, font=font) > max_w:
        return ""
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if draw.textlength(text[:mid] + ell, font=font) <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + ell


def _cover_fit(photo: Image.Image, target_w: int = W,
               target_h: int = H) -> Image.Image:
    """等比居中裁切铺满画布（Cover fit），避免人物或建筑被拉伸变形。"""
    oriented = ImageOps.exif_transpose(photo) or photo
    src = oriented.convert("RGB")
    sw, sh = src.size
    if sw <= 0 or sh <= 0:
        return Image.new("RGB", (target_w, target_h), BG)
    scale = max(target_w / sw, target_h / sh)
    nw = max(target_w, int(round(sw * scale)))
    nh = max(target_h, int(round(sh * scale)))
    resized = src.resize((nw, nh), Image.Resampling.LANCZOS)
    x0 = (nw - target_w) // 2
    y0 = (nh - target_h) // 2
    return resized.crop((x0, y0, x0 + target_w, y0 + target_h))


def _make_media_hud_layer(seg: dict, meta: dict, asset: dict) -> tuple[Image.Image, int]:
    """构建 1920x1080 RGBA 透明覆层（供照片卡合成和视频段 overlay 共用）。

    返回 (rgba_overlay, text_bottom_y)：
    - 顶部微暗渐变 + 红色台标条 + 栏目名；
    - 右上角：资料/非现场免责角标（is_file_footage 时必显）+ 出处/许可小字；
    - 左中上部：半透明紧凑新闻条（标题 + 最多 2 条短要点，严守 y <= SUBTITLE_SAFE_Y）；
    - 底部：平滑暗渐变托底（为 ASS 字幕提供清晰对比度，不放任何卡片正文）。
    """
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    # 1) 顶/底轻量渐变遮罩（中间 70% 视野完全留给照片/建筑视频主体）
    top_h = 150
    for y in range(top_h):
        a = int(175 * (1.0 - y / top_h))
        d.line([(0, y), (W, y)], fill=(8, 16, 26, a))
    bot_h = 240
    for i in range(bot_h):
        y = H - bot_h + i
        a = int(205 * (i / bot_h))
        d.line([(0, y), (W, y)], fill=(8, 16, 26, a))

    # 2) 顶部红条 + 栏目名
    d.rectangle([0, 0, W, 10], fill=(*ACCENT, 255))
    label = meta.get("show_label") or load_config()["show"]["name"]
    d.text((54, 34), label, font=_font(38, True), fill=(240, 244, 248, 235))

    # 3) 右上角：免责角标 + 图源出处（资料画面/当地建筑必标）
    # 角标最宽不超过左上新闻条右缘，避免长出处横穿标题。
    badge_max_inner = 640
    right_y = 32
    disclaimer = (asset.get("disclaimer") or "").strip()
    if disclaimer:
        fd = _font(28, True)
        disclaimer = _ellipsize(d, disclaimer, fd, badge_max_inner)
        tw = d.textlength(disclaimer, font=fd)
        bw, bh = int(tw) + 34, 46
        bx = W - 54 - bw
        d.rounded_rectangle([bx, right_y, bx + bw, right_y + bh], 8,
                            fill=(18, 28, 42, 215), outline=(*GOLD, 230), width=2)
        d.text((bx + 17, right_y + 7), disclaimer, font=fd, fill=(*GOLD, 255))
        right_y += bh + 10

    attrib = visuals.format_attribution(asset)
    if attrib:
        fa = _font(22, False)
        attrib = _ellipsize(d, attrib, fa, badge_max_inner)
        tw = d.textlength(attrib, font=fa)
        bw, bh = int(tw) + 26, 36
        bx = W - 54 - bw
        d.rounded_rectangle([bx, right_y, bx + bw, right_y + bh], 6,
                            fill=(12, 20, 32, 185))
        d.text((bx + 13, right_y + 6), attrib, font=fa, fill=(215, 224, 236, 240))
        right_y += bh + 8

    # 4) 左上侧紧凑新闻要点条（尽量不遮挡主体，且严格位于字幕安全线之上）
    card = seg.get("card") or {}
    headline = (card.get("headline") or "").strip()
    if not headline and seg.get("kind") == "hook":
        headline = (meta.get("hook_line") or meta.get("title") or "").strip()
    sub = (card.get("sub") or "").strip()
    bullets = [ln.strip() for ln in (card.get("lines") or []) if str(ln).strip()][:2]

    text_bottom_y = right_y
    if headline:
        box_x = 54
        box_y = 112
        box_max_w = 780
        fh = _fit(d, headline, 44, box_max_w - 48, bold=True)
        h_lines = _wrap(headline, fh, d, box_max_w - 48, max_lines=2)

        fs = _font(26, False)
        s_lines = _wrap(sub, fs, d, box_max_w - 48, max_lines=2) if sub else []

        fb = _font(26, False)
        b_lines: list[str] = []
        for b in bullets:
            b_lines.extend(_wrap("· " + b, fb, d, box_max_w - 48, max_lines=1))

        # 预算面板高度，避免遮挡字幕安全带
        inner_h = 20 + len(h_lines) * int(fh.size * 1.28)
        if s_lines:
            inner_h += 10 + len(s_lines) * int(fs.size * 1.35)
        if b_lines:
            inner_h += 10 + len(b_lines) * int(fb.size * 1.38)
        inner_h += 18
        # 如果内容过高则截断要点，确保面板底边绝不超过 SUBTITLE_SAFE_Y - 120
        if box_y + inner_h > SUBTITLE_SAFE_Y - 120:
            b_lines = []
            inner_h = 20 + len(h_lines) * int(fh.size * 1.28) + (
                (10 + len(s_lines) * int(fs.size * 1.35)) if s_lines else 0) + 18

        d.rounded_rectangle([box_x, box_y, box_x + box_max_w, box_y + inner_h], 14,
                            fill=(13, 24, 38, 195), outline=(255, 255, 255, 42), width=1)
        d.rectangle([box_x, box_y + 14, box_x + 8, box_y + inner_h - 14],
                    fill=(*ACCENT, 255))

        cy = box_y + 18
        for ln in h_lines:
            d.text((box_x + 26, cy), ln, font=fh, fill=(*INK, 255))
            cy += int(fh.size * 1.28)
        if s_lines:
            cy += 8
            for ln in s_lines:
                d.text((box_x + 26, cy), ln, font=fs, fill=(203, 213, 225, 245))
                cy += int(fs.size * 1.35)
        if b_lines:
            cy += 8
            for ln in b_lines:
                d.text((box_x + 26, cy), ln, font=fb, fill=(224, 231, 255, 245))
                cy += int(fb.size * 1.38)
        text_bottom_y = max(text_bottom_y, box_y + inner_h)

    return layer, text_bottom_y


def render_photo_card(seg: dict, meta: dict, asset: dict, out_png: Path) -> int:
    """将照片素材渲染为 1920x1080 实拍新闻画面卡，返回 HUD 文字面板底边 Y 像素。"""
    with Image.open(asset["path"]) as raw_img:
        bg = _cover_fit(raw_img, W, H).convert("RGBA")
    hud, bottom_y = _make_media_hud_layer(seg, meta, asset)
    composed = Image.alpha_composite(bg, hud).convert("RGB")
    composed.save(out_png)
    return bottom_y


def render_video_overlay(seg: dict, meta: dict, asset: dict,
                         out_overlay_png: Path,
                         out_preview_png: Path | None = None) -> int:
    """为当地建筑/现场视频生成透明 RGBA 覆层 PNG，返回 HUD 文字面板底边 Y 像素。"""
    hud, bottom_y = _make_media_hud_layer(seg, meta, asset)
    hud.save(out_overlay_png)
    if out_preview_png is not None:
        preview = Image.alpha_composite(
            Image.new("RGBA", (W, H), (*BG, 255)), hud).convert("RGB")
        preview.save(out_preview_png)
    return bottom_y


_DRAWERS = {"hook": _draw_hook, "headline": _draw_headline, "quote": _draw_quote,
            "map": _draw_map, "china": _draw_china, "mainline": _draw_mainline,
            "outro": _draw_outro}


def _visual_entry(seg: dict, asset: dict, png: Path, hud_bottom_y: int,
                  vcfg: dict, overlay_png: Path | None = None) -> dict:
    """照片或建筑视频段写入 cards.json 的字段。"""
    is_video = asset.get("media_type") == "video"
    entry = {
        "id": seg["id"],
        "png": str(png),
        "media_type": "video" if is_video else "photo",
        "media_path": asset["path"],
        "visual_kind": asset.get("kind", "stock_video" if is_video else "local_building"),
        "is_file_footage": bool(asset.get("is_file_footage", is_video)),
        "disclaimer": asset.get("disclaimer", ""),
        "source": asset.get("source", ""),
        "license": asset.get("license", ""),
        "hud_bottom_y": hud_bottom_y,
    }
    if is_video:
        entry["overlay_png"] = str(overlay_png) if overlay_png else ""
        entry["mute"] = bool(asset.get("mute", vcfg.get("mute_stock_video", True)))
    return entry


def render_cards(pid: str) -> list[dict]:
    """全稿出卡。返回 [{id, png}]。同段重跑直接覆盖（卡是纯函数）。

    项目里有事件照片或当地建筑照片/视频时，主体段铺这些画面。
    没有素材时仍走原来的文字卡、地图卡和空镜。
    """
    script = scriptgen.load_script(pid)
    pdir = store.project_dir(pid)
    cards_dir = pdir / "cards"
    cards_dir.mkdir(exist_ok=True)
    vcfg = (load_config().get("visuals") or {})
    first_item = next((s for s in script["segments"] if s.get("kind") == "item"), None)
    hook_place = None
    if first_item:
        hook_place = resolve_place(first_item.get("card", {}).get("headline", ""),
                                   first_item.get("narration", ""))
    meta = dict(script["meta"], pid=pid, hook_place=hook_place,
                title=script.get("title", ""),
                hook_line=(first_item.get("card", {}).get("headline", "")
                           if first_item else ""))
    assets = visuals.load_visual_assets(pdir)
    has_manual_visual = any(
        isinstance(s.get("visual"), dict) and s["visual"].get("path")
        for s in script["segments"])
    if assets or has_manual_visual:
        plan = visuals.plan_visual_segments(
            script["segments"],
            assets,
            target_media_ratio=float(vcfg.get(
                "target_media_ratio", visuals.DEFAULT_TARGET_MEDIA_RATIO)),
            allow_hook_media=bool(vcfg.get("allow_hook_media", True)),
            base_dir=pdir,
        )
    else:
        plan = {"assignments": {}, "asset_count": 0}
    assignments = plan.get("assignments") or {}
    from src.stills import Stills
    stills = Stills.load(pid)
    out = []
    for seg in script["segments"]:
        asset = assignments.get(seg["id"])
        if asset and asset.get("media_type") in ("image", "video"):
            png = cards_dir / f"{seg['id']}.png"
            if asset["media_type"] == "image":
                hud_bottom_y = render_photo_card(seg, meta, asset, png)
                out.append(_visual_entry(seg, asset, png, hud_bottom_y, vcfg))
            else:
                overlay_png = cards_dir / f"{seg['id']}_overlay.png"
                hud_bottom_y = render_video_overlay(
                    seg, meta, asset, overlay_png, out_preview_png=png)
                out.append(_visual_entry(
                    seg, asset, png, hud_bottom_y, vcfg, overlay_png=overlay_png))
            continue
        record = stills.get(seg["id"])
        phases = seg.get("card", {}).get("phases") or [None]
        if record and phases == [None]:
            painted = Stills.paint_segment(seg, record)
            if painted is not None:
                png = cards_dir / f"{seg['id']}.png"
                painted.save(png)
                out.append({"id": seg["id"], "png": str(png),
                            "still": Stills.overlay(record)})
                continue
        spans = []
        entry_png = None
        ret = None
        for i, ph in enumerate(phases):
            img = Image.new("RGB", (W, H), BG)
            d = ImageDraw.Draw(img)
            # 每张卡一层淡面板底（四周 80px 边框感），避免纯背景太空
            d.rounded_rectangle([80, 180, W - 80, H - 80], 24, fill=BG2)
            img.paste(Image.new("RGB", (W - 320, H - 420), BG), (160, 260))
            _chrome(img, d, badge=seg.get("card", {}).get("badge", ""),
                    label=script["meta"].get("show_label", ""))
            drawn = seg
            if ph:
                drawn = {**seg, "card": {**seg["card"], "phase": ph["phase"]}}
            ret = _DRAWERS.get(seg["card"].get("type", "headline"), _draw_headline)(
                img, d, drawn, meta)
            png = cards_dir / (f"{seg['id']}.png" if not ph else f"{seg['id']}-p{i}.png")
            img.save(png)
            entry_png = entry_png or png
            if ph:
                spans.append({"png": str(png), "length": ph["length"]})
        entry = {"id": seg["id"], "png": str(entry_png), "media_type": "card"}
        if spans:
            entry["spans"] = spans
        if isinstance(ret, tuple) and len(ret) == 2:
            entry["focus"] = ret              # 动态地图焦点比例 → 渲染推向该点
        out.append(entry)
    save_json({"cards": out,
               "assets_available": int(plan.get("asset_count") or 0)},
              pdir / "cards.json")
    replaced = {sid for sid, asset in assignments.items()
                if asset.get("media_type") in ("image", "video")}
    _update_map_confirm(pid, script, replaced)
    return out


def _update_map_confirm(pid: str, script: dict,
                        replaced_ids: set[str] | None = None) -> None:
    """地图人工确认档案：多候选命中 → PENDING（发布闸门拦截，cli map-confirm
    确认）；唯一命中 → AUTO；人工确认过且地点未变 → 保留 CONFIRMED。

    已经改用照片或建筑视频的段不再写 PENDING。画面上没有这张地图，
    旧的待确认记录改成 UNUSED，避免挡住发布。
    """
    mc_path = store.project_dir(pid) / "map_confirm.json"
    mc = load_json(mc_path) or {}
    replaced = replaced_ids or set()
    for seg in script["segments"]:
        if seg.get("id") in replaced:
            prev = mc.get(seg["id"])
            if prev and prev.get("status") in ("PENDING", "AUTO", "CONFIRMED"):
                if prev.get("status") == "CONFIRMED":
                    prev["prior_status"] = "CONFIRMED"
                prev["status"] = "UNUSED"
                prev["unused_reason"] = "本段画面已改用照片或建筑视频"
            continue
        if seg.get("card", {}).get("type") != "map":
            continue
        headline = seg["card"].get("headline", "")
        if map_applicable(headline):
            continue                            # 巴尔干固定框：无定位歧义
        place = resolve_place(headline, seg.get("narration", ""))
        if not place:
            continue                            # 大字卡：无定位
        prev = mc.get(seg["id"])
        if (prev and prev.get("status") == "UNUSED"
                and prev.get("prior_status") == "CONFIRMED"):
            prev["status"] = "CONFIRMED"
            prev.pop("unused_reason", None)
        if prev and prev.get("status") == "CONFIRMED":
            # 人工确认优先：自动结果与确认不一致时也绝不覆盖
            chosen = str(prev.get("chosen") or prev.get("place") or "")
            prev["chosen_resolved"] = bool(chosen and resolve_place(chosen, ""))
            prev.setdefault("place", chosen)
            continue
        # PENDING 条件：异地候选命中，或同一事命中多个国家（声称方≠事发地，
        # 如「伊朗称摧毁巴林雷达」——画哪国必须由人定）
        cands = resolve_place_all(headline, seg.get("narration", ""))
        n_country = sum(1 for c in cands if c.get("kind") == "country")
        multi = place.get("alternatives") or n_country >= 2
        mc[seg["id"]] = {"place": place["name"], "via": place.get("via", "标题"),
                         "alternatives": place.get("alternatives", []),
                         "near_hits": place.get("near_hits", []),
                         "status": "PENDING" if multi else "AUTO",
                         "updated_at": store.now()}
    save_json(mc, mc_path)


def cover_lines(script: dict) -> tuple[str, str]:
    """封面两行字。锁定了事实副题时不用条目标题当角标。"""
    meta = script.get("meta") or {}
    title = (meta.get("cover_title") or script.get("title") or "").strip()
    sub = (meta.get("cover_sub") or "").strip()
    if sub:
        return title, sub
    first = next((s for s in script.get("segments", []) if s.get("kind") == "item"), None)
    hl = ""
    if first:
        hl = ((first.get("card") or {}).get("headline") or "").strip()
        if hl in title:
            hl = ""
    return title, hl


def make_cover(pid: str) -> Path:
    """独立 16:9 封面：主标题大字 + 钩子副题 + 地球仪，不是片头卡缩放。"""
    script = scriptgen.load_script(pid)
    meta = script["meta"]
    out = store.project_dir(pid) / "output" / "cover.jpg"
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 16], fill=ACCENT)
    label = meta.get("show_label") or load_config()["show"]["name"]
    d.text((140, 120), f"{label} · {meta['date']}", font=_font(44, True), fill=ACCENT)
    title, second = cover_lines(script)
    if meta.get("cover_sub"):
        # 主标题按实测字宽缩成一行，避免最后一个字单独掉到下一行。
        f = _fit(d, title, 72, 1640, bold=True)
        d.text((140, 280), title, font=f, fill=INK)
        if second:
            fs = _fit(d, second, 42, 1640)
            d.text((140, 280 + int(f.size * 1.5)), second, font=fs, fill=GOLD)
    else:
        f = _fit(d, title, 84, 1060, bold=True)
        y = 230
        for ln in _wrap(title, f, d, 1060, max_lines=3):
            d.text((140, y), ln, font=f, fill=INK)
            y += int(f.size * 1.28)
        if second:
            fh2 = _fit(d, second, 44, 1000)
            d.text((140, y + 26), "· " + second, font=fh2, fill=GOLD)
        first_item = next((s for s in script["segments"]
                           if s.get("kind") == "item"), None)
        place = resolve_place(first_item.get("card", {}).get("headline", "")
                              if first_item else "",
                              first_item.get("narration", "") if first_item else "")
        if place and _load_world():
            _draw_globe(d, place, R=320, cx=1480, cy=610,
                        focus_iso=place.get("iso") or "")
    d.text((140, 910), "只讲发生了什么 · 各方怎么说　|　不站队 · 不评论 · 不预测",
           font=_font(34), fill=DIM)
    img.resize((1280, 720)).save(out, quality=90)
    return out
