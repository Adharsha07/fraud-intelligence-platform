"""Heading-aware Markdown chunker for the policy corpus.

* Title = front-matter ``title:`` or the first ``# H1`` (else the file stem).
* Sections are split at ``##`` / ``###`` headings (``###`` sections are named ``"H2 > H3"``); text
  before the first ``##`` becomes the ``"Overview"`` section.
* Leading section numbering (``"2. Detection Indicators"``) is kept in ``section`` but dropped
  from the slug, so ids look like ``account_takeover_policy#detection-indicators-0``.
* A section longer than ``chunk_size`` characters is split on paragraph, then line, then sentence
  boundaries (hard cut as a last resort) with ``overlap`` characters carried over.
* Headings inside fenced code blocks are ignored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

__all__ = ["Chunk", "chunk_file", "chunk_markdown", "parse_markdown", "slugify"]

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FRONT_MATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_NUMBERING_RE = re.compile(r"^\s*(?:\d+(?:\.\d+)*\.?|[A-Z]\.)\s+")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    source: str
    title: str
    section: str
    text: str

    def embedding_text(self) -> str:
        """Text that is embedded / BM25-indexed: title and section give the chunk its context."""
        return f"{self.title}\n{self.section}\n{self.text}"


def slugify(value: str) -> str:
    value = _NUMBERING_RE.sub("", value)
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "section"


def parse_markdown(text: str, default_title: str) -> tuple[str, list[tuple[str, str]]]:
    """Return ``(title, [(section_name, body), ...])``; empty bodies are dropped."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    title: str | None = None
    fm = _FRONT_MATTER_RE.match(text)
    if fm:
        for line in fm.group(1).splitlines():
            key, _, value = line.partition(":")
            if key.strip().lower() == "title" and value.strip():
                title = value.strip().strip("'\"")
        text = text[fm.end() :]

    sections: list[tuple[str, list[str]]] = [("Overview", [])]
    h2: str | None = None
    in_code = False
    for line in text.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            in_code = not in_code
            sections[-1][1].append(line)
            continue
        match = None if in_code else _HEADING_RE.match(line)
        if match:
            level, heading = len(match.group(1)), match.group(2).strip()
            if level == 1:
                if title is None:
                    title = heading
                continue
            if level == 2:
                h2 = heading
                sections.append((heading, []))
                continue
            if level == 3:
                sections.append((f"{h2} > {heading}" if h2 else heading, []))
                continue
        sections[-1][1].append(line)

    out = [(name, "\n".join(lines).strip()) for name, lines in sections]
    return title or default_title, [(name, body) for name, body in out if body]


def _split_units(body: str, size: int) -> list[str]:
    """Break ``body`` into units no longer than ``size`` (paragraphs > lines > sentences > hard cut)."""
    units: list[str] = []
    for para in re.split(r"\n\s*\n", body):
        para = para.strip()
        if not para:
            continue
        if len(para) <= size:
            units.append(para)
            continue
        for line in para.split("\n"):
            line = line.strip()
            if len(line) <= size:
                if line:
                    units.append(line)
                continue
            for sentence in _SENTENCE_RE.split(line):
                while len(sentence) > size:
                    units.append(sentence[:size])
                    sentence = sentence[size:]
                if sentence.strip():
                    units.append(sentence.strip())
    return units


def _pack(units: list[str], size: int, overlap: int) -> list[str]:
    chunks: list[str] = []
    current = ""
    for unit in units:
        candidate = f"{current}\n\n{unit}" if current else unit
        if len(candidate) <= size or not current:
            current = candidate
            continue
        chunks.append(current)
        tail = current[-overlap:] if overlap > 0 else ""
        if tail and " " in tail:
            tail = tail[tail.index(" ") + 1 :]  # start the overlap on a word boundary
        current = f"{tail}\n\n{unit}" if tail else unit
        if len(current) > size + overlap:
            current = unit
    if current:
        chunks.append(current)
    return chunks


def chunk_markdown(text: str, source: str, *, chunk_size: int = 900, overlap: int = 120) -> list[Chunk]:
    """Chunk one Markdown document. ``source`` is the file name (e.g. ``"x_policy.md"``)."""
    if overlap >= chunk_size:
        raise ValueError("overlap must be smaller than chunk_size")
    stem = Path(source).stem
    title, sections = parse_markdown(text, default_title=stem.replace("_", " ").title())
    chunks: list[Chunk] = []
    counters: dict[str, int] = {}
    for section, body in sections:
        slug = slugify(section)
        for piece in _pack(_split_units(body, chunk_size), chunk_size, overlap):
            n = counters.get(slug, 0)
            counters[slug] = n + 1
            chunks.append(Chunk(f"{stem}#{slug}-{n}", source, title, section, piece))
    return chunks


def chunk_file(path: Path, *, chunk_size: int = 900, overlap: int = 120) -> list[Chunk]:
    return chunk_markdown(path.read_text(encoding="utf-8"), path.name, chunk_size=chunk_size, overlap=overlap)
