"""应用内的核心数据模型。

这些数据类只负责携带数据，不包含文件读写和界面逻辑。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Word:
    """词库中的一个词条：英文单词或短语、词性和全部中文义项。"""

    word: str
    pos: str
    meanings: tuple[str, ...]


@dataclass
class WordBook:
    """一个独立词库：包含名称、词库文件和该词库中的单词。"""

    id: str
    name: str
    file: str  # 相对于项目目录的词库文件路径
    words: list[Word]


@dataclass
class WordGroup:
    """词库分组：一个分组可以包含多个词库，一个词库也可加入多个分组。

    parent_id 支持分组嵌套（组中组，像文件夹套文件夹）；None 表示顶层分组。
    """

    id: str
    name: str
    book_ids: list[str]
    parent_id: str | None = None


@dataclass(frozen=True)
class Question:
    """一道词义选择题：检测词、打乱后的选项和正确义项集合。

    option_pos 与 options 一一对应，记录每个选项来源单词的词性，
    用于在选项上显示词性徽章（题目本身不再显示检测词词性）。
    """

    target: Word
    options: tuple[str, ...]
    correct: frozenset[str]
    option_pos: tuple[str, ...] = ()
    context_sentence: str = ""
    hint_text: str = ""
    answer_note: str = ""
    stem_label: str = ""


@dataclass(frozen=True)
class Sentence:
    """情景句子库中的一条记录。"""

    word: str  # 空位答案对应的单词
    sentence: str  # 含一个 ___ 空位的完整句子
    meaning: str  # 本句中该单词对应的中文义项
    translation: str = ""  # 可选的中文参考翻译


@dataclass(frozen=True)
class ClozeQuestion:
    """一道情景填空题：句子、目标词、选项和唯一正确答案。"""

    sentence: Sentence
    target: Word
    options: tuple[str, ...]
    correct: str


@dataclass
class ImportResult:
    """词汇导入结果，按已添加、重复、格式错误和提示分类。"""

    added: list[Word]
    duplicates: list[str]
    errors: list[str]
    warnings: list[str]


@dataclass
class SentenceImportResult:
    """句子导入结果，按已添加、重复、格式错误和提示分类。"""

    added: list[Sentence]
    duplicates: list[str]
    errors: list[str]
    warnings: list[str]
