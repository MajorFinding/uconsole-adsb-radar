# uConsole ADS-B Radar

Standalone PyQt6 ATC radar application for the **ClockworkPi uConsole** with **Raspberry Pi CM5 Lite** and **Hacker Gadgets AIO v2** expansion board — inspired by [Alex-developer/ADSB-Radar](https://github.com/Alex-developer/ADSB-Radar).

- **Repository:** https://github.com/MajorFinding/uconsole-adsb-radar
- **Target Hardware:** ClockworkPi uConsole + Raspberry Pi CM5 Lite (ARM64, 5" `1280×720` non-touch display, thumb keyboard + optical trackball)
- **Target OS:** Parrot Security OS 7.5 (`echo`, LXQt/X11, ARM64) and Debian 13 (`trixie`, ARM64)
- **Dependencies:** Standard APT packages only (`python3-pyqt6`, `python3-requests`) — no C/C++ build, no `pip --break-system-packages`, no root at runtime

## Features

- **1280×720 Landscape ATC Layout & Scalable Typography:** Circular `700×720 px` `QPainter` radar scope on the left (range rings, compass bezel, sweep indicator, coastlines, customizable airports & runways, altitude-coded targets, heading vectors, trails) and a `580 px` sortable aircraft table, optional airport weather bar, and telemetry detail panel on the right. UI font size is adjustable from `+0 pt` to `+4 pt` (default `+3 pt` for crisp 5" uConsole legibility).
- **3 Color Themes & Aviation/Metric Units:** `ATC Green`, `Amber CRT`, and `Night-Dark`, with instant switching between **Aviation (`ft · kt · NM`)** and **Metric (`m · km/h · km`, `m/s`)** via `[C]` Settings, Web UI, or `[U]`.
- **Live Airport Weather (METAR):** Toggleable METAR weather strip (`[W]` key, `W:WX` button, `[C]` Settings, or Web UI) showing flight category (`VFR` / `MVFR` / `IFR` / `LIFR`), wind, temperature/dewpoint, QNH pressure, sky conditions, and raw METAR from `aviationweather.gov` (no API key required, auto-selects active/nearest airport or custom ICAO).
- **Switchable Data Sources (No API Key Required):**
  1. **Online Mode (Default):** Polls open ADS-B APIs (`adsb.fi`, `adsb.lol`, `airplanes.live`) with automatic failover. Keeps the internal AIO v2 RTL-SDR rail **OFF** to conserve battery.
  2. **Local SDR Mode (Offline / AIO v2):** Connects to local `readsb`/`dump1090` JSON (`http://127.0.0.1:8080/data/aircraft.json` or `/run/readsb/aircraft.json`) or directly to a **Mode-S Beast TCP stream (port `30005`)** with a built-in pure-Python DF17/DF18 CPR decoder. Optional `aiov2_ctl SDR on/off` power hook turns the SDR rail on only in Local mode and turns it back off on exit.
  3. **Demo Mode:** Built-in realistic traffic simulator for offline testing without Wi-Fi or antenna.
- **Customizable Airports, Runways & Local Browser Settings UI (`:8088`):**
  - Add, edit, remove, or center on custom airports and runways directly inside the app (`[C]`) or via the built-in zero-dependency web configuration page at `http://localhost:8088`.
  - All preferences are stored in `~/.config/uconsole-adsb-radar/config.json` (neutral `EDDF` default, zero personal data in code).
- **GPS Centering (`G`):** One-key centering from `gpsd` (`localhost:2947`).
- **Bilingual UI:** English (default) and German (`de`).

## Installation on uConsole (Parrot OS 7.5 / Debian 13)

```bash
# 1. Install standard APT dependencies
sudo apt update && sudo apt install -y python3-pyqt6 python3-requests

# 2. Clone the repository
git clone https://github.com/MajorFinding/uconsole-adsb-radar.git
cd uconsole-adsb-radar

# 3. Install for current user (~/.local/bin + LXQt Start Menu entry, no root required)
bash install.sh
```

*(Alternatively: `chmod +x install.sh && ./install.sh`)*

For a system-wide installation into `/usr/local/bin`:

```bash
bash install.sh --system
```

To uninstall:

```bash
bash install.sh --uninstall
# or for system-wide installs:
bash install.sh --system --uninstall
```

## Local Browser Settings UI

When running, the app serves a lightweight configuration page on `http://localhost:8088` (dual-stack `127.0.0.1` + IPv6 `::1` via Python's built-in `http.server`). You can edit coordinates, units, font size, airport METAR weather, custom airports/runways, feeds, AIO v2 SDR hook, and language from a browser and apply changes live without restarting.

Open `[C]` → *Feeds & Hardware* inside the app to check the live Web UI server status, click **Open Browser**, or switch the **Web UI Bind Interface** to `0.0.0.0` (LAN) to access the settings page from another computer on your network.

## Keyboard & Trackball Controls

| Input | Action |
| --- | --- |
| `+` / `-` or Scroll Wheel | Change range (`10 / 25 / 50 / 100 / 200` NM or km) |
| `↑` / `↓` / `Tab` / Click | Select aircraft |
| `M` | Cycle data mode (`ONLINE` → `LOCAL` → `DEMO`) |
| `T` | Cycle theme (`ATC Green` → `Amber` → `Night-Dark`) |
| `L` | Cycle labels & trails (`FULL` → `CALL` → `TRL` → `MIN`) |
| `U` | Toggle units (`NM/ft/kt` ↔ `km/m/km/h`) |
| `W` | Show / hide live Airport Weather (METAR) bar |
| `S` | Cycle sort column (Distance / Altitude / Speed / Callsign) |
| `G` | Center radar on current `gpsd` (`localhost:2947`) fix |
| `C` | Open Station, Units, Font Size, Weather, Custom Airports & Receiver Settings |
| `F` | Toggle borderless `1280×720` fullscreen |
| `Q` / `Esc` | Quit cleanly (switches off AIO v2 SDR rail if enabled by app) |

## License

Released under the [MIT License](LICENSE).
