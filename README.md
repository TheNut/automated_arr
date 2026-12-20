# automated_arr

Interactive, TRaSH-Guides-compliant `*arr` stack installer, NAS share discoverer, and auto-configurator for Ubuntu Server (tested on **Ubuntu Server 26.04.1 LTS**).

## Features

- **Guided TUI Wizard with Checkboxes ("Ticks")**: Choose upfront between **Standard Mode** (no VPN) or **Gluetun VPN Kill-Switch Mode**, then toggle which services to install or remove:
  - **Gluetun VPN** *(optional upfront mode)* — Firewall kill-switch container (`WireGuard` & `OpenVPN`) supporting **ProtonVPN, NordVPN, Surfshark, Mullvad, PIA, AirVPN**, plus **Custom WireGuard (`.conf` import) / Custom OpenVPN (`.ovpn`)**, with automatic VPN tunnel IP verification and optional NAT-PMP/PIA port forwarding for qBittorrent
  - **Radarr** (`:7878`) — Movies
  - **Sonarr** (`:8989`) — TV Shows
  - **Lidarr** (`:8686`) — Music
  - **Prowlarr** (`:9696`) — Central Indexer Manager (auto-synced to Radarr, Sonarr & Lidarr)
  - **SABnzbd** (`:8080`) — Usenet Downloader
  - **qBittorrent** (`:8081`) — Torrent Downloader (runs cleanly alongside SABnzbd with Auto TMM & TRaSH categories)
  - **Jellyfin** (`:8096`) — Media Server with automatic `/dev/dri` hardware transcoding passthrough
  - **Recyclarr** (daily cron) — Official TRaSH Guides Quality Profiles & Custom Formats sync for Radarr & Sonarr
  - **Bazarr** (`:6767`) — Automatic subtitle downloader (auto-linked to Radarr, Sonarr & unified login)
  - **Seerr** (`:5055`) — Netflix-style media request portal (official Jellyseerr successor) for Jellyfin, Radarr & Sonarr
  - **FlareSolverr** (`:8191`) — Cloudflare challenge proxy (auto-linked as a Prowlarr indexer proxy with tag `flaresolverr`)
  - **Homepage** (`:3000`) — Auto-wired dashboard with live `*arr`/downloader/Jellyfin widgets, Docker container status, and host/storage stats
- **Single Unified Login Chosen Upfront**:
  - Choose one admin username and password at the very start of the wizard — automatically applied across Radarr, Sonarr, Lidarr, Prowlarr, SABnzbd, qBittorrent, and Jellyfin so there's no per-app password setup needed later.
- **Optional Guided Indexer Setup (Prowlarr)**:
  - Tick popular Usenet indexers (**NZBgeek, NzbPlanet, DrunkenSlug, NZBFinder, DOGnzb, altHUB**, or Custom Newznab) and/or Torrent indexers (**YTS, EZTV, 1337x, Nyaa.si**, or Custom Torznab) right in the wizard — Prowlarr automatically syncs them straight into Radarr, Sonarr, and Lidarr.
- **Local or Auto-Discovered NAS Storage**:
  - Choose a local folder on your mini PC, **or** enter your NAS IP/hostname to auto-discover both **NFS** (`showmount`) and **SMB/CIFS** (`smbclient`) shares.
  - Configures boot-safe `/etc/fstab` (`x-systemd.automount,_netdev,nofail`), root-only `0600` SMB credentials, and a Docker systemd mount drop-in (`RequiresMountsFor=`) so containers never write to the local SSD if the NAS is offline.
  - When using a NAS with SABnzbd, choose whether to keep SABnzbd's `incomplete` unpack folder on the mini PC's local SSD or on the NAS share.
- **Full [TRaSH Guides](https://trash-guides.info/) Auto-Configuration**:
  - Unified `/data` container mount for instant atomic moves and hardlinks (`/data/usenet/{incomplete,complete/{movies,tv,music}}`, `/data/torrents`, `/data/media/{movies,tv,music}`).
  - Local SSD config/SQLite storage (`/opt/arr-stack/config/<app>`).
  - Jellyfin-compatible TRaSH naming schemes, `copyUsingHardlinks=true`, `downloadPropersAndRepacks=doNotPrefer`, SABnzbd TRaSH settings & categories, Prowlarr full sync, Recyclarr v8 TRaSH profiles/CFs, and Jellyfin libraries.
- **Re-runnable & Live Storage Migration**:
  - Re-run `sudo ./install.sh` anytime to add/remove apps or migrate storage (e.g. Local → NAS or NAS → Local). Existing settings are pre-selected from `/opt/arr-stack/state.json`, mounts and `docker-compose.yml` are updated cleanly, and an optional `rsync -aH` step copies or moves existing media while preserving hardlinks.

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

When you select **VPN-Protected `*arr` Stack with Gluetun kill-switch** at the start of `sudo ./install.sh`, routed containers (qBittorrent by default, and optionally Prowlarr) share Gluetun's network namespace. If the VPN drops, Gluetun's built-in firewall blocks all traffic automatically.

> **Important:** In Gluetun mode, qBittorrent's WebUI stays on `:8081` (published via Gluetun), host torrent port `6881` is closed, and Radarr/Sonarr/Lidarr are automatically configured to reach qBittorrent at `gluetun:8081`. Credentials are saved root-only (`0600`) in `/etc/arr-stack/.gluetun.env`.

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
| `/opt/arr-stack/docker-compose.yml` | Generated Compose stack |
| `/opt/arr-stack/.env` | PUID/PGID, TZ, `MEDIA_ROOT`, `CONFIG_DIR` |
| `/opt/arr-stack/state.json` | Persisted wizard selections for re-runs & migrations |
| `/opt/arr-stack/config/<app>` | App configs & SQLite databases (always on local SSD) |
| `/etc/arr-stack/.smbcredentials` | Root-only (`0600`) SMB credentials when SMB auth is used |
| `/etc/arr-stack/.gluetun.env` | Root-only (`0600`) Gluetun VPN private keys / credentials when VPN mode is enabled |
| `/etc/systemd/system/docker.service.d/arr-mounts.conf` | Ensures Docker waits for NAS mount before starting containers |

## Development & Tests

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -v
```

## Managing & Upgrading Services

All containers are managed by a single Docker Compose stack at `/opt/arr-stack/docker-compose.yml`. Configs live in `/opt/arr-stack/config/<app>` and media lives in `MEDIA_ROOT`, so stopping, recreating, or upgrading containers never deletes your data or settings.

> **Note on `sudo`:** In Standard mode, your user (added to the `docker` group) can run `docker compose` without `sudo`. In Gluetun VPN mode, `sudo` is required so Docker Compose can read the root-only `/etc/arr-stack/.gluetun.env` file.

### Start, Stop, Restart & Logs (Whole Stack)

```bash
cd /opt/arr-stack

sudo docker compose ps          # Check container status & health
sudo docker compose stop        # Stop all containers
sudo docker compose start       # Start stopped containers
sudo docker compose down        # Stop & remove containers/network (keeps configs & media)
sudo docker compose up -d       # Create & start all containers
sudo docker compose restart     # Restart all containers
sudo docker compose logs -f     # Follow live logs (Ctrl+C to exit)
```

### Control a Single Service

Valid service names: `radarr`, `sonarr`, `lidarr`, `prowlarr`, `sabnzbd`, `qbittorrent`, `jellyfin`, `recyclarr`, `bazarr`, `seerr`, `flaresolverr`, `homepage`, `gluetun`.

```bash
cd /opt/arr-stack

sudo docker compose stop radarr
sudo docker compose start radarr
sudo docker compose restart jellyfin
sudo docker compose logs -f --tail 100 qbittorrent
```

### Upgrade Containers (Docker Images)

```bash
cd /opt/arr-stack

# Upgrade the entire stack
sudo docker compose pull
sudo docker compose up -d --remove-orphans
sudo docker image prune -f      # Optional: clean up old unused images

# Or upgrade a single service (e.g. jellyfin)
sudo docker compose pull jellyfin
sudo docker compose up -d jellyfin
```

> **Gluetun note:** When upgrading or recreating `gluetun`, run `sudo docker compose up -d` for the stack (not `gluetun` alone) so containers sharing its network namespace (`qbittorrent`, and `prowlarr` if routed) re-attach cleanly.

### Upgrade the Installer Script

```bash
cd ~/automated_arr
git pull
sudo ./install.sh
```

Re-running `install.sh` preserves your `/opt/arr-stack/state.json` selections and app configs while pulling the latest images and applying any new features or Compose updates.
