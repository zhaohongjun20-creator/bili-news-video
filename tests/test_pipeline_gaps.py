# -*- coding: utf-8 -*-
"""产线缺口：体检字体、失败 QC 不记完成、演示简报不进投稿。"""
import argparse

import pytest

from src.jsonio import save_json


def _project(tmp_path, monkeypatch):
    from src import store
    monkeypatch.setattr(store, "ROOT", tmp_path)
    pdir = tmp_path / "projects" / "ep-999"
    for sub in ("audio", "cards", "output"):
        (pdir / sub).mkdir(parents=True)
    save_json({"pid": "ep-999", "date": "2026-11-09",
               "stages": {s: "done" for s in store.STAGES}},
              pdir / "manifest.json")
    save_json({"status": "ready", "note": "", "history": []},
              pdir / "review.json")
    final = pdir / "output" / "final.mp4"
    final.write_bytes(b"\x00" * 16)
    cover = pdir / "output" / "cover.jpg"
    cover.write_bytes(b"\x00" * 8)
    save_json({"final": str(final), "cover": str(cover),
               "duration": 100.0, "width": 1920, "height": 1080, "fps": 30.0},
              pdir / "output" / "render.json")
    save_json({"pid": "ep-999", "checked_at": store.now(), "duration": 100.0,
               "mean_volume_db": -20.0, "problems": [], "ok": True},
              pdir / "output" / "qc_report.json")
    return pdir


def test_doctor_uses_installed_cjk_font_and_does_not_crash_without_edge(monkeypatch):
    from src import fonts, preflight
    monkeypatch.setattr(fonts, "cjk_path", lambda bold=False: "/usr/share/fonts/cjk.ttc")
    monkeypatch.setattr(preflight, "_edge_tts_ok", lambda: False)
    rows = preflight.doctor()
    font = next(row for row in rows if row[1] == "中文字体")
    assert font[0] == "ok"
    assert font[2] == "/usr/share/fonts/cjk.ttc"
    assert any(row[0] == "hard" and row[1] == "edge-tts" for row in rows)
    assert not any(row[1] == "edge 音色" for row in rows)


def test_doctor_hard_fails_when_no_cjk_font_exists(monkeypatch):
    from src import fonts, preflight
    monkeypatch.setattr(fonts, "cjk_path", lambda bold=False: "")
    rows = preflight.doctor()
    font = next(row for row in rows if row[1] == "中文字体")
    assert font[0] == "hard"
    assert "DejaVu" in font[2]


def test_subtitles_filter_escapes_a_windows_font_directory():
    from src.fonts import subtitles_vf
    assert subtitles_vf(None) == "subtitles=subs.ass"
    assert subtitles_vf(r"C:\Windows\Fonts") == (
        r"subtitles=subs.ass:fontsdir=C\:/Windows/Fonts")


def test_stage_fontsdir_stays_relative_to_the_output_directory(tmp_path, monkeypatch):
    from src import fonts
    fake = tmp_path / "msyh.ttc"
    fake.write_bytes(b"font-bytes")
    monkeypatch.setattr(fonts, "cjk_path", lambda bold=False: str(fake))
    rel = fonts.stage_fontsdir(tmp_path / "output")
    staged = tmp_path / "output" / "fonts" / "msyh.ttc"
    assert rel == "fonts"
    assert staged.is_file()
    assert staged.read_bytes() == b"font-bytes"
    assert fonts.subtitles_vf(rel) == "subtitles=subs.ass:fontsdir=fonts"


def test_ass_header_uses_the_cjk_family_name():
    from src.fonts import ASS_FALLBACK_FAMILY, cjk_path, family_name
    from src.renderer import ASS_HEADER
    family = family_name(cjk_path(False))
    text = ASS_HEADER.format(w=1920, h=1080, font=family, size=54, mv=43)
    assert f"Style: News,{family}," in text
    if not cjk_path(False):
        assert family == ASS_FALLBACK_FAMILY


def test_failed_qc_is_not_marked_done(tmp_path, monkeypatch):
    from src import ffmpeg, qc, store
    pdir = _project(tmp_path, monkeypatch)
    save_json({"pid": "ep-999", "stages": {"render": "done"}}, pdir / "manifest.json")
    save_json({"total_s": 100.0, "segments": []}, pdir / "timeline.json")
    save_json({"segments": []}, pdir / "script.json")
    save_json({"segments": []}, pdir / "voice.json")
    (pdir / "output" / "subs.ass").write_text(
        "Dialogue: 0,0:00:01.00,0:00:02.00,News,,0,0,0,,测试\n",
        encoding="utf-8")
    final = pdir / "output" / "final.mp4"
    made = ffmpeg.run([
        ffmpeg.ffmpeg_exe(), "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=0.4",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=0.4",
        "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
        "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(final),
    ], timeout=60)
    assert made.returncode == 0, (made.stderr or "")[-300:]
    monkeypatch.setattr(ffmpeg, "probe_video", lambda path: {
        "duration": 100.0, "width": 1280, "height": 720, "fps": 30.0})
    monkeypatch.setattr(ffmpeg, "mean_volume_db", lambda path: -20.0)
    monkeypatch.setattr(ffmpeg, "has_audio_stream", lambda path: True)
    monkeypatch.setattr(qc, "detector_problems", lambda path: [])

    report = qc.qc("ep-999")
    assert report["ok"] is False
    assert any("分辨率" in item for item in report["problems"])
    assert store.stage_done("ep-999", "qc") is False

    monkeypatch.setattr(ffmpeg, "probe_video", lambda path: {
        "duration": 100.0, "width": 1920, "height": 1080, "fps": 30.0})
    passed = qc.qc("ep-999")
    assert passed["ok"] is True
    assert store.stage_done("ep-999", "qc") is True


def test_demo_marker_blocks_release_and_upload_materials(tmp_path, monkeypatch):
    from src import publisher, release, review
    pdir = _project(tmp_path, monkeypatch)
    assert release.reason("ep-999") == ""
    assert review.gate("ep-999") == []

    (pdir / "briefing.md").write_text(
        "【示例数据 · 演示用，非真实新闻，勿直接发布】\n", encoding="utf-8")
    assert any("勿直接发布" in item for item in review.gate("ep-999"))
    with pytest.raises(RuntimeError, match="勿直接发布"):
        publisher.prepare("ep-999")
    assert not (pdir / "output" / "upload_info.txt").exists()

    from src import production_report
    report = production_report.build("ep-999")
    assert report["blockers"] == ["勿直接发布"]
    assert report["verdict"] == "不可发布"


def test_publish_prepare_cli_refuses_a_demo_briefing(tmp_path, monkeypatch, capsys):
    import cli
    pdir = _project(tmp_path, monkeypatch)
    (pdir / "briefing.md").write_text("示例数据，勿直接发布。\n", encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        cli.cmd_publish_prepare(argparse.Namespace(pid="ep-999"))
    assert caught.value.code == 1
    captured = capsys.readouterr()
    assert "勿直接发布" in captured.err
    assert "尚未 approve" not in captured.out
    with pytest.raises(SystemExit):
        cli.cmd_approve(argparse.Namespace(pid="ep-999", note=""))
    assert "勿直接发布" in capsys.readouterr().err


def test_do_not_publish_flag_blocks_even_without_the_phrase_in_markdown(
        tmp_path, monkeypatch):
    from src import release
    pdir = _project(tmp_path, monkeypatch)
    save_json({"do_not_publish": True, "items": []}, pdir / "briefing.json")
    assert "勿直接发布" in release.reason("ep-999")


def test_ingest_records_the_demo_marker_and_missing_file_is_an_error(
        tmp_path, monkeypatch, capsys):
    import cli
    from src import ingest, store
    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setattr(ingest, "api_keys", lambda: {"zhipu": "", "pexels": ""})
    demo = tmp_path / "demo.md"
    demo.write_text(
        "# 巴尔干快讯 2026-11-09\n\n【示例数据 · 勿直接发布】\n\n"
        "1. 测试条目【官方】\n   发生了一件事。\n",
        encoding="utf-8")
    pid, brief = ingest.ingest(demo)
    assert brief["do_not_publish"] is True
    assert "勿直接发布" in (store.project_dir(pid) / "briefing.md").read_text(
        encoding="utf-8")

    plain = tmp_path / "plain.md"
    plain.write_text(
        "# 巴尔干快讯 2026-11-10\n\n1. 测试条目【官方】\n   发生了一件事。\n",
        encoding="utf-8")
    _pid, plain_brief = ingest.ingest(plain)
    assert plain_brief["do_not_publish"] is False

    with pytest.raises(SystemExit):
        cli.cmd_ingest(argparse.Namespace(
            file="briefings/grok-1109.md", date="", label=""))
    err = capsys.readouterr().err
    assert "找不到简报文件" in err
    assert "grok-1109.md" in err


def test_sample_command_prints_the_briefings_path(capsys):
    import cli
    cli.cmd_sample(None)
    out = capsys.readouterr().out
    assert "briefings/sample-示例简报-演示数据.md" in out
    assert "python cli.py ingest briefings/sample-示例简报-演示数据.md" in out
    assert "勿直接发布" in out


def test_publish_defaults_use_the_partition_id():
    from src.config import DEFAULTS
    assert DEFAULTS["publish"]["tid"] == 228
    assert "category" not in DEFAULTS["publish"]
