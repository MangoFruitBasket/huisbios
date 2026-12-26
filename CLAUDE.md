# Working on Huisbios

- The VPN leak test is paused until 4 January 2027, at the owner's request. Before every push in that time, run
  `sh tools/needs_vpn_test.sh push HEAD~1`. When it says WARNING, tell the owner before publishing that the change touches the VPN connection,
  and offer the full test (put `[vpn]` in the commit message). The torrent client may never download without a working VPN.
- Read the result of the local tests before pushing.
