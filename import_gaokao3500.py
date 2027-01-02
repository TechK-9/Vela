"""合并公开高考 3500 词表，生成「高考 3500 · 缺口」词库。

词库只收录当前词库中还没有的词，避免与教材单元词书重复（词库全局单词唯一）。
主表用 JSON 词表（含中文释义），补表用纯文本词表补齐主表缺失的常用词。
两份词表都是公开数据，需先自行下载：

    主表：https://raw.githubusercontent.com/RealKai42/qwerty-learner/master/public/dicts/GaoKao_3500.json
    补表：https://raw.githubusercontent.com/pluto0x0/word3500/master/3500.txt

用法：
    python import_gaokao3500.py --primary GaoKao_3500.json --fallback 3500.txt
    python import_gaokao3500.py --primary GaoKao_3500.json --fallback 3500.txt --dry-run
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from models import Sense, Word
from wordbook_store import load_wordbook_store

BOOK_NAME = "高考 3500 · 缺口"
GROUP_NAME = "高考"

# 允许的词性（与界面导入校验保持一致）
VALID_POS = {
    "n.", "vt.", "vi.", "vt./vi.", "adj.", "adv.", "prep.", "conj.",
    "pron.", "num.", "art.", "aux.", "int.", "phr.",
}

# 词性标记：兼容 a. / ad. / v. 这类旧式缩写
POS_RE = re.compile(
    r"(?<![A-Za-z])(n|vt|vi|vn|v|adj|a|adv|ad|prep|conj|pron|num|art|aux|int|pl)\s*\.",
    re.IGNORECASE,
)
POS_ALIAS = {
    "n": "n.",
    "vt": "vt.",
    "vi": "vi.",
    "vn": "vt.",
    "v": "vt./vi.",
    "adj": "adj.",
    "a": "adj.",
    "adv": "adv.",
    "ad": "adv.",
    "prep": "prep.",
    "conj": "conj.",
    "pron": "pron.",
    "num": "num.",
    "art": "art.",
    "aux": "aux.",
    "int": "int.",
    "pl": "n.",
}
NUMBERING_RE = re.compile(r"^\s*(?:[(（]\s*\d+\s*[)）]|\d+[.、)）]|[①-⑳])\s*")
NOUN_SUFFIX_RE = re.compile(r"(?:tion|sion)$", re.IGNORECASE)
MAX_MEANINGS = 6

# 词表里混入的词形对照、残缺条目与情态动词说明，按原样跳过
SKIP_NAMES = {
    "ambassador ambassadress",
    "can cant",
    "could modal",
    "criterion criteria",
    "do dont",
    "does doesnt",
    "foot feet",
    "goose geese",
    "leaf leaves",
    "life lives",
    "man men",
    "maple leaves",
    "may modal",
    "mouse mice",
    "must modal",
    "ox oxen",
    "practice e",
    "roller skatingn",
    "shall should",
    "shelf shelves",
    "spaghettiv",
    "thief thieves",
    "tooth teeth",
    "turning n",
    "wolf wolves",
    "woman women",
}
# 三词以上的多词条目至少要含一个虚词，否则视为词形罗列（如 go went gone）
FUNCTION_WORDS = {
    "a", "an", "the", "to", "of", "in", "on", "at", "for", "with",
    "and", "or", "from", "by", "up", "out", "off", "as", "into", "about",
}
# 源词表里被截断或连写的词条，按常见写法修正
RENAME_NAMES = {
    "acut": "acute",
    "beancurd": "bean curd",
    "boatrace": "boat race",
    "cassettle": "cassette",
    "commericia": "commercial",
    "gettogether": "get-together",
    "handtruck": "hand truck",
    "oclock": "o'clock",
    "shyv": "shy",
    "softdrink": "soft drink",
    "taxipayer": "taxpayer",
    "tibeta": "Tibetan",
    "tiresomev": "tiresome",
    "zipcode": "zip code",
}
TRUNCATED_RE = re.compile(r"^([a-z])\s+(?:[a-z]{1,5}\.)")


def _clean_meaning(text: str) -> str:
    """去掉序号、词性残留、方括号注释与首尾标点，压缩空白。"""
    text = NUMBERING_RE.sub("", text)
    text = re.sub(r"^\s*(?:[a-z]{1,5}\.)+", "", text)
    text = re.sub(r"【[^】]*】", "", text)
    text = re.sub(r"[（(]\s*=[^）)]*[）)]", "", text)
    text = text.replace(",", "，")
    text = text.strip(" ，,、。;；:：&")
    return re.sub(r"\s+", " ", text)


def _split_meanings(text: str) -> list[str]:
    return [
        meaning
        for meaning in (_clean_meaning(part) for part in re.split(r"[；;]", text))
        if meaning
    ]


def _parse_pairs(text: str) -> list[tuple[str, str]]:
    """把一段以词性开头的释义拆成 [(词性, 义项)]。"""
    pairs: list[tuple[str, str]] = []
    marks = list(POS_RE.finditer(text))
    if not marks:
        return [("", meaning) for meaning in _split_meanings(text)]
    for index, mark in enumerate(marks):
        pos = POS_ALIAS.get(mark.group(1).lower(), "")
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        for meaning in _split_meanings(text[mark.end():end]):
            pairs.append((pos, meaning))
    return pairs


def _load_primary(path: Path) -> dict[str, tuple[str, str]]:
    """读取 JSON 词表，返回 {小写键: (原始词条, 释义文本)}。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    out: dict[str, tuple[str, str]] = {}
    for item in data:
        name = str(item.get("name", "")).strip()
        trans = item.get("trans") or []
        if not name or not isinstance(trans, list):
            continue
        text = " ".join(part for part in trans if isinstance(part, str))
        out.setdefault(name.casefold(), (name, text))
    return out


def _load_fallback(path: Path) -> dict[str, tuple[str, str]]:
    """读取纯文本词表（词条 / 音标 / 释义三行一组）。"""
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    out: dict[str, tuple[str, str]] = {}
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        has_phonetic = (
            index + 1 < len(lines) and lines[index + 1].strip().startswith("[")
        )
        if not stripped or stripped.startswith("[") or not has_phonetic:
            index += 1
            continue
        name = stripped
        index += 2
        parts: list[str] = []
        while index < len(lines):
            current = lines[index].strip()
            nxt_has_phonetic = (
                index + 1 < len(lines)
                and lines[index + 1].strip().startswith("[")
            )
            if current and nxt_has_phonetic:
                break
            if current:
                parts.append(current)
            index += 1
        out.setdefault(name.casefold(), (name, " ".join(parts)))
    return out


def _normalize_name(name: str) -> str:
    """去除括注、等号变体与音标残留，返回可入库的词条文本。"""
    name = name.split("=")[0]
    name = re.sub(r"\s*[（(][^)）]*[)）]\s*", " ", name)
    name = name.replace("ˈ", "").replace("--", "-")
    name = re.sub(r"\s*-\s*", "-", name)
    return re.sub(r"\s+", " ", name).strip().strip("*")


def _name_allowed(name: str) -> bool:
    """过滤词形罗列、残缺词条与纯符号条目。"""
    if name.casefold() in SKIP_NAMES:
        return False
    tokens = name.split()
    if any(len(token) == 1 and token.casefold() not in ("a", "i") for token in tokens):
        return False
    if len(tokens) >= 3 and not any(
        token.casefold() in FUNCTION_WORDS for token in tokens
    ):
        return False
    return True


def _repair_entry(
    name: str, text: str, known_keys: set[str]
) -> tuple[str, str]:
    """修正被截断的词条：释义开头多出的单字母是单词末尾字母。"""
    key = name.casefold()
    if key in RENAME_NAMES:
        return RENAME_NAMES[key], text
    if match := TRUNCATED_RE.match(text):
        letter = match.group(1)
        candidate = (name + letter).casefold()
        if candidate in known_keys or key not in known_keys:
            return name + letter, text[1:].lstrip()
        # 单词本身已完整，开头的字母只是多余噪声
        return name, text[1:].lstrip()
    return name, text


def _build_word(name: str, pairs: list[tuple[str, str]]) -> Word | None:
    """把解析出的 (词性, 义项) 列表组装成 Word；无有效义项时返回 None。"""
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    is_phrase = " " in name
    fallback_pos = next((pos for pos, _ in pairs if pos in VALID_POS), "")
    for pos, meaning in pairs:
        meaning = _clean_meaning(meaning)
        if not meaning or meaning in seen:
            continue
        if is_phrase:
            pos = "phr."
        elif pos == "vt./vi." and NOUN_SUFFIX_RE.search(name):
            # 词表把少数 -tion/-sion 名词误标为 v.，按名词处理
            pos = "n."
        if pos not in VALID_POS:
            pos = fallback_pos
        if pos not in VALID_POS:
            continue
        seen.add(meaning)
        entries.append((pos, meaning))
        if len(entries) >= MAX_MEANINGS:
            break
    if not entries:
        return None

    meanings = tuple(meaning for _pos, meaning in entries)
    # 所有义项同词性时只记录整词词性，避免冗余 senses
    if len({pos for pos, _ in entries}) == 1:
        return Word(word=name, pos=entries[0][0], meanings=meanings, senses=())

    pos_parts: list[str] = []
    for pos, _meaning in entries:
        for part in pos.split("/"):
            if part not in pos_parts:
                pos_parts.append(part)
    return Word(
        word=name,
        pos="/".join(pos_parts),
        meanings=meanings,
        senses=tuple(Sense(pos, meaning) for pos, meaning in entries),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="导入高考 3500 缺口词库")
    parser.add_argument("--primary", type=Path, required=True, help="主表 JSON 路径")
    parser.add_argument("--fallback", type=Path, required=True, help="补表 txt 路径")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写入词库")
    args = parser.parse_args()

    primary = _load_primary(args.primary)
    fallback = _load_fallback(args.fallback)
    print(f"主表词条 {len(primary)} 条，补表词条 {len(fallback)} 条")

    store, _warnings = load_wordbook_store()
    existing = {word.word.casefold() for word in store.all_words()}
    if any(book.name == BOOK_NAME for book in store.books):
        raise SystemExit(f"词库「{BOOK_NAME}」已存在，如需重建请先在界面删除该词库")

    words: list[Word] = []
    skipped_existing = 0
    skipped_unparsed = 0
    skipped_samples: list[str] = []
    added_keys: set[str] = set()
    known_keys = set(primary) | set(fallback)
    for key in sorted(known_keys):
        if key in existing:
            skipped_existing += 1
            continue
        source = primary.get(key) or fallback.get(key) or ("", "")
        name = _normalize_name(source[0] or key)
        name, text = _repair_entry(name, source[1], known_keys)
        pairs = _parse_pairs(text)
        if not pairs and key in fallback:
            pairs = _parse_pairs(fallback[key][1])
        if (
            not name
            or not re.fullmatch(r"[A-Za-z][A-Za-z .'\-]*", name)
            or not _name_allowed(name)
        ):
            skipped_unparsed += 1
            if len(skipped_samples) < 10:
                skipped_samples.append(f"{key!r}（词条不合法或残缺）")
            continue
        if name.casefold() in added_keys or name.casefold() in existing:
            skipped_existing += 1
            continue
        word = _build_word(name, pairs)
        if word is None:
            skipped_unparsed += 1
            if len(skipped_samples) < 10:
                skipped_samples.append(f"{name!r}（无有效义项）")
            continue
        added_keys.add(name.casefold())
        words.append(word)

    multi_pos = sum(1 for word in words if len(word.senses) > 1)
    phrase_count = sum(1 for word in words if " " in word.word)
    average = sum(len(word.meanings) for word in words) / max(1, len(words))
    print(
        f"可新增 {len(words)} 条（多词性 {multi_pos} 条，短语 {phrase_count} 条，"
        f"平均义项 {average:.2f}）"
    )
    print(f"已存在跳过 {skipped_existing} 条，无法解析 {skipped_unparsed} 条")
    for sample in skipped_samples:
        print("  跳过：", sample)
    for word in words[:8]:
        print("  示例：", word.word, "|", word.pos, "|", "、".join(word.meanings))

    if args.dry_run:
        print("dry-run 模式，未写入词库")
        return

    book = store.create_book_with_words(BOOK_NAME, words)
    group = next((item for item in store.groups if item.name == GROUP_NAME), None)
    if group is None:
        store.create_group(GROUP_NAME, [book.id])
    else:
        store.update_group(group.id, group.name, [*group.book_ids, book.id])
    print(f"已创建词库「{book.name}」（{len(book.words)} 条），文件：{book.file}")
    print(f"已加入分组「{GROUP_NAME}」")


if __name__ == "__main__":
    main()
