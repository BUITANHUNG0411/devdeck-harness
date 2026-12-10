#!/usr/bin/env bash
# Supervisor helper (bootstrap until `dh run`, T7): commit all changes in a candidate clone.
G="$(dirname "$0")/clone-git.sh"; "$G" "$1" add -A && "$G" "$1" -c user.name=sup -c user.email=sup@local commit -qm "$2" && "$G" "$1" log --oneline -1
