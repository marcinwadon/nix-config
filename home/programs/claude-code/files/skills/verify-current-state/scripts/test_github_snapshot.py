import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import github_snapshot as snapshot


def response(state="OPEN"):
    return {
        "data": {"repository": {"pullRequest": {
            "state": state,
            "headRefOid": "current",
            "reviewDecision": "REVIEW_REQUIRED",
            "statusCheckRollup": None,
            "reviews": {"totalCount": 3, "nodes": [
                {"state": "APPROVED", "commit": {"oid": "previous"}},
                {"state": "COMMENTED", "commit": None},
                {"state": "CHANGES_REQUESTED", "commit": {"oid": "current"}},
            ]},
            "comments": {"totalCount": 1, "nodes": [
                {"author": {"login": "author"}, "url": "https://github.com/x/y/pull/1#issuecomment-1"},
            ]},
            "reviewThreads": {"totalCount": 0, "nodes": []},
        }}},
    }


def cli_result(payload):
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=json.dumps(payload).encode())


class GitHubSnapshotTests(unittest.TestCase):
    def run_snapshot(self, args, results):
        output = io.StringIO()
        with (
            patch("sys.argv", ["github_snapshot.py", *args]),
            patch.object(snapshot.subprocess, "run", side_effect=results) as run,
            redirect_stdout(output),
        ):
            status = snapshot.main()
        return status, json.loads(output.getvalue()), run

    def test_refreshes_each_unique_pr_and_reports_current_state_and_head(self):
        status, report, run = self.run_snapshot(
            ["X/y#1", "https://github.com/x/Y/pull/1", "x/y#2", "x/y#3"],
            [cli_result(response(state)) for state in ("OPEN", "CLOSED", "MERGED")],
        )
        self.assertEqual(status, 0)
        self.assertEqual(report["counts"], {"OPEN": 1, "CLOSED": 1, "MERGED": 1, "UNVERIFIED": 0})
        self.assertEqual(run.call_count, 3)
        self.assertIn("number=3", run.call_args.args[0])
        row = report["rows"][0]
        self.assertLessEqual(report["readStartedAt"], row["readFinishedAt"])
        self.assertLessEqual(row["readFinishedAt"], report["readFinishedAt"])
        pr = row["pullRequest"]
        self.assertEqual([r["currentHead"] for r in pr["reviews"]["nodes"]], [False, None, True])
        self.assertEqual(pr["comments"]["nodes"][0]["author"]["login"], "author")
        self.assertEqual(pr["reviewDecision"], "REVIEW_REQUIRED")
        self.assertIsNone(pr["statusCheckRollup"])

    def test_partial_reads_preserve_coverage_and_never_fill_missing_state(self):
        truncated = response("OPEN")
        truncated["data"]["repository"]["pullRequest"]["comments"]["totalCount"] = 101
        status, report, _ = self.run_snapshot(
            ["x/y#1", "x/y#2", "x/y#3"],
            [
                cli_result(truncated),
                subprocess.CalledProcessError(1, ["gh"], stderr=b"diagnostic"),
                cli_result({"errors": [{"message": "partial data"}], **response("OPEN")}),
            ],
        )
        self.assertEqual(status, 1)
        self.assertEqual(report["counts"], {"OPEN": 1, "CLOSED": 0, "MERGED": 0, "UNVERIFIED": 2})
        self.assertEqual(report["prsWithIncompleteHistory"], 1)
        self.assertEqual(report["rows"][0]["pullRequest"]["incompleteHistory"], ["comments"])
        self.assertNotIn("pullRequest", report["rows"][1])
        self.assertNotIn("pullRequest", report["rows"][2])

    def test_invalid_ref_is_rejected_before_fetching_any_pr(self):
        with (
            patch("sys.argv", ["github_snapshot.py", "x/y#1", "https://elsewhere.test/x/y/pull/2"]),
            patch("sys.stderr", new_callable=io.StringIO),
            patch.object(snapshot.subprocess, "run") as run,
            self.assertRaises(SystemExit) as exc,
        ):
            snapshot.main()
        self.assertEqual(exc.exception.code, 2)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
