"""A small, strict Rust lexer for the host-access scan and the anti-cheat gate.

The scanners used to blank comments and strings with regexes and then match names in what was
left. Any disagreement with rustc about where a string or comment ends lets code hide inside one
(`'r#"` is a lifetime and a quote, not a raw string) and, worse, lets the scanner read a real
`include_str!` as the inside of a literal. This lexer follows rustc_lexer (lifetimes against char
literals, raw strings with any number of hashes, byte / C / raw prefixes, nested block comments,
raw identifiers, raw lifetimes) and is strict: when it cannot be sure how rustc would split the
input (an unterminated token, a stray character, a reserved prefix such as `foo"x"`) it raises
`LexError` and the caller rejects the code. Valid Rust never trips it.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

Kind = Literal["ident", "lifetime", "number", "punct", "string", "char", "comment"]

# rustc treats exactly the Unicode Pattern_White_Space characters as whitespace
_WHITESPACE = frozenset("\t\n\v\f\r \x85\u200e\u200f\u2028\u2029")
_PUNCT_CHARS = frozenset("!#$%&()*+,-./:;<=>?@[]^{|}~")
_MULTI = ("..=", "::", "..", "=>", "->", "==", "!=", "<=", ">=", "&&", "||")
_STRING_PREFIX = re.compile(r"(?:br|cr|r)(#*)\"|[bc]\"")
_MAX_HASHES = 255


class LexError(ValueError):
    """The input cannot be split into tokens with certainty; `line` is 1-based."""

    def __init__(self, message: str, line: int) -> None:
        super().__init__(f"{message} (line {line})")
        self.message = message
        self.line = line


@dataclass(frozen=True)
class Token:
    kind: Kind
    start: int
    end: int
    text: str  # ident: NFC-normalised name without any `r#`; literals and comments: the raw source


def _is_id_start(c: str) -> bool:
    return c != "" and (c == "_" or c.isidentifier())


def _is_id_continue(c: str) -> bool:
    return c != "" and ("a" + c).isidentifier()


def lex(code: str, *, strict: bool = True) -> list[Token]:
    """All tokens of `code`, whitespace excluded. Strict mode raises `LexError` on anything dubious;
    lenient mode (for locating spans in output the tool generated itself) turns an unterminated
    token into one that runs to the end of the input and skips stray characters."""
    toks: list[Token] = []
    n = len(code)

    def line_of(pos: int) -> int:
        return code.count("\n", 0, pos) + 1

    def fail(message: str, pos: int) -> int:
        if strict:
            raise LexError(message, line_of(pos))
        return n  # lenient: the broken token swallows the rest

    def emit(kind: Kind, start: int, end: int, text: str | None = None) -> None:
        toks.append(Token(kind, start, end, code[start:end] if text is None else text))

    def quoted(pos: int, quote: str) -> int:
        """End (exclusive) of a `"`/`'` literal body starting after the opener at pos; -1 if none."""
        j = pos
        while j < n:
            c = code[j]
            if c == "\\":
                j += 2
            elif c == quote:
                return j + 1
            elif c == "\n" and quote == "'":
                return -1
            else:
                j += 1
        return -1

    def char_literal(start: int, body: int) -> int:
        """End of a char/byte literal whose body begins at `body`: one char or an escape."""
        if body < n and code[body] == "\\":
            end = quoted(body, "'")
            return end if end != -1 and end - body >= 3 else -1
        if body + 1 < n and code[body] not in "'\n" and code[body + 1] == "'":
            return body + 2
        return -1

    i = 1 if code.startswith("\ufeff") else 0  # rustc drops a leading byte order mark
    while i < n:
        c = code[i]
        if c in _WHITESPACE:
            i += 1
        elif code.startswith("//", i):
            j = code.find("\n", i)
            j = n if j < 0 else j
            emit("comment", i, j)
            i = j
        elif code.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if code.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif code.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            if depth:
                j = fail("unterminated block comment", i)
            emit("comment", i, j)
            i = j
        elif c == '"':
            j = quoted(i + 1, '"')
            if j == -1:
                j = fail("unterminated string literal", i)
            emit("string", i, j)
            i = j
        elif c == "'":
            nxt, after = code[i + 1 : i + 2], code[i + 2 : i + 3]
            if (_is_id_start(nxt) or (nxt.isascii() and nxt.isdecimal())) and after != "'":
                # a lifetime, a raw lifetime (`'r#name`) or a multi-character "char" (rustc: error)
                j = i + 1
                if code.startswith("r#", j) and _is_id_start(code[j + 2 : j + 3]):
                    j += 2
                while j < n and _is_id_continue(code[j]):
                    j += 1
                if code[j : j + 1] == "'":
                    fail("a character literal holds more than one character", i)
                    j += 1  # lenient: it ends at its closing quote, as rustc lexes it
                    emit("char", i, j)
                else:
                    emit("lifetime", i, j)
            else:
                j = char_literal(i, i + 1)
                if j == -1:
                    j = fail("malformed or unterminated character literal", i)
                emit("char", i, j)
            i = j
        elif _is_id_start(c):
            if (m := _STRING_PREFIX.match(code, i)) is not None:
                hashes = len(m.group(1) or "")
                if hashes > _MAX_HASHES:
                    fail("raw string with too many #", i)
                if m.group().endswith('"') and "r" in m.group()[:2]:
                    closing = '"' + "#" * hashes
                    end = code.find(closing, m.end())
                    j = n if end < 0 else end + len(closing)
                    if end < 0:
                        j = fail("unterminated raw string", i)
                else:
                    j = quoted(m.end(), '"')
                    if j == -1:
                        j = fail("unterminated string literal", i)
                emit("string", i, j)
                i = j
            elif code.startswith("b'", i):
                j = char_literal(i, i + 2)
                if j == -1:
                    j = fail("malformed or unterminated byte literal", i)
                emit("char", i, j)
                i = j
            else:
                raw = code.startswith("r#", i) and _is_id_start(code[i + 2 : i + 3])
                j = i + 2 if raw else i
                j0 = j
                while j < n and _is_id_continue(code[j]):
                    j += 1
                if j < n and code[j] in "\"'#":
                    # a reserved prefix (`foo"x"`, `foo#"x"#`, `br#x`): rustc 2021+ refuses it
                    j = fail("reserved prefix before a quote or #", i)
                emit("ident", i, j, unicodedata.normalize("NFC", code[j0:j]))
                i = j
        elif c.isdecimal() and c.isascii():
            j = i
            while j < n and (_is_id_continue(code[j])):
                j += 1
            text = code[i:j]
            hexlike = text[:2].lower() in ("0x", "0b", "0o")
            if code[j : j + 1] == "." and not hexlike:
                after = code[j + 1 : j + 2]
                if after.isdecimal() and after.isascii():
                    j += 1
                    while j < n and _is_id_continue(code[j]):
                        j += 1
                elif after != "." and not _is_id_start(after):
                    j += 1  # `1.` is a float
            text = code[i:j]
            if (
                not hexlike
                and text[-1:] in ("e", "E")
                and code[j : j + 1] in ("+", "-")
                and code[j + 1 : j + 2].isdecimal()
            ):
                j += 1
                while j < n and _is_id_continue(code[j]):
                    j += 1
            emit("number", i, j)
            i = j
        elif c in _PUNCT_CHARS:
            op = next((m for m in _MULTI if code.startswith(m, i)), c)
            emit("punct", i, i + len(op))
            i += len(op)
        else:
            if strict:
                raise LexError(f"unknown start of token {c!r}", line_of(i))
            i += 1
    return toks


def code_tokens(code: str, *, strict: bool = True) -> list[Token]:
    """The tokens that are code: no comments, string or char literals."""
    return [t for t in lex(code, strict=strict) if t.kind not in ("comment", "string", "char")]


def blank_noise(code: str) -> str:
    """`code` with comments and string/char literals replaced by spaces (newlines kept), so every
    offset and line number of what is left is unchanged. Lenient: never raises."""
    out = list(code)
    for t in lex(code, strict=False):
        if t.kind in ("comment", "string", "char"):
            for k in range(t.start, t.end):
                if out[k] != "\n":
                    out[k] = " "
    return "".join(out)
