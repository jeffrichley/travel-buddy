#!/bin/sh
# The daily `cruise look`: `on [HH:MM]` installs its launchd job, `off` removes it, and
# `run` is what the job runs. macOS only. launchd runs a time missed while asleep on waking.
set -eu

label=local.cruise-look
plist="$HOME/Library/LaunchAgents/$label.plist"
log="$HOME/Library/Logs/cruise-morning-look.log"
repo=$(cd "$(dirname "$0")/.." && pwd)
site=www.vacationstogo.com

remove() {
    launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
    rm -f "$plist"
}

on() {
    case "$1" in
        [01][0-9]:[0-5][0-9] | 2[0-3]:[0-5][0-9]) ;;
        *) echo "time must be HH:MM, e.g. 08:00" >&2; exit 2 ;;
    esac
    for tool in uv terminal-notifier; do
        command -v "$tool" >/dev/null || { echo "$tool is not installed" >&2; exit 2; }
    done
    path="$(dirname "$(command -v uv)"):$(dirname "$(command -v terminal-notifier)"):/usr/bin:/bin:/usr/sbin:/sbin"
    hour=${1%:*} minute=${1#*:}
    remove
    cat >"$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>$label</string>
    <key>ProgramArguments</key>
    <array><string>/bin/sh</string><string>$repo/scripts/morning-look.sh</string><string>run</string></array>
    <key>EnvironmentVariables</key><dict><key>PATH</key><string>$path</string></dict>
    <key>StartCalendarInterval</key>
    <dict><key>Hour</key><integer>${hour#0}</integer><key>Minute</key><integer>${minute#0}</integer></dict>
</dict>
</plist>
PLIST
    plutil -lint -s "$plist"
    launchctl bootstrap "gui/$(id -u)" "$plist"
    echo "cruise look runs daily at $1; log: $log"
}

# A quiet morning means nothing Fired, so a run that fails or is skipped must say so.
tell_failure() {
    code=$?
    [ "$code" -eq 0 ] && return
    why=$(sed 1d "$log" | grep -v '^[[:space:]]*$' | tail -n 1) # line 1 is the date
    terminal-notifier -title "Cruise: this morning's look did not finish" \
        -message "${why:-exit code $code}" -open "file://$log" -group cruise-failed || true
    exit "$code"
}

run() {
    exec >"$log" 2>&1 # the last run only
    trap tell_failure EXIT
    look=
    trap 'echo "Stopped before it finished."; [ -z "$look" ] || kill "$look"; exit 143' HUP INT TERM
    date
    cd "$repo"
    branch=$(git branch --show-current)
    if [ "$branch" != main ]; then # unmerged code must not touch the real store
        echo "Skipped: $repo is on '$branch', not main."
        exit 1
    fi
    tries=0
    # Just woken, there may be no network yet. The name alone could come from the cache.
    until route -n get default >/dev/null 2>&1 &&
        dscacheutil -q host -a name "$site" | grep -q address; do
        tries=$((tries + 1))
        if [ "$tries" -ge 30 ]; then
            echo "Skipped: no network after 5 minutes."
            exit 1
        fi
        sleep 10
    done
    export COLUMNS=200 # a reason wrapped over two lines would lose its start in the notice
    uv run cruise look --no-open --notify & # in the background, so a signal is handled at once
    look=$!
    wait "$look"
}

case "${1:-}" in
    on) on "${2:-08:00}" ;;
    off) remove && echo "The daily cruise look is off." ;;
    run) run ;;
    *) echo "usage: morning-look.sh on [HH:MM] | off | run" >&2; exit 2 ;;
esac
