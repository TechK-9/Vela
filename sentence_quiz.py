"""根据情景句子生成单词填空选择题。"""

import random

from models import ClozeQuestion, Sentence, Word


def _pos_parts(pos: str) -> set[str]:
    """把 "n./vt." 这样的词性字符串拆成集合。"""
    return {part.strip() for part in pos.split("/") if part.strip()}


def build_cloze(
    sentence: Sentence,
    words: list[Word],
    rng: random.Random,
) -> ClozeQuestion | None:
    """用句子库中的句子生成一道单词填空选择题。

    句子或义项在词库中找不到、或没有可用干扰项时返回 None。
    """
    lookup = {word.word.casefold(): word for word in words}
    target = lookup.get(sentence.word.casefold())
    if target is None:
        return None
    if sentence.meaning not in target.meanings:
        return None

    # 干扰项不能含有与本句相同的中文义项，否则会出现两个正确答案
    pool = [
        word
        for word in words
        if word.word.casefold() != target.word.casefold()
        and sentence.meaning not in word.meanings
    ]
    if not pool:
        return None

    rng.shuffle(pool)
    # 优先用词性有重叠的单词作干扰项，让选项更自然
    target_pos = _pos_parts(target.pos)
    pool.sort(key=lambda word: not bool(_pos_parts(word.pos) & target_pos))
    options = [target.word] + [word.word for word in pool[:3]]
    rng.shuffle(options)

    return ClozeQuestion(
        sentence=sentence,
        target=target,
        options=tuple(options),
        correct=target.word,
    )
