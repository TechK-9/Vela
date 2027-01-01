"""生成 / 更新高考词汇拓展数据（word_extensions.json）与拓展词书。

功能：
1. 拉取词典接口数据并本地缓存（已缓存的词不重复联网，支持断点续跑）。
2. 生成词形变化、考纲分层派生词、词根助记；**保留已有人工/AI 精选短语**，
   对尚无短语的新增单词用词典短语与真实例句自动补齐。
3. 按「基础词所在分组/单元」刷新拓展词书：每个教材分组下设「基础」「拓展」
   子分组，拓展子分组内每个单元对应一本「单元名 · 拓展」词书，保证全局单词唯一。

用法（在项目目录运行）：
    python3 build_extensions.py            # 增量更新（推荐）
    python3 build_extensions.py --offline  # 只用本地缓存生成（不联网）
"""

from __future__ import annotations

import concurrent.futures as cf
import hashlib
import json
import os
import random
import re
import shutil
import sys
import time
import urllib.request
from pathlib import Path

from extension_store import EXTENSIONS_FILENAME
from models import Word, WordBook
from wordbook_store import load_wordbook_store

PROJECT_DIR = Path(__file__).resolve().parent
CACHE_DIR = Path.home() / ".cache" / "english-study-ext" / "cache"
EXTRA_CACHE_DIR = Path("/tmp/extbuild/cache")
EXT_BOOK_SUFFIX = " · 拓展"
LEGACY_DERIVED_GROUPS = {
    "派生拓展",
    "派生核心（高中·四级）",
    "派生进阶（六级·考研等）",
}
LEGACY_DERIVED_PREFIXES = ("派生核心 · ", "派生进阶 · ")

CORE_EXAMS = {"高中", "CET4"}
EXTRA_EXAMS = {"CET6", "考研", "IELTS", "TOEFL", "GRE", "SAT"}
POS_PREFIXES = (
    r"(?:adj|adv|n|vt|vi|v|prep|conj|pron|num|art|int|phr)\.\s*"
)
TAG_RE = re.compile(r"<[^>]+>")
COMMON_PREPS = {
    "in", "on", "at", "with", "for", "of", "to", "from", "about", "over", "by",
    "into", "off", "up", "down", "out", "through", "against", "under", "without",
}
NONFINITE = {"doing", "to", "being"}


def clean_text(s: object) -> str:
    return re.sub(r"\s+", " ", TAG_RE.sub("", str(s or ""))).strip()


def flatten_i(i: object) -> str:
    return " ".join(str(x) for x in i) if isinstance(i, list) else str(i or "")


def clean_trs_text(s: str) -> list[str]:
    out: list[str] = []
    for part in re.split(r"[；;。]", clean_text(s)):
        p = re.sub(r"^(?:\s*" + POS_PREFIXES + r"(?:[&/、]\s*)?)+", "", part, flags=re.I)
        p = p.strip(" .，,：:")
        if p and re.search(r"[\u4e00-\u9fff]", p) and p not in out:
            out.append(p)
    return out


def _cache_files_for(word: str) -> list[Path]:
    h = hashlib.sha1(word.casefold().encode("utf-8")).hexdigest()[:16]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return [CACHE_DIR / f"{h}.json", EXTRA_CACHE_DIR / f"{h}.json"]


def fetch_raw(query: str, offline: bool = False, retries: int = 4) -> dict:
    paths = _cache_files_for(query)
    for p in paths:
        if p.is_file():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
    if offline:
        return {}
    url = "https://dict.youdao.com/jsonapi?q=" + urllib.request.quote(query)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0",
                    "Accept": "application/json,text/plain,*/*",
                    "Referer": "https://dict.youdao.com/",
                },
            )
            with opener.open(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            paths[0].write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return data
        except Exception:
            time.sleep(0.5 * (attempt + 1) + random.random() * 0.3)
    return {}


def query_for(w: str) -> str:
    q = re.sub(r"\s*\([^)]*\)\s*", " ", w).strip()
    return q or w


def extract_sentences(d: dict, must_contain: str | None = None, limit: int = 14) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()

    def add(en_obj: object, zh_obj: object) -> None:
        en, zh = clean_text(en_obj), clean_text(zh_obj)
        if not en or not zh or not (4 <= len(en.split()) <= 26) or len(en) > 180:
            return
        k = en.casefold()
        if k in seen:
            return
        item: dict = {"sentence": en, "translation": zh}
        if must_contain:
            m = re.search(r"(?<![A-Za-z])" + re.escape(must_contain) + r"(?![A-Za-z])", en, re.I)
            if not m:
                stem = must_contain[: max(4, min(6, len(must_contain) - 2))].lower()
                m = next(
                    (mm for mm in re.finditer(r"[A-Za-z']+", en) if mm.group(0).lower().startswith(stem) and len(mm.group(0)) >= 4),
                    None,
                )
            if not m:
                return
            item["target_form"] = m.group(0)
        seen.add(k)
        out.append(item)

    for p in (((d.get("blng_sents_part") or {}).get("sentence-pair")) or [])[:40]:
        add(p.get("sentence-eng") or p.get("sentence"), p.get("sentence-translation"))
    for ce in (d.get("collins") or {}).get("collins_entries") or []:
        for e in (ce.get("entries") or {}).get("entry") or []:
            for te in e.get("tran_entry") or []:
                for se in (te.get("exam_sents") or {}).get("sent") or []:
                    add(se.get("eng_sent"), se.get("chn_sent"))
    return out[:limit]


def extract_base(d: dict, w: str) -> dict:
    ec_w = ((d.get("ec") or {}).get("word") or [{}])[0]
    wfs, wfs_seen = [], set()
    for wf in ec_w.get("wfs") or []:
        f = wf.get("wf") or {}
        name, val = f.get("name", ""), clean_text(f.get("value", ""))
        if name and val and val.lower() != w.casefold() and val.casefold() not in wfs_seen:
            wfs_seen.add(val.casefold())
            wfs.append({"name": name, "value": val})
    rels, rel_seen = [], set()
    for r in (d.get("rel_word") or {}).get("rels") or []:
        rel = r.get("rel") or {}
        pos = str(rel.get("pos") or "").strip()
        for it in rel.get("words") or []:
            cw = clean_text(it.get("word"))
            if not cw or not re.fullmatch(r"[A-Za-z][A-Za-z'-]*", cw) or cw.casefold() == w.casefold():
                continue
            if (cw.casefold(), pos) in rel_seen:
                continue
            rel_seen.add((cw.casefold(), pos))
            rels.append({"word": cw, "pos": pos, "rel_tran": clean_text(it.get("tran"))})
    phrs = []
    for p in (d.get("phrs") or {}).get("phrs") or []:
        ph = p.get("phr") or {}
        text = clean_text(flatten_i(((ph.get("headword") or {}).get("l") or {}).get("i")))
        mean = ""
        for tr in ph.get("trs") or []:
            mean = clean_text(flatten_i(((tr.get("tr") or {}).get("l") or {}).get("i")))
            if mean:
                break
        if text and mean:
            phrs.append({"text": text, "meaning": mean})
    root_tip = ""
    et = ((d.get("etym") or {}).get("etyms") or {}).get("zh") or []
    vals = [clean_text(e.get("value")) for e in et]
    for v in vals:
        if "词根词缀" in v and len(v) <= 60:
            root_tip = v
            break
    if not root_tip:
        for v in vals:
            if ("+" in v and len(v) <= 50) or (v.count("-") >= 2 and len(v) <= 45):
                root_tip = v
                break
    return {
        "word": w,
        "wfs": wfs,
        "phonetic": ec_w.get("ukphone") or ec_w.get("usphone") or "",
        "exam_types": (d.get("ec") or {}).get("exam_type") or [],
        "rel_candidates": rels,
        "dict_phrs": phrs,
        "sentences": extract_sentences(d, limit=14),
        "root_tip": root_tip,
    }


def extract_derived_meta(d: dict, w: str) -> dict:
    ec_w = ((d.get("ec") or {}).get("word") or [{}])[0]
    meanings, pos = [], ""
    for tr in ec_w.get("trs") or []:
        for t in (tr or {}).get("tr") or []:
            raw = clean_text(flatten_i(((t or {}).get("l") or {}).get("i")))
            m = re.match(r"^\s*(adj|adv|n|vt|vi|v|prep|conj)\.\s*", raw)
            if m and not pos:
                pos = m.group(1).lower() + "."
            meanings.extend(clean_trs_text(raw))
    uniq = []
    for m in meanings:
        if m and m not in uniq:
            uniq.append(m)
    return {
        "exam_types": (d.get("ec") or {}).get("exam_type") or [],
        "pos": pos,
        "meanings": uniq[:4],
        "sentences": extract_sentences(d, must_contain=w, limit=6),
    }


def norm_pos(raw: str, meta_pos: str) -> str:
    allowed = {"n.", "vt.", "vi.", "adj.", "adv.", "prep.", "conj.", "pron."}
    for src in ((meta_pos or "").strip().lower(), (raw or "").strip().lower()):
        m = re.search(r"(adj|adv|n|vt|vi|v|prep|conj|pron)\.", src)
        if m and (m.group(1) + ".") in allowed:
            return m.group(1) + "."
    return "vt./vi." if raw and "v." in raw.lower() else "n."


def head_stem(word: str) -> str:
    toks = re.findall(r"[A-Za-z]+", word)
    longest = max(toks, key=len) if toks else word
    return longest[: max(3, min(5, len(longest)))].lower()


def _has_word(sent: str, tok: str) -> bool:
    return bool(re.search(r"(?<![A-Za-z])" + re.escape(tok) + r"(?![A-Za-z])", sent))


def valid_phrase(base_word: str, p: dict) -> bool:
    try:
        text, meaning, tip, blank, sent, trans = (
            str(p[k]).strip() for k in ("text", "meaning", "tip", "blank", "sentence", "translation")
        )
    except KeyError:
        return False
    if not (2 <= len(text.split()) <= 9 or ("-" in text and 1 <= len(text.split()) <= 9)):
        return False
    if not re.fullmatch(r"[A-Za-z][A-Za-z /'-]*", text):
        return False
    if head_stem(base_word) not in text.lower():
        return False
    if not meaning or len(meaning) > 18 or any(c in meaning for c in "；;\n"):
        return False
    if any(c in tip for c in "；;\n") or len(tip) > 30:
        return False
    if not re.fullmatch(r"[A-Za-z][A-Za-z-]*", blank):
        return False
    if not _has_word(sent, blank):
        return False
    if head_stem(base_word) not in sent.lower() or not trans or len(sent.split()) > 28:
        return False
    return True


def auto_phrases_for(base: dict) -> list[dict]:
    """为新增词从词典候选短语 + 真实例句中确定性自动挑选短语（无需 AI）。"""
    w = base["word"]
    stem = head_stem(w)
    out: list[dict] = []
    seen_t, seen_m = set(), set()
    for cand in base.get("dict_phrs") or []:
        text = clean_text(cand["text"]).lower()
        meaning = clean_text(cand["meaning"]).replace("；", "、").replace(";", "、")
        meaning = meaning.split("、")[0].strip(" 。")[:16]
        if not text or not meaning or len(text.split()) < 2 or len(text.split()) > 8:
            continue
        if stem not in text:
            continue
        # 过滤明显非学习搭配
        toks = text.split()
        if any(t in ("person", "button", "spell") for t in toks) or text.startswith(("most ", "more ")):
            continue
        # 找一个含完整短语或词干的例句；blank 优先选短语尾部的介词
        blank = next((t for t in reversed(toks) if t in COMMON_PREPS or t in NONFINITE), "")
        chosen = None
        for s in base.get("sentences") or []:
            sent = s["sentence"]
            if stem not in sent.lower():
                continue
            if text in sent.lower() and (not blank or _has_word(sent, blank)):
                chosen = (s["sentence"], s["translation"], blank or next(t for t in toks if re.fullmatch(r"[A-Za-z]+", t)))
                break
        if chosen is None:
            # 用词典释义句子挑一条，blank 选 text 里实际出现的介词
            for s in base.get("sentences") or []:
                sent = s["sentence"]
                hit_b = next((t for t in toks if t in COMMON_PREPS and _has_word(sent, t)), "")
                if hit_b and stem in sent.lower():
                    chosen = (s["sentence"], s["translation"], hit_b)
                    break
        if chosen is None:
            continue
        item = {
            "text": text,
            "meaning": meaning,
            "tip": "",
            "blank": chosen[2],
            "sentence": chosen[0],
            "translation": chosen[1],
        }
        if item["text"] in seen_t or item["meaning"] in seen_m:
            continue
        if not valid_phrase(w, item):
            continue
        seen_t.add(item["text"])
        seen_m.add(item["meaning"])
        out.append(item)
        if len(out) >= 4:
            break
    return out


def is_extension_book_name(name: str) -> bool:
    return name.endswith(EXT_BOOK_SUFFIX) or name.startswith(
        LEGACY_DERIVED_PREFIXES
    )


def _choose_base_parent(
    derived_word: str,
    parents: list[str],
    base_info: dict[str, tuple[WordBook, int, bool, int]],
) -> str | None:
    """在同根基础词中选出最贴近的一个，决定拓展词归属的单元。"""
    wl = derived_word.casefold()
    best: tuple[tuple, str] | None = None
    for parent in parents:
        info = base_info.get(parent)
        if info is None:
            continue
        _book, order, grouped, _pos = info
        pl = parent.casefold()
        lcp = len(os.path.commonprefix([wl, pl]))
        score = (
            1 if grouped else 0,          # 优先归入教材分组而非默认词库
            1 if pl in wl else 0,         # 基础词完整包含在派生词中（如 appoint → appointed）
            lcp / max(1, len(pl)),        # 词根重合比例更高
            lcp,
            -len(pl),                     # 更短更基础的那个（adapt 优于 adaptation）
            -order,
        )
        if best is None or score > best[0]:
            best = (score, parent)
    return best[1] if best is not None else None


def _export_extension_books(base_dir: Path, store) -> None:
    """导出新的拓展词书，同时清理旧的按字母分册导出目录。"""
    legacy_dir = base_dir / "exports" / "派生拓展"
    if legacy_dir.is_dir():
        shutil.rmtree(legacy_dir, ignore_errors=True)
    out_dir = base_dir / "exports" / "拓展词汇"
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json"):
        old.unlink()

    def dump(stem: str, words: list[Word]) -> None:
        payload = {
            "version": 1,
            "words": [
                {
                    "word": w.word,
                    "pos": w.pos,
                    "meanings": list(w.meanings),
                }
                for w in words
            ],
        }
        (out_dir / f"{stem}-{len(words)}词.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    for book in store.books:
        if book.name.endswith(EXT_BOOK_SUFFIX):
            dump(book.name, list(book.words))
    for group in store.root_groups():
        ext_group = next(
            (
                child
                for child in store.child_groups(group.id)
                if child.name == "拓展"
            ),
            None,
        )
        if ext_group is None:
            continue
        words = store.words_in_books(ext_group.book_ids)
        if words:
            dump(f"{group.name}-拓展全册", words)


def rebuild_extension_books(
    base_dir: Path,
    entries: dict,
    ext_words: list[Word],
) -> None:
    """按「基础词所属分组/单元」重建拓展词书（幂等）。

    - 每个顶层教材分组下创建「基础」（原有单元词库）与「拓展」两个子分组；
    - 拓展子分组内按单元书一一对应创建「单元名 · 拓展」词书；
    - 派生词归到其最贴近基础词所在的单元；不属于任何教材分组的
      （默认词库的派生词）单独成册「默认词库 · 拓展」，留在未分组。
    """
    store, _ = load_wordbook_store(base_dir)

    # 1. 记录每个顶层教材分组原有的基础词库
    root_base_ids: dict[str, list[str]] = {}
    for root in store.root_groups():
        if root.name in LEGACY_DERIVED_GROUPS:
            continue
        base_children = [
            child
            for child in store.child_groups(root.id)
            if child.name == "基础"
        ]
        if base_children:
            ids = list(base_children[0].book_ids)
        else:
            ids = [
                bid
                for bid in root.book_ids
                if (book := store.get_book(bid)) is not None
                and not is_extension_book_name(book.name)
            ]
        root_base_ids[root.id] = ids
    grouped_book_ids = {
        bid for ids in root_base_ids.values() for bid in ids
    }

    # 2. 删除全部旧拓展词书、旧派生分组和旧的「基础/拓展」子分组
    for book in list(store.books):
        if is_extension_book_name(book.name):
            store.delete_book(book.id)
    for group in list(store.groups):
        if group.name in LEGACY_DERIVED_GROUPS:
            store.delete_group(group.id)
    for group in list(store.groups):
        if group.parent_id is not None and group.name in ("基础", "拓展"):
            store.delete_group(group.id)
    # 根分组只作容器，词库归入「基础」「拓展」子分组
    for root in store.root_groups():
        if root.book_ids:
            store.update_group(root.id, root.name, [])

    # 3. 建立「基础词 → 所属词库/位置」索引与派生词的反查父级表
    base_books = [
        book for book in store.books if not is_extension_book_name(book.name)
    ]
    base_info: dict[str, tuple[WordBook, int, bool, int]] = {}
    for order, book in enumerate(base_books):
        for pos, word in enumerate(book.words):
            key = word.word.casefold()
            if key not in base_info:
                base_info[key] = (
                    book,
                    order,
                    book.id in grouped_book_ids,
                    pos,
                )

    parents_of: dict[str, list[str]] = {}
    for key, entry in entries.items():
        if key not in base_info:
            continue
        for member in entry.get("family") or []:
            member_key = str(member.get("word", "")).casefold()
            if not member_key:
                continue
            parents = parents_of.setdefault(member_key, [])
            if key not in parents:
                parents.append(key)

    ext_by_key: dict[str, Word] = {}
    for word in ext_words:
        ext_by_key.setdefault(word.word.casefold(), word)

    default_book = next(
        (book for book in base_books if book.id == "default"),
        base_books[0] if base_books else None,
    )
    by_base_book: dict[str, list[tuple[int, str, Word]]] = {}
    for key, word in ext_by_key.items():
        parents = [
            parent
            for parent in parents_of.get(key, [])
            if parent in base_info
        ]
        parent = _choose_base_parent(word.word, parents, base_info)
        if parent is not None:
            book, _order, _grouped, pos = base_info[parent]
            by_base_book.setdefault(book.id, []).append((pos, key, word))
        elif default_book is not None:
            by_base_book.setdefault(default_book.id, []).append(
                (10**6, key, word)
            )

    # 4. 为每个有派生词的单元创建对应的「· 拓展」词书
    created_ext: dict[str, WordBook] = {}
    for base_book in base_books:
        items = by_base_book.get(base_book.id)
        if not items:
            continue
        items.sort(key=lambda item: (item[0], item[1]))
        ext_book = store.create_book_with_words(
            base_book.name + EXT_BOOK_SUFFIX,
            [item[2] for item in items],
        )
        created_ext[base_book.id] = ext_book

    # 5. 在每个顶层分组下建立「基础」「拓展」子分组
    for root in store.root_groups():
        if root.name in LEGACY_DERIVED_GROUPS:
            continue
        base_ids = root_base_ids.get(root.id, [])
        if not base_ids:
            continue
        ext_ids = [
            created_ext[bid].id
            for bid in base_ids
            if bid in created_ext
        ]
        store.create_group("基础", base_ids, parent_id=root.id)
        store.create_group("拓展", ext_ids, parent_id=root.id)

    _export_extension_books(base_dir, store)


def main() -> None:
    offline = "--offline" in sys.argv
    store, _ = load_wordbook_store(PROJECT_DIR)
    # 以非拓展词库的词作为基础词
    base_words = [
        w.word
        for b in store.books
        if not is_extension_book_name(b.name)
        for w in b.words
    ]
    # 全局按小写去重保序
    uniq_base: list[str] = []
    seen_b: set[str] = set()
    for w in base_words:
        if w.casefold() not in seen_b:
            seen_b.add(w.casefold())
            uniq_base.append(w)

    old_entries: dict = {}
    ext_path = PROJECT_DIR / EXTENSIONS_FILENAME
    if ext_path.is_file():
        try:
            old_entries = json.loads(ext_path.read_text(encoding="utf-8")).get("entries") or {}
        except Exception:
            old_entries = {}

    print(f"基础词 {len(uniq_base)} 个，开始抓取/读取词典缓存（offline={offline}）...", flush=True)
    def get_base(w: str):
        return w, extract_base(fetch_raw(query_for(w), offline), w)

    bases = []
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for i, res in enumerate(ex.map(get_base, uniq_base), 1):
            bases.append(res)
            if i % 400 == 0:
                print(f"  基础词进度 {i}/{len(uniq_base)}", flush=True)

    cand_words: list[str] = []
    cand_seen = set()
    for _w, b in bases:
        for c in b["rel_candidates"]:
            ck = c["word"].casefold()
            if ck not in cand_seen:
                cand_seen.add(ck)
                cand_words.append(c["word"])

    def get_cand(w: str):
        return w, extract_derived_meta(fetch_raw(w, offline), w)

    dmeta: dict = {}
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for i, (w, meta) in enumerate(ex.map(get_cand, cand_words), 1):
            dmeta[w.casefold()] = meta
            if i % 500 == 0:
                print(f"  派生候选进度 {i}/{len(cand_words)}", flush=True)

    # 派生词候选只与非派生基础词查重，避免把旧的派生词库误认为主词库而误过滤
    base_existing = {w.casefold() for w in uniq_base}
    entries = {}
    core_pool: dict[str, Word] = {}
    extra_pool: dict[str, Word] = {}

    pos_rank = {"n.": 0, "adj.": 1, "adv.": 2}
    for w_disp, b in zip(uniq_base, [x[1] for x in bases]):
        key = w_disp.casefold()
        wfs_vals = {x["value"].casefold() for x in b["wfs"]}
        by_cw: dict = {}
        for c in b["rel_candidates"]:
            ck = c["word"].casefold()
            if ck in wfs_vals and c["pos"] in ("v.", "vi.", "vt."):
                continue
            pos = norm_pos(c["pos"], (dmeta.get(ck) or {}).get("pos", ""))
            prev = by_cw.get(ck)
            sc = 0 if pos in ("n.", "adj.", "adv.") else 1
            if prev is None or sc < prev[0]:
                by_cw[ck] = (sc, c, pos)

        family = []
        for ck, (_sc, c, pos) in by_cw.items():
            meta = dmeta.get(ck) or {}
            exams = meta.get("exam_types") or []
            eset = set(exams)
            tier = "core" if (eset & CORE_EXAMS) else "extra"
            meanings = list(meta.get("meanings") or []) or clean_trs_text(c.get("rel_tran", ""))
            meanings = [m for m in meanings if "；" not in m and ";" not in m][:3]
            if not meanings:
                continue
            sents = [s for s in (meta.get("sentences") or []) if s.get("target_form") and _has_word(s["sentence"], s["target_form"])][:4]
            # 简单同根/派生标记
            idx = 0
            for a, z in zip(w_disp.lower(), c["word"].lower()):
                if a != z:
                    break
                idx += 1
            kind = "派生" if idx / max(1, min(len(w_disp), len(c["word"]))) >= 0.55 else "同根"
            family.append({
                "word": c["word"],
                "pos": pos,
                "meanings": meanings,
                "tier": tier,
                "kind": kind,
                "exam_types": exams,
                "sentences": sents,
            })
            # 派生词库候选池（不与基础词或其它派生词重复）
            if ck not in base_existing and ck not in core_pool and ck not in extra_pool:
                wobj = Word(c["word"], pos, tuple(meanings))
                if tier == "core":
                    core_pool[ck] = wobj
                elif eset & EXTRA_EXAMS:
                    extra_pool[ck] = wobj

        family.sort(key=lambda m: (0 if m["tier"] == "core" else 1, pos_rank.get(m["pos"], 3), m["word"]))

        # 保留已有精选短语（过滤仍合规的），新词走自动提取
        old_phs = [p for p in (old_entries.get(key, {}).get("phrases") or []) if valid_phrase(w_disp, p)]
        ph = old_phs[:5]
        if len(ph) < 3:
            auto = auto_phrases_for(b)
            seen_t = {p["text"].casefold() for p in ph}
            seen_m = {p["meaning"].casefold() for p in ph}
            for p in auto:
                if p["text"].casefold() not in seen_t and p["meaning"].casefold() not in seen_m:
                    ph.append(p)
                    seen_t.add(p["text"].casefold())
                    seen_m.add(p["meaning"].casefold())
                if len(ph) >= 4:
                    break

        entries[key] = {
            "word": w_disp,
            "phonetic": b.get("phonetic") or "",
            "exam_types": b.get("exam_types") or [],
            "wfs": b["wfs"],
            "family": family,
            "phrases": ph,
            "root_tip": b.get("root_tip") or "",
        }

    tmp = ext_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"version": 1, "entries": entries}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(ext_path)

    rebuild_extension_books(
        PROJECT_DIR,
        entries,
        list(core_pool.values()) + list(extra_pool.values()),
    )
    s2, warns = load_wordbook_store(PROJECT_DIR)
    keys = [w.word.casefold() for bk in s2.books for w in bk.words]
    assert len(keys) == len(set(keys)) and not warns, f"校验失败 warnings={warns[:2]}"
    print(
        f"完成：{len(entries)} 个词有拓展数据；核心派生词 {len(core_pool)}、进阶派生词 {len(extra_pool)} 已按单元归入各分组「拓展」子分组；"
        f"含短语的词 {sum(1 for e in entries.values() if e['phrases'])}。请重启应用加载新词库。",
        flush=True,
    )


if __name__ == "__main__":
    main()
