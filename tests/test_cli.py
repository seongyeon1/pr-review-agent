from unittest import mock

import pytest

from pr_review_agent import cli


@pytest.mark.parametrize("cmd", [["replay", "x.json"], ["replay-all"]])
def test_replay_defaults_are_not_changed_by_review(cmd):
    with mock.patch.object(cli, "run_scenario") as run, mock.patch.object(cli, "_summary", return_value=""), \
            mock.patch.object(cli.Path, "glob", return_value=["x.json"]):
        cli.main(cmd)
    _, decision, _, out, _ = run.call_args.args
    assert (decision, out) == ("scenario", "runs")


def test_review_keeps_its_own_defaults():
    with mock.patch.object(cli, "run_review") as review:
        cli.main(["review", "o/r#1"])
    args = review.call_args.args[0]
    assert (args.decision, args.out) == ("ask", "runs/github")
