"""Descriptive Persian file names for every generated report (bot + web).

Users only ever see the file name, so it must say what the file is and when it was
made — never an internal key or a user id. Uniqueness comes from a private
timestamped sub-folder (``unique_dir``), so the visible name stays clean.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

_BAD = re.compile(r'[\\/:*?"<>|\r\n\t]+')
_SEP = re.compile(r"[\s_—–\-]+")
_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def fa_digits(value: object) -> str:
    return str(value).translate(_FA_DIGITS)


def safe_part(text: object) -> str:
    """One name segment: no path separators/illegal chars, spaces → «_»."""
    s = _BAD.sub(" ", str(text or "")).strip()
    s = s.replace("(", " ").replace(")", " ").replace("،", " ").replace(",", " ").replace("؛", " ").replace(";", " ")
    return _SEP.sub("_", s).strip("_.")


def jalali_stamp(when: datetime | None = None, *, with_time: bool = False) -> str:
    """«1405-07-19» (or «1405-07-19_0135») in Tehran time."""
    from bot.jalali import format_datetime, tehran_now

    dt = when or tehran_now()
    try:
        label = format_datetime(dt)  # «1405/07/19 01:35»
    except Exception:  # noqa: BLE001
        label = dt.strftime("%Y/%m/%d %H:%M")
    day, _, hm = label.partition(" ")
    out = day.replace("/", "-")
    if with_time and hm:
        out += "_" + hm.replace(":", "")[:4]
    return out


# v1.7.23: Linux limits a file NAME to 255 *bytes*; a Persian letter is 2 bytes in UTF-8,
# so the old «[:180] characters» cut still produced 300+ byte names for long range labels
# (e.g. «از ابتدای سال» + basis note) → OSError 36 «File name too long» (E-4B2D5D / E-9FAD7B).
# Stems are now capped in BYTES, leaving room for «.xlsx»/«.pdf» and suffixes like «_شرکت».
MAX_STEM_BYTES = 150
MAX_NAME_BYTES = 240


def _cut_bytes(text: str, limit: int) -> str:
    """Longest prefix of ``text`` whose UTF-8 form fits in ``limit`` bytes (never splits a letter)."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[: max(0, limit)].decode("utf-8", errors="ignore").rstrip("_.\u200c ")


def fa_stem(*parts: object, when: datetime | None = None, with_time: bool = False, dated: bool = True,
            max_bytes: int = MAX_STEM_BYTES) -> str:
    """``fa_stem("گزارش جامع", "مهر 1405")`` → «گزارش_جامع_مهر_1405_1405-07-19».

    The result is at most ``max_bytes`` UTF-8 bytes; the Jalali date stamp is always kept
    at the end (the descriptive body is shortened instead).
    """
    segs = [safe_part(p) for p in parts if p not in (None, "")]
    body = "_".join(s for s in segs if s)
    stamp = jalali_stamp(when, with_time=with_time) if dated else ""
    room = max_bytes - (len(stamp.encode("utf-8")) + 1 if stamp else 0)
    body = _cut_bytes(body, max(room, 20))
    out = "_".join(x for x in (body, stamp) if x)
    return out or "گزارش"


def fit_name(path: Path | str, max_bytes: int = MAX_NAME_BYTES) -> Path:
    """Same folder, file name shortened (in bytes, suffix kept) so the OS accepts it."""
    p = Path(path)
    name = p.name
    if len(name.encode("utf-8")) <= max_bytes:
        return p
    suffix = "".join(p.suffixes[-1:])
    stem = name[: len(name) - len(suffix)] if suffix else name
    return p.with_name(_cut_bytes(stem, max_bytes - len(suffix.encode("utf-8"))) + suffix)


def unique_dir(base: Path | str, tag: str = "r") -> Path:
    """Private per-report folder so two reports with the same Persian name never clash."""
    d = Path(base) / f"{tag}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}"
    d.mkdir(parents=True, exist_ok=True)
    return d
