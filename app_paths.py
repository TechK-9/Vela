"""数据目录解析：源码运行用项目目录，打包运行用用户数据目录。

打包后的 exe / AppImage 内部是只读的，不能把 settings.json、wrong_book.json、
wordbooks/ 写在程序旁边。这里统一解析出一个可写数据目录：

- 环境变量 ENGLISH_STUDY_DATA 优先（便于测试与便携版）；
- 源码运行（项目目录存在 words.json 且可写）沿用项目目录，老数据不受影响；
- 打包运行使用用户数据目录，首次启动写入内置种子词库（seed_data 模块）。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
APP_NAME = "EnglishStudy"
SEED_FILES = ("words.json", "wordbooks.json", "sentences.json")


def _user_data_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(
            Path.home() / "AppData" / "Roaming"
        )
        return Path(base) / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(
        Path.home() / ".local" / "share"
    )
    return Path(base) / "english-study"


def _is_source_run() -> bool:
    return (PROJECT_DIR / "words.json").is_file() and os.access(
        PROJECT_DIR, os.W_OK
    )


def _write_seed(target: Path) -> None:
    """首次启动把内置种子词库写入数据目录。"""
    try:
        import seed_data
    except ImportError:
        seed_data = None
    if seed_data is not None:
        (target / "words.json").write_text(seed_data.WORDS, encoding="utf-8")
        (target / "wordbooks.json").write_text(
            seed_data.WORDBOOKS_INDEX, encoding="utf-8"
        )
        (target / "sentences.json").write_text(
            seed_data.SENTENCES, encoding="utf-8"
        )
        books_dir = target / "wordbooks"
        books_dir.mkdir(parents=True, exist_ok=True)
        for filename, content in seed_data.WORDBOOK_FILES.items():
            (books_dir / filename).write_text(content, encoding="utf-8")
        return
    # 没有种子模块时退回复制项目目录（源码兜底）
    for name in SEED_FILES:
        src = PROJECT_DIR / name
        if src.is_file():
            shutil.copy2(src, target / name)
    books_src = PROJECT_DIR / "wordbooks"
    if books_src.is_dir():
        shutil.copytree(books_src, target / "wordbooks", dirs_exist_ok=True)


def data_dir() -> Path:
    """返回当前运行模式应使用的可写数据目录。"""
    override = os.environ.get("ENGLISH_STUDY_DATA")
    if override:
        target = Path(override)
    elif _is_source_run():
        return PROJECT_DIR
    else:
        target = _user_data_dir()
    target.mkdir(parents=True, exist_ok=True)
    if not (target / "words.json").exists():
        _write_seed(target)
    return target