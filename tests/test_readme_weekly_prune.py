"""The README's weekly section says what ``weekly`` deletes, and when (story 032, task 12.2;
R6.1, R4.6, Q15).

Contract (story.md R6.1, Q15 "the README's release section names ... that ``weekly`` deletes
``.pruned/`` entries beyond the 4 newest"): the section on the weekly release names the real
prune call (``--purge-pruned``), says that ``.pruned/`` entries beyond 4 are deleted, and --
since the cycle moved to ``lab/weekly-lab.sh`` -- that it prunes only after a green run.

The wording is the README's to choose: each check accepts a few phrasings, case-insensitive,
across line breaks.
"""

import re

from tests._checkout import CHECKOUT

WEEKLY_README = CHECKOUT / "README.md"
HEADING = re.compile(r"^(#{1,6})\s+(.*)$")


def weekly_section() -> str:
    """The text of the README section whose heading names the weekly release, whitespace
    collapsed; headings inside fenced code are not headings."""
    lines = WEEKLY_README.read_text(encoding="utf-8").splitlines()
    body: list[str] = []
    level = 0
    fenced = False
    for line in lines:
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        heading = None if fenced else HEADING.match(line)
        if heading and level and len(heading.group(1)) <= level:
            break
        if level:
            body.append(line)
        elif heading and re.search(r"\bweekly release\b", heading.group(2), re.IGNORECASE):
            level = len(heading.group(1))
    assert level, "README.md has no section on the weekly release"
    return " ".join(" ".join(body).split())


def test_readme_weekly_section_names_the_purge_flag() -> None:
    assert "--purge-pruned" in weekly_section(), "the weekly section never names --purge-pruned"


DELETES = re.compile(r"\b(delet\w*|remov\w*|purged?\b|purges\b|erase\w*)", re.IGNORECASE)
FOUR = re.compile(r"\b(4|four)\b", re.IGNORECASE)


def test_readme_weekly_section_says_pruned_entries_beyond_four_are_deleted() -> None:
    text = weekly_section()
    # The flag's own name is not the sentence saying what it does.
    prose = text.replace("--purge-pruned", " ")
    windows = [
        prose[max(0, m.start() - 160) : m.end() + 200] for m in re.finditer(r"\.pruned\b", prose)
    ]
    assert windows, "the weekly section never names .pruned/"
    assert any(DELETES.search(w) and FOUR.search(w) for w in windows), (
        f"the weekly section does not say .pruned/ entries beyond 4 are deleted: {windows}"
    )


GREEN_ONLY_WORDINGS = (
    # "Only after a green run does it run release prune", "prunes only after a green run"
    re.compile(r"\bonly\s+after\s+a\s+(green|successful|passing)\s+run\b", re.IGNORECASE),
    # "A failed week prunes nothing"
    re.compile(r"\bfail\w*\s+(week|run|cycle)\b[^.]{0,40}\bprunes?\s+nothing\b", re.IGNORECASE),
)


def test_readme_weekly_section_says_it_prunes_only_after_a_green_run() -> None:
    text = weekly_section()
    assert any(w.search(text) for w in GREEN_ONLY_WORDINGS), (
        "the weekly section does not say a failed week prunes nothing"
    )
