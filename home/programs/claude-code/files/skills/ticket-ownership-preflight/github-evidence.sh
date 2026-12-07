#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 2 ]] || [[ ! $1 =~ ^[[:alnum:]_-]+/[[:alnum:]_.-]+$ || ! $2 =~ ^[1-9][0-9]*$ ]]; then
  echo 'Usage: bash github-evidence.sh OWNER/REPO ISSUE_NUMBER' >&2
  exit 2
fi

repo=$1
number=$2
issue=$(gh api "repos/$repo/issues/$number")
if ! printf '%s\n' "$issue" | jq -e --argjson number "$number" \
  '.number == $number and (.state | type == "string")
   and (.assignees | type == "array") and (has("pull_request") | not)' >/dev/null; then
  echo 'Expected a GitHub issue with current state and assignees' >&2
  exit 1
fi

timeline=$(gh api "repos/$repo/issues/$number/timeline?per_page=100" --paginate --slurp)
linked=$(gh api graphql --paginate --slurp \
  -f owner="${repo%/*}" -f repo="${repo#*/}" -F number="$number" -f query='
  query($owner: String!, $repo: String!, $number: Int!, $endCursor: String) {
    repository(owner: $owner, name: $repo) {
      issue(number: $number) {
        closedByPullRequestsReferences(first: 100, after: $endCursor, includeClosedPrs: false) {
          nodes { url title state isDraft author { login } }
          pageInfo { hasNextPage endCursor }
        }
      }
    }
  }')

printf '%s\n' "$issue" "$timeline" "$linked" | jq -se '
  .[0] as $issue | .[1] as $timeline | .[2] as $linked
  | if ($timeline | type != "array" or length == 0 or any(.[]; type != "array"))
       or ($linked | type != "array" or length == 0
           or any(.[]; (.data.repository.issue.closedByPullRequestsReferences.nodes | type != "array")))
    then error("Incomplete GitHub ownership evidence")
    else {
      issue: ($issue | {url: .html_url, title, body, state, updated_at,
                       assignees: [.assignees[].login], labels: [.labels[].name]}),
      comments: [$timeline[][] | select(.event == "commented")
                 | {url: .html_url, author: .user.login, body, created_at, updated_at}],
      cross_referenced_pull_requests: [
        $timeline[][] | select(.event == "cross-referenced")
        | .source.issue | select(.pull_request != null)
        | {url: .html_url, title, state} ],
      linked_pull_requests: [$linked[].data.repository.issue.closedByPullRequestsReferences.nodes[]
                             | {url, title, state, draft: .isDraft, author: .author.login}]
    } end'
