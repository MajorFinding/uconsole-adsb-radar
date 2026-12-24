# uConsole ADS-B Radar

PyQt6 ATC radar desktop application for the **ClockworkPi uConsole** with **Raspberry Pi CM5 Lite** and **Hacker Gadgets AIO v2** expansion board — inspired by [Alex-developer/ADSB-Radar](https://github.com/Alex-developer/ADSB-Radar) and tailored for **`aiov2_ctl`** and the optimized [MajorFinding/uconsole-cm5-aio-setup](https://github.com/MajorFinding/uconsole-cm5-aio-setup) (Zero-Autostart hardware rail management).

- **Repository:** https://github.com/MajorFinding/uconsole-adsb-radar
- **Target Hardware:** ClockworkPi uConsole + Raspberry Pi CM5 Lite (ARM64, 5" `1280×720` non-touch display, thumb keyboard + optical trackball) + Hacker Gadgets AIO v2
- **Target OS:** Parrot Security OS 7.5 (`echo`, LXQt/X11, ARM64) and Debian 13 (`trixie`, ARM64)

## Dependencies & AIO v2 Integration

No C/C++ compilation, no `pip --break-system-packages`, and no root privileges at runtime.

| Package / Tool | Scope | Purpose |
| --- | --- | --- |
| `python3-pyqt6`, `python3-requests` | **Required (APT)** | PyQt6 radar GUI, OpenStreetMap tiles, METAR weather, online ADS-B feeds, Planespotters.net details |
| `readsb` + `rtl-sdr` | **Optional (APT — Local SDR mode)** | On-demand 1090 MHz RTL-SDR decoding (Zero-Autostart; `readsb.service` stays disabled). On Debian 13 / Parrot 7.5 where APT `readsb` is built without native `rtlsdr`, the app automatically runs an `rtl_sdr \| readsb --device-type ifile` pipeline. |
| `aiov2_ctl` ([uconsole-cm5-aio-setup](https://github.com/MajorFinding/uconsole-cm5-aio-setup)) | **Optional (Recommended on AIO v2)** | Automatically switches AIO v2 `SDR` and `GPS` GPIO power rails on/off (+2 s USB enumeration wait), uses non-root `20-rtlsdr.rules` and scoped Polkit `gpsd` control. |
| `gpsd` | **Optional (GPS)** | Queries live GPS fix via `localhost:2947` (automatically falls back to direct NMEA on `/dev/serial0` / `/dev/ttyAMA0` if `gpsd` is not installed). |

## Features

- **1280×720 Landscape ATC Layout & Scalable Typography:** Circular `700×720 px` `QPainter` radar scope on the left (range rings, compass bezel, sweep indicator, coastlines, customizable airports & runways, altitude-coded targets, heading vectors, trails) and a `580 px` sortable aircraft table, optional airport weather bar, and telemetry detail panel on the right. UI font size is adjustable from `+0 pt` to `+4 pt` (default `+3 pt` for crisp 5" uConsole legibility).
- **OpenStreetMap Radar Map Underlay + Opacity Slider:** Toggle an OpenStreetMap map layer underneath the radar scope (`[B]` key, `B:MAP` button, `[C]` Settings, or Web UI `General`). Includes a **0–100% Opacity slider**, `Dark ATC Tint` vs `Original OSM` style, and support for **100% offline map tiles** (`{z}/{x}/{y}.png` or `.mbtiles` placed in `~/.local/share/uconsole-adsb-radar/tiles`).
- **Aircraft Details Popup (Planespotters.net):** Click the **Details** button directly left of the `SQK` field to open an aircraft popup loading live aircraft photography via the official **Planespotters.net Public Photo API** (kept in RAM only) and registration/operator/route details via **hexdb.io**.
- **3 Color Themes & Aviation/Metric Units:** `ATC Green`, `Amber CRT`, and `Night-Dark`, with instant switching between **Aviation (`ft · kt · NM`)** and **Metric (`m · km/h · km`, `m/s`)** via `[C]` Settings, Web UI, or `[U]`.
- **Live Airport Weather (METAR):** Toggleable METAR weather strip (`[W]` key, `W:WX` button, `[C]` Settings, or Web UI) showing flight category (`VFR` / `MVFR` / `IFR` / `LIFR`), wind, temperature/dewpoint, QNH pressure, sky conditions, and raw METAR from `aviationweather.gov` (no API key required, auto-selects active/nearest airport or custom ICAO).
- **Switchable Data Sources (No API Key Required):**
  1. **Online Mode (Default):** Choose your preferred open ADS-B API (`Airplanes.live`, `ADSB.lol`, or `ADSB.fi`) with optional automatic failover. Keeps the internal AIO v2 RTL-SDR rail **OFF** to conserve battery.
  2. **Local SDR Mode (Zero-Autostart / Hacker Gadgets AIO v2):** Connects to **Mode-S Beast TCP (`127.0.0.1:30005`)** via the built-in pure-Python DF17/DF18 CPR decoder or `readsb`/`dump1090` `aircraft.json`. Tailored for `aiov2_ctl` and `uconsole-cm5-aio-setup`: enables the SDR rail with a 2-second USB enumeration wait, launches `readsb` (or automatically `rtl_sdr | readsb --device-type ifile` on Debian 13 / Parrot 7.5) as a temporary non-root child process, and powers everything back off on exit.
  3. **Demo Mode:** Built-in realistic traffic simulator for offline testing without Wi-Fi or antenna.
- **4-Section Local Browser Settings UI (`http://localhost:8088`):**
  - **General:** Language, Units, Font Size (`+0..+4 pt`), Weather ICAO, display toggles, **OSM Map Underlay & Opacity Slider**, offline tile folder, and Web UI bind/port.
  - **Custom Airport & Runway:** Search built-in airports + runways by city, name, ICAO, or IATA, optionally download the full global OurAirports database into `~/.cache/uconsole-adsb-radar/` (outside the repo), or add/edit custom runways saved to `~/.config/uconsole-adsb-radar/config.json`.
  - **Data Sources:** 2×2 card picker for `Airplanes.live`, `ADSB.lol`, `ADSB.fi`, and `Local SDR receiver` + AIO v2 hardware hooks.
  - **Location:** 2×2 card picker for `Manual`, `uConsole GPS`, `Airport`, and `Place search` + **Startup Range** + interactive zero-dependency OpenStreetMap slippy map (served via `/tiles/{z}/{x}/{y}.png` with offline tile/`.mbtiles` support).
- **uConsole AIO v2 GPS Integration (`G`):** Turns on the AIO v2 GPS rail (`aiov2_ctl GPS on` + 2s wait), starts `gpsd` via Polkit if needed, queries `localhost:2947`, and automatically falls back to direct NMEA UART parsing on `/dev/serial0` / `/dev/ttyAMA0`.

## Installation on uConsole (Parrot OS 7.5 / Debian 13)

```bash
# 1. Clone the repository
git clone https://github.com/MajorFinding/uconsole-adsb-radar.git
cd uconsole-adsb-radar

# 2. Run the installer (~/.local/bin + 2 LXQt Start Menu entries)
#    Prompts to check & install missing APT packages (python3-pyqt6, python3-requests, readsb, rtl-sdr)
#    and automatically disables readsb.service autostart (Zero-Autostart).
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

## Two Start Menu Shortcuts & Local Browser Settings UI

`install.sh` installs two Freedesktop/LXQt Start Menu entries:

1. **uConsole ADS-B Radar** — Launches the PyQt6 radar window directly.
2. **uConsole ADS-B Web UI** — Runs `uconsole-adsb-radar-webui`, automatically starts the radar app if port `8088` is not yet listening, and opens `http://localhost:8088` directly in **Firefox** (`firefox` / `firefox-esr` / `xdg-open`).

Open `[C]` → *Data Sources & Hardware* inside the app to check the live Web UI server status, click **Open in Firefox**, or switch the **Web UI Bind Interface** to `0.0.0.0` (LAN) to configure the radar from another computer on your network.

## Offline OpenStreetMap Tiles

By default, map tiles are loaded from `~/.local/share/uconsole-adsb-radar/tiles` first and fetched from OpenStreetMap online when available (cached under `~/.cache/uconsole-adsb-radar/tiles`). For 100% offline flights/field use, place either:

- Standard Slippy-Map PNG folders: `~/.local/share/uconsole-adsb-radar/tiles/{z}/{x}/{y}.png`, **or**
- Any raster **`.mbtiles`** file (e.g. `europe.mbtiles`) directly inside `~/.local/share/uconsole-adsb-radar/tiles/`

Both the **Radar Scope Map Underlay (`[B]`)** and the **Web UI Location Map** automatically use your local tiles or `.mbtiles` file.

## Keyboard & Trackball Controls

| Input | Action |
| --- | --- |
| `+` / `-` or Scroll Wheel | Change range (`4 km [1/2/3/4 km]`, `10`, `25`, `50`, `100`, `200` NM — plus custom Ring 1–4 radii in `[C]` / Web UI) |
| `↑` / `↓` / `Tab` / Click | Select aircraft |
| `M` | Cycle data mode (`ONLINE` → `LOCAL` → `DEMO`) |
| `T` | Cycle theme (`ATC Green` → `Amber` → `Night-Dark`) |
| `L` | Cycle labels & trails (`FULL` → `CALL` → `TRL` → `MIN`) |
| `U` | Toggle units (`NM/ft/kt` ↔ `km/m/km/h`) |
| `B` | Toggle OpenStreetMap radar map underlay |
| `W` | Show / hide live Airport Weather (METAR) bar |
| `S` | Cycle sort column (Distance / Altitude / Speed / Callsign) |
| `G` | Center radar on uConsole AIO v2 GPS (`gpsd` / UART NMEA) |
| `C` | Open Station, Map, Custom Airports & Receiver Settings |
| `F` | Toggle borderless `1280×720` fullscreen |
| `Q` / `Esc` | Quit cleanly (stops on-demand decoder & switches off AIO v2 SDR/GPS rails if enabled by app) |

## License

Released under the [MIT License](LICENSE).
