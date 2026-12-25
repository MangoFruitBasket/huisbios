"""Torrents, only ever through the VPN.

boot.py    starts everything, owns the network rules and the WireGuard tunnel (root)
agent.py   the torrent client, runs as its own user that has no route but the tunnel
dns.c      makes that user look up names through the tunnel as well
vpn.py     logs in to the VPN provider and keeps the connection alive (normal user)
browse.py  search results from Prowlarr and from your own feeds
"""
