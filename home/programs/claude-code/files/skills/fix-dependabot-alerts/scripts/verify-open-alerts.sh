#!/usr/bin/env bash
set -u

if (( $# == 0 )); then
  echo "Usage: bash verify-open-alerts.sh OWNER/REPO [OWNER/REPO ...]" >&2
  exit 2
fi

for repository in "$@"; do
  if [[ ! $repository =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
    echo "Expected a repository in OWNER/REPO form: $repository" >&2
    exit 2
  fi
done

exit_status=0
for repository in "$@"; do
  observed_at=$(date -u '+%Y-%m-%dT%H:%M:%SZ')
  if pages=$(gh api --paginate --slurp "repos/$repository/dependabot/alerts?state=open&per_page=100") &&
    result=$(jq -cse --arg repository "$repository" --arg observed_at "$observed_at" '
      if length != 1 or (.[0] | type) != "array" then
        error("expected one paginated response")
      elif (.[0] | length == 0 or any(.[]; type != "array")) then
        error("expected Dependabot alert pages")
      else
        (.[0] | add | if any(.[]; .state != "open" or (.number | type) != "number"
                            or (.html_url | type) != "string" or .html_url == "") then
          error("expected open alerts with numbers and URLs")
        else
          unique_by(.number) | map({
            number, url: .html_url, manifest: .dependency.manifest_path
          })
        end) as $alerts
        | {repository: $repository, observed_at: $observed_at,
           open_alert_count: ($alerts | length), alerts: $alerts}
      end
    ' <<< "$pages"); then
    printf '%s\n' "$result"
    if (( exit_status == 0 )) && jq -e '.open_alert_count > 0' <<< "$result" >/dev/null; then
      exit_status=1
    fi
  else
    jq -cn --arg repository "$repository" --arg observed_at "$observed_at" '
      {repository: $repository, observed_at: $observed_at, error: "alerts_unverified"}
    '
    exit_status=2
  fi
done

exit "$exit_status"
