"""Checks of an LLM summary against the facts it was written from.

They expect facts as lines of the form "- label: value (previous year: value; increased
by value)".
"""

from __future__ import annotations

import re

from .filing_summarizer import quantities

# Words too common in the labels to tell one fact from another.
_COMMON_WORDS = {
    "share", "total", "previ", "repor", "calcu", "compa", "other", "inclu", "exclu",
    "with", "from", "that", "than", "this", "their", "years", "numbe", "about", "whole",
}
_CHANGE = re.compile(r"\b(increased|decreased) by ((?:less than )?[\d,.]*\d(?: (?:crore|lakh))?)")
_UP = re.compile(r"\b(increas|rise|rising|rose|grew|grow|up\b|higher|climb|jump|worsen)", re.I)
_DOWN = re.compile(r"\b(decreas|fall|fell|declin|down\b|lower|reduc|drop|improv)", re.I)
_FROM_TO = re.compile(
    r"\bfrom (?:Rs\. ?)?(\d[\d,]*(?:\.\d+)?(?: (?:crore|lakh))?)[^.;]{0,40}?"
    r" to (?:Rs\. ?)?(\d[\d,]*(?:\.\d+)?(?: (?:crore|lakh))?)", re.I,
)


def _stems(text: str) -> set[str]:
    return {
        word[:5] for word in re.findall(r"[a-z]{4,}", text.casefold())
    } - _COMMON_WORDS


def _is_distinctive(quantity: tuple[float, str]) -> bool:
    value, unit = quantity
    return bool(unit) or value > 100 or not value.is_integer()


def misplaced_numbers(lines: list[str], source: str) -> list[str]:
    """Numbers of one fact that a summary line uses while talking about another.

    A fact is "- label: value ...". A number is checked only if it is distinctive; the
    summary line must then share a word with one of the facts that contain the number.
    For "complaints about X" it must name X.
    """
    owners: dict[tuple[float, str], list[tuple[str, set[str]]]] = {}
    everywhere: set[tuple[float, str]] = set()
    for source_line in source.splitlines():
        if source_line.startswith("- ") and ": " in source_line:
            label = source_line[2:].split(": ", 1)[0]
            subject = label.split(" complaints about ", 1)
            owner = (label, _stems(subject[1] if len(subject) == 2 else source_line))
            for quantity in quantities(source_line):
                owners.setdefault(quantity, []).append(owner)
        else:  # CSV row and headings
            everywhere |= quantities(source_line).keys()
    problems = []
    for line in lines:
        words = _stems(line)
        for quantity, written in quantities(line).items():
            if quantity in everywhere or not _is_distinctive(quantity):
                continue
            facts = owners.get(quantity, [])
            if facts and not any(stems & words for _, stems in facts):
                problems.append(f"{written} belongs to {facts[0][0]!r}")
    return list(dict.fromkeys(problems))


def wrong_directions(lines: list[str], source: str) -> list[str]:
    """Changes described as a rise where the facts give a fall, or the reverse."""
    directions: dict[tuple[float, str], set[str]] = {}
    for direction, size in _CHANGE.findall(source):
        for quantity in quantities(size):
            directions.setdefault(quantity, set()).add(direction)
    # A size that is also some other fact's value says nothing about a direction.
    for quantity in quantities(_CHANGE.sub("", source)):
        directions.pop(quantity, None)
    # (this year, previous year) of every fact that has both
    pairs = {
        (next(iter(quantities(now))), next(iter(quantities(before))))
        for now, before in re.findall(
            r"^- [^\n]*?: ([^\n(]*\d[^\n(]*) \(previous year: ([^;)\n]*\d[^;)\n]*)",
            source, re.MULTILINE,
        )
    }
    problems = []
    for line in lines:
        up, down = bool(_UP.search(line)), bool(_DOWN.search(line))
        for quantity, written in quantities(line).items():
            known = directions.get(quantity, set())
            if not _is_distinctive(quantity) or len(known) != 1 or up == down:
                continue
            if known != {"increased" if up else "decreased"}:
                problems.append(f"{written} is a value that {next(iter(known))}")
        for start, end in _FROM_TO.findall(line):
            first, last = next(iter(quantities(start))), next(iter(quantities(end)))
            if (first, last) in pairs and (last, first) not in pairs:
                problems.append(f"the years are swapped in 'from {start} to {end}'")
    return list(dict.fromkeys(problems))


# Verdicts the model likes to add to a zero or a size, although no fact supports them.
_PRAISE = re.compile(
    r"\b(?:clean|solid|robust|strong(?:er)?|excellent|impressive|healthy)\s+"
    r"(?:\w+\s+){0,2}?(?:governance|record|profile|footing|position|health|commitment|"
    r"integrity|stance|foundation|performance|compliance|culture|practices|controls?)\b",
    re.IGNORECASE,
)


def unsupported_praise(lines: list[str]) -> list[str]:
    return [match.group(0) for line in lines for match in _PRAISE.finditer(line)]


def missing_points(lines: list[str], must_mention: list[dict]) -> list[str]:
    summary = "\n".join(lines).casefold()
    return [
        point["topic"]
        for point in must_mention
        if not any(text.casefold() in summary for text in point["any_of"])
    ]
