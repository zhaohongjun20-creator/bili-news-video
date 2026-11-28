# -*- coding: utf-8 -*-
"""演示简报不进投稿。

简报原文带「勿直接发布」时，可以做片验收，不能放行、不能出上传物料、不能投稿。
卡面没有水印，演示数据发出去会变成虚构新闻。
"""
from src import store
from src.jsonio import load_json

MARKER = "勿直接发布"


def marked(text: str) -> bool:
    return MARKER in (text or "")


def reason(pid: str) -> str:
    """空串表示这份片子可以进入投稿流程。"""
    pdir = store.project_dir(pid)
    md_path = pdir / "briefing.md"
    text = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
    brief = load_json(pdir / "briefing.json") or {}
    if marked(text) or brief.get("do_not_publish"):
        return "简报带「勿直接发布」标记，演示数据不进入投稿"
    return ""
