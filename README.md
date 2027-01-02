# Huisbios

One interface for Sonarr, Radarr, Prowlarr, NZBGet and Bazarr, plus a request app for friends.
It talks to the apps you already run. It has no access to your media files or to Docker. It also has a
torrent client that only works through a VPN, and an NZB downloader that only works over SSL.

## Install on Unraid

1. Create the folders once, in the Unraid terminal:

   ```
   mkdir -p /mnt/user/appdata/huisbios/config /mnt/user/Downloads
   chown 99:100 /mnt/user/appdata/huisbios/config /mnt/user/Downloads
   chmod 775 /mnt/user/Downloads
   ```

   Then add the `huisbios` service from `docker-compose.yml` to your own compose file, or make a new
   stack with that file. Your settings stay in that folder when you delete or update the container.
2. Run `docker compose up -d`.
3. Open `http://YOUR-SERVER-IP:8700` straight away and create your owner account.
   The first person to open it becomes the owner.
4. Connect your apps under Settings, `Connected apps`. Use the server's IP address and the port you use in the browser,
   not `localhost`. The default ports are Sonarr 8989, Radarr 7878, Prowlarr 9696, NZBGet 6789 and Bazarr 6767.

## Torrents

Open Torrents, choose "Set up VPN" and log in to Private Internet Access, or paste a WireGuard file from
another provider. You can search your indexers, and add magnet links or torrent files.

Downloads are saved in the mapped `Downloads` folder, so they stay when you remove the container. Torrents
go to `Torrent downloads` in it, with three folders: `Movie Downloads`, `TV Downloads` and `Manual downloads`. Everything
you add yourself goes to `Manual downloads`. The other two are for series and films
that Huisbios looks for itself. The hidden `.huisbios` folder remembers your torrents, so leave it there.

**The torrent client can't use your normal connection.** It runs as a user of its own, and:

1. the firewall drops everything that user sends outside the tunnel, including DNS. Only packets that
   WireGuard has already encrypted pass, and only to the VPN server;
2. that user's routing table holds the tunnel or nothing;
3. the client only runs while the VPN answers, and is tied to the tunnel's address.

The rules are set and tested before the client starts. If they can't be set, it doesn't start. Every
version is tested on this before it is published: the VPN is cut during a download, and any packet
outside it fails the build.

What does not go through the VPN: searches with indexers where you turned the VPN off or that still run
through Prowlarr (Prowlarr makes those connections itself), logging in to your VPN provider, and one request to api.ipify.org to show your own address. Set `IP_CHECK: ""` under
`environment` to turn that last one off.

Don't want torrents? Remove the `user`, `cap_add` and `sysctls` lines from the compose file. Everything
else, including NZB, keeps working without any special rights.

## NZB

Add your Usenet provider under Settings, `Usenet`, and NZBGeek or another indexer to search. Connections always use SSL
with a checked certificate; there is no setting to turn that off. NZB downloads use your normal connection,
not the VPN.

- **Check:** before downloading, the news server is asked for every part. An NZB that is too incomplete to
  repair is not downloaded, unless you choose "Download anyway". "Check first" does the same without downloading.
- **Repair:** finished files are verified with par2. Repair files are only downloaded when needed.
- **Unpack:** RAR, 7z and ZIP, also with a password. Archives and repair files are removed afterwards.

Finished downloads go to `NzbDownloads` in the `Downloads` folder, with the same three folders as torrents.
Series that Huisbios downloads itself are unpacked in the hidden folder `.huisbios-incoming` of the series folder instead, so filing them doesn't mean copying them. Torrents of series are kept in `.huisbios-torrents` there: the library and the torrent client then use the same file.
Manual downloads can get a folder of their own, see below. Unfinished ones are kept in its hidden `.huisbios` folder and continue after a restart.

## A fast disk for downloading

On Unraid, put the `Downloads` share on a pool with an SSD: downloading, checking and unpacking at the same time is
too much for one hard disk. Series are then written to the hard disk once, when they are unpacked.

What you download by hand often stays longer. To keep that on the hard disk as well, make a share for it, for example
`ManualDownloads` with the array as primary storage, and add it to the compose file:

```
      - /mnt/user/ManualDownloads:/manual
```

NZBs you add yourself are then unpacked there. Torrents you add yourself move there once they are complete, and are shared
from there. Nothing that is already in the folder is replaced, and Huisbios never clears it. Without this line everything stays in `Downloads`.

## Indexers

Indexers are stored in Huisbios. You can add Torznab, Newznab (NZB) and RSS addresses, and choose for each
whether it goes through the VPN. An indexer set to VPN never falls back to your normal connection.

Torrent sites without such an address are under `Add from list`. The list and the descriptions of the pages come
from the [Prowlarr project](https://github.com/Prowlarr/Indexers); your server downloads them and renews them every
day. Only public sites without a login are in it. A site that wants proof that you are human can't be read.

If Prowlarr is connected, its indexers are brought in the first time you open the page, and work through Prowlarr.
You can replace them one by one: Torznab and Newznab ones with "Connect without Prowlarr" and the API key from the
indexer's website, other sites from the list.

## Series without Sonarr

Huisbios can follow, find, download and file series itself. Under Settings, open `Series without Sonarr`.

1. Add your series folder to the compose file: `- /mnt/user/YOUR-SERIES-FOLDER:/series`.
2. Copy the list from Sonarr. This only reads. Series that are numbered differently, or that aren't in
   this folder, get a warning and are not followed.
3. Start a trial. Huisbios chooses what it would download and compares it with Sonarr. It changes nothing.
4. Switch to Huisbios, and stop the Sonarr container. You can go back at any time.

You can also leave Sonarr running for the series it has, and only add new ones in Huisbios. What is in Sonarr is then
not added or requested again. When Sonarr doesn't answer, its last known list counts, until you remove it under Connected apps.
Turning Sonarr or Radarr off for a while to try without it? Tick `Don't warn when Sonarr is off` (or Radarr) under Connected apps.
It stays connected, and other problems with it are still shown.

To move series over one by one, open `Move series from Sonarr` on that page and tick them. Until then they aren't in your library. Huisbios keeps
the folder, the episodes and what you follow, and turns monitoring off for those series in Sonarr. A series that doesn't fit stays with Sonarr, with
the reason. You can move each one back. Nothing is deleted. Moving doesn't search for subtitles.
Where TVmaze counts seasons or episodes differently than Sonarr does, or doesn't have a series at all, Huisbios takes Sonarr's list of episodes
over and keeps it, also when Sonarr is gone. The same goes for which episode a file is, when its name doesn't say. A series that TVmaze doesn't have
gets no new episodes by itself. Huisbios looks again every half day, and links the series once TVmaze has it.
Did you copy the whole list while Sonarr runs? That page then shows what is in both. You choose per series: off the list here, or keep it here and
stop Sonarr for it. Files stay as they are.

Huisbios takes the original version of a series. You can choose another language per series, or any. A release that
names no language counts as the original.

Nothing that Huisbios downloads by itself stays in the downloads folder. After filing or a failure everything of
that download goes, unknown files included. Torrents are shared first, until your ratio or for at most 14 days.
You change both, and the other torrent limits, under Settings, Torrents.
What you download by hand is never cleared. You can choose there after how many days such a torrent leaves the list: only the torrent, its files stay.

A release that failed is not chosen again, until someone asks for the title once more.
What a search found is kept for an hour. When a download fails in that time, or the automatic search is started again from the library, the next
one from that list is taken without asking the indexers again. When nothing in it is suitable any more there is a new search right away.

A replaced or removed file goes to `.huisbios-recycle` in the series folder and stays there for 30 days.
Under Settings, `Bin` shows what is in there. You can delete a file from it or empty it at once.
Bazarr depends on Sonarr, so new episodes don't get subtitles from it any more. See [Finding subtitles](#finding-subtitles).

Open a season to see which subtitles each episode has, built in and as separate files. This works for mkv, webm, mp4,
m4v and mov, and only for series that Huisbios does itself. Text that is part of the picture can't be seen this way.

An episode with Dutch and English subtitles has a link `Test subtitle timing`. It breaks the timing of the Dutch one in several
ways, repairs it with the English one and shows what is left of the difference. This happens in memory: no file changes.
You can also choose a Dutch subtitle from elsewhere there. That one is repaired, and compared with the Dutch one of the episode
on the lines that have the same words.

By default releases with Dutch and English subtitles go first, then only Dutch, then English ones, but never over a higher resolution; you can change that order
on the pages about series and films. At the same resolution subtitles also decide before Bluray or WEB; on those pages you can let Bluray go first instead,
also without subtitles. This looks at what indexers tell and at
the name. A season in one piece without known Dutch subtitles gives way to separate episodes that have them, and one with only other
languages also to separate episodes with English or unknown ones. The season is then only used for the rest. Missing subtitles never
stop a download, and nothing you have is replaced for them. A release that is known to have its subtitles in the picture (HC, hardsub)
is never picked by itself. A manual search shows what is known about
the subtitles; for films that go through Radarr, only from the name. `Preview choice` in a season shows what would be picked, and downloads nothing. Prowlarr leaves out what a
Newznab indexer tells about subtitles, so connect such an indexer without Prowlarr.

## Finding subtitles

Under Settings, `Subtitles` takes an account for [OpenSubtitles.com](https://www.opensubtitles.com/en/consumers) (API key, username
and password) and for [SubDL](https://subdl.com/panel/api) (API key), and the order in which they are asked. With the boxes for films and
series ticked, every newly downloaded film or episode is checked. `Subtitle search` does the same by hand for a film, a season or an
episode you already have. The goal is always both Dutch and English.

Huisbios first looks at what is there, beside the video and inside it. Subtitles that are pictures (PGS, VobSub) and forced ones don't count.
Only what is missing is looked for, English before Dutch, because English helps to time the Dutch. A new one gets the timing of the text or
pictures in the video, or else of a subtitle file beside it, in any language. With neither, the speech in the sound is used (below), and where
that can't say, only one made for this release is taken, or one of the same group and source. If one doesn't fit,
the next result is tried, up to five. Subtitles for the hearing impaired are only used when there is nothing else. The video itself doesn't change.
Nothing found means another try after 6 hours and after 1, 3, 7, 14 and 30 days. After that the page `Subtitles` lists the title under
what it is still without. When a site's downloads for the day are used up, the rest waits.

`Complete my library` on that page does the same for the films and episodes you already have. It first shows how many miss a language and
starts when you say so. It does one at a time, the newest first, can be paused, and uses at most half of the daily downloads of
OpenSubtitles (10 of 20), so new downloads, which go first, keep the rest. Films that Radarr takes care of are only done when you tick that.

The third source is another release of the same film or episode that is known to have the missing subtitles, of at most 10 GB (change it or switch it off
on the same page). Huisbios downloads it, takes only the subtitles and times them to your video. The rest is deleted: an NZB download right away,
a torrent after sharing. This needs something to compare with: text or pictures in your video, a subtitle file beside it, or else the speech in the sound.

`Bad subtitle` puts one in the bin, never takes it again for that video and looks for the next. One that is built in stays in the video, but no longer
counts. The page `Subtitles` under Settings keeps the list, with the reason and what came in its place, and can put it back.

When nothing is built into the video, the search listens to the sound (that reads the whole file, so it takes minutes, once per video) and finds
when somebody speaks. A new subtitle is lined up with that, and the second language is timed to the first. One that the speech can't confirm is only
taken when it is made for this release. A subtitle file that was beside the video already is only changed when the speech surely says that it is more
than a second off: the old one goes to the bin and `Put back` under Settings, Subtitles restores it, after which it is left alone. Subtitles built
into a video are never changed. A film with very little talking is left as before.

`Test with speech` on a film or episode tries whether the sound alone is enough to check timing. It listens to the whole video (the middle
speaker, with surround), finds when somebody speaks, and matches the subtitles that are there to that: as they are, broken on purpose, and
those of something else, which have to be refused. It says it is unsure when the fit is weak, or changes with how easily a new shift
halfway is allowed. It changes nothing. The timing report under Settings > Log includes each test. Speech is recognised on your own
server by [Silero VAD](https://github.com/snakers4/silero-vad) (MIT license), with PyAV and ONNX Runtime; they make the image about 235 MB
larger. ONNX Runtime stays at 1.27, the version that sends nothing to Microsoft.

Each site can go through the VPN, for searching and downloading. It then never falls back to your normal connection.

That page also keeps the last 2,000 searches with each step. A search by hand that a restart cuts off starts again by itself. In the library a poster
shows that subtitles are being searched, and NL and ENG for the ones that are there (for a series only when every downloaded episode has them).
Files you already had are looked into a few at a time, and again after a week.

Release names are read with the rules of Sonarr (`tools/import_sonarr.py` renews them). Episodes come from
[TVmaze](https://www.tvmaze.com) (CC BY-SA 4.0), scene numbering from [TheXEM](https://thexem.info).

## Films without Radarr

Huisbios can find, download and file films itself, with the same indexers and downloaders as for series.

1. Add your films folder to the compose file: `- /mnt/user/YOUR-FILMS-FOLDER:/films`.
2. Get a free API key at [TMDB](https://www.themoviedb.org/settings/api) and enter it under Settings, `Films without Radarr`.
   It is tested first, and only a key that works is saved.
3. Copy the list from Radarr. This only reads.
4. Start the trial. What you add in Huisbios from then on, Huisbios downloads itself. Radarr keeps the films it has,
   and for those Huisbios notes what it would have chosen.
5. Switch to Huisbios when you are happy with it, and stop the Radarr container. The films from Radarr come along and
   nothing you have is downloaded again. You can go back at any time.

You can also skip the copy and the trial and switch right away. Then Huisbios only has the films you add there, and Radarr keeps
running for its own. What is in Radarr is not added or requested again. Move those films later with `Move films from Radarr`, one by one
or all at once. That works as for series.

For each film you choose the quality, the language, the edition and from when to look for it: the digital release (or the disc,
whichever is first), the cinema release or right away. A film without a digital or disc date is looked for 90 days after the
cinema, or another number of days that you set on the same page.
Recordings from the cinema and 3D are never picked. A better release replaces what you have until the quality you chose is there,
so a film in 4K can come in 1080p first.

A release has to fit the title and the year. If that isn't sure, it is only in the manual search. The order of preferences and the
largest size per quality, in GB for each hour of film, are on the same page. Existing films stay where they are, and new ones get names
in the form that Radarr used.

Films of a collection are on the page of the film. When you follow a collection, new parts are added by themselves.

A replaced or removed film stays in `.huisbios-recycle` in the films folder for 7 days.

Under Settings, `Plex and Jellyfin`, Huisbios can ask your player to look at its folders when a film or episode is there.

The admin part also shows who watched or ticked a film or episode there, on requests and in the window of a title. Each of those has its own switch per player. For ticks in Plex by people you share your server with, `plex.tv` is asked with your token for their access to it; that is never stored.

This product uses the TMDB API but is not endorsed or certified by TMDB.

## Popular titles in the search

Before you type anything, the search shows what is trending on TMDB this week, films and series, without what is already
in Thuisbios, Radarr or Sonarr. Tap a poster for more about it, or `+` to choose seasons and quality. The list is made
again every 12 hours. It needs the TMDB key under Settings, `Films without Radarr`; you don't have to
switch films over for that.

The posters can also show the IMDb score and the Rotten Tomatoes scores of critics and audience. Those come from [MDBList](https://mdblist.com): make a free
account, copy the key under Preferences, API, and paste it in Thuisbios under Settings, `Connected apps`. A score is asked
for once a day at most, well within the 1,000 questions a day of a free key. Not every title has all of them. A trailer on YouTube is behind `Watch trailer` in the window with more about a title.

## Friends app

It runs on port 8701. Under Settings, `Connection`, enter the address your friends will use. Then go to Requests and
choose "Invite a friend". A link works once, for seven days.

To reach it from outside, use a reverse proxy or tunnel with HTTPS that points to port **8701 only**.
Never forward port 8700. With HTTPS, friends can add it to their home screen as an app.
Your proxy should pass the `X-Forwarded-Proto` header, so the login cookie is marked HTTPS-only.

Under Settings, `Connection` is also a calendar link: a secret address on the same port with what comes out today and in the
seven days after it, as JSON. It is meant for something that reads it by itself, such as a morning report. It only gives titles,
episodes and dates, and only works when your proxy passes `X-Forwarded-Proto: https`. You can turn it off or replace it there.

If the address of your home can change, use a fixed name for it: under Settings, `Connection`.
Huisbios keeps that name up to date, over your normal connection. It works with DuckDNS; `server/address.py`
is made so other providers can be added. Give your own subdomain a CNAME record to that name.

Everyone chooses English or Dutch at the bottom of the page, and in the admin part under Settings, `Your account`. Without a choice it follows
the device. The Dutch texts of the admin part are in `web/owner/nl.js`, also those for what the server says: change an English
sentence and `tests/test_language.py` tells you which Dutch one has to follow.

## Android app

The folder `android` has an app for you and your friends. It shows the friends app, and sends a notification when a
request is accepted, declined or ready to watch. An invitation link opens in the app, if it was installed first.

For yourself it has the admin part too. The app shows that whenever it can be reached, and the friends app otherwise. You also
get a notification for every new request, and when something you added yourself is ready: for series once per season.

1. Invite yourself as a friend, then tick "Admin" under Requests, Friends, Edit.
2. Check the addresses under Settings, `Android app`. With Tailscale, add the address your server has there.

What you add with the login you made first is told to the account you made admin first.

That account's phone is also told when downloading or filing stands still: a full disk, a series or films folder that
can't be reached, a VPN without a connection or no working Usenet provider. You can turn this off under Settings,
`Android app`. The bell at the top of the admin part opens the inbox with everything else that needs you.

A friend can be admin in the same way, and can then do everything you can. They need to be on your wifi or reach your
server over a VPN. With Tailscale, share only the server and give shared users only port 8700.

The admin part keeps its own login and port 8700 stays closed: the app shows it only when the phone can reach that address
itself, at home or over a VPN, and takes your login along between those addresses. Your server has to prove who it is first, so another device with the same address on another
network gets nothing. The notifications come from Google's push service, encrypted, so they also arrive without the VPN.

Build it with your own address and key. Keep both out of this folder, and never lose the key: without it nobody can update.

```
cd android
THUISBIOS_KEY_PASSWORD=... ./gradlew -Pthuisbios.server=https://YOUR-ADDRESS -Pthuisbios.key=/path/to/thuisbios.jks assembleRelease
```

With another key, change the fingerprint in `server/friends.py` too. For a new version, raise `versionCode`.

Phones that have the app get new versions from your server. `python tools/pack_app.py android/app/build/outputs/apk/release
/path/to/update-code.txt` puts the app in `server/app.bin`, encrypted, because it holds your address. Enter that code once
under Settings, `Android app`. Keep it with the signing key.

## Update and back up

- Update: `docker compose pull && docker compose up -d`. Every change on the `main` branch is tested,
  built and published by GitHub. The version is the date of the release, such as `2026.12.27`, with `.2` behind it for the
  second one that day. You see it under Settings, Log. To go back, use an older version as the tag instead of `latest`.
- Back up: stop the container and copy `/mnt/user/appdata/huisbios/config`. It contains your API keys,
  so keep the copy private.

## Lost your password?

To start over with an empty Huisbios (your other apps and files are not touched):

```
docker exec -u 99 huisbios sh -c 'rm -f /config/huisbios.db*' && docker restart huisbios
```

## Replacing an app later (route 2)

Everything outside `server/connectors` is unaware of Sonarr and the others.

1. Write a class that follows `Library`, `Indexers`, `Downloader` or `Subtitles` in `server/connectors/base.py`.
2. Register it in `ENGINES` in `server/connectors/__init__.py`, next to the existing one.
3. Add a choice of engine to the connection form (`connection()` in `web/owner/app.js`), which now uses the first one.

Accounts, requests and both interfaces stay as they are.

## Test

```
pip install -r requirements.txt pytest      # NZB tests also need rar, unrar, par2 and 7z
python -m pytest tests
```

On GitHub every update gets these tests. The VPN leak test (12 minutes) runs every Monday, and with updates
that touch the connection; `tools/needs_vpn_test.sh` decides. Put `[vpn]` in a commit message to ask for it.

`python -m tests.fakes` starts stand-ins with invented titles, so you can try things without touching your real setup.

## License

GPL-3.0, see `LICENSE`. The way `server/sites.py` applies site descriptions follows [Prowlarr](https://github.com/Prowlarr/Prowlarr), also GPL-3.0. The rules in `server/series` come from [Sonarr](https://github.com/Sonarr/Sonarr), by Team Sonarr and contributors, which has the same license.
