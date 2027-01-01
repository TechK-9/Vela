"""Vela 词帆 英语单词学习程序的入口。

包含词库读取与导入校验、错题本统计、加权出题和全部 Flet 界面。
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import shutil
import subprocess
from collections.abc import Iterable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import flet as ft

from models import (
    ClozeQuestion,
    ImportResult,
    Question,
    Sentence,
    SentenceImportResult,
    Sense,
    Word,
    WordBook,
    WordGroup,
)
from sentence_quiz import build_cloze
from extension_store import ExtensionStore, wf_short_label
import extension_quiz as extq
from app_paths import data_dir
from settings_store import SettingsStore
from sentence_store import (
    BLANK,
    SentenceDataError,
    SentenceInputError,
    load_sentences,
    parse_sentence_import_text,
    save_sentences,
)
from word_store import SUPPORTED_VERSION, WordDataError
from wordbook_store import (
    WordbookDataError,
    WordbookInputError,
    WordbookStore,
    load_wordbook_store,
)

# 错题本数据文件与程序放在同一目录，便于整体拷贝和备份
BASE_DIR = Path(__file__).resolve().parent
STATS_PATH = BASE_DIR / "wrong_book.json"
APP_TITLE = "Vela 词帆"
ASSETS_DIR = BASE_DIR / "assets"

CONTENT_WIDTH = 820  # 主内容区宽度，避免大屏上行过长

# 高考拓展专项题型（全部为单选题型）
EXT_QUESTION_TYPES = ("form", "derived_meaning", "phrase", "phrase_cloze")

# 界面导入词汇时允许的词性缩写
ALLOWED_POS = {
    "n.",
    "vt.",
    "vi.",
    "adj.",
    "adv.",
    "prep.",
    "conj.",
    "pron.",
    "num.",
    "art.",
    "aux.",
    "int.",
    "phr.",
}

# 义项中不允许出现的序号（1. / (1) / ①）和词性前缀（vt. 等）
NUMBERING_RE = re.compile(
    r"^\s*(?:[(（]\s*\d+\s*[)）]|\d+[.、)）]|[①-⑳])\s*"
)
POS_PREFIX_RE = re.compile(
    r"^\s*(?:n\.|vt\.|vi\.|adj\.|adv\.|prep\.|conj\.|pron\.|"
    r"num\.|art\.|aux\.|int\.|phr\.)\s*"
)

# 界面配色（蓝色主题；历史常量名沿用 PINK 前缀）
BG = "#F4F8FC"
CARD = "#FFFFFF"
INK = "#1E2A3B"
MUTED = "#6E7F95"
PINK = "#2F7CF6"
PINK_DARK = "#1E5BC6"
PINK_HOVER = "#E4EEFE"
PINK_SOFT = "#EAF2FF"
BORDER = "#D9E5F5"
GREEN = "#2E9E6B"
GREEN_SOFT = "#EAF8F1"
RED = "#D6455D"
RED_SOFT = "#FDEBEE"
AMBER = "#B7791F"
AMBER_SOFT = "#FDF4E4"
NEUTRAL_BG = "#F1F5FA"


def _card_shadow() -> ft.BoxShadow:
    """卡片柔和悬浮阴影（偏冷蓝调，减少生硬边框感）。"""
    return ft.BoxShadow(
        blur_radius=20,
        spread_radius=0,
        color=ft.Colors.with_opacity(0.07, "#1E3A6B"),
        offset=ft.Offset(0, 6),
    )


def _ease(ms: int = 150) -> ft.Animation:
    """统一的缓出过渡，让选中/变色更顺滑。"""
    return ft.Animation(ms, ft.AnimationCurve.EASE_OUT)

# 艾宾浩斯复习间隔（天）：答对进入下一阶段，答错回到第 0 阶段并在当天复习
SRS_INTERVALS = (1, 2, 4, 7, 15, 30, 60)
STATS_VERSION = 3


class WordInputError(Exception):
    """导入文本无法解析时抛出的错误。"""


def _strip_code_fence(text: str) -> str:
    """从 AI 回复中提取第一个 JSON 代码块；没有代码块时返回原文。"""
    match = re.search(
        r"```(?:json)?\s*(.*?)```",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if match:
        return match.group(1).strip()
    return text.strip()


def _validate_import_pos(pos: str) -> tuple[str | None, str]:
    """校验并规范化粘贴内容中的词性，返回 (词性, 错误说明)。"""
    parts = [part.strip() for part in pos.split("/") if part.strip()]
    if not parts:
        return None, "pos 不能为空。"
    if "v." in parts:
        return None, (
            '动词请使用 "vt." 或 "vi."，两者都可写 "vt./vi."，'
            '不要使用 "v."。'
        )
    unknown = [part for part in parts if part not in ALLOWED_POS]
    if unknown:
        return None, (
            f'不支持词性 "{unknown[0]}"。可用值：'
            "n. / vt. / vi. / adj. / adv. / prep. / conj. / pron. / "
            "num. / art. / aux. / int. / phr."
        )

    normalized: list[str] = []
    for part in parts:
        if part not in normalized:
            normalized.append(part)
    return "/".join(normalized), ""


def parse_import_text(text: str, existing_words: list[Word]) -> ImportResult:
    """解析并校验从界面粘贴的词汇 JSON。"""
    stripped = _strip_code_fence(text)
    if not stripped:
        raise WordInputError("请先粘贴要添加的词汇。")

    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise WordInputError(
            f"JSON 格式错误：第 {exc.lineno} 行第 {exc.colno} 列，{exc.msg}"
        ) from exc

    # 兼容完整词库、单词数组和单个单词对象三种输入
    if isinstance(payload, dict):
        if "words" in payload:
            version = payload.get("version", 1)
            if version != SUPPORTED_VERSION:
                raise WordInputError(
                    f"不支持的词库版本：{version!r}，"
                    f"当前只支持 version = {SUPPORTED_VERSION}。"
                )
            items = payload["words"]
            if not isinstance(items, list):
                raise WordInputError('"words" 必须是数组。')
        elif "word" in payload:
            items = [payload]
        else:
            raise WordInputError(
                "无法识别的内容。请粘贴完整词库、单词数组或单个单词对象。"
            )
    elif isinstance(payload, list):
        items = payload
    else:
        raise WordInputError(
            "无法识别的内容。请粘贴完整词库、单词数组或单个单词对象。"
        )

    if not items:
        raise WordInputError("没有可添加的单词。")

    existing_keys = {word.word.casefold() for word in existing_words}
    batch_keys: set[str] = set()
    added: list[Word] = []
    duplicates: list[str] = []
    errors: list[str] = []
    warnings: list[str] = []

    # 逐条校验；重复、错误和提示分别收集，最后统一展示
    for index, item in enumerate(items, start=1):
        label = f"第 {index} 条"
        if not isinstance(item, dict):
            errors.append(f"{label}不是单词对象，已跳过。")
            continue

        raw_word = item.get("word")
        if not isinstance(raw_word, str) or not raw_word.strip():
            errors.append(f'{label}缺少有效的 "word"，已跳过。')
            continue
        word = raw_word.strip()

        # 词库中已存在时优先报告重复，不再校验粘贴内容
        key = word.casefold()
        if key in existing_keys:
            duplicates.append(word)
            continue

        raw_pos = item.get("pos")
        if not isinstance(raw_pos, str) or not raw_pos.strip():
            errors.append(f'单词 "{word}" 缺少有效的 "pos"，已跳过。')
            continue
        pos, pos_error = _validate_import_pos(raw_pos.strip())
        if pos_error:
            errors.append(f'单词 "{word}" 的 pos 无效，已跳过：{pos_error}')
            continue
        assert pos is not None

        raw_meanings = item.get("meanings")
        if not isinstance(raw_meanings, list):
            errors.append(f'单词 "{word}" 的 "meanings" 必须是数组，已跳过。')
            continue

        meanings: list[str] = []
        invalid_meaning = False
        for raw_meaning in raw_meanings:
            if not isinstance(raw_meaning, str) or not raw_meaning.strip():
                warnings.append(f'单词 "{word}" 含有空义项，已忽略。')
                continue
            meaning = raw_meaning.strip()
            if (
                NUMBERING_RE.match(meaning)
                or POS_PREFIX_RE.match(meaning)
                or "；" in meaning
                or ";" in meaning
            ):
                errors.append(
                    f'单词 "{word}" 的义项 "{meaning}" 不符合格式'
                    "（不要包含序号、词性前缀或分号），已跳过该单词。"
                )
                invalid_meaning = True
                break
            if meaning in meanings:
                warnings.append(f'单词 "{word}" 的义项 "{meaning}" 重复，已去重。')
                continue
            meanings.append(meaning)
        if invalid_meaning:
            continue
        if not meanings:
            errors.append(f'单词 "{word}" 没有有效的中文义项，已跳过。')
            continue

        if key in batch_keys:
            duplicates.append(word)
            continue
        batch_keys.add(key)

        # 可选字段：逐义项词性
        senses: list[Sense] = []
        raw_senses = item.get("senses")
        if isinstance(raw_senses, list):
            for entry in raw_senses:
                if not isinstance(entry, dict):
                    continue
                sense_pos_raw = entry.get("pos")
                sense_meaning = entry.get("meaning")
                if not isinstance(sense_pos_raw, str) or not isinstance(sense_meaning, str):
                    continue
                sense_pos, sense_error = _validate_import_pos(sense_pos_raw.strip())
                sense_meaning = sense_meaning.strip()
                if sense_error or not sense_meaning:
                    warnings.append(
                        f'单词 "{word}" 有义项的词性无效，已忽略该条义项词性。'
                    )
                    continue
                assert sense_pos is not None
                sense = Sense(sense_pos, sense_meaning)
                if sense.meaning not in meanings:
                    meanings.append(sense.meaning)
                if sense not in senses:
                    senses.append(sense)
            if len({sense.pos for sense in senses}) <= 1:
                senses = []

        added.append(
            Word(
                word=word,
                pos=pos,
                meanings=tuple(meanings),
                senses=tuple(senses),
            )
        )

    return ImportResult(
        added=added,
        duplicates=duplicates,
        errors=errors,
        warnings=warnings,
    )


class StatsStore:
    """错题本：按单词记录作答、全对和义项漏选次数。"""

    def __init__(self, path: Path = STATS_PATH):
        self.path = path
        self.records: dict[str, dict[str, Any]] = {}
        self.warning = ""
        self._load()

    def _load(self) -> None:
        """读取错题本；坏数据会先备份，再从空记录开始。"""
        if not self.path.exists():
            return

        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            self._backup_broken_file()
            self.warning = f"错题本读取失败，已从空记录开始：{exc}"
            return

        if not isinstance(raw, dict) or not isinstance(raw.get("words"), dict):
            self._backup_broken_file()
            self.warning = "错题本格式不正确，已从空记录开始。"
            return

        # 跳过结构不合法的记录，避免把坏数据带进统计
        for key, value in raw["words"].items():
            if not isinstance(key, str) or not isinstance(value, dict):
                continue
            attempts = value.get("attempts", 0)
            correct = value.get("correct", 0)
            if not (
                isinstance(attempts, int)
                and isinstance(correct, int)
                and attempts >= 0
                and 0 <= correct <= attempts
            ):
                continue

            missed: dict[str, int] = {}
            raw_missed = value.get("missed", {})
            if isinstance(raw_missed, dict):
                for meaning, count in raw_missed.items():
                    if (
                        isinstance(meaning, str)
                        and isinstance(count, int)
                        and count > 0
                    ):
                        missed[meaning] = count

            raw_level = value.get("level", 0)
            level = (
                min(raw_level, len(SRS_INTERVALS))
                if isinstance(raw_level, int) and raw_level >= 0
                else 0
            )
            raw_due = value.get("due", "")
            due = ""
            if isinstance(raw_due, str) and raw_due.strip():
                candidate = raw_due.strip()
                try:
                    date.fromisoformat(candidate)
                except ValueError:
                    due = ""
                else:
                    due = candidate

            self.records[key.casefold()] = {
                "attempts": attempts,
                "correct": correct,
                "missed": missed,
                "level": level,
                "due": due,
            }

    def _backup_broken_file(self) -> None:
        try:
            shutil.copy2(self.path, self.path.with_name("wrong_book.corrupt.json"))
        except OSError:
            pass

    def record(
        self,
        word: str,
        is_correct: bool,
        missed_meanings: Iterable[str] = (),
        *,
        update_srs: bool = True,
    ) -> None:
        """记录一次作答；missed_meanings 中的义项各累加一次漏选。

        update_srs=False 时只累计作答/全对/漏选，不改变复习阶段与日期，
        用于精通档错词回炉：轮内首答决定 SRS 升降，回炉只决定能否出循环。
        """
        key = word.casefold()
        record = self.records.setdefault(
            key,
            {
                "attempts": 0,
                "correct": 0,
                "missed": {},
                "level": 0,
                "due": "",
            },
        )
        record.setdefault("missed", {})
        record.setdefault("level", 0)
        record.setdefault("due", "")
        record["attempts"] += 1
        if is_correct:
            record["correct"] += 1
        for meaning in missed_meanings:
            record["missed"][meaning] = record["missed"].get(meaning, 0) + 1

        # 艾宾浩斯间隔：答对升一级，答错回到第 0 级并安排今日复习
        if update_srs:
            today = date.today()
            if is_correct:
                level = min(
                    int(record.get("level", 0)) + 1, len(SRS_INTERVALS)
                )
                record["level"] = level
                record["due"] = (
                    today + timedelta(days=SRS_INTERVALS[level - 1])
                ).isoformat()
            else:
                record["level"] = 0
                record["due"] = today.isoformat()
        self._save()

    def reset(self, word: str) -> None:
        """删除单个单词的作答记录。"""
        self.records.pop(word.casefold(), None)
        self._save()

    def remove_many(self, words: Iterable[str]) -> None:
        """批量删除单词记录；只有确实删除了内容才写文件。"""
        removed = False
        for word in words:
            if self.records.pop(word.casefold(), None) is not None:
                removed = True
        if removed:
            self._save()

    def rename_word(self, old_word: str, new_word: str) -> None:
        """单词拼写改变时，把作答记录迁移到新单词键下。"""
        old_key = old_word.casefold()
        new_key = new_word.casefold()
        if old_key == new_key:
            return
        old_record = self.records.pop(old_key, None)
        if old_record is None:
            return
        existing = self.records.get(new_key)
        if existing is None:
            self.records[new_key] = old_record
        else:
            existing["attempts"] = existing.get("attempts", 0) + old_record.get(
                "attempts", 0
            )
            existing["correct"] = existing.get("correct", 0) + old_record.get(
                "correct", 0
            )
            missed = existing.setdefault("missed", {})
            for meaning, count in old_record.get("missed", {}).items():
                missed[meaning] = missed.get(meaning, 0) + count
            existing["level"] = max(
                int(existing.get("level", 0)),
                int(old_record.get("level", 0)),
            )
            old_due = old_record.get("due", "")
            current_due = existing.get("due", "")
            if old_due and (not current_due or old_due < current_due):
                existing["due"] = old_due
        self._save()

    def _save(self) -> None:
        payload = {"version": STATS_VERSION, "words": self.records}
        # 同样使用临时文件替换，失败时只记录警告而不中断答题
        temp_path = self.path.with_suffix(".json.tmp")
        try:
            temp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            temp_path.replace(self.path)
            self.warning = ""
        except OSError as exc:
            self.warning = f"错题本保存失败：{exc}"


def word_weight(record: dict[str, Any] | None) -> float:
    """正确率越低权重越高；未练习过的单词使用中等偏上的权重。"""
    if not record or record.get("attempts", 0) <= 0:
        return 2.0
    # 权重范围 1.0（全对）到 3.0（全错）
    attempts = record["attempts"]
    correct = min(record.get("correct", 0), attempts)
    accuracy = correct / attempts
    return 1.0 + 2.0 * (1.0 - accuracy)


def is_wrong_record(record: dict[str, Any] | None) -> bool:
    """至少答错过一次才算错题。"""
    if not record:
        return False
    attempts = record.get("attempts", 0)
    return attempts > 0 and record.get("correct", 0) < attempts


def is_due_record(
    record: dict[str, Any] | None,
    today: date | None = None,
) -> bool:
    """是否到了复习日期；旧版本没有 due 字段的已练习记录视为今日待复习。"""
    if not record or record.get("attempts", 0) <= 0:
        return False
    due = record.get("due", "")
    if not isinstance(due, str) or not due:
        return True
    try:
        due_date = date.fromisoformat(due)
    except ValueError:
        return True
    return due_date <= (today or date.today())


def mastery_level(record: dict[str, Any] | None) -> str:
    """按作答次数和正确率划分掌握度：new / unfamiliar / fuzzy / mastered。"""
    if not record or record.get("attempts", 0) <= 0:
        return "new"
    attempts = record["attempts"]
    correct = min(record.get("correct", 0), attempts)
    accuracy = correct / attempts
    if attempts >= 2 and accuracy >= 0.8:
        return "mastered"
    if accuracy < 0.5:
        return "unfamiliar"
    return "fuzzy"


def build_listening_question(
    target: Word,
    words: list[Word],
    rng: random.Random,
    *,
    count: int = 3,
) -> Question | None:
    """生成听音选词题：正确单词 + 最多 count 个其它单词作为选项。"""
    pool = [
        word
        for word in words
        if word.word.casefold() != target.word.casefold()
    ]
    if not pool:
        return None
    rng.shuffle(pool)
    picked = [target] + pool[:count]
    rng.shuffle(picked)
    return Question(
        target=target,
        options=tuple(word.word for word in picked),
        correct=frozenset({target.word}),
        option_pos=tuple(word.pos for word in picked),
    )


def pick_target(
    words: list[Word],
    records: dict[str, dict[str, Any]],
    rng: random.Random,
    previous_word: str | None = None,
    only_wrong: bool = False,
    difficulty: str = "standard",
) -> Word | None:
    """按难度偏置加权抽取检测词；只练错题时排除没有答错过的单词。"""
    candidates = list(words)
    # 只练错题模式下，过滤掉从未答错的单词
    if only_wrong:
        candidates = [
            word
            for word in candidates
            if is_wrong_record(records.get(word.word.casefold()))
        ]
    if not candidates:
        return None

    # 尽量避免连续抽到同一个单词；只有一个候选时允许重复
    without_previous = [
        word for word in candidates if word.word != previous_word
    ]
    if without_previous:
        candidates = without_previous

    weights = [
        _difficulty_weight(
            records.get(word.word.casefold()), word, difficulty
        )
        for word in candidates
    ]
    return rng.choices(candidates, weights=weights, k=1)[0]


def _difficulty_weight(
    record: dict[str, Any] | None,
    word: Word,
    difficulty: str,
) -> float:
    """难度对应的抽词权重：入门偏熟练单义，挑战/精通偏薄弱多义。"""
    if difficulty == "intro":
        if not record or record.get("attempts", 0) == 0:
            weight = 0.5
        else:
            accuracy = record["correct"] / record["attempts"]
            weight = 1.0 + 2.0 * accuracy
        if len(word.meanings) == 1:
            weight *= 2.0
        return weight
    if difficulty in ("challenge", "mastery"):
        if not record or record.get("attempts", 0) == 0:
            weight = 2.0
        elif (
            is_wrong_record(record)
            or is_due_record(record)
            or mastery_level(record) == "unfamiliar"
        ):
            weight = 3.0
        else:
            weight = 1.0
        if len(word.meanings) > 1:
            weight *= 1.5
        return weight
    return word_weight(record)


def build_question(
    target: Word,
    words: list[Word],
    rng: random.Random,
    *,
    count: int = 3,
    mode: str = "random",
    all_words: list[Word] | None = None,
    book_words: list[Word] | None = None,
) -> Question | None:
    """生成词义选择题：检测词全部义项 + 指定数量与来源偏好的干扰项。

    mode：random 随机；easy 跨词库且不同词性优先；same_book 同词库同词性优先；
    near 同词库同词性且义项含相同字（近义）优先。book_words 为检测词所在词库。
    """
    if len(words) < 2:
        return None

    pool = all_words if all_words is not None else words
    book_keys = {
        word.word.casefold()
        for word in (book_words if book_words is not None else words)
    }
    target_chars = set("".join(target.meanings)) - set("、，（）()…· ")

    # 干扰义项去重，避免选项中出现两个完全相同的文字
    scored: list[tuple[int, str, str]] = []
    used = set(target.meanings)
    for word in pool:
        if word.word.casefold() == target.word.casefold():
            continue
        in_book = word.word.casefold() in book_keys
        same_pos = word.pos == target.pos
        near = in_book and same_pos and any(
            set(meaning) & target_chars for meaning in word.meanings
        )
        if mode == "easy":
            score = 2 if (not in_book and not same_pos) else (
                1 if not same_pos else 0
            )
        elif mode == "same_book":
            score = 2 if (in_book and same_pos) else (1 if same_pos else 0)
        elif mode == "near":
            score = 3 if near else (
                2 if (in_book and same_pos) else (1 if same_pos else 0)
            )
        else:
            score = 0
        for meaning in word.meanings:
            if meaning not in used:
                used.add(meaning)
                scored.append((score, meaning, word.pos_for(meaning)))

    if not scored:
        return None

    scored.sort(key=lambda item: (-item[0], rng.random()))
    # 检测词的全部义项都是正确答案，再混入干扰项；
    # 每个选项携带来源单词的词性，题目顶部不再显示检测词词性
    pairs = _meaning_pos_pairs(target)
    pairs += [(meaning, pos) for _score, meaning, pos in scored[:count]]
    rng.shuffle(pairs)
    return Question(
        target=target,
        options=tuple(meaning for meaning, _pos in pairs),
        correct=frozenset(target.meanings),
        option_pos=tuple(pos for _meaning, pos in pairs),
    )


def build_word_question(
    target: Word,
    words: list[Word],
    rng: random.Random,
    *,
    count: int = 3,
    mode: str = "random",
    all_words: list[Word] | None = None,
) -> Question | None:
    """看义选词：题干给出中文义项，选项是英文单词。"""
    if len(words) < 2:
        return None
    pool = all_words if all_words is not None else words
    candidates = [
        word for word in pool
        if word.word.casefold() != target.word.casefold()
    ]
    if not candidates:
        return None
    target_pos = {pos for pos, _meaning in _sense_pairs(target)}
    if mode in ("same_book", "near"):
        same_pos = [
            word for word in candidates
            if any(sense.pos in target_pos for sense in word.sense_list())
        ]
        if len(same_pos) >= count:
            candidates = same_pos
    rng.shuffle(candidates)
    picked: list[Word] = []
    seen = {target.word.casefold()}
    for word in candidates:
        if len(picked) >= count:
            break
        key = word.word.casefold()
        if key in seen:
            continue
        seen.add(key)
        picked.append(word)
    if not picked:
        return None
    options = [target.word, *[word.word for word in picked]]
    rng.shuffle(options)
    pos_map = {target.word: target.pos}
    pos_map.update({word.word: word.pos for word in picked})
    return Question(
        target=target,
        options=tuple(options),
        correct=frozenset({target.word}),
        option_pos=tuple(pos_map[option] for option in options),
    )


# ---------------------------------------------------------------------------
# 界面
# ---------------------------------------------------------------------------


# 正文与中小字号统一放大映射；小于 11 的占位值和 26 及以上的大标题保持原样
_FONT_SIZE_MAP = {
    11: 12.5,
    12: 14,
    12.5: 14,
    13: 15,
    13.5: 15,
    14: 16,
    15: 17,
    16: 18,
    17: 19,
    18: 20,
    19: 21,
    20: 22,
    21: 23,
    22: 24,
    24: 26,
}


def _body_size(size: float) -> float:
    """将正文字号按映射放大，保护 0 值占位与 26px 以上的大标题/品牌标题。"""
    if size < 11 or size >= 26:
        return size
    return _FONT_SIZE_MAP.get(size, size + 1.5)


def _text(value: str, size: float, color: str = INK, **kwargs: Any) -> ft.Text:
    """创建一个使用项目默认字色的文本控件（正文字号经统一映射放大）。"""
    return ft.Text(value=value, size=_body_size(size), color=color, **kwargs)


def _pill(text: str, color: str, bgcolor: str, *, size: float = 11) -> ft.Container:
    """创建一个小圆角标签，用于词性、状态等短文本。"""
    return ft.Container(
        content=ft.Text(text, size=_body_size(size), color=color, weight=ft.FontWeight.W_600),
        bgcolor=bgcolor,
        border_radius=ft.BorderRadius.all(7),
        padding=ft.Padding.symmetric(horizontal=9, vertical=3),
    )


def _pos_badge(pos: str, *, size: float = 13) -> ft.Container:
    """创建醒目的词性徽章：实心深色底 + 白色加粗字，便于快速识别 n. / vi. 等。"""
    return ft.Container(
        content=ft.Text(
            pos,
            size=_body_size(size),
            color=ft.Colors.WHITE,
            weight=ft.FontWeight.BOLD,
        ),
        bgcolor=PINK_DARK,
        border_radius=ft.BorderRadius.all(8),
        padding=ft.Padding.symmetric(horizontal=10, vertical=4),
        tooltip=f"词性：{pos}",
    )


def _sense_pairs(word: Word) -> list[tuple[str, str]]:
    """返回单词的 [(词性, 义项)]；没有逐义项词性时用整体词性补齐。"""
    return [(sense.pos, sense.meaning) for sense in word.sense_list()]


def _meaning_pos_pairs(word: Word) -> list[tuple[str, str]]:
    """出题用的 [(义项, 词性)]，与 _sense_pairs 的字段顺序相反。"""
    return [(sense.meaning, sense.pos) for sense in word.sense_list()]


def _meaning_pos_text(word: Word) -> str:
    """渲染义项文本：多词性时按词性归并义项，如「adj. …；adv. …」。"""
    pairs = _sense_pairs(word)
    if len({pos for pos, _ in pairs}) <= 1:
        return "、".join(meaning for _pos, meaning in pairs)
    groups: list[tuple[str, list[str]]] = []
    for pos, meaning in pairs:
        if groups and groups[-1][0] == pos:
            groups[-1][1].append(meaning)
        else:
            groups.append((pos, [meaning]))
    return "；".join(
        f"{pos} {'、'.join(meanings)}" for pos, meanings in groups
    )


def _merge_senses(
    word: Word,
    pos: str,
    meanings: list[str],
) -> tuple[Sense, ...]:
    """编辑义项后保留原有逐义项词性，新增义项回退到整体词性。"""
    known = {sense.meaning: sense.pos for sense in word.sense_list()}
    merged = tuple(Sense(known.get(m, pos), m) for m in meanings)
    if len({sense.pos for sense in merged}) <= 1:
        return ()
    return merged


def _sense_list_controls(
    word: Word,
    *,
    size: float,
    meaning_size: float,
) -> list[ft.Control]:
    """按义项渲染「词性徽章 + 义项」，单词性时退化为一行文本。"""
    pairs = _sense_pairs(word)
    if len({pos for pos, _ in pairs}) <= 1:
        return [
            _text(
                "、".join(meaning for _pos, meaning in pairs),
                meaning_size,
                INK,
                weight=ft.FontWeight.BOLD,
            )
        ]
    return [
        ft.Row(
            controls=[
                _pos_badge(pos, size=size),
                _text(
                    meaning,
                    meaning_size,
                    INK,
                    weight=ft.FontWeight.W_600,
                    expand=True,
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        for pos, meaning in pairs
    ]


def _primary_button(text: str, icon: str, on_click: Any) -> ft.FilledButton:
    """创建页面中的主操作按钮。"""
    return ft.FilledButton(
        content=ft.Text(text, size=17, weight=ft.FontWeight.BOLD),
        icon=icon,
        style=ft.ButtonStyle(
            bgcolor={
                ft.ControlState.HOVERED: "#2468DA",
                ft.ControlState.PRESSED: PINK_DARK,
                ft.ControlState.DEFAULT: PINK,
            },
            color=ft.Colors.WHITE,
            icon_color=ft.Colors.WHITE,
            overlay_color={
                ft.ControlState.PRESSED: ft.Colors.with_opacity(0.30, ft.Colors.WHITE),
                ft.ControlState.HOVERED: ft.Colors.with_opacity(0.10, ft.Colors.WHITE),
            },
            shadow_color=ft.Colors.with_opacity(0.28, PINK),
            elevation={
                ft.ControlState.HOVERED: 4,
                ft.ControlState.PRESSED: 1,
                ft.ControlState.DEFAULT: 0,
            },
            animation_duration=120,
            padding=ft.Padding.symmetric(horizontal=22, vertical=14),
            shape=ft.RoundedRectangleBorder(radius=12),
        ),
        on_click=on_click,
    )


def _card(content: ft.Control, *, padding: int = 24) -> ft.Container:
    """把一组控件包成白底圆角悬浮卡片。"""
    return ft.Container(
        content=content,
        bgcolor=CARD,
        border=ft.Border.all(1, BORDER),
        border_radius=ft.BorderRadius.all(18),
        shadow=_card_shadow(),
        padding=ft.Padding.all(padding),
    )


class EnglishStudyApp:
    """管理页面状态、练习会话、错题本、词库和情景练习的渲染。"""

    def __init__(
        self,
        page: ft.Page,
        store: WordbookStore,
        stats: StatsStore,
        warnings: list[str],
        sentences: list[Sentence] | None = None,
        sentence_warnings: list[str] | None = None,
        settings: SettingsStore | None = None,
        base_dir: Path | None = None,
    ):
        self.page = page
        self.store = store
        self.stats = stats
        self.warnings = warnings
        self.sentences = sentences or []
        self.sentence_warnings = sentence_warnings or []
        self.settings = settings or SettingsStore()
        self.base_dir = base_dir if base_dir is not None else data_dir()
        self.rng = random.Random()
        self.ext_store = ExtensionStore(self.base_dir)
        self.show_extensions = self.settings.show_extensions
        self.include_extra_extensions = self.settings.include_extra_extensions
        self.recite_show_ext = False
        self._ext_pools_cache: tuple[list[str], list[str]] | None = None

        # 当前视图与词义练习状态
        self.view = "quiz"
        self.question: Question | None = None
        self.selected: set[str] = set()
        self.answered = False
        self.last_word: str | None = None
        self.notice = ""
        self.practice_mode = self.settings.practice_mode
        # 练习范围："all" 或 "book:<id>"；分组仅用于组织词库，不作为合并范围
        self.practice_scope = self._normalize_scope(self.settings.practice_scope)
        self.practice_group_key = self._group_key_for_scope(
            self.practice_scope
        )
        # 题型："meaning"、"spelling"、"listening" 或 "mixed"（随机混合）
        self.question_type = self.settings.question_type
        # 难度：intro / standard / challenge / mastery；限时为独立开关
        self.difficulty = self.settings.difficulty
        self.timed = self.settings.timed and self.difficulty in (
            "challenge",
            "mastery",
        )
        # 答题后是否自动进入下一题；关闭时需要手动点「下一题」
        self.auto_next = self.settings.auto_next
        if self.difficulty == "intro":
            self.question_type = "meaning"
        elif self.question_type == "mixed" and self.difficulty not in (
            "challenge",
            "mastery",
        ):
            self.question_type = "meaning"
        self.tts_available = any(
            shutil.which(tool) for tool in ("espeak-ng", "espeak", "spd-say")
        )
        self.spelling_input = ""
        self.listening_selected: str | None = None
        self.answer_correct: bool | None = None
        # 当前题的实际题型（mixed 时每题随机决定）
        self.current_type = self.question_type
        # 每题辅助状态：入门排除错项、听音播放次数、拼写单义项提示、限时倒计时
        self.session_eliminated: set[str] = set()
        self.eliminate_used = False
        self.listening_plays_left: int | None = None
        self.spelling_hint_meaning: str | None = None
        self.time_left: int | None = None
        self._timer_token = 0
        self._countdown_control: ft.Text | None = None

        # 错题本与词库页面的筛选状态
        self.book_filter = "all"
        # 列表分页（每页 50 条），避免一次性渲染上千行导致界面卡死
        self.book_page = 1
        self.library_page = 1
        # 错题本统计范围："all" 或 "book:<id>"
        self.book_scope = "all"
        self.book_group_key = "all"
        self.selected_book_words: set[str] = set()
        self.selected_library_words: set[str] = set()
        self.library_query = ""
        # 词库页面表格当前展示的范围
        self.library_scope = "all"
        self.library_group_key = "all"
        # 顶部「添加词汇」默认导入到的词库
        self.import_book_id = store.books[0].id

        # 本轮练习进度
        self.session_total: int | None = None
        self.session_answered = 0
        self.session_correct = 0
        self.question_number = 0
        self.option_boxes: dict[str, ft.Container] = {}
        # 本轮答错的单词（用于"只重做本轮错题"）
        self.session_wrong_words: list[str] = []
        # 非 None 时表示当前轮只重做这些单词
        self.session_retry_words: set[str] | None = None
        # 精通档错词回炉：主题题数、回炉题数、待回炉队列、轮内首答记录
        self.session_main_total = 0
        self.session_loop_count = 0
        self.session_loop_queue: list[str] = []
        self.session_first_answers: set[str] = set()

        # 情景练习是独立的一轮，不与词义练习共享进度
        self.sentence_scope = self._normalize_scope(self.settings.sentence_scope)
        self.sentence_group_key = self._group_key_for_scope(
            self.sentence_scope
        )
        self.sentence_questions: list[ClozeQuestion] = []
        self.sentence_index = 0
        self.sentence_selected: str | None = None
        self.sentence_answered = False
        self.sentence_correct_count = 0
        self.sentence_notice = ""

        # 背单词模式是独立的浏览与遮盖状态，不改动练习会话
        self.recite_stage = "group"  # group -> book -> study
        self.recite_group_key: str | None = None
        self.recite_book_id: str | None = None
        self.recite_mask_mode = "meaning"  # meaning / word
        self.recite_revealed: set[str] = set()
        self.recite_return_view = "quiz"

        self.root = ft.Column(
            width=CONTENT_WIDTH,
            expand=True,
            scroll=ft.ScrollMode.AUTO,
            spacing=14,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

    def _content_width(self) -> float:
        """窗口较宽时内容区随之加宽，窄窗口保持原有宽度。"""
        try:
            page_width = float(self.page.width or 0)
        except (TypeError, ValueError):
            page_width = 0.0
        if page_width <= 0:
            return CONTENT_WIDTH
        return max(CONTENT_WIDTH, min(page_width - 48, 1600))

    def _recite_columns(self) -> int:
        """按内容区宽度决定背单词列表的列数（1~3 列）。"""
        available = self._content_width() - 2 * 18 - 12
        return max(1, min(3, int(available // 420)))

    def _on_page_resize(self, _event: Any = None) -> None:
        """窗口尺寸变化导致列数变化时重排，避免只换宽度不换布局。"""
        if self.view != "recite":
            return
        columns = self._recite_columns()
        if columns == getattr(self, "_last_recite_columns", None):
            return
        self._last_recite_columns = columns
        self.render()

    def mount(self) -> None:
        """把根容器挂到页面并渲染首屏。"""
        self.page.add(self.root)
        self.page.on_resize = self._on_page_resize
        self.render()

    # -- 词库与范围 --------------------------------------------------------

    @property
    def books(self) -> list[WordBook]:
        return self.store.books

    @property
    def words(self) -> list[Word]:
        """全部词库中的单词（跨词库按小写单词去重）。"""
        return self.store.all_words()

    def _normalize_scope(self, scope: Any) -> str:
        """范围只允许全部词库或单个词库；旧的 group: 范围回退到全部词库。"""
        if scope == "all":
            return "all"
        if (
            isinstance(scope, str)
            and scope.startswith("book:")
            and self.store.get_book(scope[5:]) is not None
        ):
            return scope
        return "all"

    def _scope_exists(self, scope: str) -> bool:
        return isinstance(scope, str) and self._normalize_scope(scope) == scope

    def _scope_label(self, scope: str | None = None) -> str:
        scope = self.practice_scope if scope is None else scope
        if scope.startswith("book:"):
            book = self.store.get_book(scope[5:])
            return book.name if book is not None else "全部词库"
        return "全部词库"

    def _scope_words(self, scope: str | None = None) -> list[Word]:
        """返回指定范围包含的单词；范围失效时返回空列表。"""
        scope = self.practice_scope if scope is None else scope
        if scope == "all":
            return self.words
        if scope.startswith("book:"):
            book = self.store.get_book(scope[5:])
            return list(book.words) if book is not None else []
        return []

    def _group_key_for_book(self, book_id: str | None) -> str:
        """返回词库所属的第一个分组键；未加入任何分组时返回 ungrouped。"""
        if book_id:
            groups = self.store.groups_for_book(book_id)
            if groups:
                return f"group:{groups[0].id}"
        return "ungrouped"

    def _group_key_for_scope(self, scope: str) -> str:
        if scope.startswith("book:"):
            return self._group_key_for_book(scope[5:])
        return "all"

    def _ungrouped_books(self) -> list[WordBook]:
        return [
            book
            for book in self.books
            if not self.store.groups_for_book(book.id)
        ]

    def _books_for_group_key(self, group_key: str | None) -> list[WordBook]:
        if not group_key:
            return []
        if group_key.startswith("group:"):
            group = self.store.get_group(group_key[6:])
            return self.store.books_in_group(group.id) if group else []
        if group_key == "ungrouped":
            return self._ungrouped_books()
        return []

    def _all_group_keys(self) -> list[str]:
        keys = [f"group:{group.id}" for group in self.store.groups]
        if self._ungrouped_books():
            keys.append("ungrouped")
        return keys

    def _valid_group_key(self, group_key: Any) -> bool:
        if not isinstance(group_key, str):
            return False
        if group_key == "ungrouped":
            return bool(self._ungrouped_books())
        if group_key.startswith("group:"):
            return self.store.get_group(group_key[6:]) is not None
        return False

    def _fallback_group_key(
        self,
        scope: str,
        *,
        include_all: bool,
    ) -> str:
        if include_all and scope == "all":
            return "all"
        if scope.startswith("book:"):
            return self._group_key_for_book(scope[5:])
        if include_all:
            return "all"
        keys = self._all_group_keys()
        return keys[0] if keys else "ungrouped"

    def _normalize_group_key(
        self,
        group_key: Any,
        scope: str,
        *,
        include_all: bool,
    ) -> str:
        if include_all and group_key == "all":
            return "all"
        if self._valid_group_key(group_key):
            return group_key
        return self._fallback_group_key(scope, include_all=include_all)

    def _group_books_preview(self, books: list[WordBook]) -> str:
        if not books:
            return "该分组中还没有词库"
        names = "、".join(book.name for book in books[:3])
        if len(books) > 3:
            names += f" 等 {len(books)} 个词库"
        return names

    def _group_path_label(self, group: WordGroup) -> str:
        """完整分组路径（如 必修一 / 基础），避免同名子分组难以区分。"""
        path = self.store.group_path(group.id)
        return " / ".join(g.name for g in path) or group.name

    def _group_subtree_books(self, group: WordGroup) -> list[WordBook]:
        """分组及其所有后代分组直接包含的词库（去重）。"""
        ids = [group.id, *self.store.descendant_group_ids(group.id)]
        seen: set[str] = set()
        books: list[WordBook] = []
        for gid in ids:
            for book in self.store.books_in_group(gid):
                if book.id not in seen:
                    seen.add(book.id)
                    books.append(book)
        return books

    def _opened_group(self, group_key: str) -> WordGroup | None:
        if isinstance(group_key, str) and group_key.startswith("group:"):
            return self.store.get_group(group_key[6:])
        return None

    def _group_chips_row(
        self,
        selected_key: str,
        on_select_group: Any,
        *,
        include_all: bool = False,
        on_select_all: Any = None,
        exclude_book_ids: set[str] | None = None,
    ) -> ft.Row:
        """文件夹式分组标签行：显示当前打开分组的子分组，可返回上级。"""
        exclude = exclude_book_ids or set()
        opened = self._opened_group(selected_key)
        chips: list[ft.Control] = []
        if include_all:
            chips.append(
                self._choice_chip(
                    "全部词库",
                    selected_key == "all",
                    lambda _event: (
                        on_select_all()
                        if on_select_all is not None
                        else on_select_group("all")
                    ),
                    tooltip="包含所有分组和词库",
                )
            )
        if opened is not None:
            back_key = (
                f"group:{opened.parent_id}" if opened.parent_id else ""
            )
            chips.append(
                self._choice_chip(
                    "‹ 上级",
                    False,
                    lambda _event, key=back_key: on_select_group(key),
                    tooltip="返回上一级分组",
                )
            )
            level_groups = self.store.child_groups(opened.id)
            current_root = None
        else:
            level_groups = self.store.root_groups()
            current_root = None
        for group in level_groups:
            subtree_books = [
                book
                for book in self._group_subtree_books(group)
                if book.id not in exclude
            ]
            if exclude and not subtree_books:
                continue
            child_count = len(self.store.child_groups(group.id))
            highlighted = (
                selected_key == f"group:{group.id}"
                or (opened is None and group.id == current_root)
            )
            chips.append(
                self._choice_chip(
                    group.name,
                    highlighted,
                    lambda _event, key=f"group:{group.id}": on_select_group(
                        key
                    ),
                    tooltip=(
                        f"分组「{group.name}」：{len(subtree_books)} 个词库"
                        + (f" · {child_count} 个子分组" if child_count else "")
                    ),
                )
            )
        if opened is None:
            ungrouped = [
                book
                for book in self._ungrouped_books()
                if book.id not in exclude
            ]
            if ungrouped:
                chips.append(
                    self._choice_chip(
                        "未分组",
                        selected_key == "ungrouped",
                        lambda _event: on_select_group("ungrouped"),
                        tooltip=f"未分组词库：{len(ungrouped)} 个",
                    )
                )
        if not chips:
            chips.append(_text("没有可选择的分组", 12, MUTED))
        return ft.Row(
            controls=chips,
            wrap=True,
            spacing=6,
            run_spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _book_chips_row(
        self,
        group_key: str,
        selected_scope: str,
        on_select_book: Any,
        *,
        exclude_book_ids: set[str] | None = None,
        empty_text: str = "该分组中还没有词库，可在「词库与分组」页面编辑分组加入词库。",
    ) -> ft.Control:
        """创建当前分组内的词库选择标签行。"""
        exclude = exclude_book_ids or set()
        books = [
            book
            for book in self._books_for_group_key(group_key)
            if book.id not in exclude
        ]
        if not books:
            return _text(empty_text, 12, MUTED)
        chips = [
            self._choice_chip(
                book.name,
                selected_scope == f"book:{book.id}",
                lambda _event, book_id=book.id: on_select_book(book_id),
                tooltip=f"{len(book.words)} 个单词",
            )
            for book in books
        ]
        return ft.Row(
            controls=chips,
            wrap=True,
            spacing=6,
            run_spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _book_group_picker(
        self,
        group_key: str,
        selected_scope: str,
        *,
        on_select_group: Any,
        on_select_book: Any,
        include_all: bool = True,
        on_select_all: Any = None,
        exclude_book_ids: set[str] | None = None,
        empty_text: str = "该分组中还没有词库，可在「词库与分组」页面编辑分组加入词库。",
    ) -> ft.Column:
        """创建“先选分组，再选词库”的文件夹式选择器。"""
        opened = self._opened_group(group_key)
        if opened is not None:
            location = "根目录 / " + " / ".join(
                g.name for g in self.store.group_path(opened.id)
            )
        elif group_key == "all":
            location = "全部词库"
        elif group_key == "ungrouped":
            location = "根目录 / 未分组"
        else:
            location = "根目录"
        controls: list[ft.Control] = [
            ft.Row(
                controls=[
                    _text("当前位置", 11, MUTED),
                    _text(location, 11, PINK_DARK, weight=ft.FontWeight.W_600),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            _text("分组", 11, MUTED, weight=ft.FontWeight.W_600),
            self._group_chips_row(
                group_key,
                on_select_group,
                include_all=include_all,
                on_select_all=on_select_all,
                exclude_book_ids=exclude_book_ids,
            ),
        ]
        if include_all and group_key == "all":
            controls.append(
                ft.Container(
                    bgcolor=NEUTRAL_BG,
                    border_radius=ft.BorderRadius.all(8),
                    padding=ft.Padding.symmetric(
                        horizontal=10, vertical=8
                    ),
                    content=_text(
                        "当前选择全部词库（包含所有分组和词库）；"
                        "选择某个分组后，再选择组内词库即可缩小范围。",
                        12,
                        MUTED,
                    ),
                )
            )
        else:
            if (
                opened is not None
                and self.store.child_groups(opened.id)
                and not self.store.books_in_group(opened.id)
            ):
                effective_empty = (
                    "请点击上方子分组（如「基础」或「拓展」），"
                    "再在其中选择词库。"
                )
            else:
                effective_empty = (
                    empty_text
                    if group_key
                    else "请先在上方选择一个分组，再选择其中的词库。"
                )
            controls.append(
                _text("词库", 11, MUTED, weight=ft.FontWeight.W_600)
            )
            controls.append(
                self._book_chips_row(
                    group_key,
                    selected_scope,
                    on_select_book,
                    exclude_book_ids=exclude_book_ids,
                    empty_text=effective_empty,
                )
            )
        return ft.Column(controls=controls, spacing=6)

    def _set_picker_group(self, attr_name: str, group_key: str) -> None:
        """切换选择器正在浏览的分组（不直接改变当前范围）；"" 表示根级。"""
        if group_key not in ("", "all") and not self._valid_group_key(
            group_key
        ):
            return
        if getattr(self, attr_name) == group_key:
            return
        setattr(self, attr_name, group_key)
        self.render()

    def _scope_sentences(self, scope: str | None = None) -> list[Sentence]:
        """返回指定词库范围内可练习的情景句子。"""
        scope = self.sentence_scope if scope is None else scope
        if scope == "all":
            return list(self.sentences)
        scope_keys = {
            word.word.casefold() for word in self._scope_words(scope)
        }
        return [
            sentence
            for sentence in self.sentences
            if sentence.word.casefold() in scope_keys
        ]

    def _set_sentence_scope(self, scope: str) -> None:
        """切换情景练习使用的词库范围。"""
        if not self._scope_exists(scope):
            return
        new_group_key = self._group_key_for_scope(scope)
        if scope == self.sentence_scope:
            if new_group_key != self.sentence_group_key:
                self.sentence_group_key = new_group_key
                self.render()
            return
        self.sentence_scope = scope
        self.sentence_group_key = new_group_key
        self._persist_settings()
        self._clear_sentence_session_state()
        self.render()

    def _set_library_scope(self, scope: str) -> None:
        """切换词库页表格展示的词库范围。"""
        if not self._scope_exists(scope):
            return
        new_group_key = self._group_key_for_scope(scope)
        if scope == self.library_scope:
            if new_group_key != self.library_group_key:
                self.library_group_key = new_group_key
                self.render()
            return
        self.library_scope = scope
        self.library_group_key = new_group_key
        self.library_query = ""
        self.library_page = 1
        self.selected_library_words.clear()
        self.render()

    def _persist_settings(
        self,
        *,
        practice_count: int | None = None,
        sentence_count: int | None = None,
    ) -> None:
        """把当前练习设置写入 settings.json，保存失败只记录警告。"""
        self.settings.practice_scope = self.practice_scope
        self.settings.practice_mode = self.practice_mode
        self.settings.question_type = self.question_type
        self.settings.difficulty = self.difficulty
        self.settings.timed = self.timed
        self.settings.auto_next = self.auto_next
        self.settings.show_extensions = self.show_extensions
        self.settings.include_extra_extensions = (
            self.include_extra_extensions
        )
        self.settings.sentence_scope = self.sentence_scope
        if practice_count is not None:
            self.settings.practice_count = practice_count
        if sentence_count is not None:
            self.settings.sentence_count = sentence_count
        self.settings.save()

    def _clear_quiz_session_state(self) -> None:
        """静默清空词义练习本轮状态，不触发重绘。"""
        self.session_total = None
        self.session_answered = 0
        self.session_correct = 0
        self.question_number = 0
        self.question = None
        self.selected = set()
        self.answered = False
        self.notice = ""
        self.option_boxes = {}
        self.spelling_input = ""
        self.listening_selected = None
        self.answer_correct = None
        self.session_wrong_words = []
        self.session_retry_words = None
        self.session_main_total = 0
        self.session_loop_count = 0
        self.session_loop_queue = []
        self.session_first_answers = set()
        self.session_eliminated = set()
        self.eliminate_used = False
        self.listening_plays_left = None
        self.spelling_hint_meaning = None
        self.current_type = self.question_type
        self._stop_timer()

    def _clear_sentence_session_state(self) -> None:
        """静默清空情景练习本轮状态，不触发重绘。"""
        self.sentence_questions = []
        self.sentence_index = 0
        self.sentence_selected = None
        self.sentence_answered = False
        self.sentence_correct_count = 0
        self.sentence_notice = ""

    def _handle_library_changed(
        self,
        *,
        words_changed: bool = False,
        group_changed: bool = False,
    ) -> None:
        """词库或分组变化后修正失效范围；必要时结束进行中的练习。

        删除词库会改变可用单词，需要重新校验句子库并结束两轮练习；
        分组只用于组织词库，分组变化不再影响练习或统计范围。
        """
        scope_changed = False
        if not self._scope_exists(self.practice_scope):
            scope_changed = True
        if not self._scope_exists(self.library_scope):
            self.library_scope = "all"
            self.library_group_key = "all"
            self.library_query = ""
            self.selected_library_words.clear()
        if not self._scope_exists(self.book_scope):
            self.book_scope = "all"
            self.book_group_key = "all"
            self.selected_book_words.clear()
        self.library_page = 1
        self.book_page = 1
        if not self._scope_exists(self.sentence_scope):
            self.sentence_scope = "all"
            self.sentence_group_key = "all"
            self._clear_sentence_session_state()
        if self.store.get_book(self.import_book_id) is None:
            self.import_book_id = self.books[0].id

        if words_changed:
            if scope_changed:
                self.practice_scope = "all"
                self.practice_group_key = "all"
            self.selected_library_words.clear()
            self._clear_quiz_session_state()
            self._clear_sentence_session_state()
            self.sentences, self.sentence_warnings = load_sentences(
                self.words, self.base_dir / "sentences.json"
            )
        elif scope_changed:
            # 练习范围对应的词库已被删除，回到全部词库
            self.practice_scope = "all"
            self.practice_group_key = "all"
            self._clear_quiz_session_state()

        if group_changed:
            # 分组变化后，选择器回到当前范围对应的分组
            self.practice_group_key = self._group_key_for_scope(
                self.practice_scope
            )
            self.sentence_group_key = self._group_key_for_scope(
                self.sentence_scope
            )
            self.book_group_key = self._group_key_for_scope(self.book_scope)
            self.library_group_key = self._group_key_for_scope(
                self.library_scope
            )
        else:
            self.practice_group_key = self._normalize_group_key(
                self.practice_group_key,
                self.practice_scope,
                include_all=True,
            )
            self.sentence_group_key = self._normalize_group_key(
                self.sentence_group_key,
                self.sentence_scope,
                include_all=True,
            )
            self.book_group_key = self._normalize_group_key(
                self.book_group_key,
                self.book_scope,
                include_all=True,
            )
            self.library_group_key = self._normalize_group_key(
                self.library_group_key,
                self.library_scope,
                include_all=True,
            )

        # 删除词库/分组后失效的范围已回退到全部，同步保存设置
        self._persist_settings()

    # -- 状态 --------------------------------------------------------------

    def _practice_words(
        self,
        scope_words: list[Word] | None = None,
    ) -> list[Word]:
        """按当前练习模式筛选当前范围内的候选单词。"""
        words = (
            list(scope_words)
            if scope_words is not None
            else self._scope_words()
        )
        records = self.stats.records
        mode = self.practice_mode
        if self.session_retry_words is not None:
            return [
                word
                for word in words
                if word.word.casefold() in self.session_retry_words
            ]
        if mode == "all":
            return words
        if mode == "wrong":
            return [
                word
                for word in words
                if is_wrong_record(records.get(word.word.casefold()))
            ]
        if mode == "new":
            return [
                word
                for word in words
                if (records.get(word.word.casefold()) or {}).get(
                    "attempts", 0
                )
                <= 0
            ]
        if mode == "due":
            return [
                word
                for word in words
                if is_due_record(records.get(word.word.casefold()))
            ]
        if mode in ("unfamiliar", "fuzzy", "mastered"):
            return [
                word
                for word in words
                if mastery_level(records.get(word.word.casefold())) == mode
            ]
        return words

    def _practice_mode_label(self) -> str:
        return {
            "all": "全部单词",
            "wrong": "只练错题",
            "new": "未练习",
            "unfamiliar": "生疏",
            "fuzzy": "模糊",
            "mastered": "熟练",
            "due": "今日待复习",
        }.get(self.practice_mode, "全部单词")

    def _practice_mode_description(self) -> str:
        return {
            "all": "全部单词都会参与，正确率越低越常出现",
            "wrong": "只练至少答错过一次的单词",
            "new": "只练还没有作答记录的单词",
            "unfamiliar": "正确率低于 50% 的已练习单词",
            "fuzzy": "正确率 50%～79%，或练习不足 2 次",
            "mastered": "练习至少 2 次且正确率不低于 80%",
            "due": "按艾宾浩斯间隔，今天到期需要复习的单词",
        }.get(self.practice_mode, "")

    def _question_type_label(self) -> str:
        active = (
            self.current_type
            if self.question is not None
            else self.question_type
        )
        return {
            "meaning": "词义选择",
            "word": "看义选词",
            "spelling": "拼写",
            "listening": "听音选词",
            "listening_spelling": "听音拼写",
            "sense": "语境辨义",
            "form": "词形转换",
            "derived_meaning": "派生词词义",
            "phrase": "短语搭配",
            "phrase_cloze": "搭配填空",
            "mixed": "随机混合",
        }.get(active, "词义选择")

    def _question_type_description(self) -> str:
        return {
            "meaning": "从选项中选择单词的全部中文意思",
            "word": "看中文意思，从选项中选出对应的英文单词",
            "spelling": "根据中文意思拼写英文单词",
            "listening": "播放单词读音，从选项中选出对应单词",
            "listening_spelling": "听读音直接拼写英文单词",
            "sense": "读完整例句，选出该词在句中的义项",
            "form": "真实例句挖空，填入括号词根的适当形式",
            "derived_meaning": "选出同根派生词的中文意思",
            "phrase": "选出高考高频短语搭配的中文意思",
            "phrase_cloze": "句中挖掉搭配考点词（介词等），选出正确答案",
            "mixed": "每题随机切换题型，防套路刷熟练度",
        }.get(self.question_type, "")

    def _difficulty_label(self) -> str:
        return {
            "intro": "入门",
            "standard": "标准",
            "challenge": "挑战",
            "mastery": "精通",
        }.get(self.difficulty, "标准")

    def _difficulty_description(self) -> str:
        return {
            "intro": "干扰项一眼可排除，偏熟练词，可排除一个错项",
            "standard": "现状规则：3 个随机干扰项，正确率加权抽词",
            "challenge": "4 个同库同词性干扰项，偏薄弱词，题型随机混合",
            "mastery": "5 个近义干扰项、5 题型混合、错词回炉、拼写单义项、听音单次",
        }.get(self.difficulty, "")

    def _next_question(self) -> None:
        """为当前轮抽下一题；精通档主题答完后从回炉队列抽题。"""
        self.selected = set()
        self.answered = False
        self.notice = ""
        self.option_boxes = {}
        self.spelling_input = ""
        self.listening_selected = None
        self.answer_correct = None
        self.session_eliminated = set()
        self.eliminate_used = False
        self.spelling_hint_meaning = None
        self._stop_timer()
        if self.session_total is None:
            self.question = None
            self.question_number = 0
            return

        scope_words = self._scope_words()
        question: Question | None = None
        if (
            self.difficulty == "mastery"
            and self.session_answered >= self.session_main_total
            and self.session_loop_queue
        ):
            key = self.session_loop_queue.pop(0)
            target = next(
                (
                    word
                    for word in scope_words
                    if word.word.casefold() == key
                ),
                None,
            )
            if target is not None:
                question = self._build_question_for(target, scope_words)
                if question is None:
                    # 回炉题若临时无法生成当前拓展题，回退为基础词义题保证完成回炉
                    question = self._build_question_for(
                        target, scope_words, force_meaning=True
                    )
                if question is not None:
                    self.session_total += 1
                    self.session_loop_count += 1
        else:
            candidates = self._practice_words(scope_words)
            if not candidates:
                self.question = None
                self.question_number = 0
                return
            # 个别单词可能没有可用干扰项，因此最多重试与范围内词数相同的次数
            for _ in range(max(1, len(scope_words))):
                target = pick_target(
                    candidates,
                    self.stats.records,
                    self.rng,
                    self.last_word,
                    only_wrong=False,
                    difficulty=self.difficulty,
                )
                if target is None:
                    break
                question = self._build_question_for(target, scope_words)
                if question is not None:
                    break

        self.question = question
        if question is not None:
            self.last_word = question.target.word
            self.question_number = self.session_answered + 1
            self._setup_question_aids()
        else:
            self.question_number = 0

    def _sentences_for_word(self, target: Word) -> list[Sentence]:
        """该词可用于语境辨义题的句子（句中义项必须在词库义项内）。"""
        return [
            sentence
            for sentence in self.sentences
            if sentence.word.casefold() == target.word.casefold()
            and sentence.meaning in target.meanings
        ]

    def _ext_available_types(self, target: Word) -> list[str]:
        """返回该单词在拓展知识库中可支持的专项题型。"""
        self.ext_store.reload_if_changed()
        out: list[str] = []
        fam_all = self.ext_store.family(
            target.word, include_extra=True
        )
        has_wfs = bool(self.ext_store.wfs(target.word))
        has_form = has_wfs or any(m.get("sentences") for m in fam_all)
        if has_form:
            out.append("form")
        if fam_all:
            out.append("derived_meaning")
        phs = self.ext_store.phrases(target.word)
        if phs:
            out.append("phrase")
        if any(
            p.get("blank") and p["blank"] in p.get("sentence", "")
            for p in phs
        ):
            out.append("phrase_cloze")
        return out

    def _get_ext_pools(self) -> tuple[list[str], list[str]]:
        """短语中文意思池与挖空词池（缓存一次供干扰项兜底使用）。"""
        if self._ext_pools_cache is None:
            meanings: list[str] = []
            blanks: list[str] = []
            seen_m, seen_b = set(), set()
            for entry in self.ext_store.entries.values():
                for p in entry.get("phrases") or []:
                    m = p.get("meaning")
                    b = p.get("blank")
                    if m and m not in seen_m:
                        seen_m.add(m)
                        meanings.append(m)
                    if b and b not in seen_b:
                        seen_b.add(b)
                        blanks.append(b)
            for w in self.words:
                for m in w.meanings:
                    if m and m not in seen_m:
                        seen_m.add(m)
                        meanings.append(m)
            self._ext_pools_cache = (meanings, blanks)
        return self._ext_pools_cache

    def _build_ext_question(
        self,
        target: Word,
        qtype: str,
        scope_words: list[Word],
    ) -> Question | None:
        """按指定拓展题型调用 extension_quiz 出题器。"""
        count, _mode = self._distractor_spec()
        if qtype == "form":
            return extq.build_form_question(
                target, self.ext_store, self.rng, count=count
            )
        if qtype == "derived_meaning":
            meanings, _ = self._get_ext_pools()
            return extq.build_derived_meaning_question(
                target,
                self.ext_store,
                self.rng,
                count=count,
                meaning_pool=meanings,
            )
        if qtype == "phrase":
            meanings, _ = self._get_ext_pools()
            return extq.build_phrase_question(
                target,
                self.ext_store,
                self.rng,
                count=count,
                meaning_pool=meanings,
            )
        if qtype == "phrase_cloze":
            _m, blanks = self._get_ext_pools()
            return extq.build_phrase_cloze_question(
                target,
                self.ext_store,
                self.rng,
                count=count,
                blank_pool=blanks,
            )
        return None

    def _mixed_type_pool(self, target: Word) -> list[str]:
        """随机混合题型池：挑战/精通混入基础题与可用拓展题。"""
        pool = ["meaning", "word", "spelling"]
        if self.tts_available:
            pool.append("listening")
        if self.difficulty == "mastery":
            if self.tts_available:
                pool.append("listening_spelling")
            if self._sentences_for_word(target):
                pool.append("sense")
        # 拓展题型混入（高年级进阶档均启用，提升高考题型覆盖）
        pool.extend(self._ext_available_types(target))
        return pool

    def _build_question_for(
        self,
        target: Word,
        scope_words: list[Word],
        *,
        force_meaning: bool = False,
    ) -> Question | None:
        """按难度与题型设置生成一道题，并记录实际题型。"""
        if force_meaning:
            self.current_type = "meaning"
        elif self.question_type == "mixed":
            self.current_type = self.rng.choice(self._mixed_type_pool(target))
        else:
            self.current_type = self.question_type
        if self.current_type in EXT_QUESTION_TYPES:
            return self._build_ext_question(
                target, self.current_type, scope_words
            )
        book = self.store.book_of_word(target.word)
        book_words = list(book.words) if book is not None else scope_words
        if self.current_type == "spelling":
            return Question(
                target=target,
                options=(),
                correct=frozenset(target.meanings),
            )
        if self.current_type == "listening_spelling":
            return Question(
                target=target,
                options=(),
                correct=frozenset({target.word}),
            )
        if self.current_type == "listening":
            return build_listening_question(
                target,
                scope_words,
                self.rng,
                count=5 if self.difficulty == "mastery" else 3,
            )
        if self.current_type == "sense":
            sentences = self._sentences_for_word(target)
            if not sentences:
                self.current_type = "meaning"
            else:
                sentence = self.rng.choice(sentences)
                used = set(target.meanings)
                distractors: list[tuple[str, str]] = []
                for word in scope_words:
                    if word.word.casefold() == target.word.casefold():
                        continue
                    for meaning in word.meanings:
                        if meaning not in used:
                            used.add(meaning)
                            distractors.append((meaning, word.pos_for(meaning)))
                self.rng.shuffle(distractors)
                pairs = _meaning_pos_pairs(target)
                pairs += distractors[:3]
                self.rng.shuffle(pairs)
                return Question(
                    target=target,
                    options=tuple(m for m, _p in pairs),
                    correct=frozenset({sentence.meaning}),
                    option_pos=tuple(p for _m, p in pairs),
                    context_sentence=sentence.sentence.replace(
                        BLANK, target.word
                    ),
                )
        count, mode = self._distractor_spec()
        if self.current_type == "word":
            return build_word_question(
                target,
                scope_words,
                self.rng,
                count=count,
                mode=mode,
                all_words=self.words,
            )
        return build_question(
            target,
            scope_words,
            self.rng,
            count=count,
            mode=mode,
            all_words=self.words,
            book_words=book_words,
        )

    def _distractor_spec(self) -> tuple[int, str]:
        """难度对应的干扰项数量与来源偏好。"""
        if self.difficulty == "intro":
            return 2, "easy"
        if self.difficulty == "challenge":
            return 4, "same_book"
        if self.difficulty == "mastery":
            return 5, "near"
        return 3, "random"

    def _setup_question_aids(self) -> None:
        """按难度设置每题辅助：播放次数、单义项提示、限时倒计时。"""
        if self.current_type in ("listening", "listening_spelling"):
            self.listening_plays_left = (
                1
                if (
                    self.difficulty == "mastery"
                    and self.tts_available
                )
                else None
            )
        else:
            self.listening_plays_left = None
        if (
            self.difficulty == "mastery"
            and self.current_type == "spelling"
            and self.question is not None
        ):
            self.spelling_hint_meaning = self.rng.choice(
                self.question.target.meanings
            )
        self._start_timer()

    def _session_finished(self) -> bool:
        """本轮题目是否已经全部作答（含回炉队列清空）。"""
        return (
            self.session_total is not None
            and self.session_answered >= self.session_total
            and not self.session_loop_queue
        )

    def _start_session(
        self,
        count: int,
        *,
        retry_words: set[str] | None = None,
        save_count: bool = True,
    ) -> None:
        """按指定题数开始新一轮词义练习；可指定只重做本轮错题。"""
        self.ext_store.reload_if_changed()
        self.session_total = count
        self.session_main_total = count
        self.session_loop_count = 0
        self.session_loop_queue = []
        self.session_first_answers = set()
        self.session_answered = 0
        self.session_correct = 0
        self.question_number = 0
        self.question = None
        self.session_wrong_words = []
        self.session_retry_words = (
            {word.casefold() for word in retry_words}
            if retry_words
            else None
        )
        self.selected = set()
        self.answered = False
        self.notice = ""
        self.option_boxes = {}
        self.spelling_input = ""
        self.listening_selected = None
        self.answer_correct = None
        self.session_eliminated = set()
        self.eliminate_used = False
        self.spelling_hint_meaning = None
        if save_count and retry_words is None:
            self._persist_settings(practice_count=count)
        self._next_question()
        # 连一道题都生成不了时退回题数选择界面
        if self.question is None:
            self.session_total = None
            self.session_retry_words = None
            self.session_wrong_words = []
        self.render()

    def _reset_session(self) -> None:
        """结束当前轮并回到题数选择界面。"""
        self._clear_quiz_session_state()
        self.render()

    def _can_build_any_question(self) -> bool:
        """当前出题范围和模式下是否至少有一个单词能生成题目。"""
        scope_words = self._scope_words()
        candidates = self._practice_words(scope_words)
        if not candidates:
            return False
        if self.question_type in ("spelling", "mixed"):
            return True
        if self.question_type in EXT_QUESTION_TYPES:
            return any(
                self._build_ext_question(
                    word, self.question_type, scope_words
                )
                is not None
                for word in candidates[:80]
            )
        if len(scope_words) < 2:
            return False
        if self.question_type == "listening":
            return True
        count, mode = self._distractor_spec()
        return any(
            build_question(
                word,
                scope_words,
                self.rng,
                count=count,
                mode=mode,
                all_words=self.words,
            )
            is not None
            for word in candidates
        )

    def _set_practice_mode(self, mode: str) -> None:
        """切换出题范围；范围变化时结束当前轮。"""
        if mode == self.practice_mode:
            return
        self.practice_mode = mode
        self._persist_settings()
        self._reset_session()

    def _set_difficulty(self, difficulty: str) -> None:
        """切换难度；结束当前轮并修正不再合法的题型/限时组合。"""
        if difficulty == self.difficulty or difficulty not in (
            "intro",
            "standard",
            "challenge",
            "mastery",
        ):
            return
        self.difficulty = difficulty
        if difficulty == "intro":
            self.question_type = "meaning"
        elif self.question_type == "mixed" and difficulty not in (
            "challenge",
            "mastery",
        ):
            self.question_type = "meaning"
        if difficulty not in ("challenge", "mastery"):
            self.timed = False
        self._persist_settings()
        self._reset_session()

    def _set_timed(self, enabled: bool) -> None:
        """限时开关仅挑战/精通可用；切换时结束当前轮。"""
        if self.difficulty not in ("challenge", "mastery"):
            return
        if enabled == self.timed:
            return
        self.timed = enabled
        self._persist_settings()
        self._reset_session()

    def _set_auto_next(self, enabled: bool) -> None:
        """切换答题后是否自动进入下一题；随时可改，不影响本轮进度。"""
        if enabled == self.auto_next:
            return
        self.auto_next = enabled
        self._persist_settings()
        self.render()

    def _maybe_auto_next(self) -> None:
        """已作答且开启自动跳题时，停留片刻展示结果后进入下一题。"""
        if not self.auto_next or not self.answered or self.question is None:
            return
        if self.session_total is None or self._session_finished():
            return
        current_number = self.question_number

        async def advance() -> None:
            await asyncio.sleep(1.0)
            # 期间用户可能手动翻题或重开，用题号确认还是同一题
            if self.answered and self.question_number == current_number:
                self._next_question()
                self.render()

        self.page.run_task(advance)

    def _set_question_type(self, question_type: str) -> None:
        """切换题型；题型变化时结束当前轮。"""
        if question_type == self.question_type:
            return
        if question_type == "mixed" and self.difficulty not in (
            "challenge",
            "mastery",
        ):
            return
        if (
            self.difficulty == "intro"
            and question_type != "meaning"
            and question_type not in EXT_QUESTION_TYPES
        ):
            return
        self.question_type = question_type
        self._persist_settings()
        self._reset_session()

    def _set_practice_scope(self, scope: str) -> None:
        """切换练习使用的词库范围；范围变化时结束当前轮。"""
        if not self._scope_exists(scope):
            return
        new_group_key = self._group_key_for_scope(scope)
        if scope == self.practice_scope:
            if new_group_key != self.practice_group_key:
                self.practice_group_key = new_group_key
                self.render()
            return
        self.practice_scope = scope
        self.practice_group_key = new_group_key
        self._persist_settings()
        self._reset_session()

    def _set_book_scope(self, scope: str) -> None:
        """切换错题本统计的词库范围。"""
        if not self._scope_exists(scope):
            return
        new_group_key = self._group_key_for_scope(scope)
        if scope == self.book_scope:
            if new_group_key != self.book_group_key:
                self.book_group_key = new_group_key
                self.render()
            return
        self.book_scope = scope
        self.book_group_key = new_group_key
        self.book_page = 1
        self.selected_book_words.clear()
        self.render()

    def _set_book_filter(self, mode: str) -> None:
        """切换错题本的“全部 / 只看错题”筛选。"""
        if mode == self.book_filter:
            return
        self.book_filter = mode
        self.book_page = 1
        self.selected_book_words.clear()
        self.render()

    def _switch_view(self, view: str) -> None:
        """切换顶部导航对应的页面；离开背单词模式时清理临时状态。"""
        if self.view == "recite" and view != "recite":
            self._clear_recite_state()
        self.view = view
        self.render()

    def _toggle_option(self, meaning: str, checked: bool) -> None:
        """记录勾选状态；正常情况下只更新被点的选项，避免整页重绘。"""
        if self.answered or meaning in self.session_eliminated:
            return
        if checked:
            self.selected.add(meaning)
        else:
            self.selected.discard(meaning)

        had_notice = bool(self.notice)
        self.notice = ""

        if had_notice:
            # 之前显示过“请至少选择一个选项”，需要整体重绘把提示移除
            self.render()
            return

        box = self.option_boxes.get(meaning)
        if box is not None:
            box.bgcolor = PINK_SOFT if checked else NEUTRAL_BG
            box.border = ft.Border.all(1.5 if checked else 1, PINK if checked else BORDER)
            try:
                box.update()
                return
            except Exception:
                pass
        self.page.update()

    def _mark_wrong_target(self) -> None:
        """记录本轮答错的单词，供「只重做本轮错题」使用。"""
        if self.question is None:
            return
        word = self.question.target.word
        if word not in self.session_wrong_words:
            self.session_wrong_words.append(word)

    def _record_answer(
        self,
        is_correct: bool,
        missed: Iterable[str] = (),
    ) -> None:
        """统一作答记录：轮内首答决定 SRS 升降，回炉答题只累计次数。"""
        if self.question is None:
            return
        word = self.question.target.word
        key = word.casefold()
        first = key not in self.session_first_answers
        self.session_first_answers.add(key)
        self.stats.record(
            word,
            is_correct,
            missed_meanings=missed,
            update_srs=first,
        )
        self.session_answered += 1
        if is_correct:
            self.session_correct += 1
        else:
            self._mark_wrong_target()
            if (
                self.difficulty == "mastery"
                and key not in self.session_loop_queue
            ):
                self.session_loop_queue.append(key)

    def _stop_timer(self) -> None:
        """作废当前倒计时协程并清空显示。"""
        self._timer_token += 1
        self.time_left = None
        self._countdown_control = None

    def _timer_duration(self) -> int:
        return {
            "meaning": 12,
            "sense": 12,
            "listening": 15,
            "spelling": 25,
            "listening_spelling": 25,
            "form": 20,
            "derived_meaning": 12,
            "phrase": 12,
            "phrase_cloze": 15,
        }.get(self.current_type, 15)

    def _start_timer(self) -> None:
        self._stop_timer()
        if not self.timed or self.question is None or self.answered:
            return
        self.time_left = self._timer_duration()
        run_task = getattr(self.page, "run_task", None)
        if run_task is None:
            return
        run_task(self._countdown(self._timer_token))

    async def _countdown(self, token: int) -> None:
        """每秒刷新倒计时；归零时按答错处理。"""
        while (
            token == self._timer_token
            and not self.answered
            and self.question is not None
        ):
            await asyncio.sleep(1)
            if (
                token != self._timer_token
                or self.answered
                or self.question is None
            ):
                return
            self.time_left = max(0, (self.time_left or 1) - 1)
            control = self._countdown_control
            if control is not None:
                control.value = f"倒计时 {self.time_left}s"
                try:
                    control.update()
                except Exception:
                    pass
            if self.time_left <= 0:
                self._timeout_answer()
                return

    def _timeout_answer(self) -> None:
        """倒计时归零：按答错记录并进入下一题流程。"""
        if self.answered or self.question is None:
            return
        self.answered = True
        self.answer_correct = False
        self.notice = "时间到，本题按答错处理。"
        self._stop_timer()
        if self.current_type in (
            "spelling",
            "listening",
            "listening_spelling",
        ):
            self._record_answer(False)
        elif self.current_type in EXT_QUESTION_TYPES:
            self.selected = set()
            self._record_answer(False)
        else:
            self.selected = set()
            self._record_answer(False, missed=set(self.question.correct))
        self.render()

    def _eliminate_one(self, _event: Any = None) -> None:
        """入门档辅助：每题一次排除一个错误选项。"""
        if (
            self.answered
            or self.question is None
            or self.eliminate_used
            or self.difficulty != "intro"
            or self.current_type != "meaning"
        ):
            return
        wrong = [
            option
            for option in self.question.options
            if option not in self.question.correct
            and option not in self.session_eliminated
        ]
        if not wrong:
            return
        self.session_eliminated.add(self.rng.choice(wrong))
        self.eliminate_used = True
        self.selected -= self.session_eliminated
        self.render()

    def _retry_wrong_words(self, _event: Any = None) -> None:
        """只重做本轮答错过的单词。"""
        wrong_words = list(self.session_wrong_words)
        if not wrong_words:
            return
        self._start_session(
            len(wrong_words),
            retry_words=set(wrong_words),
            save_count=False,
        )

    def _show_wrong_review(self, _event: Any = None) -> None:
        """弹出本轮错题回顾，逐条列出单词、词性与义项。"""
        names = list(self.session_wrong_words)
        if not names:
            return
        lookup = {word.word.casefold(): word for word in self.words}
        rows: list[ft.Control] = []
        for index, name in enumerate(names, start=1):
            word = lookup.get(name.casefold())
            if word is None:
                rows.append(
                    ft.Row(
                        controls=[_text(f"{index}. {name}", 15, MUTED)],
                        spacing=8,
                    )
                )
                continue
            rows.append(
                ft.Container(
                    bgcolor=RED_SOFT,
                    border_radius=ft.BorderRadius.all(10),
                    padding=ft.Padding.symmetric(horizontal=12, vertical=9),
                    content=ft.Column(
                        controls=[
                            ft.Row(
                                controls=[
                                    _text(f"{index}.", 13, MUTED),
                                    _text(
                                        word.word,
                                        16,
                                        INK,
                                        weight=ft.FontWeight.BOLD,
                                    ),
                                    _pos_badge(word.pos, size=11),
                                ],
                                spacing=8,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            _text("、".join(word.meanings), 13, MUTED),
                        ],
                        spacing=4,
                        tight=True,
                    ),
                )
            )

        dialog = ft.AlertDialog(
            modal=True,
            title=ft.Text(
                f"本轮错题回顾（{len(names)} 个）",
                size=20,
                color=INK,
                weight=ft.FontWeight.BOLD,
            ),
            content=ft.Container(
                width=460,
                content=ft.Column(
                    controls=rows,
                    spacing=8,
                    tight=True,
                    scroll=ft.ScrollMode.AUTO if len(rows) > 4 else None,
                ),
                height=420 if len(rows) > 4 else None,
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("关闭", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                ft.FilledButton(
                    content=ft.Text(
                        "只重做这些错题",
                        size=16,
                        color=ft.Colors.WHITE,
                        weight=ft.FontWeight.BOLD,
                    ),
                    style=ft.ButtonStyle(animation_duration=90,
                        bgcolor=PINK,
                        color=ft.Colors.WHITE,
                        padding=ft.Padding.symmetric(horizontal=18, vertical=12),
                        shape=ft.RoundedRectangleBorder(radius=10),
                    ),
                    on_click=self._retry_from_review,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    def _retry_from_review(self, _event: Any = None) -> None:
        """关闭回顾弹窗后只重做本轮错题。"""
        self.page.pop_dialog()
        self._retry_wrong_words()

    def _restart_round(self, _event: Any = None) -> None:
        """按上次设置的题数重新开始普通一轮（重做错题后回到正常设置）。"""
        if self.session_retry_words is not None:
            count = self.settings.practice_count
        else:
            count = self.session_main_total or self.settings.practice_count
        self._start_session(count)

    def _submit(self, _event: Any = None) -> None:
        """提交当前题目答案，按题型分别处理。"""
        if self.answered or self.question is None:
            return
        if self.session_total is None:
            return
        if self.current_type in ("spelling", "listening_spelling"):
            self._submit_spelling()
            return
        if self.current_type == "listening":
            self._submit_listening()
            return
        if not self.selected:
            self.notice = "请至少选择一个选项。"
            self.render()
            return

        correct = set(self.question.correct)
        is_correct = self.selected == correct
        self.answered = True
        self.answer_correct = is_correct
        self.notice = ""
        self._stop_timer()
        # 仅词义/语境题记录漏选义项；拓展专项题的选项是形式或搭配，不混入漏选义项统计
        if self.current_type in ("meaning", "sense"):
            self._record_answer(is_correct, missed=correct - self.selected)
        else:
            self._record_answer(is_correct)
        self.render()
        self._maybe_auto_next()

    def _on_spelling_change(self, event: Any) -> None:
        """记录拼写题的输入内容，不触发整页重绘。"""
        self.spelling_input = event.control.value or ""

    def _submit_spelling(self) -> None:
        """提交拼写题答案，忽略大小写和首尾空白。"""
        if self.answered or self.question is None:
            return
        if self.session_total is None:
            return
        answer = self.spelling_input.strip()
        if not answer:
            self.notice = "请输入单词的英文拼写。"
            self.render()
            return
        is_correct = answer.casefold() == self.question.target.word.casefold()
        self.answered = True
        self.answer_correct = is_correct
        self.notice = ""
        self._stop_timer()
        self._record_answer(is_correct)
        self.render()
        self._maybe_auto_next()

    def _submit_listening(self) -> None:
        """提交听音选词答案。"""
        if self.answered or self.question is None:
            return
        if self.session_total is None:
            return
        if not self.listening_selected:
            self.notice = "请先选择一个单词。"
            self.render()
            return
        is_correct = self.listening_selected == self.question.target.word
        self.answered = True
        self.answer_correct = is_correct
        self.notice = ""
        self._stop_timer()
        self._record_answer(is_correct)
        self.render()
        self._maybe_auto_next()

    def _select_listening_option(self, option: str) -> None:
        """选择听音选词题的一个单词选项。"""
        if self.answered:
            return
        self.listening_selected = option
        self.notice = ""
        self.render()

    def _play_pronunciation(self, word: str) -> bool:
        """尝试调用系统语音工具朗读单词，成功启动返回 True。"""
        commands = (
            ["espeak-ng", "-v", "en-us", "-s", "135", word],
            ["espeak", "-v", "en-us", "-s", "135", word],
            ["spd-say", "-l", "en", "-r", "-30", word],
        )
        for command in commands:
            if shutil.which(command[0]) is None:
                continue
            try:
                subprocess.Popen(
                    command,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                continue
            return True
        return False

    def _play_current_word(self, _event: Any = None) -> None:
        """播放当前听音题单词的读音；精通档每题只播一次。"""
        if self.question is None:
            return
        if (
            self.listening_plays_left is not None
            and self.listening_plays_left <= 0
        ):
            self.notice = "精通难度下每题读音只播放一次。"
            self.render()
            return
        if self._play_pronunciation(self.question.target.word):
            if self.listening_plays_left is not None:
                self.listening_plays_left -= 1
            if self.notice:
                self.notice = ""
            self.render()
        else:
            self.notice = (
                "当前系统未找到可用的语音播放工具"
                "（需要 espeak-ng、espeak 或 spd-say）。"
            )
            self.render()

    def _next(self, _event: Any = None) -> None:
        """进入下一题；本轮已完成时不再生成新题。"""
        if self.session_total is None or self._session_finished():
            return
        self._next_question()
        self.render()

    def _dont_know(self, _event: Any = None) -> None:
        """放弃本题：词义题清空选择并记全部漏选，其它题型直接记答错。"""
        if self.answered or self.question is None:
            return
        if self.session_total is None:
            return
        self.answered = True
        self.notice = ""
        self.answer_correct = False
        self._stop_timer()
        if self.current_type in (
            "spelling",
            "listening",
            "listening_spelling",
        ):
            self._record_answer(False)
            self.render()
            self._maybe_auto_next()
            return
        self.selected = set()
        if self.current_type in EXT_QUESTION_TYPES:
            self._record_answer(False)
            self.render()
            self._maybe_auto_next()
            return
        self._record_answer(False, missed=set(self.question.correct))
        self.render()
        self._maybe_auto_next()

    def _dont_know_row(self, on_click: Any) -> ft.Container:
        """创建词义题和情景题共用的“不知道”行。"""
        return ft.Container(ink=True,
            bgcolor=CARD,
            border=ft.Border.all(1, BORDER),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            tooltip="选择后本题按答错处理",
            on_click=on_click,
            content=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.HELP_OUTLINE,
                        size=18,
                        color=MUTED,
                    ),
                    _text(
                        "不知道",
                        13,
                        MUTED,
                        weight=ft.FontWeight.W_600,
                    ),
                    ft.Container(expand=True),
                    _text(
                        "直接看答案，本题记为答错",
                        11,
                        MUTED,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _confirm_reset(self, word: str) -> None:
        """弹窗确认是否重置单个单词的统计。"""
        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Text(
                "重置单词记录",
                size=20,
                color=INK,
                weight=ft.FontWeight.BOLD,
            ),
            content=ft.Column(
                controls=[
                    ft.Text(
                        f"将清空 “{word}” 的作答次数、正确率和漏选统计。",
                        size=16,
                        color=INK,
                    ),
                    ft.Text("此操作无法撤销。", size=14, color=MUTED),
                ],
                spacing=6,
                tight=True,
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                ft.FilledButton(
                    content=ft.Text(
                        "重置",
                        size=16,
                        color=ft.Colors.WHITE,
                        weight=ft.FontWeight.BOLD,
                    ),
                    style=ft.ButtonStyle(animation_duration=90,
                        bgcolor=RED,
                        color=ft.Colors.WHITE,
                        padding=ft.Padding.symmetric(horizontal=18, vertical=12),
                        shape=ft.RoundedRectangleBorder(radius=10),
                    ),
                    on_click=lambda _event: self._reset_word(word),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    def _reset_word(self, word: str) -> None:
        """确认后删除该单词的作答记录。"""
        self.page.pop_dialog()
        self.stats.reset(word)
        self.selected_book_words.discard(word.casefold())
        self.render()

    def _confirm_delete_selected(self, keys: set[str]) -> None:
        """弹窗确认批量删除选中的错题记录。"""
        if not keys:
            return
        count = len(keys)
        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Text(
                "删除错题记录",
                size=20,
                color=INK,
                weight=ft.FontWeight.BOLD,
            ),
            content=ft.Column(
                controls=[
                    ft.Text(
                        f"将删除选中的 {count} 个单词的作答次数、正确率和漏选统计。",
                        size=16,
                        color=INK,
                    ),
                    ft.Text(
                        "词库中的单词不会被删除。此操作无法撤销。",
                        size=14,
                        color=AMBER,
                    ),
                ],
                spacing=6,
                tight=True,
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                ft.FilledButton(
                    content=ft.Text(
                        "删除",
                        size=16,
                        color=ft.Colors.WHITE,
                        weight=ft.FontWeight.BOLD,
                    ),
                    style=ft.ButtonStyle(animation_duration=90,
                        bgcolor=RED,
                        color=ft.Colors.WHITE,
                        padding=ft.Padding.symmetric(horizontal=18, vertical=12),
                        shape=ft.RoundedRectangleBorder(radius=10),
                    ),
                    on_click=lambda _event: self._delete_selected(keys),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    def _delete_selected(self, keys: set[str]) -> None:
        """执行批量删除，并同步清理页面中的选中状态。"""
        self.page.pop_dialog()
        self.stats.remove_many(keys)
        self.selected_book_words -= keys
        self.render()

    # -- 渲染 --------------------------------------------------------------

    def render(self) -> None:
        """按当前视图重建整页内容。"""
        self.option_boxes = {}
        self.root.width = self._content_width()
        controls: list[ft.Control] = [self._header()]

        if self.view == "quiz":
            controls.extend(self._quiz_view())
        elif self.view == "book":
            controls.extend(self._book_view())
        elif self.view == "words":
            controls.extend(self._library_view())
        elif self.view == "sentence":
            controls.extend(self._sentence_view())
        elif self.view == "recite":
            controls.extend(self._recite_view())
        else:
            controls.extend(self._library_view())

        self.root.controls = controls
        self.page.update()

    def _header(self) -> ft.Container:
        has_logo = (ASSETS_DIR / "icon.png").is_file()
        brand = ft.Row(
            controls=[
                ft.Container(
                    width=52,
                    height=52,
                    bgcolor=None if has_logo else PINK,
                    border_radius=ft.BorderRadius.all(13),
                    clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                    shadow=ft.BoxShadow(
                        blur_radius=12 if has_logo else 14,
                        color=ft.Colors.with_opacity(
                            0.18 if has_logo else 0.30, PINK
                        ),
                        offset=ft.Offset(0, 4),
                    ),
                    alignment=ft.Alignment.CENTER,
                    content=(
                        ft.Image(
                            src="icon.png",
                            width=52,
                            height=52,
                            fit=ft.BoxFit.CONTAIN,
                        )
                        if has_logo
                        else ft.Icon(
                            ft.Icons.MENU_BOOK_ROUNDED,
                            size=26,
                            color=ft.Colors.WHITE,
                        )
                    ),
                ),
                ft.Column(
                    controls=[
                        _text(APP_TITLE, 28, INK, weight=ft.FontWeight.BOLD),
                        _text(
                            f"{len(self.books)} 个词库 · {len(self.words)} 个单词",
                            13,
                            MUTED,
                        ),
                    ],
                    spacing=3,
                ),
            ],
            spacing=12,
            expand=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # 顶部导航固定为五个入口，采用胶囊分段条样式
        nav_tabs = ft.Container(
            bgcolor=NEUTRAL_BG,
            border=ft.Border.all(1, BORDER),
            border_radius=ft.BorderRadius.all(14),
            padding=ft.Padding.all(3),
            content=ft.Row(
                controls=[
                    self._nav_button("练习", ft.Icons.QUIZ_OUTLINED, "quiz"),
                    self._nav_button(
                        "情景",
                        ft.Icons.AUTO_STORIES_OUTLINED,
                        "sentence",
                    ),
                    self._nav_button("错题本", ft.Icons.FACT_CHECK_OUTLINED, "book"),
                    self._nav_button(
                        "词库",
                        ft.Icons.LIBRARY_BOOKS_OUTLINED,
                        "words",
                    ),
                ],
                spacing=2,
            ),
        )
        navigation = ft.Row(
            controls=[
                nav_tabs,
                ft.Container(width=4),
                self._recite_entry_button(),
                self._import_button(),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        return ft.Container(
            bgcolor=CARD,
            border=ft.Border.all(1, BORDER),
            border_radius=ft.BorderRadius.all(18),
            shadow=_card_shadow(),
            padding=ft.Padding.symmetric(horizontal=20, vertical=14),
            content=ft.Row(
                controls=[brand, navigation],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _nav_button(self, label: str, icon: str, view: str) -> ft.TextButton:
        active = self.view == view
        color = PINK_DARK if active else MUTED
        return ft.TextButton(
            content=ft.Row(
                controls=[
                    ft.Icon(icon, size=18, color=color),
                    ft.Text(
                        label,
                        size=14,
                        color=color,
                        weight=ft.FontWeight.W_600 if active else ft.FontWeight.W_500,
                    ),
                ],
                spacing=6,
                tight=True,
            ),
            style=ft.ButtonStyle(
                bgcolor={
                    ft.ControlState.HOVERED: PINK_HOVER if not active else CARD,
                    ft.ControlState.DEFAULT: CARD if active else "#00000000",
                },
                side=ft.BorderSide(
                    1, PINK if active else ft.Colors.TRANSPARENT
                ),
                overlay_color={
                    ft.ControlState.HOVERED: ft.Colors.with_opacity(0.10, PINK),
                    ft.ControlState.PRESSED: ft.Colors.with_opacity(0.22, PINK),
                },
                animation_duration=120,
                padding=ft.Padding.symmetric(horizontal=11, vertical=9),
                shape=ft.RoundedRectangleBorder(radius=11),
            ),
            on_click=lambda _event: self._switch_view(view),
        )

    def _recite_entry_button(self) -> ft.FilledButton:
        """顶部明显的「背单词」入口按钮；处于背单词模式时使用深色高亮。"""
        active = self.view == "recite"
        return ft.FilledButton(
            content=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.MENU_BOOK_ROUNDED,
                        size=18,
                        color=ft.Colors.WHITE,
                    ),
                    ft.Text(
                        "背单词",
                        size=14.5,
                        color=ft.Colors.WHITE,
                        weight=ft.FontWeight.BOLD,
                    ),
                ],
                spacing=6,
            ),
            style=ft.ButtonStyle(
                bgcolor={
                    ft.ControlState.HOVERED: PINK_DARK,
                    ft.ControlState.DEFAULT: PINK_DARK if active else PINK,
                },
                color=ft.Colors.WHITE,
                overlay_color=ft.Colors.with_opacity(0.30, ft.Colors.WHITE),
                animation_duration=120,
                padding=ft.Padding.symmetric(horizontal=11, vertical=10),
                shape=ft.RoundedRectangleBorder(radius=12),
            ),
            tooltip=(
                "正在背单词模式，点击回到词库选择"
                if active
                else "进入背单词模式"
            ),
            on_click=lambda _event: self._enter_recite(),
        )

    def _import_button(self) -> ft.TextButton:
        return ft.TextButton(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.ADD_ROUNDED, size=18, color=PINK_DARK),
                    ft.Text(
                        "添加词汇",
                        size=14.5,
                        color=PINK_DARK,
                        weight=ft.FontWeight.W_600,
                    ),
                ],
                spacing=6,
            ),
            style=ft.ButtonStyle(
                bgcolor={
                    ft.ControlState.HOVERED: PINK_HOVER,
                    ft.ControlState.DEFAULT: CARD,
                },
                side=ft.BorderSide(width=1, color=BORDER),
                animation_duration=120,
                overlay_color=ft.Colors.with_opacity(0.22, PINK),
                padding=ft.Padding.symmetric(horizontal=11, vertical=10),
                shape=ft.RoundedRectangleBorder(radius=12),
            ),
            on_click=lambda _event: self._open_import_dialog(),
        )

    # -- 背单词模式 --------------------------------------------------------

    def _clear_recite_state(self) -> None:
        """清理背单词模式的临时选择和遮盖状态。"""
        self.recite_stage = "group"
        self.recite_group_key = None
        self.recite_book_id = None
        self.recite_mask_mode = "meaning"
        self.recite_revealed = set()

    def _enter_recite(self) -> None:
        """进入背单词模式，首先进入分组选择。"""
        if self.view != "recite":
            self.recite_return_view = self.view
        self.view = "recite"
        self._clear_recite_state()
        self.render()

    def _exit_recite(self) -> None:
        """退出背单词模式，返回进入前的页面。"""
        target = (
            self.recite_return_view
            if self.recite_return_view in ("quiz", "book", "words", "sentence")
            else "quiz"
        )
        self._switch_view(target)

    def _recite_current_book(self) -> WordBook | None:
        if self.recite_book_id is None:
            return None
        return self.store.get_book(self.recite_book_id)

    def _recite_select_group(self, group_key: str) -> None:
        """选择分组后进入该分组的词库选择。"""
        if not self._valid_group_key(group_key):
            return
        self.recite_group_key = group_key
        self.recite_stage = "book"
        self.recite_book_id = None
        self.recite_revealed = set()
        self.render()

    def _recite_back_to_groups(self) -> None:
        """返回分组选择。"""
        self.recite_stage = "group"
        self.recite_group_key = None
        self.recite_book_id = None
        self.recite_revealed = set()
        self.render()

    def _recite_select_book(self, book_id: str) -> None:
        """选择词库后直接进入词条浏览，遮盖方式可在顶部直接切换。"""
        book = self.store.get_book(book_id)
        if book is None:
            self.recite_book_id = None
            self.recite_revealed = set()
            if self._valid_group_key(self.recite_group_key):
                self.recite_stage = "book"
            else:
                self.recite_stage = "group"
                self.recite_group_key = None
            self.render()
            return
        group_books = {
            item.id
            for item in self._books_for_group_key(self.recite_group_key)
        }
        if not self._valid_group_key(self.recite_group_key) or book.id not in group_books:
            self.recite_group_key = self._group_key_for_book(book.id)
        self.recite_book_id = book.id
        self.recite_stage = "study"
        self.recite_revealed = set()
        self.render()

    def _recite_back_to_books(self) -> None:
        """返回当前分组的词库选择，保留当前遮盖方式偏好。"""
        if not self._valid_group_key(self.recite_group_key):
            self._recite_back_to_groups()
            return
        self.recite_stage = "book"
        self.recite_book_id = None
        self.recite_revealed = set()
        self.render()

    def _recite_set_mask_mode(self, mode: str) -> None:
        """在词条浏览页直接切换遮盖释义或遮盖单词，无需退出。"""
        if mode not in ("meaning", "word"):
            return
        if self._recite_current_book() is None:
            self._recite_back_to_books()
            return
        if self.recite_stage == "study" and mode == self.recite_mask_mode:
            return
        self.recite_mask_mode = mode
        self.recite_stage = "study"
        self.recite_revealed = set()
        self.render()

    def _recite_key(self, word: Word) -> str:
        return f"{self.recite_book_id}:{word.word.casefold()}"

    def _recite_view(self) -> list[ft.Control]:
        """根据背单词模式阶段渲染分组选择、词库选择或词条浏览。"""
        if self.recite_stage == "study":
            if self._recite_current_book() is not None:
                return self._recite_study_view()
            self.recite_book_id = None
            self.recite_revealed = set()
            if self._valid_group_key(self.recite_group_key):
                self.recite_stage = "book"
            else:
                self.recite_stage = "group"
                self.recite_group_key = None
        if self.recite_stage == "book":
            if not self._valid_group_key(self.recite_group_key):
                self.recite_stage = "group"
                self.recite_group_key = None
                return [self._recite_group_select_card()]
            return [self._recite_book_select_card()]
        return [self._recite_group_select_card()]

    def _recite_exit_button(self) -> ft.TextButton:
        return ft.TextButton(
            content=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.CLOSE_ROUNDED,
                        size=16,
                        color=PINK_DARK,
                    ),
                    ft.Text(
                        "退出背单词",
                        size=15,
                        color=PINK_DARK,
                        weight=ft.FontWeight.W_600,
                    ),
                ],
                spacing=4,
            ),
            on_click=lambda _event: self._exit_recite(),
        )

    def _recite_group_row(
        self,
        group_key: str,
        title: str,
        icon: str,
        books: list[WordBook],
    ) -> ft.Container:
        """创建背单词分组选择中的一行。"""
        word_count = sum(len(book.words) for book in books)
        return ft.Container(ink=True,
            bgcolor=NEUTRAL_BG,
            border=ft.Border.all(1, BORDER),
            border_radius=ft.BorderRadius.all(14),
            padding=ft.Padding.symmetric(horizontal=16, vertical=12),
            content=ft.Row(
                controls=[
                    ft.Container(
                        width=38,
                        height=38,
                        bgcolor=PINK_SOFT,
                        border_radius=ft.BorderRadius.all(10),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Icon(icon, size=20, color=PINK_DARK),
                    ),
                    ft.Column(
                        controls=[
                            ft.Row(
                                controls=[
                                    _text(
                                        title,
                                        16,
                                        INK,
                                        weight=ft.FontWeight.W_600,
                                    ),
                                    _pill(
                                        f"{len(books)} 个词库 · {word_count} 个单词",
                                        PINK_DARK,
                                        PINK_SOFT,
                                    ),
                                ],
                                spacing=8,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                wrap=True,
                            ),
                            _text(
                                self._group_books_preview(books),
                                12,
                                MUTED,
                            ),
                        ],
                        spacing=6,
                        expand=True,
                    ),
                    ft.Icon(
                        ft.Icons.CHEVRON_RIGHT,
                        size=22,
                        color=PINK,
                    ),
                ],
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            on_click=lambda _event, key=group_key: self._recite_select_group(
                key
            ),
            tooltip=f"选择分组「{title}」",
        )

    def _recite_group_select_card(self) -> ft.Container:
        """背单词第一步：先选择分组。"""
        group_rows: list[ft.Control] = []
        specs: list[tuple[str, str, str, list[WordBook]]] = []
        for group in self.store.root_groups():
            books = self._group_subtree_books(group)
            specs.append(
                (
                    f"group:{group.id}",
                    group.name,
                    ft.Icons.FOLDER_OUTLINED,
                    books,
                )
            )
        ungrouped = self._ungrouped_books()
        if ungrouped:
            specs.append(
                (
                    "ungrouped",
                    "未分组",
                    ft.Icons.BOOK_OUTLINED,
                    ungrouped,
                )
            )
        for index, spec in enumerate(specs):
            if index > 0:
                group_rows.append(ft.Container(height=1, bgcolor=BORDER))
            group_rows.append(self._recite_group_row(*spec))

        header = ft.Row(
            controls=[
                ft.Column(
                    controls=[
                        _text(
                            "背单词 · 选择分组",
                            22,
                            INK,
                            weight=ft.FontWeight.BOLD,
                        ),
                        _text(
                            "先选择分组，再选择分组中的词库开始背词，"
                            "不会影响原有练习进度。",
                            13,
                            MUTED,
                        ),
                    ],
                    spacing=3,
                    expand=True,
                ),
                self._recite_exit_button(),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        return _card(
            ft.Column(
                controls=[
                    header,
                    ft.Container(height=1, bgcolor=BORDER),
                    *group_rows,
                ],
                spacing=10,
            ),
            padding=24,
        )

    def _recite_book_select_card(self) -> ft.Container:
        """背单词第二步：选择当前分组内的子分组与词库（文件夹式钻取）。"""
        group_key = self.recite_group_key
        books = self._books_for_group_key(group_key)
        opened = self._opened_group(group_key)
        if opened is not None:
            group_title = " / ".join(
                g.name for g in self.store.group_path(opened.id)
            )
            child_groups = self.store.child_groups(opened.id)
        else:
            group_title = "未分组"
            child_groups = []

        rows: list[ft.Control] = []
        for child in child_groups:
            if rows:
                rows.append(ft.Container(height=1, bgcolor=BORDER))
            rows.append(
                self._recite_group_row(
                    f"group:{child.id}",
                    child.name,
                    ft.Icons.FOLDER_OUTLINED,
                    self._group_subtree_books(child),
                )
            )
        if not books and not child_groups:
            rows.append(
                ft.Container(
                    bgcolor=NEUTRAL_BG,
                    border_radius=ft.BorderRadius.all(10),
                    padding=ft.Padding.symmetric(
                        horizontal=14, vertical=14
                    ),
                    content=_text(
                        "该分组中还没有词库或子分组，请点击「重选分组」，"
                        "或到「词库与分组」页面编辑该分组。",
                        12,
                        MUTED,
                    ),
                )
            )
        elif not books:
            rows.append(
                ft.Container(
                    bgcolor=NEUTRAL_BG,
                    border_radius=ft.BorderRadius.all(10),
                    padding=ft.Padding.symmetric(
                        horizontal=14, vertical=14
                    ),
                    content=_text(
                        "该分组直接包含的词库为空，可进入上方子分组继续选择。",
                        12,
                        MUTED,
                    ),
                )
            )
        for index, book in enumerate(books):
            if rows:
                rows.append(ft.Container(height=1, bgcolor=BORDER))
            rows.append(
                ft.Container(ink=True,
                    bgcolor=NEUTRAL_BG,
                    border=ft.Border.all(1, BORDER),
                    border_radius=ft.BorderRadius.all(14),
                    padding=ft.Padding.symmetric(
                        horizontal=16, vertical=12
                    ),
                    content=ft.Row(
                        controls=[
                            ft.Container(
                                width=38,
                                height=38,
                                bgcolor=PINK_SOFT,
                                border_radius=ft.BorderRadius.all(10),
                                alignment=ft.Alignment.CENTER,
                                content=ft.Icon(
                                    ft.Icons.BOOK_OUTLINED,
                                    size=20,
                                    color=PINK_DARK,
                                ),
                            ),
                            ft.Column(
                                controls=[
                                    ft.Row(
                                        controls=[
                                            _text(
                                                book.name,
                                                16,
                                                INK,
                                                weight=ft.FontWeight.W_600,
                                            ),
                                            _pill(
                                                f"{len(book.words)} 个单词",
                                                PINK_DARK,
                                                PINK_SOFT,
                                            ),
                                        ],
                                        spacing=8,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                        wrap=True,
                                    ),
                                    _text(
                                        f"所属分组：{group_title}",
                                        12,
                                        MUTED,
                                    ),
                                ],
                                spacing=6,
                                expand=True,
                            ),
                            ft.Icon(
                                ft.Icons.CHEVRON_RIGHT,
                                size=22,
                                color=PINK,
                            ),
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    on_click=lambda _event, b=book.id: self._recite_select_book(b),
                    tooltip=f"选择词库「{book.name}」",
                )
            )

        if opened is not None and opened.parent_id:
            back_label = "返回上级"
            back_handler = lambda _event, key=f"group:{opened.parent_id}": (
                self._recite_select_group(key)
            )
        else:
            back_label = "重选分组"
            back_handler = lambda _event: self._recite_back_to_groups()
        top_row = ft.Row(
            controls=[
                ft.TextButton(
                    content=ft.Row(
                        controls=[
                            ft.Icon(
                                ft.Icons.ARROW_BACK_OUTLINED,
                                size=16,
                                color=PINK_DARK,
                            ),
                            ft.Text(
                                back_label,
                                size=15,
                                color=PINK_DARK,
                                weight=ft.FontWeight.W_600,
                            ),
                        ],
                        spacing=4,
                    ),
                    on_click=back_handler,
                ),
                self._recite_exit_button(),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        title = ft.Column(
            controls=[
                _text(
                    "背单词 · 选择词库",
                    22,
                    INK,
                    weight=ft.FontWeight.BOLD,
                ),
                _text(
                    f"当前分组：{group_title} · 共 {len(books)} 个词库"
                    + (
                        f" · {len(child_groups)} 个子分组"
                        if child_groups
                        else ""
                    ),
                    13,
                    MUTED,
                ),
            ],
            spacing=3,
        )
        return _card(
            ft.Column(
                controls=[
                    top_row,
                    title,
                    ft.Container(height=1, bgcolor=BORDER),
                    *rows,
                ],
                spacing=10,
            ),
            padding=24,
        )

    def _recite_study_view(self) -> list[ft.Control]:
        """按当前遮盖方式显示词条列表，可在顶部直接切换遮盖意思或单词。"""
        book = self._recite_current_book()
        assert book is not None
        words = list(book.words)
        valid_keys = {self._recite_key(word) for word in words}
        self.recite_revealed &= valid_keys

        mode_label = (
            "隐藏单词释义"
            if self.recite_mask_mode == "meaning"
            else "隐藏单词本身"
        )
        count_text = _text(
            f"已显示 {len(self.recite_revealed)} / {len(words)}",
            12,
            MUTED,
        )

        def show_all(_event: Any = None) -> None:
            self.recite_revealed |= valid_keys
            self.render()

        def hide_all(_event: Any = None) -> None:
            self.recite_revealed.clear()
            self.render()

        top_card = _card(
            ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Column(
                                controls=[
                                    _text(
                                        f"背单词 · {book.name}",
                                        20,
                                        INK,
                                        weight=ft.FontWeight.BOLD,
                                    ),
                                    _text(
                                        f"当前方式：{mode_label} · 共 {len(words)} 个词条",
                                        12,
                                        MUTED,
                                    ),
                                ],
                                spacing=3,
                                expand=True,
                            ),
                            self._segmented_control(
                                [
                                    ("遮盖意思", "meaning"),
                                    ("遮盖单词", "word"),
                                ],
                                self.recite_mask_mode,
                                self._recite_set_mask_mode,
                                tooltip="直接切换遮盖中文意思或遮盖英文单词",
                            ),
                            ft.TextButton(
                                content=ft.Text(
                                    "换词库",
                                    size=14,
                                    color=PINK_DARK,
                                    weight=ft.FontWeight.W_600,
                                ),
                                on_click=lambda _event: (
                                    self._recite_back_to_books()
                                ),
                            ),
                            self._recite_exit_button(),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(
                        bgcolor=AMBER_SOFT,
                        border_radius=ft.BorderRadius.all(10),
                        padding=ft.Padding.symmetric(
                            horizontal=12, vertical=8
                        ),
                        content=_text(
                            "点击被遮盖的区域显示内容，再次单击同一区域重新遮盖。",
                            12,
                            AMBER,
                        ),
                    ),
                    ft.Row(
                        controls=[
                            self._tool_button(
                                "全部显示",
                                ft.Icons.VISIBILITY_OUTLINED,
                                show_all,
                            ),
                            self._tool_button(
                                "全部遮盖",
                                ft.Icons.VISIBILITY_OFF_OUTLINED,
                                hide_all,
                            ),
                            self._tool_button(
                                "收起拓展" if self.recite_show_ext else "显示拓展",
                                ft.Icons.AUTO_AWESOME_OUTLINED,
                                self._toggle_recite_ext,
                            ),
                            ft.Container(expand=True),
                            count_text,
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=10,
            ),
            padding=20,
        )

        if not words:
            empty = _card(
                ft.Column(
                    controls=[
                        ft.Icon(
                            ft.Icons.LIBRARY_BOOKS_OUTLINED,
                            size=42,
                            color=PINK,
                        ),
                        _text(
                            "该词库中还没有单词",
                            19,
                            INK,
                            weight=ft.FontWeight.BOLD,
                        ),
                        _text(
                            "可以换一个词库，或退出后到「词库」页面添加词汇。",
                            13,
                            MUTED,
                            text_align=ft.TextAlign.CENTER,
                        ),
                    ],
                    spacing=10,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=36,
            )
            return [top_card, empty]

        meaning_hidden = self.recite_mask_mode == "meaning"
        first_label = (
            "单词" if meaning_hidden else "英文单词（点击显示 / 遮盖）"
        )
        second_label = (
            "中文意思（点击显示 / 遮盖）"
            if meaning_hidden
            else "中文意思与词性"
        )
        first_flex = 2 if meaning_hidden else 2
        second_flex = 5
        def build_header() -> ft.Container:
            """每列各建一份表头，避免同一控件被挂载多次。"""
            return ft.Container(
                bgcolor=NEUTRAL_BG,
                border_radius=ft.BorderRadius.all(8),
                padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                content=ft.Row(
                    controls=[
                        ft.Container(
                            expand=first_flex,
                            content=_text(first_label, 11, MUTED, weight=ft.FontWeight.W_600),
                        ),
                        ft.Container(
                            expand=second_flex,
                            content=_text(
                                second_label,
                                11,
                                MUTED,
                                weight=ft.FontWeight.W_600,
                            ),
                        ),
                    ],
                    spacing=12,
                ),
            )

        columns = self._recite_columns()
        self._last_recite_columns = columns

        def build_rows(subset: list[Word]) -> list[ft.Control]:
            """生成一段词条行，行间用细分隔线衔接。"""
            items: list[ft.Control] = []
            for index, word in enumerate(subset):
                if index > 0:
                    items.append(ft.Container(height=1, bgcolor=BORDER))
                items.append(
                    self._recite_row(
                        word,
                        count_text,
                        len(words),
                        first_flex,
                        second_flex,
                        stacked=columns > 1,
                    )
                )
            return items

        if columns <= 1:
            body: ft.Control = ft.Column(
                controls=[build_header(), *build_rows(words)],
                spacing=6,
            )
        else:
            # 宽屏时按列排布，列内上下读、列间从左到右，词多时不必一直下滑
            per_column = (len(words) + columns - 1) // columns
            column_controls: list[ft.Control] = []
            for index in range(columns):
                chunk = words[index * per_column:(index + 1) * per_column]
                if not chunk:
                    continue
                column_controls.append(
                    ft.Column(
                        controls=[build_header(), *build_rows(chunk)],
                        spacing=6,
                        expand=True,
                    )
                )
            body = ft.Row(
                controls=column_controls,
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.START,
            )
        return [
            top_card,
            _card(body, padding=18),
        ]

    def _toggle_recite_ext(self, _event: Any = None) -> None:
        self.recite_show_ext = not self.recite_show_ext
        self.render()

    def _wrap_recite_row_with_ext(
        self,
        base_row: ft.Container,
        word: Word,
    ) -> ft.Container:
        if not self.recite_show_ext:
            return base_row
        panel = self._extension_panel(word.word)
        if panel is None:
            return base_row
        return ft.Container(
            padding=ft.Padding.symmetric(vertical=2),
            content=ft.Column(
                controls=[base_row, panel],
                spacing=6,
            ),
        )

    def _recite_row(
        self,
        word: Word,
        count_text: ft.Text,
        total: int,
        word_flex: int,
        detail_flex: int,
        stacked: bool = False,
    ) -> ft.Container:
        """创建一行词条：一块可见内容与一块可点击切换遮盖的区域。

        stacked 为 True 时改为上下堆叠，用于宽屏多列布局，避免窄列把单词挤断。
        """
        key = self._recite_key(word)
        meaning_hidden = self.recite_mask_mode == "meaning"
        box = ft.Container(ink=True,
            expand=None if stacked else (
                word_flex if not meaning_hidden else detail_flex
            ),
            border_radius=ft.BorderRadius.all(10),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            on_click=None,
            tooltip="单击显示，再次单击遮盖",
        )

        def render_cover() -> None:
            revealed = key in self.recite_revealed
            if revealed:
                box.bgcolor = PINK_SOFT
                box.border = ft.Border.all(
                    1, ft.Colors.with_opacity(0.35, PINK)
                )
                if meaning_hidden:
                    value_controls: list[ft.Control] = [
                        _text(
                            _meaning_pos_text(word),
                            16,
                            INK,
                            weight=ft.FontWeight.BOLD,
                            expand=True,
                        )
                    ]
                else:
                    value_controls = [
                        _text(
                            word.word,
                            18,
                            INK,
                            weight=ft.FontWeight.BOLD,
                            expand=True,
                        )
                    ]
                value_controls.append(
                    ft.Icon(
                        ft.Icons.VISIBILITY_OUTLINED,
                        size=17,
                        color=PINK,
                    )
                )
                box.content = ft.Row(
                    controls=value_controls,
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            else:
                box.bgcolor = NEUTRAL_BG
                box.border = ft.Border.all(1.5, BORDER)
                hint = (
                    "点击查看释义" if meaning_hidden else "点击查看单词"
                )
                box.content = ft.Row(
                    controls=[
                        ft.Icon(
                            ft.Icons.VISIBILITY_OFF_OUTLINED,
                            size=18,
                            color=INK,
                        ),
                        _text(hint, 14, INK, weight=ft.FontWeight.BOLD),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )

        def toggle_cover(_event: Any) -> None:
            if key in self.recite_revealed:
                self.recite_revealed.discard(key)
            else:
                self.recite_revealed.add(key)
            render_cover()
            count_text.value = f"已显示 {len(self.recite_revealed)} / {total}"
            self.page.update()

        render_cover()
        box.on_click = toggle_cover

        if meaning_hidden:
            visible_word = ft.Container(
                expand=None if stacked else word_flex,
                content=ft.Row(
                    controls=[
                        _text(
                            word.word,
                            17,
                            INK,
                            weight=ft.FontWeight.BOLD,
                        ),
                        _pos_badge(word.pos, size=12),
                    ],
                    spacing=8,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
            inner: ft.Control = (
                ft.Column(
                    controls=[visible_word, box],
                    spacing=6,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                )
                if stacked
                else ft.Row(
                    controls=[visible_word, box],
                    spacing=12,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )
            return self._wrap_recite_row_with_ext(
                ft.Container(
                    padding=ft.Padding.symmetric(vertical=2),
                    content=inner,
                ),
                word,
            )

        visible_meanings = ft.Container(
            expand=None if stacked else detail_flex,
            content=ft.Column(
                controls=[
                    _text(
                        _meaning_pos_text(word),
                        15,
                        INK,
                        weight=ft.FontWeight.BOLD,
                    ),
                    _pos_badge(word.pos, size=12),
                ],
                spacing=3,
            ),
        )
        return self._wrap_recite_row_with_ext(
            ft.Container(
                padding=ft.Padding.symmetric(vertical=2),
                content=(
                    ft.Column(
                        controls=[box, visible_meanings],
                        spacing=6,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    )
                    if stacked
                    else ft.Row(
                        controls=[box, visible_meanings],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    )
                ),
            ),
            word,
        )

    def _open_import_dialog(self) -> None:
        """打开粘贴 AI 词汇的导入对话框，并选择目标词库。"""
        error_text = ft.Text("", size=14, color=RED, visible=False)

        def clear_error(_event: Any) -> None:
            if error_text.visible:
                error_text.visible = False
                self.page.update()

        # 默认导入到当前查看的词库，否则沿用上次选择的词库
        target_id = self.import_book_id
        if self.library_scope.startswith("book:"):
            scoped = self.store.get_book(self.library_scope[5:])
            if scoped is not None:
                target_id = scoped.id
        if self.store.get_book(target_id) is None:
            target_id = self.books[0].id

        target_group_key = self._group_key_for_book(target_id)
        target_hint = _text("", 12, MUTED)
        picker_box = ft.Container(content=None)

        def select_group(group_key: str) -> None:
            nonlocal target_group_key, target_id
            if group_key == target_group_key:
                return
            target_group_key = group_key
            if target_id not in {
                book.id for book in self._books_for_group_key(group_key)
            }:
                target_id = None
            clear_error(None)
            render_targets()
            self.page.update()

        def select_target(book_id: str) -> None:
            nonlocal target_id
            if book_id == target_id:
                return
            target_id = book_id
            clear_error(None)
            render_targets()
            self.page.update()

        def render_targets() -> None:
            target = self.store.get_book(target_id) if target_id else None
            target_hint.value = (
                f"已选目标词库：{target.name}"
                if target is not None
                else "请选择分组和词库"
            )
            picker_box.content = self._book_group_picker(
                target_group_key,
                f"book:{target.id}" if target is not None else "",
                on_select_group=select_group,
                on_select_book=select_target,
                include_all=False,
                empty_text="该分组中没有可选词库。",
            )

        render_targets()

        field = ft.TextField(
            width=480,
            multiline=True,
            min_lines=8,
            max_lines=14,
            autofocus=True,
            text_size=15,
            color=INK,
            bgcolor=NEUTRAL_BG,
            filled=True,
            fill_color=NEUTRAL_BG,
            border_color=BORDER,
            focused_border_color=PINK,
            border_radius=ft.BorderRadius.all(10),
            content_padding=ft.Padding.all(12),
            hint_text="在这里粘贴 AI 生成的 JSON...",
            hint_style=ft.TextStyle(size=14, color=MUTED),
            on_change=clear_error,
        )

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.ADD_ROUNDED, size=22, color=PINK),
                    ft.Text(
                        "添加词汇",
                        size=20,
                        color=INK,
                        weight=ft.FontWeight.BOLD,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            content=ft.Column(
                controls=[
                    ft.Text(
                        "支持完整词库、单词数组或单个单词对象，"
                        "也可以直接粘贴 AI 回复中的 JSON 代码块。",
                        size=14,
                        color=MUTED,
                    ),
                    _text(
                        "导入到词库（先选分组，再选组内词库）",
                        12,
                        INK,
                        weight=ft.FontWeight.W_600,
                    ),
                    target_hint,
                    picker_box,
                    field,
                    ft.Text(
                        '示例：{"word": "abandon", "pos": "vt.", '
                        '"meanings": ["放弃", "抛弃"]}',
                        size=12.5,
                        color=MUTED,
                        selectable=True,
                    ),
                    ft.Text(
                        "所有词库中已有的单词都会自动跳过，并在结果中列出。",
                        size=12.5,
                        color=AMBER,
                    ),
                    error_text,
                ],
                spacing=8,
                tight=True,
                width=520,
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                ft.FilledButton(
                    content=ft.Text(
                        "添加",
                        size=16,
                        color=ft.Colors.WHITE,
                        weight=ft.FontWeight.BOLD,
                    ),
                    style=ft.ButtonStyle(animation_duration=90,
                        bgcolor=PINK,
                        color=ft.Colors.WHITE,
                        padding=ft.Padding.symmetric(horizontal=20, vertical=12),
                        shape=ft.RoundedRectangleBorder(radius=10),
                    ),
                    on_click=lambda _event: self._handle_import(
                        field, error_text, target_id
                    ),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    def _handle_import(
        self,
        field: ft.TextField,
        error_text: ft.Text,
        target_id: str | None,
    ) -> None:
        """校验粘贴内容，保存有效单词到目标词库并刷新词库和句子库。"""
        if not target_id:
            error_text.value = "请先选择目标词库。"
            error_text.visible = True
            self.page.update()
            return
        book = self.store.get_book(target_id)
        if book is None:
            error_text.value = "目标词库不存在，可能已被删除。"
            error_text.visible = True
            self.page.update()
            return

        try:
            result = parse_import_text(field.value or "", self.words)
        except WordInputError as exc:
            error_text.value = str(exc)
            error_text.visible = True
            self.page.update()
            return

        if result.added:
            # 只有写入成功后才更新内存中的词库
            try:
                self.store.add_words_to_book(book.id, result.added)
            except (WordbookInputError, WordDataError) as exc:
                error_text.value = str(exc)
                error_text.visible = True
                self.page.update()
                return

            self.import_book_id = book.id
            # 单词列表变化后重新校验句子库，保留仍然有效的句子
            self.sentences, self.sentence_warnings = load_sentences(
                self.words, self.base_dir / "sentences.json"
            )

            if self.question is None and self.session_total is not None:
                self._next_question()

        self.page.pop_dialog()
        self.render()
        self._show_import_result(result, book.name)

    def _show_import_result(
        self,
        result: ImportResult,
        target_name: str = "",
    ) -> None:
        """用弹窗分别展示已添加、重复、错误和提示。"""
        sections: list[ft.Control] = []

        if result.added:
            title = f"已添加 {len(result.added)} 个单词"
            if target_name:
                title += f"到词库「{target_name}」"
            sections.append(
                self._import_section(
                    ft.Icons.CHECK_CIRCLE,
                    GREEN,
                    GREEN_SOFT,
                    title,
                    "、".join(word.word for word in result.added),
                )
            )
        if result.duplicates:
            sections.append(
                self._import_section(
                    ft.Icons.CONTENT_COPY,
                    AMBER,
                    AMBER_SOFT,
                    f"跳过 {len(result.duplicates)} 个重复单词",
                    "、".join(result.duplicates),
                )
            )
        if result.errors:
            sections.append(
                self._import_section(
                    ft.Icons.ERROR_OUTLINE,
                    RED,
                    RED_SOFT,
                    f"跳过 {len(result.errors)} 条格式错误",
                    "\n".join(result.errors),
                )
            )
        if result.warnings:
            sections.append(
                self._import_section(
                    ft.Icons.INFO_OUTLINE,
                    AMBER,
                    AMBER_SOFT,
                    f"有 {len(result.warnings)} 条提示",
                    "\n".join(result.warnings),
                )
            )
        if not sections:
            sections.append(_text("没有可添加的单词。", 13, MUTED))

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.PLAYLIST_ADD_CHECK,
                        size=22,
                        color=PINK,
                    ),
                    ft.Text(
                        "添加结果",
                        size=20,
                        color=INK,
                        weight=ft.FontWeight.BOLD,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            content=ft.Container(
                width=520,
                content=ft.Column(
                    controls=sections,
                    spacing=10,
                    tight=True,
                ),
            ),
            actions=[
                _primary_button(
                    "关闭",
                    ft.Icons.CHECK_ROUNDED,
                    lambda _event: self.page.pop_dialog(),
                )
            ],
            actions_alignment=ft.MainAxisAlignment.END,
            scrollable=True,
        )
        self.page.show_dialog(dialog)

    def _import_section(
        self,
        icon: str,
        color: str,
        bgcolor: str,
        title: str,
        detail: str,
    ) -> ft.Container:
        """创建导入结果弹窗中的一个分组。"""
        return ft.Container(
            bgcolor=bgcolor,
            border=ft.Border.all(1, ft.Colors.with_opacity(0.3, color)),
            border_radius=ft.BorderRadius.all(10),
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            content=ft.Row(
                controls=[
                    ft.Icon(icon, size=20, color=color),
                    ft.Column(
                        controls=[
                            ft.Text(
                                title,
                                size=15,
                                color=color,
                                weight=ft.FontWeight.BOLD,
                            ),
                            ft.Text(
                                detail,
                                size=14,
                                color=INK,
                                selectable=True,
                            ),
                        ],
                        spacing=2,
                        expand=True,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
        )

    def _warning_banner(self) -> ft.Container | None:
        """汇总词库、句子库和错题本的警告，最多显示前三条。"""
        messages = list(self.warnings) + list(self.sentence_warnings)
        if self.stats.warning:
            messages.append(self.stats.warning)
        if self.settings.warning:
            messages.append(self.settings.warning)
        if not messages:
            return None

        shown = "；".join(messages[:3])
        if len(messages) > 3:
            shown += f"；另有 {len(messages) - 3} 条提示"
        return ft.Container(
            bgcolor=AMBER_SOFT,
            border=ft.Border.all(1, "#F0DEB8"),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.ERROR_OUTLINE, size=18, color=AMBER),
                    ft.Text(shown, size=14, color=AMBER, expand=True),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _segmented_control(
        self,
        options: list[tuple[str, str]],
        selected: str,
        on_select: Any,
        tooltip: str | None = None,
    ) -> ft.Container:
        """创建简单的分段选择器，options 为 (显示文字, 值) 列表。"""
        buttons: list[ft.Control] = []
        for label, value in options:
            active = value == selected
            buttons.append(
                ft.TextButton(
                    content=ft.Text(
                        label,
                        size=13.5,
                        color=PINK_DARK if active else MUTED,
                        weight=(
                            ft.FontWeight.W_600
                            if active
                            else ft.FontWeight.W_500
                        ),
                    ),
                    style=ft.ButtonStyle(
                        bgcolor={
                            ft.ControlState.HOVERED: PINK_HOVER,
                            ft.ControlState.DEFAULT: PINK_SOFT if active else "#00000000",
                        },
                        overlay_color={
                            ft.ControlState.HOVERED: ft.Colors.with_opacity(0.14, PINK),
                            ft.ControlState.PRESSED: ft.Colors.with_opacity(0.26, PINK),
                        },
                        animation_duration=120,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                        shape=ft.RoundedRectangleBorder(radius=9),
                    ),
                    on_click=lambda _event, v=value: on_select(v),
                )
            )

        return ft.Container(
            bgcolor=NEUTRAL_BG,
            border=ft.Border.all(1, BORDER),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.all(3),
            tooltip=tooltip,
            content=ft.Row(controls=buttons, spacing=2, wrap=True, run_spacing=2),
        )

    def _choice_chip(
        self,
        label: str,
        active: bool,
        on_click: Any,
        tooltip: str | None = None,
    ) -> ft.TextButton:
        """创建可选中的小标签按钮，用于选择范围或导入目标。"""
        return ft.TextButton(
            content=ft.Text(
                label,
                size=13.5,
                color=PINK_DARK if active else MUTED,
                weight=(
                    ft.FontWeight.W_600 if active else ft.FontWeight.W_500
                ),
            ),
            style=ft.ButtonStyle(
                bgcolor={
                    ft.ControlState.HOVERED: PINK_HOVER,
                    ft.ControlState.DEFAULT: PINK_SOFT if active else NEUTRAL_BG,
                },
                side=ft.BorderSide(1, PINK if active else BORDER),
                overlay_color={
                    ft.ControlState.HOVERED: ft.Colors.with_opacity(0.14, PINK),
                    ft.ControlState.PRESSED: ft.Colors.with_opacity(0.28, PINK),
                },
                animation_duration=120,
                padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                shape=ft.RoundedRectangleBorder(radius=9),
            ),
            tooltip=tooltip,
            on_click=on_click,
        )

    def _practice_scope_card(self) -> ft.Container:
        """创建练习范围选择卡片：先选分组，再选组内词库或全部词库。"""
        scope_words = self._scope_words()
        header = ft.Row(
            controls=[
                ft.Row(
                    controls=[
                        ft.Icon(
                            ft.Icons.FOLDER_OPEN_OUTLINED,
                            size=20,
                            color=PINK,
                        ),
                        ft.Column(
                            controls=[
                                _text(
                                    "练习范围",
                                    15,
                                    INK,
                                    weight=ft.FontWeight.BOLD,
                                ),
                                _text(
                                    f"当前：{self._scope_label()} · "
                                    f"{len(scope_words)} 个单词",
                                    12,
                                    MUTED,
                                ),
                            ],
                            spacing=2,
                            tight=True,
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.TextButton(
                    content=ft.Text(
                        "管理词库与分组",
                        size=14,
                        color=PINK_DARK,
                        weight=ft.FontWeight.W_600,
                    ),
                    on_click=lambda _event: self._switch_view("words"),
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        return _card(
            ft.Column(
                controls=[
                    header,
                    self._book_group_picker(
                        self.practice_group_key,
                        self.practice_scope,
                        on_select_group=lambda key: self._set_picker_group(
                            "practice_group_key", key
                        ),
                        on_select_book=lambda book_id: self._set_practice_scope(
                            f"book:{book_id}"
                        ),
                        include_all=True,
                        on_select_all=lambda: self._set_practice_scope("all"),
                    ),
                ],
                spacing=10,
            ),
            padding=16,
        )

    def _practice_scope_row(self) -> ft.Row:
        """创建练习模式选择行：全部、错题、未练习、掌握度与待复习。"""
        candidates = self._practice_words()
        left = ft.Column(
            controls=[
                _text("练习模式", 13, INK, weight=ft.FontWeight.W_600),
                _text(
                    f"{self._practice_mode_description()} · "
                    f"当前 {len(candidates)} 个",
                    11,
                    MUTED,
                ),
            ],
            spacing=1,
            expand=True,
        )
        control = self._segmented_control(
            [
                ("全部单词", "all"),
                ("只练错题", "wrong"),
                ("未练习", "new"),
                ("生疏", "unfamiliar"),
                ("模糊", "fuzzy"),
                ("熟练", "mastered"),
                ("今日待复习", "due"),
            ],
            self.practice_mode,
            self._set_practice_mode,
            tooltip=(
                "生疏：正确率 < 50%；模糊：50%～79% 或练习不足 2 次；"
                "熟练：至少 2 次且正确率 ≥ 80%"
            ),
        )
        return ft.Row(
            controls=[left, control],
            spacing=12,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _question_type_row(self) -> ft.Row:
        """创建题型选择行；挑战/精通额外提供随机混合。"""
        left = ft.Column(
            controls=[
                _text("题型", 13, INK, weight=ft.FontWeight.W_600),
                _text(self._question_type_description(), 11, MUTED),
            ],
            spacing=1,
            expand=True,
        )
        if self.difficulty == "intro":
            control: ft.Control = _pill(
                "词义选择（入门固定）", PINK_DARK, PINK_SOFT, size=12
            )
        else:
            options = [
                ("词义选择", "meaning"),
                ("看义选词", "word"),
                ("拼写", "spelling"),
                ("听音选词", "listening"),
            ]
            if self.difficulty in ("challenge", "mastery"):
                options.append(("随机混合", "mixed"))
            control = self._segmented_control(
                options,
                self.question_type,
                self._set_question_type,
            )
        return ft.Row(
            controls=[left, control],
            spacing=12,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _ext_question_type_row(self) -> ft.Container:
        """拓展专项题型选择：词形转换、派生词词义、短语搭配、搭配填空。"""
        active_key = (
            self.question_type if self.question_type in EXT_QUESTION_TYPES else ""
        )
        desc = (
            f"当前选中：{self._question_type_label()} · 再次点击可回到词义选择"
            if active_key
            else "高考进阶专项：点击选择题型（范围与练习模式沿用上方设置）"
        )
        chips = [
            self._choice_chip(
                label,
                active_key == key,
                lambda _e, k=key: self._toggle_ext_question_type(k),
            )
            for label, key in (
                ("词形转换", "form"),
                ("派生词词义", "derived_meaning"),
                ("短语搭配", "phrase"),
                ("搭配填空", "phrase_cloze"),
            )
        ]
        return ft.Container(
            bgcolor=CARD,
            border=ft.Border.all(1, BORDER),
            border_radius=ft.BorderRadius.all(14),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            _text("拓展专项题型", 12, PINK_DARK, weight=ft.FontWeight.W_600),
                            ft.Container(expand=True),
                            _text(desc, 11, MUTED),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        controls=chips,
                        wrap=True,
                        spacing=6,
                        run_spacing=6,
                    ),
                ],
                spacing=8,
            ),
        )

    def _toggle_ext_question_type(self, qtype: str) -> None:
        if self.question_type == qtype:
            self._set_question_type("meaning")
        else:
            self._set_question_type(qtype)

    def _ext_display_row(self) -> ft.Container:
        """拓展内容开关：答题解析展示拓展、纳入超纲派生词。"""
        def switch_row(
            label: str,
            sub: str,
            value: bool,
            on_change: Any,
        ) -> ft.Row:
            sw = ft.Switch(
                value=value,
                active_color=PINK,
                on_change=lambda e: on_change(bool(e.control.value)),
            )
            return ft.Row(
                controls=[
                    ft.Column(
                        controls=[
                            _text(label, 12, INK, weight=ft.FontWeight.W_600),
                            _text(sub, 11, MUTED),
                        ],
                        spacing=1,
                        expand=True,
                    ),
                    sw,
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )

        return ft.Container(
            bgcolor=CARD,
            border=ft.Border.all(1, BORDER),
            border_radius=ft.BorderRadius.all(14),
            padding=ft.Padding.symmetric(horizontal=14, vertical=8),
            content=ft.Column(
                controls=[
                    switch_row(
                        "解析中显示词族与搭配",
                        "答题后展示词形变化、派生词、短语与词根助记",
                        self.show_extensions,
                        self._set_show_extensions,
                    ),
                    switch_row(
                        "纳入超纲/进阶同根词",
                        "默认优先高中与四级（CET4）派生词；开启后包含进阶超纲词",
                        self.include_extra_extensions,
                        self._set_include_extra_extensions,
                    ),
                ],
                spacing=4,
            ),
        )

    def _set_show_extensions(self, enabled: bool) -> None:
        self.show_extensions = enabled
        self._persist_settings()
        self.render()

    def _set_include_extra_extensions(self, enabled: bool) -> None:
        self.include_extra_extensions = enabled
        self._persist_settings()
        self._reset_session()

    def _difficulty_row(self) -> ft.Row:
        """创建难度选择行：入门 / 标准 / 挑战 / 精通。"""
        left = ft.Column(
            controls=[
                _text("难度", 13, INK, weight=ft.FontWeight.W_600),
                _text(self._difficulty_description(), 11, MUTED),
            ],
            spacing=1,
            expand=True,
        )
        control = self._segmented_control(
            [
                ("入门", "intro"),
                ("标准", "standard"),
                ("挑战", "challenge"),
                ("精通", "mastery"),
            ],
            self.difficulty,
            self._set_difficulty,
        )
        return ft.Row(
            controls=[left, control],
            spacing=12,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _timed_row(self) -> ft.Row:
        """限时开关：仅挑战/精通可用，叠加倒计时与合格线结算。"""
        enabled = self.difficulty in ("challenge", "mastery")
        left = ft.Column(
            controls=[
                _text("限时", 13, INK, weight=ft.FontWeight.W_600),
                _text(
                    "词义/辨义 12s、听音 15s、拼写 25s，超时按答错"
                    if enabled
                    else "挑战 / 精通难度下可开启限时考试",
                    11,
                    MUTED,
                ),
            ],
            spacing=1,
            expand=True,
        )
        switch = ft.Switch(
            value=self.timed,
            active_color=PINK,
            disabled=not enabled,
            on_change=lambda event: self._set_timed(
                bool(event.control.value)
            ),
        )
        return ft.Row(
            controls=[left, switch],
            spacing=12,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _auto_next_row(self) -> ft.Row:
        """答题后的跳题方式：手动点下一题，或答完自动进入下一题。"""
        left = ft.Column(
            controls=[
                _text("答题后", 13, INK, weight=ft.FontWeight.W_600),
                _text(
                    "自动跳题会先停留约 1 秒展示答案，再进入下一题"
                    if self.auto_next
                    else "答完后需要手动点「下一题」继续",
                    11,
                    MUTED,
                ),
            ],
            spacing=1,
            expand=True,
        )
        control = self._segmented_control(
            [("手动下一题", "manual"), ("自动下一题", "auto")],
            "auto" if self.auto_next else "manual",
            lambda value: self._set_auto_next(value == "auto"),
            tooltip="选择答题完成后的跳题方式",
        )
        return ft.Row(
            controls=[left, control],
            spacing=12,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _session_setup_card(self) -> ft.Container:
        """创建题数选择卡片。"""
        error_text = ft.Text("", size=14, color=RED, visible=False)

        def clear_error(_event: Any) -> None:
            if error_text.visible:
                error_text.visible = False
                self.page.update()

        count_field = ft.TextField(
            value=str(self.settings.practice_count),
            width=110,
            text_size=20,
            text_align=ft.TextAlign.CENTER,
            keyboard_type=ft.KeyboardType.NUMBER,
            color=INK,
            bgcolor=NEUTRAL_BG,
            filled=True,
            fill_color=NEUTRAL_BG,
            border_color=BORDER,
            focused_border_color=PINK,
            border_radius=ft.BorderRadius.all(10),
            content_padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            on_change=clear_error,
        )

        def set_count(value: int) -> None:
            count_field.value = str(value)
            error_text.visible = False
            self.page.update()

        def start(_event: Any = None) -> None:
            raw = (count_field.value or "").strip()
            if not raw.isdigit() or not 1 <= int(raw) <= 100:
                error_text.value = "请输入 1～100 之间的整数。"
                error_text.visible = True
                self.page.update()
                return
            self._start_session(int(raw))

        count_field.on_submit = start

        quick_buttons = ft.Row(
            controls=[
                ft.TextButton(
                    content=ft.Text(f"{value} 题", size=14, color=MUTED),
                    style=ft.ButtonStyle(
                        bgcolor=NEUTRAL_BG,
                        animation_duration=90,
                        overlay_color=ft.Colors.with_opacity(0.22, PINK),
                        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                        shape=ft.RoundedRectangleBorder(radius=9),
                    ),
                    on_click=lambda _event, v=value: set_count(v),
                )
                for value in (5, 10, 20, 30)
            ],
            spacing=6,
            alignment=ft.MainAxisAlignment.CENTER,
        )

        return _card(
            ft.Column(
                controls=[
                    ft.Icon(ft.Icons.QUIZ_OUTLINED, size=42, color=PINK),
                    _text("选择本轮题数", 19, INK, weight=ft.FontWeight.BOLD),
                    _text(
                        "输入 1～100 之间的题数，或点击快捷按钮选择。",
                        13,
                        MUTED,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Row(
                        controls=[
                            count_field,
                            _text("题", 14, MUTED),
                            _primary_button(
                                "开始练习",
                                ft.Icons.PLAY_ARROW_ROUNDED,
                                start,
                            ),
                        ],
                        spacing=10,
                        alignment=ft.MainAxisAlignment.CENTER,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    quick_buttons,
                    error_text,
                ],
                spacing=12,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=40,
        )

    def _session_summary_banner(self) -> ft.Container:
        """显示本轮答对题数和正确率；含回炉题数与限时得分/合格线。"""
        total = self.session_total or 0
        correct = self.session_correct
        accuracy = correct / total if total else 0.0
        if accuracy >= 0.8:
            color, bgcolor = GREEN, GREEN_SOFT
        elif accuracy >= 0.5:
            color, bgcolor = AMBER, AMBER_SOFT
        else:
            color, bgcolor = RED, RED_SOFT

        detail = f"答对 {correct} / {total} 题"
        if self.session_loop_count:
            detail += (
                f"（主题 {self.session_main_total}"
                f" + 回炉 {self.session_loop_count}）"
            )
        detail += f" · 正确率 {accuracy:.0%}"
        if self.session_wrong_words:
            detail += f" · 本轮错题 {len(self.session_wrong_words)} 个"
        if self.timed:
            detail += (
                f" · 限时得分 {accuracy:.0%} / 合格线 80% · "
                + ("合格" if accuracy >= 0.8 else "未合格")
            )

        return ft.Container(
            bgcolor=bgcolor,
            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, color)),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.INSIGHTS_OUTLINED, size=22, color=color),
                    ft.Column(
                        controls=[
                            ft.Text(
                                "本轮完成",
                                size=16,
                                color=color,
                                weight=ft.FontWeight.BOLD,
                            ),
                            ft.Text(
                                detail,
                                size=14,
                                color=color,
                                weight=ft.FontWeight.BOLD,
                            ),
                        ],
                        spacing=2,
                        expand=True,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    # -- 练习页 ------------------------------------------------------------

    def _quiz_setup_prefix(self) -> list[ft.Control]:
        return [
            self._practice_scope_card(),
            self._practice_scope_row(),
            self._difficulty_row(),
            self._question_type_row(),
            self._ext_question_type_row(),
            self._ext_display_row(),
            self._timed_row(),
            self._auto_next_row(),
        ]

    def _quiz_top_row(self, question: Question) -> ft.Row:
        """创建答题卡片顶部的进度、范围、模式和结束本轮操作。"""
        scope_label = self._scope_label()
        if len(scope_label) > 12:
            scope_label = scope_label[:11] + "…"
        top_left = ft.Row(
            controls=[
                _text(
                    f"第 {self.question_number} / {self.session_total} 题",
                    12,
                    MUTED,
                ),
                _pill(scope_label, PINK_DARK, PINK_SOFT, size=11),
                _pill(self._difficulty_label(), PINK_DARK, PINK_SOFT, size=11),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        if (
            self.difficulty == "mastery"
            and self.session_answered >= self.session_main_total
        ):
            top_left.controls.append(
                _pill("回炉复习", AMBER, AMBER_SOFT, size=11)
            )
        if self.timed and not self.answered and self.time_left is not None:
            self._countdown_control = ft.Text(
                f"倒计时 {self.time_left}s",
                size=14,
                color=RED,
                weight=ft.FontWeight.BOLD,
            )
            top_left.controls.append(self._countdown_control)
        top_right = ft.Row(
            controls=[
                _pill(
                    "本轮错题重做"
                    if self.session_retry_words is not None
                    else self._practice_mode_label(),
                    PINK_DARK,
                    PINK_SOFT,
                    size=11,
                ),
                _pill(
                    self._question_type_label(),
                    PINK_DARK,
                    PINK_SOFT,
                    size=11,
                ),
                ft.TextButton(
                    content=ft.Text(
                        "结束本轮",
                        size=14,
                        color=MUTED,
                        weight=ft.FontWeight.W_600,
                    ),
                    on_click=lambda _event: self._reset_session(),
                ),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        return ft.Row(
            controls=[top_left, top_right],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _quiz_view(self) -> list[ft.Control]:
        # 未开始时显示练习范围、模式、题型和题数选择，开始后显示答题卡片
        if self.session_total is None:
            prefix = self._quiz_setup_prefix()
            if not self._scope_words():
                return [*prefix, self._quiz_empty_card()]
            if not self._practice_words():
                return [*prefix, self._mode_empty_card()]
            if not self._can_build_any_question():
                return [*prefix, self._quiz_empty_card()]
            return [*prefix, self._session_setup_card()]

        if self.question is None:
            prefix = self._quiz_setup_prefix()
            if self._scope_words() and not self._practice_words():
                return [*prefix, self._mode_empty_card()]
            return [*prefix, self._quiz_empty_card()]

        question = self.question
        top_row = self._quiz_top_row(question)
        if self.current_type in ("spelling", "listening_spelling"):
            return [self._spelling_quiz_card(question, top_row)]
        if self.current_type == "listening":
            return [self._listening_quiz_card(question, top_row)]
        if self.current_type == "sense":
            return [self._sense_quiz_card(question, top_row)]
        if self.current_type in EXT_QUESTION_TYPES:
            return [self._ext_quiz_card(question, top_row)]

        # 词义题只显示单词，不显示检测词词性（词性挂在选项上），
        # 也不提前暴露正确义项数量；看义选词则题干给中文、选项给单词
        if self.current_type == "word":
            stem_controls: list[ft.Control] = [
                _text(
                    _meaning_pos_text(question.target),
                    30,
                    INK,
                    weight=ft.FontWeight.BOLD,
                ),
                _text(
                    "请从下面选出对应的英文单词",
                    14,
                    INK,
                    weight=ft.FontWeight.BOLD,
                ),
            ]
        else:
            stem_controls = [
                _text(question.target.word, 42, INK, weight=ft.FontWeight.BOLD),
                _text(
                    "请从下面选出它的全部中文意思",
                    14,
                    INK,
                    weight=ft.FontWeight.BOLD,
                ),
            ]
        children: list[ft.Control] = [
            top_row,
            *stem_controls,
            ft.Container(height=1, bgcolor=BORDER, margin=ft.Margin.symmetric(vertical=8)),
            ft.Column(
                controls=[self._option_row(option) for option in question.options],
                spacing=10,
            ),
        ]

        if not self.answered:
            if self.difficulty == "intro":
                children.append(self._eliminate_row())
            children.append(self._dont_know_row(self._dont_know))
        if self.answered:
            children.append(self._result_banner())
            ext_panel = self._answered_ext_panel()
            if ext_panel is not None:
                children.append(ext_panel)
            if self._session_finished():
                children.append(self._session_summary_banner())
        if self.notice:
            children.append(
                _text(self.notice, 13, RED, weight=ft.FontWeight.BOLD)
            )

        children.append(self._action_row())
        return [_card(ft.Column(controls=children, spacing=13))]

    def _play_button(self) -> ft.FilledButton:
        """听音播放按钮；精通档播完后禁用。"""
        used_up = (
            self.listening_plays_left is not None
            and self.listening_plays_left <= 0
        )
        return ft.FilledButton(
            content=ft.Text(
                "读音已播放" if used_up else "播放读音",
                size=17,
                weight=ft.FontWeight.BOLD,
            ),
            icon=ft.Icons.VOLUME_UP_OUTLINED,
            disabled=used_up,
            style=ft.ButtonStyle(
                bgcolor=PINK,
                color=ft.Colors.WHITE,
                icon_color=ft.Colors.WHITE,
                animation_duration=90,
                overlay_color=ft.Colors.with_opacity(0.30, ft.Colors.WHITE),
                padding=ft.Padding.symmetric(horizontal=22, vertical=14),
                shape=ft.RoundedRectangleBorder(radius=12),
            ),
            on_click=self._play_current_word,
        )

    def _eliminate_row(self) -> ft.Container:
        """入门档辅助行：每题一次排除一个错误选项。"""
        used = self.eliminate_used
        return ft.Container(ink=True,
            bgcolor=CARD,
            border=ft.Border.all(1, BORDER),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            tooltip="入门难度辅助：排除一个错误选项",
            on_click=None if used else self._eliminate_one,
            content=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.REMOVE_CIRCLE_OUTLINE,
                        size=18,
                        color=MUTED if used else PINK,
                    ),
                    _text(
                        "排除一个错项（每题一次）"
                        if not used
                        else "排除辅助已使用",
                        13,
                        MUTED if used else INK,
                        weight=ft.FontWeight.W_600,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _answered_ext_panel(self) -> ft.Control | None:
        """答题后的拓展面板：专项拓展题必展示（含完整答案说明），其它题随开关。"""
        if not self.show_extensions and self.current_type not in EXT_QUESTION_TYPES:
            return None
        if self.question is None:
            return None
        return self._extension_panel(self.question.target.word)

    def _extension_panel(self, word_text: str) -> ft.Control | None:
        """词形变化 / 同根派生 / 高频短语 / 词根助记 面板；派生词带发音点击。"""
        if not word_text:
            return None
        self.ext_store.reload_if_changed()
        ext = self.ext_store
        sections: list[ft.Control] = []

        wfs = ext.wfs(word_text)
        if wfs:
            chips = [
                _pill(f"{wf_short_label(w['name'])} {w['value']}", PINK_DARK, CARD, size=11)
                for w in wfs
            ]
            sections.append(
                ft.Column(
                    controls=[
                        _text("词形变化", 11, MUTED, weight=ft.FontWeight.W_600),
                        ft.Row(
                            controls=chips,
                            wrap=True,
                            spacing=6,
                            run_spacing=6,
                        ),
                    ],
                    spacing=5,
                )
            )

        fam = ext.family(
            word_text,
            include_extra=self.include_extra_extensions,
        )
        if fam:
            fam_chips: list[ft.Control] = []
            for m in fam[:14]:
                gloss = "、".join((m.get("meanings") or [])[:2])
                tags: list[ft.Control] = []
                if m.get("kind") == "同根":
                    tags.append(_pill("同根", MUTED, NEUTRAL_BG, size=10))
                elif m.get("tier") == "extra":
                    tags.append(_pill("拓展", MUTED, NEUTRAL_BG, size=10))
                fam_chips.append(
                    ft.Container(
                        ink=True,
                        bgcolor=CARD,
                        border=ft.Border.all(1, BORDER),
                        border_radius=ft.BorderRadius.all(10),
                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                        tooltip=f"点击朗读 {m['word']}",
                        on_click=lambda _e, w=m["word"]: self._play_pronunciation(w),
                        content=ft.Row(
                            controls=[
                                _pill(m.get("pos", ""), PINK_DARK, PINK_SOFT, size=10),
                                _text(m["word"], 12, INK, weight=ft.FontWeight.BOLD),
                                _text(gloss, 11, MUTED),
                                *tags,
                            ],
                            spacing=6,
                            tight=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )
            rk = ext.root_of(word_text)
            title_controls: list[ft.Control] = [
                _text(
                    "同根与派生词（点击朗读）",
                    11,
                    MUTED,
                    weight=ft.FontWeight.W_600,
                )
            ]
            if rk and rk.casefold() != word_text.strip().casefold():
                title_controls.append(_pill(f"词根：{rk}", PINK_DARK, PINK_SOFT, size=11))
            sections.append(
                ft.Column(
                    controls=[
                        ft.Row(
                            controls=title_controls,
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Row(
                            controls=fam_chips,
                            wrap=True,
                            spacing=6,
                            run_spacing=6,
                        ),
                    ],
                    spacing=6,
                )
            )

        phs = ext.phrases(word_text)
        if phs:
            ph_controls: list[ft.Control] = []
            for p in phs[:5]:
                tip = p.get("tip") or ""
                detail = p["meaning"] + (f" · {tip}" if tip else "")
                ph_controls.append(
                    ft.Container(
                        ink=True,
                        bgcolor=CARD,
                        border_radius=ft.BorderRadius.all(8),
                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                        tooltip="点击播放搭配读音",
                        on_click=lambda _e, t=p["text"]: self._play_pronunciation(t),
                        content=ft.Column(
                            controls=[
                                _text(p["text"], 13, PINK_DARK, weight=ft.FontWeight.BOLD),
                                _text(detail, 11, INK),
                            ],
                            spacing=2,
                        ),
                    )
                )
            sections.append(
                ft.Column(
                    controls=[
                        _text("高考高频搭配", 11, MUTED, weight=ft.FontWeight.W_600),
                        *ph_controls,
                    ],
                    spacing=5,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                )
            )

        root_tip = ext.root_tip(word_text)
        if root_tip:
            clean_root = root_tip.replace("词根词缀：", "").strip()
            sections.append(_text(f"词根助记：{clean_root}", 11, MUTED))

        if not sections:
            return None
        return ft.Container(
            bgcolor="#F4F8FF",
            border=ft.Border.all(1, PINK_SOFT),
            border_radius=ft.BorderRadius.all(14),
            padding=ft.Padding.all(12),
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.AUTO_AWESOME_OUTLINED, size=16, color=PINK_DARK),
                            _text("拓展积累", 12, PINK_DARK, weight=ft.FontWeight.BOLD),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    *sections,
                ],
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

    def _ext_quiz_card(
        self,
        question: Question,
        top_row: ft.Row,
    ) -> ft.Container:
        """渲染拓展专项题型答题卡（单选模式）。"""
        children: list[ft.Control] = [top_row]
        if self.current_type in ("form", "phrase_cloze"):
            top_tags: list[ft.Control] = []
            if self.current_type == "form":
                top_tags.append(_pill(f"词根 ( {question.target.word} )", PINK_DARK, PINK_SOFT, size=12))
            children.append(
                ft.Row(
                    controls=top_tags,
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )
            if self.current_type == "form":
                children.append(_text("用括号内单词的适当形式填空（点击下方选项作答）", 14, INK, weight=ft.FontWeight.BOLD))
            else:
                children.append(_text(question.hint_text, 13, INK, weight=ft.FontWeight.W_600))
            children.append(
                ft.Container(
                    bgcolor=NEUTRAL_BG,
                    border=ft.Border.all(1, BORDER),
                    border_radius=ft.BorderRadius.all(14),
                    padding=ft.Padding.all(18),
                    content=_text(question.context_sentence, 19, INK, weight=ft.FontWeight.BOLD),
                )
            )
        else:
            stem = question.stem_label or question.target.word
            stem_size = 38 if len(stem) <= 16 else 28
            children.append(_text(question.hint_text, 13, PINK_DARK, weight=ft.FontWeight.W_600))
            children.append(
                ft.Container(
                    bgcolor=NEUTRAL_BG,
                    border=ft.Border.all(1, BORDER),
                    border_radius=ft.BorderRadius.all(14),
                    padding=ft.Padding.symmetric(horizontal=18, vertical=22),
                    alignment=ft.Alignment.CENTER,
                    content=_text(stem, stem_size, INK, weight=ft.FontWeight.BOLD, text_align=ft.TextAlign.CENTER),
                )
            )

        children.append(ft.Container(height=1, bgcolor=BORDER))
        children.append(
            ft.Column(
                controls=[self._ext_option_row(o) for o in question.options],
                spacing=10,
            )
        )
        if not self.answered:
            children.append(self._dont_know_row(self._dont_know))
        if self.answered:
            children.append(self._ext_feedback_card())
            panel = self._answered_ext_panel()
            if panel is not None:
                children.append(panel)
            if self._session_finished():
                children.append(self._session_summary_banner())
        if self.notice:
            children.append(_text(self.notice, 13, RED, weight=ft.FontWeight.BOLD))
        children.append(self._action_row())
        return _card(
            ft.Column(
                controls=children,
                spacing=13,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            )
        )

    def _ext_option_row(self, option: str) -> ft.Container:
        """拓展单选题选项行：单选 radio 样式，点击即选中并清除其它选择。"""
        if self.answered:
            return self._answered_option_row(option)
        chosen = option in self.selected
        return ft.Container(
            ink=True,
            bgcolor=PINK_SOFT if chosen else NEUTRAL_BG,
            border=ft.Border.all(1.5 if chosen else 1, PINK if chosen else BORDER),
            border_radius=ft.BorderRadius.all(14),
            animate=_ease(150),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            on_click=lambda _e, opt=option: self._select_ext_option(opt),
            content=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.RADIO_BUTTON_CHECKED if chosen else ft.Icons.RADIO_BUTTON_UNCHECKED,
                        size=20,
                        color=PINK if chosen else MUTED,
                    ),
                    _text(option, 16, INK, weight=ft.FontWeight.BOLD, expand=True),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _select_ext_option(self, option: str) -> None:
        if self.answered or self.question is None:
            return
        self.selected = {option}
        self.notice = ""
        self.render()

    def _ext_feedback_card(self) -> ft.Container:
        """拓展专项题的答题反馈：正确答案 + 用法解析 + 历史正确率。"""
        assert self.question is not None
        ok = bool(self.answer_correct)
        bgcolor = GREEN_SOFT if ok else RED_SOFT
        color = GREEN if ok else RED
        answer = next(iter(self.question.correct), "")
        lines: list[ft.Control] = [
            _text("回答正确" if ok else "回答错误", 14, color, weight=ft.FontWeight.BOLD),
            _text(f"正确答案：{answer}", 14, color, weight=ft.FontWeight.BOLD),
        ]
        if self.question.answer_note:
            for ln in self.question.answer_note.split("\n"):
                if ln.strip():
                    lines.append(_text(ln.strip(), 12, INK))
        record = self.stats.records.get(self.question.target.word.casefold())
        if record and record.get("attempts", 0) > 0:
            acc = record["correct"] / record["attempts"]
            lines.append(_text(f"该词历史正确率 {acc:.0%}", 11, MUTED))
        return ft.Container(
            bgcolor=bgcolor,
            border=ft.Border.all(1, color),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.all(12),
            content=ft.Column(controls=lines, spacing=5),
        )

    def _sense_quiz_card(
        self,
        question: Question,
        top_row: ft.Row,
    ) -> ft.Container:
        """渲染语境辨义题：完整例句 + 选出该词在句中的义项。"""
        children: list[ft.Control] = [
            top_row,
            _text(
                "选出该词在这句话中取的中文意思",
                14,
                INK,
                weight=ft.FontWeight.BOLD,
            ),
            ft.Container(
                bgcolor=NEUTRAL_BG,
                border=ft.Border.all(1, BORDER),
                border_radius=ft.BorderRadius.all(14),
                padding=ft.Padding.all(18),
                content=_text(
                    question.context_sentence,
                    18,
                    INK,
                    weight=ft.FontWeight.BOLD,
                ),
            ),
            ft.Container(height=1, bgcolor=BORDER),
            ft.Column(
                controls=[
                    self._option_row(meaning) for meaning in question.options
                ],
                spacing=10,
            ),
        ]
        if not self.answered:
            children.append(self._dont_know_row(self._dont_know))
        if self.answered:
            children.append(self._result_banner())
            ext_panel = self._answered_ext_panel()
            if ext_panel is not None:
                children.append(ext_panel)
            if self._session_finished():
                children.append(self._session_summary_banner())
        if self.notice:
            children.append(
                _text(self.notice, 13, RED, weight=ft.FontWeight.BOLD)
            )
        children.append(self._action_row())
        return _card(ft.Column(controls=children, spacing=13))

    def _spelling_quiz_card(
        self,
        question: Question,
        top_row: ft.Container | ft.Row,
    ) -> ft.Container:
        """渲染拼写题：显示中文意思（精通档单义项），输入英文拼写。"""
        target = question.target
        is_listen_spell = self.current_type == "listening_spelling"
        children: list[ft.Control] = [top_row]
        if is_listen_spell:
            children.append(
                ft.Row(
                    controls=[self._play_button()],
                    alignment=ft.MainAxisAlignment.CENTER,
                )
            )
            children.append(
                _text(
                    "听读音拼写英文单词"
                    + (
                        "（每题只播一次）"
                        if self.listening_plays_left is not None
                        else ""
                    ),
                    14,
                    INK,
                    weight=ft.FontWeight.BOLD,
                    text_align=ft.TextAlign.CENTER,
                )
            )
        else:
            children.append(
                _text(
                    "请根据中文意思拼写英文单词",
                    14,
                    INK,
                    weight=ft.FontWeight.BOLD,
                )
            )
            hint = self.spelling_hint_meaning
            children.append(
                ft.Container(
                    bgcolor=NEUTRAL_BG,
                    border=ft.Border.all(1, BORDER),
                    border_radius=ft.BorderRadius.all(14),
                    padding=ft.Padding.all(18),
                    content=ft.Column(
                        controls=[
                            _text(
                                "中文意思（单义项）" if hint else "中文意思",
                                12,
                                INK,
                                weight=ft.FontWeight.W_600,
                            ),
                            _text(
                                hint or "、".join(target.meanings),
                                22,
                                INK,
                                weight=ft.FontWeight.BOLD,
                                text_align=ft.TextAlign.CENTER,
                            ),
                        ],
                        spacing=6,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )
        if not self.answered:
            spelling_field = ft.TextField(
                value=self.spelling_input,
                width=420,
                hint_text="在这里输入英文拼写",
                autofocus=True,
                text_size=22,
                text_align=ft.TextAlign.CENTER,
                color=INK,
                bgcolor=NEUTRAL_BG,
                filled=True,
                fill_color=NEUTRAL_BG,
                border_color=BORDER,
                focused_border_color=PINK,
                border_radius=ft.BorderRadius.all(10),
                content_padding=ft.Padding.symmetric(
                    horizontal=12, vertical=12
                ),
                on_change=self._on_spelling_change,
                on_submit=self._submit,
            )
            children.append(
                ft.Row(
                    controls=[spelling_field],
                    alignment=ft.MainAxisAlignment.CENTER,
                )
            )
            children.append(self._dont_know_row(self._dont_know))
        if self.answered:
            children.append(self._typed_result_banner())
            ext_panel = self._answered_ext_panel()
            if ext_panel is not None:
                children.append(ext_panel)
            if self._session_finished():
                children.append(self._session_summary_banner())
        if self.notice:
            children.append(
                _text(self.notice, 13, RED, weight=ft.FontWeight.BOLD)
            )
        children.append(self._action_row())
        return _card(ft.Column(controls=children, spacing=13))

    def _listening_quiz_card(
        self,
        question: Question,
        top_row: ft.Row,
    ) -> ft.Container:
        """渲染听音选词题：播放读音并从英文单词选项中选出答案。"""
        children: list[ft.Control] = [
            top_row,
            ft.Row(
                controls=[self._play_button()],
                alignment=ft.MainAxisAlignment.CENTER,
            ),
            _text(
                "点击播放读音，然后选出你听到的单词"
                + (
                    "（每题只播一次）"
                    if self.listening_plays_left is not None
                    else ""
                ),
                14,
                INK,
                weight=ft.FontWeight.BOLD,
                text_align=ft.TextAlign.CENTER,
            ),
            ft.Container(height=1, bgcolor=BORDER),
            ft.Column(
                controls=[
                    self._listening_option_row(option)
                    for option in question.options
                ],
                spacing=10,
            ),
        ]
        if not self.answered:
            children.append(self._dont_know_row(self._dont_know))
        if self.answered:
            children.append(self._typed_result_banner())
            ext_panel = self._answered_ext_panel()
            if ext_panel is not None:
                children.append(ext_panel)
            if self._session_finished():
                children.append(self._session_summary_banner())
        if self.notice:
            children.append(
                _text(self.notice, 13, RED, weight=ft.FontWeight.BOLD)
            )
        children.append(self._action_row())
        return _card(ft.Column(controls=children, spacing=13))

    def _listening_option_row(self, option: str) -> ft.Container:
        """渲染听音选词的一个英文单词选项。"""
        assert self.question is not None
        chosen = option == self.listening_selected
        is_answer = option == self.question.target.word

        if self.answered:
            if is_answer:
                bgcolor, border_color, icon, icon_color = (
                    GREEN_SOFT,
                    GREEN,
                    ft.Icons.CHECK_CIRCLE,
                    GREEN,
                )
                badge = _pill("正确", GREEN, "#DDF3E8")
            elif chosen:
                bgcolor, border_color, icon, icon_color = (
                    RED_SOFT,
                    RED,
                    ft.Icons.CANCEL,
                    RED,
                )
                badge = _pill("错选", RED, "#F9DDE2")
            else:
                bgcolor, border_color, icon, icon_color = (
                    NEUTRAL_BG,
                    BORDER,
                    ft.Icons.CIRCLE_OUTLINED,
                    ft.Colors.with_opacity(0.3, MUTED),
                )
                badge = None
            trailing = [badge] if badge is not None else []
            pos = self._option_pos(option)
            if pos:
                trailing.insert(0, _pos_badge(pos, size=11))
            return ft.Container(
                bgcolor=bgcolor,
                border=ft.Border.all(1, border_color),
                border_radius=ft.BorderRadius.all(12),
                padding=ft.Padding.symmetric(horizontal=14, vertical=11),
                content=ft.Row(
                    controls=[
                        ft.Icon(icon, size=20, color=icon_color),
                        ft.Text(
                            option,
                            size=18,
                            color=INK,
                            weight=ft.FontWeight.BOLD,
                            expand=True,
                        ),
                        *trailing,
                    ],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )

        return ft.Container(ink=True,
            bgcolor=PINK_SOFT if chosen else NEUTRAL_BG,
            border=ft.Border.all(
                1.5 if chosen else 1, PINK if chosen else BORDER
            ),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=14, vertical=11),
            content=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.RADIO_BUTTON_CHECKED
                        if chosen
                        else ft.Icons.RADIO_BUTTON_UNCHECKED,
                        size=20,
                        color=PINK if chosen else MUTED,
                    ),
                    ft.Text(
                        option,
                        size=18,
                        color=INK,
                        weight=ft.FontWeight.BOLD,
                        expand=True,
                    ),
                    *(
                        [_pos_badge(pos, size=11)]
                        if (pos := self._option_pos(option))
                        else []
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            on_click=lambda _event, o=option: self._select_listening_option(o),
        )

    def _typed_result_banner(self) -> ft.Container:
        """显示拼写题或听音选词题的对错结果与正确答案。"""
        assert self.question is not None
        target = self.question.target
        is_correct = bool(self.answer_correct)
        type_label = {
            "spelling": "拼写",
            "listening": "听音",
            "listening_spelling": "听音拼写",
        }.get(self.current_type, "拼写")
        if is_correct:
            bgcolor, color, icon = GREEN_SOFT, GREEN, ft.Icons.CHECK_CIRCLE
            title = f"{type_label}正确"
        else:
            bgcolor, color, icon = RED_SOFT, RED, ft.Icons.ERROR_OUTLINE
            title = f"{type_label}错误"
        detail = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Text(
                            target.word,
                            size=15,
                            color=color,
                            weight=ft.FontWeight.BOLD,
                        ),
                        _pos_badge(target.pos, size=11),
                    ],
                    spacing=6,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Text(
                    "、".join(target.meanings),
                    size=15,
                    color=color,
                    weight=ft.FontWeight.BOLD,
                ),
            ],
            spacing=2,
        )
        lines: list[ft.Control] = [
            ft.Text(
                title,
                size=16,
                color=color,
                weight=ft.FontWeight.BOLD,
            ),
            detail,
        ]
        if not is_correct:
            if self.question_type == "spelling":
                given = self.spelling_input.strip()
                if given:
                    lines.append(
                        ft.Text(
                            f"你的拼写：{given}",
                            size=15,
                            color=AMBER,
                            weight=ft.FontWeight.BOLD,
                        )
                    )
            elif self.listening_selected:
                lines.append(
                    ft.Text(
                        f"你选择了：{self.listening_selected}",
                        size=15,
                        color=AMBER,
                        weight=ft.FontWeight.BOLD,
                    )
                )
        record = self.stats.records.get(target.word.casefold())
        if record and record.get("attempts", 0) > 0:
            accuracy = record["correct"] / record["attempts"]
            lines.append(
                ft.Text(
                    f"历史正确率 {accuracy:.0%}",
                    size=12.5,
                    color=color,
                )
            )
        return ft.Container(
            bgcolor=bgcolor,
            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, color)),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            content=ft.Row(
                controls=[
                    ft.Icon(icon, size=22, color=color),
                    ft.Column(controls=lines, spacing=2, expand=True),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _option_pos(self, option: str) -> str:
        """返回选项来源单词的词性；所有难度的选项都带词性徽章（词性也考）。"""
        if self.question is None:
            return ""
        return dict(
            zip(self.question.options, self.question.option_pos)
        ).get(option, "")

    def _option_row(self, meaning: str) -> ft.Control:
        """渲染未作答时的可勾选义项行。"""
        if self.answered and self.question is not None:
            return self._answered_option_row(meaning)

        chosen = meaning in self.selected
        pos = self._option_pos(meaning)
        if meaning in self.session_eliminated:
            return ft.Container(
                bgcolor=NEUTRAL_BG,
                border=ft.Border.all(1, BORDER),
                border_radius=ft.BorderRadius.all(12),
                padding=ft.Padding.symmetric(horizontal=14, vertical=8),
                content=ft.Row(
                    controls=[
                        ft.Icon(
                            ft.Icons.BLOCK_OUTLINED,
                            size=18,
                            color=MUTED,
                        ),
                        _text(meaning, 16, MUTED, expand=True),
                        _pill("已排除", MUTED, NEUTRAL_BG),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
        box = ft.Container(
            bgcolor=PINK_SOFT if chosen else NEUTRAL_BG,
            border=ft.Border.all(1.5 if chosen else 1, PINK if chosen else BORDER),
            border_radius=ft.BorderRadius.all(14),
            animate=_ease(150),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            content=ft.Row(
                controls=[
                    ft.Checkbox(
                        value=chosen,
                        label=meaning,
                        label_style=ft.TextStyle(
                            size=18,
                            color=INK,
                            weight=ft.FontWeight.BOLD,
                        ),
                        active_color=PINK,
                        check_color=ft.Colors.WHITE,
                        shape=ft.RoundedRectangleBorder(radius=6),
                        splash_radius=18,
                        expand=True,
                        on_change=lambda event, value=meaning: (
                            self._toggle_option(value, bool(event.control.value))
                        ),
                    ),
                    *([_pos_badge(pos, size=11)] if pos else []),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        self.option_boxes[meaning] = box
        return box

    def _answered_option_row(self, meaning: str) -> ft.Control:
        """按选中和正确情况，给每个选项标出正确、错选或漏选。"""
        assert self.question is not None
        chosen = meaning in self.selected
        is_correct = meaning in self.question.correct

        if chosen and is_correct:
            bgcolor, border_color, icon, icon_color = (
                GREEN_SOFT,
                GREEN,
                ft.Icons.CHECK_CIRCLE,
                GREEN,
            )
            badge = _pill("正确", GREEN, "#DDF3E8")
        elif chosen and not is_correct:
            bgcolor, border_color, icon, icon_color = (
                RED_SOFT,
                RED,
                ft.Icons.CANCEL,
                RED,
            )
            badge = _pill("错选", RED, "#F9DDE2")
        elif not chosen and is_correct:
            bgcolor, border_color, icon, icon_color = (
                AMBER_SOFT,
                AMBER,
                ft.Icons.ERROR_OUTLINE,
                AMBER,
            )
            badge = _pill(
                "正确答案"
                if self.current_type in EXT_QUESTION_TYPES
                else "漏选",
                AMBER,
                "#F6E7C8",
            )
        else:
            bgcolor, border_color, icon, icon_color = (
                NEUTRAL_BG,
                BORDER,
                ft.Icons.CIRCLE_OUTLINED,
                ft.Colors.with_opacity(0.3, MUTED),
            )
            badge = None

        trailing: list[ft.Control] = []
        pos = self._option_pos(meaning)
        if pos:
            trailing.append(_pos_badge(pos, size=11))
        if badge is not None:
            trailing.append(badge)

        return ft.Container(
            bgcolor=bgcolor,
            border=ft.Border.all(1, border_color),
            border_radius=ft.BorderRadius.all(14),
            animate=_ease(150),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            content=ft.Row(
                controls=[
                    ft.Icon(icon, size=20, color=icon_color),
                    ft.Text(
                        meaning,
                        size=18,
                        color=INK,
                        weight=ft.FontWeight.BOLD,
                        expand=True,
                    ),
                    *trailing,
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _result_banner(self) -> ft.Container:
        """显示本题的全对/部分正确结果和历史正确率。"""
        assert self.question is not None
        correct = set(self.question.correct)
        selected_correct = len(self.selected & correct)
        wrong_selected = len(self.selected - correct)
        missed_meanings = sorted(correct - self.selected)
        exact = self.selected == correct

        if exact:
            bgcolor, color, icon, title = (
                GREEN_SOFT,
                GREEN,
                ft.Icons.CHECK_CIRCLE,
                "本题全对",
            )
            detail = (
                "选对了对应的英文单词。"
                if self.current_type == "word"
                else "选对了该词在句中的义项。"
                if self.question.context_sentence
                else f"全部 {len(correct)} 个义项都选对了。"
            )
        else:
            bgcolor, color, icon, title = (
                RED_SOFT,
                RED,
                ft.Icons.ERROR_OUTLINE,
                "还差一点",
            )
            detail = (
                f"正确单词：{self.question.target.word}"
                if self.current_type == "word"
                else f"选对 {selected_correct}/{len(correct)} 个"
                f" · 漏选 {len(missed_meanings)} 个"
                f" · 错选 {wrong_selected} 个"
            )

        # 附上该单词的历史正确率，方便判断是否稳定掌握
        record = self.stats.records.get(self.question.target.word.casefold())
        if record and record["attempts"] > 0:
            accuracy = record["correct"] / record["attempts"]
            detail += f"　历史正确率 {accuracy:.0%}"

        lines: list[ft.Control] = [
            ft.Text(
                title,
                size=16,
                color=color,
                weight=ft.FontWeight.BOLD,
            ),
            ft.Text(
                detail,
                size=15,
                color=color,
                weight=ft.FontWeight.BOLD,
            ),
        ]
        if missed_meanings and self.current_type != "word":
            lines.append(
                ft.Text(
                    "漏选义项：" + "、".join(missed_meanings),
                    size=15,
                    color=AMBER,
                    weight=ft.FontWeight.BOLD,
                )
            )

        return ft.Container(
            bgcolor=bgcolor,
            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, color)),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            content=ft.Row(
                controls=[
                    ft.Icon(icon, size=22, color=color),
                    ft.Column(
                        controls=lines,
                        spacing=2,
                        expand=True,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _action_row(self) -> ft.Row:
        if self.answered and self._session_finished():
            wrong_count = len(self.session_wrong_words)
            finish_actions: list[ft.Control] = [
                ft.TextButton(
                    content=ft.Text(
                        "选择题数",
                        size=15,
                        color=PINK_DARK,
                        weight=ft.FontWeight.W_600,
                    ),
                    on_click=lambda _event: self._reset_session(),
                ),
            ]
            if wrong_count:
                finish_actions.append(
                    ft.TextButton(
                        content=ft.Text(
                            "查看本轮错题",
                            size=15,
                            color=PINK_DARK,
                            weight=ft.FontWeight.W_600,
                        ),
                        on_click=self._show_wrong_review,
                    )
                )
                finish_actions.append(
                    ft.TextButton(
                        content=ft.Text(
                            "再来一轮",
                            size=15,
                            color=PINK_DARK,
                            weight=ft.FontWeight.W_600,
                        ),
                        on_click=self._restart_round,
                    )
                )
                finish_actions.append(
                    _primary_button(
                        f"只重做本轮错题 ({wrong_count})",
                        ft.Icons.REPLAY_ROUNDED,
                        self._retry_wrong_words,
                    )
                )
            else:
                finish_actions.append(
                    _primary_button(
                        "再来一轮",
                        ft.Icons.REPLAY_ROUNDED,
                        self._restart_round,
                    )
                )
            actions = ft.Row(
                controls=finish_actions,
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
            return ft.Row(
                controls=[_text("本轮已完成", 12, MUTED), actions],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )

        if self.answered:
            hint = _text("本题结果已记录", 12, MUTED)
            button = _primary_button("下一题", ft.Icons.ARROW_FORWARD_ROUNDED, self._next)
        else:
            if self.current_type in ("spelling", "listening_spelling"):
                hint_text = "输入英文拼写后点击确定（回车也可以提交）"
            elif self.current_type == "listening":
                hint_text = "播放读音并选择对应单词后点击确定"
            elif self.current_type == "word":
                hint_text = "选出对应的英文单词后点击确定"
            elif self.current_type == "sense":
                hint_text = "选出句中义项后点击确定"
            elif self.current_type in EXT_QUESTION_TYPES:
                hint_text = "选择一个正确答案后点击确定"
            else:
                hint_text = "选中所有正确义项后点击确定"
            hint = _text(hint_text, 12, MUTED)
            button = _primary_button("确定", ft.Icons.CHECK_ROUNDED, self._submit)

        return ft.Row(
            controls=[hint, button],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _quiz_empty_card(self) -> ft.Container:
        if self.question_type == "spelling":
            detail = (
                "当前练习范围内还没有可练习的单词。"
                "可以切换词库、分组、练习模式，或添加更多单词后再试。"
            )
        elif self.question_type == "listening":
            detail = (
                "听音选词至少需要 2 个单词才能生成选项。"
                "可以切换词库、分组、练习模式，或添加更多单词后再试。"
            )
        elif self.question_type == "word":
            detail = (
                "看义选词至少需要 2 个单词才能生成选项。"
                "可以切换词库、分组、练习模式，或添加更多单词后再试。"
            )
        elif self.question_type in EXT_QUESTION_TYPES:
            detail = (
                "当前练习范围内的单词缺少该题型所需的派生词或短语搭配数据。"
                "可以切换词库、开启「纳入超纲/进阶同根词」，或选择普通词库范围后再试。"
            )
        else:
            detail = (
                "当前练习范围内至少需要 2 个单词，并且其它单词能提供"
                "不同的中文义项作为干扰项。可以切换词库、分组、练习模式，"
                "或添加更多单词后再试。"
            )
        return _card(
            ft.Column(
                controls=[
                    ft.Icon(ft.Icons.QUIZ_OUTLINED, size=42, color=PINK),
                    _text("暂时无法出题", 19, INK, weight=ft.FontWeight.BOLD),
                    _text(
                        detail,
                        13,
                        MUTED,
                        text_align=ft.TextAlign.CENTER,
                    ),
                ],
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=40,
        )

    def _mode_empty_card(self) -> ft.Container:
        """当前练习模式下没有可选单词时显示对应提示。"""
        configs = {
            "wrong": (
                "还没有错题",
                "当前没有答错过的单词。先做几道题，错题会自动进入这里；"
                "也可以切换到「全部单词」继续练习。",
                ft.Icons.CHECK_CIRCLE_OUTLINE,
                GREEN,
            ),
            "new": (
                "没有未练习的单词",
                "当前范围内的单词都已经练习过了。可以切换范围或模式，"
                "继续巩固已学单词。",
                ft.Icons.TASK_ALT_OUTLINED,
                PINK,
            ),
            "unfamiliar": (
                "没有生疏单词",
                "当前范围内没有正确率低于 50% 的已练习单词。"
                "可以切换到其它掌握度或全部单词。",
                ft.Icons.TRENDING_UP_OUTLINED,
                AMBER,
            ),
            "fuzzy": (
                "没有模糊单词",
                "当前范围内没有处于模糊状态的单词。可以切换到其它掌握度"
                "或全部单词继续练习。",
                ft.Icons.TUNE_OUTLINED,
                PINK,
            ),
            "mastered": (
                "还没有熟练单词",
                "单词需要至少练习 2 次且正确率不低于 80% 才会进入熟练。"
                "先继续练习吧。",
                ft.Icons.WORKSPACE_PREMIUM_OUTLINED,
                GREEN,
            ),
            "due": (
                "今日没有待复习单词",
                "当前范围内没有按艾宾浩斯间隔今天到期的单词。"
                "答错或到期后会自动出现在这里，也可以切换到「全部单词」。",
                ft.Icons.EVENT_AVAILABLE_OUTLINED,
                GREEN,
            ),
        }
        title, detail, icon, color = configs.get(
            self.practice_mode,
            (
                "当前模式没有可练习的单词",
                "可以切换练习模式或练习范围后再试。",
                ft.Icons.QUIZ_OUTLINED,
                PINK,
            ),
        )
        return _card(
            ft.Column(
                controls=[
                    ft.Icon(icon, size=42, color=color),
                    _text(title, 19, INK, weight=ft.FontWeight.BOLD),
                    _text(
                        detail,
                        13,
                        MUTED,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Container(height=8),
                    _primary_button(
                        "切换到全部单词",
                        ft.Icons.ARROW_BACK_ROUNDED,
                        lambda _event: self._set_practice_mode("all"),
                    ),
                ],
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=40,
        )

    # -- 错题本 ------------------------------------------------------------

    def _book_scope_card(self) -> ft.Container:
        """创建错题本的统计范围选择卡片。"""
        scope_words = self._scope_words(self.book_scope)
        return _card(
            ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Icon(
                                ft.Icons.FACT_CHECK_OUTLINED,
                                size=20,
                                color=PINK,
                            ),
                            ft.Column(
                                controls=[
                                    _text(
                                        "统计范围",
                                        15,
                                        INK,
                                        weight=ft.FontWeight.BOLD,
                                    ),
                                    _text(
                                        f"当前：{self._scope_label(self.book_scope)}"
                                        f" · {len(scope_words)} 个单词",
                                        12,
                                        MUTED,
                                    ),
                                ],
                                spacing=2,
                                tight=True,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self._book_group_picker(
                        self.book_group_key,
                        self.book_scope,
                        on_select_group=lambda key: self._set_picker_group(
                            "book_group_key", key
                        ),
                        on_select_book=lambda book_id: self._set_book_scope(
                            f"book:{book_id}"
                        ),
                        include_all=True,
                        on_select_all=lambda: self._set_book_scope("all"),
                    ),
                ],
                spacing=10,
            ),
            padding=16,
        )

    def _book_view(self) -> list[ft.Control]:
        """汇总错题本记录，按错误率从高到低展示。"""
        scope_card = self._book_scope_card()
        lookup = {word.word.casefold(): word for word in self.words}
        entries: list[dict[str, Any]] = []

        for key, record in self.stats.records.items():
            attempts = record["attempts"]
            if attempts <= 0:
                continue
            correct = min(record["correct"], attempts)
            word = lookup.get(key)

            # 过滤掉已从词库删除的义项，避免展示过期统计
            missed_raw = record.get("missed", {})
            if not isinstance(missed_raw, dict):
                missed_raw = {}
            if word is not None:
                current_meanings = set(word.meanings)
                missed_raw = {
                    meaning: count
                    for meaning, count in missed_raw.items()
                    if meaning in current_meanings
                }
            missed = {
                meaning: count
                for meaning, count in missed_raw.items()
                if isinstance(meaning, str)
                and isinstance(count, int)
                and count > 0
            }

            entries.append(
                {
                    "word": word.word if word is not None else key,
                    "pos": word.pos if word is not None else "—",
                    "meanings": word.meanings if word is not None else (),
                    "attempts": attempts,
                    "correct": correct,
                    "accuracy": correct / attempts,
                    "wrong_rate": 1.0 - correct / attempts,
                    "missed": missed,
                    "due": record.get("due", ""),
                    "level": record.get("level", 0),
                    "due_today": is_due_record(record),
                }
            )

        # 按当前词库/分组范围过滤统计记录
        if self.book_scope != "all":
            scope_keys = {
                word.word.casefold()
                for word in self._scope_words(self.book_scope)
            }
            entries = [
                item
                for item in entries
                if item["word"].casefold() in scope_keys
            ]

        if not entries:
            self.selected_book_words.clear()
            return [
                scope_card,
                self._book_empty_card(
                    "当前范围内还没有练习记录，可以完成练习后再来查看；"
                    "也可以切换到其它词库、分组或全部词库。"
                    if self.book_scope != "all"
                    else None
                ),
            ]

        valid_keys = {item["word"].casefold() for item in entries}
        self.selected_book_words &= valid_keys

        # 错误率高的排前面；错误率相同时，作答次数多的优先，最后按字母序
        entries.sort(
            key=lambda item: (
                -item["wrong_rate"],
                -item["attempts"],
                item["word"].casefold(),
            )
        )

        wrong_count = sum(
            1 for item in entries if item["correct"] < item["attempts"]
        )
        due_count = sum(1 for item in entries if item["due_today"])
        total_attempts = sum(item["attempts"] for item in entries)
        total_correct = sum(item["correct"] for item in entries)
        overall = total_correct / total_attempts if total_attempts else 0.0

        summary = ft.Row(
            controls=[
                self._summary_tile("已练习单词", str(len(entries))),
                self._summary_tile("待复习单词", str(wrong_count)),
                self._summary_tile("今日待复习", str(due_count)),
                self._summary_tile("累计作答", str(total_attempts)),
                self._summary_tile("总体正确率", f"{overall:.0%}"),
            ],
            spacing=10,
        )

        # “只看错题”保留答错过的单词；“今日待复习”保留按间隔今天到期的单词
        if self.book_filter == "all":
            filtered = entries
        elif self.book_filter == "wrong":
            filtered = [
                item
                for item in entries
                if item["correct"] < item["attempts"]
            ]
        else:
            filtered = [item for item in entries if item["due_today"]]

        if self.book_filter == "all":
            subtitle = (
                f"共 {len(filtered)} 个单词"
                " · 按错误率从高到低排列"
            )
        elif self.book_filter == "wrong":
            subtitle = (
                f"共 {len(filtered)} 个错题单词"
                " · 按错误率从高到低排列"
                if filtered
                else "当前没有错题"
            )
        elif filtered:
            subtitle = (
                f"共 {len(filtered)} 个今日待复习单词"
                " · 按错误率从高到低排列"
            )
        else:
            subtitle = "今日没有待复习的单词"
        header = ft.Row(
            controls=[
                ft.Column(
                    controls=[
                        _text(
                            "单词正确率",
                            17,
                            INK,
                            weight=ft.FontWeight.BOLD,
                        ),
                        _text(subtitle, 12, MUTED),
                    ],
                    spacing=2,
                ),
                self._segmented_control(
                    [
                        ("全部", "all"),
                        ("只看错题", "wrong"),
                        ("今日待复习", "due"),
                    ],
                    self.book_filter,
                    self._set_book_filter,
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        if not filtered:
            if self.book_filter == "due":
                empty_title = "今日没有待复习的单词"
                empty_detail = (
                    "当前范围内没有按艾宾浩斯间隔今天到期的单词。"
                )
                empty_icon = ft.Icons.EVENT_AVAILABLE_OUTLINED
                empty_color = GREEN
            else:
                empty_title = "没有错题"
                empty_detail = "当前所有练习过的单词都已全对。"
                empty_icon = ft.Icons.CHECK_CIRCLE_OUTLINE
                empty_color = GREEN
            body = ft.Column(
                controls=[
                    header,
                    ft.Container(height=1, bgcolor=BORDER),
                    ft.Column(
                        controls=[
                            ft.Icon(
                                empty_icon,
                                size=36,
                                color=empty_color,
                            ),
                            _text(
                                empty_title,
                                15,
                                INK,
                                weight=ft.FontWeight.W_600,
                            ),
                            _text(
                                empty_detail,
                                12,
                                MUTED,
                            ),
                            ft.TextButton(
                                content=ft.Text(
                                    "查看全部",
                                    size=14,
                                    color=PINK_DARK,
                                    weight=ft.FontWeight.W_600,
                                ),
                                on_click=lambda _event: self._set_book_filter(
                                    "all"
                                ),
                            ),
                        ],
                        spacing=6,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=12,
            )
            return [scope_card, summary, _card(body, padding=22)]

        page_size = 50
        total_pages = max(1, (len(filtered) + page_size - 1) // page_size)
        self.book_page = min(max(1, self.book_page), total_pages)
        start = (self.book_page - 1) * page_size

        rows: list[ft.Control] = []
        for index, item in enumerate(filtered[start:start + page_size]):
            if index > 0:
                rows.append(ft.Container(height=1, bgcolor=BORDER))
            rows.append(self._book_row(item))

        def go_book_page(target: int) -> None:
            self.book_page = target
            self.render()

        pager = ft.Row(
            controls=[
                ft.TextButton(
                    content=ft.Text(
                        "上一页",
                        size=14,
                        color=(
                            PINK_DARK
                            if self.book_page > 1
                            else MUTED
                        ),
                        weight=ft.FontWeight.W_600,
                    ),
                    disabled=self.book_page <= 1,
                    on_click=lambda _event: go_book_page(
                        self.book_page - 1
                    ),
                ),
                _text(f"第 {self.book_page} / {total_pages} 页", 12, MUTED),
                ft.TextButton(
                    content=ft.Text(
                        "下一页",
                        size=14,
                        color=(
                            PINK_DARK
                            if self.book_page < total_pages
                            else MUTED
                        ),
                        weight=ft.FontWeight.W_600,
                    ),
                    disabled=self.book_page >= total_pages,
                    on_click=lambda _event: go_book_page(
                        self.book_page + 1
                    ),
                ),
                _text(f"每页 {page_size} 词", 11, MUTED),
            ],
            spacing=6,
            alignment=ft.MainAxisAlignment.CENTER,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            visible=total_pages > 1,
        )

        filtered_keys = {item["word"].casefold() for item in filtered}
        selected_keys = self.selected_book_words & filtered_keys
        selected_count = len(selected_keys)
        all_selected = bool(filtered_keys) and selected_count == len(
            filtered_keys
        )

        def toggle_all(event: Any) -> None:
            if event.control.value:
                self.selected_book_words |= filtered_keys
            else:
                self.selected_book_words -= filtered_keys
            self.render()

        def clear_selection(_event: Any) -> None:
            self.selected_book_words -= filtered_keys
            self.render()

        selection_bar = ft.Container(
            bgcolor=NEUTRAL_BG,
            border_radius=ft.BorderRadius.all(10),
            padding=ft.Padding.symmetric(horizontal=10, vertical=2),
            content=ft.Row(
                controls=[
                    ft.Checkbox(
                        label="全选",
                        value=all_selected,
                        label_style=ft.TextStyle(size=14, color=MUTED),
                        on_change=toggle_all,
                    ),
                    _text(
                        f"已选 {selected_count} 个"
                        if selected_count
                        else "未选择",
                        12,
                        MUTED,
                    ),
                    ft.Container(expand=True),
                    ft.TextButton(
                        content=ft.Text(
                            "取消选择",
                            size=14,
                            color=PINK_DARK,
                            weight=ft.FontWeight.W_600,
                        ),
                        visible=selected_count > 0,
                        on_click=clear_selection,
                    ),
                    ft.FilledButton(
                        content=ft.Row(
                            controls=[
                                ft.Icon(
                                    ft.Icons.DELETE_OUTLINE,
                                    size=16,
                                    color=(
                                        ft.Colors.WHITE
                                        if selected_count
                                        else MUTED
                                    ),
                                ),
                                ft.Text(
                                    f"删除选中 ({selected_count})",
                                    size=15,
                                    color=(
                                        ft.Colors.WHITE
                                        if selected_count
                                        else MUTED
                                    ),
                                    weight=ft.FontWeight.W_600,
                                ),
                            ],
                            spacing=6,
                        ),
                        style=ft.ButtonStyle(animation_duration=90,
                            bgcolor=(
                                RED
                                if selected_count
                                else ft.Colors.with_opacity(0.12, RED)
                            ),
                            color=(
                                ft.Colors.WHITE
                                if selected_count
                                else MUTED
                            ),
                            padding=ft.Padding.symmetric(
                                horizontal=12,
                                vertical=8,
                            ),
                            shape=ft.RoundedRectangleBorder(radius=9),
                        ),
                        disabled=selected_count == 0,
                        on_click=lambda _event: self._confirm_delete_selected(
                            selected_keys
                        ),
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        list_card = _card(
            ft.Column(
                controls=[
                    header,
                    selection_bar,
                    ft.Container(height=1, bgcolor=BORDER),
                    *rows,
                    pager,
                ],
                spacing=10,
            ),
            padding=22,
        )

        return [scope_card, summary, list_card]

    def _summary_tile(self, label: str, value: str) -> ft.Container:
        """创建错题本顶部的统计小卡片。"""
        return ft.Container(
            expand=True,
            bgcolor=CARD,
            border=ft.Border.all(1, BORDER),
            border_radius=ft.BorderRadius.all(16),
            padding=ft.Padding.symmetric(horizontal=18, vertical=16),
            content=ft.Column(
                controls=[
                    _text(label, 12, MUTED),
                    _text(value, 26, INK, weight=ft.FontWeight.BOLD),
                ],
                spacing=4,
            ),
        )

    def _book_row(self, item: dict[str, Any]) -> ft.Control:
        """渲染错题本中的一行：选择框、单词信息、正确率和重置按钮。"""
        key = item["word"].casefold()
        accuracy = float(item["accuracy"])
        # 用颜色和标签快速区分掌握程度
        if accuracy >= 1:
            accent = GREEN
            status = _pill("已掌握", GREEN, GREEN_SOFT)
        elif accuracy >= 0.5:
            accent = AMBER
            status = _pill("待巩固", AMBER, AMBER_SOFT)
        else:
            accent = RED
            status = _pill("需加强", RED, RED_SOFT)

        meanings_text = "、".join(item.get("meanings") or ())
        meanings_line = (
            f"中文意思：{meanings_text}" if meanings_text else "中文意思：—"
        )

        left_controls: list[ft.Control] = [
            ft.Row(
                controls=[
                    _text(item["word"], 17, INK, weight=ft.FontWeight.BOLD),
                    _pos_badge(item["pos"], size=12),
                    ft.Icon(ft.Icons.INFO_OUTLINE, size=14, color=MUTED),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            _text(meanings_line, 13, INK, weight=ft.FontWeight.BOLD),
            _text(
                f"作答 {item['attempts']} 次 · 全对 {item['correct']} 次"
                f" · 答错 {item['attempts'] - item['correct']} 次",
                12,
                INK,
                weight=ft.FontWeight.W_600,
            ),
        ]

        # 只展示漏选次数最多的三个义项，避免行内容过长
        missed = item.get("missed", {})
        if missed:
            top_missed = sorted(
                missed.items(),
                key=lambda pair: (-pair[1], pair[0]),
            )[:3]
            missed_text = "常漏选：" + "、".join(
                f"{meaning}（{count} 次）"
                for meaning, count in top_missed
            )
            if len(missed) > 3:
                missed_text += " 等"
            left_controls.append(
                _text(missed_text, 12, AMBER, weight=ft.FontWeight.BOLD)
            )

        if item.get("due_today"):
            left_controls.append(
                _text(
                    "复习安排：今日待复习",
                    12,
                    AMBER,
                    weight=ft.FontWeight.BOLD,
                )
            )
        elif item.get("due"):
            left_controls.append(
                _text(
                    f"下次复习：{item['due']}",
                    12,
                    INK,
                    weight=ft.FontWeight.W_600,
                )
            )

        left = ft.Container(ink=True,
            content=ft.Column(controls=left_controls, spacing=4),
            expand=True,
            border_radius=ft.BorderRadius.all(8),
            padding=ft.Padding.symmetric(horizontal=6, vertical=2),
            tooltip="点击查看释义，并可编辑或删除该单词",
            on_click=lambda _event, word=item["word"]: self._show_word_detail(
                word
            ),
            on_hover=self._hover_detail,
        )

        select_box = ft.Checkbox(
            value=key in self.selected_book_words,
            on_change=lambda event, k=key: self._toggle_book_word(
                k, bool(event.control.value)
            ),
        )

        right = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        status,
                        _text(f"{accuracy:.0%}", 18, accent, weight=ft.FontWeight.BOLD),
                    ],
                    spacing=8,
                    alignment=ft.MainAxisAlignment.END,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.ProgressBar(
                    value=accuracy,
                    width=170,
                    bar_height=6,
                    color=accent,
                    bgcolor="#E8EEF6",
                    border_radius=ft.BorderRadius.all(3),
                ),
            ],
            spacing=7,
            horizontal_alignment=ft.CrossAxisAlignment.END,
        )

        reset_button = ft.IconButton(
            icon=ft.Icons.RESTART_ALT,
            icon_size=18,
            icon_color=MUTED,
            tooltip="重置该单词的作答记录",
            on_click=lambda _event, word=item["word"]: self._confirm_reset(
                word
            ),
        )

        return ft.Row(
            controls=[select_box, left, right, reset_button],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _hover_detail(self, event: Any) -> None:
        """鼠标悬停时给可点击行加浅色底色。"""
        hovered = event.data == "true" or event.data is True
        event.control.bgcolor = NEUTRAL_BG if hovered else None
        event.control.update()

    def _toggle_book_word(self, key: str, selected: bool) -> None:
        """记录错题本中某个单词的勾选状态。"""
        if selected:
            self.selected_book_words.add(key)
        else:
            self.selected_book_words.discard(key)
        self.render()

    def _toggle_library_word(self, key: str, selected: bool) -> None:
        """记录词库表格中某个单词的批量操作勾选状态。"""
        if selected:
            self.selected_library_words.add(key)
        else:
            self.selected_library_words.discard(key)
        self.render()

    def _book_empty_card(self, message: str | None = None) -> ft.Container:
        detail = message or (
            "完成一道题目后，这里会自动记录每个单词的作答次数和正确率。"
        )
        title = (
            "当前范围内还没有练习记录"
            if message is not None
            else "错题本还是空的"
        )
        return _card(
            ft.Column(
                controls=[
                    ft.Icon(ft.Icons.INSIGHTS_OUTLINED, size=42, color=PINK),
                    _text(title, 19, INK, weight=ft.FontWeight.BOLD),
                    _text(
                        detail,
                        13,
                        MUTED,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Container(height=8),
                    _primary_button(
                        "去练习",
                        ft.Icons.PLAY_ARROW_ROUNDED,
                        lambda _event: self._switch_view("quiz"),
                    ),
                ],
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=40,
        )

    # -- 词库 --------------------------------------------------------------

    # -- 词库与分组管理 ----------------------------------------------------

    def _tool_button(
        self,
        label: str,
        icon: str,
        on_click: Any,
    ) -> ft.TextButton:
        """创建词库管理卡片顶部的小工具按钮。"""
        return ft.TextButton(
            content=ft.Row(
                controls=[
                    ft.Icon(icon, size=16, color=PINK_DARK),
                    ft.Text(
                        label,
                        size=14,
                        color=PINK_DARK,
                        weight=ft.FontWeight.W_600,
                    ),
                ],
                spacing=5,
                tight=True,
            ),
            style=ft.ButtonStyle(
                bgcolor={
                    ft.ControlState.HOVERED: PINK_HOVER,
                    ft.ControlState.DEFAULT: NEUTRAL_BG,
                },
                side=ft.BorderSide(1, BORDER),
                overlay_color={
                    ft.ControlState.HOVERED: ft.Colors.with_opacity(0.14, PINK),
                    ft.ControlState.PRESSED: ft.Colors.with_opacity(0.28, PINK),
                },
                animation_duration=120,
                padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                shape=ft.RoundedRectangleBorder(radius=9),
            ),
            on_click=on_click,
        )

    def _row_text_button(
        self,
        label: str,
        on_click: Any,
        color: str = PINK_DARK,
    ) -> ft.TextButton:
        """创建管理列表每行右侧的紧凑文字按钮。"""
        return ft.TextButton(
            content=ft.Text(
                label,
                size=14,
                color=color,
                weight=ft.FontWeight.W_600,
            ),
            style=ft.ButtonStyle(
                overlay_color={
                    ft.ControlState.HOVERED: ft.Colors.with_opacity(0.12, PINK),
                    ft.ControlState.PRESSED: ft.Colors.with_opacity(0.24, PINK),
                },
                animation_duration=120,
                padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                shape=ft.RoundedRectangleBorder(radius=8),
            ),
            on_click=on_click,
        )

    def _dialog_text_field(
        self,
        *,
        value: str = "",
        hint_text: str = "",
        autofocus: bool = False,
        max_length: int | None = None,
        multiline: bool = False,
        min_lines: int = 1,
        max_lines: int | None = None,
        on_change: Any = None,
        on_submit: Any = None,
    ) -> ft.TextField:
        """创建对话框中的输入框，统一项目配色；支持多行。"""
        extra: dict[str, Any] = {}
        if multiline:
            extra = {
                "multiline": True,
                "min_lines": min_lines,
                "max_lines": max_lines,
            }
        return ft.TextField(
            value=value,
            hint_text=hint_text,
            autofocus=autofocus,
            max_length=max_length,
            text_size=16,
            color=INK,
            bgcolor=NEUTRAL_BG,
            filled=True,
            fill_color=NEUTRAL_BG,
            border_color=BORDER,
            focused_border_color=PINK,
            border_radius=ft.BorderRadius.all(10),
            content_padding=ft.Padding.symmetric(
                horizontal=12, vertical=10
            ),
            on_change=on_change,
            on_submit=on_submit,
            **extra,
        )

    def _show_message(self, title: str, message: str) -> None:
        """显示只有一个关闭按钮的提示对话框。"""
        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Text(
                title,
                size=20,
                color=INK,
                weight=ft.FontWeight.BOLD,
            ),
            content=ft.Container(
                width=400,
                content=ft.Text(
                    message,
                    size=16,
                    color=INK,
                    weight=ft.FontWeight.BOLD,
                ),
            ),
            actions=[
                _primary_button(
                    "知道了",
                    ft.Icons.CHECK_ROUNDED,
                    lambda _event: self.page.pop_dialog(),
                )
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    def _library_manage_card(self) -> ft.Container:
        """展示并管理全部词库和分组：新建、重命名、分组与删除。"""
        header = ft.Row(
            controls=[
                ft.Row(
                    controls=[
                        ft.Icon(
                            ft.Icons.LIBRARY_BOOKS_OUTLINED,
                            size=22,
                            color=PINK,
                        ),
                        ft.Column(
                            controls=[
                                _text(
                                    "词库与分组",
                                    17,
                                    INK,
                                    weight=ft.FontWeight.BOLD,
                                ),
                                _text(
                                    "一个词库可以同时加入多个分组",
                                    12,
                                    MUTED,
                                ),
                            ],
                            spacing=2,
                            tight=True,
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    controls=[
                        self._tool_button(
                            "新建词库",
                            ft.Icons.ADD_ROUNDED,
                            lambda _event: self._open_book_dialog(),
                        ),
                        self._tool_button(
                            "导入新词库",
                            ft.Icons.UPLOAD_FILE_OUTLINED,
                            lambda _event: self._open_import_new_book_dialog(),
                        ),
                        self._tool_button(
                            "新建分组",
                            ft.Icons.CREATE_NEW_FOLDER_OUTLINED,
                            lambda _event: self._open_group_dialog(),
                        ),
                    ],
                    spacing=6,
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        book_controls: list[ft.Control] = []
        for index, book in enumerate(self.books):
            if index > 0:
                book_controls.append(
                    ft.Container(height=1, bgcolor=BORDER)
                )
            book_controls.append(self._book_manage_row(book))
        books_section = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        _text(
                            "我的词库",
                            13,
                            INK,
                            weight=ft.FontWeight.W_600,
                        ),
                        _text(f"{len(self.books)} 个", 11, MUTED),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                *book_controls,
            ],
            spacing=2,
        )

        group_controls: list[ft.Control] = []
        if self.store.groups:
            def add_group_rows(parent_id: str | None, depth: int) -> None:
                for group in self.store.child_groups(parent_id):
                    if group_controls:
                        group_controls.append(
                            ft.Container(height=1, bgcolor=BORDER)
                        )
                    group_controls.append(
                        self._group_manage_row(group, depth)
                    )
                    add_group_rows(group.id, depth + 1)

            add_group_rows(None, 0)
        else:
            group_controls.append(
                ft.Container(
                    bgcolor=NEUTRAL_BG,
                    border_radius=ft.BorderRadius.all(10),
                    padding=ft.Padding.symmetric(
                        horizontal=12, vertical=12
                    ),
                    content=_text(
                        "还没有分组。点击「新建分组」把多个词库归到一组，"
                        "同一个词库可以加入多个分组。",
                        12,
                        MUTED,
                    ),
                )
            )
        groups_section = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        _text(
                            "分组",
                            13,
                            INK,
                            weight=ft.FontWeight.W_600,
                        ),
                        _text(f"{len(self.store.groups)} 个", 11, MUTED),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                *group_controls,
            ],
            spacing=2,
        )

        return _card(
            ft.Column(
                controls=[
                    header,
                    books_section,
                    ft.Container(height=1, bgcolor=BORDER),
                    groups_section,
                ],
                spacing=12,
            ),
            padding=22,
        )

    def _book_manage_row(self, book: WordBook) -> ft.Control:
        """创建管理卡片中的一行词库信息与操作按钮。"""
        groups = self.store.groups_for_book(book.id)
        group_controls: list[ft.Control] = [
            _text("分组：", 11, MUTED)
        ]
        if groups:
            for group in groups:
                group_controls.append(
                    _pill(self._group_path_label(group), PINK_DARK, PINK_SOFT)
                )
        else:
            group_controls.append(_text("未加入分组", 11, MUTED))

        info = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        _text(
                            book.name,
                            15,
                            INK,
                            weight=ft.FontWeight.W_600,
                        ),
                        _pill(
                            f"{len(book.words)} 个单词",
                            PINK_DARK,
                            PINK_SOFT,
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    wrap=True,
                ),
                ft.Row(
                    controls=group_controls,
                    spacing=6,
                    run_spacing=4,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=4,
            expand=True,
        )

        icon = ft.Container(
            width=34,
            height=34,
            bgcolor=PINK_SOFT,
            border_radius=ft.BorderRadius.all(10),
            alignment=ft.Alignment.CENTER,
            content=ft.Icon(
                ft.Icons.BOOK_OUTLINED,
                size=18,
                color=PINK_DARK,
            ),
        )

        actions = ft.Row(
            controls=[
                self._row_text_button(
                    "查看",
                    lambda _event, b=book.id: self._set_library_scope(
                        f"book:{b}"
                    ),
                ),
                self._row_text_button(
                    "导出",
                    lambda _event, b=book.id: self._export_book(b),
                ),
                self._row_text_button(
                    "重命名",
                    lambda _event, b=book.id: self._open_book_dialog(b),
                ),
                self._row_text_button(
                    "删除",
                    lambda _event, b=book.id: self._confirm_delete_book(b),
                    RED,
                ),
            ],
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        return ft.Container(
            padding=ft.Padding.symmetric(vertical=6),
            content=ft.Row(
                controls=[icon, info, actions],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _group_manage_row(self, group: WordGroup, depth: int = 0) -> ft.Control:
        """创建管理卡片中的一行分组信息与操作按钮（depth 用于树缩进）。"""
        member_books = self.store.books_in_group(group.id)
        subtree_books = self._group_subtree_books(group)
        word_count = len(
            self.store.words_in_books(book.id for book in subtree_books)
        )
        child_count = len(self.store.child_groups(group.id))
        member_controls: list[ft.Control] = [
            _text("包含词库：", 11, MUTED)
        ]
        if member_books:
            for book in member_books:
                member_controls.append(
                    _pill(book.name, PINK_DARK, PINK_SOFT)
                )
        elif child_count:
            member_controls.append(
                _text("由下方子分组管理词库", 11, MUTED)
            )
        else:
            member_controls.append(_text("暂未选择词库", 11, MUTED))

        info = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        _text(
                            group.name,
                            15,
                            INK,
                            weight=ft.FontWeight.W_600,
                        ),
                        _pill(
                            f"{len(subtree_books)} 个词库 · {word_count} 个单词",
                            PINK_DARK,
                            PINK_SOFT,
                        ),
                        *(
                            [_pill(f"{child_count} 个子分组", AMBER, AMBER_SOFT)]
                            if child_count
                            else []
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    wrap=True,
                ),
                ft.Row(
                    controls=member_controls,
                    spacing=6,
                    run_spacing=4,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=4,
            expand=True,
        )

        icon = ft.Container(
            width=34,
            height=34,
            bgcolor=PINK_SOFT,
            border_radius=ft.BorderRadius.all(10),
            alignment=ft.Alignment.CENTER,
            content=ft.Icon(
                ft.Icons.FOLDER_OUTLINED
                if child_count
                else ft.Icons.FOLDER_OPEN_OUTLINED,
                size=18,
                color=PINK_DARK,
            ),
        )

        actions = ft.Row(
            controls=[
                self._row_text_button(
                    "查看",
                    lambda _event, g=group.id: self._view_group_in_library(g),
                ),
                self._row_text_button(
                    "子分组",
                    lambda _event, g=group.id: self._open_group_dialog(
                        parent_id=g
                    ),
                ),
                self._row_text_button(
                    "移动",
                    lambda _event, g=group.id: self._open_move_group_dialog(g),
                ),
                self._row_text_button(
                    "编辑",
                    lambda _event, g=group.id: self._open_group_dialog(g),
                ),
                self._row_text_button(
                    "删除",
                    lambda _event, g=group.id: self._confirm_delete_group(g),
                    RED,
                ),
            ],
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        return ft.Container(
            padding=ft.Padding.only(left=depth * 18, top=6, bottom=6),
            content=ft.Row(
                controls=[icon, info, actions],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _open_move_group_dialog(self, group_id: str) -> None:
        """移动分组到新的父分组（或顶层）；禁止移入自身或后代。"""
        group = self.store.get_group(group_id)
        if group is None:
            return
        forbidden = {group.id, *self.store.descendant_group_ids(group.id)}
        options = [ft.dropdown.Option(key="", text="根目录（顶层分组）")]
        for candidate in self.store.groups:
            if candidate.id in forbidden:
                continue
            options.append(
                ft.dropdown.Option(
                    key=candidate.id,
                    text=" / ".join(
                        g.name for g in self.store.group_path(candidate.id)
                    ),
                )
            )
        dropdown = ft.Dropdown(
            value=group.parent_id or "",
            options=options,
            text_size=15,
            color=INK,
            bgcolor=NEUTRAL_BG,
            filled=True,
            fill_color=NEUTRAL_BG,
            border_color=BORDER,
            focused_border_color=PINK,
            border_radius=ft.BorderRadius.all(10),
            content_padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        )
        error_text = ft.Text("", size=14, color=RED, visible=False)

        def submit(_event: Any = None) -> None:
            try:
                self.store.move_group(group.id, dropdown.value or None)
            except (WordbookInputError, WordbookDataError) as exc:
                error_text.value = str(exc)
                error_text.visible = True
                self.page.update()
                return
            self.page.pop_dialog()
            self._handle_library_changed(group_changed=True)
            self.render()

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Text(
                f"移动分组「{group.name}」",
                size=20,
                color=INK,
                weight=ft.FontWeight.BOLD,
            ),
            content=ft.Column(
                controls=[
                    _text("选择新的父分组", 12, MUTED),
                    dropdown,
                    _text(
                        "不能移动到它自己或它的子分组里；移动不会改变其中的词库。",
                        11,
                        AMBER,
                    ),
                    error_text,
                ],
                spacing=8,
                tight=True,
                width=420,
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                _primary_button("移动", ft.Icons.DRIVE_FILE_MOVE_OUTLINED, submit),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    def _view_group_in_library(self, group_id: str) -> None:
        """从分组管理跳到词库页，并选中该分组（或首个有词库的子分组）。"""
        group = self.store.get_group(group_id)
        if group is None:
            return
        member_books = self.store.books_in_group(group.id)
        target_group = group
        if not member_books:
            # 教材分组自身只作为容器，词库在「基础」「拓展」等子分组里
            def first_book_group(gid: str) -> WordGroup | None:
                for child in self.store.child_groups(gid):
                    if self.store.books_in_group(child.id):
                        return child
                    found = first_book_group(child.id)
                    if found is not None:
                        return found
                return None

            child = first_book_group(group.id)
            if child is not None:
                target_group = child
                member_books = self.store.books_in_group(child.id)
        if not member_books:
            self._show_message(
                "查看分组",
                f"分组「{group.name}」中还没有词库，"
                "请点击「子分组」创建子分组，或点击「编辑」把词库加入该分组。",
            )
            return
        self.library_group_key = f"group:{target_group.id}"
        self.library_scope = f"book:{member_books[0].id}"
        self.library_query = ""
        self.selected_library_words.clear()
        self._switch_view("words")

    def _export_book(self, book_id: str) -> None:
        """把词库导出为独立 JSON 文件并提示保存路径。"""
        book = self.store.get_book(book_id)
        if book is None:
            return
        try:
            path = self.store.export_book(book.id)
        except (WordbookInputError, WordDataError) as exc:
            self._show_message("导出失败", str(exc))
            return
        self._show_message(
            "导出成功",
            f"已将词库「{book.name}」的 {len(book.words)} 个单词导出到：\n"
            f"{path}\n\n"
            "该文件可以用于备份、交给 AI 整理，或通过「导入新词库」重新导入。",
        )

    def _open_import_new_book_dialog(self) -> None:
        """粘贴 JSON 并直接创建包含这些单词的新词库。"""
        error_text = ft.Text("", size=14, color=RED, visible=False)

        def clear_error(_event: Any) -> None:
            if error_text.visible:
                error_text.visible = False
                self.page.update()

        name_field = self._dialog_text_field(
            hint_text="例如：四级核心词汇",
            autofocus=True,
            max_length=30,
            on_change=clear_error,
        )
        json_field = ft.TextField(
            multiline=True,
            min_lines=6,
            max_lines=12,
            text_size=15,
            color=INK,
            bgcolor=NEUTRAL_BG,
            filled=True,
            fill_color=NEUTRAL_BG,
            border_color=BORDER,
            focused_border_color=PINK,
            border_radius=ft.BorderRadius.all(10),
            content_padding=ft.Padding.all(12),
            hint_text="在这里粘贴 AI 生成的单词 JSON...",
            hint_style=ft.TextStyle(size=14, color=MUTED),
            on_change=clear_error,
        )

        def submit(_event: Any = None) -> None:
            name = (name_field.value or "").strip()
            if not name:
                error_text.value = "请先输入新词库的名称。"
                error_text.visible = True
                self.page.update()
                return
            try:
                result = parse_import_text(
                    json_field.value or "", self.words
                )
            except WordInputError as exc:
                error_text.value = str(exc)
                error_text.visible = True
                self.page.update()
                return

            if not result.added:
                # 没有任何有效新单词时不创建空词库，直接展示跳过原因
                self.page.pop_dialog()
                self.render()
                self._show_import_result(result)
                return

            try:
                created = self.store.create_book_with_words(
                    name, result.added
                )
            except (WordbookInputError, WordDataError) as exc:
                error_text.value = str(exc)
                error_text.visible = True
                self.page.update()
                return

            self.library_scope = f"book:{created.id}"
            self.library_query = ""
            self.import_book_id = created.id
            self.page.pop_dialog()
            self.render()
            self._show_import_result(result, created.name)

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.UPLOAD_FILE_OUTLINED,
                        size=22,
                        color=PINK,
                    ),
                    ft.Text(
                        "导入新词库",
                        size=20,
                        color=INK,
                        weight=ft.FontWeight.BOLD,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            content=ft.Column(
                controls=[
                    ft.Text(
                        "输入新词库名称并粘贴单词 JSON，程序会直接创建词库并导入"
                        "有效单词；已在任意词库中出现的单词会按重复跳过。",
                        size=14,
                        color=MUTED,
                    ),
                    _text(
                        "新词库名称",
                        12,
                        INK,
                        weight=ft.FontWeight.W_600,
                    ),
                    name_field,
                    json_field,
                    ft.Text(
                        '示例：[{"word": "abandon", "pos": "vt.", '
                        '"meanings": ["放弃", "抛弃"]}]',
                        size=12.5,
                        color=MUTED,
                        selectable=True,
                    ),
                    error_text,
                ],
                spacing=8,
                tight=True,
                width=500,
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                _primary_button(
                    "创建并导入",
                    ft.Icons.CHECK_ROUNDED,
                    submit,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    def _open_book_dialog(self, book_id: str | None = None) -> None:
        """打开新建或重命名词库的对话框。"""
        book = self.store.get_book(book_id) if book_id else None
        if book_id and book is None:
            return
        editing = book is not None
        error_text = ft.Text("", size=14, color=RED, visible=False)

        def clear_error(_event: Any) -> None:
            if error_text.visible:
                error_text.visible = False
                self.page.update()

        def submit(_event: Any = None) -> None:
            name = (name_field.value or "").strip()
            try:
                if editing:
                    assert book is not None
                    self.store.rename_book(book.id, name)
                else:
                    created = self.store.create_book(name)
                    self.library_scope = f"book:{created.id}"
                    self.library_query = ""
                    self.import_book_id = created.id
            except (WordbookInputError, WordbookDataError, WordDataError) as exc:
                error_text.value = str(exc)
                error_text.visible = True
                self.page.update()
                return
            self.page.pop_dialog()
            self.render()

        name_field = self._dialog_text_field(
            value=book.name if book else "",
            hint_text="例如：四级核心词汇",
            autofocus=True,
            max_length=30,
            on_change=clear_error,
            on_submit=submit,
        )

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Text(
                "重命名词库" if editing else "新建词库",
                size=20,
                color=INK,
                weight=ft.FontWeight.BOLD,
            ),
            content=ft.Column(
                controls=[
                    ft.Text(
                        "输入新的词库名称。"
                        if editing
                        else "新建后可立即把单词导入到这个词库。",
                        size=14,
                        color=MUTED,
                    ),
                    name_field,
                    error_text,
                ],
                spacing=8,
                tight=True,
                width=400,
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                _primary_button(
                    "保存" if editing else "创建",
                    ft.Icons.CHECK_ROUNDED,
                    submit,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    def _confirm_delete_book(self, book_id: str) -> None:
        """确认并删除词库，同时把它从所有分组中移除。"""
        book = self.store.get_book(book_id)
        if book is None:
            return
        if len(self.books) <= 1:
            self._show_message(
                "无法删除词库",
                "至少需要保留一个词库。可以先新建另一个词库再删除当前词库。",
            )
            return
        groups = self.store.groups_for_book(book.id)
        lines = [
            f"将删除词库「{book.name}」及其中的 {len(book.words)} 个单词。"
        ]
        if groups:
            names = "、".join(
                self._group_path_label(group) for group in groups
            )
            lines.append(
                f"该词库会同时从分组：{names} 中移除，分组本身会保留。"
            )
        lines.append("错题本中的历史作答记录不会被删除，词库文件会被删除。")
        lines.append("此操作无法撤销。")

        def confirm(_event: Any) -> None:
            try:
                self.store.delete_book(book.id)
            except (WordbookInputError, WordbookDataError, WordDataError) as exc:
                self.page.pop_dialog()
                self._show_message("删除失败", str(exc))
                return
            self.page.pop_dialog()
            self._handle_library_changed(words_changed=True)
            self.render()

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Text(
                "删除词库",
                size=20,
                color=INK,
                weight=ft.FontWeight.BOLD,
            ),
            content=ft.Container(
                width=420,
                content=ft.Text(
                    "\n".join(lines),
                    size=16,
                    color=INK,
                ),
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                ft.FilledButton(
                    content=ft.Text(
                        "删除",
                        size=16,
                        color=ft.Colors.WHITE,
                        weight=ft.FontWeight.BOLD,
                    ),
                    style=ft.ButtonStyle(animation_duration=90,
                        bgcolor=RED,
                        color=ft.Colors.WHITE,
                        padding=ft.Padding.symmetric(
                            horizontal=18, vertical=12
                        ),
                        shape=ft.RoundedRectangleBorder(radius=10),
                    ),
                    on_click=confirm,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    def _open_group_dialog(
        self,
        group_id: str | None = None,
        parent_id: str | None = None,
    ) -> None:
        """打开新建或编辑分组对话框，可多选词库并指定父分组（嵌套）。"""
        group = self.store.get_group(group_id) if group_id else None
        if group_id and group is None:
            return
        editing = group is not None
        selected: set[str] = set(group.book_ids) if group else set()
        if not editing and self.library_scope.startswith("book:"):
            scoped = self.store.get_book(self.library_scope[5:])
            if scoped is not None:
                selected.add(scoped.id)
        current_parent = group.parent_id if editing else parent_id
        forbidden = (
            {group.id, *self.store.descendant_group_ids(group.id)}
            if editing
            else set()
        )
        parent_options = [ft.dropdown.Option(key="", text="根目录（顶层分组）")]
        for candidate in self.store.groups:
            if candidate.id in forbidden:
                continue
            parent_options.append(
                ft.dropdown.Option(
                    key=candidate.id,
                    text=" / ".join(
                        g.name for g in self.store.group_path(candidate.id)
                    ),
                )
            )
        parent_dropdown = ft.Dropdown(
            value=current_parent or "",
            options=parent_options,
            text_size=15,
            color=INK,
            bgcolor=NEUTRAL_BG,
            filled=True,
            fill_color=NEUTRAL_BG,
            border_color=BORDER,
            focused_border_color=PINK,
            border_radius=ft.BorderRadius.all(10),
            content_padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        )
        error_text = ft.Text("", size=14, color=RED, visible=False)

        def clear_error(_event: Any) -> None:
            if error_text.visible:
                error_text.visible = False
                self.page.update()

        def toggle_member(book_id: str, checked: bool) -> None:
            if checked:
                selected.add(book_id)
            else:
                selected.discard(book_id)
            if error_text.visible:
                error_text.visible = False
                self.page.update()

        member_boxes: list[ft.Control] = []
        for book in self.books:
            member_boxes.append(
                ft.Container(
                    bgcolor=NEUTRAL_BG,
                    border_radius=ft.BorderRadius.all(8),
                    padding=ft.Padding.symmetric(
                        horizontal=8, vertical=0
                    ),
                    content=ft.Checkbox(
                        label=f"{book.name}（{len(book.words)} 个单词）",
                        value=book.id in selected,
                        label_style=ft.TextStyle(size=15, color=INK),
                        active_color=PINK,
                        check_color=ft.Colors.WHITE,
                        shape=ft.RoundedRectangleBorder(radius=6),
                        on_change=lambda event, bid=book.id: toggle_member(
                            bid, bool(event.control.value)
                        ),
                    ),
                )
            )

        def submit(_event: Any = None) -> None:
            name = (name_field.value or "").strip()
            ordered_ids = [
                book.id for book in self.books if book.id in selected
            ]
            chosen_parent = parent_dropdown.value or None
            try:
                if editing:
                    assert group is not None
                    self.store.update_group(group.id, name, ordered_ids)
                    if chosen_parent != group.parent_id:
                        self.store.move_group(group.id, chosen_parent)
                else:
                    created = self.store.create_group(
                        name, ordered_ids, parent_id=chosen_parent
                    )
                    self.library_query = ""
                    self.selected_library_words.clear()
                    if ordered_ids:
                        self.library_group_key = f"group:{created.id}"
                        self.library_scope = f"book:{ordered_ids[0]}"
                    else:
                        self.library_group_key = f"group:{created.id}"
                        self.library_scope = "all"
            except (WordbookInputError, WordbookDataError, WordDataError) as exc:
                error_text.value = str(exc)
                error_text.visible = True
                self.page.update()
                return
            self.page.pop_dialog()
            if editing:
                self._handle_library_changed(group_changed=True)
            self.render()

        name_field = self._dialog_text_field(
            value=group.name if group else "",
            hint_text="例如：四级高频",
            autofocus=True,
            max_length=30,
            on_change=clear_error,
            on_submit=submit,
        )

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Text(
                "编辑分组"
                if editing
                else ("新建子分组" if parent_id else "新建分组"),
                size=20,
                color=INK,
                weight=ft.FontWeight.BOLD,
            ),
            content=ft.Column(
                controls=[
                    ft.Text(
                        "分组名称",
                        14,
                        MUTED,
                    ),
                    name_field,
                    ft.Text(
                        "父分组（像文件夹一样可嵌套）",
                        14,
                        MUTED,
                    ),
                    parent_dropdown,
                    _text(
                        "包含的词库（可多选）",
                        12,
                        INK,
                        weight=ft.FontWeight.W_600,
                    ),
                    ft.Column(controls=member_boxes, spacing=6),
                    ft.Text(
                        "同一个词库可以同时加入多个分组；取消勾选只会把该词库"
                        "移出当前分组，不会删除词库。",
                        size=12.5,
                        color=AMBER,
                    ),
                    error_text,
                ],
                spacing=8,
                tight=True,
                width=440,
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                _primary_button(
                    "保存" if editing else "创建",
                    ft.Icons.CHECK_ROUNDED,
                    submit,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
            scrollable=True,
        )
        self.page.show_dialog(dialog)

    def _confirm_delete_group(self, group_id: str) -> None:
        """确认并删除分组，分组中的词库保持不动。"""
        group = self.store.get_group(group_id)
        if group is None:
            return
        child_count = len(self.store.child_groups(group.id))
        message = (
            f"将删除分组「{group.name}」。\n"
            f"分组中的 {len(group.book_ids)} 个词库不会被删除，"
            "只是解除它们与该分组的关系。\n"
            + (
                f"它的 {child_count} 个子分组会自动提升到上一级。\n"
                if child_count
                else ""
            )
            + "此操作无法撤销。"
        )

        def confirm(_event: Any) -> None:
            try:
                self.store.delete_group(group.id)
            except (WordbookInputError, WordbookDataError, WordDataError) as exc:
                self.page.pop_dialog()
                self._show_message("删除失败", str(exc))
                return
            self.page.pop_dialog()
            self._handle_library_changed(group_changed=True)
            self.render()

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Text(
                "删除分组",
                size=20,
                color=INK,
                weight=ft.FontWeight.BOLD,
            ),
            content=ft.Container(
                width=400,
                content=ft.Text(
                    message,
                    size=16,
                    color=INK,
                    weight=ft.FontWeight.BOLD,
                ),
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                ft.FilledButton(
                    content=ft.Text(
                        "删除",
                        size=16,
                        color=ft.Colors.WHITE,
                        weight=ft.FontWeight.BOLD,
                    ),
                    style=ft.ButtonStyle(animation_duration=90,
                        bgcolor=RED,
                        color=ft.Colors.WHITE,
                        padding=ft.Padding.symmetric(
                            horizontal=18, vertical=12
                        ),
                        shape=ft.RoundedRectangleBorder(radius=10),
                    ),
                    on_click=confirm,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    # -- 词库词汇表格 ------------------------------------------------------

    def _library_view(self) -> list[ft.Control]:
        """展示词库与分组管理卡片和可搜索的词汇表格。"""
        manage_card = self._library_manage_card()
        if not self.words:
            return [manage_card, self._library_empty_card()]
        return [manage_card, self._library_table_card()]

    def _library_selection_controls(
        self,
        filtered: list[Word],
    ) -> list[ft.Control]:
        """创建词库表格的批量选择与操作控件。"""
        filtered_keys = {word.word.casefold() for word in filtered}
        selected_keys = self.selected_library_words & filtered_keys
        selected_count = len(selected_keys)
        all_selected = bool(filtered_keys) and selected_count == len(
            filtered_keys
        )

        def toggle_all(event: Any) -> None:
            if event.control.value:
                self.selected_library_words |= filtered_keys
            else:
                self.selected_library_words -= filtered_keys
            self.render()

        def clear_selection(_event: Any) -> None:
            self.selected_library_words -= filtered_keys
            self.render()

        active_text_color = ft.Colors.WHITE if selected_count else MUTED
        return [
            ft.Checkbox(
                label="全选",
                value=all_selected,
                label_style=ft.TextStyle(size=14, color=MUTED),
                on_change=toggle_all,
            ),
            _text(
                f"已选 {selected_count} 个" if selected_count else "未选择",
                12,
                MUTED,
            ),
            ft.Container(expand=True),
            ft.TextButton(
                content=ft.Text(
                    "取消选择",
                    size=14,
                    color=PINK_DARK,
                    weight=ft.FontWeight.W_600,
                ),
                visible=selected_count > 0,
                on_click=clear_selection,
            ),
            ft.FilledButton(
                content=ft.Row(
                    controls=[
                        ft.Icon(
                            ft.Icons.DRIVE_FILE_MOVE_OUTLINED,
                            size=16,
                            color=active_text_color,
                        ),
                        ft.Text(
                            f"移动选中 ({selected_count})",
                            size=15,
                            color=active_text_color,
                            weight=ft.FontWeight.W_600,
                        ),
                    ],
                    spacing=6,
                ),
                style=ft.ButtonStyle(animation_duration=90,
                    bgcolor=(
                        PINK
                        if selected_count
                        else ft.Colors.with_opacity(0.12, PINK)
                    ),
                    color=active_text_color,
                    padding=ft.Padding.symmetric(
                        horizontal=12, vertical=8
                    ),
                    shape=ft.RoundedRectangleBorder(radius=9),
                ),
                disabled=selected_count == 0,
                on_click=lambda _event: self._open_move_words_dialog(
                    set(selected_keys)
                ),
            ),
            ft.FilledButton(
                content=ft.Row(
                    controls=[
                        ft.Icon(
                            ft.Icons.DELETE_OUTLINE,
                            size=16,
                            color=active_text_color,
                        ),
                        ft.Text(
                            f"删除选中 ({selected_count})",
                            size=15,
                            color=active_text_color,
                            weight=ft.FontWeight.W_600,
                        ),
                    ],
                    spacing=6,
                ),
                style=ft.ButtonStyle(animation_duration=90,
                    bgcolor=(
                        RED
                        if selected_count
                        else ft.Colors.with_opacity(0.12, RED)
                    ),
                    color=active_text_color,
                    padding=ft.Padding.symmetric(
                        horizontal=12, vertical=8
                    ),
                    shape=ft.RoundedRectangleBorder(radius=9),
                ),
                disabled=selected_count == 0,
                on_click=lambda _event: (
                    self._confirm_delete_library_words(set(selected_keys))
                ),
            ),
        ]

    def _library_table_card(self) -> ft.Container:
        """展示当前词库/分组范围下的可搜索词汇表格。"""
        base_words = self._scope_words(self.library_scope)
        all_keys = {word.word.casefold() for word in self.words}
        self.selected_library_words &= all_keys
        book_map = {
            word.word.casefold(): book.name
            for book in self.books
            for word in book.words
        }

        def filter_words(query: str) -> list[Word]:
            # 搜索范围：单词、词性和任意中文义项
            normalized = query.strip().casefold()
            if not normalized:
                return list(base_words)
            return [
                word
                for word in base_words
                if normalized in word.word.casefold()
                or normalized in word.pos.casefold()
                or any(
                    normalized in meaning.casefold()
                    for meaning in word.meanings
                )
            ]

        def build_rows(filtered: list[Word]) -> list[ft.Control]:
            if not filtered:
                empty_message = (
                    "当前范围内没有单词"
                    if not base_words
                    else "没有找到匹配的单词"
                )
                return [
                    ft.Container(
                        padding=ft.Padding.symmetric(vertical=26),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Column(
                            controls=[
                                ft.Icon(
                                    ft.Icons.SEARCH_OFF,
                                    size=30,
                                    color=MUTED,
                                ),
                                _text(
                                    empty_message,
                                    13,
                                    MUTED,
                                ),
                            ],
                            spacing=6,
                            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                ]

            controls: list[ft.Control] = []
            for index, word in enumerate(filtered):
                if index > 0:
                    controls.append(
                        ft.Container(height=1, bgcolor=BORDER)
                    )
                controls.append(
                    self._library_table_row(
                        word,
                        book_map.get(word.word.casefold(), "—"),
                    )
                )
            return controls

        page_size = 50
        table_body = ft.Column(spacing=0)
        page_label = _text("", 12, MUTED)
        prev_button = ft.TextButton(
            content=ft.Text(
                "上一页",
                size=14,
                color=PINK_DARK,
                weight=ft.FontWeight.W_600,
            ),
            on_click=lambda _event: go_page(-1),
        )
        next_button = ft.TextButton(
            content=ft.Text(
                "下一页",
                size=14,
                color=PINK_DARK,
                weight=ft.FontWeight.W_600,
            ),
            on_click=lambda _event: go_page(1),
        )
        pager = ft.Row(
            controls=[
                prev_button,
                page_label,
                next_button,
                _text(f"每页 {page_size} 词", 11, MUTED),
            ],
            spacing=6,
            alignment=ft.MainAxisAlignment.CENTER,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        def refresh_table(
            filtered: list[Word],
            *,
            reset_page: bool = False,
        ) -> None:
            if reset_page:
                self.library_page = 1
            total_pages = max(
                1, (len(filtered) + page_size - 1) // page_size
            )
            self.library_page = min(
                max(1, self.library_page), total_pages
            )
            start = (self.library_page - 1) * page_size
            table_body.controls = build_rows(
                filtered[start:start + page_size]
            )
            page_label.value = f"第 {self.library_page} / {total_pages} 页"
            prev_button.disabled = self.library_page <= 1
            next_button.disabled = self.library_page >= total_pages
            pager.visible = total_pages > 1

        def go_page(delta: int) -> None:
            self.library_page += delta
            refresh_table(filter_words(self.library_query))
            self.page.update()

        initial_filtered = filter_words(self.library_query)
        refresh_table(initial_filtered)
        selection_bar = ft.Container(
            bgcolor=NEUTRAL_BG,
            border_radius=ft.BorderRadius.all(10),
            padding=ft.Padding.symmetric(horizontal=10, vertical=2),
            content=ft.Row(
                controls=self._library_selection_controls(initial_filtered),
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        result_text = _text("", 12, MUTED)

        def update_result_text(query: str, count: int) -> None:
            result_text.value = (
                f"找到 {count} 个单词"
                if query
                else f"共 {count} 个单词"
            )

        # 输入时只替换表格行，不重建整个页面，避免搜索框失去焦点
        def update_results(query: str) -> None:
            filtered = filter_words(query)
            refresh_table(filtered, reset_page=True)
            selection_bar.content = ft.Row(
                controls=self._library_selection_controls(filtered),
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
            update_result_text(query, len(filtered))
            clear_button.visible = bool(query)
            self.page.update()

        def apply_search(event: Any) -> None:
            query = (event.control.value or "").strip()
            self.library_query = query
            update_results(query)

        def clear_search(_event: Any) -> None:
            search_field.value = ""
            self.library_query = ""
            update_results("")

        search_field = ft.TextField(
            value=self.library_query,
            hint_text="搜索单词、词性或中文意思",
            prefix_icon=ft.Icons.SEARCH,
            text_size=15,
            color=INK,
            bgcolor=NEUTRAL_BG,
            filled=True,
            fill_color=NEUTRAL_BG,
            border_color=BORDER,
            focused_border_color=PINK,
            border_radius=ft.BorderRadius.all(10),
            content_padding=ft.Padding.symmetric(
                horizontal=12,
                vertical=10,
            ),
            on_change=apply_search,
            expand=True,
        )
        clear_button = ft.TextButton(
            content=ft.Text(
                "清除",
                size=14,
                color=PINK_DARK,
                weight=ft.FontWeight.W_600,
            ),
            visible=bool(self.library_query),
            on_click=clear_search,
        )
        update_result_text(self.library_query, len(initial_filtered))

        header = ft.Row(
            controls=[
                ft.Row(
                    controls=[
                        _text(
                            "词库词汇",
                            17,
                            INK,
                            weight=ft.FontWeight.BOLD,
                        ),
                        _pill(
                            self._scope_label(self.library_scope),
                            PINK_DARK,
                            PINK_SOFT,
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                _text("点击任意单词查看详情、编辑或删除", 12, MUTED),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        scope_picker = self._book_group_picker(
            self.library_group_key,
            self.library_scope,
            on_select_group=lambda key: self._set_picker_group(
                "library_group_key", key
            ),
            on_select_book=lambda book_id: self._set_library_scope(
                f"book:{book_id}"
            ),
            include_all=True,
            on_select_all=lambda: self._set_library_scope("all"),
        )
        search_row = ft.Row(
            controls=[search_field, result_text, clear_button],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        table_header = ft.Container(
            bgcolor=NEUTRAL_BG,
            border_radius=ft.BorderRadius.all(8),
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            content=ft.Row(
                controls=[
                    ft.Container(width=36),
                    self._library_header_cell("单词", 2),
                    self._library_header_cell("词性", 1),
                    self._library_header_cell("中文意思", 4),
                    self._library_header_cell("所属词库", 2),
                    ft.Container(width=18),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        return _card(
            ft.Column(
                controls=[
                    header,
                    scope_picker,
                    search_row,
                    selection_bar,
                    table_header,
                    table_body,
                    pager,
                ],
                spacing=12,
            ),
            padding=22,
        )

    def _library_header_cell(
        self,
        label: str,
        flex: int,
    ) -> ft.Container:
        """创建词库表头单元格，flex 控制列宽比例。"""
        return ft.Container(
            expand=flex,
            alignment=ft.Alignment.CENTER_LEFT,
            content=ft.Text(
                label,
                size=12.5,
                color=MUTED,
                weight=ft.FontWeight.W_600,
            ),
        )

    def _library_table_row(
        self,
        word: Word,
        book_name: str = "—",
    ) -> ft.Control:
        """创建词库表格中的一行，并显示单词所属的词库。"""
        pos_badge = _pos_badge(word.pos, size=12)

        content = ft.Row(
            controls=[
                ft.Container(
                    expand=2,
                    content=_text(
                        word.word,
                        16,
                        INK,
                        weight=ft.FontWeight.BOLD,
                    ),
                ),
                ft.Container(
                    expand=1,
                    alignment=ft.Alignment.CENTER_LEFT,
                    content=pos_badge,
                ),
                ft.Container(
                    expand=4,
                    content=_text(
                        _meaning_pos_text(word),
                        13,
                        INK,
                        weight=ft.FontWeight.BOLD,
                    ),
                ),
                ft.Container(
                    expand=2,
                    alignment=ft.Alignment.CENTER_LEFT,
                    content=_text(
                        book_name,
                        12,
                        INK,
                        weight=ft.FontWeight.W_600,
                    ),
                ),
                ft.Icon(
                    ft.Icons.CHEVRON_RIGHT,
                    size=18,
                    color=MUTED,
                ),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        key = word.word.casefold()
        select_box = ft.Checkbox(
            value=key in self.selected_library_words,
            on_change=lambda event, k=key: self._toggle_library_word(
                k, bool(event.control.value)
            ),
        )
        clickable = ft.Container(ink=True,
            content=content,
            padding=ft.Padding.symmetric(horizontal=6, vertical=10),
            border_radius=ft.BorderRadius.all(8),
            tooltip="点击查看释义，并可编辑、移动或删除该单词",
            on_click=lambda _event, w=word.word: self._show_word_detail(w),
            on_hover=self._hover_detail,
            expand=True,
        )
        return ft.Container(
            content=ft.Row(
                controls=[select_box, clickable],
                spacing=4,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=ft.Padding.symmetric(horizontal=4, vertical=2),
        )

    def _library_empty_card(self) -> ft.Container:
        return _card(
            ft.Column(
                controls=[
                    ft.Icon(
                        ft.Icons.LIBRARY_BOOKS_OUTLINED,
                        size=42,
                        color=PINK,
                    ),
                    _text(
                        "词库中还没有单词",
                        19,
                        INK,
                        weight=ft.FontWeight.BOLD,
                    ),
                    _text(
                        "点击右上角的「添加词汇」导入单词。",
                        13,
                        MUTED,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Container(height=8),
                    _primary_button(
                        "添加词汇",
                        ft.Icons.ADD_ROUNDED,
                        lambda _event: self._open_import_dialog(),
                    ),
                ],
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=40,
        )

    def _open_move_words_dialog(self, word_keys: set[str]) -> None:
        """把单个或批量选中的单词移动到另一个词库。"""
        keys = {key.casefold() for key in word_keys}
        found = [
            (book, word)
            for book in self.books
            for word in book.words
            if word.word.casefold() in keys
        ]
        if not found:
            self._show_message(
                "无法移动",
                "找不到要移动的单词，可能已被删除。",
            )
            return
        if len(self.books) < 2:
            self._show_message(
                "无法移动",
                "至少需要两个词库才能移动单词。可以先在「词库与分组」中新建一个词库。",
            )
            return

        owner_ids = {book.id for book, _word in found}
        exclude_ids = set(owner_ids) if len(found) == 1 else set()
        available_books = [
            book for book in self.books if book.id not in exclude_ids
        ]
        default_target = next(
            (
                book
                for book in available_books
                if book.id not in owner_ids
            ),
            available_books[0],
        )
        target_id: str | None = default_target.id
        target_group_key = self._group_key_for_book(target_id)
        error_text = ft.Text("", size=14, color=RED, visible=False)

        def clear_error(_event: Any) -> None:
            if error_text.visible:
                error_text.visible = False
                self.page.update()

        target_hint = _text("", 12, MUTED)
        picker_box = ft.Container(content=None)

        def select_group(group_key: str) -> None:
            nonlocal target_group_key, target_id
            if group_key == target_group_key:
                return
            target_group_key = group_key
            group_books = {
                book.id
                for book in self._books_for_group_key(group_key)
                if book.id not in exclude_ids
            }
            if target_id not in group_books:
                target_id = None
            clear_error(None)
            render_targets()
            self.page.update()

        def select_target(book_id: str) -> None:
            nonlocal target_id
            if book_id == target_id:
                return
            target_id = book_id
            clear_error(None)
            render_targets()
            self.page.update()

        def render_targets() -> None:
            target = self.store.get_book(target_id) if target_id else None
            target_hint.value = (
                f"已选目标词库：{target.name}"
                if target is not None
                else "请选择分组和词库"
            )
            picker_box.content = self._book_group_picker(
                target_group_key,
                f"book:{target.id}" if target is not None else "",
                on_select_group=select_group,
                on_select_book=select_target,
                include_all=False,
                exclude_book_ids=exclude_ids,
                empty_text="该分组中没有可选词库。",
            )

        render_targets()

        preview = "、".join(word.word for _book, word in found[:8])
        if len(found) > 8:
            preview += f" 等 {len(found)} 个"

        def submit(_event: Any = None) -> None:
            if not target_id:
                error_text.value = "请先选择目标词库。"
                error_text.visible = True
                self.page.update()
                return
            target = self.store.get_book(target_id)
            if target is None:
                error_text.value = "目标词库不存在，可能已被删除。"
                error_text.visible = True
                self.page.update()
                return
            try:
                moved = self.store.move_words_to_book(keys, target.id)
            except (WordbookInputError, WordbookDataError, WordDataError) as exc:
                error_text.value = str(exc)
                error_text.visible = True
                self.page.update()
                return

            moved_keys = {word.word.casefold() for word in moved}
            self.selected_library_words -= moved_keys
            self.selected_library_words -= keys
            self._clear_quiz_session_state()
            self._clear_sentence_session_state()
            self.page.pop_dialog()
            self.render()

            skipped = len(found) - len(moved)
            if skipped > 0:
                self._show_message(
                    "移动完成",
                    f"已将 {len(moved)} 个单词移动到词库「{target.name}」；"
                    f"{skipped} 个单词已在目标词库中，已跳过。",
                )

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.DRIVE_FILE_MOVE_OUTLINED,
                        size=22,
                        color=PINK,
                    ),
                    ft.Text(
                        "移动单词"
                        if len(found) == 1
                        else f"移动 {len(found)} 个单词",
                        size=20,
                        color=INK,
                        weight=ft.FontWeight.BOLD,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            content=ft.Column(
                controls=[
                    ft.Text(
                        f"已选择：{preview}",
                        size=14,
                        color=INK,
                    ),
                    _text(
                        "目标词库（先选分组，再选组内词库）",
                        12,
                        INK,
                        weight=ft.FontWeight.W_600,
                    ),
                    target_hint,
                    picker_box,
                    ft.Text(
                        "移动后单词会从原词库移除并加入目标词库；"
                        "已经位于目标词库的单词会自动跳过。"
                        "错题本记录和情景句子关联保持不变。",
                        size=12.5,
                        color=AMBER,
                    ),
                    error_text,
                ],
                spacing=8,
                tight=True,
                width=440,
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                _primary_button(
                    "移动",
                    ft.Icons.DRIVE_FILE_MOVE_OUTLINED,
                    submit,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    def _confirm_delete_library_words(self, word_keys: set[str]) -> None:
        """确认并批量删除词库表格中选中的单词。"""
        keys = {key.casefold() for key in word_keys}
        found = [
            (book, word)
            for book in self.books
            for word in book.words
            if word.word.casefold() in keys
        ]
        if not found:
            return
        found_keys = {word.word.casefold() for _book, word in found}
        sentence_count = sum(
            1
            for sentence in self.sentences
            if sentence.word.casefold() in found_keys
        )
        preview = "、".join(word.word for _book, word in found[:8])
        if len(found) > 8:
            preview += f" 等 {len(found)} 个"
        book_names: list[str] = []
        for book, _word in found:
            if book.name not in book_names:
                book_names.append(book.name)

        lines = [
            f"将删除选中的 {len(found)} 个单词：{preview}。",
            f"涉及词库：{'、'.join(book_names)}。",
        ]
        if sentence_count:
            lines.append(
                f"句子库中有 {sentence_count} 条与这些单词相关的情景句子，"
                "删除后这些句子会失效并被跳过。"
            )
        lines.append("错题本中的历史作答记录会保留。")
        lines.append("此操作无法撤销。")

        def confirm(_event: Any) -> None:
            try:
                removed = self.store.delete_words(found_keys)
            except (WordbookInputError, WordbookDataError, WordDataError) as exc:
                self.page.pop_dialog()
                self._show_message("删除失败", str(exc))
                return
            removed_keys = {word.word.casefold() for word in removed}
            self.selected_library_words -= removed_keys
            self.selected_book_words -= removed_keys
            self.page.pop_dialog()
            self._handle_library_changed(words_changed=True)
            self.render()

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Text(
                "删除选中的单词",
                size=20,
                color=INK,
                weight=ft.FontWeight.BOLD,
            ),
            content=ft.Container(
                width=440,
                content=ft.Text(
                    "\n".join(lines),
                    size=16,
                    color=INK,
                ),
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                ft.FilledButton(
                    content=ft.Text(
                        f"删除 {len(found)} 个",
                        size=16,
                        color=ft.Colors.WHITE,
                        weight=ft.FontWeight.BOLD,
                    ),
                    style=ft.ButtonStyle(animation_duration=90,
                        bgcolor=RED,
                        color=ft.Colors.WHITE,
                        padding=ft.Padding.symmetric(
                            horizontal=18, vertical=12
                        ),
                        shape=ft.RoundedRectangleBorder(radius=10),
                    ),
                    on_click=confirm,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    def _open_edit_word_dialog(self, word_text: str) -> None:
        """打开编辑单词对话框，可修改拼写、词性和中文意思。"""
        book = self.store.book_of_word(word_text)
        if book is None:
            return
        key = word_text.casefold()
        original = next(
            (
                item
                for item in book.words
                if item.word.casefold() == key
            ),
            None,
        )
        if original is None:
            return
        error_text = ft.Text("", size=14, color=RED, visible=False)

        def clear_error(_event: Any) -> None:
            if error_text.visible:
                error_text.visible = False
                self.page.update()

        def show_error(message: str) -> None:
            error_text.value = message
            error_text.visible = True
            self.page.update()

        word_field = self._dialog_text_field(
            value=original.word,
            hint_text="英文单词或短语",
            autofocus=True,
            max_length=80,
            on_change=clear_error,
        )
        pos_field = self._dialog_text_field(
            value=original.pos,
            hint_text="例如：n./vt.",
            max_length=40,
            on_change=clear_error,
        )
        meanings_field = self._dialog_text_field(
            value="\n".join(original.meanings),
            hint_text="每行填写一个中文意思",
            multiline=True,
            min_lines=4,
            max_lines=8,
            on_change=clear_error,
        )

        def submit(_event: Any = None) -> None:
            raw_word = (word_field.value or "").strip()
            if not raw_word:
                show_error("单词不能为空。")
                return
            pos, pos_error = _validate_import_pos(
                (pos_field.value or "").strip()
            )
            if pos_error:
                show_error(pos_error)
                return
            assert pos is not None

            meanings: list[str] = []
            for line in (meanings_field.value or "").splitlines():
                meaning = line.strip()
                if not meaning:
                    continue
                if (
                    NUMBERING_RE.match(meaning)
                    or POS_PREFIX_RE.match(meaning)
                    or "；" in meaning
                    or ";" in meaning
                ):
                    show_error(
                        f'中文意思 "{meaning}" 不符合格式：'
                        "不要包含序号、词性前缀或分号。"
                    )
                    return
                if meaning in meanings:
                    continue
                meanings.append(meaning)
            if not meanings:
                show_error("请至少填写一个中文意思。")
                return

            new_word = Word(
                word=raw_word,
                pos=pos,
                meanings=tuple(meanings),
                senses=_merge_senses(original, pos, meanings),
            )
            try:
                self.store.update_word(book.id, original.word, new_word)
            except (WordbookInputError, WordbookDataError, WordDataError) as exc:
                show_error(str(exc))
                return

            old_key = original.word.casefold()
            new_key = new_word.word.casefold()
            removed_sentences = 0
            sentences_changed = False
            updated_sentences: list[Sentence] = []
            for sentence in self.sentences:
                if sentence.word.casefold() != old_key:
                    updated_sentences.append(sentence)
                    continue
                if sentence.meaning not in new_word.meanings:
                    removed_sentences += 1
                    sentences_changed = True
                    continue
                if sentence.word != new_word.word:
                    sentence = Sentence(
                        word=new_word.word,
                        sentence=sentence.sentence,
                        meaning=sentence.meaning,
                        translation=sentence.translation,
                    )
                    sentences_changed = True
                updated_sentences.append(sentence)
            self.sentences = updated_sentences

            sentence_save_error = ""
            if sentences_changed:
                try:
                    save_sentences(
                        self.sentences, self.base_dir / "sentences.json"
                    )
                except SentenceDataError as exc:
                    sentence_save_error = str(exc)

            if old_key != new_key:
                self.stats.rename_word(
                    original.word, new_word.word
                )
                if old_key in self.selected_book_words:
                    self.selected_book_words.discard(old_key)
                    self.selected_book_words.add(new_key)

            # 词义变化后旧题目可能过期，结束进行中的练习
            self._clear_quiz_session_state()
            self._clear_sentence_session_state()
            self.page.pop_dialog()
            self.render()

            notes: list[str] = []
            if removed_sentences:
                notes.append(
                    f"有 {removed_sentences} 条情景句子因为对应义项"
                    "已被移除而同步删除。"
                )
            if sentence_save_error:
                notes.append(
                    f"词库已保存，但句子库保存失败：{sentence_save_error}"
                )
            if notes:
                self._show_message(
                    "编辑完成",
                    "单词已保存。\n" + "\n".join(notes),
                )

        word_field.on_submit = submit
        pos_field.on_submit = submit

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.EDIT_OUTLINED,
                        size=22,
                        color=PINK,
                    ),
                    ft.Text(
                        "编辑单词",
                        size=20,
                        color=INK,
                        weight=ft.FontWeight.BOLD,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            content=ft.Column(
                controls=[
                    _text(
                        f"所属词库：{book.name}",
                        12,
                        MUTED,
                    ),
                    _text(
                        "单词",
                        12,
                        INK,
                        weight=ft.FontWeight.W_600,
                    ),
                    word_field,
                    _text(
                        "词性（多个词性用 / 连接，例如 n./vt.）",
                        12,
                        INK,
                        weight=ft.FontWeight.W_600,
                    ),
                    pos_field,
                    _text(
                        "中文意思（每行一个）",
                        12,
                        INK,
                        weight=ft.FontWeight.W_600,
                    ),
                    meanings_field,
                    ft.Text(
                        "修改拼写时，词库中的句子、错题本记录会同步更新；"
                        "删除已在使用的义项会同步删除对应的情景句子。",
                        size=12.5,
                        color=AMBER,
                    ),
                    error_text,
                ],
                spacing=6,
                tight=True,
                width=440,
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                _primary_button(
                    "保存",
                    ft.Icons.CHECK_ROUNDED,
                    submit,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
            scrollable=True,
        )
        self.page.show_dialog(dialog)

    def _confirm_delete_word(self, word_text: str) -> None:
        """确认并从词库中删除单个单词。"""
        book = self.store.book_of_word(word_text)
        if book is None:
            return
        key = word_text.casefold()
        word = next(
            (
                item
                for item in book.words
                if item.word.casefold() == key
            ),
            None,
        )
        if word is None:
            return

        sentence_count = sum(
            1
            for sentence in self.sentences
            if sentence.word.casefold() == key
        )
        record = self.stats.records.get(key)
        lines = [
            f"将从词库「{book.name}」中删除单词「{word.word}」"
            f"及其 {len(word.meanings)} 个中文意思。"
        ]
        if sentence_count:
            lines.append(
                f"句子库中有 {sentence_count} 条与它相关的情景句子，"
                "删除后这些句子会失效并被跳过。"
            )
        if record and record.get("attempts", 0) > 0:
            lines.append(
                f"错题本中该单词的 {record['attempts']} 次作答记录会保留。"
            )
        lines.append("此操作无法撤销。")

        def confirm(_event: Any) -> None:
            try:
                self.store.delete_word(book.id, word.word)
            except (WordbookInputError, WordbookDataError, WordDataError) as exc:
                self.page.pop_dialog()
                self._show_message("删除失败", str(exc))
                return
            self.selected_book_words.discard(key)
            self.page.pop_dialog()
            self._handle_library_changed(words_changed=True)
            self.render()

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Text(
                "删除单词",
                size=20,
                color=INK,
                weight=ft.FontWeight.BOLD,
            ),
            content=ft.Container(
                width=420,
                content=ft.Text(
                    "\n".join(lines),
                    size=16,
                    color=INK,
                ),
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                ft.FilledButton(
                    content=ft.Text(
                        "删除",
                        size=16,
                        color=ft.Colors.WHITE,
                        weight=ft.FontWeight.BOLD,
                    ),
                    style=ft.ButtonStyle(animation_duration=90,
                        bgcolor=RED,
                        color=ft.Colors.WHITE,
                        padding=ft.Padding.symmetric(
                            horizontal=18, vertical=12
                        ),
                        shape=ft.RoundedRectangleBorder(radius=10),
                    ),
                    on_click=confirm,
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    def _show_word_detail(self, word_text: str) -> None:
        """打开单词详情弹窗，展示释义和练习记录。"""
        key = word_text.casefold()
        word = next(
            (
                item
                for item in self.words
                if item.word.casefold() == key
            ),
            None,
        )
        record = self.stats.records.get(key)
        # 单词可能已从词库删除，但错题本里仍有记录，此时仍显示名称
        display_word = word.word if word is not None else word_text

        title_controls: list[ft.Control] = [
            ft.Text(
                display_word,
                size=26,
                color=INK,
                weight=ft.FontWeight.BOLD,
                selectable=True,
                expand=True,
            )
        ]
        if word is not None:
            title_controls.append(_pos_badge(word.pos, size=13))

        content: list[ft.Control] = []
        if word is not None:
            book = self.store.book_of_word(word.word)
            info_controls: list[ft.Control] = []
            if book is not None:
                info_controls.append(
                    _pill(book.name, PINK_DARK, PINK_SOFT, size=12)
                )
                groups = self.store.groups_for_book(book.id)
                info_controls.append(_text("分组：", 12, MUTED))
                if groups:
                    info_controls.extend(
                        _pill(
                            self._group_path_label(group),
                            PINK_DARK,
                            PINK_SOFT,
                            size=12,
                        )
                        for group in groups
                    )
                else:
                    info_controls.append(_text("未加入分组", 12, MUTED))
            content.append(
                ft.Column(
                    controls=[
                        _text(
                            "所属词库",
                            12,
                            MUTED,
                            weight=ft.FontWeight.W_600,
                        ),
                        ft.Row(
                            controls=info_controls,
                            spacing=6,
                            run_spacing=4,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=8,
                )
            )
            sense_pairs = _sense_pairs(word)
            multi_pos = len({pos for pos, _ in sense_pairs}) > 1
            meaning_items = [
                ft.Row(
                    controls=(
                        [_pos_badge(pos, size=12)]
                        if multi_pos
                        else [
                            ft.Container(
                                width=6,
                                height=6,
                                bgcolor=PINK,
                                border_radius=ft.BorderRadius.all(3),
                            )
                        ]
                    )
                    + [
                        ft.Text(
                            meaning,
                            size=17,
                            color=INK,
                            weight=ft.FontWeight.BOLD,
                            expand=True,
                        )
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
                for pos, meaning in sense_pairs
            ]
            content.append(
                ft.Column(
                    controls=[
                        _text(
                            "中文意思",
                            12,
                            MUTED,
                            weight=ft.FontWeight.W_600,
                        ),
                        ft.Container(
                            bgcolor=NEUTRAL_BG,
                            border_radius=ft.BorderRadius.all(10),
                            padding=ft.Padding.all(14),
                            content=ft.Column(
                                controls=meaning_items,
                                spacing=10,
                            ),
                        ),
                    ],
                    spacing=8,
                )
            )
        else:
            content.append(
                ft.Container(
                    bgcolor=AMBER_SOFT,
                    border_radius=ft.BorderRadius.all(10),
                    padding=ft.Padding.all(12),
                    content=ft.Text(
                        "该单词已不在词库中，无法显示释义。",
                        size=15,
                        color=AMBER,
                    ),
                )
            )

        if record and record.get("attempts", 0) > 0:
            attempts = record["attempts"]
            correct = min(record.get("correct", 0), attempts)
            accuracy = correct / attempts
            if accuracy >= 1:
                stats_color = GREEN
            elif accuracy >= 0.5:
                stats_color = AMBER
            else:
                stats_color = RED

            stats_controls: list[ft.Control] = [
                _text(
                    "练习记录",
                    12,
                    MUTED,
                    weight=ft.FontWeight.W_600,
                ),
                _text(
                    f"作答 {attempts} 次 · 全对 {correct} 次"
                    f" · 正确率 {accuracy:.0%}",
                    13,
                    stats_color,
                    weight=ft.FontWeight.W_600,
                ),
            ]
            if is_due_record(record):
                stats_controls.append(
                    _text("复习安排：今日待复习", 12, AMBER)
                )
            elif record.get("due"):
                stats_controls.append(
                    _text(
                        f"下次复习：{record['due']}"
                        f"（复习阶段 {record.get('level', 0)}）",
                        12,
                        MUTED,
                    )
                )

            missed_raw = record.get("missed", {})
            if not isinstance(missed_raw, dict):
                missed_raw = {}
            if word is not None:
                allowed = set(word.meanings)
                missed_raw = {
                    meaning: count
                    for meaning, count in missed_raw.items()
                    if meaning in allowed
                }
            missed = sorted(
                (
                    (meaning, count)
                    for meaning, count in missed_raw.items()
                    if isinstance(meaning, str)
                    and isinstance(count, int)
                    and count > 0
                ),
                key=lambda pair: (-pair[1], pair[0]),
            )[:3]
            if missed:
                stats_controls.append(
                    _text(
                        "常漏选：" + "、".join(
                            f"{meaning}（{count} 次）"
                            for meaning, count in missed
                        ),
                        12,
                        AMBER,
                    )
                )
            content.append(
                ft.Column(
                    controls=stats_controls,
                    spacing=6,
                )
            )

        ext_panel = self._extension_panel(display_word)
        if ext_panel is not None:
            content.append(ext_panel)

        detail_actions: list[ft.Control] = []
        if word is not None:
            detail_actions.extend(
                [
                    ft.TextButton(
                        content=ft.Text(
                            "编辑",
                            size=16,
                            color=PINK_DARK,
                            weight=ft.FontWeight.W_600,
                        ),
                        on_click=lambda _event, w=word.word: (
                            self.page.pop_dialog(),
                            self._open_edit_word_dialog(w),
                        ),
                    ),
                    ft.TextButton(
                        content=ft.Text(
                            "移动",
                            size=16,
                            color=PINK_DARK,
                            weight=ft.FontWeight.W_600,
                        ),
                        on_click=lambda _event, w=word.word: (
                            self.page.pop_dialog(),
                            self._open_move_words_dialog({w.casefold()}),
                        ),
                    ),
                    ft.TextButton(
                        content=ft.Text(
                            "删除",
                            size=16,
                            color=RED,
                            weight=ft.FontWeight.W_600,
                        ),
                        on_click=lambda _event, w=word.word: (
                            self.page.pop_dialog(),
                            self._confirm_delete_word(w),
                        ),
                    ),
                ]
            )
        detail_actions.append(
            _primary_button(
                "关闭",
                ft.Icons.CHECK_ROUNDED,
                lambda _event: self.page.pop_dialog(),
            )
        )

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Row(
                controls=title_controls,
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            content=ft.Column(
                controls=content,
                spacing=14,
                tight=True,
                width=460,
            ),
            actions=detail_actions,
            actions_alignment=ft.MainAxisAlignment.END,
            scrollable=True,
        )
        self.page.show_dialog(dialog)

    # -- 情景练习 ----------------------------------------------------------

    def _sentence_session_finished(self) -> bool:
        """本轮最后一句是否已经作答。"""
        return (
            bool(self.sentence_questions)
            and self.sentence_answered
            and self.sentence_index == len(self.sentence_questions) - 1
        )

    def _build_sentence_session(self, count: int) -> list[ClozeQuestion]:
        """从当前情景范围内随机挑选句子并生成题目。"""
        candidates = list(self._scope_sentences())
        self.rng.shuffle(candidates)
        questions: list[ClozeQuestion] = []
        for sentence in candidates:
            if len(questions) >= count:
                break
            question = build_cloze(sentence, self.words, self.rng)
            if question is not None:
                questions.append(question)
        return questions

    def _start_sentence_session(self, count: int) -> bool:
        """开始一轮情景练习；没有可用题目时返回 False。"""
        questions = self._build_sentence_session(count)
        if not questions:
            return False
        self.sentence_questions = questions
        self.sentence_index = 0
        self.sentence_selected = None
        self.sentence_answered = False
        self.sentence_correct_count = 0
        self.sentence_notice = ""
        self._persist_settings(sentence_count=count)
        self.render()
        return True

    def _restart_sentence_session(self, _event: Any = None) -> None:
        """沿用上一轮的句数重新开始。"""
        count = len(self.sentence_questions)
        if not self._start_sentence_session(count):
            self._reset_sentence_session()

    def _reset_sentence_session(self) -> None:
        """结束情景练习并返回句子库。"""
        self.sentence_questions = []
        self.sentence_index = 0
        self.sentence_selected = None
        self.sentence_answered = False
        self.sentence_correct_count = 0
        self.sentence_notice = ""
        self.render()

    def _next_sentence(self, _event: Any = None) -> None:
        """进入下一句；已经是最后一句时保持不动。"""
        if not self.sentence_questions:
            return
        if self.sentence_index >= len(self.sentence_questions) - 1:
            return
        self.sentence_index += 1
        self.sentence_selected = None
        self.sentence_answered = False
        self.sentence_notice = ""
        self.render()

    def _select_sentence_option(self, option: str) -> None:
        """选择情景题的一个单词选项。"""
        if self.sentence_answered:
            return
        self.sentence_selected = option
        self.sentence_notice = ""
        self.render()

    def _submit_sentence(self, _event: Any = None) -> None:
        """提交情景题答案并写入对应单词的统计。"""
        if not self.sentence_questions or self.sentence_answered:
            return
        if not self.sentence_selected:
            self.sentence_notice = "请选择一个单词。"
            self.render()
            return

        question = self.sentence_questions[self.sentence_index]
        is_correct = self.sentence_selected == question.correct
        self.sentence_answered = True
        self.sentence_notice = ""
        self.stats.record(question.target.word, is_correct)
        if is_correct:
            self.sentence_correct_count += 1
        self.render()

    def _dont_know_sentence(self, _event: Any = None) -> None:
        """放弃当前情景题，按答错记录。"""
        if not self.sentence_questions or self.sentence_answered:
            return
        question = self.sentence_questions[self.sentence_index]
        self.sentence_selected = None
        self.sentence_answered = True
        self.sentence_notice = ""
        self.stats.record(question.target.word, False)
        self.render()

    def _sentence_view(self) -> list[ft.Control]:
        """情景练习进行中显示答题卡，否则显示设置和句子列表。"""
        if self.sentence_questions:
            return [self._sentence_quiz_card()]
        return self._sentence_setup_view()

    def _sentence_scope_card(self) -> ft.Container:
        """创建情景练习范围选择卡片。"""
        scoped_count = len(self._scope_sentences())
        return _card(
            ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Icon(
                                ft.Icons.AUTO_STORIES_OUTLINED,
                                size=20,
                                color=PINK,
                            ),
                            ft.Column(
                                controls=[
                                    _text(
                                        "情景范围",
                                        15,
                                        INK,
                                        weight=ft.FontWeight.BOLD,
                                    ),
                                    _text(
                                        f"当前：{self._scope_label(self.sentence_scope)}"
                                        f" · {scoped_count} 个句子",
                                        12,
                                        MUTED,
                                    ),
                                ],
                                spacing=2,
                                tight=True,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self._book_group_picker(
                        self.sentence_group_key,
                        self.sentence_scope,
                        on_select_group=lambda key: self._set_picker_group(
                            "sentence_group_key", key
                        ),
                        on_select_book=lambda book_id: self._set_sentence_scope(
                            f"book:{book_id}"
                        ),
                        include_all=True,
                        on_select_all=lambda: self._set_sentence_scope("all"),
                    ),
                ],
                spacing=10,
            ),
            padding=16,
        )

    def _sentence_scope_empty_card(self) -> ft.Container:
        return _card(
            ft.Column(
                controls=[
                    ft.Icon(
                        ft.Icons.AUTO_STORIES_OUTLINED,
                        size=42,
                        color=PINK,
                    ),
                    _text(
                        "当前范围内还没有情景句子",
                        19,
                        INK,
                        weight=ft.FontWeight.BOLD,
                    ),
                    _text(
                        f"范围「{self._scope_label(self.sentence_scope)}」内"
                        "没有可用句子，可以切换到其它词库、分组或全部词库。",
                        13,
                        MUTED,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Container(height=8),
                    _primary_button(
                        "查看全部情景",
                        ft.Icons.ARROW_BACK_ROUNDED,
                        lambda _event: self._set_sentence_scope("all"),
                    ),
                ],
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=36,
        )

    def _sentence_setup_view(self) -> list[ft.Control]:
        """显示范围选择、句数选择、添加句子入口和已储存句子。"""
        scope_card = self._sentence_scope_card()
        if not self.sentences:
            return [scope_card, self._sentence_empty_card()]
        if not self._scope_sentences():
            return [scope_card, self._sentence_scope_empty_card()]
        return [
            scope_card,
            self._sentence_setup_card(),
            self._sentence_table_card(),
        ]

    def _sentence_setup_card(self) -> ft.Container:
        """创建情景练习的句数选择和开始按钮。"""
        error_text = ft.Text("", size=14, color=RED, visible=False)

        def clear_error(_event: Any) -> None:
            if error_text.visible:
                error_text.visible = False
                self.page.update()

        scoped_sentences = self._scope_sentences()
        default_count = min(
            max(1, self.settings.sentence_count),
            len(scoped_sentences),
        )
        count_field = ft.TextField(
            value=str(default_count),
            width=100,
            text_size=20,
            text_align=ft.TextAlign.CENTER,
            keyboard_type=ft.KeyboardType.NUMBER,
            color=INK,
            bgcolor=NEUTRAL_BG,
            filled=True,
            fill_color=NEUTRAL_BG,
            border_color=BORDER,
            focused_border_color=PINK,
            border_radius=ft.BorderRadius.all(10),
            content_padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            on_change=clear_error,
        )

        def start(_event: Any = None) -> None:
            raw = (count_field.value or "").strip()
            if (
                not raw.isdigit()
                or not 1 <= int(raw) <= len(scoped_sentences)
            ):
                error_text.value = (
                    f"请输入 1～{len(scoped_sentences)} 之间的句数。"
                )
                error_text.visible = True
                self.page.update()
                return
            if not self._start_sentence_session(int(raw)):
                error_text.value = (
                    "当前句子无法生成情景题，请检查词库和句子格式。"
                )
                error_text.visible = True
                self.page.update()

        count_field.on_submit = start

        return _card(
            ft.Column(
                controls=[
                    ft.Icon(
                        ft.Icons.AUTO_STORIES_OUTLINED,
                        size=42,
                        color=PINK,
                    ),
                    _text("情景填空", 19, INK, weight=ft.FontWeight.BOLD),
                    _text(
                        "根据完整句子和中文提示，选择空白处的单词。"
                        f"当前范围共 {len(scoped_sentences)} 个句子。",
                        13,
                        INK,
                        weight=ft.FontWeight.BOLD,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Row(
                        controls=[
                            count_field,
                            _text("句", 14, MUTED),
                            _primary_button(
                                "开始练习",
                                ft.Icons.PLAY_ARROW_ROUNDED,
                                start,
                            ),
                            ft.TextButton(
                                content=ft.Row(
                                    controls=[
                                        ft.Icon(
                                            ft.Icons.ADD_ROUNDED,
                                            size=16,
                                            color=PINK_DARK,
                                        ),
                                        ft.Text(
                                            "添加句子",
                                            size=15,
                                            color=PINK_DARK,
                                            weight=ft.FontWeight.W_600,
                                        ),
                                    ],
                                    spacing=5,
                                ),
                                on_click=lambda _event: (
                                    self._open_sentence_import_dialog()
                                ),
                            ),
                        ],
                        spacing=10,
                        alignment=ft.MainAxisAlignment.CENTER,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    error_text,
                ],
                spacing=12,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=36,
        )

    def _sentence_table_card(self) -> ft.Container:
        """以表格展示当前情景范围内的句子、答案和中文提示。"""
        scoped_sentences = self._scope_sentences()
        rows: list[ft.Control] = []
        for index, sentence in enumerate(scoped_sentences):
            if index > 0:
                rows.append(ft.Container(height=1, bgcolor=BORDER))
            rows.append(self._sentence_table_row(sentence))

        header = ft.Container(
            bgcolor=NEUTRAL_BG,
            border_radius=ft.BorderRadius.all(8),
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            content=ft.Row(
                controls=[
                    self._sentence_header_cell("句子", 6),
                    self._sentence_header_cell("答案", 2),
                    self._sentence_header_cell("中文意思", 2),
                ],
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        return _card(
            ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            _text(
                                "已储存情景",
                                17,
                                INK,
                                weight=ft.FontWeight.BOLD,
                            ),
                            _pill(
                                self._scope_label(self.sentence_scope),
                                PINK_DARK,
                                PINK_SOFT,
                            ),
                            _text(
                                f"共 {len(scoped_sentences)} 句",
                                12,
                                MUTED,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    header,
                    *rows,
                ],
                spacing=10,
            ),
            padding=22,
        )

    def _sentence_header_cell(
        self,
        label: str,
        flex: int,
    ) -> ft.Container:
        """创建情景表格的表头单元格。"""
        return ft.Container(
            expand=flex,
            alignment=ft.Alignment.CENTER_LEFT,
            content=ft.Text(
                label,
                size=12.5,
                color=MUTED,
                weight=ft.FontWeight.W_600,
            ),
        )

    def _sentence_word_pos(self, word_text: str) -> Word | None:
        """查找情景答案单词的词条，用于显示词性徽章；单词已删除时返回 None。"""
        key = word_text.casefold()
        return next(
            (word for word in self.words if word.word.casefold() == key),
            None,
        )

    def _sentence_table_row(self, sentence: Sentence) -> ft.Control:
        """创建情景表格中的一行。"""
        sentence_controls: list[ft.Control] = [
            _text(sentence.sentence, 14, INK, weight=ft.FontWeight.BOLD)
        ]
        if sentence.translation:
            sentence_controls.append(
                _text(
                    sentence.translation,
                    12,
                    INK,
                    weight=ft.FontWeight.W_600,
                )
            )
        answer_controls: list[ft.Control] = [
            _text(
                sentence.word,
                14,
                PINK_DARK,
                weight=ft.FontWeight.BOLD,
            )
        ]
        owner = self._sentence_word_pos(sentence.word)
        if owner is not None:
            answer_controls.append(_pos_badge(owner.pos, size=11))

        return ft.Container(
            padding=ft.Padding.symmetric(horizontal=10, vertical=10),
            content=ft.Row(
                controls=[
                    ft.Container(
                        expand=6,
                        content=ft.Column(
                            controls=sentence_controls,
                            spacing=2,
                        ),
                    ),
                    ft.Container(
                        expand=2,
                        content=ft.Row(
                            controls=answer_controls,
                            spacing=6,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ),
                    ft.Container(
                        expand=2,
                        alignment=ft.Alignment.CENTER_LEFT,
                        content=ft.Row(
                            controls=[
                                _pill(
                                    sentence.meaning,
                                    PINK_DARK,
                                    PINK_SOFT,
                                    size=11,
                                )
                            ],
                            alignment=ft.MainAxisAlignment.START,
                        ),
                    ),
                ],
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _sentence_empty_card(self) -> ft.Container:
        return _card(
            ft.Column(
                controls=[
                    ft.Icon(
                        ft.Icons.AUTO_STORIES_OUTLINED,
                        size=42,
                        color=PINK,
                    ),
                    _text(
                        "还没有情景句子",
                        19,
                        INK,
                        weight=ft.FontWeight.BOLD,
                    ),
                    _text(
                        "可以粘贴 AI 生成的句子 JSON。每句必须包含一个 "
                        f"{BLANK}，答案必须是词库中的单词，"
                        "中文意思必须是该单词的已有义项。",
                        13,
                        MUTED,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    _text(
                        "详细格式和 AI 提示词见《句子格式说明.md》。",
                        12,
                        MUTED,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Container(height=8),
                    _primary_button(
                        "添加句子",
                        ft.Icons.ADD_ROUNDED,
                        lambda _event: self._open_sentence_import_dialog(),
                    ),
                ],
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=40,
        )

    def _sentence_quiz_card(self) -> ft.Container:
        """渲染当前这道情景填空题。"""
        question = self.sentence_questions[self.sentence_index]
        total = len(self.sentence_questions)

        top_row = ft.Row(
            controls=[
                ft.Row(
                    controls=[
                        _pill("情景填空", PINK_DARK, PINK_SOFT),
                        _text(
                            f"第 {self.sentence_index + 1} / {total} 句",
                            12,
                            MUTED,
                        ),
                        _pill(
                            self._scope_label(self.sentence_scope),
                            PINK_DARK,
                            PINK_SOFT,
                        ),
                    ],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                _text(
                    "选择空白处的单词",
                    12,
                    INK,
                    weight=ft.FontWeight.BOLD,
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        sentence_controls: list[ft.Control] = [
            self._cloze_sentence_text(question)
        ]
        sentence_box = ft.Container(
            bgcolor=NEUTRAL_BG,
            border=ft.Border.all(1, BORDER),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.all(18),
            content=ft.Column(
                controls=sentence_controls,
                spacing=8,
            ),
        )

        clue = ft.Container(
            bgcolor=AMBER_SOFT,
            border_radius=ft.BorderRadius.all(10),
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            content=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.LIGHTBULB_OUTLINE,
                        size=17,
                        color=AMBER,
                    ),
                    _text(
                        f"中文提示：{question.sentence.meaning}",
                        14,
                        AMBER,
                        weight=ft.FontWeight.BOLD,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        children: list[ft.Control] = [
            top_row,
            sentence_box,
            clue,
            ft.Column(
                controls=[
                    self._sentence_option_row(option)
                    for option in question.options
                ],
                spacing=10,
            ),
        ]

        if not self.sentence_answered:
            children.append(
                self._dont_know_row(self._dont_know_sentence)
            )
        if self.sentence_answered:
            children.append(self._sentence_result_banner())
            if self._sentence_session_finished():
                children.append(self._sentence_summary_banner())
        if self.sentence_notice:
            children.append(
                _text(
                    self.sentence_notice,
                    13,
                    RED,
                    weight=ft.FontWeight.BOLD,
                )
            )

        children.append(self._sentence_action_row())
        return _card(ft.Column(controls=children, spacing=13))

    def _cloze_sentence_text(self, question: ClozeQuestion) -> ft.Text:
        """把句子拆成文本片段和空位；作答后再把答案填进空位。"""
        parts = question.sentence.sentence.split(BLANK)
        spans: list[ft.TextSpan] = []
        for index, part in enumerate(parts):
            if part:
                spans.append(
                    ft.TextSpan(
                        text=part,
                        style=ft.TextStyle(
                            size=22,
                            color=INK,
                            weight=ft.FontWeight.BOLD,
                        ),
                    )
                )
            if index < len(parts) - 1:
                # 未作答时显示空位，作答后显示正确答案
                fill = (
                    question.correct
                    if self.sentence_answered
                    else "________"
                )
                spans.append(
                    ft.TextSpan(
                        text=fill,
                        style=ft.TextStyle(
                            size=22,
                            color=(
                                GREEN
                                if self.sentence_answered
                                else PINK_DARK
                            ),
                            weight=ft.FontWeight.BOLD,
                        ),
                    )
                )
        return ft.Text(
            spans=spans,
            size=22,
            color=INK,
            weight=ft.FontWeight.BOLD,
        )

    def _sentence_option_row(self, option: str) -> ft.Container:
        """渲染一个单词选项，作答后标出正确和错选。"""
        question = self.sentence_questions[self.sentence_index]
        selected = self.sentence_selected == option
        is_correct = option == question.correct

        status: ft.Control | None = None
        if self.sentence_answered:
            if is_correct:
                bgcolor = GREEN_SOFT
                border = GREEN
                color = GREEN
                icon = ft.Icons.CHECK_CIRCLE
                status = _pill("正确", GREEN, GREEN_SOFT)
            elif selected:
                bgcolor = RED_SOFT
                border = RED
                color = RED
                icon = ft.Icons.CANCEL
                status = _pill("错选", RED, RED_SOFT)
            else:
                bgcolor = CARD
                border = BORDER
                color = MUTED
                icon = ft.Icons.RADIO_BUTTON_UNCHECKED
        elif selected:
            bgcolor = PINK_SOFT
            border = PINK
            color = PINK_DARK
            icon = ft.Icons.RADIO_BUTTON_CHECKED
        else:
            bgcolor = NEUTRAL_BG
            border = BORDER
            color = INK
            icon = ft.Icons.RADIO_BUTTON_UNCHECKED

        controls: list[ft.Control] = [
            ft.Icon(icon, size=20, color=color),
            _text(
                option,
                16,
                color,
                weight=ft.FontWeight.BOLD,
                expand=True,
            ),
        ]
        if status is not None:
            controls.append(status)

        return ft.Container(ink=True,
            bgcolor=bgcolor,
            border=ft.Border.all(1, border),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            content=ft.Row(
                controls=controls,
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            on_click=(
                None
                if self.sentence_answered
                else lambda _event, value=option: (
                    self._select_sentence_option(value)
                )
            ),
        )

    def _sentence_result_banner(self) -> ft.Container:
        """显示情景题结果、正确答案和参考翻译。"""
        question = self.sentence_questions[self.sentence_index]
        exact = self.sentence_selected == question.correct
        if exact:
            bgcolor, color, icon, title = (
                GREEN_SOFT,
                GREEN,
                ft.Icons.CHECK_CIRCLE,
                "回答正确",
            )
        else:
            bgcolor, color, icon, title = (
                RED_SOFT,
                RED,
                ft.Icons.ERROR_OUTLINE,
                "回答错误",
            )

        lines: list[ft.Control] = [
            ft.Text(
                title,
                size=16,
                color=color,
                weight=ft.FontWeight.BOLD,
            ),
            ft.Row(
                controls=[
                    ft.Text(
                        "正确答案：",
                        size=15,
                        color=color,
                        weight=ft.FontWeight.BOLD,
                    ),
                    ft.Text(
                        question.correct,
                        size=15,
                        color=color,
                        weight=ft.FontWeight.BOLD,
                    ),
                    _pos_badge(question.target.pos, size=11),
                ],
                spacing=6,
                wrap=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        ]
        if question.sentence.translation:
            lines.append(
                ft.Text(
                    f"参考翻译：{question.sentence.translation}",
                    size=15,
                    color=INK,
                    weight=ft.FontWeight.BOLD,
                )
            )

        return ft.Container(
            bgcolor=bgcolor,
            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, color)),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            content=ft.Row(
                controls=[
                    ft.Icon(icon, size=22, color=color),
                    ft.Column(
                        controls=lines,
                        spacing=2,
                        expand=True,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _sentence_summary_banner(self) -> ft.Container:
        """显示本轮情景练习的答对句数和正确率。"""
        total = len(self.sentence_questions)
        correct = self.sentence_correct_count
        accuracy = correct / total if total else 0.0
        if accuracy >= 0.8:
            color, bgcolor = GREEN, GREEN_SOFT
        elif accuracy >= 0.5:
            color, bgcolor = AMBER, AMBER_SOFT
        else:
            color, bgcolor = RED, RED_SOFT

        return ft.Container(
            bgcolor=bgcolor,
            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, color)),
            border_radius=ft.BorderRadius.all(12),
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            content=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.INSIGHTS_OUTLINED,
                        size=22,
                        color=color,
                    ),
                    ft.Column(
                        controls=[
                            ft.Text(
                                "本轮完成",
                                size=16,
                                color=color,
                                weight=ft.FontWeight.BOLD,
                            ),
                            ft.Text(
                                f"答对 {correct} / {total} 句"
                                f" · 正确率 {accuracy:.0%}",
                                size=14,
                                color=color,
                            ),
                        ],
                        spacing=2,
                        expand=True,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _sentence_action_row(self) -> ft.Row:
        """按作答进度显示确定、下一句或本轮完成操作。"""
        if self.sentence_answered and self._sentence_session_finished():
            actions = ft.Row(
                controls=[
                    ft.TextButton(
                        content=ft.Text(
                            "返回情景库",
                            size=15,
                            color=PINK_DARK,
                            weight=ft.FontWeight.W_600,
                        ),
                        on_click=lambda _event: (
                            self._reset_sentence_session()
                        ),
                    ),
                    _primary_button(
                        "再来一轮",
                        ft.Icons.REPLAY_ROUNDED,
                        self._restart_sentence_session,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
            return ft.Row(
                controls=[_text("本轮已完成", 12, MUTED), actions],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )

        if self.sentence_answered:
            hint = _text("本题结果已记录", 12, MUTED)
            button = _primary_button(
                "下一句",
                ft.Icons.ARROW_FORWARD_ROUNDED,
                self._next_sentence,
            )
        else:
            hint = _text(
                "选择空白处的单词后点击确定",
                12,
                INK,
                weight=ft.FontWeight.BOLD,
            )
            button = _primary_button(
                "确定",
                ft.Icons.CHECK_ROUNDED,
                self._submit_sentence,
            )

        return ft.Row(
            controls=[hint, button],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _open_sentence_import_dialog(self) -> None:
        """打开粘贴 AI 情景句子的导入对话框。"""
        error_text = ft.Text("", size=14, color=RED, visible=False)

        def clear_error(_event: Any) -> None:
            if error_text.visible:
                error_text.visible = False
                self.page.update()

        field = ft.TextField(
            width=480,
            multiline=True,
            min_lines=8,
            max_lines=14,
            autofocus=True,
            text_size=15,
            color=INK,
            bgcolor=NEUTRAL_BG,
            filled=True,
            fill_color=NEUTRAL_BG,
            border_color=BORDER,
            focused_border_color=PINK,
            border_radius=ft.BorderRadius.all(10),
            content_padding=ft.Padding.all(12),
            hint_text="在这里粘贴 AI 生成的句子 JSON...",
            hint_style=ft.TextStyle(size=14, color=MUTED),
            on_change=clear_error,
        )

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.AUTO_STORIES_OUTLINED,
                        size=22,
                        color=PINK,
                    ),
                    ft.Text(
                        "添加情景句子",
                        size=20,
                        color=INK,
                        weight=ft.FontWeight.BOLD,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            content=ft.Column(
                controls=[
                    ft.Text(
                        "单词必须已在词库中；每句必须包含一个 "
                        f"{BLANK}；meaning 必须是该单词的中文义项之一。",
                        size=14,
                        color=MUTED,
                    ),
                    field,
                    ft.Text(
                        '示例：{"word": "abandon", '
                        '"sentence": "They had to ___ the plan.", '
                        '"meaning": "放弃", '
                        '"translation": "他们不得不放弃这个计划。"}',
                        size=12.5,
                        color=MUTED,
                        selectable=True,
                    ),
                    ft.Text(
                        "支持完整句子库、句子数组或单句对象，"
                        "也可以粘贴 Markdown JSON 代码块。",
                        size=12.5,
                        color=AMBER,
                    ),
                    error_text,
                ],
                spacing=8,
                tight=True,
                width=520,
            ),
            actions=[
                ft.TextButton(
                    content=ft.Text("取消", size=16, color=MUTED),
                    on_click=lambda _event: self.page.pop_dialog(),
                ),
                ft.FilledButton(
                    content=ft.Text(
                        "添加",
                        size=16,
                        color=ft.Colors.WHITE,
                        weight=ft.FontWeight.BOLD,
                    ),
                    style=ft.ButtonStyle(animation_duration=90,
                        bgcolor=PINK,
                        color=ft.Colors.WHITE,
                        padding=ft.Padding.symmetric(
                            horizontal=20,
                            vertical=12,
                        ),
                        shape=ft.RoundedRectangleBorder(radius=10),
                    ),
                    on_click=lambda _event: (
                        self._handle_sentence_import(field, error_text)
                    ),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    def _handle_sentence_import(
        self,
        field: ft.TextField,
        error_text: ft.Text,
    ) -> None:
        """校验并保存句子，随后刷新句子库和结果弹窗。"""
        try:
            result = parse_sentence_import_text(
                field.value or "",
                self.words,
                self.sentences,
            )
        except SentenceInputError as exc:
            error_text.value = str(exc)
            error_text.visible = True
            self.page.update()
            return

        if result.added:
            # 保存成功后重新读取，确保句子顺序和内容与磁盘一致
            try:
                save_sentences(
                    self.sentences + result.added,
                    self.base_dir / "sentences.json",
                )
            except SentenceDataError as exc:
                error_text.value = str(exc)
                error_text.visible = True
                self.page.update()
                return

            reloaded, new_warnings = load_sentences(
                self.words, self.base_dir / "sentences.json"
            )
            self.sentences = reloaded
            self.sentence_warnings = new_warnings

        self.page.pop_dialog()
        self.render()
        self._show_sentence_import_result(result)

    def _show_sentence_import_result(
        self,
        result: SentenceImportResult,
    ) -> None:
        """用弹窗展示句子导入的已添加、重复和错误信息。"""
        sections: list[ft.Control] = []

        if result.added:
            sections.append(
                self._import_section(
                    ft.Icons.CHECK_CIRCLE,
                    GREEN,
                    GREEN_SOFT,
                    f"已添加 {len(result.added)} 个句子",
                    "、".join(
                        sentence.word for sentence in result.added
                    ),
                )
            )
        if result.duplicates:
            sections.append(
                self._import_section(
                    ft.Icons.CONTENT_COPY,
                    AMBER,
                    AMBER_SOFT,
                    f"跳过 {len(result.duplicates)} 个重复句子",
                    "\n".join(result.duplicates),
                )
            )
        if result.errors:
            sections.append(
                self._import_section(
                    ft.Icons.ERROR_OUTLINE,
                    RED,
                    RED_SOFT,
                    f"跳过 {len(result.errors)} 条格式错误",
                    "\n".join(result.errors),
                )
            )
        if result.warnings:
            sections.append(
                self._import_section(
                    ft.Icons.INFO_OUTLINE,
                    AMBER,
                    AMBER_SOFT,
                    f"有 {len(result.warnings)} 条提示",
                    "\n".join(result.warnings),
                )
            )
        if not sections:
            sections.append(_text("没有可添加的句子。", 13, MUTED))

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=CARD,
            shape=ft.RoundedRectangleBorder(radius=16),
            title=ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.AUTO_STORIES_OUTLINED,
                        size=22,
                        color=PINK,
                    ),
                    ft.Text(
                        "句子添加结果",
                        size=20,
                        color=INK,
                        weight=ft.FontWeight.BOLD,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            content=ft.Container(
                width=520,
                content=ft.Column(
                    controls=sections,
                    spacing=10,
                    tight=True,
                ),
            ),
            actions=[
                _primary_button(
                    "关闭",
                    ft.Icons.CHECK_ROUNDED,
                    lambda _event: self.page.pop_dialog(),
                )
            ],
            actions_alignment=ft.MainAxisAlignment.END,
            scrollable=True,
        )
        self.page.show_dialog(dialog)


# ---------------------------------------------------------------------------
# 启动
# ---------------------------------------------------------------------------


def configure_page(page: ft.Page) -> None:
    """设置窗口标题、主题、尺寸和页面边距。"""
    page.title = APP_TITLE
    icon_ico = ASSETS_DIR / "icon.ico"
    if icon_ico.is_file():
        page.window.icon = str(icon_ico)
    page.theme_mode = ft.ThemeMode.LIGHT
    page.theme = ft.Theme(
        color_scheme_seed=ft.Colors.BLUE_500,
        text_theme=ft.TextTheme(
            body_large=ft.TextStyle(size=17),
            body_medium=ft.TextStyle(size=15),
            body_small=ft.TextStyle(size=13),
            label_large=ft.TextStyle(size=15),
            label_medium=ft.TextStyle(size=13),
            label_small=ft.TextStyle(size=12),
            title_medium=ft.TextStyle(size=18),
            title_small=ft.TextStyle(size=16),
        ),
    )
    page.bgcolor = BG
    page.padding = ft.Padding.symmetric(horizontal=24, vertical=24)
    page.horizontal_alignment = ft.CrossAxisAlignment.CENTER
    page.vertical_alignment = ft.MainAxisAlignment.START
    page.window.width = 1060
    page.window.height = 820
    page.window.min_width = 900
    page.window.min_height = 660


def fatal_error_view(message: str) -> ft.Column:
    """词库无法读取时显示的错误页面。"""
    return ft.Column(
        width=720,
        controls=[
            _card(
                ft.Column(
                    controls=[
                        ft.Icon(ft.Icons.ERROR_OUTLINE, size=44, color=RED),
                        _text("词库读取失败", 21, INK, weight=ft.FontWeight.BOLD),
                        ft.Text(
                            message,
                            size=16,
                            color=RED,
                            selectable=True,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        ft.Container(height=4),
                        _text(
                            "请检查 wordbooks.json 和各词库文件（如 words.json），"
                            "可参考《词库格式说明.md》，然后重新启动程序。",
                            13,
                            MUTED,
                            text_align=ft.TextAlign.CENTER,
                        ),
                    ],
                    spacing=12,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=36,
            )
        ],
        spacing=0,
    )


def main(page: ft.Page) -> None:
    """加载数据文件并启动应用。"""
    configure_page(page)

    base = data_dir()
    try:
        store, warnings = load_wordbook_store(base)
    except (WordDataError, WordbookDataError) as exc:
        page.add(fatal_error_view(str(exc)))
        return

    stats = StatsStore(base / "wrong_book.json")
    settings = SettingsStore(base / "settings.json")
    sentences, sentence_warnings = load_sentences(
        store.all_words(), base / "sentences.json"
    )
    EnglishStudyApp(
        page,
        store,
        stats,
        warnings,
        sentences,
        sentence_warnings,
        settings=settings,
        base_dir=base,
    ).mount()


if __name__ == "__main__":
    ft.run(main, assets_dir=str(ASSETS_DIR))
