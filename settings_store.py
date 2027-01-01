"""练习设置的读取与保存。

保存上次使用的练习范围、练习模式、题型、题数，以及情景练习的范围和句数。
设置文件损坏或字段不合法时会忽略该字段并回退到默认值，不阻止程序启动。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SETTINGS_PATH = BASE_DIR / "settings.json"
SETTINGS_VERSION = 1

VALID_PRACTICE_MODES = {
    "all",
    "wrong",
    "new",
    "unfamiliar",
    "fuzzy",
    "mastered",
    "due",
}
VALID_QUESTION_TYPES = {
    "meaning",
    "word",
    "spelling",
    "listening",
    "listening_spelling",
    "sense",
    "form",
    "derived_meaning",
    "phrase",
    "phrase_cloze",
    "mixed",
}
VALID_DIFFICULTIES = {"intro", "standard", "challenge", "mastery"}


class SettingsStore:
    """管理 settings.json 中的练习设置。"""

    def __init__(self, path: Path = SETTINGS_PATH):
        self.path = Path(path)
        self.warning = ""
        self.practice_scope = "all"
        self.practice_mode = "all"
        self.question_type = "meaning"
        self.practice_count = 10
        self.difficulty = "standard"
        self.timed = False
        self.auto_next = False
        self.show_extensions = True
        self.include_extra_extensions = False
        self.sentence_scope = "all"
        self.sentence_count = 10
        self._load()

    def _backup_broken_file(self) -> None:
        try:
            shutil.copy2(
                self.path,
                self.path.with_name(f"{self.path.stem}.corrupt.json"),
            )
        except OSError:
            pass

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            self._backup_broken_file()
            self.warning = f"练习设置读取失败，已使用默认设置：{exc}"
            return
        if not isinstance(raw, dict):
            self._backup_broken_file()
            self.warning = "练习设置格式不正确，已使用默认设置。"
            return

        practice = raw.get("practice")
        if isinstance(practice, dict):
            scope = practice.get("scope")
            if isinstance(scope, str) and scope.strip():
                self.practice_scope = scope.strip()
            mode = practice.get("mode")
            if mode in VALID_PRACTICE_MODES:
                self.practice_mode = mode
            question_type = practice.get("question_type")
            if question_type in VALID_QUESTION_TYPES:
                self.question_type = question_type
            count = practice.get("count")
            if isinstance(count, int) and 1 <= count <= 100:
                self.practice_count = count
            difficulty = practice.get("difficulty")
            if difficulty in VALID_DIFFICULTIES:
                self.difficulty = difficulty
            timed = practice.get("timed")
            if isinstance(timed, bool):
                self.timed = timed
            auto_next = practice.get("auto_next")
            if isinstance(auto_next, bool):
                self.auto_next = auto_next
            show_ext = practice.get("show_extensions")
            if isinstance(show_ext, bool):
                self.show_extensions = show_ext
            inc_extra = practice.get("include_extra_extensions")
            if isinstance(inc_extra, bool):
                self.include_extra_extensions = inc_extra

        sentence = raw.get("sentence")
        if isinstance(sentence, dict):
            scope = sentence.get("scope")
            if isinstance(scope, str) and scope.strip():
                self.sentence_scope = scope.strip()
            count = sentence.get("count")
            if isinstance(count, int) and 1 <= count <= 1000:
                self.sentence_count = count

    def save(self) -> None:
        """原子写入设置文件；失败时只记录警告，不影响练习。"""
        payload = {
            "version": SETTINGS_VERSION,
            "practice": {
                "scope": self.practice_scope,
                "mode": self.practice_mode,
                "question_type": self.question_type,
                "count": self.practice_count,
                "difficulty": self.difficulty,
                "timed": self.timed,
                "auto_next": self.auto_next,
                "show_extensions": self.show_extensions,
                "include_extra_extensions": self.include_extra_extensions,
            },
            "sentence": {
                "scope": self.sentence_scope,
                "count": self.sentence_count,
            },
        }
        temp_path = self.path.with_suffix(".json.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            temp_path.replace(self.path)
            self.warning = ""
        except OSError as exc:
            self.warning = f"练习设置保存失败：{exc}"
