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
if [ "${TODAY:-$(date -u +%Y%m%d)}" -lt 20270104 ]; then
  # changes to the connection itself still give a warning; c7a1d85 is the last one that had the whole test
  real=$(git diff --name-only --no-renames c7a1d85 HEAD -- server/torrent/boot.py server/torrent/vpn.py server/torrent/dns.c docker-compose.yml requirements.txt) || real="(can't compare)"
  git diff -U0 c7a1d85 HEAD -- server/torrent/agent.py | grep -E '^[-+][^-+]' | grep -qiE 'interface|listen|address|proxy|dht|lsd|upnp|natpmp|socket|port|session\(' && real="$real server/torrent/agent.py"
  [ -z "$real" ] || echo "::warning title=VPN connection changed without a test::$(echo $real)" >&2
  echo "no: paused until 4 January 2027${real:+. WARNING, this changes the VPN connection: $(echo $real)}"
  exit
fi
hit=$(echo "$changed" | grep -E '^(server/torrent/|server/connectors/torrents\.py|server/__main__\.py|tests/vpn/|tools/needs_vpn_test\.sh|\.github/|Dockerfile|\.dockerignore|docker-compose\.yml|requirements\.txt)') && yes "$(echo $hit)"
echo "no: nothing changed that touches the connection"
