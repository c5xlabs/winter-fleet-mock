"""A host's or runner's own mark — mirrors the rules the real hub judges a reported mark and an uploaded icon by.

An emoji is 1 to 16 code points with no whitespace, control character, surrogate or ASCII letter, an ASCII digit, ``#``
or ``*`` standing only as a keycap's base. An icon is a PNG or WebP by its bytes, at most 32 KiB decoded, named by the
hex SHA-256 of those bytes."""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import unicodedata
from dataclasses import dataclass

_EMOJI_MAX_CODE_POINTS = 16
_ICON_MAX_BYTES = 32 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}")
#: A digit, ``#`` or ``*`` with no keycap after it, an emoji variation selector allowed between them.
_BARE_KEYCAP_BASE = re.compile("[0-9#*](?!\ufe0f?\u20e3)")


@dataclass(frozen=True)
class Mark:
    """A held mark: an emoji, or the digest of an icon the tenant holds."""

    emoji: str | None = None
    icon_digest: str | None = None


class InvalidMark(ValueError):
    """A reported mark breaks a rule; the hub passes over it and keeps the one it holds."""


class InvalidIcon(ValueError):
    """An uploaded icon is not a PNG or WebP of at most 32 KiB."""


def stated_mark(*, emoji: str | None, icon_digest: str | None) -> Mark | None:
    """The mark a report states, ``None`` when both members are; :class:`InvalidMark` for one that breaks a rule."""
    if emoji is None and icon_digest is None:
        return None
    if emoji is not None and icon_digest is not None:
        raise InvalidMark("a mark is an emoji or an icon, not both")
    if icon_digest is not None and _DIGEST.fullmatch(icon_digest) is None:
        raise InvalidMark("icon_digest must be a hex SHA-256 digest")
    if emoji is not None and not _is_emoji(emoji):
        raise InvalidMark("emoji is not one")
    return Mark(emoji, icon_digest)


def _is_emoji(raw: str) -> bool:
    return (
        0 < len(raw) <= _EMOJI_MAX_CODE_POINTS
        and not any(c.isspace() or unicodedata.category(c) in ("Cc", "Cs") or _is_ascii_letter(c) for c in raw)
        and _BARE_KEYCAP_BASE.search(raw) is None
    )


def _is_ascii_letter(char: str) -> bool:
    return char.isascii() and char.isalpha()


def icon_digest(*, media_type: str, data: str) -> str:
    """The digest of the icon the base64 ``data`` holds; :class:`InvalidIcon` for anything else, bytes that are not
    the ``media_type`` stated included."""
    if media_type.strip().lower() == "image/svg+xml":
        raise InvalidIcon("SVG is refused; an icon is PNG or WebP")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise InvalidIcon("data must be base64") from exc
    if len(raw) > _ICON_MAX_BYTES:
        raise InvalidIcon(f"must be at most {_ICON_MAX_BYTES} bytes decoded, got {len(raw)}")
    sniffed = _sniffed(raw)
    if sniffed is None:
        raise InvalidIcon("must be a PNG or WebP image by its bytes")
    if media_type != sniffed:
        raise InvalidIcon(f"its bytes are {sniffed}, not {media_type!r}")
    return hashlib.sha256(raw).hexdigest()


def _sniffed(raw: bytes) -> str | None:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None
