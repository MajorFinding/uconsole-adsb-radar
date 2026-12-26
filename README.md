# uConsole ADS-B Radar

PyQt6 ATC radar desktop application for the **ClockworkPi uConsole** with **Raspberry Pi CM5 Lite** and **Hacker Gadgets AIO v2** expansion board — inspired by [Alex-developer/ADSB-Radar](https://github.com/Alex-developer/ADSB-Radar) and tailored for **`aiov2_ctl`** and the optimized [MajorFinding/uconsole-cm5-aio-setup](https://github.com/MajorFinding/uconsole-cm5-aio-setup) (Zero-Autostart hardware rail management).

- **Repository:** https://github.com/MajorFinding/uconsole-adsb-radar
- **Target Hardware:** ClockworkPi uConsole + Raspberry Pi CM5 Lite (ARM64, 5" `1280×720` non-touch display, thumb keyboard + optical trackball) + Hacker Gadgets AIO v2
- **Target OS:** Parrot Security OS 7.5 (`echo`, LXQt/X11, ARM64) and Debian 13 (`trixie`, ARM64)

## Screenshots

<table>
  <tr>
    <td><img src="https://github.com/user-attachments/assets/73d3a694-a1e3-4e09-8e69-51d469b24d17" width="400" alt="screenshot 1"></td>
    <td><img src="https://github.com/user-attachments/assets/c085222e-f7f9-4f74-b47c-554d04e764b4" width="400" alt="screenshot 2"></td>
  </tr>
  <tr>
    <td><img src="https://github.com/user-attachments/assets/e6f5d7de-7971-42d7-8f7b-977ee5f6937a" width="400" alt="screenshot 3"></td>
    <td><img src="https://github.com/user-attachments/assets/6717bd0b-3402-4d87-b137-48bdd5e1efe7" width="400" alt="screenshot 4"></td>
  </tr>
</table>


## Dependencies & AIO v2 Integration

No C/C++ compilation, no `pip --break-system-packages`, and no root privileges at runtime.

| Package / Tool | Scope | Purpose |
| --- | --- | --- |
| `python3-pyqt6`, `python3-requests` | **Required (APT)** | PyQt6 radar GUI, OpenStreetMap tiles, METAR weather, online ADS-B feeds, Planespotters.net details |
| `readsb` + `rtl-sdr` | **Optional (APT — Local SDR mode)** | On-demand 1090 MHz RTL-SDR decoding (Zero-Autostart; `readsb.service` stays disabled). On Debian 13 / Parrot 7.5 where APT `readsb` is built without native `rtlsdr`, the app automatically runs an `rtl_sdr \| readsb --device-type ifile` pipeline. |
| `aiov2_ctl` ([uconsole-cm5-aio-setup](https://github.com/MajorFinding/uconsole-cm5-aio-setup)) | **Optional (Recommended on AIO v2)** | Automatically switches AIO v2 `SDR` and `GPS` GPIO power rails on/off (+2 s USB enumeration wait), uses non-root `20-rtlsdr.rules` and scoped Polkit `gpsd` control. |
| `gpsd` | **Optional (GPS)** | Queries live GPS fix via `localhost:2947` (automatically falls back to direct NMEA on `/dev/serial0` / `/dev/ttyAMA0` if `gpsd` is not installed). |

## Features

- **1280×720 Landscape ATC Layout & Scalable Typography:** Circular `700×720 px` `QPainter` radar scope on the left (range rings, compass bezel, sweep indicator, coastlines, customizable airports & runways with **IATA/ICAO** labels like `FRA/EDDF`, altitude-coded targets, heading vectors, trails) and a `580 px` sortable aircraft table, optional airport weather bar, and compact selected-aircraft detail panel on the right. UI font size is adjustable from `+0 pt` to `+4 pt` (default `+3 pt` for crisp 5" uConsole legibility).
- **Aircraft Type in Callsign Column:** Displays the ICAO aircraft type (e.g. `A320`, `B748`, `C172`) directly next to each callsign in the aircraft table at every font size — including automatic non-blocking `hexdb.io` enrichment when local SDR/Beast targets omit type codes.
- **Follow Mode & Continuous Right-Click Panning:**
  - Click **Follow** in the selected-aircraft panel to continuously center the radar on the selected target (`FLW <callsign>` shown in status bar and scope HUD).
  - Hold the **right mouse button** and drag anywhere on the radar scope to smoothly pan the radar center to any location independently of the configured airport or GPS position.
- **Custom Radar Rings (R1–R4) & Airport Zoom:** Includes a dedicated **4 km airport zoom step** (`1 / 2 / 3 / 4 km` rings) for busy hubs, plus individual editable Ring 1–4 radii (with one-click `Preset 1-2-3-4`) in both `[C]` Settings and the Web UI.
- **OpenStreetMap Radar Map Underlay + Opacity & Styles:** Toggle an OpenStreetMap layer underneath the radar scope (`[B]`, `B:MAP`, `[C]` Settings, or Web UI `General`) with a **0–100% Opacity slider**, 3 visual styles (**`Dark ATC Tint`**, **`Original OpenStreetMap`**, and **`No Tint`** without any color overlay), and **100% offline tile support** (`{z}/{x}/{y}.png` or `.mbtiles` in `~/.local/share/uconsole-adsb-radar/tiles`).
- **Exclude ICAO Types Filter:** Hide clutter from both the aircraft list and the radar scope via **General → Exclude ICAO Types**: checkboxes for **`GND`** (ground vehicles + ADS-B emitter categories `C1`/`C2`), **`TWR`** (fixed obstacles/towers + category `C3`), plus two **`Custom 1` / `Custom 2`** fields with individual toggle checkboxes (e.g. `GLID`, `BALL`, `EC35`).
- **Aircraft Details Popup (Planespotters.net):** Press `Enter` or click **Details** to open a compact popup showing `SQK` & `HEX` in the header, live aircraft photography via the official **Planespotters.net Public Photo API** (kept in RAM only), a 2-column metadata grid (`Operator / Airline` + 3-line `Route: ICAO · IATA · Cities` on the left; `Aircraft Type`, `Manufacturer`, `Registration` on the right), and a crisp 2-line live telemetry footer (`ALT · SPD · HDG · DIST` / `V/S · POS`).
- **3 Color Themes & Aviation/Metric Units:** `ATC Green`, `Amber CRT`, and `Night-Dark`, with instant switching between **Aviation (`ft · kt · NM`)** and **Metric (`m · km/h · km`, `m/s`)** via `[U]`, `[C]` Settings, or Web UI.
- **Live Airport Weather (METAR):** Toggleable METAR strip (`[W]`, `W:WX`, `[C]`, or Web UI) showing `IATA/ICAO`, flight category (`VFR` / `MVFR` / `IFR` / `LIFR`), wind, temperature/dewpoint, QNH pressure, sky conditions, and raw METAR from `aviationweather.gov` (no API key required).
- **Switchable Data Sources (No API Key Required):**
  1. **Online Mode (Default):** Choose your preferred open ADS-B API (`Airplanes.live`, `ADSB.lol`, or `ADSB.fi`) with optional automatic failover. Keeps the internal AIO v2 RTL-SDR rail **OFF** to maximize battery life.
  2. **Local SDR Mode (Zero-Autostart / Hacker Gadgets AIO v2):** Connects to **Mode-S Beast TCP (`127.0.0.1:30005`)** via the built-in pure-Python DF17/DF18 CPR & emitter-category decoder or `readsb`/`dump1090` `aircraft.json`. Tailored for `aiov2_ctl` and `uconsole-cm5-aio-setup`: powers the SDR rail (+2 s USB wait), launches `readsb` (or automatically `rtl_sdr | readsb --device-type ifile` on Debian 13 / Parrot 7.5) as a temporary non-root child process, and powers everything back off on exit.
  3. **Demo Mode:** Built-in realistic traffic simulator for offline testing without Wi-Fi or antenna.
- **Dedicated `[C] → GPS` Tab (AIO v2 GPS Control):** Activate/deactivate the AIO v2 GPS rail (`aiov2_ctl GPS on` + 2 s wait), watch the live timestamped `gpsd` / UART NMEA status log, inspect the acquired **Current Location**, and click **Use GPS Position** to center the radar (`GPS Position` shown in status bar and HUD).
- **5-Section Local Browser Settings UI (`http://localhost:8088`):**
  - **General:** Language (`EN`/`DE`), Units, Font Size (`+0..+4 pt`), Weather ICAO, display toggles, **Exclude ICAO Types** (`GND/C1-C2`, `TWR/C3`, `Custom 1 & 2`), **OSM Map Underlay & Opacity/Style**, **Custom Radar Rings (R1–R4)**, offline tile folder, and Web UI bind/port.
  - **Custom Airport & Runway:** Displays **IATA** and **ICAO** columns, searches built-in airports + runways by city, name, ICAO, or IATA, optionally downloads the global OurAirports database into `~/.cache/uconsole-adsb-radar/`, and manages custom runways in `~/.config/uconsole-adsb-radar/config.json`.
  - **Data Sources:** 2×2 card picker for `Airplanes.live`, `ADSB.lol`, `ADSB.fi`, and `Local SDR receiver` + AIO v2 hardware hooks.
  - **Location:** 2×2 card picker for `Manual`, `uConsole GPS`, `Airport`, and `Place search` + **Startup Range** + interactive zero-dependency OpenStreetMap slippy map (served via `/tiles/{z}/{x}/{y}.png` with offline tile/`.mbtiles` support).
  - **Give tip:** Direct link to support the creator on Ko-fi (also available as a tab in the `[C]` settings dialog).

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

## Keyboard, Trackball & Mouse Controls

| Input | Action |
| --- | --- |
| `+` / `-` or Scroll Wheel | Change range (`4 km [1/2/3/4 km]`, `10`, `25`, `50`, `100`, `200` NM — plus custom Ring 1–4 radii in `[C]` / Web UI) |
| Right-Click + Drag (Scope) | Continuously pan the radar center anywhere on the map |
| `↑` / `↓` / `Tab` / Left-Click | Select aircraft in the list or directly on the radar scope |
| `Enter` / **Details** button | Open Aircraft Details popup (Planespotters.net photo, `SQK`, `HEX`, route & telemetry) |
| **Follow** button | Toggle Follow mode — continuously center radar on the selected aircraft |
| `S` | Cycle sort column (Distance / Altitude / Speed / Callsign) |
| `M` | Cycle data mode (`ONLINE` → `LOCAL` → `DEMO`) |
| `T` | Cycle color theme (`ATC Green` → `Amber` → `Night-Dark`) |
| `L` | Cycle labels & trails (`FULL` → `CALL` → `TRL` → `MIN`) |
| `U` | Toggle units (`NM/ft/kt` ↔ `km/m/km/h`) |
| `B` | Toggle OpenStreetMap radar map underlay |
| `W` | Show / hide live Airport Weather (METAR) bar |
| `C` | Open Settings dialog (*General & Map*, *Airports & Runways*, *Data Sources & Hardware*, *GPS*, *Give tip*) |
| `F` | Toggle borderless `1280×720` fullscreen |
| `Q` / `Esc` | Close active popup/dialog or quit cleanly (stops on-demand decoder & switches off AIO v2 SDR/GPS rails if enabled by app) |

## Support

If you enjoy using **uConsole ADS-B Radar** and find it useful, you can support the creator with a small tip on Ko-fi:

- https://ko-fi.com/majorfinding

## License

Released under the [MIT License](LICENSE).
