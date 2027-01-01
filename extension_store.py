"""单词拓展知识库（词形变化、派生词、短语搭配、词根助记）的读取与索引。

数据存放在独立的 ``word_extensions.json`` 中，与词库 ``words.json`` 完全解耦，
不影响词库导入/导出和全局唯一性规则。文件变更后按 mtime 自动重载。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

EXTENSIONS_FILENAME = "word_extensions.json"

_SHORT_WF = {
    "第三人称单数": "三单",
    "现在分词": "-ing",
    "过去式": "过去式",
    "过去分词": "过去分词",
    "复数": "复数",
    "比较级": "比较级",
    "最高级": "最高级",
}


def wf_short_label(name: str) -> str:
    return _SHORT_WF.get(name, name)


class ExtensionStore:
    """按小写单词索引提供拓展数据；文件缺失或损坏时安全降级为空。"""

    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir)
        self.path = self.base_dir / EXTENSIONS_FILENAME
        self._mtime: int | None = None
        self.entries: dict[str, dict[str, Any]] = {}
        self._root_of: dict[str, str] = {}
        self._reload()

    def _reload(self) -> None:
        self.entries = {}
        self._root_of = {}
        try:
            if self.path.is_file():
                self._mtime = self.path.stat().st_mtime_ns
                raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
                if isinstance(raw, dict) and isinstance(raw.get("entries"), dict):
                    for k, v in raw["entries"].items():
                        if isinstance(k, str) and isinstance(v, dict):
                            self.entries[k.casefold()] = v
            else:
                self._mtime = None
        except Exception:
            self.entries = {}
            self._mtime = None

        # 反查：派生词 -> 所属基础词（优先 core 关联，保证查派生词时也能看到词族）
        for k, entry in self.entries.items():
            for m in entry.get("family") or []:
                mw = m.get("word")
                if isinstance(mw, str):
                    mk = mw.casefold()
                    if mk != k and mk not in self._root_of and m.get("tier") == "core":
                        self._root_of[mk] = k
        # 第二遍补 extra 关联
        for k, entry in self.entries.items():
            for m in entry.get("family") or []:
                mw = m.get("word")
                if isinstance(mw, str):
                    mk = mw.casefold()
                    if mk != k and mk not in self._root_of:
                        self._root_of[mk] = k

    def reload_if_changed(self) -> None:
        try:
            mtime = self.path.stat().st_mtime_ns if self.path.exists() else None
        except OSError:
            mtime = None
        if mtime != self._mtime:
            self._reload()

    def get(self, word: str | None) -> dict[str, Any] | None:
        if not word:
            return None
        return self.entries.get(word.strip().casefold())

    def root_key_for(self, word: str) -> str:
        """若该词本身是派生词，返回所属基础词 key；否则返回自身 key。"""
        k = word.strip().casefold()
        return self._root_of.get(k, k)

    def wfs(self, word: str) -> list[dict[str, str]]:
        e = self.get(word)
        if not e:
            # 派生词借基础词的词形表时不合适，留空
            return []
        return list(e.get("wfs") or [])

    def family(
        self,
        word: str,
        *,
        include_extra: bool = False,
        exclude_self: bool = True,
    ) -> list[dict[str, Any]]:
        """返回某词的派生/同根词列表；派生词传入时会返回其所属词族。"""
        k = (word or "").strip().casefold()
        e = self.get(k)
        if e is not None and e.get("family"):
            fam = e.get("family") or []
        else:
            rk = self._root_of.get(k)
            fam = (self.get(rk) or {}).get("family") or [] if rk else []
        out = []
        for m in fam:
            if exclude_self and isinstance(m.get("word"), str) and m["word"].casefold() == k:
                continue
            if not include_extra and m.get("tier") == "extra":
                continue
            out.append(m)
        # core 在前，名词/形容词/副词在前，便于查看
        pos_rank = {"n.": 0, "adj.": 1, "adv.": 2}

        def _sort_key(item: dict[str, Any]):
            return (
                0 if item.get("tier") == "core" else 1,
                pos_rank.get(item.get("pos", ""), 3),
                item.get("word", ""),
            )

        return sorted(out, key=_sort_key)

    def phrases(self, word: str) -> list[dict[str, Any]]:
        e = self.get(word)
        if not e:
            return []
        return list(e.get("phrases") or [])

    def root_tip(self, word: str) -> str:
        e = self.get(word)
        if e and e.get("root_tip"):
            return str(e["root_tip"])
        k = (word or "").strip().casefold()
        rk = self._root_of.get(k)
        if rk and self.get(rk):
            return str(self.get(rk).get("root_tip") or "")
        return ""

    def root_of(self, word: str) -> str:
        """返回该词所属的基础词（若本身就是基础词则返回其自身）。"""
        k = (word or "").strip().casefold()
        if k in self._root_of:
            return self._root_of[k]
        e = self.get(k)
        if e and e.get("word"):
            return str(e["word"])
        return word

    def has_any(self, word: str) -> bool:
        """是否有可展示的拓展内容。"""
        if self.wfs(word):
            return True
        if self.family(word, include_extra=True):
            return True
        if self.phrases(word):
            return True
        if self.root_tip(word):
            return True
        return False
