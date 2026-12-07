# Download Machine

JDownloader and Firefox behind a NordVPN tunnel, with automatic downloading and organizing into your movie and series library, in one Proxmox LXC. Everything is configured in the web UI, there is no config file to edit.

- **gluetun** connects to NordVPN (WireGuard or OpenVPN). JDownloader and Firefox share its network and **only start while the VPN is connected**, nothing goes out without it.
- **JDownloader** downloads, **Firefox** is there for browsing and Click'n'Load, both through the VPN, each opened in the browser. Firefox comes with uBlock Origin set up by policy: ads (incl. AdGuard and EasyList Germany), pop-up overlays, annoyances and cookie notices are blocked on every site, none is exempt; only Click'n'Load's requests to JDownloader (127.0.0.1:9666) are allowed. uBlock applies a changed policy at the second Firefox start after the change.
- **The Download Machine app** runs natively in the LXC: web UI, starts downloads, organizes finished ones into movies/series with renaming, refreshes Plex, picks the fastest VPN servers, and manages the containers and SMB shares.

## Install on Proxmox

Run in the Proxmox VE host shell as root:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Evilcat182/download-machine/main/proxmox/ct/download-machine.sh)"
```

It uses the engine of the [Proxmox VE helper scripts](https://community-scripts.org), with the same menus and the `update` command. Defaults: unprivileged Debian 13 LXC, 4 cores, 4 GB RAM, 20 GB disk, TUN (VPN) and FUSE (SMB shares) enabled. It installs Docker, the app and the container images, and asks nothing app-specific.

Then open **`http://<LXC-IP>/settings`** and enter your VPN login. That's all: the app starts gluetun, and once the VPN is connected, JDownloader and Firefox.

| | |
|---|---|
| `http://<LXC-IP>` | Download Machine (dashboard, settings) |
| `http://<LXC-IP>/jdownloader/` | JDownloader |
| `http://<LXC-IP>/firefox/` | Firefox |
| `<LXC-IP>:8888` | HTTP proxy through the VPN for browsers and devices (Settings → VPN → *Browser proxy*, port configurable) |

To install from the **dev** branch (newer, less tested):

```bash
DM_BRANCH=dev bash -c "$(curl -fsSL https://raw.githubusercontent.com/Evilcat182/download-machine/dev/proxmox/ct/download-machine.sh)"
```

Update: run `update` in the LXC; it updates from the branch the LXC was installed from, main or dev (OS packages, app, container images; the containers are recreated where needed, again only with a connected VPN). The images are pinned to explicit versions (no `latest`); once the new containers run, the app removes the older versions of its images and Docker's untagged leftovers, so updates don't pile up disk space (an image a container still uses is never removed).

## Dashboard

- **Link grabber:** everything JDownloader grabbed, per package with its links (expand a package to see them). Remove single links or whole packages, or start a package (moves it to the download list and starts downloading). *Start all* and *Delete all* do the same for every package at once. A YouTube link brings every variant JDownloader finds (video, audio, thumbnail, description, subtitles); only one file is downloaded from it, the best video or the best audio. Switch it per video with *Video* / *Audio* on the package; the default is set in *Settings → JDownloader → YouTube downloads* and is what *Start downloads automatically* uses. Paste links (or a whole text with links) to hand them to JDownloader's link crawler. The *Start downloads automatically* switch on top does this on its own for every new package whose links are online.
- **Downloads:** the download list with progress, start, stop and remove. Expand a package to see its links; disable (JDownloader skips it) or remove single links. The *Organize finished downloads* switch sorts finished packages into the library on their own. *Encode before organizing* encodes movies and series on your desktop first (see [Encoding on the desktop](#encoding-on-the-desktop)). Downloads without a video (e.g. YouTube audio) are converted to MP3 (Settings → Encoding → Audio).
- **Sort into library:** finished folders show up on their own, no scan needed: the list follows the downloads folder (inotify) and JDownloader's events, and lists every folder in the downloads folder except those JDownloader is still downloading or extracting into. Finished downloads show up right away. A folder that isn't in JDownloader's download list (e.g. copied in from another computer) may still be being written, so it's shown greyed out (*Waiting for the copy to finish*) until nothing in it has changed for 20 seconds. A folder without a video file is marked *No video file* and can only be deleted. A folder being encoded shows its files with progress (*Sending to the desktop*, *Encoding 43% · 180 fps · 6 min left*, *Sending back*) and *Skip encoding*; movie and TV show cards have an *Encode* button while encoding is switched on. Each other folder is detected as **Movie** (title and year), **TV Show** (season/episode in the folder name, or in most of its file names) or **Video** (everything else) and can be corrected before organizing. A folder with several videos can be expanded like a download: every video file has its own settings (season, episode, episode title, title for videos, resolution, codecs) and can be left out; a movie takes only its largest file by default. If a file is left out, the download folder is kept even with *Delete source after copy*. All file and folder names are made safe for SMB, Windows and Plex: umlauts spelled out (Ä → Ae, ß → ss), `Title: Subtitle` as `Title - Subtitle`, `/ \ |` as `-`, `? * < >` removed; dotted names also drop ` - `, commas and quotes. **Scrape metadata** (switch) looks up missing details on TMDB for new folders: German titles (English if TMDB has no German one), the year, and every episode's title; *Look up* does the same for one folder or a single episode, using the card's type, title and year. Values from TMDB are marked *web*; while a lookup runs the folder is marked and nothing is copied (the organizer waits for it). Needs a free TMDB API key (Settings → Metadata). **Renaming instead of copying twice:** what was organized where is remembered in a small database (`/var/lib/download-machine/library.db`). Organizing the same movie, show, episode or video again under another name (a corrected or looked up title, an episode title, a fixed episode number) renames the existing folder and files in the library instead of creating a second copy. A show is found again by its TMDB match, its download folder or the show title in the release name, so the next season's download goes into the existing show folder and keeps the name it has there. Resolution, video and audio codec and channels are read from the video file (MediaInfo), marked *file*; resolutions are the usual sizes (1280×731 is 720p, 1920×800 is 1080p, 720×404 is 480p). The switches *Refresh Plex* (only available while the Plex login in Settings works) and *Delete source after copy* apply to automatic and manual organizing.
- **VPN button:** connection state and location; click it to switch country, city or server.
- **JDownloader / Firefox buttons:** open their web interfaces. With Firefox switched off (Settings) its button is greyed out; clicking it offers to start it again.

The switches apply right away and are shared by all open tabs.

## Settings

All settings are made in the web UI and stored in `/var/lib/download-machine/settings.json` (root-only). There is no save button: a change is saved as soon as you leave the field. Changing the VPN type waits until that type's login is filled in. Invalid values are marked and not saved.

- **Live:** naming templates, TMDB API key, Plex (its login is checked after saving and every 10 minutes), *Answer JDownloader dialogs* (JDownloader section), premium account, archive passwords, debug logging.
- **Containers recreated:** VPN type and login, Firefox on/off and start page, time zone, container debug output. Firefox on/off only recreates its own container, the VPN stays connected. (There is no headless mode for JDownloader: JDownloader doesn't open Click'n'Load in headless mode.)
- **Shares remounted and containers restarted:** movies/series shares and the SMB login.

A change that restarts something (containers recreated, shares remounted) isn't saved right away: it waits in a bar at the bottom with *Save and restart* and *Discard*, so you can change several of them and restart once. If you leave the settings page (back arrow, a link or the browser's back button) with changes still waiting, you're asked once for all of them: *Save and restart*, *Discard changes* or *Stay*. Closing the tab only gets the browser's own "Leave page?" question. Only changes that really alter the containers or mounts wait (e.g. an OpenVPN login while WireGuard is in use doesn't). During any restart (from this page, another tab, *Restart everything*) the settings page is locked until every container runs and JDownloader is healthy.

### VPN

- **WireGuard (recommended):** no login, so NordVPN can't throttle reconnects, and it connects in about a second. The key isn't shown in NordVPN's dashboard: create an access token at [my.nordaccount.com](https://my.nordaccount.com/) → NordVPN → *Access tokens*, paste it next to *Get key from token*, then save. The token is only used once.
- **OpenVPN:** NordVPN *service credentials* (dashboard → Manual setup), not your e-mail. Many reconnects in a short time make NordVPN answer `AUTH_FAILED` for about 15 minutes.
- **Server:** by default gluetun picks a server itself (any country), so the VPN connects on the first try without a second switch. A country, city or server can be chosen with the VPN button on the dashboard (it shows the connection state and location); *Any country* goes back to gluetun's choice. *⚡ Fastest* picks from the 5 least loaded servers NordVPN recommends (refreshed whenever applied), the list shows each server's load. A chosen server is applied again after every gluetun restart, once the VPN is connected. On start the stack waits up to 5 minutes for gluetun to find a server that answers (some NordVPN servers ignore a key at times). The server list is refreshed once the VPN is up after every start and whenever it's older than 12 hours.
- **Browser proxy:** an HTTP proxy through the VPN for browsers and devices on your network, on by default on port 8888. It can be switched off (then it isn't reachable from the network) or moved to another port in Settings → VPN; either recreates gluetun (one VPN reconnect). Like everything else, it only works while the VPN is connected.

#### Using the proxy in Firefox

To send only Firefox through the VPN, without changing system settings, open `about:config` and set:

| Preference | Value |
|---|---|
| `network.proxy.type` | `1` |
| `network.proxy.http` | `<LXC-IP>` |
| `network.proxy.http_port` | `8888` (or the port set in Settings → VPN) |
| `network.proxy.ssl` | `<LXC-IP>` |
| `network.proxy.ssl_port` | `8888` (same port) |
| `network.proxy.allow_hijacking_localhost` | `true` |

`network.proxy.type` `1` means manual proxy settings; set it back to `5` (system settings) or `0` (no proxy) to stop using it. `allow_hijacking_localhost` also sends requests to `localhost` through the proxy, i.e. into the VPN.

### Folders and SMB shares

The folders are fixed: `/data/downloads` (always local), `/data/movies`, `/data/series` and `/data/videos`. Settings shows each folder's path; movies, series and videos can each use an SMB share (*Use SMB share*, then `//server/share/folder`), mounted at that folder. The SMB login fields only appear once a share is used; unticking makes the folder local again. The kernel doesn't allow NFS/SMB mounts in an unprivileged LXC, so shares are mounted in userspace with rclone over FUSE, by systemd units (`dm-share@movies|series|videos`) before Docker starts. Nothing is mounted on the Proxmox host.

- Movies and series shares are written straight to the NAS (no local cache).
- To keep downloads on a NAS, mount it on the Proxmox host and bind-mount it into the LXC (`pct set <CTID> -mp0 /mnt/nas,mp=/data/downloads`).
- If a share isn't mounted, its folder stays read-only for the stack, so writes fail instead of filling the LXC's disk.
- NFS is not supported. For an existing LXC without FUSE: `pct set <CTID> -features nesting=1,keyctl=1,fuse=1` on the host, then restart it.

## Encoding on the desktop

Download Machine's server usually has no graphics card. So movies and series can be encoded to H265 by **DM Encoder**, a small worker on your desktop (Windows or Linux) that uses its graphics card: NVIDIA NVENC, Intel Quick Sync, AMD AMF, VAAPI, or the CPU as a fallback.

1. Settings → Encoding: copy the token.
2. Download DM Encoder from the [releases](https://github.com/Evilcat182/download-machine/releases?q=encoder&expanded=true) (Windows .zip / Linux .tar.gz, ffmpeg included) and start it. It asks for Download Machine's address and the token, then shows up under *Desktop workers*. More in [encoder/README.md](encoder/README.md).
3. Dashboard → Downloads: switch on *Encode before organizing*.

**Rules** (Settings → Encoding):
- **Target height:** movies at most 1080p, series at most 720p by default. Larger videos are scaled down, nothing is scaled up. A file that is already H265 or AV1 and not larger stays as it is. A movie only encodes its main file.
- **Quality:** constant quality, 26 by default.
- **Streams:** audio, subtitles and chapters are copied unchanged. The result is an MKV.
- **Desktop off:** either *Wait for the desktop* (the default; the folder waits in Sort into library) or *Organize without encoding*.

**How it works:**
- **Connection:** the worker connects to Download Machine, so you don't need to open a port on the desktop. It asks for work with a long poll, and a job starts within a second of a download finishing. Each poll also tells Download Machine that the desktop is online.
- **Transfer:** the video goes to the desktop over HTTP, and the result comes back in 64 MB parts. Both directions pick up after an interruption.
- **Progress and pausing:** the worker reports progress every 3 seconds. Each answer can pause the encode (*Pause* in Settings → Encoding) or stop it (*Skip encoding*).
- **Lost workers:** a job whose worker goes quiet for 90 seconds is given out again.
- **Checking the result:** it must be H265 and as long as the original. It then replaces the original video, which is deleted.
  - A broken result or one that isn't smaller keeps the original.
  - A file that fails 3 times keeps the original too.
- **After encoding:** the folder is organized (with *Organize finished downloads* on) or waits in Sort into library.
- **Survives restarts:** jobs are kept in `/var/lib/download-machine/encode.json`.

**Audio downloads** (no video in them, e.g. YouTube audio) are converted to MP3 on Download Machine itself, with ffmpeg: VBR quality 2, about 190 kbit/s, with tags and cover kept. The MP3 stays in the downloads folder.

## How it fits together

```
LXC (Debian 13, unprivileged)
├── nginx :80                  / dashboard, /firefox/ and /jdownloader/ (WebSockets)
├── download-machine.service   python -m dm  (web UI, 127.0.0.1:8081 behind nginx)
│     ├── settings.json → generates /var/lib/download-machine/stack/compose.yml, runs docker compose
│     ├── JDownloader session: subscribes to JDownloader's events (long-poll)
│     │     → autostart, finished downloads → organizer, dialogs, live dashboard
│     ├── encode queue: desktop workers poll /api/encode/worker/ for jobs
│     └── VPN watcher: keeps gluetun on the saved server, refreshes its server list,
│           starts JDownloader/Firefox if a start gave up while the VPN was connecting
├── dm-share@*.service         rclone SMB mounts (optional)
└── Docker
      ├── gluetun      NordVPN, kill switch, control server on 127.0.0.1:8000
      ├── jdownloader  network of gluetun, API on 127.0.0.1:3128, downloads → /output
      └── firefox      network of gluetun
```

- **Event based:** the app doesn't poll JDownloader. It subscribes to JDownloader's events (link grabber, crawler, downloads, dialogs) and reacts within seconds; after a reconnect it catches up once. The browser gets live updates over one Server-Sent Events stream (`/api/events`).
- **JDownloader's settings stay in JDownloader:** download options, archive passwords and premium accounts are read and written live in JDownloader, which stores them in its own config folder, so they survive its restarts. Download Machine's defaults (start downloads if they were running before, skip existing files, delete archives after extraction, auto-rename extracted files) are written once, the first time JDownloader is reachable; after that your choice wins. "Ask me" isn't offered, a dialog would stop the queue.
- **One live connection per browser:** all open tabs share one `/api/events` stream through a SharedWorker. Browsers allow only 6 connections per server, so one stream per tab made pages hang with a few tabs open.
- **Organizer:** one job at a time (a folder can't be organized twice at once). With *Delete source* on and downloads and library on the same filesystem, files are moved (instant), otherwise copied with live progress. Finished packages that were handled are remembered (`state.json`), so a restart doesn't organize them again.

The app talks to gluetun and JDownloader over ports published on `127.0.0.1` only. gluetun's control server only answers with a key the app generates on first start.

### Code

| | |
|---|---|
| `dm/settings.py`, `state.py`, `log.py`, `bus.py` | settings store, runtime state, log, live event bus |
| `dm/stack.py`, `shares.py` | container stack (compose), SMB shares |
| `dm/jd/` | `api` JDownloader client, `session` event subscription, `options` JDownloader settings |
| `dm/auto/` | reactions to JDownloader events: `autostart`, `finished`, `dialogs`, `monitor` and `grabber` (live dashboard lists) |
| `dm/library/` | `names` (guessit, type), `mediainfo` (details from the file), `metadata` (TMDB lookups), `catalog` (what was organized where), `scanner` (live list), `organizer`, `plex`, `progress` |
| `dm/encode/` | `jobs` (encode queue, rules, the workers' side), `audio` (MP3) |
| `dm/vpn/` | `gluetun`, `nordvpn`, `switch`, `watcher` |
| `encoder/` | DM Encoder, the desktop worker (built for Windows and Linux by `.github/workflows/encoder.yml`) |
| `dm/web/` | Flask app, routes by topic, templates |

## Development

```bash
cd app
python3 -m venv ../venv && ../venv/bin/pip install -r requirements.txt
DM_DATA_DIR=/tmp/dm DM_PORT=8096 ../venv/bin/python -m dm
```

`DM_DATA_DIR` keeps the settings and generated files out of `/var/lib`. Careful: if Docker (or podman with its `docker` command) is installed, the app really starts the stack once a VPN login is set.

## License

MIT
