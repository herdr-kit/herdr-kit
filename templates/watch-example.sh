#!/bin/sh
# Example watch script for herdr-kit: prints the open pull requests of one repository with their check states.
# Use it as: command = ["~/bin/watch-prs.sh", "owner/repo"]   (the watch environment is minimal: pass the repository
# as an argument; `gh` finds its login in its own config). It exits non-zero when `gh` fails, so the watch goes blind
# instead of reporting an empty list. Do not print secrets: the output goes into the agent's prompt.
set -eu
repo="${1:?usage: watch-prs.sh owner/repo}"
gh pr list --repo "$repo" --state open --limit 50 --json number,title,statusCheckRollup --jq '
  if length == 0 then "no open pull requests" else
  .[] | "#\(.number) \(.title): " +
    (if (.statusCheckRollup | length) == 0 then "no checks"
     elif any(.statusCheckRollup[]; (.conclusion // .state // "")
              | test("FAILURE|ERROR|CANCELLED|TIMED_OUT|ACTION_REQUIRED|STARTUP_FAILURE")) then "failing"
     elif any(.statusCheckRollup[]; ((.status // "") | test("QUEUED|IN_PROGRESS|PENDING|WAITING"))
              or ((.state // "") | test("PENDING|EXPECTED"))) then "running"
     else "passing" end)
  end'
