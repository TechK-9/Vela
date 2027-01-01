"""高考拓展专项题型出题器：词形转换、派生词词义、短语搭配、搭配填空。

全部返回统一的 ``Question``（单选模式，``correct`` 只有一个元素，``option_pos``
留空以避免词性提示泄露形式/搭配答案）。句子和派生词均来自词典真实数据。
"""

from __future__ import annotations

import random
import re
from typing import Any

from extension_store import ExtensionStore, wf_short_label
from models import Question, Word
from sentence_store import BLANK

PREPOSITIONS = [
    "in", "on", "at", "with", "for", "of", "to", "from", "about", "over", "by",
    "into", "off", "up", "down", "out", "through", "against", "under", "without",
    "within", "upon",
]
NONFINITE_TOKENS = ["to", "doing", "do", "being", "be", "having", "done"]


def _has_whole_word(text: str, word: str) -> bool:
    return bool(
        re.search(r"(?<![A-Za-z])" + re.escape(word) + r"(?![A-Za-z])", text)
    )


def _replace_once_ci(text: str, target: str, repl: str) -> str:
    """按整词边界替换第一次出现的 target，避免把 in 挖进 anything 里。"""
    pat = re.compile(r"(?<![A-Za-z])" + re.escape(target) + r"(?![A-Za-z])", re.I)
    m = pat.search(text)
    if not m:
        return text
    return text[:m.start()] + repl + text[m.end():]


def _distinct_options(
    correct: str,
    candidates: list[str],
    count: int,
    rng: random.Random,
    fallback_pool: list[str],
) -> list[str] | None:
    """去重（忽略大小写）地抽取 count 个干扰项并与正确项打乱。"""
    seen = {correct.casefold()}
    pool: list[str] = []
    for src in (candidates, fallback_pool):
        cands = list(src)
        rng.shuffle(cands)
        for c in cands:
            if not c or not isinstance(c, str):
                continue
            k = c.casefold()
            if k in seen or k.strip() != c.strip():
                continue
            seen.add(k)
            pool.append(c)
            if len(pool) >= count:
                break
        if len(pool) >= count:
            break
    if len(pool) < count:
        return None
    opts = [correct] + pool[:count]
    rng.shuffle(opts)
    return opts


def _family_pool_for_form(entry: dict[str, Any], include_extra: bool = False) -> list[dict[str, Any]]:
    fam = entry.get("family") or []
    out = [
        m for m in fam
        if m.get("sentences") and (include_extra or m.get("tier") == "core")
    ]
    if not out and include_extra is False:
        # 允许从 extra 兜底有例句的派生词，但题目照常可用
        out = [m for m in fam if m.get("sentences")]
    return out


def build_form_question(
    target: Word,
    ext: ExtensionStore,
    rng: random.Random,
    count: int = 3,
) -> Question | None:
    """词形转换（语法填空形式）：真实例句挖空 + 括号词根提示 + 同根变形选项。

    候选来源两部分：派生词的真实例句（考 involvement/decision 等派生拼写）
    与基础词变形（wfs）在基础词例句中的真实出现（考 involving/involved 等）。
    """
    entry = ext.get(target.word)
    if not entry:
        return None
    items: list[tuple[str, str, str, str]] = []
    # (correct_form, sentence, translation, note)
    for m in _family_pool_for_form(entry):
        pos = m.get("pos", "")
        gloss = m["meanings"][0] if m.get("meanings") else ""
        note = f"{m['word']}（{pos}）{gloss}"
        for s in m["sentences"]:
            items.append((s["target_form"], s["sentence"], s.get("translation", ""), note))
    # 基础词变形例句
    wf_map = {}
    for w in entry.get("wfs") or []:
        wf_map.setdefault(w["value"].casefold(), w)
    for s in entry.get("sentences") or []:
        sent = s["sentence"]
        for m in re.finditer(r"[A-Za-z']+", sent):
            tok = m.group(0)
            wf = wf_map.get(tok.casefold())
            if wf is not None:
                label = wf_short_label(wf["name"])
                note = f"{tok} 是 {target.word} 的{label}形式"
                items.append((tok, sent, s.get("translation", ""), note))
                break  # 每句取一个变形即可

    if not items:
        return None
    correct_form, sent, trans, note = rng.choice(items)

    # 干扰候选：词根原形、其它变形、同族其它派生词
    cands: list[str] = [target.word]
    cands += [w["value"] for w in (entry.get("wfs") or [])]
    for m in entry.get("family") or []:
        if m["word"].casefold() != correct_form.casefold():
            cands.append(m["word"])
    # 额外补充常见派生后缀变形猜测（仅限本词族候选池不够时）
    n_dist = max(2, min(3, count))
    opts = _distinct_options(correct_form, cands, n_dist, rng, [])
    if opts is None:
        return None
    cloze_sent = _replace_once_ci(sent, correct_form, BLANK)
    if BLANK not in cloze_sent:
        return None
    answer_note = note
    if trans:
        answer_note += f"\n译文：{trans}"
    return Question(
        target=target,
        options=tuple(opts),
        correct=frozenset({correct_form}),
        option_pos=(),
        context_sentence=cloze_sent,
        hint_text=f"词形转换 · 用括号内单词的适当形式填空（{target.word}）",
        answer_note=answer_note,
        stem_label=target.word,
    )


def build_derived_meaning_question(
    target: Word,
    ext: ExtensionStore,
    rng: random.Random,
    count: int = 3,
    meaning_pool: list[str] | None = None,
) -> Question | None:
    """派生词词义：给同根派生词（如 involvement），选出它的中文词义。"""
    fam = ext.family(target.word, include_extra=False)
    if not fam:
        fam = ext.family(target.word, include_extra=True)
    candidates = [
        m for m in fam
        if m.get("meanings") and m["word"].casefold() != target.word.casefold()
    ]
    if not candidates:
        return None
    m = rng.choice(candidates)
    correct = m["meanings"][0]
    # 同词族其它词义优先作干扰项，其余从全库词义池补齐
    sib = [
        x["meanings"][0]
        for x in candidates
        if x["word"].casefold() != m["word"].casefold() and x.get("meanings")
    ]
    for x in fam:
        for g in x.get("meanings") or []:
            if g != correct and g not in sib:
                sib.append(g)
    opts = _distinct_options(correct, sib, count, rng, list(meaning_pool or []))
    if opts is None:
        return None
    note = f"{m['word']}（{m.get('pos', '')}）：{'；'.join(m['meanings'][:3])} · 所属词根 {ext.root_of(target.word)}"
    return Question(
        target=target,
        options=tuple(opts),
        correct=frozenset({correct}),
        option_pos=(),
        context_sentence="",
        hint_text=f"选出派生词的中文意思（词根：{target.word}）",
        answer_note=note,
        stem_label=m["word"],
    )


def build_phrase_question(
    target: Word,
    ext: ExtensionStore,
    rng: random.Random,
    count: int = 3,
    meaning_pool: list[str] | None = None,
) -> Question | None:
    """短语搭配选择：给英文短语选中文意思。"""
    phs = ext.phrases(target.word)
    if not phs:
        return None
    p = rng.choice(phs)
    correct = p["meaning"]
    other_meanings = [
        x["meaning"]
        for x in phs
        if x["meaning"] != correct
    ]
    opts = _distinct_options(correct, other_meanings, count, rng, list(meaning_pool or []))
    if opts is None:
        return None
    lines = [f"{p['text']} — {p['meaning']}"]
    if p.get("tip"):
        lines.append(f"用法：{p['tip']}")
    if p.get("sentence"):
        lines.append(f"例句：{p['sentence']}")
        if p.get("translation"):
            lines.append(p["translation"])
    return Question(
        target=target,
        options=tuple(opts),
        correct=frozenset({correct}),
        option_pos=(),
        context_sentence="",
        hint_text=f"选出英文短语的中文意思（来自词根/单词 {target.word}）",
        answer_note="\n".join(lines),
        stem_label=p["text"],
    )


def build_phrase_cloze_question(
    target: Word,
    ext: ExtensionStore,
    rng: random.Random,
    count: int = 3,
    blank_pool: list[str] | None = None,
) -> Question | None:
    """短语搭配填空：句中挖掉核心介词/考点词，选出正确词。"""
    # 优先选 blank 出现在句子中的有效条目
    phs = [
        p for p in ext.phrases(target.word)
        if p.get("blank") and _has_whole_word(p.get("sentence", ""), p["blank"])
    ]
    if not phs:
        return None
    p = rng.choice(phs)
    correct = p["blank"]
    b_low = correct.lower()
    if b_low in PREPOSITIONS:
        cands = [w for w in PREPOSITIONS if w != b_low]
        n_dist = max(2, min(3, count))
        opts = _distinct_options(correct, cands, n_dist, rng, list(blank_pool or []))
    elif b_low in NONFINITE_TOKENS:
        cands = [w for w in NONFINITE_TOKENS if w != b_low]
        n_dist = max(2, min(3, count))
        opts = _distinct_options(correct, cands, n_dist, rng, list(blank_pool or []))
    else:
        opts = _distinct_options(correct, list(blank_pool or []), count, rng, [])
    if opts is None:
        return None
    cloze_sent = _replace_once_ci(p["sentence"], correct, BLANK)
    if BLANK not in cloze_sent:
        return None
    lines = [f"{p['text']} — {p['meaning']}"]
    if p.get("tip"):
        lines.append(f"用法：{p['tip']}")
    if p.get("translation"):
        lines.append(f"译文：{p['translation']}")
    return Question(
        target=target,
        options=tuple(opts),
        correct=frozenset({correct}),
        option_pos=(),
        context_sentence=cloze_sent,
        hint_text=f"短语搭配填空 · 中文提示：{p['meaning']}",
        answer_note="\n".join(lines),
        stem_label=target.word,
    )
