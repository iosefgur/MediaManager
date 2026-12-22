"""Event tags from folder names (pure functions).

A folder below `Year` (or `Year/Month`) with a name that says something becomes an event tag for
every photo in it and below it. The name is cleaned: directional marks removed, Unicode composed
(NFC), a leading date removed (`2015-07-12 Eilat trip` gives `Eilat trip`). Names that are only a
number or a date, month folders, `[Originals]` and camera folders (DCIM, 100CANON ...) say nothing.
"""

from __future__ import annotations

import re
import unicodedata

from .paths import is_originals_dir, year_index

MAX_TAG_LENGTH = 100

# Bidirectional marks that Hebrew folder names often carry: LRM, RLM, ALM, embeddings, isolates.
_MARKS = re.compile("[‎‏؜‪-‮⁦-⁩]")
_SEPARATORS = "\\s_\\-–—.,:/־"  # includes the Hebrew maqaf
_LEADING_SEPARATORS = re.compile(f"^[{_SEPARATORS}]+")

# Longest forms first. Each must be followed by something that is not a digit.
_DATE_PREFIXES = [
    re.compile(r"\d{4}[-_. /]\d{1,2}[-_. /]\d{1,2}(?!\d)"),  # 2015-07-12
    re.compile(r"\d{1,2}[-_. /]\d{1,2}[-_. /]\d{4}(?!\d)"),  # 12.07.2015
    re.compile(r"\d{1,2}\.\d{1,2}\.\d{2}(?!\d)"),  # 12.07.15
    re.compile(r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?!\d)"),  # 20150712
    re.compile(r"\d{4}[-_. /]\d{1,2}(?!\d)"),  # 2015-07
    re.compile(r"(?:19|20)\d{2}(?!\d)"),  # 2015
]

_MONTHS = {
    *"january february march april may june july august september october november december".split(),
    *"jan feb mar apr jun jul aug sep sept oct nov dec".split(),
    *"ינואר פברואר מרץ מרס אפריל מאי יוני יולי אוגוסט ספטמבר אוקטובר נובמבר דצמבר".split(),
}
_NUMBERED_MONTH = re.compile(r"^\d{1,2}[\s_.\-]+(\S+)$")

_GENERIC_NAMES = {
    "dcim", "misc", "camera", "camera roll", "photos", "pictures", "new folder", "untitled folder",
}  # fmt: skip
_CAMERA_FOLDER = re.compile(r"^(?:\d{3}[a-z_][a-z0-9_]{3,6}|img_?\d+|pict\d+|\d{3}_\d{4})$", re.IGNORECASE)
_NEW_FOLDER_COPY = re.compile(r"^(?:new folder|untitled folder)(?: \(\d+\))?$", re.IGNORECASE)


def clean_name(name: str) -> str:
    """NFC, no directional marks, single spaces."""
    name = unicodedata.normalize("NFC", _MARKS.sub("", name))
    return re.sub(r"\s+", " ", name).strip()


def strip_date_prefix(name: str) -> str:
    """Remove leading dates (also ranges such as `2015-07-12 - 2015-07-14 Trip`) and separators."""
    name = _LEADING_SEPARATORS.sub("", name)
    while True:
        for pattern in _DATE_PREFIXES:
            m = pattern.match(name)
            if m:
                name = _LEADING_SEPARATORS.sub("", name[m.end() :])
                break
        else:
            return re.sub(f"[{_SEPARATORS}]+$", "", name)


def _is_month_folder(name: str) -> bool:
    key = name.casefold()
    if key in _MONTHS:
        return True
    m = _NUMBERED_MONTH.match(key)
    return bool(m and m.group(1) in _MONTHS)


_LEADING_DAY = re.compile(r"^(?:[12]\d|3[01]|0?[1-9])[\s_.\-]+(?=\S)")
_NUMERIC_MONTH = re.compile(r"^(?:\d{4}[-_. /])?(?:0?[1-9]|1[0-2])$")


def is_month_component(name: str) -> bool:
    """A folder that stands for a month: `05`, `2015-07`, `May`, `05 - May`, Hebrew month names."""
    cleaned = clean_name(name)
    return bool(_NUMERIC_MONTH.match(cleaned)) or _is_month_folder(cleaned)


def event_name_of_folder(
    name: str, *, directly_under_year: bool = False, directly_under_month: bool = False
) -> str | None:
    """The event tag name a single folder name stands for, or None if it says nothing."""
    if is_originals_dir(name):
        return None
    cleaned = clean_name(name)
    if directly_under_year and _is_month_folder(cleaned):
        return None
    stripped = strip_date_prefix(cleaned)
    if directly_under_month:  # `07/12 Eilat`: the day number is not part of the name
        stripped = _LEADING_DAY.sub("", stripped)
    if not any(ch.isalpha() for ch in stripped):  # only numbers, dates and punctuation
        return None
    key = stripped.casefold()
    if key in _GENERIC_NAMES or _CAMERA_FOLDER.match(stripped) or _NEW_FOLDER_COPY.match(stripped):
        return None
    return stripped[:MAX_TAG_LENGTH].strip() or None


def event_name_for_path(relative_path: str) -> str | None:
    """Event of a file path (relative to its source): the first folder below the year (skipping
    month, day and camera folders) that has a meaningful name.

    The year is the first folder named with four digits; folders above it say nothing. A path without
    a year folder (a source that holds everything) has no year level: its folders count from the top,
    and a month name at the top is skipped like one below a year. In a source of year folders the
    year is always the first folder, so the result is the same as when the rule was only for them.
    """
    folders = relative_path.split("/")[:-1]  # drop the file name
    yi = year_index(folders)
    start = 0 if yi is None else yi + 1
    folders = folders[start:]
    for i, folder in enumerate(folders):
        if is_originals_dir(folder):
            break  # `[Originals]` and everything below it is hidden: it never names an event
        name = event_name_of_folder(
            folder,
            directly_under_year=(i == 0),
            directly_under_month=(i == 1 and is_month_component(folders[0])),
        )
        if name:
            return name
    return None
