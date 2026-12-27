"""Flatten agent replies for Chinese speech synthesis."""

# Adapted from hermes-satellite, Copyright (c) 2026 Duane Pinkerton (MIT).
# https://github.com/duaneoca/hermes-satellite/blob/c97cf5b479c872c908a9f4e60d78b901fe24a5db/src/hermes_satellite/core/speech_text.py
# Full terms in hermes-satellite-LICENSE.txt. HeyBox omits code and reasoning,
# limits link parsing, handles Chinese lists and caps each spoken reply.

from __future__ import annotations

import re

_REASONING = re.compile(r"<\s*(?:(/)\s*)?(?:think(?:ing)?|analysis|reasoning)\b[^<>]*>", re.I)
_CODE_BLOCK = re.compile(r"```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)", re.DOTALL)
_INLINE_CODE = re.compile(r"`([^`\n]*)`")
# Exclude other link openers from both spans, even for malformed markdown.
_LINK = re.compile(r"!?\[([^\[\]\n]*)\]\((?:[^\[\]()\n]++|\([^\[\]()\n]*\))*\)")
_URL = re.compile(r"<?(?:https?://|www\.)[^\s<>，。！？、；：）】》]+>?", re.I)
_BOLD = re.compile(r"\*\*([^*]+)\*\*|__([^_]+)__")
_ITALIC = re.compile(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])|(?<![\w_])_([^_\n]+)_(?![\w_])")
_HEADER = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+", re.MULTILINE)
_BLOCKQUOTE = re.compile(r"^[ \t]*>[ \t]?", re.MULTILINE)
_NUMBER = r"(?:\d{1,3}|[一二三四五六七八九十]{1,3})"
_BULLET = re.compile(
    rf"^[ \t]*(?:[-*•+][ \t]+|{_NUMBER}[、)）]|{_NUMBER}[.．](?!\d)|[(（]{_NUMBER}[)）])[ \t]*"
)
_EMOJI = re.compile(
    "["
    "\U0001f000-\U0001faff"  # symbols, pictographs, emoticons
    "←-⇿"          # arrows
    "⌀-➿"          # misc technical .. dingbats
    "⬀-⯿"
    "️"                 # variation selector
    "]+"
)
_WHITESPACE = re.compile(r"[ \t]+")

_SENTENCE_END = tuple(".!?:;,。！？：；，…")
_LIMIT = 160


def _without_reasoning(text: str) -> str:
    """Discard nested or unfinished private spans, including a leading orphan tail."""
    parts = []
    depth = start = 0
    for tag in _REASONING.finditer(text):
        if tag[1]:
            if depth:
                depth -= 1
            start = tag.end()
        else:
            if not depth:
                parts.append(text[start:tag.start()])
            depth += 1
    if not depth:
        parts.append(text[start:])
    return "".join(parts)


def make_speakable(text: str) -> str:
    """Flatten markdown-ish agent output into plain prose for TTS."""
    if not text:
        return ""

    text = _without_reasoning(text)
    text = _CODE_BLOCK.sub("\n", text)
    text = _INLINE_CODE.sub(r"\1", text)
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("", text)
    text = _BOLD.sub(lambda m: m.group(1) or m.group(2), text)
    text = _ITALIC.sub(lambda m: m.group(1) or m.group(2), text)
    text = _BLOCKQUOTE.sub("", text)
    text = _EMOJI.sub("", text)

    # Flatten list items into sentences: strip the marker and make sure each
    # item ends like a sentence so items don't run together when joined.
    lines = []
    for line in text.splitlines():
        stripped = _BULLET.sub("", _HEADER.sub("", line))
        marked = stripped != line
        stripped = re.sub(r"[|*#`]+", " ", stripped).strip()
        if not any(c.isalnum() for c in stripped):
            continue
        if marked and not stripped.endswith(_SENTENCE_END):
            stripped += "。" if re.search(r"[\u3400-\u9fff]", stripped) else "."
        lines.append(stripped)
    text = _WHITESPACE.sub(" ", " ".join(lines))
    text = re.sub(r" (?=[。！？：；，、])|(?<=[。！？：；，、]) (?=[\u3400-\u9fff0-9])", "", text)
    if len(text) <= _LIMIT:
        return text

    # Keep whole sentences when possible. Never extend a truncated reply past the cap.
    prefix = text[:_LIMIT]
    ends = list(re.finditer(r"[。！？!?…]|\.(?=\s)", prefix))
    if ends:
        return prefix[:ends[-1].end()]
    return prefix[:-1].rstrip("，、；：,;: ") + "…"
