# automated_arr

Interactive, TRaSH-Guides-compliant `*arr` stack installer, NAS share discoverer, and auto-configurator for Ubuntu Server (tested on **Ubuntu Server 26.04.1 LTS**).

## Features

- **Guided TUI Wizard with Checkboxes ("Ticks")**: Choose upfront between **Standard Mode** (no VPN) or **Gluetun VPN Kill-Switch Mode**, then toggle which services to install or remove:
  - **Gluetun VPN** *(optional upfront mode)* — Firewall kill-switch container (`WireGuard` & `OpenVPN`) supporting **ProtonVPN, NordVPN, Surfshark, Mullvad, PIA, AirVPN**, plus **Custom WireGuard (`.conf` import) / Custom OpenVPN (`.ovpn`)**, with automatic VPN tunnel IP verification and optional NAT-PMP/PIA port forwarding for qBittorrent
  - **Radarr** (`:7878`) — Movies
  - **Sonarr** (`:8989`) — TV Shows
  - **Lidarr** (`:8686`) — Music
  - **Chaptarr** (`:8789`, beta) — Ebooks and audiobooks (a Readarr fork)
  - **Prowlarr** (`:9696`) — Central Indexer Manager (auto-synced to Radarr, Sonarr, Lidarr & Chaptarr)
  - **SABnzbd** (`:8080`) — Usenet Downloader
  - **qBittorrent** (`:8005`) — Torrent Downloader (runs cleanly alongside SABnzbd with Auto TMM & TRaSH categories)
  - **Jellyfin** (`:8096`) — Media Server with automatic `/dev/dri` hardware transcoding passthrough
  - **Recyclarr** (daily cron) — Official TRaSH Guides Quality Profiles & Custom Formats sync for Radarr & Sonarr
  - **Bazarr** (`:6767`) — Automatic subtitle downloader (auto-linked to Radarr, Sonarr & unified login)
  - **Seerr** (`:5055`) — Netflix-style media request portal (official Jellyseerr successor) for Jellyfin, Radarr & Sonarr
  - **SeerrNG** (`:5055`) — A Seerr fork that also takes music, ebook and audiobook requests (choose this or Seerr)
  - **FlareSolverr** (`:8191`) — Cloudflare challenge proxy (auto-linked as a Prowlarr indexer proxy with tag `flaresolverr`)
  - **Homepage** (`:3000`) — Auto-wired dashboard with live `*arr`/downloader/Jellyfin widgets, Docker container status, and host/storage stats
- **Single Unified Login Chosen Upfront**:
  - Choose one admin username and password at the very start of the wizard — automatically applied across Radarr, Sonarr, Lidarr, Chaptarr, Prowlarr, SABnzbd, qBittorrent, and Jellyfin so there's no per-app password setup needed later.
- **Optional Guided Indexer Setup (Prowlarr)**:
  - Tick popular Usenet indexers (**NZBgeek, NzbPlanet, DrunkenSlug, NZBFinder, DOGnzb, altHUB**, or Custom Newznab) and/or Torrent indexers (**YTS, EZTV, 1337x, Nyaa.si**, or Custom Torznab) right in the wizard — Prowlarr automatically syncs them straight into Radarr, Sonarr, Lidarr and Chaptarr.
- **Local or Auto-Discovered NAS Storage**:
  - Choose a folder on your server (including a share or merged folder you already mount yourself), **or** enter your NAS IP/hostname to auto-discover both **NFS** (`showmount`) and **SMB/CIFS** (`smbclient`) shares.
  - Configures boot-safe `/etc/fstab` (`x-systemd.automount,_netdev,nofail`), root-only `0600` SMB credentials, and a Docker systemd mount drop-in (`RequiresMountsFor=`) so containers never write to the local SSD if the NAS is offline.
  - When using a NAS with SABnzbd, choose whether to keep SABnzbd's `incomplete` unpack folder on the mini PC's local SSD or on the NAS share.
- **Full [TRaSH Guides](https://trash-guides.info/) Auto-Configuration**:
  - Unified `/data` container mount for instant atomic moves and hardlinks (`/data/usenet/{incomplete,complete/{movies,tv,music,books}}`, `/data/torrents`, `/data/media/{movies,tv,music,books,audiobooks}`). Already have a library? Enter your own folder names (e.g. `Movie`, `TV`, `downloads`).
  - Asks which user and group IDs the apps run as, never changes the owner of existing folders, and tests writing and hardlinks as that user before any container is changed.
  - For a partly read-only library, quality upgrades can be turned off. Only newly imported files are renamed; don't use **Rename Files** in Radarr/Sonarr on old titles.
- **Books (Chaptarr)**
  - Ebooks and audiobooks each get their own folder. If an `AudioBooks` folder already exists, new audiobooks go to `AudioBooks/Other` unless you enter something else.
  - Chaptarr scans the folders it's given and adds the authors it finds, but doesn't mark their other books as wanted.
  - In Prowlarr it appears as a **Readarr** app named `Chaptarr`, because Prowlarr has no entry of its own for it.
  - If Audiobookshelf is already running, uses the same login (as an administrator), and has the audiobook folder in one of its libraries, Chaptarr is linked to it. An API key named `Chaptarr` is added there; nothing else in Audiobookshelf is changed.
- **SeerrNG instead of Seerr**
  - Untick Seerr and tick SeerrNG. It takes over Seerr's port, and Seerr's folder is kept unless you choose to delete it, so you can switch back.
  - Nothing is copied from Seerr: requests, users and settings start fresh. Movies and shows already in Radarr and Sonarr aren't affected.
  - The first run installs it. Sign in with Jellyfin, finish its setup page (skip the services step), then re-run the installer to connect Radarr, Sonarr, Lidarr, Chaptarr and Audiobookshelf.
  - Connections you add yourself in SeerrNG are left alone.
  - Comics and magazines need other apps that this installer doesn't set up.
- **Existing Jellyfin**
  - A Jellyfin stack you made yourself in `/opt/stacks/jellyfin` is kept as it is. Only its port changes, and only if you choose a new one under **Customize ports?**. Homepage is pointed at its port, and so is Seerr if it's already connected to Jellyfin through the server's address.
  - Local SSD config/SQLite storage (`/opt/stacks/<app>/config`).
  - Jellyfin-compatible TRaSH naming schemes, `copyUsingHardlinks=true`, `downloadPropersAndRepacks=doNotPrefer`, SABnzbd TRaSH settings & categories, Prowlarr full sync, Recyclarr v8 TRaSH profiles/CFs, and Jellyfin libraries.
- **Re-runnable & Live Storage Migration**:
  - Re-run `sudo ./install.sh` anytime to add/remove apps or migrate storage (e.g. Local → NAS or NAS → Local). Existing settings are pre-selected from `/opt/arr-stack/state.json`, mounts and each app's `compose.yaml` are updated cleanly, and an optional `rsync -aH` step copies or moves existing media while preserving hardlinks.

## Quick Start (on Ubuntu Server)

```bash
git clone https://github.com/automation-avenue/automated_arr.git
cd automated_arr
sudo ./install.sh
```

> **Looking for the exact version shown in the original YouTube video (pre-Gluetun)?**
> Clone the `v1.0.0` release tag instead:
> ```bash
> git clone --branch v1.0.0 https://github.com/automation-avenue/automated_arr.git
> cd automated_arr
> sudo ./install.sh
> ```

### Optional CLI Flags

- **Preview without making changes**:
  ```bash
  sudo ./install.sh --dry-run
  ```
- **Unattended / reproducible run from a JSON config**:
  ```bash
  sudo ./install.sh --config my-stack.json
  ```

## Gluetun VPN Setup & Getting Provider Credentials

When you select **VPN-Protected `*arr` Stack with Gluetun kill-switch** at the start of `sudo ./install.sh`, routed containers (qBittorrent by default; you can tick others) share the network of a Gluetun container named `vpngateway`. If the VPN drops, Gluetun's built-in firewall blocks all traffic automatically.

> **Important:** In Gluetun mode, qBittorrent's WebUI stays on `:8005` (published on `vpngateway`), host torrent port `6881` is closed, and Radarr/Sonarr/Lidarr are automatically configured to reach qBittorrent at `vpngateway:8005`. Credentials are saved root-only (`0600`) in `/opt/stacks/vpngateway/.env`. If you already have a `vpngateway` stack there, the wizard reads its settings and offers to keep its saved credentials.

### How to get credentials for each provider

- **ProtonVPN (Recommended — WireGuard + NAT-PMP Port Forwarding)**
  1. Sign in at `https://account.protonvpn.com` → **Downloads** → **WireGuard configuration**.
  2. Choose **GNU/Linux**, enable **NAT-PMP (Port Forwarding)** *(requires Proton VPN Plus/Unlimited)*, pick any server, and click **Create**.
  3. Open the `.conf` file and copy **`PrivateKey`** (or import the `.conf` file directly in the wizard).
  4. *Free tier note:* Select **Free tier** in the wizard (`FREE_ONLY=on`), though note Proton Free does not support P2P/torrenting or port forwarding.

- **NordVPN (OpenVPN Service Credentials or WireGuard)**
  1. Sign in at `https://my.nordaccount.com` → **NordVPN** → **Manual setup** → **Set up NordVPN manually**.
  2. **For OpenVPN (easiest):** Copy the **Service credentials** (**Username** and **Password** — do *not* use your regular account email/password).
  3. **For WireGuard (NordLynx):** On the same page, generate an **Access token** — the wizard can automatically exchange it for your WireGuard private key.

- **Surfshark (WireGuard or OpenVPN)**
  1. Sign in at `https://my.surfshark.com` → **VPN** → **Manual setup**.
  2. **WireGuard:** Generate a keypair, download a `.conf` file, and provide **`PrivateKey`** + IPv4 **`Address`** (e.g. `10.14.0.2/16`), or import the `.conf` file directly.
  3. **OpenVPN:** Use the manual setup **Service Username** and **Password**.

- **Mullvad (WireGuard)**
  1. Sign in at `https://mullvad.net/account` → **WireGuard configuration** → generate a key and download the `.conf` file.
  2. Provide **`PrivateKey`** and the IPv4 **`Address`** (e.g. `10.x.x.x/32`), or import the `.conf` file directly in the wizard.

- **Private Internet Access / PIA (OpenVPN + Native Port Forwarding)**
  1. Use your PIA account username (e.g. `p1234567`) and password.
  2. Leave **Port Forwarding** enabled in the wizard and optionally enter a region (e.g. `CA Toronto`, `Netherlands`).

- **AirVPN (WireGuard or OpenVPN + Static Port Forwarding)**
  1. Go to **Client Area → Config Generator** to get a WireGuard `.conf` (or OpenVPN credentials).
  2. Optionally reserve a forwarded port at `https://airvpn.org/ports` and enter it when prompted.

- **Custom WireGuard / Custom OpenVPN**
  - **Custom WireGuard:** Import any provider's `.conf` file directly (or enter `PrivateKey`, `Address`, `PublicKey`, and numeric `Endpoint IP:Port`).
  - **Custom OpenVPN:** Point the wizard to your `.ovpn` file (must use a numeric server IP, not a hostname) plus optional username/password.

### Verifying your VPN tunnel & kill-switch

At the end of installation, the Verification Dashboard automatically queries the public IP from **inside** qBittorrent and confirms `VPN IP ≠ Host IP`. To verify BitTorrent peer/tracker traffic directly, paste the free **Torrent Address Detection** magnet link from `https://ipleak.net` into qBittorrent — the page will display your VPN IP instead of your home ISP IP.

## Architecture & Paths on Server

| Path | Purpose |
| :--- | :--- |
| `/opt/stacks/<app>/compose.yaml` | One stack per app (its own Dockge entry) |
| `/opt/stacks/<app>/.env` | That app's values (root-only). Holds `QBT_USER`/`QBT_PASS` for qBittorrent and the VPN login for `vpngateway` |
| `/opt/stacks/<app>/config` | That app's settings & SQLite databases (always on local SSD) |
| `/opt/stacks/qbittorrent/qbittorrent/config` | qBittorrent settings |
| `/opt/stacks/vpngateway/gluetun` | Gluetun data |
| `/opt/arr-stack/state.json` | Persisted wizard selections for re-runs & migrations |
| `/etc/arr-stack/.smbcredentials` | Root-only (`0600`) SMB credentials when SMB auth is used |
| `/etc/systemd/system/docker.service.d/arr-mounts.conf` | Ensures Docker waits for a NAS mount made by the installer |
| `/etc/systemd/system/docker.service.d/arr-media-wait.conf` | Makes Docker wait up to 3 minutes at boot for a media folder on a mount you made yourself (runs `/opt/arr-stack/wait-for-media.sh`) |
| `/etc/systemd/system/vpngateway-watch.service` | Recreates VPN apps after the gateway restarts (runs `/usr/local/bin/vpngateway-watch`). Removed if you turn the VPN off |

## Finding out why apps are slow

Run this on the server while the apps feel slow:

```bash
sudo python3 tools/diagnose.py
```

It takes 2 to 5 minutes and changes nothing in your apps. It times DNS, internet access, disks, media folders and each app, reads the last 24 hours of container logs (`--hours 48` for longer), and lists the most likely causes first. The results go in a new `arr-diagnostics-<date>` folder, which git ignores: `summary.txt` and one file per app in `logs`. You and your group can open them; add `--group multimedia` to give them to another group instead. Passwords, keys, tokens, email addresses and public IP addresses are removed, but look the files over before you share them.

## Development & Tests

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -v
```

## Managing & Upgrading Services

Each app is its own Compose stack in `/opt/stacks/<app>`. In [Dockge](https://github.com/louislam/dockge), choose **Scan Stacks Folder** and each app appears as its own entry. Dockge itself is not installed by this script.

From the command line:

```bash
cd /opt/stacks/radarr
sudo docker compose ps
sudo docker compose restart
sudo docker compose logs -f --tail 100
sudo docker compose pull && sudo docker compose up -d   # Upgrade
```

`sudo` is needed because each `.env` is readable by root only.

- **When `vpngateway` restarts or is redeployed,** the apps behind it lose their network until they are recreated. The `vpngateway-watch` service does this within a minute or two of the gateway reconnecting, for every stack that contains `network_mode: container:vpngateway`. Stacks you took **Down** are left alone, but apps you only stopped are started again. See what it did with `sudo journalctl -u vpngateway-watch`.
- **Ports of VPN-routed apps** are published in the `vpngateway` stack, not in the app's own stack.
- **Changing ports:** re-run the installer and answer **Yes** to **Customize ports?**. It updates the links between apps and the Homepage dashboard too. Ports you changed in Dockge are picked up as the current values. qBittorrent has to use the same port inside and outside its container, so change that one through the installer.
- **Your edits:** re-running the installer rewrites `compose.yaml`. A changed file is first saved as `compose.yaml.bak-<date>`. Your own lines in `.env`, and extra ports and variables on `vpngateway`, are kept.
- **Deleting a stack in Dockge** removes its whole folder, including the app's settings. Use **Stop** or **Down** if you want to keep them.
- **qBittorrent login:** change `QBT_USER` / `QBT_PASS` in its `.env` and redeploy. A password changed in the Web UI is reset at the next start. Re-run the installer too, so the other apps get the new login.

### Upgrade the Installer Script

```bash
cd ~/automated_arr
git pull
sudo ./install.sh
```

Re-running `install.sh` preserves your `/opt/arr-stack/state.json` selections and app configs while pulling the latest images and applying any new features or Compose updates.
