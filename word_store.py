"""单个词库文件的读取、校验与保存。"""

from __future__ import annotations

import json
from pathlib import Path

from models import Sense, Word

BASE_DIR = Path(__file__).resolve().parent
WORDS_PATH = BASE_DIR / "words.json"
SUPPORTED_VERSION = 1


class WordDataError(Exception):
    """词库无法使用时抛出的错误。"""


def load_words(
    path: Path = WORDS_PATH,
    *,
    allow_empty: bool = False,
) -> tuple[list[Word], list[str]]:
    """读取词库，返回单词列表和非致命警告。

    allow_empty 为 True 时，空词库（words 为空数组）也视为合法。
    """
    if not path.exists():
        raise WordDataError(f"找不到词库文件：{path.name}")

    # 先处理文件级问题：编码、JSON 语法和顶层结构
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise WordDataError(
            "词库文件不是 UTF-8 编码，请用 UTF-8 编码重新保存 words.json。"
        ) from exc
    except json.JSONDecodeError as exc:
        raise WordDataError(
            f"JSON 格式错误：第 {exc.lineno} 行第 {exc.colno} 列，{exc.msg}"
        ) from exc
    except OSError as exc:
        raise WordDataError(f"无法读取词库文件：{exc}") from exc

    if not isinstance(raw, dict):
        raise WordDataError(
            "词库顶层必须是 JSON 对象（{ ... }），不能直接是数组。"
        )

    version = raw.get("version", 1)
    if version != SUPPORTED_VERSION:
        raise WordDataError(
            f"不支持的词库版本：{version!r}，"
            f"当前程序只支持 version = {SUPPORTED_VERSION}。"
        )

    items = raw.get("words")
    if not isinstance(items, list):
        raise WordDataError('缺少 "words" 数组，或 "words" 不是数组。')

    words: list[Word] = []
    warnings: list[str] = []
    seen: set[str] = set()

    # 单条记录出错时记录警告并继续，尽量保留可用的单词
    for index, item in enumerate(items, start=1):
        label = f"第 {index} 条"
        if not isinstance(item, dict):
            warnings.append(f"{label}不是对象，已跳过。")
            continue

        raw_word = item.get("word")
        raw_pos = item.get("pos")
        raw_meanings = item.get("meanings")

        if not isinstance(raw_word, str) or not raw_word.strip():
            warnings.append(f'{label}缺少有效的 "word"，已跳过。')
            continue
        word = raw_word.strip()

        if not isinstance(raw_pos, str) or not raw_pos.strip():
            warnings.append(f'单词 "{word}" 缺少有效的 "pos"，已跳过。')
            continue
        pos = raw_pos.strip()
        pos_parts = {part.strip() for part in pos.split("/")}
        if "v." in pos_parts:
            warnings.append(
                f'单词 "{word}" 使用了 "v."，请改为 "vt."、"vi." '
                '或 "vt./vi."。'
            )

        if not isinstance(raw_meanings, list):
            raw_meanings = []

        meanings: list[str] = []
        for raw_meaning in raw_meanings:
            if not isinstance(raw_meaning, str) or not raw_meaning.strip():
                warnings.append(f'单词 "{word}" 含有空义项，已忽略。')
                continue
            meaning = raw_meaning.strip()
            if meaning in meanings:
                warnings.append(
                    f'单词 "{word}" 的义项 "{meaning}" 重复，已去重。'
                )
                continue
            meanings.append(meaning)

        # 可选字段：逐义项词性
        senses: list[Sense] = []
        raw_senses = item.get("senses")
        if isinstance(raw_senses, list):
            for entry in raw_senses:
                if not isinstance(entry, dict):
                    warnings.append(
                        f'单词 "{word}" 的 "senses" 含有非对象条目，已忽略。'
                    )
                    continue
                sense_pos = entry.get("pos")
                sense_meaning = entry.get("meaning")
                if not isinstance(sense_pos, str) or not sense_pos.strip():
                    continue
                if not isinstance(sense_meaning, str) or not sense_meaning.strip():
                    continue
                sense = Sense(sense_pos.strip(), sense_meaning.strip())
                if sense not in senses:
                    senses.append(sense)
            for sense in senses:
                if sense.meaning not in meanings:
                    meanings.append(sense.meaning)

        if not meanings:
            warnings.append(f'单词 "{word}" 没有有效的中文义项，已跳过。')
            continue

        key = word.casefold()
        if key in seen:
            warnings.append(
                f'单词 "{word}" 重复出现，保留第一条，已跳过。'
            )
            continue
        seen.add(key)
        words.append(
            Word(
                word=word,
                pos=pos,
                meanings=tuple(meanings),
                senses=tuple(senses),
            )
        )

    if not words and not allow_empty:
        raise WordDataError(
            "词库中没有可用的单词。请至少提供一条包含 "
            '"word"、"pos"、"meanings" 的记录。'
        )

    return words, warnings


def save_words(words: list[Word], path: Path = WORDS_PATH) -> None:
    """把词库原子写回 JSON 文件。"""
    def dump_word(word: Word) -> dict:
        item: dict = {
            "word": word.word,
            "pos": word.pos,
            "meanings": list(word.meanings),
        }
        if word.senses:
            item["senses"] = [
                {"pos": sense.pos, "meaning": sense.meaning}
                for sense in word.senses
            ]
        return item

    payload = {
        "version": SUPPORTED_VERSION,
        "words": [dump_word(word) for word in words],
    }
    # 先写临时文件再替换，避免写入中断损坏词库
    temp_path = path.with_suffix(".json.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temp_path.replace(path)
    except OSError as exc:
        raise WordDataError(f"保存词库失败：{exc}") from exc
