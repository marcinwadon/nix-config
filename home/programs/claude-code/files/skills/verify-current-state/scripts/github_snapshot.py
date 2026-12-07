"""Refresh a known GitHub.com pull request list without making changes."""

import argparse
from datetime import datetime, timezone
import json
import re
import subprocess
import sys


QUERY = """
query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      url title state isDraft headRefOid mergedAt closedAt mergeable mergeStateStatus
      author { login }
      baseRefName isCrossRepository
      mergeCommit { oid url authors(first: 25) { totalCount nodes { user { login } } } }
      reviewDecision
      reviewRequests(first: 50) {
        totalCount
        nodes { requestedReviewer { ... on User { login } ... on Team { slug organization { login } } } }
      }
      statusCheckRollup {
        state
        contexts(first: 50) {
          totalCount
          nodes {
            ... on CheckRun {
              name status conclusion detailsUrl isRequired(pullRequestNumber: $number)
            }
            ... on StatusContext {
              context state targetUrl isRequired(pullRequestNumber: $number)
            }
          }
        }
      }
      reviews(last: 100) {
        totalCount
        nodes { author { login } state submittedAt url commit { oid } }
      }
      comments(last: 100) {
        totalCount
        nodes { author { login } updatedAt url }
      }
      reviewThreads(first: 100) {
        totalCount
        nodes {
          isResolved isOutdated
          comments(last: 1) { nodes { author { login } updatedAt url } }
        }
      }
    }
  }
}
"""
PR_REF = re.compile(
    r"(?:https://github\.com/)?([\w.-]+)/([\w.-]+)(?:#|/pull/)([1-9][0-9]*)",
    re.ASCII,
)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_pr(ref):
    owner, repo, number = ref
    try:
        result = subprocess.run(
            [
                "gh", "api", "graphql", "--hostname", "github.com",
                "-f", f"query={QUERY}", "-f", f"owner={owner}", "-f", f"repo={repo}",
                "-F", f"number={number}",
            ],
            capture_output=True, check=True, timeout=30,
        )
        response = json.loads(result.stdout)
        if response.get("errors"):
            return {"error": "GitHub returned GraphQL errors"}
        pr = (response["data"]["repository"] or {}).get("pullRequest")
        if not pr or pr["state"] not in {"OPEN", "CLOSED", "MERGED"} or not pr["headRefOid"]:
            return {"error": "GitHub did not return verifiable PR state and head"}

        incomplete = []
        for field in ("reviews", "comments", "reviewThreads"):
            connection = pr[field]
            if connection is None or connection["totalCount"] != len(connection["nodes"]):
                incomplete.append(field)
        pr["incompleteHistory"] = incomplete
        rollup = pr["statusCheckRollup"]
        merge_commit = pr["mergeCommit"]
        connections = {
            "reviewRequests": pr["reviewRequests"],
            "statusCheckRollup.contexts": rollup["contexts"] if rollup else None,
            "mergeCommit.authors": merge_commit["authors"] if merge_commit else None,
        }
        pr["truncatedFollowUpEvidence"] = [
            name for name, connection in connections.items()
            if connection is not None and connection["totalCount"] != len(connection["nodes"])
        ]
        if pr["reviews"] is not None:
            for review in pr["reviews"]["nodes"]:
                commit = review["commit"]
                review["currentHead"] = None if commit is None else commit["oid"] == pr["headRefOid"]
        return {"pullRequest": pr}
    except FileNotFoundError:
        return {"error": "GitHub CLI (gh) is unavailable"}
    except subprocess.TimeoutExpired:
        return {"error": "GitHub read timed out"}
    except subprocess.CalledProcessError:
        return {"error": "GitHub CLI request failed; check authentication, access, or rate limits"}
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"error": "GitHub returned an unexpected response"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", metavar="PR", nargs="+", help="owner/repo#number or GitHub.com PR URL")
    refs = set()
    for arg in parser.parse_args().pr:
        match = PR_REF.fullmatch(arg)
        if match is None:
            parser.error(f"invalid pull request reference: {arg!r}")
        owner, repo, number = match.groups()
        refs.add((owner.lower(), repo.lower(), number))

    started_at = utc_now()
    rows = []
    counts = dict.fromkeys(("OPEN", "CLOSED", "MERGED", "UNVERIFIED"), 0)
    incomplete = 0
    truncated_follow_up = 0
    for ref in sorted(refs, key=lambda ref: (ref[0], ref[1], int(ref[2]))):
        owner, repo, number = ref
        row = read_pr(ref)
        pr = row.get("pullRequest")
        counts[pr["state"] if pr else "UNVERIFIED"] += 1
        if pr and pr["incompleteHistory"]:
            incomplete += 1
        if pr and pr["truncatedFollowUpEvidence"]:
            truncated_follow_up += 1
        rows.append({
            "reference": f"{owner}/{repo}#{number}",
            "readFinishedAt": utc_now(),
            **row,
        })

    json.dump({
        "source": "GitHub GraphQL",
        "readStartedAt": started_at,
        "readFinishedAt": utc_now(),
        "counts": counts,
        "prsWithIncompleteHistory": incomplete,
        "prsWithTruncatedFollowUpEvidence": truncated_follow_up,
        "rows": rows,
    }, sys.stdout, indent=2)
    print()
    return int(bool(counts["UNVERIFIED"] or incomplete or truncated_follow_up))


if __name__ == "__main__":
    sys.exit(main())
