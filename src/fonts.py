# -*- coding: utf-8 -*-
"""卡面和烧录字幕共用的中文字体。

Windows 优先微软雅黑。没有这套字体时用已经安装的文泉驿、Noto Sans CJK
或 Droid Fallback。DejaVu 没有中文，只在完全没有中文字体时垫底，避免绘制崩溃；
体检仍把这种情况判为必须修。
"""
import shutil
from pathlib import Path

CJK_REGULAR = (
    r"C:\Windows\Fonts\msyh.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
)
CJK_BOLD = (
    r"C:\Windows\Fonts\msyhbd.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
)
LATIN_REGULAR = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
LATIN_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
ASS_FALLBACK_FAMILY = "Microsoft YaHei"


def first_existing(paths) -> str:
    for path in paths:
        if path and Path(path).is_file():
            return path
    return ""


def cjk_path(bold: bool = False) -> str:
    """中文字体文件。粗体文件没有时退回常规中文字体，不退到 DejaVu。"""
    if bold:
        found = first_existing(CJK_BOLD)
        if found:
            return found
    return first_existing(CJK_REGULAR)


def draw_path(bold: bool = False) -> str:
    """卡面绘制用的字体文件。没有中文时才用 DejaVu，再没有就返回空串。"""
    found = cjk_path(bold)
    if found:
        return found
    return first_existing((LATIN_BOLD if bold else LATIN_REGULAR,))


def family_name(path: str) -> str:
    """ASS 样式要字体家族名，不要文件路径。读不到时保持原来的雅黑名字。"""
    if not path:
        return ASS_FALLBACK_FAMILY
    try:
        from PIL import ImageFont
        name, _style = ImageFont.truetype(path, 40).getname()
    except (OSError, ValueError):
        return ASS_FALLBACK_FAMILY
    return name or ASS_FALLBACK_FAMILY


def subtitles_vf(fontsdir: str | None) -> str:
    """libass 滤镜。fontsdir 里的冒号要转义，否则 Windows 盘符会把滤镜截断。"""
    if not fontsdir:
        return "subtitles=subs.ass"
    escaped = fontsdir.replace("\\", "/").replace(":", r"\:")
    return f"subtitles=subs.ass:fontsdir={escaped}"


def stage_fontsdir(out_dir: Path) -> str | None:
    """把中文字体放进成片目录的 fonts/，滤镜只用相对路径 fonts。

    成片合成的工作目录就是 out_dir。相对路径躲开 Windows 盘符冒号。
    没有中文字体时返回 None，字幕滤镜保持原来的写法。
    """
    sources = []
    for path in (cjk_path(False), cjk_path(True)):
        if path and path not in sources:
            sources.append(path)
    if not sources:
        return None
    dest_dir = out_dir / "fonts"
    dest_dir.mkdir(parents=True, exist_ok=True)
    for src in sources:
        src_path = Path(src)
        dest = dest_dir / src_path.name
        try:
            same = dest.exists() and dest.resolve() == src_path.resolve()
        except OSError:
            same = False
        if same:
            continue
        if dest.is_symlink() or dest.exists():
            dest.unlink()
        try:
            dest.symlink_to(src_path)
        except OSError:
            shutil.copyfile(src_path, dest)
    return "fonts"
