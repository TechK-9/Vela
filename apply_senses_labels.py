"""把人工/AI 标注的逐义项词性写回词库。

输入是一份 TSV，每行 ``单词<TAB>词性``，词性按该词义项顺序用逗号分隔，
例如 ``handle\tn.,vt.,vt.,vt.``。义项顺序以词库文件中的 ``meanings`` 为准。

用法：
    python apply_senses_labels.py labels.tsv [--apply]
"""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

from models import Sense
from word_store import load_words, save_words

PROJECT_DIR = Path(__file__).resolve().parent
VALID_POS = {
    "n.", "vt.", "vi.", "v.", "adj.", "adv.", "prep.", "conj.",
    "pron.", "num.", "art.", "int.", "aux.", "abbr.",
}


def load_labels(path: Path) -> dict[str, list[str]]:
    labels: dict[str, list[str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        word, poses = line.split("\t")
        labels[word.strip()] = [p.strip() for p in poses.split(",") if p.strip()]
    return labels


def main() -> None:
    if len(sys.argv) < 2:
        print("用法：python apply_senses_labels.py labels.tsv [--apply]")
        return
    labels = load_labels(Path(sys.argv[1]))
    apply = "--apply" in sys.argv

    invalid = [
        (w, p) for w, poses in labels.items() for p in poses
        if p not in VALID_POS
    ]
    if invalid:
        print(f"存在无效词性 {len(invalid)} 处，例如 {invalid[:3]}")
        return

    book_files = sorted(
        p for p in [PROJECT_DIR / "words.json", *PROJECT_DIR.glob("wordbooks/*.json")]
        if p.is_file()
    )
    written = matched = 0
    problems: list[str] = []
    backups: dict[Path, list] = {}

    for path in book_files:
        words, _ = load_words(path, allow_empty=True)
        updated = []
        touched = False
        for word in words:
            poses = labels.get(word.word)
            if not poses:
                updated.append(word)
                continue
            matched += 1
            if len(poses) != len(word.meanings):
                problems.append(
                    f"{word.word}: 义项 {len(word.meanings)} 个，标注 {len(poses)} 个"
                )
                updated.append(word)
                continue
            if len(set(poses)) <= 1:
                updated.append(word)
                continue
            senses = tuple(
                Sense(pos, meaning)
                for pos, meaning in zip(poses, word.meanings)
            )
            updated.append(
                type(word)(
                    word=word.word,
                    pos=word.pos,
                    meanings=word.meanings,
                    senses=senses,
                )
            )
            written += 1
            touched = True
        if touched:
            backups[path] = words
            if apply:
                save_words(updated, path)

    print(f"标注词 {len(labels)} 个，命中 {matched} 个，可写入 senses {written} 个")
    if problems:
        print(f"义项数量不匹配 {len(problems)} 处：{problems[:5]}")
    if apply and backups:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = PROJECT_DIR / "backups" / f"senses-{stamp}"
        target.mkdir(parents=True, exist_ok=True)
        for path in backups:
            shutil.copy2(path, target / path.name)
        print(f"已备份 {len(backups)} 个词库文件到 {target}")
        print("已写回词库。")
    elif not apply:
        print("当前为预览模式，未修改词库；确认后加 --apply 执行。")


if __name__ == "__main__":
    main()
