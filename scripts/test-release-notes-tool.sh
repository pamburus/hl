#!/bin/sh
# Stand-ins for the commands that cliff-changes.py calls after resolving the range.
case "${0##*/}" in
    cargo)
        printf '%s\n' '{"packages":[{"name":"hl","version":"0.0.5"}]}'
        ;;
    gh)
        if [ "$1" = auth ]; then
            printf '%s\n' test-token
        elif [ "$1" = api ] && [ -n "$MOVE_HEAD_TO" ]; then
            git switch --quiet --detach "$MOVE_HEAD_TO" || exit 1
            printf '%s\n' 'No commit found for SHA'
            exit 1
        fi
        ;;
    bat)
        printf '%s\n' "bat $*"
        cat
        ;;
    git-cliff)
        printf '%s\n' "$CLIFF_TIP" "$@"
        if [ "${3-}" = --offline ]; then
            exec "$REAL_GIT_CLIFF" "$@"
        fi
        ;;
esac
