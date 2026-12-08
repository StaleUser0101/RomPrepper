"""Identify explicitly numbered discs without stripping edition metadata."""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

DISC_TAG = re.compile(
    r"(?<!\w)(?:disc|disk|cd)[ ._-]*([0-9]{1,3}|[a-z])(?:\s+of\s+([0-9]{1,3}))?(?!\w)",
    re.I | re.ASCII,
)


def disc_tags(stem):
    return [match for match in DISC_TAG.finditer(stem) if match[1].isdigit()
            or stem[match.end():].lstrip().startswith((")", "]"))
            or not stem[match.end():].strip()]


def _without_tag(stem, match):
    start, end = match.span()
    left, right = stem[:start].rstrip(), stem[end:].lstrip()
    if left.endswith("(") and right.startswith(")") or left.endswith("[") and right.startswith("]"):
        return (left[:-1].rstrip() + " " + right[1:].lstrip()).strip()
    if start == 1 and end == len(stem) - 1 and (stem[0], stem[-1]) in {("(", ")"), ("[", "]")}:
        return ""
    return (left.rstrip(" ._-") + " " + right.lstrip(" ._-")).strip()


def normalized(title):
    return " ".join(unicodedata.normalize("NFC", title).casefold().split())


def disc_identity(stem):
    tags = disc_tags(stem)
    if len(tags) != 1:
        return normalized(stem), None
    tag = tags[0]
    number = (int(tag[1]) or None) if tag[1].isdigit() else None
    return normalized(_without_tag(stem, tag)), number


@dataclass(frozen=True)
class DiscLabel:
    title: str
    number: int | None = None
    total: int | None = None
    issue: str = ""

    @property
    def key(self):
        return normalized(self.title)


def disc_label(root, path, *, game_folder=False):
    stem = path.stem
    folders = path.relative_to(root).parts[:-1]
    if game_folder:
        folders = (root.name, *folders)
    tags = []
    components = (stem, *reversed(folders))
    for index, text in enumerate(components):
        found = disc_tags(text)
        if len(found) > 1:
            title = text
            for tag in reversed(found):
                title = _without_tag(title, tag)
            return DiscLabel(title or stem, issue="Ambiguous disc identifiers")
        if found:
            tags.append((index, _without_tag(text, found[0]), found[0]))
    if not tags:
        return DiscLabel(stem)
    parent_index = tags[-1][0] + 1
    plain_parent = components[parent_index].removesuffix(".m3u") if parent_index < len(components) else ""
    titles = [title.removesuffix(".m3u") for _, title, _ in tags if title]
    title = titles[0] if titles else plain_parent or (stem if not disc_tags(stem) else "")
    if titles and plain_parent and normalized(plain_parent).startswith((normalized(title) + " (",
                                                                       normalized(title) + " [")):
        title = plain_parent
    slots = {int(tag[1]) if tag[1].isdigit() else None for _, _, tag in tags}
    totals = {int(tag[2]) for _, _, tag in tags if tag[2]}
    if (len({normalized(name) for name in titles}) > 1 or len(slots) != 1
            or not next(iter(slots)) or len(totals) > 1 or not normalized(title)):
        return DiscLabel(title or stem, issue="Ambiguous disc name or number")
    return DiscLabel(title, next(iter(slots)), next(iter(totals), None))


def set_issue(labels):
    if any(label.issue for label in labels):
        return next(label.issue for label in labels if label.issue)
    slots = Counter(label.number for label in labels)
    if not slots:
        return "No supported disc images found"
    if None in slots:
        return "Ambiguous mixture of numbered and unnumbered images" if len(slots) > 1 else (
            "Duplicate unnumbered images" if slots[None] > 1 else "")
    if any(count > 1 for count in slots.values()):
        return "Duplicate disc numbers"
    totals = {label.total for label in labels if label.total is not None}
    if len(totals) > 1:
        return "Conflicting declared disc totals"
    total = next(iter(totals), max(slots))
    if (total < 2 and totals != {1}) or set(slots) != set(range(1, total + 1)):
        return "Incomplete disc set"
    return ""
