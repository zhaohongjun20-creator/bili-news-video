# -*- coding: utf-8 -*-
"""回归测试：照片/当地建筑素材编排与占比、视频素材渲染与去原声、
MP4 封装完整性（拦截 moov atom not found）、第 64 轮遗留文本清理与未闭合引语。"""
import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from src import cards, ffmpeg, qc, renderer, text_guards, visuals


def _make_sample_photo(path: Path, color: tuple[int, int, int], label: str) -> Path:
    img = Image.new("RGB", (1600, 1000), color)
    d = ImageDraw.Draw(img)
    # 模拟建筑立面几何纹理（便于测运镜帧差 MAD）
    for x in range(120, 1480, 110):
        d.rectangle([x, 220, x + 52, 820], fill=(235, 225, 205), outline=(60, 55, 50), width=4)
    d.polygon([(80, 220), (800, 70), (1520, 220)], fill=(175, 165, 148))
    d.text((160, 860), label, fill=(255, 255, 255))
    img.save(path, quality=92)
    return path


def _make_sample_video_with_audio(path: Path, duration_s: float = 1.2) -> Path:
    """用 ffmpeg 生成一段带原声音轨的 1280x720 模拟库存建筑视频。"""
    r = ffmpeg.run([
        ffmpeg.ffmpeg_exe(), "-y",
        "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=30:duration={duration_s}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration_s}",
        "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
        "-c:a", "aac", "-movflags", "+faststart", str(path),
    ], timeout=120)
    assert r.returncode == 0, f"生成测试视频失败: {r.stderr[-300:]}"
    return path


# ---------------------------------------------------------------------------
# 1. 素材编排与画面占比（解决「178.8s 里只有 39s 照片」痛点）
# ---------------------------------------------------------------------------

def test_visual_planner_achieves_target_ratio_and_rotates(tmp_path):
    vdir = tmp_path / "visuals"
    vdir.mkdir()
    p1 = _make_sample_photo(vdir / "congreso-exterior.jpg", (45, 90, 140), "exterior")
    p2 = _make_sample_photo(vdir / "congreso-panorama.jpg", (70, 115, 95), "panorama")
    p3 = _make_sample_photo(vdir / "recinto-diputados.jpg", (120, 85, 65), "chamber")
    v1 = _make_sample_video_with_audio(vdir / "pexels-congress.mp4", duration_s=1.0)

    manifest = {
        "assets": [
            {"path": p1.name, "kind": "local_building", "source": "Felipe Restrepo Acosta",
             "license": "CC BY-SA 4.0", "disclaimer": "非12月16日表决现场", "tags": ["国会宫", "外景"]},
            {"path": p2.name, "kind": "local_building", "source": "Ezarate",
             "license": "CC BY-SA 4.0", "disclaimer": "非12月16日表决现场", "tags": ["全景", "阿根廷"]},
            {"path": p3.name, "kind": "local_building", "source": "阿根廷众议院",
             "license": "公有领域", "disclaimer": "非12月16日表决现场", "tags": ["议场", "表决"]},
            {"path": v1.name, "kind": "stock_video", "source": "Pexels",
             "license": "Pexels License", "disclaimer": "资料画面 · 非12月16日表决现场",
             "tags": ["建筑", "外立面"], "mute": True},
        ]
    }
    (vdir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    assets = visuals.load_visual_assets(tmp_path)
    assert len(assets) == 4
    assert sum(1 for a in assets if a["media_type"] == "video") == 1

    # 模拟 178.8s 的 8 段阿根廷新闻分镜（含 2 段偏数据卡的票数段落 + outro）
    segments = [
        {"id": "seg00", "kind": "hook", "length": 16.0, "narration": "阿根廷众议院通过暂停2027年初选。",
         "card": {"type": "hook", "headline": "阿根廷众议院通过暂停2027年初选"}},
        {"id": "seg01", "kind": "item", "length": 28.0, "narration": "当地时间12月16日，众议院在议场表决选举改革。",
         "card": {"type": "headline", "headline": "众议院通过选举改革", "prefer_data_card": True}},
        {"id": "seg02", "kind": "item", "length": 26.0, "narration": "整体表决139票赞成，暂停初选那一章133票赞成。",
         "card": {"type": "headline", "headline": "两项票数分开统计", "force_card": True}},
        {"id": "seg03", "kind": "item", "length": 25.0, "narration": "本次只暂停2027年这一次强制性初选，并非永久取消。",
         "card": {"type": "headline", "headline": "仅暂停2027年初选"}},
        {"id": "seg04", "kind": "item", "length": 27.0, "narration": "布宜诺斯艾利斯国会宫外立面与全景回顾背景。",
         "card": {"type": "headline", "headline": "各方立场与背景"}},
        {"id": "seg05", "kind": "item", "length": 24.0, "narration": "目前尚未核到官方公报颁布文本，各方继续观察。",
         "card": {"type": "headline", "headline": "尚待官方公报确认"}},
        {"id": "seg06", "kind": "mainline", "length": 20.8, "narration": "后续流程与参议院动向仍待观察。",
         "card": {"type": "mainline", "headline": "后续观察要点"}},
        {"id": "seg07", "kind": "outro", "length": 12.0, "narration": "以上是本期快讯，下期见。",
         "card": {"type": "outro", "headline": ""}},
    ]

    plan = visuals.plan_visual_segments(segments, assets, target_media_ratio=0.65)
    assert plan["estimated_media_ratio"] >= 0.65
    assert "seg02" not in plan["assignments"]  # force_card 保留纯数据卡
    assert "seg07" not in plan["assignments"]  # outro 保留收尾卡

    # 相邻被分配素材的段不能连续重复同一文件
    assigned_order = [plan["assignments"][s["id"]]["path"]
                      for s in segments if s["id"] in plan["assignments"]]
    for a, b in zip(assigned_order, assigned_order[1:]):
        assert a != b, f"相邻段重复使用了同一素材: {a}"


def test_visual_planner_no_assets_keeps_legacy_cards():
    segs = [{"id": "seg00", "kind": "item", "length": 20.0, "narration": "普通快讯。"}]
    plan = visuals.plan_visual_segments(segs, [])
    assert plan["assignments"] == {}
    assert plan["estimated_media_ratio"] == 0.0


# ---------------------------------------------------------------------------
# 2. 照片卡 & 视频覆层渲染 + 像素/字幕净空实测 + 真实 ffmpeg 片段与运镜 MAD
# ---------------------------------------------------------------------------

def test_photo_card_and_video_clip_render_playable_and_muted(tmp_path):
    photo_p = _make_sample_photo(tmp_path / "building.jpg", (180, 120, 60), "Congress")
    vid_p = _make_sample_video_with_audio(tmp_path / "stock.mp4", duration_s=1.0)
    assert ffmpeg.has_audio_stream(vid_p) is True  # 原始素材确实带音轨

    photo_asset = {
        "path": str(photo_p), "media_type": "image", "kind": "local_building",
        "source": "Felipe Restrepo Acosta", "license": "CC BY-SA 4.0",
        "disclaimer": "非12月16日表决现场", "is_file_footage": True,
    }
    seg = {
        "id": "seg01", "kind": "item",
        "card": {"headline": "阿根廷众议院通过暂停2027年初选",
                 "sub": "整体 139 票赞成，暂停初选章 133 票赞成",
                 "lines": ["仅暂停 2027 年一次初选", "尚未核到官方公报颁布文本"]},
    }
    meta = {"show_label": "国际快讯", "title": "测试"}

    out_png = tmp_path / "seg01.png"
    hud_bottom = cards.render_photo_card(seg, meta, photo_asset, out_png)
    assert out_png.exists()
    assert hud_bottom <= cards.SUBTITLE_SAFE_Y  # 卡面文字不压底部字幕带
    with Image.open(out_png) as im:
        assert im.size == (1920, 1080)
        # 画面中心像素应体现照片暖色调，而非旧版深蓝底 (13, 27, 42)
        cx, cy = im.getpixel((1300, 540))[:2], im.getpixel((1300, 540))
        assert cy[0] > 100, f"中心像素未呈现照片内容: {cy}"

    # 渲染照片缓推 clip，实测可播 + 首末帧 MAD > 0（非静止）
    photo_clip = tmp_path / "photo_clip.mp4"
    renderer._render_clip(str(out_png), 2.0, photo_clip, fps=30, kind="photo")
    play_res = ffmpeg.verify_mp4_playable(photo_clip)
    assert play_res["ok"] is True, play_res
    assert play_res["spec"]["width"] == 1920 and play_res["spec"]["height"] == 1080

    f_start = tmp_path / "f0.png"
    f_end = tmp_path / "f1.png"
    ffmpeg.run([ffmpeg.ffmpeg_exe(), "-y", "-i", str(photo_clip), "-vf", "select=eq(n\\,0)",
                "-vframes", "1", str(f_start)])
    ffmpeg.run([ffmpeg.ffmpeg_exe(), "-y", "-sseof", "-0.1", "-i", str(photo_clip),
                "-vframes", "1", str(f_end)])
    raw0 = Image.open(f_start).convert("RGB").tobytes()
    raw1 = Image.open(f_end).convert("RGB").tobytes()
    total = sum(abs(a - b) for a, b in zip(raw0, raw1))
    mad = total / len(raw0) if raw0 else 0.0
    assert mad > 1.0, f"照片缓推片段首末帧差过低（疑似静止）: MAD={mad:.3f}"

    # 渲染视频覆层 + 循环延长 + 强制去原声
    vid_asset = {
        "path": str(vid_p), "media_type": "video", "kind": "stock_video",
        "source": "Pexels", "license": "Pexels License",
        "disclaimer": "资料画面 · 非12月16日表决现场", "is_file_footage": True, "mute": True,
    }
    overlay_png = tmp_path / "seg02_overlay.png"
    hud_bottom_v = cards.render_video_overlay(seg, meta, vid_asset, overlay_png)
    assert hud_bottom_v <= cards.SUBTITLE_SAFE_Y
    with Image.open(overlay_png) as ov:
        assert ov.mode == "RGBA" and ov.size == (1920, 1080)
        assert ov.getpixel((1300, 540))[3] == 0  # 中部透明，不挡视频主体

    vid_clip = tmp_path / "vid_clip.mp4"
    renderer._render_video_clip(str(vid_p), str(overlay_png), 2.4, vid_clip, fps=30, mute=True)
    v_res = ffmpeg.verify_mp4_playable(vid_clip)
    assert v_res["ok"] is True, v_res
    assert v_res["spec"]["width"] == 1920 and v_res["spec"]["height"] == 1080
    assert abs(v_res["spec"]["duration"] - 2.4) < 0.35
    assert ffmpeg.has_audio_stream(vid_clip) is False  # 原声已彻底去掉


# ---------------------------------------------------------------------------
# 3. MP4 损坏（moov atom not found）与原子写入拦截
# ---------------------------------------------------------------------------

def test_corrupt_mp4_missing_moov_blocked(tmp_path):
    # 生成一个不带 faststart 的普通 mp4（moov 在文件尾部），截断尾部模拟中途崩溃
    raw_mp4 = tmp_path / "no_faststart.mp4"
    r = ffmpeg.run([
        ffmpeg.ffmpeg_exe(), "-y",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=0.6",
        "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
        str(raw_mp4),
    ], timeout=120)
    assert r.returncode == 0
    broken = tmp_path / "broken_no_moov.mp4"
    broken.write_bytes(raw_mp4.read_bytes()[:256])

    res = ffmpeg.verify_mp4_playable(broken)
    assert res["ok"] is False
    assert res["has_moov_error"] is True

    probs = qc.check_mp4_integrity(broken)
    assert probs and "moov atom not found" in probs[0]

    dst = tmp_path / "final.mp4"
    with pytest.raises(RuntimeError, match="MP4 封装完整性校验失败"):
        ffmpeg.atomic_finalize_mp4(broken, dst)
    assert not dst.exists()      # 拒绝落盘，绝不留下打不开的成片
    assert not broken.exists()   # 失败临时文件已清理


# ---------------------------------------------------------------------------
# 4. QC 画面占比红线 & 资料画面免责/出处标注红线
# ---------------------------------------------------------------------------

def test_qc_visual_coverage_blocks_old_21pct_and_passes_new_74pct():
    # 旧版「国会宫」实测：178.8s 中仅 39.0s（21.8%）为照片/建筑
    tl_old = [
        {"id": "seg00", "length": 21.0},
        {"id": "seg01", "length": 39.0},
        {"id": "seg02", "length": 118.8},
    ]
    cards_old = [
        {"id": "seg00", "media_type": "card"},
        {"id": "seg01", "media_type": "photo", "is_file_footage": True,
         "disclaimer": "非12月16日表决现场", "source": "Ezarate"},
        {"id": "seg02", "media_type": "card"},
    ]
    probs_old, cov_old = qc.check_visual_coverage(tl_old, cards_old, assets_available=4, min_ratio=0.55)
    assert cov_old["media_ratio"] == pytest.approx(39.0 / 178.8, abs=1e-3)
    assert probs_old and "实拍/照片画面占比过低" in probs_old[0]

    # 新版编排：178.8s 中 132.0s（73.8%）为照片/建筑视频
    tl_new = [
        {"id": "seg00", "length": 16.0},
        {"id": "seg01", "length": 92.0},
        {"id": "seg02", "length": 40.0},
        {"id": "seg03", "length": 30.8},
    ]
    cards_new = [
        {"id": "seg00", "media_type": "card"},
        {"id": "seg01", "media_type": "photo", "is_file_footage": True,
         "disclaimer": "非12月16日表决现场", "source": "Ezarate"},
        {"id": "seg02", "media_type": "video", "is_file_footage": True,
         "disclaimer": "资料画面 · 非12月16日表决现场", "source": "Pexels"},
        {"id": "seg03", "media_type": "card"},
    ]
    probs_new, cov_new = qc.check_visual_coverage(tl_new, cards_new, assets_available=4, min_ratio=0.55)
    assert cov_new["media_ratio"] == pytest.approx(132.0 / 178.8, abs=1e-3)
    assert probs_new == []
    assert qc.check_visual_attribution(cards_new) == []

    # 资料画面缺少免责标注或出处 → QC 必拦截
    bad_attr = [{"id": "seg01", "media_type": "photo", "is_file_footage": True,
                 "disclaimer": "", "source": ""}]
    attr_probs = qc.check_visual_attribution(bad_attr)
    assert len(attr_probs) == 2


# ---------------------------------------------------------------------------
# 5. 第 64 轮报告记下的两处遗留文本边界问题
# ---------------------------------------------------------------------------

def test_round64_slang_preserves_transitive_fact_sentence():
    # 原第 64 轮遗留问题 1：「北桥修复工作破防了原定工期。」清理后不应为空
    cleaned = text_guards.clean_narration_slang("北桥修复工作破防了原定工期。")
    assert cleaned == "北桥修复工作破防了原定工期。"
    assert "破防" in cleaned
    assert "打破" not in cleaned and "突破" not in cleaned
    assert cleaned != ""

    # 纯游戏梗废句清理后仍为空串（保持旧规矩）
    assert text_guards.clean_narration_slang("整活。") == ""
    assert text_guards.clean_narration_slang("直接破防了！") == ""
    assert text_guards.clean_narration_slang("正常播报：众议院以139票赞成通过。") == "正常播报：众议院以139票赞成通过。"


def test_round64_unclosed_multiline_quote_not_merged_and_not_fabricated():
    # 原第 64 轮遗留问题 2：未闭合的多句引语不合并，也不补原文没有的收尾引号
    raw = "发言人称“第一句说明背景。第二句给出时间表。第三句补充说明。"
    parts = text_guards.split_sentences_preserve_quotes(raw)
    assert parts == [
        "发言人称“第一句说明背景。",
        "第二句给出时间表。",
        "第三句补充说明。",
    ]
    assert "”" not in "".join(parts)  # 绝不擅自补齐原文不存在的收尾引号

    # 对比：原文有成对闭合引号时，闭合引号内多句正常保持完整
    closed = "发言人称：“第一句说明背景。第二句给出时间表。”随后会议结束。"
    parts_closed = text_guards.split_sentences_preserve_quotes(closed)
    assert parts_closed == [
        "发言人称：“第一句说明背景。第二句给出时间表。”",
        "随后会议结束。",
    ]


# ---------------------------------------------------------------------------
# 6. 端到端全链集成测试（cards -> renderer -> qc，全新临时项目，不动旧成片）
# ---------------------------------------------------------------------------

def test_end_to_end_visual_pipeline_produces_playable_mp4_and_passes_qc(tmp_path, monkeypatch):
    from src import jsonio, store

    monkeypatch.setattr(store, "ROOT", tmp_path)
    pid = "ep-e2e-visual"
    pdir = store.ROOT / "projects" / pid
    (pdir / "audio").mkdir(parents=True)
    (pdir / "output").mkdir(parents=True)
    vdir = pdir / "visuals"
    vdir.mkdir(parents=True)

    p1 = _make_sample_photo(vdir / "building_a.jpg", (55, 110, 155), "Building A")
    p2 = _make_sample_photo(vdir / "building_b.jpg", (145, 95, 65), "Building B")
    v1 = _make_sample_video_with_audio(vdir / "building_clip.mp4", duration_s=1.0)
    (vdir / "manifest.json").write_text(json.dumps({
        "assets": [
            {"path": p1.name, "kind": "local_building", "source": "Photo A",
             "license": "CC BY-SA 4.0", "disclaimer": "资料画面 · 非表决现场"},
            {"path": p2.name, "kind": "local_building", "source": "Photo B",
             "license": "公有领域", "disclaimer": "资料画面 · 非表决现场"},
            {"path": v1.name, "kind": "stock_video", "source": "Pexels",
             "license": "Pexels License", "disclaimer": "资料画面 · 当地建筑外立面",
             "mute": True},
        ]
    }, ensure_ascii=False), encoding="utf-8")

    # 4 段模拟脚本（3 段正文/开场将自动铺照片/视频，1 段收尾卡）
    segs = [
        {"id": "seg00", "kind": "hook", "item_ref": 0,
         "narration": "十二月十七日国际快讯，带你看最新动态。",
         "card": {"type": "hook", "headline": "国际快讯演示", "sub": "", "badge": "", "lines": []}},
        {"id": "seg01", "kind": "item", "item_ref": 1,
         "narration": "第一条动态，议会以一百三十九票赞成通过改革方案，各方继续关注后续。",
         "card": {"type": "headline", "headline": "议会通过选举改革方案",
                  "sub": "整体表决 139 票赞成", "badge": "【主流媒体】", "lines": ["仅暂停 2027 年初选"]}},
        {"id": "seg02", "kind": "item", "item_ref": 2,
         "narration": "第二条动态，当地建筑实景作为资料画面铺底，目前尚待官方公报确认。",
         "card": {"type": "headline", "headline": "尚待官方公报文本确认",
                  "sub": "不站队不预测，只讲事实", "badge": "【官方】", "lines": ["资料画面已标注出处"]}},
        {"id": "seg03", "kind": "outro", "item_ref": 0,
         "narration": "以上是本期快讯，下期见。",
         "card": {"type": "outro", "headline": "", "sub": "", "badge": "", "lines": []}},
    ]
    jsonio.save_json({
        "title": "国际快讯 2026年12月17日",
        "meta": {"date": "2026-12-17", "show_label": "国际快讯"},
        "segments": segs,
    }, pdir / "script.json")

    # 生成与字数匹配的模拟配音 wav（确保语速检查和响度检查真实通过）
    voice_segs = []
    for s in segs:
        dur = round(max(2.0, len(s["narration"]) / 4.5), 2)
        wav = pdir / "audio" / f"{s['id']}.wav"
        r = ffmpeg.run([
            ffmpeg.ffmpeg_exe(), "-y",
            "-f", "lavfi", "-i", f"sine=frequency=320:duration={dur}",
            "-af", "volume=-18dB", "-ar", "24000", "-ac", "1", str(wav),
        ], timeout=60)
        assert r.returncode == 0
        voice_segs.append({"id": s["id"], "wav": str(wav), "duration": dur})
    jsonio.save_json({"segments": voice_segs}, pdir / "voice.json")
    jsonio.save_json({"pid": pid, "stages": {}}, pdir / "manifest.json")

    # 全链执行：cards -> renderer -> qc
    card_list = cards.render_cards(pid)
    media_types = {c["id"]: c["media_type"] for c in card_list}
    assert media_types["seg03"] == "card"
    assert sum(1 for t in media_types.values() if t in ("photo", "video")) == 3

    render_res = renderer.render(pid)
    assert render_res["media_coverage"]["media_ratio"] >= 0.70

    qc_res = qc.qc(pid)
    assert qc_res["ok"] is True, qc_res["problems"]
    assert qc_res["media_coverage"]["media_ratio"] >= 0.70
    assert ffmpeg.verify_mp4_playable(render_res["final"])["ok"] is True


def test_deferred_data_card_does_not_repeat_a_timeline_neighbor():
    assets = [
        {"path": "/tmp/a.jpg", "media_type": "image", "kind": "local_building", "tags": []},
        {"path": "/tmp/b.jpg", "media_type": "image", "kind": "local_building", "tags": []},
        {"path": "/tmp/c.jpg", "media_type": "image", "kind": "local_building", "tags": []},
    ]
    segments = [
        {"id": "s0", "kind": "item", "length": 10.0, "narration": "甲", "card": {}},
        {"id": "s1", "kind": "item", "length": 40.0, "narration": "乙",
         "card": {"prefer_data_card": True}},
        {"id": "s2", "kind": "item", "length": 10.0, "narration": "丙",
         "card": {"force_card": True}},
        {"id": "s3", "kind": "item", "length": 10.0, "narration": "丁", "card": {}},
        {"id": "s4", "kind": "item", "length": 10.0, "narration": "戊", "card": {}},
        {"id": "s5", "kind": "outro", "length": 10.0, "narration": "收", "card": {}},
    ]
    plan = visuals.plan_visual_segments(segments, assets, target_media_ratio=0.65)
    assert "s1" in plan["assignments"]
    order = [plan["assignments"][s["id"]]["path"]
             for s in segments if s["id"] in plan["assignments"]]
    for left, right in zip(order, order[1:]):
        assert left != right


def test_manual_visual_resolves_against_the_project_directory(tmp_path):
    vdir = tmp_path / "visuals"
    vdir.mkdir()
    photo = _make_sample_photo(vdir / "a.jpg", (30, 60, 90), "hall")
    segments = [{
        "id": "seg00", "kind": "item", "length": 12.0, "narration": "现场。",
        "visual": {"path": "visuals/a.jpg", "source": "馆方", "disclaimer": "资料画面",
                   "kind": "local_building"},
        "card": {"headline": "议场"},
    }]
    plan = visuals.plan_visual_segments(segments, [], base_dir=tmp_path)
    assert plan["assignments"]["seg00"]["path"] == str(photo.resolve())

    bare = tmp_path / "front.jpg"
    _make_sample_photo(bare, (90, 60, 30), "front")
    segments[0]["visual"] = {"path": "front.jpg", "source": "馆方", "disclaimer": "资料画面"}
    plan = visuals.plan_visual_segments(segments, [], base_dir=tmp_path)
    assert plan["assignments"]["seg00"]["path"] == str(bare.resolve())


def test_long_disclaimer_stays_on_the_right(tmp_path):
    photo = _make_sample_photo(tmp_path / "building.jpg", (20, 40, 70), "hall")
    asset = {
        "path": str(photo), "media_type": "image", "kind": "local_building",
        "source": "一个非常长的来源名称" * 12,
        "license": "一个非常长的许可说明" * 12,
        "disclaimer": "资料画面 · 非表决现场" * 16,
        "is_file_footage": True,
    }
    seg = {"id": "seg01", "kind": "item",
           "card": {"headline": "标题", "sub": "副题", "lines": ["要点"]}}
    layer, _bottom = cards._make_media_hud_layer(seg, {"show_label": "国际快讯"}, asset)
    xs = [x for y in range(30, 90) for x in range(800, 1920)
          if layer.getpixel((x, y))[3] > 180]
    assert xs, "长免责角标没有画出来"
    assert min(xs) > 1000, f"角标伸进了左侧标题区: x={min(xs)}"


def test_photo_card_applies_exif_orientation(tmp_path):
    src = Image.new("RGB", (400, 300), (20, 40, 80))
    px = src.load()
    for x in range(40):
        for y in range(300):
            px[x, y] = (255, 0, 0)
    exif = Image.Exif()
    exif[0x0112] = 2  # 水平翻转
    path = tmp_path / "flipped.jpg"
    src.save(path, exif=exif)
    asset = {
        "path": str(path), "media_type": "image", "kind": "local_building",
        "source": "相机", "license": "自有", "disclaimer": "资料画面",
        "is_file_footage": True,
    }
    out = tmp_path / "card.png"
    cards.render_photo_card(
        {"id": "seg01", "kind": "item", "card": {"headline": "标题"}},
        {"show_label": "国际快讯"}, asset, out)
    im = Image.open(out)
    row = [im.getpixel((x, 540))[0] for x in range(1920)]
    assert not any(v > 200 for v in row[:200])
    assert any(v > 200 for v in row[1600:])


def test_live_cut_time_is_not_counted_as_the_card_underneath():
    tl = [{"id": "seg00", "start": 0.0, "length": 100.0}]
    card_entries = [{"id": "seg00", "media_type": "card"}]
    cuts = [{"start": 0.0, "end": 70.0}]
    probs, cov = qc.check_visual_coverage(
        tl, card_entries, assets_available=4, min_ratio=0.55, live_cuts=cuts)
    assert cov["video_s"] == pytest.approx(70.0)
    assert cov["card_only_s"] == pytest.approx(30.0)
    assert cov["media_ratio"] == pytest.approx(0.7)
    assert probs == []

    photo_cards = [{"id": "seg00", "media_type": "photo", "is_file_footage": True,
                    "disclaimer": "资料画面", "source": "馆方"}]
    _probs, split = qc.check_visual_coverage(
        tl, photo_cards, assets_available=1, live_cuts=cuts)
    assert split["photo_s"] == pytest.approx(30.0)
    assert split["video_s"] == pytest.approx(70.0)

    # 只有分镜实拍、没有照片素材时，不额外套用 55% 照片占比门槛
    quiet, _cov = qc.check_visual_coverage(
        tl, card_entries, assets_available=0, live_cuts=cuts)
    assert quiet == []


def test_replaced_map_does_not_stay_pending(tmp_path, monkeypatch):
    from src import jsonio, store
    monkeypatch.setattr(store, "ROOT", tmp_path)
    pid = "ep-map-photo"
    pdir = tmp_path / "projects" / pid
    vdir = pdir / "visuals"
    vdir.mkdir(parents=True)
    _make_sample_photo(vdir / "hall.jpg", (70, 90, 110), "hall")
    jsonio.save_json({
        "seg01": {"place": "伊朗", "status": "PENDING", "alternatives": ["巴林"]},
    }, pdir / "map_confirm.json")
    jsonio.save_json({
        "title": "雷达",
        "meta": {"date": "2026-12-17", "show_label": "国际快讯"},
        "segments": [{
            "id": "seg01", "kind": "item", "narration": "伊朗称摧毁巴林雷达。",
            "card": {"type": "map", "headline": "伊朗称摧毁巴林雷达"},
            "visual": {"path": "visuals/hall.jpg", "source": "馆方",
                       "disclaimer": "资料画面", "kind": "local_building"},
        }],
    }, pdir / "script.json")
    rendered = cards.render_cards(pid)
    assert rendered[0]["media_type"] == "photo"
    mc = jsonio.load_json(pdir / "map_confirm.json")
    assert mc["seg01"]["status"] == "UNUSED"


def test_manual_photo_is_reused_so_coverage_can_pass(tmp_path):
    vdir = tmp_path / "visuals"
    vdir.mkdir()
    photo = _make_sample_photo(vdir / "a.jpg", (40, 70, 110), "hall")
    segments = [
        {"id": "s0", "kind": "hook", "length": 10.0, "narration": "开场。",
         "visual": {"path": "visuals/a.jpg", "source": "馆方", "disclaimer": "资料画面",
                    "kind": "local_building"},
         "card": {"headline": "开场"}},
        {"id": "s1", "kind": "item", "length": 30.0, "narration": "正文。",
         "card": {"headline": "正文"}},
        {"id": "s2", "kind": "item", "length": 20.0, "narration": "后续。",
         "card": {"headline": "后续"}},
        {"id": "s3", "kind": "outro", "length": 8.0, "narration": "收尾。", "card": {}},
    ]
    plan = visuals.plan_visual_segments(
        segments, [], base_dir=tmp_path, target_media_ratio=0.65)
    assert plan["asset_count"] == 1
    assert plan["assignments"]["s0"]["path"] == str(photo.resolve())
    assert "s1" in plan["assignments"] and "s2" in plan["assignments"]
    assert "s3" not in plan["assignments"]
    assert plan["estimated_media_ratio"] >= 0.65
    tl = [{"id": s["id"], "length": s["length"]} for s in segments]
    card_entries = []
    for s in segments:
        if s["id"] in plan["assignments"]:
            card_entries.append({
                "id": s["id"], "media_type": "photo", "is_file_footage": True,
                "disclaimer": "资料画面", "source": "馆方"})
        else:
            card_entries.append({"id": s["id"], "media_type": "card"})
    probs, cov = qc.check_visual_coverage(
        tl, card_entries, assets_available=plan["asset_count"], min_ratio=0.55)
    assert cov["media_ratio"] >= 0.55
    assert probs == []


def test_confirmed_map_returns_after_the_photo_is_removed(tmp_path, monkeypatch):
    from src import jsonio, store
    monkeypatch.setattr(store, "ROOT", tmp_path)
    pid = "ep-map-back"
    pdir = tmp_path / "projects" / pid
    pdir.mkdir(parents=True)
    jsonio.save_json({
        "seg01": {"place": "霍尔木兹", "status": "CONFIRMED", "chosen": "霍尔木兹",
                  "chosen_resolved": True, "confirmed_at": "2026-12-17T00:00:00"},
    }, pdir / "map_confirm.json")
    script = {"segments": [{
        "id": "seg01", "kind": "item", "narration": "伊朗称摧毁巴林雷达。",
        "card": {"type": "map", "headline": "伊朗称摧毁巴林雷达"},
    }]}
    cards._update_map_confirm(pid, script, {"seg01"})
    parked = jsonio.load_json(pdir / "map_confirm.json")
    assert parked["seg01"]["status"] == "UNUSED"
    assert parked["seg01"]["prior_status"] == "CONFIRMED"
    assert parked["seg01"]["chosen"] == "霍尔木兹"
    cards._update_map_confirm(pid, script, set())
    restored = jsonio.load_json(pdir / "map_confirm.json")
    assert restored["seg01"]["status"] == "CONFIRMED"
    assert restored["seg01"]["chosen"] == "霍尔木兹"


def test_auto_segment_does_not_copy_the_next_manual_lock(tmp_path):
    a = _make_sample_photo(tmp_path / "a.jpg", (40, 80, 120), "a")
    b = _make_sample_photo(tmp_path / "b.jpg", (120, 80, 40), "b")
    assets = [
        {"path": str(a), "media_type": "image", "kind": "local_building", "tags": ["甲"]},
        {"path": str(b), "media_type": "image", "kind": "local_building", "tags": []},
    ]
    segments = [
        {"id": "s0", "kind": "item", "length": 20.0, "narration": "甲段现场。",
         "card": {"headline": "甲"}},
        {"id": "s1", "kind": "item", "length": 20.0, "narration": "乙段。",
         "visual": {"path": a.name, "media_type": "image", "kind": "local_building",
                    "source": "馆方", "disclaimer": "资料画面"},
         "card": {"headline": "乙"}},
        {"id": "s2", "kind": "item", "length": 20.0, "narration": "丙段。",
         "card": {"headline": "丙"}},
        {"id": "s3", "kind": "outro", "length": 8.0, "narration": "收尾。", "card": {}},
    ]
    plan = visuals.plan_visual_segments(
        segments, assets, base_dir=tmp_path, target_media_ratio=0.65)
    locked = str(a.resolve())
    assert plan["assignments"]["s1"]["path"] == locked
    assert plan["assignments"]["s0"]["path"] != locked
    assert plan["assignments"]["s2"]["path"] != locked


def test_two_assets_alternate_up_to_a_later_manual_lock(tmp_path):
    a = _make_sample_photo(tmp_path / "a.jpg", (40, 80, 120), "a")
    b = _make_sample_photo(tmp_path / "b.jpg", (120, 80, 40), "b")
    assets = [
        {"path": str(a.resolve()), "media_type": "image", "kind": "local_building", "tags": []},
        {"path": str(b.resolve()), "media_type": "image", "kind": "local_building", "tags": []},
    ]
    segments = [
        {"id": "s0", "kind": "item", "length": 20.0, "narration": "甲段。", "card": {"headline": "甲"}},
        {"id": "s1", "kind": "item", "length": 20.0, "narration": "乙段。", "card": {"headline": "乙"}},
        {"id": "s2", "kind": "item", "length": 20.0, "narration": "丙段。",
         "visual": {"path": a.name, "media_type": "image", "kind": "local_building",
                    "source": "馆方", "disclaimer": "资料画面"},
         "card": {"headline": "丙"}},
        {"id": "s3", "kind": "outro", "length": 8.0, "narration": "收尾。", "card": {}},
    ]
    plan = visuals.plan_visual_segments(
        segments, assets, base_dir=tmp_path, target_media_ratio=0.65)
    locked = str(a.resolve())
    other = str(b.resolve())
    assert plan["assignments"]["s2"]["path"] == locked
    assert plan["assignments"]["s0"]["path"] == locked
    assert plan["assignments"]["s1"]["path"] == other
    order = [plan["assignments"][s["id"]]["path"]
             for s in segments if s["id"] in plan["assignments"]]
    for left, right in zip(order, order[1:]):
        assert left != right


def test_deferred_card_keeps_two_asset_alternation(tmp_path):
    a = _make_sample_photo(tmp_path / "a.jpg", (40, 80, 120), "a")
    b = _make_sample_photo(tmp_path / "b.jpg", (120, 80, 40), "b")
    assets = [
        {"path": str(a.resolve()), "media_type": "image", "kind": "local_building", "tags": []},
        {"path": str(b.resolve()), "media_type": "image", "kind": "local_building", "tags": []},
    ]
    segments = [
        {"id": "s0", "kind": "item", "length": 10.0, "narration": "甲段。", "card": {"headline": "甲"}},
        {"id": "s1", "kind": "item", "length": 40.0, "narration": "数据段。",
         "card": {"headline": "数据", "prefer_data_card": True}},
        {"id": "s2", "kind": "item", "length": 10.0, "narration": "丙段。",
         "visual": {"path": a.name, "media_type": "image", "kind": "local_building",
                    "source": "馆方", "disclaimer": "资料画面"},
         "card": {"headline": "丙"}},
        {"id": "s3", "kind": "outro", "length": 10.0, "narration": "收尾。", "card": {}},
    ]
    plan = visuals.plan_visual_segments(
        segments, assets, base_dir=tmp_path, target_media_ratio=0.65)
    locked = str(a.resolve())
    other = str(b.resolve())
    assert plan["assignments"]["s2"]["path"] == locked
    assert "s1" in plan["assignments"]
    assert plan["assignments"]["s0"]["path"] == locked
    assert plan["assignments"]["s1"]["path"] == other


def test_missing_manual_path_is_not_counted_as_media(tmp_path):
    a = _make_sample_photo(tmp_path / "a.jpg", (40, 80, 120), "a")
    b = _make_sample_photo(tmp_path / "b.jpg", (120, 80, 40), "b")
    assets = [
        {"path": str(a.resolve()), "media_type": "image", "kind": "local_building", "tags": []},
        {"path": str(b.resolve()), "media_type": "image", "kind": "local_building", "tags": []},
    ]
    segments = [
        {"id": "s0", "kind": "item", "length": 20.0, "narration": "甲段。", "card": {"headline": "甲"}},
        {"id": "s1", "kind": "item", "length": 8.0, "narration": "数据卡。",
         "visual": {"path": "missing.jpg", "media_type": "image"},
         "card": {"headline": "数据", "force_card": True}},
        {"id": "s2", "kind": "item", "length": 20.0, "narration": "丙段。",
         "visual": {"path": a.name, "media_type": "image", "kind": "local_building",
                    "source": "馆方", "disclaimer": "资料画面"},
         "card": {"headline": "丙"}},
        {"id": "s3", "kind": "outro", "length": 8.0, "narration": "收尾。", "card": {}},
    ]
    plan = visuals.plan_visual_segments(
        segments, assets, base_dir=tmp_path, target_media_ratio=0.65)
    assert "s1" not in plan["assignments"]
    assert plan["assignments"]["s2"]["path"] == str(a.resolve())
    assert plan["assignments"]["s0"]["path"] != plan["assignments"]["s2"]["path"]


def test_hook_stays_a_card_when_hook_media_is_off(tmp_path):
    a = _make_sample_photo(tmp_path / "a.jpg", (40, 80, 120), "a")
    assets = [{
        "path": str(a.resolve()), "media_type": "image",
        "kind": "local_building", "tags": [],
    }]
    segments = [
        {"id": "s0", "kind": "hook", "length": 40.0, "narration": "片头。",
         "card": {"headline": "片头", "prefer_data_card": True}},
        {"id": "s1", "kind": "item", "length": 10.0, "narration": "正文。",
         "card": {"headline": "正文"}},
        {"id": "s2", "kind": "outro", "length": 10.0, "narration": "收尾。", "card": {}},
    ]
    plan = visuals.plan_visual_segments(
        segments, assets, base_dir=tmp_path, target_media_ratio=0.65,
        allow_hook_media=False)
    assert "s0" not in plan["assignments"]
    assert plan["assignments"]["s1"]["path"] == str(a.resolve())
