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

gh label create "$label" --color d93f0b --description "Opened automatically by the scraper" --force >/dev/null 2>&1 || true
existing=$(gh issue list --label "$label" --state open --search "\"alert:$kind\" in:body" --json number --jq '.[0].number // empty')

if [ "$action" = open ]; then
  title=$3 body_file=$4
  body="$(cat "$body_file")"$'\n\n'"Run: $run_url"$'\n'"$marker"
  if [ -n "$existing" ]; then
    gh issue comment "$existing" --body "Still happening:"$'\n\n'"$body"
  else
    gh issue create --label "$label" --title "$title" --body "$body"
  fi
elif [ "$action" = close ] && [ -n "$existing" ]; then
  gh issue close "$existing" --comment "Healthy again as of $run_url - closing automatically."
fi
