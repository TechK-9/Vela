"""把当前项目数据打包进 seed_data.py，供打包后的 exe 首次启动释放。

用法：python make_seed.py
在 flet build 之前运行（CI 工作流已包含）。只打包词库与句子库，
不打包 wrong_book.json / settings.json 等个人进度数据。
"""

from pathlib import Path

BASE = Path(__file__).resolve().parent


def main() -> None:
    words = (BASE / "words.json").read_text(encoding="utf-8")
    index = (BASE / "wordbooks.json").read_text(encoding="utf-8")
    sentences = (BASE / "sentences.json").read_text(encoding="utf-8")
    book_files = {}
    books_dir = BASE / "wordbooks"
    if books_dir.is_dir():
        for path in sorted(books_dir.glob("*.json")):
            book_files[path.name] = path.read_text(encoding="utf-8")
    lines = [
        '"""内置种子数据（由 make_seed.py 生成，勿手改）。"""',
        "",
        f"WORDS = {words!r}",
        "",
        f"WORDBOOKS_INDEX = {index!r}",
        "",
        f"SENTENCES = {sentences!r}",
        "",
        "WORDBOOK_FILES = {",
    ]
    for name, content in book_files.items():
        lines.append(f"    {name!r}: {content!r},")
    lines.append("}")
    lines.append("")
    (BASE / "seed_data.py").write_text("\n".join(lines), encoding="utf-8")
    print(
        "seed_data.py 已生成：",
        len(book_files),
        "个词库文件 + words/wordbooks/sentences",
    )


if __name__ == "__main__":
    main()