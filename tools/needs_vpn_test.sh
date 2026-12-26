#!/bin/sh
# Says yes when the VPN leak test (12 minutes) has to run, and no when nothing changed that can
# touch the connection. Compares with the last commit that passed all checks, so a change
# whose test failed or was cancelled is tested again. In doubt the answer is yes.
#   needs_vpn_test.sh EVENT LAST_GOOD_COMMIT
event=$1 good=$2
yes() { echo "yes: $1"; exit; }

[ "$event" = push ] || yes "weekly, or started by hand"
[ -n "$good" ] || yes "no earlier commit that passed"
changed=$(git diff --name-only --no-renames "$good" HEAD --) || yes "can't compare with $good"
# to ask for the test where the list below doesn't: put [vpn] in the commit message
git log --format=%B "$good..HEAD" | grep -qF '[vpn]' && yes "asked for in a commit message"
# Paused at the owner's request while a lot is being fixed. The weekly run on Monday always does the test,
# so what changed in the meantime is tested then, and from this day on every change counts again.
[ "${TODAY:-$(date -u +%Y%m%d)}" -lt 20270104 ] && { echo "no: paused until 4 January 2027"; exit; }
hit=$(echo "$changed" | grep -E '^(server/torrent/|server/connectors/torrents\.py|server/__main__\.py|tests/vpn/|tools/needs_vpn_test\.sh|\.github/|Dockerfile|\.dockerignore|docker-compose\.yml|requirements\.txt)') && yes "$(echo $hit)"
echo "no: nothing changed that touches the connection"
