# Working on Huisbios

- The build runs the VPN leak test (12 minutes) by itself when a change can touch the connection; `sh tools/needs_vpn_test.sh push HEAD~1` says
  whether it will. Put `[vpn]` in the commit message to ask for it anyway. Tell the owner before publishing a change to the VPN connection.
  The torrent client may never download without a working VPN.
- Read the result of the local tests before pushing.
