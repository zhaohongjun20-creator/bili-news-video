# -*- coding: utf-8 -*-
"""渲染：卡片动效片段 → 顺序拼接 → 配音混流 + ASS 字幕烧录 → final.mp4。

动效按段型区分（不再是统一缓推+淡入出）：
    hook     台标起幅：1.05→1.00 定机位，硬切进第一条
    item(map) 推向焦点标记（焦点比例由 cards.json 提供）
    item(其他) 1.08 定zoom短促滑入（0.6s），条目间硬切
    outro    卡住不动，仅收尾 0.4s 淡黑
字幕：54 号、贴近底边安全区（避开地图注记）。有 edge-tts 词级时间时，
一行从该行第一个词出现到最后一个词说完；没有这份时间时，锁定拍用拍上的
时码，其余仍按字数分整段音频窗口。
项目目录若有分镜清单.md，许可门不过则在任何编码之前拒绝。
没有这份文件时，只有纯卡面、且项目里没有外部实拍，才继续渲染。
已过门的实拍按成片时码硬切进时间轴；封面仍是设计卡，不从成片或未过门素材抽帧。
"""
from pathlib import Path

from src import ffmpeg, fonts, scriptgen, store, timeline, visuals
from src.config import load_config
from src.jsonio import save_json
from src.shotlist import ShotList

ASS_HEADER = """[Script Info]
ScriptType: v4.00+
WrapStyle: 2
PlayResX: {w}
PlayResY: {h}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, BorderStyle
Style: News,{font},{size},&H00F8F8F8,&H00101010,&H00000000,1,3,1,2,60,60,{mv},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

ASS_SIZE = 54
ASS_MARGIN_RATIO = 0.040          # 底边距 4%：字幕带在地图注记下方，不重叠


def _ts(sec: float) -> str:
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = sec % 60
    return f"{h:d}:{m:02d}:{s:05.2f}"


def _ass_escaped(t: str) -> str:
    return t.replace("\n", r"\N")


def subtitle_events(narr_map: dict, tl_segs: list,
                    cues_by_id: dict | None = None,
                    voice_by_id: dict | None = None) -> list[tuple[float, float, str]]:
    """字幕事件。词级时间来自 voice.json；没有时沿用拍的时码或字数窗口。"""
    events: list[tuple[float, float, str]] = []
    cues_by_id = cues_by_id or {}
    voice_by_id = voice_by_id or {}
    for seg in tl_segs:
        events.extend(scriptgen.Subtitles.for_segment(
            narr_map.get(seg["id"], ""), seg, cues_by_id.get(seg["id"]),
            voice_by_id.get(seg["id"])))
    return events


def build_ass(pid: str, tl: dict, voice: dict | None = None) -> Path:
    script = scriptgen.load_script(pid)
    if voice is None:
        voice = _load_voice(pid)
    nar = {s["id"]: s["narration"] for s in script["segments"]}
    cues = {s["id"]: s["cues"] for s in script["segments"] if s.get("cues")}
    voice_by_id = {s["id"]: s for s in voice.get("segments", [])}
    lines = [f"Dialogue: 0,{_ts(s0)},{_ts(s1)},News,,0,0,0,,{_ass_escaped(ln)}"
             for s0, s1, ln in subtitle_events(
                 nar, tl["segments"], cues, voice_by_id)]
    ass = store.project_dir(pid) / "output" / "subs.ass"
    ass.parent.mkdir(exist_ok=True)
    ass.write_text(ASS_HEADER.format(w=tl["width"], h=tl["height"],
                                     font=fonts.family_name(fonts.cjk_path(False)),
                                     size=ASS_SIZE,
                                     mv=int(tl["height"] * ASS_MARGIN_RATIO))
                   + "\n".join(lines) + "\n", encoding="utf-8")
    return ass


def _render_clip(png: str, length: float, out: Path, fps: int,
                 kind: str = "item", focus: tuple | None = None) -> Path:
    """单段动效（见模块 docstring）。kind: hook/map/photo/headline/outro。"""
    frames = max(2, int(length * fps))
    if kind == "hook":
        # 台标起幅：1 秒内 1.05→1.00 定机位
        z = f"max(1.001,1.05-0.05*min(on/{max(1, int(fps))},1))"
        x, y = "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"
        vf = f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s=1920x1080:fps={fps}"
    elif kind == "photo":
        # 实拍/当地建筑照片：2x 超采样后按秒恒速微推（上限 1.06），防静止与取整抖动
        max_zoom = min(1.06, 1.0 + 0.008 * max(1.0, length))
        z = f"min({max_zoom:.4f},1+{(max_zoom - 1.0):.5f}*on/{frames})"
        x, y = "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"
        vf = (f"scale=3840:2160:flags=lanczos,"
              f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s=1920x1080:fps={fps}")
    elif kind == "map" and focus:
        # 推向焦点标记（fx/fy 为焦点在卡面的比例坐标）
        z = f"1+0.05*on/{frames}"
        x = f"(iw-iw/zoom)*{focus[0]:.4f}"
        y = f"(ih-ih/zoom)*{focus[1]:.4f}"
        vf = f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s=1920x1080:fps={fps}"
    elif kind == "outro":
        z, x, y = "1.001", "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"
        vf = (f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s=1920x1080:fps={fps},"
              f"fade=t=out:st={max(0.0, length - 0.4):.2f}:d=0.4")
    else:
        # 标题/正文卡：1.08 定 zoom，0.6s 短促滑入后停住
        in_f = max(1, int(fps * 0.6))
        z = "1.08"
        x = f"(iw-iw/zoom)*(0.36+0.14*min(on/{in_f},1))"
        y = "(ih-ih/zoom)/2"
        vf = f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s=1920x1080:fps={fps}"
    # 照片段先写临时文件，校验 moov 后再落盘。其余卡片段保持原来的直接写出，
    # 避免改掉已有渲染命令的输出路径。
    atomic = kind == "photo"
    dest = out.with_name(f".{out.stem}.tmp.mp4") if atomic else out
    if atomic:
        dest.unlink(missing_ok=True)
    cmd = [ffmpeg.ffmpeg_exe(), "-y", "-loop", "1", "-i", png,
           "-t", f"{length:.3f}", "-vf", vf, "-r", str(fps),
           "-c:v", "libx264", "-preset", "fast", "-crf", "20"]
    if atomic:
        cmd += ["-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    cmd += ["-an", dest]
    r = ffmpeg.run(cmd, timeout=600)
    if r.returncode != 0:
        if atomic:
            dest.unlink(missing_ok=True)
        raise RuntimeError(f"clip 渲染失败 {png}: {r.stderr[-300:]}")
    if atomic:
        ffmpeg.atomic_finalize_mp4(dest, out)
    return out


def _render_video_clip(video_path: str, overlay_png: str | None, length: float,
                       out: Path, fps: int, mute: bool = True) -> Path:
    """将现场/当地建筑视频素材渲染为标准 1920x1080 片段（默认静音 + 叠加新闻覆层）。"""
    tmp_out = out.with_name(f".{out.stem}.tmp.mp4")
    tmp_out.unlink(missing_ok=True)

    cmd = [ffmpeg.ffmpeg_exe(), "-y", "-stream_loop", "-1", "-i", str(video_path)]
    if overlay_png and Path(overlay_png).exists():
        cmd += ["-loop", "1", "-i", str(overlay_png),
                "-filter_complex",
                (f"[0:v]scale=1920:1080:force_original_aspect_ratio=increase,"
                 f"crop=1920:1080,fps={fps},format=rgba[bg];"
                 f"[bg][1:v]overlay=0:0:shortest=0,format=yuv420p[v]"),
                "-map", "[v]"]
    else:
        cmd += ["-vf",
                (f"scale=1920:1080:force_original_aspect_ratio=increase,"
                 f"crop=1920:1080,fps={fps},format=yuv420p")]

    cmd += ["-t", f"{length:.3f}", "-r", str(fps),
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "fast",
            "-crf", "20", "-movflags", "+faststart"]
    if mute:
        cmd.append("-an")
    cmd.append(tmp_out)

    r = ffmpeg.run(cmd, timeout=600)
    if r.returncode != 0:
        tmp_out.unlink(missing_ok=True)
        raise RuntimeError(f"视频素材 clip 渲染失败 {video_path}: {r.stderr[-300:]}")
    ffmpeg.atomic_finalize_mp4(tmp_out, out)
    return out


# 白宫官方片源下沿宣传条，在 1280×720 帧上实测（两支视频同一位置）：
# 白宫页面嵌入的成片帧与 i.ytimg.com 的 maxresdefault 逐字节相同。
# 第 589 行仍是画面，第 590–679 行是台标、短信、二维码和 APP.GOV（含上下过渡），
# 第 680 行起又是画面。高 90 像素，正好是画面高度的 1/8。不是贴底色条，
# 所以盖住这一段，不把条下面的画面一起裁掉，也不拉伸人脸。
WH_PROMO_REF_H = 720
WH_PROMO_Y = 590
WH_PROMO_H = 90


def live_picture_filter() -> str:
    """盖住宣传条，再按原比例缩放到 1920×1080。"""
    y = f"ih*{WH_PROMO_Y}/{WH_PROMO_REF_H}"
    h = f"ih*{WH_PROMO_H}/{WH_PROMO_REF_H}"
    return (
        f"drawbox=x=0:y={y}:w=iw:h={h}:color=black:t=fill,"
        "scale=1920:1080:force_original_aspect_ratio=decrease,"
        "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1"
    )


def live_clip_command(src: str, src_in: float, length: float, out: Path,
                      fps: int) -> list:
    """实拍片段：按素材入点裁切，盖住下沿宣传条，硬切，不淡入淡出，不带原声音轨。"""
    return [ffmpeg.ffmpeg_exe(), "-y", "-i", str(src),
            "-ss", f"{src_in:.3f}", "-t", f"{length:.3f}",
            "-vf", live_picture_filter(), "-an", "-pix_fmt", "yuv420p",
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-r", str(fps), str(out)]


def _render_live(src: str, src_in: float, length: float, out: Path, fps: int) -> Path:
    r = ffmpeg.run(live_clip_command(src, src_in, length, out, fps), timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"实拍裁切失败 {src}: {r.stderr[-300:]}")
    return out


class ClipPlan:
    """一张卡要拆成前后两段时，两段时长必须正好拼回原来的镜头。"""

    @staticmethod
    def spans(entry: dict | None, length: float) -> list[dict] | None:
        spans = (entry or {}).get("spans") or []
        if len(spans) < 2:
            return None
        total = sum(float(s["length"]) for s in spans)
        if abs(total - float(length)) > 0.05:
            return None
        return spans


def render(pid: str) -> dict:
    if msg := ShotList.refusal(pid):
        raise RuntimeError(msg)
    cfg = load_config()
    tl = timeline.build_timeline(pid)
    if placed := ShotList.placement_problems(tl):
        raise RuntimeError("实拍镜不能剪入时间轴，不进渲染：" + "；".join(placed))
    pdir = store.project_dir(pid)
    out_dir = pdir / "output"
    clips_dir = pdir / "clips"
    clips_dir.mkdir(exist_ok=True)

    # 1) 逐段视频片段（断点续跑：卡或动效参数变了就重渲）
    #    没有实拍时仍是一段卡片一段成片。有实拍时按成片时码硬切进去。
    card_entries = _load_cards(pid)
    cards = {c["id"]: c["png"] for c in card_entries}
    focuses = {c["id"]: tuple(c["focus"]) for c in card_entries if c.get("focus")}
    clip_paths = []
    by_id = {c["id"]: c for c in card_entries}

    def _card_clips(seg, length, stem):
        entry = by_id.get(seg["id"]) or {}
        mtype = entry.get("media_type") or "card"
        spans = ClipPlan.spans(entry, length)
        if mtype in ("photo", "video") and not spans:
            cp = clips_dir / f"{stem}.mp4"
            deps = [Path(p) for p in (
                entry.get("png"), entry.get("media_path"), entry.get("overlay_png"))
                    if p]
            newest = max((p.stat().st_mtime for p in deps if p.exists()), default=0.0)
            stale = cp.exists() and newest > cp.stat().st_mtime
            if not cp.exists() or stale:
                if cp.exists():
                    cp.unlink()
                if mtype == "video" and entry.get("media_path"):
                    _render_video_clip(
                        entry["media_path"], entry.get("overlay_png"), length, cp,
                        tl["fps"], mute=bool(entry.get("mute", True)))
                else:
                    _render_clip(entry["png"], length, cp, tl["fps"], kind="photo")
            clip_paths.append(cp)
            return
        kind = "hook" if seg["kind"] == "hook" else \
            "outro" if seg["kind"] == "outro" else "item"
        focus = focuses.get(seg["id"])
        if kind == "item":
            kind = "map" if focus else "headline"
        if not spans:
            cp = clips_dir / f"{stem}.mp4"
            png = cards[seg["id"]]
            stale = cp.exists() and Path(png).stat().st_mtime > cp.stat().st_mtime
            if not cp.exists() or stale:
                if cp.exists():
                    cp.unlink()
                _render_clip(png, length, cp, tl["fps"], kind=kind, focus=focus)
            clip_paths.append(cp)
            return
        for j, span in enumerate(spans):
            cp = clips_dir / f"{stem}-p{j}.mp4"
            if cp.exists():
                cp.unlink()
            _render_clip(span["png"], float(span["length"]), cp, tl["fps"],
                         kind=kind, focus=focus)
            clip_paths.append(cp)

    if not tl.get("live_cuts"):
        for seg in tl["segments"]:
            _card_clips(seg, seg["length"], seg["id"])
    else:
        for i, piece in enumerate(ShotList.visual_pieces(tl)):
            seg = piece["seg"]
            if piece["kind"] == "live":
                cp = clips_dir / f"live-{piece['no']:02d}-{i:02d}.mp4"
                if cp.exists():
                    cp.unlink()
                _render_live(piece["path"], piece["src_in"], piece["length"],
                             cp, tl["fps"])
                clip_paths.append(cp)
            else:
                _card_clips(seg, piece["length"], f"{seg['id']}-{i:02d}")

    # 2) 顺序拼接
    lst = clips_dir / "concat.txt"
    lst.write_text("\n".join(f"file '{p.as_posix()}'" for p in clip_paths),
                   encoding="utf-8")
    silent = out_dir / "_silent.mp4"
    r = ffmpeg.run([ffmpeg.ffmpeg_exe(), "-y", "-f", "concat", "-safe", "0",
                    "-i", lst, "-c", "copy", silent], timeout=1200)
    if r.returncode != 0:
        raise RuntimeError(f"拼接失败: {r.stderr[-300:]}")

    # 3) 配音轨按时间轴摆位（adelay）+ 混流 + 字幕烧录 + 响度规范
    voice = _load_voice(pid)
    filters, mix_in = [], []
    placed = _voice_placements(voice, tl)
    for i, (wav, at) in enumerate(placed):
        delay_ms = int(round(at * 1000))
        mix_in += ["-i", str(wav)]
        filters.append(f"[{i + 1}:a]adelay={delay_ms}|{delay_ms}[a{i}]")
    n_mix = len(placed)
    labels = "".join(f"[a{i}]" for i in range(n_mix))
    if any(seg.get("cues") for seg in voice["segments"]):
        # 分拍口播之间是静音。补一条与成片等长的静音，避免 -shortest 切在最后一句。
        mix_in += ["-f", "lavfi", "-t", f"{float(tl['total_s']):.3f}", "-i",
                   "anullsrc=channel_layout=mono:sample_rate=44100"]
        filters.append(f"[{n_mix + 1}:a]anull[asil]")
        labels += "[asil]"
        n_mix += 1
    filters.append(labels + f"amix=inputs={n_mix}:normalize=0,"
                   "loudnorm=I=-16:TP=-1.5:LRA=11[aout]")
    ass = build_ass(pid, tl, voice)
    final = out_dir / "final.mp4"
    # cwd=out_dir，字幕滤镜用相对路径，躲开 Windows 盘符冒号。
    cmd = [ffmpeg.ffmpeg_exe(), "-y", "-i", str(silent), *mix_in,
           "-filter_complex", ";".join(filters),
           "-map", "0:v", "-map", "[aout]",
           "-vf", fonts.subtitles_vf(fonts.stage_fontsdir(out_dir)),
           "-c:v", "libx264", "-preset", "medium", "-crf", "20",
           "-c:a", "aac", "-b:a", "192k",
           "-pix_fmt", "yuv420p", "-movflags", "+faststart",
           "-shortest", "final.mp4"]
    r = ffmpeg.run(cmd, timeout=1800, cwd=str(out_dir))
    if r.returncode != 0:
        raise RuntimeError(f"成片合成失败: {r.stderr[-400:]}")

    # 4) 封面：独立 16:9 主标题卡（不是片头卡缩放）
    from src import cards as cards_mod
    cover = cards_mod.make_cover(pid)
    silent.unlink(missing_ok=True)

    if final.is_file() and final.stat().st_size > 0:
        check = ffmpeg.verify_mp4_playable(final)
        if not check["ok"]:
            final.unlink(missing_ok=True)
            raise RuntimeError(
                f"成片 MP4 封装完整性校验失败，已删除不可播放文件: {check['error']}")
        info = check["spec"]
    else:
        # 单测会把编码器输出改写到别处，这里仍走原来的规格探测。
        info = ffmpeg.probe_video(final)
    coverage = visuals.measure_media_coverage(
        tl["segments"], card_entries, live_cuts=tl.get("live_cuts") or [])
    save_json({"final": str(final), "cover": str(cover),
               "duration": info["duration"], "width": info["width"],
               "height": info["height"], "fps": info["fps"],
               "media_coverage": coverage},
              out_dir / "render.json")
    store.mark_stage(pid, "render", f"{info['duration']:.1f}s @{info['height']}p")
    return {"final": str(final), "duration": info["duration"],
            "media_coverage": coverage}


def _load_cards(pid: str) -> list[dict]:
    from src.jsonio import load_json
    c = load_json(store.project_dir(pid) / "cards.json")
    if not c:
        raise RuntimeError(f"cards.json 缺失: {pid}")
    return c["cards"]


def _voice_placements(voice: dict, tl: dict) -> list[tuple[str, float]]:
    """(wav, 成片秒)。有字幕拍时每拍单独摆位；否则一段一个 wav。"""
    placed = []
    for seg in voice["segments"]:
        if seg.get("cues"):
            for cue in seg["cues"]:
                placed.append((cue["wav"], float(cue["at"])))
            continue
        tseg = next(s for s in tl["segments"] if s["id"] == seg["id"])
        placed.append((seg["wav"], tseg["start"] + tseg["audio_in"]))
    return placed


def _load_voice(pid: str) -> dict:
    from src.jsonio import load_json
    v = load_json(store.project_dir(pid) / "voice.json")
    if not v:
        raise RuntimeError(f"voice.json 缺失: {pid}")
    return v
