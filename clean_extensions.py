"""按「标准」规则清理高考拓展数据与拓展词书。

判定顺序：
1. 屈折变化与英美拼写变体一律删除（-ed/-ing/-s/比较级/最高级、-ise/-ize 等），
   这类形式由「词形转换」题型覆盖，不该作为独立单词背诵；
2. 只保留 tier == "core" 的派生词，extra 层生僻派生整条删除；
3. 基词必须带「高中」或「CET4」标签，否则整族派生不进入拓展书。

用法：
    python clean_extensions.py            # 只生成审阅报告，不改数据
    python clean_extensions.py --apply    # 备份后写回 JSON 并重建拓展词书
"""

from __future__ import annotations

import csv
import json
import shutil
import sys
import time
from pathlib import Path

from build_extensions import (
    CORE_EXAMS,
    EXTENSIONS_FILENAME,
    is_extension_book_name,
    load_wordbook_store,
    rebuild_extension_books,
)
from extension_store import EXTENSIONS_FILENAME as STORE_FILENAME
from models import Word

PROJECT_DIR = Path(__file__).resolve().parent
REPORT_PATH = PROJECT_DIR / "exports" / "extension_cleanup_report.csv"
BACKUP_ROOT = PROJECT_DIR / "backups"



def _normalize_spelling(word: str) -> str:
    """把英式拼写归一为美式，用于识别 -ise/-ize 一类拼写变体。"""
    return (
        word.replace("isation", "ization")
        .replace("ised", "ized")
        .replace("ising", "izing")
        .replace("ises", "izes")
        .replace("ise", "ize")
    )


PLURAL_SUFFIXES = ("s", "es", "ies")
COMPARATIVE_SUFFIXES = ("er", "est", "ers")
NOUN_OR_VERB = ("n.", "v.", "vt.", "vi.")
ADJ_OR_ADV = ("adj.", "adv.")


def _suffix_hit(base: str, word: str, suffix: str) -> bool:
    """判断 word 是否等于 base 加该后缀（含去 e、双写、y 变 i 三种拼写规则）。"""
    if word == base + suffix:
        return True
    if base.endswith("e") and word == base[:-1] + suffix:
        return True
    # 双写辅音，如 stop -> stopped
    if word == base + base[-1] + suffix:
        return True
    # 辅音 + y 结尾，如 carry -> carried
    if base.endswith("y") and word == base[:-1] + "i" + suffix:
        return True
    return False


def is_inflection(base: str, word: str, pos: str = "") -> bool:
    """判断 word 是否只是 base 的屈折变化或拼写变体。

    只把「复数/三单」和「比较级/最高级」视为屈折：
    explorer、defender 这类 -er 施事名词是有用派生词，保留。
    """
    b, x = base.casefold(), word.casefold()
    if b == x:
        return True
    if _normalize_spelling(b) == _normalize_spelling(x):
        return True
    if pos in NOUN_OR_VERB and not x.endswith("ics"):
        if any(_suffix_hit(b, x, suffix) for suffix in PLURAL_SUFFIXES):
            return True
    if pos in ADJ_OR_ADV:
        if any(_suffix_hit(b, x, suffix) for suffix in COMPARATIVE_SUFFIXES):
            return True
    return False


def _exam_tagged(tags) -> bool:
    return bool(set(tags or ()) & CORE_EXAMS)


def classify(entry: dict, member: dict) -> tuple[bool, str]:
    """返回 (是否保留, 原因)。"""
    base = entry.get("word", "")
    word = member.get("word", "")
    if is_inflection(base, word, member.get("pos", "")):
        return False, "屈折或拼写变体"
    if member.get("tier") != "core":
        return False, "非核心派生（extra）"
    if " " in base or "-" in base:
        return False, "基词是短语或专名"
    if not (
        _exam_tagged(entry.get("exam_types"))
        or "高中" in (member.get("exam_types") or [])
    ):
        return False, "基词与派生词均不在考试范围"
    return True, "保留"


def build_entries(raw_entries: dict) -> tuple[dict, list[dict]]:
    """返回清理后的 entries 与逐条判定记录。"""
    cleaned: dict[str, dict] = {}
    rows: list[dict] = []
    for key, entry in raw_entries.items():
        kept = []
        for member in entry.get("family") or []:
            keep, reason = classify(entry, member)
            rows.append(
                {
                    "基词": entry.get("word", ""),
                    "派生词": member.get("word", ""),
                    "词性": member.get("pos", ""),
                    "首要义项": (member.get("meanings") or [""])[0],
                    "层级": member.get("tier", ""),
                    "判定": "保留" if keep else "删除",
                    "原因": reason,
                }
            )
            if keep:
                kept.append(member)
        new_entry = dict(entry)
        new_entry["family"] = kept
        cleaned[key] = new_entry
    return cleaned, rows


def collect_extension_words(entries: dict) -> list[Word]:
    """把保留下来的派生词整理为拓展词书要用的 Word 列表。"""
    store, _ = load_wordbook_store(PROJECT_DIR)
    base_keys = {
        word.word.casefold()
        for book in store.books
        if not is_extension_book_name(book.name)
        for word in book.words
    }
    words: list[Word] = []
    seen: set[str] = set()
    for entry in entries.values():
        for member in entry.get("family") or []:
            key = member["word"].casefold()
            if key in seen or key in base_keys:
                continue
            seen.add(key)
            words.append(
                Word(
                    member["word"],
                    member.get("pos", ""),
                    tuple(member.get("meanings") or ()),
                )
            )
    return words


def backup_files() -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = BACKUP_ROOT / f"ext-cleanup-{stamp}"
    target.mkdir(parents=True, exist_ok=True)
    ext = PROJECT_DIR / EXTENSIONS_FILENAME
    if ext.is_file():
        shutil.copy2(ext, target / EXTENSIONS_FILENAME)
    for name in ("wordbooks.json",):
        src = PROJECT_DIR / name
        if src.is_file():
            shutil.copy2(src, target / name)
    books = PROJECT_DIR / "wordbooks"
    if books.is_dir():
        shutil.copytree(books, target / "wordbooks", dirs_exist_ok=True)
    return target


def main() -> None:
    apply = "--apply" in sys.argv
    ext_path = PROJECT_DIR / EXTENSIONS_FILENAME
    if not ext_path.is_file():
        print(f"未找到 {EXTENSIONS_FILENAME}，请先运行 build_extensions.py")
        return

    raw = json.loads(ext_path.read_text(encoding="utf-8-sig"))
    raw_entries = raw.get("entries") or {}
    cleaned, rows = build_entries(raw_entries)

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with REPORT_PATH.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    kept = sum(1 for r in rows if r["判定"] == "保留")
    dropped = len(rows) - kept
    families = len({r["基词"] for r in rows if r["判定"] == "保留"})
    reasons: dict[str, int] = {}
    for r in rows:
        if r["判定"] == "删除":
            reasons[r["原因"]] = reasons.get(r["原因"], 0) + 1

    print(f"原始派生条目 {len(rows)}，保留 {kept}，删除 {dropped}（涉及 {families} 个词族）")
    for reason, count in sorted(reasons.items(), key=lambda kv: -kv[1]):
        print(f"  删除原因 · {reason}: {count}")
    print(f"审阅报告：{REPORT_PATH}")

    if not apply:
        print("当前为预览模式，未修改任何数据；确认后加 --apply 执行。")
        return

    backup = backup_files()
    print(f"已备份到 {backup}")

    payload = {"version": raw.get("version", 1), "entries": cleaned}
    tmp = ext_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(ext_path)
    print(f"已写入 {ext_path}")

    words = collect_extension_words(cleaned)
    rebuild_extension_books(PROJECT_DIR, cleaned, words)
    store, warns = load_wordbook_store(PROJECT_DIR)
    keys = [w.word.casefold() for book in store.books for w in book.words]
    if warns or len(keys) != len(set(keys)):
        print(f"重建后校验异常：warnings={warns[:2]}")
    ext_books = [b for b in store.books if is_extension_book_name(b.name)]
    print(
        f"已重建 {len(ext_books)} 本拓展词书，共 {sum(len(b.words) for b in ext_books)} 个词；"
        f"请重启应用加载新数据。"
    )


if __name__ == "__main__":
    main()
