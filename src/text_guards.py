# -*- coding: utf-8 -*-
"""文本清理与未闭合引语分句护栏（对应第 64 轮报告两项遗留边界问题）。

1. `clean_narration_slang(text)`：
   - 清理纯游戏梗/纯口头禅句子（如 "整活。"、"直接破防了！"），剥离后无实质语义时返回空串 ""。
   - 带实质主语与宾语的事实句保留原文，不整句删空。
     「北桥修复工作破防了原定工期。」必须原样留下「破防」，不改成「打破」或「突破」。

2. `split_sentences_preserve_quotes(text)`：
   - 闭合的多句引语（原文存在成对开/闭引号，如 “……。”）可保持引语完整或按常规处理；
   - 未闭合的多句引语（原文只有开引号但一直到末尾都没有收尾引号）：
     不强行合并后续多句，也不擅自补齐原文不存在的收尾引号。
"""
from __future__ import annotations

import re

# 纯感叹/纯游戏梗词（单独成句时清理后应为空）
_STANDALONE_SLANG_RE = re.compile(
    r"(?:直接|彻底|属实|真就|简直|纯纯|疯狂)?(?:"
    r"整活|破防了?|绷不住了?|开摆|摆烂|拉满了?|上强度|硬核整活|原地起飞|纯属整活|狠狠整活"
    r")"
)

# 带实质宾语时的中性动词替换表（保留主语+宾语，绝不把整句删空）。
# 「破防」不在此表：事实句里的这个词保持原字，不改写成「打破」或「突破」。
_TRANSITIVE_SLANG_REPLACEMENTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"拉满了(?=[^\s，。！？；：、,.!?;:]{2,})"), "提高了"),
]

# 后面紧跟实质宾语的「破防」是事实句的一部分，不能当纯梗删掉，也不能换词。
_TRANSITIVE_POFANG_RE = re.compile(r"破防了?(?=[^\s，。！？；：、,.!?;:]{2,})")

_ONLY_PUNCT_RE = re.compile(r"^[\s，。！？；：、,.!?;:~—…\-·\"'“”‘’「」『』（）()【】\[\]]*$")


def clean_narration_slang(text: str) -> str:
    """清理口播中的游戏梗/网络黑话，同时避免误杀带宾语的事实句。

    返回清理后的文本；若原句去掉游戏梗后只剩标点/空白，返回空串 ""。
    带宾语的「破防」原样保留。
    """
    if not text:
        return ""
    s = text.strip()
    if not s:
        return ""

    # Step 1: 先把带宾语的「破防」挪开，避免被当成纯梗删掉，也不改写成别的动词。
    protected: list[str] = []

    def _protect(match: re.Match[str]) -> str:
        protected.append(match.group(0))
        return f"⟦POFANG{len(protected) - 1}⟧"

    s = _TRANSITIVE_POFANG_RE.sub(_protect, s)

    for pat, repl in _TRANSITIVE_SLANG_REPLACEMENTS:
        s = pat.sub(repl, s)

    # Step 2: 再剥离残余的纯游戏梗/纯口头禅短语
    s = _STANDALONE_SLANG_RE.sub("", s)

    # 清理剥离后可能产生的多余连续标点或首尾孤立逗号
    s = re.sub(r"[，、；：]{2,}", "，", s)
    s = re.sub(r"^[，、；：\s]+", "", s)
    s = re.sub(r"\s+", " ", s).strip()

    for i, original in enumerate(protected):
        s = s.replace(f"⟦POFANG{i}⟧", original)

    # Step 3: 若剥离后只剩标点或空字符，视为纯梗废句，返回空串
    if not s or _ONLY_PUNCT_RE.fullmatch(s):
        return ""
    return s


# 成对引号定义（开引号 -> 闭引号）
_QUOTE_PAIRS = {
    "“": "”",
    "「": "」",
    "『": "』",
    "‘": "’",
}
_CLOSE_QUOTES = set(_QUOTE_PAIRS.values())
_SENTENCE_ENDS = set("。！？!?")


def _find_matching_close(text: str, open_idx: int) -> int:
    """从 open_idx 处的开引号向右查找匹配的闭引号索引；找不到返回 -1。"""
    opener = text[open_idx]
    closer = _QUOTE_PAIRS[opener]
    depth = 0
    for i in range(open_idx, len(text)):
        ch = text[i]
        if ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return i
    return -1


def split_sentences_preserve_quotes(text: str) -> list[str]:
    """按句切分文本，严格遵守闭合/未闭合引号规则：

    - 当开引号在后文有对应的闭引号时：将该闭合引号区间视为整体（多句引语合并，
      不把成对引号从中间撕裂）。
    - 当开引号在全文中**没有**匹配的闭引号（未闭合多句引语）时：
      1. 不将后续多句合并成一条；
      2. 不擅自补上原文不存在的收尾引号；
      3. 按正常句末标点逐句切分，逐字保持原文。
    """
    if not text or not text.strip():
        return []

    s = text.strip()
    n = len(s)
    # 预计算哪些索引位于「已闭合引号区间」内部
    inside_closed_quote = [False] * n
    i = 0
    while i < n:
        ch = s[i]
        if ch in _QUOTE_PAIRS:
            close_idx = _find_matching_close(s, i)
            if close_idx != -1:
                for k in range(i, close_idx + 1):
                    inside_closed_quote[k] = True
                i = close_idx + 1
                continue
        i += 1

    sentences: list[str] = []
    buf: list[str] = []
    idx = 0
    while idx < n:
        ch = s[idx]
        buf.append(ch)
        if ch in _SENTENCE_ENDS and not inside_closed_quote[idx]:
            # 吸收紧跟在句末标点后的连续句末标点或闭合引号（仅限原文原本就有的字符）
            while idx + 1 < n and s[idx + 1] in _SENTENCE_ENDS:
                idx += 1
                buf.append(s[idx])
            piece = "".join(buf).strip()
            if piece:
                sentences.append(piece)
            buf = []
        elif ch in _CLOSE_QUOTES and inside_closed_quote[idx]:
            # 若闭合引号紧跟在句末标点之后（例如：他说：“第一句。第二句。”），在此断句
            if idx > 0 and s[idx - 1] in _SENTENCE_ENDS:
                # 若后面紧跟着另一个句末标点（如：“…”。”），一并带上
                if idx + 1 < n and s[idx + 1] in _SENTENCE_ENDS:
                    idx += 1
                    buf.append(s[idx])
                piece = "".join(buf).strip()
                if piece:
                    sentences.append(piece)
                buf = []
        idx += 1

    tail = "".join(buf).strip()
    if tail:
        sentences.append(tail)

    return sentences
