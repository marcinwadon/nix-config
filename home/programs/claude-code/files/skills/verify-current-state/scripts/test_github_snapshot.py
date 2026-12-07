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
            "author": {"login": "contributor"},
            "baseRefName": "main",
            "mergeCommit": None,
            "reviewDecision": "REVIEW_REQUIRED",
            "reviewRequests": {"totalCount": 1, "nodes": [
                {"requestedReviewer": {"login": "reviewer"}},
            ]},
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

    def test_report_keeps_approval_holds_and_other_failures_distinct(self):
        payload = response()
        checks = [
            {"name": "external CI", "status": "COMPLETED", "conclusion": "ACTION_REQUIRED",
             "isRequired": True},
            {"name": "optional test", "status": "COMPLETED", "conclusion": "FAILURE",
             "isRequired": False},
        ]
        payload["data"]["repository"]["pullRequest"]["statusCheckRollup"] = {
            "state": "FAILURE", "contexts": {"totalCount": 2, "nodes": checks},
        }
        status, report, run = self.run_snapshot(["x/y#1"], [cli_result(payload)])
        self.assertEqual(status, 0)
        pr = report["rows"][0]["pullRequest"]
        self.assertEqual(pr["statusCheckRollup"]["contexts"]["nodes"], checks)
        self.assertEqual(pr["reviewRequests"]["nodes"][0]["requestedReviewer"]["login"], "reviewer")
        self.assertIn("isRequired(pullRequestNumber: $number)", run.call_args.args[0][6])

    def test_reports_merge_commit_authors_and_flags_partial_follow_up_evidence(self):
        payload = response("MERGED")
        merge_commit = {"oid": "merged", "url": "https://github.com/x/y/commit/merged",
                        "authors": {"totalCount": 26, "nodes": [{"user": {"login": "contributor"}}]}}
        pr = payload["data"]["repository"]["pullRequest"]
        pr["mergeCommit"] = merge_commit
        pr["reviewRequests"]["totalCount"] = 51
        pr["statusCheckRollup"] = {"state": "SUCCESS", "contexts": {"totalCount": 51, "nodes": []}}
        status, report, _ = self.run_snapshot(["x/y#1"], [cli_result(payload)])
        self.assertEqual(status, 1)
        self.assertEqual(report["prsWithTruncatedFollowUpEvidence"], 1)
        row = report["rows"][0]["pullRequest"]
        self.assertEqual(row["mergeCommit"], merge_commit)
        self.assertEqual(row["truncatedFollowUpEvidence"], [
            "reviewRequests", "statusCheckRollup.contexts", "mergeCommit.authors",
        ])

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
