#!/usr/bin/env bash
# UNDO for job mw4-refresh-unstick-20261129 (deploy independent of main, data lands by bot pull request, Infil headings,
# alarm compares the live site and main, strategy timer by pull request). Not run by the job: review, then run by hand.
# Nothing is deleted or reset; data commits after the merge are data only and are kept.
#   1. turns the repository setting "Allow GitHub Actions to create and approve pull requests" back off (it was off before the job)
#   2. opens a PR that reverts the job's merge commit
# Branch protection on main is never touched by this job or by this undo.
# After merging the revert PR the timer clone (~/.local/share/mw4-loadouts/repo) follows main by itself: the strategy timer pulls
# main on every run (a reset would only be undone by that pull, and could discard unpublished notes). To follow at once:
#   git -C ~/.local/share/mw4-loadouts/repo pull --ff-only
# Reverting restores the old workflow, whose "Commit changed data" step is refused by branch protection (GH006) and keeps the
# site stale, and the old Infil parser, which fails every gun; only undo for a bigger reason.
# Backup of the state before this job: git tag pre-refresh-unstick on origin, and proof/mw4-refresh-unstick/actions-permissions-before.json.
set -euo pipefail
REPO=miguels8/mw4-loadouts
MERGE_SHA="12b954831f9c3d73206406e26d6eb78214583206"   # the job's squash-merge commit on main (PR 15)

case "$MERGE_SHA" in *__*) echo "UNDO not filled in: MERGE_SHA unset" >&2; exit 2;; esac

gh api -X PUT "repos/$REPO/actions/permissions/workflow" -f default_workflow_permissions=read -F can_approve_pull_request_reviews=false

work="$(mktemp -d)"
git clone --quiet "https://github.com/$REPO.git" "$work/repo"
cd "$work/repo"
git switch -c undo-refresh-unstick
if [ "$(git rev-list --parents -n1 "$MERGE_SHA" | wc -w)" -gt 2 ]; then
  git revert --no-edit -m 1 "$MERGE_SHA"
else
  git revert --no-edit "$MERGE_SHA"
fi
git push origin undo-refresh-unstick
gh pr create -R "$REPO" --base main --head undo-refresh-unstick \
  --title "Undo: refresh unstick (deploy independent of main, bot data PR, Infil headings, alarm drift check)" \
  --body "Reverts $MERGE_SHA. Restores the old workflow (direct push of data to main, refused by branch protection) and the old Infil parser. Data commits after the merge are data only and are kept."
echo "undone: Actions PR creation turned off, revert PR opened. Merge the revert PR to finish."
