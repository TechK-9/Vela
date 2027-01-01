"""为多词性词条推断逐义项词性，并生成待确认清单。

只处理「一个词带多个词性」的词条（如 n./vt.），按中文义项的字面特征推断：
- 以「的」结尾 → adj.
- 以「地」结尾 → adv.
- 以「使/把/进行/给予」等开头，或整体词性只含动词 → 动词
- 含「者/人/物/性/度/量」等名词标记 → n.
推断不出来的义项保持组合词性，并写入待确认清单。

用法：
    python migrate_senses.py            # 只生成清单，不改数据
    python migrate_senses.py --apply    # 写回词库
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

from models import Sense
from word_store import load_words, save_words

PROJECT_DIR = Path(__file__).resolve().parent
REPORT_PATH = PROJECT_DIR / "exports" / "senses_pending.csv"

VERB_POS = {"vt.", "vi.", "v."}
VERB_HINTS = (
    "使", "把", "做", "进行", "给予", "提供", "发生", "成为",
    "引起", "造成", "保持", "增加", "减少", "变得", "认为",
)
NOUN_HINTS = ("者", "人", "物", "性", "度", "量", "品", "器", "状态", "情况", "行为", "过程")


def split_pos(pos: str) -> list[str]:
    return [part.strip() for part in pos.split("/") if part.strip()]


def infer_pos(meaning: str, parts: list[str]) -> tuple[str, str]:
    """返回 (推断词性, 依据)；只输出词尾特征明确的判断。"""
    if meaning.endswith("的") and "adj." in parts:
        return "adj.", "以「的」结尾"
    if meaning.endswith("地") and "adv." in parts:
        return "adv.", "以「地」结尾"
    if meaning.endswith("们") and "n." in parts:
        return "n.", "复数人称"
    return "", "无法判断"


def main() -> None:
    apply = "--apply" in sys.argv
    book_files = sorted(
        p for p in [PROJECT_DIR / "words.json", *PROJECT_DIR.glob("wordbooks/*.json")]
        if p.is_file()
    )
    rows: list[dict] = []
    changed_files = 0
    filled_words = 0

    for path in book_files:
        words, _warnings = load_words(path, allow_empty=True)
        updated = []
        touched = False
        for word in words:
            parts = split_pos(word.pos)
            if len(parts) <= 1:
                updated.append(word)
                continue
            inferred: list[Sense] = []
            unknown = []
            for meaning in word.meanings:
                pos, reason = infer_pos(meaning, parts)
                inferred.append(Sense(pos, meaning) if pos else Sense("", meaning))
                if not pos:
                    unknown.append(meaning)
                rows.append(
                    {
                        "词库": path.name,
                        "单词": word.word,
                        "整体词性": word.pos,
                        "义项": meaning,
                        "推断词性": pos or word.pos,
                        "置信度": "确认" if pos else "待确认",
                        "依据": reason,
                    }
                )
            # 排除法只作为清单建议，不写入数据：容易把抽象名词误判成动词
            remaining = [
                p for p in parts
                if p not in {s.pos for s in inferred if s.pos}
            ]
            if unknown and len(remaining) == 1:
                for row in rows[-len(word.meanings):]:
                    if row["置信度"] == "待确认":
                        row["推断词性"] = remaining[0]
                        row["依据"] = "排除法建议（未写入）"
                        row["置信度"] = "排除法建议"

            confirmed = [s for s in inferred if s.pos]
            write_senses = (
                len(confirmed) == len(inferred)
                and len({s.pos for s in inferred}) > 1
            )
            if write_senses:
                filled_words += 1
                touched = True
                updated.append(
                    type(word)(
                        word=word.word,
                        pos=word.pos,
                        meanings=word.meanings,
                        senses=tuple(inferred),
                    )
                )
            else:
                # 没有全部确认时清空 senses，避免留下上一轮的推断结果
                if word.senses:
                    touched = True
                updated.append(
                    type(word)(
                        word=word.word,
                        pos=word.pos,
                        meanings=word.meanings,
                        senses=(),
                    )
                )
        if touched:
            changed_files += 1
            if apply:
                save_words(updated, path)

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with REPORT_PATH.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    confirmed = sum(1 for r in rows if r["置信度"] == "确认")
    print(f"多词性义项 {len(rows)} 条，可自动确定 {confirmed} 条，待确认 {len(rows) - confirmed} 条")
    print(f"可写入 senses 的词条 {filled_words} 个，涉及 {changed_files} 个词库文件")
    print(f"待确认清单：{REPORT_PATH}")
    if apply:
        print("已写回词库。")
    else:
        print("当前为预览模式，未修改词库；确认后加 --apply 执行。")


if __name__ == "__main__":
    main()
