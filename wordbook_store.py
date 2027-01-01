"""多词库与分组的读取、校验、保存和增删改。

词库索引保存在 wordbooks.json，记录每个词库的名称、词库文件和分组关系。
默认词库沿用 words.json，新建词库保存在 wordbooks/<id>.json。
分组只在索引中记录词库 id 列表，因此一个词库可以被多个分组同时引用。
"""

from __future__ import annotations

import json
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from models import Word, WordBook, WordGroup
from word_store import WordDataError, load_words, save_words

BASE_DIR = Path(__file__).resolve().parent
INDEX_PATH = BASE_DIR / "wordbooks.json"
INDEX_VERSION = 1
DEFAULT_BOOK_ID = "default"
DEFAULT_BOOK_NAME = "默认词库"
DEFAULT_BOOK_FILE = "words.json"
BOOKS_DIR = "wordbooks"
BACKUP_DIR = "backups"
EXPORT_DIR = "exports"
MAX_BACKUPS = 10
MAX_NAME_LENGTH = 30


class WordbookDataError(Exception):
    """词库索引或词库文件无法保存时抛出的错误。"""


class WordbookInputError(Exception):
    """用户输入的词库或分组操作不合法时抛出的错误。"""


def _backup_file(path: Path) -> None:
    """备份损坏的数据文件，避免后续保存覆盖原始内容。"""
    try:
        shutil.copy2(path, path.with_name(f"{path.stem}.corrupt.json"))
    except OSError:
        pass


class WordbookStore:
    """管理多个词库、词库分组及其磁盘文件。"""

    def __init__(
        self,
        base_dir: Path,
        index_path: Path,
        books: list[WordBook],
        groups: list[WordGroup],
    ):
        self.base_dir = base_dir
        self.index_path = index_path
        self.books = books
        self.groups = groups

    # -- 查询 --------------------------------------------------------------

    def get_book(self, book_id: str) -> WordBook | None:
        return next((book for book in self.books if book.id == book_id), None)

    def get_group(self, group_id: str) -> WordGroup | None:
        return next(
            (group for group in self.groups if group.id == group_id), None
        )

    def all_words(self) -> list[Word]:
        """返回全部词库的单词（跨词库按小写单词去重，保留第一次出现）。"""
        words: list[Word] = []
        seen: set[str] = set()
        for book in self.books:
            for word in book.words:
                key = word.word.casefold()
                if key in seen:
                    continue
                seen.add(key)
                words.append(word)
        return words

    def books_in_group(self, group_id: str) -> list[WordBook]:
        group = self.get_group(group_id)
        if group is None:
            return []
        return [book for book in self.books if book.id in group.book_ids]

    def words_in_books(self, book_ids: Iterable[str]) -> list[Word]:
        wanted = set(book_ids)
        words: list[Word] = []
        seen: set[str] = set()
        for book in self.books:
            if book.id not in wanted:
                continue
            for word in book.words:
                key = word.word.casefold()
                if key in seen:
                    continue
                seen.add(key)
                words.append(word)
        return words

    def groups_for_book(self, book_id: str) -> list[WordGroup]:
        return [
            group for group in self.groups if book_id in group.book_ids
        ]

    def book_of_word(self, word_text: str) -> WordBook | None:
        key = word_text.casefold()
        for book in self.books:
            if any(word.word.casefold() == key for word in book.words):
                return book
        return None

    # -- 工具 --------------------------------------------------------------

    def _require_book(self, book_id: str) -> WordBook:
        book = self.get_book(book_id)
        if book is None:
            raise WordbookInputError("找不到指定的词库，可能已被删除。")
        return book

    def _require_group(self, group_id: str) -> WordGroup:
        group = self.get_group(group_id)
        if group is None:
            raise WordbookInputError("找不到指定的分组，可能已被删除。")
        return group

    def _validate_name(
        self,
        name: str,
        *,
        kind: str,
        exclude_id: str | None = None,
        parent_id: str | None = None,
    ) -> str:
        cleaned = " ".join((name or "").split())
        if not cleaned:
            raise WordbookInputError(f"{kind}名称不能为空。")
        if len(cleaned) > MAX_NAME_LENGTH:
            raise WordbookInputError(
                f"{kind}名称不能超过 {MAX_NAME_LENGTH} 个字符。"
            )
        if kind == "词库":
            items = self.books
        else:
            # 分组名只在同一父分组下唯一：不同分组可以各自拥有
            # 「基础」「拓展」等同名子分组。
            items = [
                group
                for group in self.groups
                if group.parent_id == parent_id
            ]
        for item in items:
            if item.id == exclude_id:
                continue
            if item.name.casefold() == cleaned.casefold():
                if kind == "词库":
                    raise WordbookInputError(
                        f"已存在同名{kind}「{item.name}」。"
                    )
                raise WordbookInputError(
                    f"同一层级下已存在同名分组「{item.name}」。"
                )
        return cleaned

    def _new_id(self, prefix: str) -> str:
        existing = {book.id for book in self.books} | {
            group.id for group in self.groups
        }
        while True:
            candidate = f"{prefix}_{uuid.uuid4().hex[:8]}"
            if candidate not in existing:
                return candidate

    def _clean_book_ids(self, book_ids: Iterable[str]) -> list[str]:
        wanted = set(book_ids)
        return [book.id for book in self.books if book.id in wanted]

    def _create_backup(self) -> None:
        """写入前把索引和全部词库文件快照到 backups/，仅保留最近若干份。

        备份失败不应阻止保存，因此这里采用尽力而为的策略。
        """
        backup_root = self.base_dir / BACKUP_DIR
        candidates = [
            self.index_path,
            self.base_dir / DEFAULT_BOOK_FILE,
            self.base_dir / "sentences.json",
            self.base_dir / "wrong_book.json",
            *(self.base_dir / book.file for book in self.books),
        ]
        existing: list[Path] = []
        seen: set[Path] = set()
        base_resolved = self.base_dir.resolve()
        for path in candidates:
            try:
                if not path.is_file():
                    continue
                resolved = path.resolve()
                resolved.relative_to(base_resolved)
            except (OSError, ValueError):
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            existing.append(path)
        if not existing:
            return

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        target = backup_root / stamp
        suffix = 1
        while target.exists():
            suffix += 1
            target = backup_root / f"{stamp}-{suffix}"
        try:
            for path in existing:
                rel_path = path.resolve().relative_to(base_resolved)
                dest = target / rel_path
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
        except (OSError, ValueError):
            return

        # 只保留最近 MAX_BACKUPS 份备份
        try:
            backups = sorted(
                (item for item in backup_root.iterdir() if item.is_dir()),
                key=lambda item: item.name,
                reverse=True,
            )
            for old in backups[MAX_BACKUPS:]:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass

    def _save_index(self) -> None:
        payload = {
            "version": INDEX_VERSION,
            "books": [
                {
                    "id": book.id,
                    "name": book.name,
                    "file": book.file,
                }
                for book in self.books
            ],
            "groups": [
                {
                    "id": group.id,
                    "name": group.name,
                    "book_ids": list(group.book_ids),
                    **({"parent_id": group.parent_id} if group.parent_id else {}),
                }
                for group in self.groups
            ],
        }
        temp_path = self.index_path.with_suffix(".json.tmp")
        try:
            self.index_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            temp_path.replace(self.index_path)
        except OSError as exc:
            raise WordbookDataError(f"保存词库索引失败：{exc}") from exc

    # -- 词库操作 ----------------------------------------------------------

    def _check_new_words(self, new_words: list[Word]) -> None:
        """确认要添加的单词不与任何词库中的已有单词重复。"""
        existing = {word.word.casefold() for word in self.all_words()}
        for word in new_words:
            key = word.word.casefold()
            if key in existing:
                raise WordbookInputError(
                    f'单词 "{word.word}" 已存在于词库中，无法重复添加。'
                )
            existing.add(key)

    def create_book(self, name: str) -> WordBook:
        """新建一个空词库并写入索引。"""
        cleaned = self._validate_name(name, kind="词库")
        book_id = self._new_id("book")
        book = WordBook(
            id=book_id,
            name=cleaned,
            file=f"{BOOKS_DIR}/{book_id}.json",
            words=[],
        )
        self._create_backup()
        save_words(book.words, self.base_dir / book.file)
        self.books.append(book)
        try:
            self._save_index()
        except Exception:
            self.books.pop()
            try:
                (self.base_dir / book.file).unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return book

    def create_book_with_words(
        self,
        name: str,
        words: list[Word],
    ) -> WordBook:
        """直接创建一个包含给定单词的新词库。"""
        cleaned = self._validate_name(name, kind="词库")
        if not words:
            raise WordbookInputError("没有可创建词库的有效单词。")
        self._check_new_words(words)
        book_id = self._new_id("book")
        book = WordBook(
            id=book_id,
            name=cleaned,
            file=f"{BOOKS_DIR}/{book_id}.json",
            words=list(words),
        )
        self._create_backup()
        save_words(book.words, self.base_dir / book.file)
        self.books.append(book)
        try:
            self._save_index()
        except Exception:
            self.books.pop()
            try:
                (self.base_dir / book.file).unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return book

    def export_book(
        self,
        book_id: str,
        export_dir: Path | None = None,
    ) -> Path:
        """把指定词库导出为带时间戳的独立 JSON 文件，返回导出路径。"""
        book = self._require_book(book_id)
        target_dir = (
            Path(export_dir)
            if export_dir is not None
            else self.base_dir / EXPORT_DIR
        )
        safe_name = "".join(
            "_" if ch in '/\\:*?"<>|' else ch for ch in book.name
        ).strip() or book.id
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = target_dir / f"{safe_name}-{stamp}.json"
        save_words(book.words, path)
        return path

    def rename_book(self, book_id: str, name: str) -> WordBook:
        """重命名词库，名称不区分大小写且不能与其它词库重复。"""
        book = self._require_book(book_id)
        cleaned = self._validate_name(
            name, kind="词库", exclude_id=book_id
        )
        self._create_backup()
        old_name = book.name
        book.name = cleaned
        try:
            self._save_index()
        except Exception:
            book.name = old_name
            raise
        return book

    def delete_book(self, book_id: str) -> WordBook:
        """删除词库及其文件，同时从所有分组中移除该词库。"""
        book = self._require_book(book_id)
        if len(self.books) <= 1:
            raise WordbookInputError("至少需要保留一个词库，无法删除最后一个词库。")
        self._create_backup()
        self.books.remove(book)
        old_group_books = {
            group.id: list(group.book_ids) for group in self.groups
        }
        for group in self.groups:
            group.book_ids = [
                bid for bid in group.book_ids if bid != book_id
            ]
        try:
            self._save_index()
        except Exception:
            self.books.append(book)
            for group in self.groups:
                group.book_ids = old_group_books[group.id]
            raise
        try:
            (self.base_dir / book.file).unlink(missing_ok=True)
        except OSError:
            pass
        return book

    def update_word(
        self,
        book_id: str,
        old_word: str,
        new_word: Word,
    ) -> Word:
        """编辑指定词库中的一个单词，保存词库文件并返回新单词。"""
        book = self._require_book(book_id)
        if not new_word.word.strip():
            raise WordbookInputError("单词不能为空。")
        if not new_word.pos.strip():
            raise WordbookInputError("词性不能为空。")
        if not new_word.meanings:
            raise WordbookInputError("请至少保留一个中文意思。")

        old_key = old_word.casefold()
        index = next(
            (
                i
                for i, word in enumerate(book.words)
                if word.word.casefold() == old_key
            ),
            None,
        )
        if index is None:
            raise WordbookInputError(f'找不到单词 "{old_word}"，可能已被删除。')

        new_key = new_word.word.casefold()
        if new_key != old_key:
            for other_book in self.books:
                if any(
                    word.word.casefold() == new_key
                    for word in other_book.words
                ):
                    raise WordbookInputError(
                        f'单词 "{new_word.word}" 已存在于词库'
                        f'「{other_book.name}」中。'
                    )

        self._create_backup()
        updated = list(book.words)
        updated[index] = new_word
        save_words(updated, self.base_dir / book.file)
        book.words = updated
        return new_word

    def delete_word(self, book_id: str, word_text: str) -> Word:
        """从指定词库中删除一个单词，保存词库文件并返回被删除的单词。"""
        book = self._require_book(book_id)
        key = word_text.casefold()
        index = next(
            (
                i
                for i, word in enumerate(book.words)
                if word.word.casefold() == key
            ),
            None,
        )
        if index is None:
            raise WordbookInputError(f'找不到单词 "{word_text}"，可能已被删除。')
        removed = book.words[index]
        self._create_backup()
        updated = [
            word for i, word in enumerate(book.words) if i != index
        ]
        save_words(updated, self.base_dir / book.file)
        book.words = updated
        return removed

    def delete_words(self, word_keys: Iterable[str]) -> list[Word]:
        """从各自所属词库中批量删除单词，只备份一次并尽量保持原子性。"""
        keys = {key.casefold() for key in word_keys}
        if not keys:
            raise WordbookInputError("请先选择要删除的单词。")

        removed_by_book: dict[str, list[Word]] = {}
        removed: list[Word] = []
        for book in self.books:
            selected = [
                word for word in book.words if word.word.casefold() in keys
            ]
            if selected:
                removed_by_book[book.id] = selected
                removed.extend(selected)
        if not removed:
            raise WordbookInputError("找不到要删除的单词，可能已被删除。")

        original_states = {
            book.id: list(book.words)
            for book in self.books
            if book.id in removed_by_book
        }
        new_states: dict[str, list[Word]] = {}
        for book_id, selected in removed_by_book.items():
            selected_keys = {word.word.casefold() for word in selected}
            new_states[book_id] = [
                word
                for word in original_states[book_id]
                if word.word.casefold() not in selected_keys
            ]

        self._create_backup()
        written: list[str] = []
        try:
            for book in self.books:
                if book.id not in new_states:
                    continue
                save_words(new_states[book.id], self.base_dir / book.file)
                written.append(book.id)
        except WordDataError as exc:
            rollback_failed = False
            for book_id in reversed(written):
                book = self._require_book(book_id)
                try:
                    save_words(
                        original_states[book_id],
                        self.base_dir / book.file,
                    )
                except WordDataError:
                    rollback_failed = True
            if rollback_failed:
                raise WordbookDataError(
                    f"{exc}；且部分词库回滚失败，请从 backups 目录恢复。"
                ) from exc
            raise

        for book_id, words in new_states.items():
            book = self._require_book(book_id)
            book.words = words
        return removed

    def move_words_to_book(
        self,
        word_keys: Iterable[str],
        target_book_id: str,
    ) -> list[Word]:
        """把所选单词移动到目标词库；已在目标词库中的单词会自动跳过。"""
        target = self._require_book(target_book_id)
        keys = {key.casefold() for key in word_keys}
        if not keys:
            raise WordbookInputError("请先选择要移动的单词。")

        target_keys = {word.word.casefold() for word in target.words}
        moving_keys = keys - target_keys
        if not moving_keys:
            found_any = any(
                word.word.casefold() in keys
                for book in self.books
                for word in book.words
            )
            raise WordbookInputError(
                "所选单词已经在目标词库中。"
                if found_any
                else "找不到要移动的单词，可能已被删除。"
            )

        moves: dict[str, list[Word]] = {}
        moved: list[Word] = []
        for book in self.books:
            if book.id == target.id:
                continue
            selected = [
                word
                for word in book.words
                if word.word.casefold() in moving_keys
            ]
            if selected:
                moves[book.id] = selected
                moved.extend(selected)
        if not moved:
            raise WordbookInputError("找不到要移动的单词，可能已被删除。")

        changed_ids = set(moves) | {target.id}
        original_states = {
            book.id: list(book.words)
            for book in self.books
            if book.id in changed_ids
        }
        new_states = {
            book_id: list(words)
            for book_id, words in original_states.items()
        }
        for book_id, selected in moves.items():
            selected_keys = {word.word.casefold() for word in selected}
            new_states[book_id] = [
                word
                for word in new_states[book_id]
                if word.word.casefold() not in selected_keys
            ]
        new_states[target.id] = new_states[target.id] + moved

        # 先写目标词库，再写各个来源词库；失败时尽量回滚已写入的文件
        save_order = [target.id] + [
            book.id for book in self.books if book.id in moves
        ]
        self._create_backup()
        written: list[str] = []
        try:
            for book_id in save_order:
                book = self._require_book(book_id)
                save_words(new_states[book_id], self.base_dir / book.file)
                written.append(book_id)
        except WordDataError as exc:
            rollback_failed = False
            for book_id in reversed(written):
                book = self._require_book(book_id)
                try:
                    save_words(
                        original_states[book_id],
                        self.base_dir / book.file,
                    )
                except WordDataError:
                    rollback_failed = True
            if rollback_failed:
                raise WordbookDataError(
                    f"{exc}；且部分词库回滚失败，请从 backups 目录恢复。"
                ) from exc
            raise

        for book_id in save_order:
            book = self._require_book(book_id)
            book.words = new_states[book_id]
        return moved

    def add_words_to_book(
        self,
        book_id: str,
        new_words: list[Word],
    ) -> WordBook:
        """把新单词追加到指定词库并保存；跨词库不允许重复单词。"""
        book = self._require_book(book_id)
        if not new_words:
            return book
        self._check_new_words(new_words)
        updated = book.words + list(new_words)
        self._create_backup()
        save_words(updated, self.base_dir / book.file)
        book.words = updated
        return book

    # -- 分组操作 ----------------------------------------------------------

    def create_group(
        self,
        name: str,
        book_ids: Iterable[str] = (),
        parent_id: str | None = None,
    ) -> WordGroup:
        """新建分组并指定包含的词库；parent_id 指定父分组（嵌套）。"""
        if parent_id is not None:
            self._require_group(parent_id)
        cleaned = self._validate_name(
            name, kind="分组", parent_id=parent_id
        )
        self._create_backup()
        group = WordGroup(
            id=self._new_id("group"),
            name=cleaned,
            book_ids=self._clean_book_ids(book_ids),
            parent_id=parent_id,
        )
        self.groups.append(group)
        try:
            self._save_index()
        except Exception:
            self.groups.pop()
            raise
        return group

    def root_groups(self) -> list[WordGroup]:
        """顶层分组（无父分组）。"""
        return [group for group in self.groups if group.parent_id is None]

    def child_groups(self, group_id: str | None) -> list[WordGroup]:
        """指定分组的直接子分组；group_id 为 None 时返回顶层分组。"""
        return [
            group for group in self.groups if group.parent_id == group_id
        ]

    def group_path(self, group_id: str) -> list[WordGroup]:
        """从顶层到该分组的祖先链（含自身），用于面包屑。"""
        path: list[WordGroup] = []
        cursor = self.get_group(group_id)
        seen: set[str] = set()
        while cursor is not None and cursor.id not in seen:
            seen.add(cursor.id)
            path.append(cursor)
            cursor = (
                self.get_group(cursor.parent_id)
                if cursor.parent_id
                else None
            )
        path.reverse()
        return path

    def descendant_group_ids(self, group_id: str) -> set[str]:
        """该分组的所有后代分组 id（不含自身），用于防环与统计。"""
        result: set[str] = set()
        stack = [group_id]
        while stack:
            current = stack.pop()
            for child in self.child_groups(current):
                if child.id not in result:
                    result.add(child.id)
                    stack.append(child.id)
        return result

    def move_group(
        self,
        group_id: str,
        parent_id: str | None,
    ) -> WordGroup:
        """移动分组到新的父分组（None 为顶层）；禁止移入自身或后代。"""
        group = self._require_group(group_id)
        if parent_id is not None:
            self._require_group(parent_id)
            if parent_id == group_id or parent_id in self.descendant_group_ids(
                group_id
            ):
                raise WordbookInputError(
                    "不能把分组移动到它自己或它的子分组里。"
                )
        if group.parent_id == parent_id:
            return group
        self._validate_name(
            group.name, kind="分组", exclude_id=group.id, parent_id=parent_id
        )
        self._create_backup()
        old_parent = group.parent_id
        group.parent_id = parent_id
        try:
            self._save_index()
        except Exception:
            group.parent_id = old_parent
            raise
        return group

    def update_group(
        self,
        group_id: str,
        name: str,
        book_ids: Iterable[str],
    ) -> WordGroup:
        """修改分组名称和包含的词库。"""
        group = self._require_group(group_id)
        cleaned = self._validate_name(
            name,
            kind="分组",
            exclude_id=group_id,
            parent_id=group.parent_id,
        )
        self._create_backup()
        old_name = group.name
        old_books = list(group.book_ids)
        group.name = cleaned
        group.book_ids = self._clean_book_ids(book_ids)
        try:
            self._save_index()
        except Exception:
            group.name = old_name
            group.book_ids = old_books
            raise
        return group

    def delete_group(self, group_id: str) -> WordGroup:
        """删除分组；不删除词库，子分组提升到被删分组的父级。"""
        group = self._require_group(group_id)
        self._create_backup()
        children = self.child_groups(group_id)
        old_parents = {child.id: child.parent_id for child in children}
        for child in children:
            child.parent_id = group.parent_id
        self.groups.remove(group)
        try:
            self._save_index()
        except Exception:
            self.groups.append(group)
            for child in children:
                child.parent_id = old_parents[child.id]
            raise
        return group


def _load_indexed_books(
    base_dir: Path,
    raw_books: list[Any],
    warnings: list[str],
) -> list[WordBook]:
    """读取索引中的词库列表，跳过不合法的条目并记录警告。"""
    books: list[WordBook] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    seen_files: set[str] = set()
    seen_words: set[str] = set()
    base_resolved = base_dir.resolve()

    for index, item in enumerate(raw_books, start=1):
        label = f"第 {index} 个词库"
        if not isinstance(item, dict):
            warnings.append(f"{label}不是对象，已跳过。")
            continue
        book_id = item.get("id")
        name = item.get("name")
        raw_file = item.get("file")
        if not isinstance(book_id, str) or not book_id.strip():
            warnings.append(f"{label}缺少有效的 id，已跳过。")
            continue
        book_id = book_id.strip()
        if book_id in seen_ids:
            warnings.append(f'{label}的 id "{book_id}" 重复，已跳过。')
            continue
        if not isinstance(name, str) or not name.strip():
            warnings.append(f"{label}缺少有效的名称，已跳过。")
            continue
        name = name.strip()
        if name.casefold() in seen_names:
            warnings.append(f'词库名称「{name}」重复，已跳过{label}。')
            continue
        if not isinstance(raw_file, str) or not raw_file.strip():
            warnings.append(f'{label}「{name}」缺少有效的文件路径，已跳过。')
            continue
        file_path = Path(raw_file.strip())
        if file_path.is_absolute() or ".." in file_path.parts:
            warnings.append(
                f'{label}「{name}」的文件路径不在项目目录内，已跳过。'
            )
            continue
        resolved = (base_dir / file_path).resolve()
        try:
            resolved.relative_to(base_resolved)
        except ValueError:
            warnings.append(
                f'{label}「{name}」的文件路径不在项目目录内，已跳过。'
            )
            continue
        file_key = file_path.as_posix()
        if file_key in seen_files:
            warnings.append(
                f'{label}「{name}」与其它词库共用文件 "{file_key}"，已跳过。'
            )
            continue

        full_path = base_dir / file_path
        try:
            words, book_warnings = load_words(full_path, allow_empty=True)
        except WordDataError as exc:
            if full_path.exists():
                _backup_file(full_path)
            warnings.append(
                f'词库「{name}」读取失败，已按空词库处理：{exc}'
            )
            words, book_warnings = [], []
        else:
            warnings.extend(f"词库「{name}」：{msg}" for msg in book_warnings)

        # 正常情况下跨词库不会重复；手动编辑出重复时只保留最先出现的记录
        filtered: list[Word] = []
        for word in words:
            key = word.word.casefold()
            if key in seen_words:
                warnings.append(
                    f'单词 "{word.word}" 在多个词库中重复，'
                    f'已忽略词库「{name}」中的重复项。'
                )
                continue
            seen_words.add(key)
            filtered.append(word)

        seen_ids.add(book_id)
        seen_names.add(name.casefold())
        seen_files.add(file_key)
        books.append(
            WordBook(
                id=book_id,
                name=name,
                file=file_key,
                words=filtered,
            )
        )

    return books


def _load_indexed_groups(
    raw_groups: list[Any],
    book_ids: set[str],
    warnings: list[str],
) -> list[WordGroup]:
    """读取索引中的分组列表，清理失效或不存在的词库引用。"""
    groups: list[WordGroup] = []
    seen_ids: set[str] = set()

    for index, item in enumerate(raw_groups, start=1):
        label = f"第 {index} 个分组"
        if not isinstance(item, dict):
            warnings.append(f"{label}不是对象，已跳过。")
            continue
        group_id = item.get("id")
        name = item.get("name")
        if not isinstance(group_id, str) or not group_id.strip():
            warnings.append(f"{label}缺少有效的 id，已跳过。")
            continue
        group_id = group_id.strip()
        if group_id in seen_ids:
            warnings.append(f'{label}的 id "{group_id}" 重复，已跳过。')
            continue
        if not isinstance(name, str) or not name.strip():
            warnings.append(f"{label}缺少有效的名称，已跳过。")
            continue
        name = name.strip()

        raw_ids = item.get("book_ids", [])
        if not isinstance(raw_ids, list):
            warnings.append(
                f'分组「{name}」的 "book_ids" 必须是数组，已按空分组处理。'
            )
            raw_ids = []
        member_ids: list[str] = []
        for raw_id in raw_ids:
            if not isinstance(raw_id, str) or not raw_id.strip():
                continue
            if raw_id not in book_ids:
                warnings.append(
                    f'分组「{name}」引用了不存在的词库 "{raw_id}"，已忽略。'
                )
                continue
            if raw_id not in member_ids:
                member_ids.append(raw_id)

        seen_ids.add(group_id)
        raw_parent = item.get("parent_id")
        parent_id = (
            raw_parent.strip()
            if isinstance(raw_parent, str) and raw_parent.strip()
            else None
        )
        groups.append(
            WordGroup(
                id=group_id,
                name=name,
                book_ids=member_ids,
                parent_id=parent_id,
            )
        )

    # 校验父分组引用：不存在 / 自引用 / 成环时回退为顶层分组
    by_id = {group.id: group for group in groups}
    for group in groups:
        if group.parent_id is None:
            continue
        if group.parent_id not in by_id or group.parent_id == group.id:
            warnings.append(
                f'分组「{group.name}」的父分组无效，已调整为顶层分组。'
            )
            group.parent_id = None
            continue
        cursor = group.parent_id
        seen_chain: set[str] = {group.id}
        while cursor is not None:
            if cursor in seen_chain:
                warnings.append(
                    f'分组「{group.name}」的父级链成环，已调整为顶层分组。'
                )
                group.parent_id = None
                break
            seen_chain.add(cursor)
            cursor = by_id[cursor].parent_id if cursor in by_id else None

    # 分组名只在同一父分组下唯一（不同分组可各自拥有「基础」「拓展」）
    deduped: list[WordGroup] = []
    seen_siblings: set[tuple[str | None, str]] = set()
    for group in groups:
        sibling_key = (group.parent_id, group.name.casefold())
        if sibling_key in seen_siblings:
            warnings.append(
                f'同一层级下分组名称「{group.name}」重复，已跳过其中一个分组。'
            )
            continue
        seen_siblings.add(sibling_key)
        deduped.append(group)
    return deduped


def load_wordbook_store(
    base_dir: Path = BASE_DIR,
    index_path: Path | None = None,
) -> tuple[WordbookStore, list[str]]:
    """加载多词库索引；没有索引时把 words.json 作为默认词库。"""
    base_dir = Path(base_dir)
    index_path = (
        Path(index_path) if index_path is not None else base_dir / "wordbooks.json"
    )
    warnings: list[str] = []

    if not index_path.exists():
        words, word_warnings = load_words(base_dir / DEFAULT_BOOK_FILE)
        warnings.extend(word_warnings)
        default_book = WordBook(
            id=DEFAULT_BOOK_ID,
            name=DEFAULT_BOOK_NAME,
            file=DEFAULT_BOOK_FILE,
            words=words,
        )
        return (
            WordbookStore(base_dir, index_path, [default_book], []),
            warnings,
        )

    try:
        raw = json.loads(index_path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError as exc:
        _backup_file(index_path)
        raise WordbookDataError(
            "词库索引文件不是 UTF-8 编码，请用 UTF-8 编码重新保存 wordbooks.json。"
        ) from exc
    except json.JSONDecodeError as exc:
        _backup_file(index_path)
        raise WordbookDataError(
            f"词库索引 JSON 格式错误：第 {exc.lineno} 行第 {exc.colno} 列，{exc.msg}"
        ) from exc
    except OSError as exc:
        raise WordbookDataError(f"无法读取词库索引文件：{exc}") from exc

    if not isinstance(raw, dict):
        _backup_file(index_path)
        raise WordbookDataError(
            "词库索引顶层必须是 JSON 对象（{ ... }）。"
        )

    version = raw.get("version", INDEX_VERSION)
    if version != INDEX_VERSION:
        raise WordbookDataError(
            f"不支持的词库索引版本：{version!r}，"
            f"当前程序只支持 version = {INDEX_VERSION}。"
        )

    raw_books = raw.get("books")
    if not isinstance(raw_books, list):
        _backup_file(index_path)
        raise WordbookDataError('词库索引缺少 "books" 数组，或 "books" 不是数组。')
    raw_groups = raw.get("groups", [])
    if not isinstance(raw_groups, list):
        warnings.append('词库索引的 "groups" 不是数组，已按空分组处理。')
        raw_groups = []

    books = _load_indexed_books(base_dir, raw_books, warnings)
    if not books:
        raise WordbookDataError(
            "词库索引中没有任何可用的词库。请检查 wordbooks.json "
            "或删除它后重新使用 words.json 作为默认词库。"
        )
    book_ids = {book.id for book in books}
    groups = _load_indexed_groups(raw_groups, book_ids, warnings)
    return (
        WordbookStore(base_dir, index_path, books, groups),
        warnings,
    )
