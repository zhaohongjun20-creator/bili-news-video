# -*- coding: utf-8 -*-
"""质检：规格、时长、响度、音轨、字幕时间、字幕文件存在性 → output/qc_report.json。"""
import re
from pathlib import Path

from src import ffmpeg, store, visuals
from src.config import load_config
from src.jsonio import save_json

_DIALOGUE = re.compile(r"^Dialogue:\s*[^,]*,([^,]+),([^,]+)")


def ass_dialogue_span(ass_text: str) -> tuple[float, float] | None:
    """纯函数：ASS 字幕全部 Dialogue 的 (首条开始, 末条结束) 秒数。
    无 Dialogue 行返回 None。时间格式 0:00:03.20（ centisecond，逗号变体兼容）。"""
    def _t(s: str) -> float:
        h, m, sec = s.strip().split(":")
        return int(h) * 3600 + int(m) * 60 + float(sec.replace(",", "."))

    starts, ends = [], []
    for ln in ass_text.splitlines():
        if m := _DIALOGUE.match(ln.strip()):
            starts.append(_t(m.group(1)))
            ends.append(_t(m.group(2)))
    if not starts:
        return None
    return min(starts), max(ends)


def check_spec(spec: dict, vcfg: dict) -> list[str]:
    """纯函数：成片规格 vs 配置（宽、高、帧率全查，不只查高度）。"""
    problems: list[str] = []
    if (spec.get("width") != vcfg.get("width")
            or spec.get("height") != vcfg.get("height")):
        problems.append(f"分辨率异常: {spec.get('width')}x{spec.get('height')}"
                        f"（应为 {vcfg.get('width')}x{vcfg.get('height')}）")
    try:
        fps_delta = abs(float(spec.get("fps") or 0) - float(vcfg.get("fps") or 0))
    except (TypeError, ValueError):
        fps_delta = 99.0
    if fps_delta > 0.5:
        problems.append(f"帧率异常: {spec.get('fps')}（应为 {vcfg.get('fps')}）")
    return problems


def detector_problems(final) -> list[str]:
    """黑屏/冻结/静音检测（ffmpeg 原生检测器）。检测命令本身失败 ≠ 无异常：
    非零退出直接判 FAIL 并带错误信息，杜绝「没跑成 = 没问题」的假象。"""
    problems: list[str] = []
    det = ffmpeg.run([ffmpeg.ffmpeg_exe(), "-i", str(final), "-vf",
                      "blackdetect=d=1.5:pix_th=0.10,freezedetect=d=25",
                      "-an", "-f", "null", "-"], timeout=900)
    if det.returncode != 0:
        return [f"黑屏/冻结检测运行失败(rc={det.returncode})："
                f"{(det.stderr or '')[-120:]}"]
    for start, dur in ffmpeg.parse_blackdetect(det.stderr or ""):
        if dur > 2.0:
            problems.append(f"黑屏 {dur:.1f}s @ {start:.0f}s")
    for start, dur in ffmpeg.parse_freezedetect(det.stderr or ""):
        if dur > 25.0:
            problems.append(f"病态冻结 {dur:.1f}s @ {start:.0f}s（整段无任何动效？）")
    det2 = ffmpeg.run([ffmpeg.ffmpeg_exe(), "-i", str(final), "-af",
                       "silencedetect=noise=-50dB:d=6",
                       "-f", "null", "-"], timeout=900)
    if det2.returncode != 0:
        problems.append(f"静音检测运行失败(rc={det2.returncode})："
                        f"{(det2.stderr or '')[-120:]}")
    else:
        for start, dur in ffmpeg.parse_silencedetect(det2.stderr or ""):
            if dur > 6.0:
                problems.append(f"异常静音 {dur:.1f}s @ {start:.0f}s")
    return problems


def check_mp4_integrity(final) -> list[str]:
    """MP4 封装与可解码完整性校验（拦截 moov atom not found 等打不开的坏文件）。"""
    res = ffmpeg.verify_mp4_playable(final)
    if res["ok"]:
        return []
    if res["has_moov_error"]:
        return [f"MP4 封装损坏（moov atom not found，文件不可播放）：{res['error']}"]
    return [f"MP4 完整性校验失败（不可播放）：{res['error']}"]


def check_visual_coverage(tl_segments: list[dict], card_entries: list[dict],
                          assets_available: int = 0,
                          min_ratio: float = visuals.DEFAULT_MIN_QC_MEDIA_RATIO,
                          live_cuts: list[dict] | None = None
                          ) -> tuple[list[str], dict]:
    """核对实拍照片/当地建筑画面占比，防止「给了照片但成片里几乎看不到」。"""
    cov = visuals.measure_media_coverage(
        tl_segments, card_entries, live_cuts=live_cuts)
    problems: list[str] = []
    has_media_expectation = assets_available > 0 or cov["media_segments"] > 0
    if has_media_expectation and cov["total_s"] > 0 and cov["media_ratio"] < min_ratio:
        problems.append(
            f"实拍/照片画面占比过低：{cov['media_s']:.1f}s / {cov['total_s']:.1f}s "
            f"({cov['media_ratio'] * 100:.1f}% < 最低要求 {min_ratio * 100:.0f}%)，"
            f"其余 {cov['card_only_s']:.1f}s 仍为纯文字/地图卡"
        )
    return problems, cov


def check_visual_attribution(card_entries: list[dict]) -> list[str]:
    """资料画面/当地建筑必须有免责角标与来源出处，防止误导为现场实拍。"""
    problems: list[str] = []
    for c in card_entries:
        if c.get("media_type") not in ("photo", "video"):
            continue
        if c.get("is_file_footage"):
            if not (c.get("disclaimer") or "").strip():
                problems.append(f"段 {c['id']} 使用资料/建筑画面但缺少非现场免责标注（disclaimer）")
            if not (c.get("source") or "").strip():
                problems.append(f"段 {c['id']} 使用资料/建筑画面但缺少来源出处（source）")
    return problems


def qc(pid: str) -> dict:
    from src.jsonio import load_json
    cfg = load_config()
    rj = load_json(store.project_dir(pid) / "output" / "render.json")
    if not rj:
        raise RuntimeError(f"render.json 缺失: {pid}")
    final = Path(rj["final"])
    problems: list[str] = []

    integrity_probs = check_mp4_integrity(final)
    if integrity_probs:
        report = {"pid": pid, "checked_at": store.now(),
                  "duration": 0.0, "mean_volume_db": -99.0,
                  "problems": integrity_probs, "ok": False}
        save_json(report, store.project_dir(pid) / "output" / "qc_report.json")
        # 未过关不能记成 done。否则下一次 make 会跳过 QC。
        return report

    spec = ffmpeg.probe_video(final)
    problems += check_spec(spec, cfg["video"])
    if abs(spec["duration"] - rj["duration"]) > 1.0:
        problems.append(f"时长自洽性: probe {spec['duration']:.1f}s vs render "
                        f"{rj['duration']:.1f}s")
    tl_doc = load_json(store.project_dir(pid) / "timeline.json") or {}
    total = tl_doc["total_s"]
    tol = cfg["qc"]["duration_tolerance_s"]
    if abs(spec["duration"] - total) > tol:
        problems.append(f"成片时长 {spec['duration']:.1f}s 偏离时间轴 {total:.1f}s"
                        f"（>±{tol}s）")
    mv = ffmpeg.mean_volume_db(final)
    if mv < cfg["qc"]["min_mean_volume_db"]:
        problems.append(f"平均响度过低 {mv:.1f}dB（疑似静音轨）")
    if mv > cfg["qc"]["max_volume_db"]:
        problems.append(f"削波风险 {mv:.1f}dB")
    if not ffmpeg.has_audio_stream(final):
        problems.append("无音轨：成片缺音频流（配音混流失败？）")

    # 黑屏/冻结/静音（ffmpeg 原生检测器；检测失败 ≠ 无异常）
    problems += detector_problems(final)

    # 实拍/照片画面占比与资料画面免责/出处标注检查
    cards_doc = load_json(store.project_dir(pid) / "cards.json") or {}
    card_entries = cards_doc.get("cards", [])
    assets_available = int(cards_doc.get("assets_available") or 0)
    min_ratio = float((cfg.get("qc") or {}).get(
        "min_visual_media_ratio", visuals.DEFAULT_MIN_QC_MEDIA_RATIO))
    cov_probs, coverage = check_visual_coverage(
        tl_doc.get("segments", []), card_entries,
        assets_available=assets_available, min_ratio=min_ratio,
        live_cuts=tl_doc.get("live_cuts") or [],
    )
    problems += cov_probs
    problems += check_visual_attribution(card_entries)

    # 语速启发式：音频时长 vs 文案字数（约4.5字/秒 ±45%容差）。
    # 抓「字幕是A内容、音频是B内容」的缓存错配——规格指标查不出这种错。
    script = load_json(store.project_dir(pid) / "script.json") or {}
    voice = load_json(store.project_dir(pid) / "voice.json") or {}
    dur = {s["id"]: s["duration"] for s in voice.get("segments", [])}
    for seg in script.get("segments", []):
        d = dur.get(seg["id"])
        if not d:
            continue
        est = max(1.5, len(seg["narration"]) / 4.5)
        if not (est * 0.55 <= d <= est * 1.45):
            problems.append(f"段 {seg['id']} 音画疑似错配：音频 {d:.1f}s vs "
                            f"文案约 {est:.1f}s（字数 {len(seg['narration'])}）")

    # 人工稿预期时长守卫：分镜时间轴（manual.expected_s）与成片实际时长差
    # 超 90s → 大概率解析器吞了稿子后半部分（语速启发式抓不住这种自洽错误）
    expected_s = (script.get("meta") or {}).get("expected_s") or 0
    if expected_s:
        if abs(spec["duration"] - float(expected_s)) > 90:
            problems.append(f"成片 {spec['duration']:.0f}s 偏离分镜预期 "
                            f"{float(expected_s):.0f}s（>90s）——疑似解析吞段")

    subs = store.project_dir(pid) / "output" / "subs.ass"
    if not subs.exists():
        problems.append("字幕文件缺失")
    else:
        # 字幕 Dialogue 首末时间不得超出成片时长（±1s 容差，与本文件
        # 时长自洽性检查同一口径）——烧录越界会裁字/露黑屏
        span = ass_dialogue_span(subs.read_text(encoding="utf-8"))
        if span and (span[0] < 0 or span[1] > spec["duration"] + 1.0):
            problems.append(f"字幕时间越界：Dialogue 首末 {span[0]:.2f}s–"
                            f"{span[1]:.2f}s 超出成片 {spec['duration']:.1f}s")
    if not Path(rj["cover"]).exists():
        problems.append("封面缺失")

    report = {"pid": pid, "checked_at": store.now(),
              "duration": spec["duration"], "mean_volume_db": mv,
              "media_coverage": coverage,
              "problems": problems, "ok": not problems}
    save_json(report, store.project_dir(pid) / "output" / "qc_report.json")
    # 未过关不能记成 done。否则下一次 make 会跳过 QC，把失败片当成全链完成。
    if report["ok"]:
        store.mark_stage(pid, "qc", "PASS")
    return report
