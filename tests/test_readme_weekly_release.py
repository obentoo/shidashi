"""The README sets up the weekly release cycle (story 032, task 9.2; R6.1, Q15).

Contract (story.md Q15; tasks.md 9.2 Objective "the weekly cycle can be set up from the
README alone"): the README names the weekly cycle (``lab/weekly-lab.sh weekly`` and its
``timer-install``), the unsigned release it makes, its report and its retention;
``shidashi release --help``, ``shidashi release report --help`` and ``shidashi ci --help``
exit 0. Story 032's GitHub runner in the builder VM was retired (the repository is public):
the README must not send anyone to set it up.
"""

import pytest
from typer.testing import CliRunner

from shidashi import cli
from tests._checkout import CHECKOUT

WEEKLY_README = CHECKOUT / "README.md"
help_runner = CliRunner()


@pytest.mark.parametrize(
    "words",
    [
        pytest.param(("lab/weekly-lab.sh weekly",), id="the-weekly-cycle"),
        pytest.param(("lab/weekly-lab.sh timer-install",), id="the-timer"),
        pytest.param(("--unsigned",), id="the-unsigned-release"),
        pytest.param(("release report",), id="the-report"),
        pytest.param(("release prune",), id="the-retention"),
    ],
)
def test_readme_names_what_the_weekly_release_needs(words: tuple[str, ...]) -> None:
    text = WEEKLY_README.read_text(encoding="utf-8")
    for word in words:
        assert word in text, f"README.md does not mention {word!r}"


@pytest.mark.parametrize(
    "retired",
    ["builder.sh weekly", "builder.sh timer-install", "weekly-release.yml", "RUNNER_GROUP_ID"],
)
def test_readme_no_longer_sets_up_the_retired_github_runner(retired: str) -> None:
    assert retired not in WEEKLY_README.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "argv",
    [["release", "--help"], ["release", "report", "--help"], ["ci", "--help"]],
    ids=["release", "release-report", "ci"],
)
def test_readme_commands_have_help_that_exits_0(argv: list[str]) -> None:
    result = help_runner.invoke(cli.app, argv)
    assert result.exit_code == 0, result.output
    assert "Usage" in result.output
