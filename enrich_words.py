"""为词库补全高频多义词义项与情景例句。

- 义项：抓取词典中文释义，给考纲内只有 1 至 2 个义项的词补到 3 个义项
- 例句：给「高考 3500 · 缺口」词库的词各补 1 条双语例句，挖空目标词后写入句子库

数据来自有道词典接口，抓取结果缓存在 ~/.cache/english-study-ext/cache，
支持断点续跑；再次运行只补缺失的部分。

用法：
    python3 enrich_words.py --dry-run          # 只统计，不写数据
    python3 enrich_words.py                    # 补义项 + 补例句
    python3 enrich_words.py --offline          # 只用缓存，不联网
    python3 enrich_words.py --limit 30         # 小样本试跑
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import re
import shutil
import time
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

from build_extensions import (
    POS_PREFIXES,
    TAG_RE,
    clean_text,
    extract_sentences,
    fetch_raw,
    query_for,
)
from models import Sentence, Sense, Word
from sentence_store import (
    SENTENCES_PATH,
    _validate_sentence_item,
    save_sentences,
)
from word_store import save_words
from wordbook_store import load_wordbook_store

PROJECT_DIR = Path(__file__).resolve().parent
BACKUP_ROOT = PROJECT_DIR / "backups"
GAP_BOOK_PREFIX = "高考 3500"
TARGET_MEANINGS = 3  # 补到 3 个义项为止（第二、第三义项）
MAX_SENSE_LENGTH = 22

POS_LEAD_RE = re.compile(
    r"^\s*(n|vt|vi|v|adj|adv|prep|conj|pron|num|art|aux|int)\.\s*",
    re.IGNORECASE,
)
POS_MAP = {
    "n": "n.",
    "vt": "vt.",
    "vi": "vi.",
    "v": "vt./vi.",
    "adj": "adj.",
    "adv": "adv.",
    "prep": "prep.",
    "conj": "conj.",
    "pron": "pron.",
    "num": "num.",
    "art": "art.",
    "aux": "aux.",
    "int": "int.",
}
SKIP_SENSE_HINTS = ("姓氏", "人名", "地名", "女子名", "男子名")
# 词典义项里不适合高考词汇练习的专业或生僻义项，按 (单词, 义项) 跳过
SKIP_SENSES = {
    ("are", "公亩（面积单位，等于100平方米，符号为a）"),
    ("feather", "使（螺旋桨）顺流交距"),
    ("feather", "使（旋翼）周期变距"),
    ("glasshouse", "军事监狱"),
    ("knowledge", "计算机系统存储的信息"),
    ("product", "总称（商业性）音乐制品"),
    ("project", "廉租房区，公共房屋区"),
    ("transform", "变换（电流）的电压"),
    ("urban", "黑人音乐的"),
    ("valid", "计算机系统接受的，被计算机系统认为有效的"),
}


def _clean_sense(text: str) -> str:
    """去掉标签与首尾标点，压缩空白。"""
    text = TAG_RE.sub("", str(text or ""))
    text = text.replace("……", "…")
    return re.sub(r"\s+", "", text).strip("；;。，,、：:")


def _sense_key(text: str) -> str:
    """比较用的义项键：忽略标点差异。"""
    return re.sub(r"[，,、；;（）()\s]", "", text)


def extract_sense_candidates(data: dict) -> list[tuple[str, str]]:
    """从词典返回中提取 [(词性, 义项)]，按原顺序保留。"""
    pairs: list[tuple[str, str]] = []
    for item in (data.get("ec") or {}).get("word") or []:
        for trs in item.get("trs") or []:
            for tr in trs.get("tr") or []:
                raw = " ".join(str(x) for x in (tr.get("l") or {}).get("i") or [])
                raw = clean_text(raw)
                if not raw:
                    continue
                match = POS_LEAD_RE.match(raw)
                pos = POS_MAP.get(match.group(1).lower(), "") if match else ""
                body = raw[match.end():] if match else raw
                for part in re.split(r"[；;]", body):
                    meaning = _clean_sense(part)
                    if meaning:
                        pairs.append((pos, meaning))
    return pairs


def _sense_allowed(meaning: str) -> bool:
    if not (1 <= len(meaning) <= MAX_SENSE_LENGTH):
        return False
    if not re.search(r"[\u4e00-\u9fff]", meaning):
        return False
    if meaning.startswith(("【", "（", "(")):
        return False
    return not any(hint in meaning for hint in SKIP_SENSE_HINTS)


def _parts(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[，,、]", text) if part.strip()]


def _similar(left: str, right: str) -> bool:
    """两个字面近义（如「不正常的」与「反常的」）视为重复。"""
    if left == right:
        return True
    return SequenceMatcher(None, left, right).ratio() >= 0.5


def _conflicts(meaning: str, existing: list[str]) -> bool:
    """义项与已有释义重复（同词、近义或同义扩展）。"""
    candidate_parts = _parts(meaning)
    for old in existing:
        old_parts = _parts(old)
        if set(candidate_parts) & set(old_parts):
            return True
        for part in candidate_parts:
            for old_part in old_parts:
                if _similar(_sense_key(part), _sense_key(old_part)):
                    return True
    return False


def merge_senses(word: Word, candidates: list[tuple[str, str]]) -> Word | None:
    """把候选义项并入单词，返回新的 Word；没有变化时返回 None。"""
    if " " in word.word or len(word.meanings) >= TARGET_MEANINGS:
        return None
    meanings = list(word.meanings)
    pos_by_meaning = {meaning: word.pos_for(meaning) for meaning in meanings}
    remaining = TARGET_MEANINGS - len(meanings)
    added = 0
    for pos, meaning in candidates:
        if added >= remaining:
            break
        if not pos or not _sense_allowed(meaning):
            continue
        if (word.word.casefold(), meaning) in SKIP_SENSES:
            continue
        if _conflicts(meaning, meanings):
            continue
        meanings.append(meaning)
        pos_by_meaning[meaning] = pos
        added += 1
    if not added:
        return None
    if len({pos_by_meaning[m] for m in meanings}) > 1:
        senses = tuple(Sense(pos_by_meaning[m], m) for m in meanings)
        parts: list[str] = []
        for pos in pos_by_meaning.values():
            for part in pos.split("/"):
                if part not in parts:
                    parts.append(part)
        summary = "/".join(parts)
    else:
        senses = ()
        summary = word.pos
    return Word(
        word=word.word,
        pos=summary,
        meanings=tuple(meanings),
        senses=senses,
    )


def _pick_meaning(word: Word, translation: str) -> str:
    """按中文译文挑选最贴近的义项，找不到时用第一个。"""
    for meaning in word.meanings:
        core = re.split(r"[，,、]", meaning)[0].strip()
        if core and core in translation:
            return meaning
    return word.meanings[0]


def build_sentence(word: Word, data: dict) -> Sentence | None:
    """从词典例句中取一条，挖空目标词并匹配义项。"""
    if word.word.casefold() in {"a", "an", "the"}:
        return None
    for item in extract_sentences(data, must_contain=word.word, limit=8):
        english = clean_text(item.get("sentence"))
        translation = clean_text(item.get("translation"))
        form = item.get("target_form") or word.word
        if not english.endswith((".", "!", "?")) or not translation:
            continue
        if not re.search(r"[\u4e00-\u9fff]", translation):
            continue
        pattern = r"(?<![A-Za-z])" + re.escape(form) + r"(?![A-Za-z])"
        match = re.search(pattern, english, re.IGNORECASE)
        if match is None:
            continue
        sentence = english[: match.start()] + "___" + english[match.end():]
        outside = sentence.replace("___", "")
        if sentence.count("___") != 1 or "_" in outside:
            continue
        if not sentence.endswith((".", "!", "?")):
            continue
        if re.search(
            r"(?<![A-Za-z])" + re.escape(word.word) + r"(?![A-Za-z])",
            outside,
            re.IGNORECASE,
        ):
            continue
        if not re.search(r"[A-Za-z]", outside):
            continue
        return Sentence(
            word=word.word,
            sentence=sentence,
            meaning=_pick_meaning(word, translation),
            translation=translation,
        )
    return None


def _load_3500_keys() -> set[str]:
    """读取用于判定「高频」的两份 3500 词表缓存。"""
    keys: set[str] = set()
    json_path = Path("/tmp/gk3500_b.json")
    txt_path = Path("/tmp/gk3500_clean.txt")
    if json_path.is_file():
        for item in json.loads(json_path.read_text(encoding="utf-8")):
            keys.add(item["name"].casefold())
    if txt_path.is_file():
        for line in txt_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                keys.add(line.strip().casefold())
    return keys


def _remap_meaning(old_meaning: str, word: Word) -> str | None:
    """把旧句子的义项映射到当前词库中的义项。"""
    if old_meaning in word.meanings:
        return old_meaning
    for meaning in word.meanings:
        parts = [
            part.strip()
            for part in meaning.replace("，", "、").replace(",", "、").split("、")
        ]
        if old_meaning in parts or old_meaning in meaning:
            return meaning
    return None


def load_sentences_for_merge(words: list[Word], path: Path) -> list[Sentence]:
    """读取句子库，义项写法略有差异的旧句子按当前义项重映射保留。"""
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    items = raw.get("sentences") if isinstance(raw, dict) else None
    lookup = {word.word.casefold(): word for word in words}
    sentences: list[Sentence] = []
    seen: set[str] = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        sentence, error = _validate_sentence_item(item, lookup)
        if error:
            word = lookup.get(str(item.get("word", "")).casefold())
            meaning = item.get("meaning")
            if word is None or not isinstance(meaning, str):
                continue
            remapped = _remap_meaning(meaning.strip(), word)
            if not remapped:
                continue
            fixed = dict(item)
            fixed["meaning"] = remapped
            sentence, error = _validate_sentence_item(fixed, lookup)
            if error:
                continue
        key = sentence.sentence.casefold()
        if key in seen:
            continue
        seen.add(key)
        sentences.append(sentence)
    return sentences


def main() -> None:
    parser = argparse.ArgumentParser(description="补全高频多义词义项与缺口词例句")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写数据")
    parser.add_argument("--offline", action="store_true", help="只用本地缓存")
    parser.add_argument("--limit", type=int, default=0, help="最多处理多少个词")
    parser.add_argument("--workers", type=int, default=12, help="并发抓取线程数")
    args = parser.parse_args()

    store, _warnings = load_wordbook_store()
    gap_book = next(
        (book for book in store.books if book.name.startswith(GAP_BOOK_PREFIX)),
        None,
    )
    if gap_book is None:
        raise SystemExit("未找到「高考 3500 · 缺口」词库，请先运行 import_gaokao3500.py")
    high_freq = _load_3500_keys()
    all_words = store.all_words()

    sense_targets = [
        word
        for word in all_words
        if len(word.meanings) < TARGET_MEANINGS
        and (" " not in word.word)
        and (not high_freq or word.word.casefold() in high_freq)
    ]
    sentence_targets = list(gap_book.words)
    fetch_words = sorted(
        {word.word for word in sense_targets + sentence_targets},
        key=str.casefold,
    )
    if args.limit:
        fetch_words = fetch_words[: args.limit]
    print(
        f"义项目标 {len(sense_targets)} 词，例句目标 {len(sentence_targets)} 词，"
        f"需要抓取 {len(fetch_words)} 词"
    )

    started = time.time()
    data_by_word: dict[str, dict] = {}
    with cf.ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {
            executor.submit(fetch_raw, query_for(word), args.offline): word
            for word in fetch_words
        }
        for index, future in enumerate(cf.as_completed(futures), start=1):
            word = futures[future]
            try:
                data_by_word[word] = future.result()
            except Exception:
                data_by_word[word] = {}
            if index % 200 == 0:
                print(f"  已抓取 {index}/{len(fetch_words)}（{time.time() - started:.0f}s）", flush=True)

    hits = sum(1 for data in data_by_word.values() if data)
    print(f"抓取完成：{hits}/{len(fetch_words)} 个词有数据，用时 {time.time() - started:.0f}s")

    enriched: dict[str, Word] = {}
    sense_samples: list[tuple[str, tuple[str, ...]]] = []
    for word in sense_targets:
        data = data_by_word.get(word.word, {})
        if not data:
            continue
        updated = merge_senses(word, extract_sense_candidates(data))
        if updated is not None:
            enriched[word.word.casefold()] = updated
            if len(sense_samples) < 10:
                sense_samples.append((word.word, updated.meanings))
    print(f"可补充义项的词：{len(enriched)}")
    for name, meanings in sense_samples:
        print("  义项示例：", name, "→", "、".join(meanings))

    existing_sentences = load_sentences_for_merge(
        [enriched.get(word.word.casefold(), word) for word in all_words]
        if enriched
        else all_words,
        SENTENCES_PATH,
    )
    existing_keys = {item.sentence.casefold() for item in existing_sentences}
    new_sentences: list[Sentence] = []
    sentence_samples: list[Sentence] = []
    for word in sentence_targets:
        data = data_by_word.get(word.word, {})
        if not data:
            continue
        target = enriched.get(word.word.casefold(), word)
        sentence = build_sentence(target, data)
        if sentence is None:
            continue
        if sentence.sentence.casefold() in existing_keys:
            continue
        existing_keys.add(sentence.sentence.casefold())
        new_sentences.append(sentence)
        if len(sentence_samples) < 5:
            sentence_samples.append(sentence)
    print(f"可补充例句：{len(new_sentences)} 条")
    for item in sentence_samples:
        print("  例句示例：", item.word, "|", item.sentence, "|", item.translation)

    if args.dry_run:
        print("dry-run 模式，未写入数据")
        return

    # 写入前统一备份词库索引、全部词库文件与句子库
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = BACKUP_ROOT / f"enrich-{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    for name in ("wordbooks.json", "sentences.json"):
        source = PROJECT_DIR / name
        if source.is_file():
            shutil.copy2(source, backup_dir / name)
    books_dir = backup_dir / "wordbooks"
    books_dir.mkdir(exist_ok=True)
    for path in (PROJECT_DIR / "wordbooks").glob("*.json"):
        shutil.copy2(path, books_dir / path.name)

    changed_books = 0
    for book in store.books:
        updated_words = []
        touched = False
        for word in book.words:
            replacement = enriched.get(word.word.casefold())
            if replacement is not None:
                updated_words.append(replacement)
                touched = True
            else:
                updated_words.append(word)
        if touched:
            book.words = updated_words
            save_words(book.words, PROJECT_DIR / book.file)
            changed_books += 1
    print(f"已更新 {changed_books} 个词库文件")

    if new_sentences:
        save_sentences([*existing_sentences, *new_sentences])
        print(f"句子库由 {len(existing_sentences)} 条增至 {len(existing_sentences) + len(new_sentences)} 条")
    print(f"备份目录：{backup_dir}")


if __name__ == "__main__":
    main()
