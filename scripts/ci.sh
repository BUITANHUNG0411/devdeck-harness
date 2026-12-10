#!/usr/bin/env bash
# Supervisor helper (bootstrap until `dh run`, T7): commit all changes in a candidate clone.
git -C "$1" add -A && git -C "$1" -c user.name=sup -c user.email=sup@local commit -qm "$2" && git -C "$1" log --oneline -1
