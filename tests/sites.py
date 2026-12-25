"""An invented torrent site, with descriptions in the format that Prowlarr uses."""

HARBOUR = r"""---
id: harbour
name: Harbour
description: "An invented site"
language: en-US
type: public
encoding: UTF-8
requestDelay: 1
links:
  - https://harbour.example/
  - https://harbour2.example/
caps:
  categorymappings:
    - {id: 1, cat: Movies/HD, desc: "Films"}
    - {id: 2, cat: TV/HD, desc: "Shows"}
    - {id: 3, cat: TV/Anime, desc: "Anime"}
settings:
  - {name: info_flaresolverr, type: info_flaresolverr}
  - name: sort
    type: select
    default: time
    options: {time: created, size: size}
  - {name: year, type: checkbox, default: true}
  - {name: strip, type: checkbox, default: false}
search:
  paths:
    - path: "{{ if .Keywords }}find{{ else }}latest{{ end }}"
  keywordsfilters:
    - name: re_replace
      args: ["\\W+", " "]
  inputs:
    q: "{{ .Keywords }}"
    sort: "{{ .Config.sort }}"
    $raw: "{{ range .Categories }}c[]={{.}}&{{end}}"
    none: "{{ .Config.nothing }}"
  headers:
    Accept: ["text/html"]
    Cookie: ["no=1"]
  rows:
    selector: table.list > tbody > tr:has(a:contains(Get it))
    filters:
      - name: andmatch
  fields:
    category:
      selector: a[href^="/c/"]
      attribute: href
      filters:
        - {name: split, args: ["/", 2]}
    _year:
      text: "{{ if .Config.year }}2026{{ else }}never{{ end }}"
    title:
      selector: td:nth-child(2) a
      remove: span
      filters:
        - {name: re_replace, args: ["(?i)season (\\d) episode (\\d)", "S0$1E0$2"]}
        - {name: replace, args: ["_", " "]}
    title|append:
      selector: em
      optional: true
      filters:
        - {name: prepend, args: " "}
    details:
      selector: td:nth-child(2) a
      attribute: href
    download:
      selector: td:nth-child(2) a
      attribute: href
    size: {selector: "td:nth-child(3)"}
    date:
      selector: td:nth-child(4)
      filters:
        - {name: append, args: " +02:00"}
        - {name: dateparse, args: "dd MMM yyyy HH:mm zzz"}
    seeders: {selector: "td.s", optional: true, default: 0}
    leechers: {selector: "td.l"}
download:
  selectors:
    - {selector: "a.gone", attribute: href}
    - selector: a[href^="magnet:"]
      attribute: href
"""
PRIVATE = """---
id: secret
name: Secret
type: private
links: [https://secret.example/]
login: {path: login}
search:
  paths: [{path: x}]
  rows: {selector: tr}
  fields: {title: {selector: a}}
"""
API = r"""---
id: api
name: Api
type: public
links: [https://api.example/]
caps:
  categorymappings:
    - {id: 720p, cat: Movies/HD}
settings:
  - {name: host, type: text, default: data.example}
search:
  paths:
    - path: "https://{{ .Config.host }}/q?q={{ .Keywords }}&cat={{ join .Categories \",\" }}"
      response: {type: json}
  rows:
    selector: data.films:not(removed)
    attribute: files
    multiple: true
    missingAttributeEqualsNoResults: true
    count: {selector: data.count}
  fields:
    category:
      selector: quality
      case: {"720p": 720p, "*": 720p}
    _kind: {selector: kind}
    title:
      selector: ..name
      filters:
        - {name: append, args: " {{ .Result._q }}{{ if eq .Result._kind \"web\" }}WEB{{ else }}Disc{{ end }}"}
    infohash: {selector: hash}
    date: {selector: at}
    size: {selector: bytes}
    seeders: {selector: "people.seeds"}
    leechers: {selector: "people.peers"}
"""
HASH = "c" * 40
DETAIL = f'<html><body><a href="/x">x</a><p><a href="magnet:?xt=urn:btih:{HASH}&amp;dn=Night">Magnet</a></p></body></html>'


def page(q: str) -> str:
    rows = [("2", "Night_Ferry Season 1 Episode 1<span>NEW</span>", " 1080p WEB-GRP", "1.4 GB", "03 Mar 2026 10:00", "5", "2"),
            ("2", "Night_Ferry Season 1 Episode 2", " 1080p WEB-GRP", "1,024.5 MB", "10 Mar 2026 10:00", "1,204", "30"),
            ("1", "Paper Harbour 2025", " 720p", "900 MB", "01 Jan 2026 08:30", "", "0")]
    body = "".join(f'<tr><td><a href="/c/{c}/">c</a></td><td><a href="/_harbour/t/{i}">{t}</a><em>{e}</em></td><td>{s}</td><td>{d}</td>'
                   + (f'<td class="s">{se}</td>' if se else "") + f'<td class="l">{le}</td><td><a>Get it</a></td></tr>' for i, (c, t, e, s, d, se, le) in enumerate(rows))
    return f"<html><body><table class='list'><tr><th>Head</th></tr>{body}<tr><td>an advert</td></tr></table></body></html>"
