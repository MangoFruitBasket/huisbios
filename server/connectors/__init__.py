from .arr import Radarr, Sonarr
from .base import (Connector, ConnectorError, Download, Downloader, Indexers, Library, QueueItem,
                   Subtitles, Title)
from .others import Bazarr, Nzbget, Prowlarr

# Each role can have several engines. Route 2 adds a built-in engine next to the
# existing one, so you can switch a single role over (and back) in Settings.
ENGINES: dict[str, dict[str, type[Connector]]] = {
    "series": {"sonarr": Sonarr},
    "film": {"radarr": Radarr},
    "indexers": {"prowlarr": Prowlarr},
    "downloader": {"nzbget": Nzbget},
    "subtitles": {"bazarr": Bazarr},
}

__all__ = ["ENGINES", "Connector", "ConnectorError", "Download", "Downloader", "Indexers", "Library",
           "QueueItem", "Subtitles", "Title"]
