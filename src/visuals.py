# -*- coding: utf-8 -*-
"""事件照片 / 当地建筑实拍素材发现、编排与占比统计。

目标：
1. 优先使用与事件直接相关的照片/视频；无可用现场许可画面时，退而求其次
   使用当地建筑照片与库存视频，避免整片停留在干涩的地图卡/数据卡上。
2. 当项目提供了素材时，自动将素材铺到足够多的主体段落（默认目标 ≥65% 时长），
   并轮换不同素材，防止相邻段落重复同一画面，也避免“178.8s 里只露 39s 照片”。
3. 强制保留来源出处（source/license）与非现场资料画面免责角标（disclaimer），
   库存视频默认静音（mute=True）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm"}

DEFAULT_FILE_FOOTAGE_DISCLAIMER = "资料画面 · 当地建筑实景"
DEFAULT_TARGET_MEDIA_RATIO = 0.65
DEFAULT_MIN_QC_MEDIA_RATIO = 0.55


def detect_media_type(path: str | Path) -> str | None:
    ext = Path(path).suffix.lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    return None


def _normalize_asset(raw: dict[str, Any], base_dir: Path) -> dict[str, Any] | None:
    raw_path = raw.get("path") or raw.get("file") or ""
    if not raw_path:
        return None
    p = Path(raw_path)
    if not p.is_absolute():
        p = (base_dir / p).resolve()
    if not p.exists() or not p.is_file() or p.stat().st_size <= 0:
        return None

    mtype = raw.get("media_type") or detect_media_type(p)
    if mtype not in ("image", "video"):
        return None

    kind = raw.get("kind") or ("stock_video" if mtype == "video" else "local_building")
    is_file_footage = raw.get("is_file_footage")
    if is_file_footage is None:
        is_file_footage = kind in ("local_building", "stock_video")

    disclaimer = (raw.get("disclaimer") or "").strip()
    if is_file_footage and not disclaimer:
        disclaimer = DEFAULT_FILE_FOOTAGE_DISCLAIMER

    source = (raw.get("source") or "").strip()
    license_str = (raw.get("license") or "").strip()
    tags = [str(t).strip() for t in (raw.get("tags") or []) if str(t).strip()]

    return {
        "id": raw.get("id") or p.stem,
        "path": str(p),
        "media_type": mtype,
        "kind": kind,
        "source": source,
        "license": license_str,
        "disclaimer": disclaimer,
        "is_file_footage": bool(is_file_footage),
        "tags": tags,
        "mute": bool(raw.get("mute", True)) if mtype == "video" else False,
    }


def format_attribution(asset: dict[str, Any]) -> str:
    """将 source + license 格式化为画面角标文字。"""
    src = (asset.get("source") or "").strip()
    lic = (asset.get("license") or "").strip()
    if src and lic:
        return f"来源：{src}（{lic}）"
    if src:
        return f"来源：{src}"
    if lic:
        return f"许可：{lic}"
    return ""


def load_visual_assets(project_dir: str | Path,
                       extra_dirs: list[str | Path] | None = None) -> list[dict[str, Any]]:
    """加载项目可用视觉素材：先读 manifest.json / visuals.json，再自动扫描 visuals/ 目录。"""
    pdir = Path(project_dir)
    assets: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    # 1) 结构化清单优先（可携带精确 source / license / disclaimer / tags）
    manifest_candidates = [
        pdir / "visuals" / "manifest.json",
        pdir / "visuals.json",
    ]
    for d in (extra_dirs or []):
        manifest_candidates.append(Path(d) / "manifest.json")

    for mf in manifest_candidates:
        if not mf.exists():
            continue
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items = data.get("assets", data) if isinstance(data, dict) else data
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            norm = _normalize_asset(item, mf.parent)
            if norm and norm["path"] not in seen_paths:
                seen_paths.add(norm["path"])
                assets.append(norm)

    # 2) 自动扫描目录中其余图片/视频文件
    scan_dirs = [pdir / "visuals"] + [Path(d) for d in (extra_dirs or [])]
    for sdir in scan_dirs:
        if not sdir.exists() or not sdir.is_dir():
            continue
        for p in sorted(sdir.iterdir(), key=lambda x: x.name.lower()):
            if not p.is_file():
                continue
            mtype = detect_media_type(p)
            if not mtype:
                continue
            resolved = str(p.resolve())
            if resolved in seen_paths:
                continue
            norm = _normalize_asset(
                {
                    "path": resolved,
                    "media_type": mtype,
                    "kind": "stock_video" if mtype == "video" else "local_building",
                    "source": p.stem,
                },
                sdir,
            )
            if norm:
                seen_paths.add(norm["path"])
                assets.append(norm)

    return assets


def _segment_weight(seg: dict[str, Any]) -> float:
    """估算段落权重（优先真实 length/duration，否则按口播字数估算）。"""
    for k in ("length", "duration", "est_s"):
        v = seg.get(k)
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
    nar = seg.get("narration") or ""
    return max(2.0, len(nar) / 4.5)


def _match_score(seg: dict[str, Any], asset: dict[str, Any]) -> int:
    """计算素材与段落的语义贴合分：事件实拍 > 当地建筑；标签命中加分。"""
    score = 0
    if asset.get("kind") in ("event_photo", "event_video"):
        score += 4
    elif asset.get("kind") == "stock_video":
        score += 2
    else:
        score += 1

    card = seg.get("card") or {}
    haystack = " ".join([
        str(card.get("headline") or ""),
        str(card.get("sub") or ""),
        " ".join(str(x) for x in (card.get("lines") or [])),
        str(seg.get("narration") or ""),
    ]).lower()

    for tag in asset.get("tags") or []:
        if tag.lower() in haystack:
            score += 5
    return score


def _pick_asset(seg: dict[str, Any], assets: list[dict[str, Any]],
                usage: dict[str, int], avoid_paths: set[str] | None = None,
                prefer_path: str | None = None) -> dict[str, Any]:
    """在兼顾语义贴合与画面轮换的前提下，为段落挑选最佳素材。"""
    avoid = {p for p in (avoid_paths or set()) if p}
    candidates = assets
    if len(assets) > 1 and avoid:
        non_repeat = [a for a in assets if a["path"] not in avoid]
        if non_repeat:
            candidates = non_repeat

    def _rank(a: dict[str, Any]) -> tuple[int, int, int, int]:
        # 隔着尚未分配的画面段时，先跟后面的锁定素材对齐，再看使用次数。
        # 使用次数越少越优先；同使用次数时匹配分高者优先。
        prefer_bias = -1 if prefer_path and a["path"] == prefer_path else 0
        return (prefer_bias, usage.get(a["path"], 0), -_match_score(seg, a),
                0 if a["media_type"] == "video" else 1)

    chosen = min(candidates, key=_rank)
    usage[chosen["path"]] = usage.get(chosen["path"], 0) + 1
    return chosen


def _seg_id(seg: dict[str, Any], idx: int) -> str:
    return seg.get("id") or f"seg{idx:02d}"


def _auto_media_segment(seg: dict[str, Any], allow_hook_media: bool) -> bool:
    """没有手动素材时，这一轮也会铺画面的段。数据卡先留着，收尾卡保持卡片。"""
    kind = seg.get("kind") or "item"
    card = seg.get("card") or {}
    if kind == "outro" or card.get("force_card") or card.get("prefer_data_card"):
        return False
    if kind == "hook" and not allow_hook_media:
        return False
    return True


def _adjacent_assigned_paths(segments: list[dict[str, Any]],
                             assignments: dict[str, dict[str, Any]],
                             idx: int,
                             media_ids: set[str]) -> set[str]:
    """前后真正相邻的已分配素材。

    中间如果还有会铺画面、但还没分配的段，就停在那里，不去排除更远的锁定素材。
    否则两张素材时，夹在中间的那段会没有可选项，退回后和邻居重复。
    """
    banned: set[str] = set()
    for step in (-1, 1):
        j = idx + step
        while 0 <= j < len(segments):
            sid = _seg_id(segments[j], j)
            asset = assignments.get(sid)
            if asset:
                banned.add(asset["path"])
                break
            if sid in media_ids:
                break
            j += step
    return banned


def _later_lock(segments: list[dict[str, Any]],
                assignments: dict[str, dict[str, Any]],
                idx: int,
                media_ids: set[str]) -> tuple[int, str] | None:
    """右侧下一个已锁定素材，以及中间隔着几段会铺的画面。跳数为偶数时应使用同一张。"""
    hops = 0
    j = idx + 1
    while j < len(segments):
        sid = _seg_id(segments[j], j)
        asset = assignments.get(sid)
        if asset or sid in media_ids:
            hops += 1
            if asset:
                return hops, asset["path"]
        j += 1
    return None


def _deferred_needed(segments: list[dict[str, Any]],
                     media_ids: set[str],
                     total_w: float,
                     target_media_ratio: float,
                     allow_hook_media: bool = True) -> list[tuple[int, dict[str, Any]]]:
    """占比不够时，按时长从长到短挑出会补上画面的数据卡。

    片头在 allow_hook_media 关闭时保持卡片，不因为占比不够被补上照片。
    """
    deferred = [(idx, seg) for idx, seg in enumerate(segments)
                if (seg.get("card") or {}).get("prefer_data_card")
                and _seg_id(seg, idx) not in media_ids
                and (seg.get("kind") or "item") != "outro"
                and not ((seg.get("kind") or "item") == "hook" and not allow_hook_media)
                and not (seg.get("card") or {}).get("force_card")]
    covered = sum(_segment_weight(segments[idx])
                  for idx, _seg in enumerate(segments)
                  if _seg_id(segments[idx], idx) in media_ids)
    chosen: list[tuple[int, dict[str, Any]]] = []
    for idx, seg in sorted(deferred, key=lambda it: _segment_weight(it[1]), reverse=True):
        if total_w <= 0 or covered / total_w >= target_media_ratio:
            break
        chosen.append((idx, seg))
        covered += _segment_weight(seg)
    return chosen


def plan_visual_segments(
    segments: list[dict[str, Any]],
    assets: list[dict[str, Any]],
    target_media_ratio: float = DEFAULT_TARGET_MEDIA_RATIO,
    allow_hook_media: bool = True,
    base_dir: str | Path | None = None,
) -> dict[str, Any]:
    """为整条片子的段落规划实拍照片/建筑视频分配方案。

    策略：
    - 无可用素材时直接返回空分配，100% 兼容旧的纯卡片流程。
    - 段落本身已手动指定 `seg["visual"]` 的优先保留，这份素材也进入可轮换的素材池。
    - `outro` 与明确标记 `card.force_card=True` 的段落保持卡片形态。
    - `card.prefer_data_card=True` 的段落先保留数据/地图卡；若整体媒体时长占比仍低于
      `target_media_ratio`，则按时长从长到短补配素材，直到达到目标占比。
    - 其余 `item` / `mainline` / `china` 段默认铺照片/建筑视频，保证观众持续看到现场或当地画面。
    """
    total_w = sum(_segment_weight(s) for s in segments) or 1.0
    manual_base = Path(base_dir) if base_dir is not None else None
    pool = list(assets)
    seen_paths = {a["path"] for a in pool}
    for idx, seg in enumerate(segments):
        manual_vis = seg.get("visual")
        if not (isinstance(manual_vis, dict) and manual_vis.get("path")):
            continue
        raw_path = str(manual_vis["path"])
        base = manual_base if manual_base is not None else Path(raw_path).parent
        norm = _normalize_asset(manual_vis, base)
        if norm and norm["path"] not in seen_paths:
            pool.append(norm)
            seen_paths.add(norm["path"])
    if not pool:
        return {
            "assignments": {},
            "media_segments": 0,
            "total_segments": len(segments),
            "estimated_media_ratio": 0.0,
            "asset_count": 0,
        }

    assignments: dict[str, dict[str, Any]] = {}
    usage: dict[str, int] = {}

    # 先锁入手动素材，后面的自动段才能避开「下一段已经指定」的那张。
    for idx, seg in enumerate(segments):
        manual_vis = seg.get("visual")
        if not (isinstance(manual_vis, dict) and manual_vis.get("path")):
            continue
        raw_path = str(manual_vis["path"])
        base = manual_base if manual_base is not None else Path(raw_path).parent
        norm = _normalize_asset(manual_vis, base)
        if not norm:
            continue
        sid = _seg_id(seg, idx)
        assignments[sid] = norm
        usage[norm["path"]] = usage.get(norm["path"], 0) + 1

    media_ids = {sid for sid in assignments}
    for idx, seg in enumerate(segments):
        sid = _seg_id(seg, idx)
        if sid not in media_ids and _auto_media_segment(seg, allow_hook_media):
            media_ids.add(sid)
    # 会补上的数据卡也算进间隔，避免先按「中间没有画面」对齐，补上后又和邻居重复。
    deferred_data_segs = _deferred_needed(
        segments, media_ids, total_w, target_media_ratio, allow_hook_media)
    for idx, _seg in deferred_data_segs:
        media_ids.add(_seg_id(segments[idx], idx))

    for idx, seg in enumerate(segments):
        sid = _seg_id(seg, idx)
        if sid in assignments:
            continue
        kind = seg.get("kind") or "item"
        card = seg.get("card") or {}

        if kind == "outro" or card.get("force_card"):
            continue
        if kind == "hook" and not allow_hook_media:
            continue
        if card.get("prefer_data_card"):
            continue
        if not pool:
            continue

        # 只避开真正相邻的已分配段。更远的锁定素材按间隔奇偶决定跟不跟，
        # 避免两张素材时把中间那段的两个选项都排除掉。
        avoid = _adjacent_assigned_paths(segments, assignments, idx, media_ids)
        hint = _later_lock(segments, assignments, idx, media_ids)
        prefer = None
        if hint and hint[0] % 2 == 0:
            prefer = hint[1]
        elif hint and hint[0] % 2 == 1:
            avoid.add(hint[1])
        chosen = _pick_asset(seg, pool, usage, avoid, prefer_path=prefer)
        assignments[sid] = chosen

    def _current_ratio() -> float:
        mw = sum(
            _segment_weight(s)
            for idx, s in enumerate(segments)
            if (s.get("id") or f"seg{idx:02d}") in assignments
        )
        return mw / total_w

    # 事先算进间隔的数据卡，按时间轴从左到右补上，和自动段用同一套相邻规则。
    if pool:
        for idx, seg in sorted(deferred_data_segs, key=lambda it: it[0]):
            if (seg.get("kind") or "item") == "hook" and not allow_hook_media:
                continue
            sid = _seg_id(seg, idx)
            if sid in assignments:
                continue
            avoid = _adjacent_assigned_paths(segments, assignments, idx, media_ids)
            hint = _later_lock(segments, assignments, idx, media_ids)
            prefer = None
            if hint and hint[0] % 2 == 0:
                prefer = hint[1]
            elif hint and hint[0] % 2 == 1:
                avoid.add(hint[1])
            chosen = _pick_asset(seg, pool, usage, avoid, prefer_path=prefer)
            assignments[sid] = chosen

    return {
        "assignments": assignments,
        "media_segments": len(assignments),
        "total_segments": len(segments),
        "estimated_media_ratio": round(_current_ratio(), 4),
        "asset_count": len(pool),
    }


def _live_overlap(seg: dict[str, Any], live_cuts: list[dict[str, Any]]) -> float:
    """这段时间轴里被分镜实拍盖住的秒数。没有 start 时无法对齐，按 0。"""
    if not live_cuts or "start" not in seg:
        return 0.0
    seg_s = float(seg.get("start") or 0.0)
    length = float(seg.get("length") or 0.0)
    seg_e = seg_s + length
    covered = 0.0
    for cut in live_cuts:
        a = max(float(cut.get("start") or 0.0), seg_s)
        b = min(float(cut.get("end") or 0.0), seg_e)
        if b > a:
            covered += b - a
    return min(covered, length)


def measure_media_coverage(
    tl_segments: list[dict[str, Any]],
    card_entries: list[dict[str, Any]],
    live_cuts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """按实际时间轴时长统计成片中照片/实拍视频画面的真实秒数与占比。

    分镜实拍盖住的那一段按实拍计，不再把整段都算成底下那张卡的类型。
    """
    card_map = {c["id"]: c for c in card_entries}
    media_s = 0.0
    photo_s = 0.0
    video_s = 0.0
    card_only_s = 0.0
    media_segments = 0
    details: list[dict[str, Any]] = []

    for seg in tl_segments:
        sid = seg["id"]
        length = float(seg.get("length") or 0.0)
        live_s = _live_overlap(seg, live_cuts or [])
        rest = max(0.0, length - live_s)
        entry = card_map.get(sid) or {}
        mtype = entry.get("media_type") or "card"
        if live_s:
            media_s += live_s
            video_s += live_s
        if mtype == "photo":
            media_s += rest
            photo_s += rest
            media_segments += 1
        elif mtype == "video":
            media_s += rest
            video_s += rest
            media_segments += 1
        else:
            card_only_s += rest
        details.append({"id": sid, "length": round(length, 3), "media_type": mtype,
                        "live_s": round(live_s, 3)})

    total_s = media_s + card_only_s
    ratio = (media_s / total_s) if total_s > 0 else 0.0
    return {
        "media_s": round(media_s, 3),
        "photo_s": round(photo_s, 3),
        "video_s": round(video_s, 3),
        "card_only_s": round(card_only_s, 3),
        "total_s": round(total_s, 3),
        "media_ratio": round(ratio, 4),
        "media_segments": media_segments,
        "total_segments": len(tl_segments),
        "details": details,
    }
