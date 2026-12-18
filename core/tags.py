"""Shared helpers for filename tags."""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

TAG_PATTERN = re.compile(r"(?<!\[)\[([^\[\]]+)\](?!\])")


class TagValidationError(ValueError):
    """Raised when tag text cannot be safely represented in a filename."""


def normalize_tag_values(tags: Iterable[object]) -> list[str]:
    """Trim tag values and drop empty tags."""
    normalized: list[str] = []
    for tag in tags:
        text = str(tag).strip()
        if text:
            normalized.append(text)
    return normalized


def normalize_tags(raw_tags: object) -> list[str]:
    """Normalize a stored tag payload into a list of non-empty strings."""
    if isinstance(raw_tags, list):
        return normalize_tag_values(raw_tags)
    return []


def validate_tag_text(tag: str) -> None:
    """Ensure a tag can be safely serialized as [tag] in a filename."""
    if not tag:
        raise TagValidationError("Tag cannot be empty.")
    if "[" in tag or "]" in tag:
        raise TagValidationError("Tags cannot include square brackets.")


def validate_tags(tags: Iterable[str]) -> None:
    for tag in tags:
        validate_tag_text(tag)


def tag_sort_key(tag: str) -> tuple[str, str]:
    return (tag.casefold(), tag)


def sort_tags(tags: Iterable[object]) -> list[str]:
    """Return unique tags in deterministic, case-insensitive order."""
    return sorted(set(normalize_tag_values(tags)), key=tag_sort_key)


def parse_tags(filename: str) -> list[str]:
    """Parse tags from a filename using square-bracket syntax."""
    return normalize_tag_values(TAG_PATTERN.findall(filename))


def split_filename(path: Path, *, is_directory: bool = False) -> tuple[str, str]:
    """Split a name without mistaking the dot inside a trailing tag for an extension."""
    if is_directory:
        return path.name, ""
    suffix = path.suffix
    if suffix and "]" in suffix:
        dot = len(path.name) - len(suffix)
        if any(match.start() < dot < match.end() for match in TAG_PATTERN.finditer(path.name)):
            return path.name, ""
    return path.stem, suffix


def _strip_tags(name: str) -> str:
    """Remove the same nonempty tags parse_tags recognises, keeping literal text."""
    # Only a matched outer pair makes a tag nested. An unmatched '[' in
    # "report [draft [ok].txt" is literal text, so [ok] remains removable.
    stack = []
    paired = set()
    for index, char in enumerate(name):
        if char == "[":
            stack.append(index)
        elif char == "]" and stack:
            paired.add(stack.pop())

    blocks = []
    cursor = depth = 0
    for match in TAG_PATTERN.finditer(name):
        # Moving an inner tag out of "[chapter [old] final]" would turn
        # the surrounding literal text into a new tag. Keep it in place.
        for index in range(cursor, match.start()):
            if index in paired:
                depth += 1
            elif name[index] == "]" and depth:
                depth -= 1
        cursor = match.end()
        if depth or not match[1].strip():
            continue
        if blocks and not name[blocks[-1][1]:match.start()].strip():
            blocks[-1] = (blocks[-1][0], match.end())
        else:
            blocks.append((match.start(), match.end()))

    # Remove only the separator inserted by build_tagged_filename. The stem
    # itself may begin with spaces or end with spaces before the extension.
    parts = []
    cursor = 0
    for start, end in blocks:
        if start == 0 and name.startswith(" ", end):
            end += 1
        elif start > cursor and name[start-1] == " " and (
            end == len(name) or name[end] in " ."
        ):
            start -= 1
        parts.append(name[cursor:start])
        cursor = end
    return "".join(parts) + name[cursor:]


def build_tagged_filename(path: Path, tags: Iterable[object], tags_at_start: bool, *, is_directory: bool = False) -> str:
    """Build a filename by replacing existing bracket tags with updated tags."""
    normalized_tags = sort_tags(tags)
    validate_tags(normalized_tags)

    # Strip tags before finding the extension, so a dot in a tag is never a separator.
    untagged = _strip_tags(path.name)
    retained = set(parse_tags(untagged))
    if not retained.issubset(normalized_tags):
        raise TagValidationError("Cannot remove a nested tag safely. Rename the item first.")
    name = untagged
    suffix = split_filename(Path(name), is_directory=is_directory)[1]
    if not is_directory and name == path.suffix and path.stem.endswith("]"):
        # "[a] [b].txt" has an extension, but "[a] .env" is a tagged dotfile.
        suffix = path.suffix
    stem = name.removesuffix(suffix) or "untitled"
    tag_text = "".join(f"[{tag}]" for tag in normalized_tags if tag not in retained)
    if not tag_text:
        return f"{stem}{suffix}"
    if tags_at_start:
        return f"{tag_text} {stem}{suffix}"
    return f"{stem} {tag_text}{suffix}"
