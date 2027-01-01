"""情景句子库的读取、保存、校验和 AI JSON 导入。"""

import json
import re
import shutil
from pathlib import Path
from typing import Any

from models import Sentence, SentenceImportResult, Word

BASE_DIR = Path(__file__).resolve().parent
SENTENCES_PATH = BASE_DIR / "sentences.json"
SENTENCE_VERSION = 1
BLANK = "___"  # 句子中空位的固定写法


class SentenceDataError(Exception):
    """句子库无法保存时抛出的错误。"""


class SentenceInputError(Exception):
    """导入的句子文本无法解析时抛出的错误。"""


def _strip_code_fence(text: str) -> str:
    """提取 AI 回复中的第一个 JSON 代码块；没有代码块时返回原文。"""
    match = re.search(
        r"```(?:json)?\s*(.*?)```",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if match:
        return match.group(1).strip()
    return text.strip()


def _normalize_sentence(text: str) -> str:
    """折叠多余空白，保证显示和重复检查稳定。"""
    return " ".join(text.split())


def _sentence_key(text: str) -> str:
    """生成重复检查用的键：忽略大小写和空白差异。"""
    return _normalize_sentence(text).casefold()


def _display_sentence(sentence: Sentence) -> str:
    return f"{sentence.word}：{sentence.sentence}"


def _word_lookup(words: list[Word]) -> dict[str, Word]:
    """建立小写单词到词条的索引。"""
    return {word.word.casefold(): word for word in words}


def _validate_sentence_item(
    item: Any,
    lookup: dict[str, Word],
) -> tuple[Sentence | None, str | None]:
    """校验单条句子，成功时返回规范化的 Sentence，失败时返回错误说明。"""
    if not isinstance(item, dict):
        return None, "不是句子对象。"

    raw_word = item.get("word")
    if not isinstance(raw_word, str) or not raw_word.strip():
        return None, '缺少有效的 "word"。'
    raw_word = raw_word.strip()
    word = lookup.get(raw_word.casefold())
    if word is None:
        return None, f'单词 "{raw_word}" 不在词库中。'

    raw_sentence = item.get("sentence")
    if not isinstance(raw_sentence, str) or not raw_sentence.strip():
        return None, '缺少有效的 "sentence"。'
    sentence = _normalize_sentence(raw_sentence)
    # 有且只有一个空位，空位之外不能再出现下划线
    if sentence.count(BLANK) != 1:
        return None, f'句子必须包含且只包含一个 "{BLANK}" 空位。'
    outside = sentence.replace(BLANK, "")
    if "_" in outside:
        return None, "句子中不能有其他下划线空位。"
    if not re.search(r"[A-Za-z]", outside):
        return None, "句子除空位外还必须包含英文内容。"
    if sentence[-1] not in ".!?":
        return None, "句子必须以句号、感叹号或问号结尾。"
    # 答案词不能出现在句子其它位置，否则空位失去唯一性
    if re.search(
        r"\b" + re.escape(word.word) + r"\b",
        outside,
        flags=re.IGNORECASE,
    ):
        return None, "答案单词不能出现在句子其它位置。"

    raw_meaning = item.get("meaning")
    if not isinstance(raw_meaning, str) or not raw_meaning.strip():
        return None, '缺少有效的 "meaning"。'
    meaning = raw_meaning.strip()
    # 只接受词库中已有的义项，避免句子与词库释义脱节
    if meaning not in word.meanings:
        return None, (
            f'中文意思 "{meaning}" 不是单词 "{word.word}" 的义项。'
            f"可用义项：{'、'.join(word.meanings)}。"
        )

    raw_translation = item.get("translation", "")
    if raw_translation is None:
        translation = ""
    elif not isinstance(raw_translation, str):
        return None, '"translation" 必须是字符串。'
    else:
        translation = raw_translation.strip()

    return (
        Sentence(
            word=word.word,
            sentence=sentence,
            meaning=meaning,
            translation=translation,
        ),
        None,
    )


def _backup_broken_file(path: Path) -> None:
    """备份损坏的句子库，避免下次保存时直接覆盖原始内容。"""
    try:
        shutil.copy2(path, path.with_name("sentences.corrupt.json"))
    except OSError:
        pass


def load_sentences(
    words: list[Word],
    path: Path = SENTENCES_PATH,
) -> tuple[list[Sentence], list[str]]:
    """读取句子库，返回有效句子和非致命警告。

    文件不存在时返回空列表；文件损坏时先备份，再从空句子库开始。
    """
    if not path.exists():
        return [], []

    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        _backup_broken_file(path)
        return [], [f"句子库读取失败，已从空句子库开始：{exc}"]

    if not isinstance(raw, dict) or not isinstance(raw.get("sentences"), list):
        _backup_broken_file(path)
        return [], ["句子库格式不正确，已从空句子库开始。"]

    # 版本不匹配时直接报错并不加载，避免误读旧格式
    version = raw.get("version", SENTENCE_VERSION)
    if version != SENTENCE_VERSION:
        return [], [
            f"不支持的句子库版本：{version!r}，"
            f"当前只支持 version = {SENTENCE_VERSION}。"
        ]

    lookup = _word_lookup(words)
    sentences: list[Sentence] = []
    warnings: list[str] = []
    seen: set[str] = set()

    # 逐条校验；单条出错只跳过该条，不影响其它句子
    for index, item in enumerate(raw["sentences"], start=1):
        sentence, error = _validate_sentence_item(item, lookup)
        if error is not None:
            warnings.append(f"第 {index} 条句子已跳过：{error}")
            continue
        assert sentence is not None
        key = _sentence_key(sentence.sentence)
        if key in seen:
            warnings.append(
                f"第 {index} 条句子与前面的句子重复，已跳过。"
            )
            continue
        seen.add(key)
        sentences.append(sentence)

    return sentences, warnings


def save_sentences(
    sentences: list[Sentence],
    path: Path = SENTENCES_PATH,
) -> None:
    """把句子库原子写回 sentences.json。"""
    payload = {
        "version": SENTENCE_VERSION,
        "sentences": [
            {
                "word": sentence.word,
                "sentence": sentence.sentence,
                "meaning": sentence.meaning,
                "translation": sentence.translation,
            }
            for sentence in sentences
        ],
    }
    # 先写临时文件再替换，写入中断时不会破坏原句子库
    temp_path = path.with_suffix(".json.tmp")
    try:
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temp_path.replace(path)
    except OSError as exc:
        raise SentenceDataError(f"保存句子库失败：{exc}") from exc


def parse_sentence_import_text(
    text: str,
    words: list[Word],
    existing_sentences: list[Sentence],
) -> SentenceImportResult:
    """解析界面粘贴的句子 JSON，并返回分类后的导入结果。

    支持完整句子库、句子数组、单个句子对象和 Markdown JSON 代码块。
    """
    stripped = _strip_code_fence(text)
    if not stripped:
        raise SentenceInputError("请先粘贴要添加的句子。")

    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise SentenceInputError(
            f"JSON 格式错误：第 {exc.lineno} 行第 {exc.colno} 列，{exc.msg}"
        ) from exc

    # 先识别顶层结构，再统一取出待校验的句子数组
    if isinstance(payload, dict):
        if "sentences" in payload:
            version = payload.get("version", SENTENCE_VERSION)
            if version != SENTENCE_VERSION:
                raise SentenceInputError(
                    f"不支持的句子库版本：{version!r}，"
                    f"当前只支持 version = {SENTENCE_VERSION}。"
                )
            items = payload["sentences"]
            if not isinstance(items, list):
                raise SentenceInputError('"sentences" 必须是数组。')
        elif "word" in payload:
            items = [payload]
        else:
            raise SentenceInputError(
                "无法识别的内容。请粘贴完整句子库、句子数组或单个句子对象。"
            )
    elif isinstance(payload, list):
        items = payload
    else:
        raise SentenceInputError(
            "无法识别的内容。请粘贴完整句子库、句子数组或单个句子对象。"
        )

    if not items:
        raise SentenceInputError("没有可添加的句子。")

    lookup = _word_lookup(words)
    # 已有句子和本批句子分开去重，便于报告重复来源
    existing_keys = {
        _sentence_key(sentence.sentence)
        for sentence in existing_sentences
    }
    batch_keys: set[str] = set()
    added: list[Sentence] = []
    duplicates: list[str] = []
    errors: list[str] = []
    warnings: list[str] = []

    for index, item in enumerate(items, start=1):
        label = f"第 {index} 条"
        sentence, error = _validate_sentence_item(item, lookup)
        if error is not None:
            errors.append(f"{label}句子已跳过：{error}")
            continue
        assert sentence is not None

        key = _sentence_key(sentence.sentence)
        if key in existing_keys:
            duplicates.append(_display_sentence(sentence))
            continue
        if key in batch_keys:
            duplicates.append(_display_sentence(sentence))
            continue
        batch_keys.add(key)
        added.append(sentence)

    return SentenceImportResult(
        added=added,
        duplicates=duplicates,
        errors=errors,
        warnings=warnings,
    )
