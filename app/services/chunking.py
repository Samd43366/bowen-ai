"""Section-aware chunking.

Each chunk is stored (and embedded) with a one-line header, "<document title> › <section>",
so a short chunk such as "Closed." still carries the context it needs to be retrieved.
A new chunk starts whenever the section heading changes; overlap is only added when a
long section is split.
"""

import re
from dataclasses import dataclass

_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9₦“\"'(\[])")


@dataclass(frozen=True)
class Chunk:
    index: int
    heading: str
    body: str
    content: str  # header + blank line + body: what is stored and embedded


def normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _blocks(text: str) -> list[tuple[str, str]]:
    """Split into (current heading, paragraph) pairs."""
    heading = ""
    out: list[tuple[str, str]] = []
    for para in re.split(r"\n\s*\n", text):
        lines = para.strip().split("\n")
        while lines:
            m = _HEADING.match(lines[0])
            if not m:
                break
            heading = m.group(1).strip()
            lines = lines[1:]
        rest = "\n".join(lines).strip()
        if rest:
            out.append((heading, rest))
    return out


def _pieces(paragraph: str, size: int) -> list[str]:
    """Break a paragraph into units no longer than `size`: lines first, then sentences,
    then a hard split at whitespace."""
    pieces: list[str] = []
    for line in paragraph.split("\n"):
        if len(line) <= size:
            pieces.append(line)
            continue
        buf = ""
        for sentence in _SENTENCE_END.split(line):
            while len(sentence) > size:
                cut = sentence.rfind(" ", 0, size)
                cut = cut if cut > size // 2 else size
                head, sentence = sentence[:cut], sentence[cut:].lstrip()
                if buf:
                    pieces.append(buf)
                    buf = ""
                pieces.append(head)
            if len(buf) + len(sentence) + 1 <= size:
                buf = f"{buf} {sentence}".strip()
            else:
                if buf:
                    pieces.append(buf)
                buf = sentence
        if buf:
            pieces.append(buf)
    return [p for p in pieces if p.strip()]


def _tail(body: str, overlap: int) -> str:
    """Last ~`overlap` characters of `body`, starting at a sentence or word boundary."""
    if overlap <= 0 or len(body) <= overlap:
        return ""
    tail = body[-overlap:]
    for marker in (". ", "\n"):
        i = tail.find(marker)
        if i != -1 and i + len(marker) < len(tail):
            return tail[i + len(marker):].strip()
    i = tail.find(" ")
    return tail[i + 1:].strip() if i != -1 else ""


def _content(title: str, heading: str, body: str) -> str:
    header = f"{title} › {heading}" if heading and heading != title else title
    return f"{header}\n\n{body}"


def chunk_document(title: str, text: str, size: int = 900, overlap: int = 150) -> list[Chunk]:
    if size < 100:
        raise ValueError("chunk size must be at least 100")
    chunks: list[Chunk] = []
    body = ""
    heading = ""

    def emit() -> None:
        stripped = body.strip()
        if stripped:
            chunks.append(Chunk(len(chunks), heading, stripped, _content(title, heading, stripped)))

    for block_heading, paragraph in _blocks(normalize(text)):
        if body and block_heading != heading:
            emit()
            body = ""
        for i, piece in enumerate(_pieces(paragraph, size)):
            sep = "\n\n" if i == 0 else "\n"
            if body and len(body) + len(sep) + len(piece) > size:
                emit()
                body = _tail(body, overlap)
                sep = "\n\n"
            if not body:
                heading = block_heading
                body = piece
            else:
                body = f"{body}{sep}{piece}"
    emit()
    return chunks
