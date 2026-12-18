"""Codex `apply_patch` 格式的解析与落地逻辑（从 openai/codex 的 `codex-rs/apply-patch` 移植）。

只做纯文本处理：解析 `*** Begin Patch ... *** End Patch`，支持 Add / Delete / Update /
Move / `*** End of File`，以及 Codex 的宽松匹配（精确 → 忽略行尾空白 → 忽略两端空白 →
Unicode 标点归一）。文件读写由调用方负责（server.py 里做路径与密钥边界检查）。

    hunks = parse_patch(text)
    new_contents = apply_update(original, chunk_list)
"""

from __future__ import annotations

from dataclasses import dataclass, field

BEGIN = "*** Begin Patch"
END = "*** End Patch"
ADD_MARKER = "*** Add File: "
DELETE_MARKER = "*** Delete File: "
UPDATE_MARKER = "*** Update File: "
MOVE_MARKER = "*** Move to: "
EOF_MARKER = "*** End of File"
CONTEXT_MARKER = "@@ "
EMPTY_CONTEXT = "@@"


class PatchError(ValueError):
    """补丁格式错误（消息直接回给模型看）。"""


@dataclass
class Chunk:
    change_context: str | None = None
    old_lines: list[str] = field(default_factory=list)
    new_lines: list[str] = field(default_factory=list)
    context_line_indices: list[tuple[int, int]] = field(default_factory=list)
    is_end_of_file: bool = False


@dataclass
class AddFile:
    path: str
    contents: str = ""


@dataclass
class DeleteFile:
    path: str


@dataclass
class UpdateFile:
    path: str
    move_path: str | None = None
    chunks: list[Chunk] = field(default_factory=list)


Hunk = AddFile | DeleteFile | UpdateFile


def _patch_lines(text: str) -> list[str]:
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def _strip_heredoc(text: str) -> str:
    """Codex 的宽松模式：容忍 `<<'EOF' ... EOF` 包一层的写法。"""
    raw = text.strip()
    lines = raw.splitlines()
    if len(lines) >= 4 and lines[0] in ("<<EOF", "<<'EOF'", '<<"EOF"') and lines[-1].endswith("EOF"):
        return "\n".join(lines[1:-1])
    return raw


def _push_context(chunk: Chunk, line: str) -> None:
    chunk.context_line_indices.append((len(chunk.old_lines), len(chunk.new_lines)))
    chunk.old_lines.append(line)
    chunk.new_lines.append(line)


def parse_patch(text: str) -> list[Hunk]:
    lines = _patch_lines(_strip_heredoc(text))
    if not lines or lines[0].strip() != BEGIN:
        raise PatchError("补丁第一行必须是 '*** Begin Patch'")

    hunks: list[Hunk] = []
    mode = "started"
    line_no = 1

    def ensure_update_not_empty(line_no: int) -> None:
        if mode == "update" and hunks and isinstance(hunks[-1], UpdateFile) and not hunks[-1].chunks:
            raise PatchError(f"第 {line_no} 行：Update hunk for '{hunks[-1].path}' 是空的")

    for raw in lines[1:]:
        line_no += 1
        trimmed = raw.strip()

        if trimmed == END:
            ensure_update_not_empty(line_no)
            mode = "ended"
            continue
        if mode == "ended":
            if trimmed:
                raise PatchError("'*** End Patch' 之后不能再有内容")
            continue

        header = None
        for marker, kind in ((ADD_MARKER, "add"), (DELETE_MARKER, "delete"), (UPDATE_MARKER, "update")):
            if trimmed.startswith(marker):
                header = (kind, trimmed[len(marker):].strip())
                break
        if header:
            kind, path = header
            if not path:
                raise PatchError(f"第 {line_no} 行：hunk 头缺少文件路径")
            ensure_update_not_empty(line_no)
            if kind == "add":
                hunks.append(AddFile(path=path))
                mode = "add"
            elif kind == "delete":
                hunks.append(DeleteFile(path=path))
                mode = "delete"
            else:
                hunks.append(UpdateFile(path=path))
                mode = "update"
            continue

        if mode == "add":
            if raw.startswith("+"):
                hunks[-1].contents += raw[1:] + "\n"
                continue
            raise PatchError(f"第 {line_no} 行：Add File 里每行都要以 '+' 开头")

        if mode == "delete":
            raise PatchError(f"第 {line_no} 行：Delete File 后面不该再有内容")

        if mode == "update":
            update_line = raw.rstrip()
            hunk = hunks[-1]
            if hunk.chunks and hunk.chunks[-1].is_end_of_file:
                if update_line == "":
                    continue
                if update_line != EMPTY_CONTEXT and not update_line.startswith(CONTEXT_MARKER):
                    raise PatchError(f"第 {line_no} 行：'*** End of File' 之后要跟 '@@' 开头的 hunk")

            if not hunk.chunks and hunk.move_path is None and update_line.startswith(MOVE_MARKER):
                hunk.move_path = update_line[len(MOVE_MARKER):].strip()
                continue

            if (update_line == EMPTY_CONTEXT or update_line.startswith(CONTEXT_MARKER)) and \
                    hunk.chunks and not hunk.chunks[-1].old_lines and not hunk.chunks[-1].new_lines:
                raise PatchError(f"第 {line_no} 行：'@@' 前面没有内容，update hunk 不能为空")

            if update_line == EMPTY_CONTEXT:
                hunk.chunks.append(Chunk())
                continue
            if update_line.startswith(CONTEXT_MARKER):
                hunk.chunks.append(Chunk(change_context=update_line[len(CONTEXT_MARKER):]))
                continue

            if update_line == EOF_MARKER:
                if not hunk.chunks or (not hunk.chunks[-1].old_lines and not hunk.chunks[-1].new_lines):
                    raise PatchError(f"第 {line_no} 行：'*** End of File' 前面没有内容")
                hunk.chunks[-1].is_end_of_file = True
                continue

            if raw == "":
                if not hunk.chunks:
                    hunk.chunks.append(Chunk())
                _push_context(hunk.chunks[-1], "")
                continue
            if raw.startswith(" "):
                if not hunk.chunks:
                    hunk.chunks.append(Chunk())
                _push_context(hunk.chunks[-1], raw[1:])
                continue
            if raw.startswith("+"):
                if not hunk.chunks:
                    hunk.chunks.append(Chunk())
                hunk.chunks[-1].new_lines.append(raw[1:])
                continue
            if raw.startswith("-"):
                if not hunk.chunks:
                    hunk.chunks.append(Chunk())
                hunk.chunks[-1].old_lines.append(raw[1:])
                continue
            raise PatchError(f"第 {line_no} 行：update hunk 每行都要以 ' '/'+'/'-' 开头")

        raise PatchError(f"第 {line_no} 行：'{trimmed}' 不是有效的 hunk 头")

    if mode != "ended":
        raise PatchError("补丁最后一行必须是 '*** End Patch'")
    return hunks


# --------------------------------------------------------------------------- #
# 文本匹配 / 应用
# --------------------------------------------------------------------------- #

def _normalise(text: str) -> str:
    table = {
        "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2015": "-",
        "\u2212": "-", "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
        "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"',
        "\u00a0": " ", "\u2002": " ", "\u2003": " ", "\u2004": " ", "\u2005": " ", "\u2006": " ",
        "\u2007": " ", "\u2008": " ", "\u2009": " ", "\u200a": " ", "\u202f": " ", "\u205f": " ",
        "\u3000": " ",
    }
    return "".join(table.get(ch, ch) for ch in text.strip())


def seek_sequence(lines: list[str], pattern: list[str], start: int, eof: bool) -> int | None:
    if not pattern:
        return start
    if len(pattern) > len(lines):
        return None
    search_start = max(len(lines) - len(pattern), start) if eof else start
    last = len(lines) - len(pattern)

    for i in range(search_start, last + 1):
        if lines[i:i + len(pattern)] == pattern:
            return i
    for i in range(search_start, last + 1):
        if all(lines[i + j].rstrip() == pat.rstrip() for j, pat in enumerate(pattern)):
            return i
    for i in range(search_start, last + 1):
        if all(lines[i + j].strip() == pat.strip() for j, pat in enumerate(pattern)):
            return i
    for i in range(search_start, last + 1):
        if all(_normalise(lines[i + j]) == _normalise(pat) for j, pat in enumerate(pattern)):
            return i
    return None


def compute_replacements(original_lines: list[str], chunks: list[Chunk]) -> list[tuple[int, int, list[str]]]:
    replacements: list[tuple[int, int, list[str]]] = []
    line_index = 0

    for chunk in chunks:
        if chunk.change_context:
            idx = seek_sequence(original_lines, [chunk.change_context], line_index, False)
            if idx is None:
                raise PatchError(f"找不到上下文：'{chunk.change_context}'")
            line_index = idx + 1

        if not chunk.old_lines:
            replacements.append((len(original_lines), 0, list(chunk.new_lines)))
            continue

        pattern = chunk.old_lines
        new_slice = chunk.new_lines
        found = seek_sequence(original_lines, pattern, line_index, chunk.is_end_of_file)
        if found is None and pattern and pattern[-1] == "":
            pattern = pattern[:-1]
            if new_slice and new_slice[-1] == "":
                new_slice = new_slice[:-1]
            found = seek_sequence(original_lines, pattern, line_index, chunk.is_end_of_file)

        if found is None:
            raise PatchError("找不到要改的原文：\n" + "\n".join(chunk.old_lines))

        old_start = 0
        new_start = 0
        for old_context, new_context in chunk.context_line_indices:
            if old_context >= len(pattern) or new_context >= len(new_slice):
                break
            if old_start != old_context or new_start != new_context:
                replacements.append((found + old_start, old_context - old_start,
                                     new_slice[new_start:new_context]))
            old_start = old_context + 1
            new_start = new_context + 1
        if old_start != len(pattern) or new_start != len(new_slice):
            replacements.append((found + old_start, len(pattern) - old_start, new_slice[new_start:]))
        line_index = found + len(pattern)

    replacements.sort(key=lambda item: item[0])
    return replacements


def _parse_source(contents: str) -> tuple[list[tuple[str, str | None]], str]:
    lines: list[tuple[str, str | None]] = []
    preferred: str | None = None
    start = 0
    cursor = 0
    while cursor < len(contents):
        if contents.startswith("\r\n", cursor):
            ending, step = "\r\n", 2
        elif contents[cursor] == "\r":
            ending, step = "\r", 1
        elif contents[cursor] == "\n":
            ending, step = "\n", 1
        else:
            cursor += 1
            continue
        preferred = preferred or ending
        lines.append((contents[start:cursor], ending))
        cursor += step
        start = cursor
    if start < len(contents):
        lines.append((contents[start:], None))
    return lines, preferred or "\n"


def apply_update(original: str, chunks: list[Chunk]) -> str:
    """把 update hunks 应用到原文，返回新全文（保留原文件换行风格）。"""
    lines, preferred = _parse_source(original)
    replacements = compute_replacements([text for text, _ in lines], chunks)
    new_lines: list[tuple[str, str | None]] = []
    source_index = 0
    for start, old_len, segment in replacements:
        while source_index < start:
            new_lines.append(lines[source_index])
            source_index += 1
        source_index += old_len
        new_lines.extend((text, preferred) for text in segment)
    while source_index < len(lines):
        new_lines.append(lines[source_index])
        source_index += 1
    return "".join(text + (ending if ending is not None else preferred) for text, ending in new_lines)