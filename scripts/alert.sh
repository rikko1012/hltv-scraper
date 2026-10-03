#!/usr/bin/env bash
# Keep one open GitHub issue per alert kind, labelled "scraper-alert".
#   alert.sh open  <kind> <title> <body-file>   open it, or comment on the open one
#   alert.sh close <kind>                       close it with a note (when healthy again)
# Needs GH_TOKEN and GITHUB_REPOSITORY (both set inside GitHub Actions).
set -euo pipefail
action=$1 kind=$2
label="scraper-alert"
marker="<!-- alert:$kind -->"
run_url="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID:-0}"

# GitHub's API has brief outages (HTTP 502/503/504): retry before giving up.
gh_retry() {
  local out i
  for i in 1 2 3 4; do
    if out=$(gh "$@"); then
      [ -n "$out" ] && printf '%s\n' "$out"
      return 0
    fi
    [ "$i" -lt 4 ] && sleep $((i * 15))
  done
  return 1
}

gh label create "$label" --color d93f0b --description "Opened automatically by the scraper" --force >/dev/null 2>&1 || true
if ! existing=$(gh_retry issue list --label "$label" --state open --search "\"alert:$kind\" in:body" --json number --jq '.[0].number // empty'); then
  if [ "$action" = close ]; then  # housekeeping only: the next healthy run closes it
    echo "::warning::GitHub API unavailable - could not check the $kind alert; the next run will."
    exit 0
  fi
  exit 1
fi

if [ "$action" = open ]; then
  title=$3 body_file=$4
  body="$(cat "$body_file")"$'\n\n'"Run: $run_url"$'\n'"$marker"
  if [ -n "$existing" ]; then
    gh_retry issue comment "$existing" --body "Still happening:"$'\n\n'"$body"
  else
    gh_retry issue create --label "$label" --title "$title" --body "$body"
  fi
elif [ "$action" = close ] && [ -n "$existing" ]; then
  gh_retry issue close "$existing" --comment "Healthy again as of $run_url - closing automatically." \
    || echo "::warning::GitHub API unavailable - could not close the $kind alert; the next run will."
fi
