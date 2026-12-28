"""Unicode-aware removal of OCR text already present in native PDF text."""

from __future__ import annotations

import re
import unicodedata


def _normalise_text(value: str) -> str:
    normalised = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(
        character
        for character in normalised
        if character.isalnum() or unicodedata.category(character).startswith("M")
    )


def _tokens(value: str) -> list[str]:
    normalised = unicodedata.normalize("NFKC", str(value or "")).casefold()
    tokens: list[str] = []
    current: list[str] = []
    for character in normalised:
        if character.isalnum() or unicodedata.category(character).startswith("M"):
            current.append(character)
        elif current:
            tokens.append("".join(current))
            current = []
    if current:
        tokens.append("".join(current))
    return tokens


def _one_character_ocr_error(left: str, right: str) -> bool:
    if min(len(left), len(right)) < 6 or abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) == 1

    shorter, longer = (left, right) if len(left) < len(right) else (right, left)
    short_index = long_index = 0
    skipped = False
    while short_index < len(shorter) and long_index < len(longer):
        if shorter[short_index] == longer[long_index]:
            short_index += 1
            long_index += 1
        elif skipped:
            return False
        else:
            skipped = True
            long_index += 1
    if short_index != len(shorter):
        return False
    return skipped or long_index == len(longer) - 1


def _fragment_matches_native(
    candidate: str,
    native_normalised: str,
    native_tokens: list[str],
) -> bool:
    candidate_normalised = _normalise_text(candidate)
    if not candidate_normalised:
        return False
    if candidate_normalised in native_normalised:
        return True

    candidate_tokens = _tokens(candidate)
    if len(candidate_tokens) < 3:
        return False

    native_token_set = set(native_tokens)
    anchors = [
        (len(token), index, token)
        for index, token in enumerate(candidate_tokens)
        if len(token) >= 6 and token in native_token_set
    ]
    if not anchors:
        return False

    # Align on the longest unchanged token, then compare one contiguous token
    # window. A loose bag-of-words match would suppress genuinely new wording.
    _length, anchor_index, anchor = max(anchors)
    for native_anchor_index, native_token in enumerate(native_tokens):
        if native_token != anchor:
            continue
        start = native_anchor_index - anchor_index
        end = start + len(candidate_tokens)
        if start < 0 or end > len(native_tokens):
            continue

        differences = 0
        for candidate_token, source_token in zip(
            candidate_tokens, native_tokens[start:end]
        ):
            if candidate_token == source_token:
                continue
            if differences or not _one_character_ocr_error(candidate_token, source_token):
                break
            differences = 1
        else:
            if differences == 1:
                return True
    return False


def deduplicate_ocr_text(native_text: str, recognised_text: str) -> str:
    """Return OCR additions without repeating native text or losing new lines.

    Adjacent OCR boxes are grouped until a sentence/paragraph boundary. This
    allows differently wrapped native and OCR lines to compare as one sentence,
    while retaining new sentences that happen to share an opening phrase.
    """
    native_normalised = _normalise_text(native_text)
    native_tokens = _tokens(native_text)
    native_lines = {
        _normalise_text(line)
        for line in str(native_text or "").splitlines()
        if line.strip()
    }
    lines = [line.strip() for line in str(recognised_text or "").splitlines()]
    groups: list[list[str]] = []
    current_group: list[str] = []
    sentence_end = re.compile(r"""[.!?。！？]+["'’”»›)\]}）】」』]*$""")

    for index, line in enumerate(lines):
        if not line:
            if current_group:
                groups.append(current_group)
                current_group = []
            continue

        current_group.append(line)
        group_tokens = _tokens(" ".join(current_group))
        next_line = next(
            (value for value in lines[index + 1:] if value),
            "",
        )
        next_initial = next(
            (character for character in next_line if character.isalpha()),
            "",
        )
        normalised_line = _normalise_text(line)
        native_heading = (
            len(current_group) == 1
            and normalised_line in native_lines
            and (
                line.isupper()
                or (
                    1 <= len(_tokens(line)) <= 4
                    and next_initial
                    and next_initial.isupper()
                )
            )
        )
        cjk_sentence_end = line.rstrip().endswith(("。", "！", "？"))
        if native_heading or (
            sentence_end.search(line)
            and (len(group_tokens) > 1 or cjk_sentence_end)
        ):
            groups.append(current_group)
            current_group = []

    if current_group:
        groups.append(current_group)

    additions: list[str] = []
    seen: set[str] = set()
    for group in groups:
        candidate = "\n".join(group)
        normalised = _normalise_text(candidate)
        if not normalised or normalised in seen:
            continue
        if native_normalised and _fragment_matches_native(
            candidate, native_normalised, native_tokens
        ):
            continue
        additions.extend(group)
        seen.add(normalised)

    return "\n".join(additions).strip()


__all__ = ["deduplicate_ocr_text"]
