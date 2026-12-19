#!/bin/bash
# GTNH-Status-Checker: deploy the newest code (or roll back) on the server.
#
# Usage:
#   sudo gtnh-deploy                 pull the newest commit of the branch, install packages, restart, health check
#   sudo gtnh-deploy --rollback      go back one step in the history of deployed commits (repeat to go further back)
#   sudo gtnh-deploy <commit>        deploy one specific commit (full or short hash)
#
# If the new version does not become healthy, this script puts the previous code AND the previous package
# versions back by itself, restarts, checks again, and exits with an error.
# Other branch:  sudo env BRANCH=my-branch gtnh-deploy   (sudo drops environment variables). The branch is
#                remembered in /var/lib/gtnh-deploy/branch after a successful deploy of it.
# (gtnh-deploy is a copy of this script; it is the same as  sudo bash /opt/gtnh/deploy/oracle/deploy.sh)
set -euo pipefail

APP_DIR="/opt/gtnh"
VENV_DIR="/opt/gtnh-venv"
STATE_DIR="/var/lib/gtnh-deploy"
# setup.sh records the service user (gtnh-api on a shared machine); without that file use the owner of the code directory.
APP_USER="$(cat "$STATE_DIR/app_user" 2>/dev/null || stat -c %U "$APP_DIR" 2>/dev/null || echo gtnh)"
HISTORY="$STATE_DIR/history"          # one commit hash per line, oldest first; the last line is what runs now
FREEZE_BEFORE="$STATE_DIR/freeze.before"   # pip freeze taken before this run changes anything
HEALTH_URL="http://127.0.0.1:8000/summary"
INSTALLED="/usr/local/sbin/gtnh-deploy"

die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "Run with sudo:  sudo gtnh-deploy"
[ -d "$APP_DIR/.git" ] || die "$APP_DIR is not set up yet. Run setup.sh first."

mkdir -p "$STATE_DIR"
# One deploy (or setup) at a time.
exec 9>"$STATE_DIR/lock"
flock -n 9 || die "Another deploy or setup is running right now. Wait for it to finish."

STORED_BRANCH="$(cat "$STATE_DIR/branch" 2>/dev/null || echo main)"
BRANCH="${BRANCH:-$STORED_BRANCH}"

as_app() { runuser -u "$APP_USER" -- env HOME="$APP_DIR" "$@"; }
git_app() { as_app git -C "$APP_DIR" "$@"; }
short() { git_app rev-parse --short "$1" 2>/dev/null || printf '%s' "$1"; }

touch "$HISTORY"
before="$(git_app rev-parse HEAD)"
before_branch="$(git_app symbolic-ref -q --short HEAD || true)"
# The commit running now is the last entry of the history (add it if something else moved the code).
if [ "$(tail -n 1 "$HISTORY")" != "$before" ]; then
    printf '%s\n' "$before" >> "$HISTORY"
fi

# Remember exactly which packages are installed now. Used to put the venv back if this run goes wrong,
# and kept per commit so a later --rollback can restore the package set that belonged to that commit.
as_app "$VENV_DIR/bin/pip" freeze > "$FREEZE_BEFORE" || die "Could not list the installed packages (pip freeze). Nothing was changed."
[ -s "$STATE_DIR/freeze.$before" ] || cp "$FREEZE_BEFORE" "$STATE_DIR/freeze.$before"

# Put the working copy back exactly as it was when this script started. Returns non-zero if git fails.
restore_code() {
    if [ -n "$before_branch" ]; then
        git_app checkout -f -B "$before_branch" "$before" >/dev/null
    else
        git_app checkout -f --detach "$before" >/dev/null
    fi
}
# Put the packages back to the list saved above (a package added by the new version stays installed, which is harmless).
restore_venv() {
    as_app "$VENV_DIR/bin/pip" install --no-cache-dir -r "$FREEZE_BEFORE" >/dev/null
}

# Sets $code to the last HTTP status seen; returns 0 once /summary answers 200.
wait_healthy() {
    code=""
    local _
    for _ in $(seq 1 30); do
        code="$(curl -s -o /dev/null -w '%{http_code}' "$HEALTH_URL" || true)"
        if [ "$code" = "200" ]; then return 0; fi
        sleep 1
    done
    return 1
}

mode="tip"
change_code() {
    case "${1:-}" in
        "")
            mode="tip"
            if [ "$BRANCH" != "$STORED_BRANCH" ]; then
                echo "NOTE: the deploy branch changes from '$STORED_BRANCH' to '$BRANCH' (it is remembered after a successful deploy)." >&2
            fi
            git_app fetch --prune origin || return 1
            git_app checkout "$BRANCH" || return 1
            git_app merge --ff-only "origin/$BRANCH" || return 1
            ;;
        --rollback)
            mode="rollback"
            [ "$(wc -l < "$HISTORY")" -ge 2 ] || { echo "Nothing to roll back to: the history has only one commit." >&2; return 1; }
            target="$(tail -n 2 "$HISTORY" | head -n 1)"
            git_app checkout --detach "$target" || return 1
            ;;
        -*)
            echo "Unknown option '$1'. Use no argument, --rollback, or a commit hash." >&2
            return 1
            ;;
        *)
            mode="hash"
            git_app fetch --prune origin || return 1
            git_app checkout --detach "$1" || return 1
            ;;
    esac
}

if ! change_code "${1:-}"; then
    restore_code || echo "WARNING: could not restore the previous code either; check 'git -C $APP_DIR status'." >&2
    die "Could not change the code (message above). Still on $(short "$before")."
fi
after="$(git_app rev-parse HEAD)"

if [ "$before" = "$after" ]; then
    echo "Code is already at $(short "$after")."
else
    echo "Code: $(short "$before") -> $(short "$after")"
fi

# Packages: for a rollback, the package set saved when that commit was deployed (if there is one); otherwise requirements.txt.
if [ "$mode" = "rollback" ] && [ -s "$STATE_DIR/freeze.$after" ]; then
    install_file="$STATE_DIR/freeze.$after"
else
    install_file="$APP_DIR/requirements.txt"
fi
if ! as_app "$VENV_DIR/bin/pip" install --no-cache-dir -r "$install_file"; then
    restore_ok=1
    restore_code || restore_ok=0
    restore_venv || restore_ok=0
    if [ "$restore_ok" -eq 1 ]; then
        die "pip install failed. The code and the packages were put back to what they were ($(short "$before")). The service was not restarted."
    fi
    die "pip install failed AND putting things back failed too. Run:  sudo gtnh-deploy $before   and read the messages above."
fi

systemctl restart gtnh || true
echo "Waiting for the API to answer..."
if ! wait_healthy; then
    echo "HEALTH CHECK FAILED (last status: ${code:-none})." >&2
    restore_ok=1
    if [ "$before" != "$after" ]; then
        echo "Rolling back automatically to $(short "$before") (code and packages)..." >&2
        restore_code || restore_ok=0
    else
        # The commit did not change, but pip may have installed newer packages (requirements.txt has no versions).
        echo "The code did not change; putting the packages back to the list saved before this run..." >&2
    fi
    restore_venv || restore_ok=0
    systemctl restart gtnh || true
    if [ "$restore_ok" -ne 1 ]; then
        echo "ROLLBACK FAILED: the previous code or packages could not be put back (see the messages above). The server may be running a broken version." >&2
        echo "Try:   sudo gtnh-deploy $before" >&2
    elif wait_healthy; then
        if [ "$before" != "$after" ]; then
            echo "Rolled back: the previous version ($(short "$before")) is running again and answers 200. The new version was NOT deployed." >&2
        else
            echo "The code was unchanged ($(short "$before")); the packages were put back to the saved list and the API answers 200 again." >&2
        fi
    else
        if [ "$before" != "$after" ]; then
            echo "Rolled back to $(short "$before"), but it does not answer either (status: ${code:-none})." >&2
        else
            echo "The code was unchanged ($(short "$before")) and the packages were put back, but the API still does not answer (status: ${code:-none}): the problem is not the packages." >&2
        fi
    fi
    echo "Look at the log:   sudo journalctl -u gtnh -n 80 --no-pager" >&2
    exit 1
fi

# Success: record it. A rollback removes the commit it left, so a second --rollback goes one further back
# instead of returning to the bad commit.
if [ "$mode" = "rollback" ]; then
    head -n -1 "$HISTORY" > "$HISTORY.new" && mv "$HISTORY.new" "$HISTORY"
elif [ "$(tail -n 1 "$HISTORY")" != "$after" ]; then
    printf '%s\n' "$after" >> "$HISTORY"
fi
as_app "$VENV_DIR/bin/pip" freeze > "$STATE_DIR/freeze.$after" || echo "WARNING: could not save the package list for $(short "$after")." >&2
if [ "$mode" = "tip" ] && [ "$BRANCH" != "$STORED_BRANCH" ]; then
    printf '%s\n' "$BRANCH" > "$STATE_DIR/branch"
    echo "Deploy branch is now '$BRANCH'."
fi

# Keep the installed copy of this script in step with the repo, but only after a deploy of the branch tip (not of one
# chosen commit, which may be an old version of this script). Write a new file and rename it, so the copy running
# right now is not overwritten while bash is still reading it.
src="$APP_DIR/deploy/oracle/deploy.sh"
if [ "$mode" = "tip" ] && [ -f "$src" ] && ! cmp -s "$src" "$INSTALLED"; then
    tmp="$(mktemp "$INSTALLED.XXXXXX")"
    cp "$src" "$tmp" && chmod 755 "$tmp" && mv -f "$tmp" "$INSTALLED"
    echo "Updated $INSTALLED from the repo."
fi

echo
echo "Health check OK (GET /summary returned 200)."
echo "Running commit: $(git_app log -1 --format='%H %s')"
