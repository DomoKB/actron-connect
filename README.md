# Actron Connect for Home Assistant

[![Validate](https://github.com/DomoKB/actron-connect/actions/workflows/validate.yml/badge.svg)](https://github.com/DomoKB/actron-connect/actions/workflows/validate.yml)

Local-first Home Assistant custom integration for **ActronAir** ducted air conditioners equipped with the legacy **ActronConnect Wi-Fi module** (`ACM` / `ICAMOD`).

Control power, HVAC mode, target temperature, fan speed, up to 8 airflow zones, and start/stop timers **100% locally over your LAN** with no cloud account, no internet requirement, and sub-100ms polling — with optional legacy ActronAir Cloud fallback if needed.

![Actron Aircon Dashboard](docs/dashboard.png)

## Supported Models & Hardware

### Supported (ActronConnect Wi-Fi Module)

This integration is for **ActronAir ducted systems** fitted with the external **ActronConnect Wi-Fi module** (originally used with the discontinued ActronConnect mobile app and `actronair.com.au/aconnect` web portal, typically using a Microchip `00:1E:C0` Wi-Fi radio and firmware such as `V0.18G`):

- **Classic** (selected post mid-October 2013 models with ActronConnect module support; excludes base models without ActronConnect such as SRA230/SRA260)
- **ESP Plus** (Series 1 and supported Series 2 models with ActronConnect module)
- **ESP Ultima**
- **Platinum Plus**
- **Platinum Ultima**

### Not Supported

These newer ActronAir platforms have built-in Wi-Fi inside the wall controller and use different APIs:

- **ActronAir Neo / Neo Connect**
- **ActronAir Que** *(Note: ActronAir happens to host the legacy ActronConnect cloud endpoints on `que.actronair.com.au`, which can cause confusion — this integration is for the external **ActronConnect** Wi-Fi module, not Que touchscreen controllers.)*

### 5-Second Local Compatibility Check

Before installing, find your ActronConnect Wi-Fi module's local IP address in your router's DHCP client list (often listed as a Microchip MAC starting with `00:1E:C0`) and open:

```text
http://<your-actron-ip>/6.json
```

If your browser returns JSON containing `isOn`, `setPoint`, `roomTemp_oC`, and `enabledZones`, **Local LAN Mode will work out of the box**.

> **Tip:** Pin your ActronConnect module's MAC address to a static DHCP IP reservation in your router so its IP address never changes after a reboot.

## Features

- **100% Local LAN Control (Recommended)** — talks directly to `http://<ip>/1.json`, `/4.json`, `/5.json`, and `/6.json` (never reads `/2.json`, which holds Wi-Fi credentials).
- **Zero UI Snap-Back** — serialized local requests with a short convergence overlay smoothly handle the Actron wall controller's ~4–6 second internal bus sync, so rapid changes (e.g., turning on Cool + changing setpoint, or toggling multiple zones back-to-back) never clobber each other.
- **Full UI Setup & Options** — configure Local LAN or legacy Cloud directly in Home Assistant (**Settings → Devices & services → Add integration**), plus **Configure** and **Reconfigure** to edit host, poll interval, zone count, and custom zone names anytime.
- **Entities Created**:
  - `climate.<name>_main` — Power, HVAC modes (`off`, `auto`, `heat`, `cool`, `fan_only`), live `hvac_action` (`cooling`, `heating`, `idle`, `fan`, `off` driven by real compressor activity), target temperature (`16–30°C`, `0.5°C` step), fan modes (`low`, `medium`, `high`), atomic `hvac_mode` + `temperature` support, plus diagnostic attributes (`control_mode`, `local_host`, `zones_open`, `zones_total`, `is_in_esp_mode`, `fan_continuous`, `error_code`).
  - `switch.<name>_zone_1..N` — Individual zone switches for your exact configured zone count (1–8), with `zone_number` and `zone_name` attributes for automatic dashboard discovery.
  - `sensor.<name>_room_temperature` — Indoor room temperature (`°C`, `temperature` device class, `measurement` state class).
  - `sensor.<name>_compressor_activity` — Live compressor state (`heating`, `cooling`, `off`).
  - `sensor.<name>_timer_minutes` — Active timer countdown in minutes (with `will_turn_on` attribute).
- **Services**: `actron_connect.refresh`, `actron_connect.set_timer`, `actron_connect.cancel_timer`, `actron_connect.rename_zone`, `actron_connect.set_zone_count`, `actron_connect.raw_emit`, plus local Wi-Fi provisioning helpers.

## Install

### Option 1: HACS (Recommended)

1. Open **HACS → Integrations → ⋮ (top right) → Custom repositories**.
2. Add `https://github.com/DomoKB/actron-connect` with category **Integration**.
3. Search for **Actron Connect**, download it, and restart Home Assistant.

### Option 2: Manual Install

1. Download **Source code (zip)** from the [latest release](https://github.com/DomoKB/actron-connect/releases/latest) (or clone this repo).
2. Copy `custom_components/actron_connect` into your Home Assistant `/config/custom_components/` directory.
3. Restart Home Assistant.

### Install with Codex, Claude, or Gemini

Copy this prompt into your assistant of choice:

```text
Install Actron Connect in my Home Assistant from https://github.com/DomoKB/actron-connect.

Use your existing access to my Home Assistant configuration (or guide me step by step if you don't have file access). Copy custom_components/actron_connect into /config/custom_components/actron_connect, validate the configuration, restart Home Assistant, and help me add the Actron Connect integration in Local LAN mode using my ActronConnect Wi-Fi module's local IP address.
```

## Setup

### UI Setup (Recommended)

1. Go to **Settings → Devices & services → Add integration** and search for **Actron Connect**.
2. Choose **Local LAN (Recommended — no cloud required)** (or **Legacy Actron Cloud** if your unit is not reachable on your local LAN).
3. For Local LAN, enter:
   - **Actron Connect IP address or hostname** (e.g. `192.168.1.50`)
   - **Device name** (default `Actron Connect`)
   - **Poll interval** (default `10` seconds, min `5` seconds)
   - **Number of zones** (`1–8`)
   - **Zone names** (optional comma-separated list, e.g. `Living, Bedrooms, Kitchen, Study`; leave blank for `Zone 1..N`)
4. Click **Submit** — Home Assistant verifies live connectivity to `/6.json` and creates your device and entities automatically.
5. Update your IP, poll interval, zone count, or zone names anytime from **Configure** on the integration card, or switch between Local LAN and Cloud via **Reconfigure**.

### YAML Configuration (Optional / Backwards-Compatible)

You can also configure the integration in `configuration.yaml` (no cloud credentials required in local mode):

```yaml
actron_connect:
  local_host: 192.168.1.50
  scan_interval: 10
  zone_count: 4
  zone_names:
    - Living
    - Bedrooms
    - Kitchen
    - Study
```

Legacy cloud YAML configuration remains supported if `local_host` is omitted:

```yaml
actron_connect:
  email: !secret actron_email
  password: !secret actron_password
  scan_interval: 20
```

## Dashboards (Auto-Detecting Zones)

Two ready-to-use dashboards are included in `examples/`:

1. **[`examples/actron_dashboard.yaml`](examples/actron_dashboard.yaml)** *(Polished 3-column Sections dashboard)*:
   - Dynamic mode-colored hero banner & status chips (Room Temp, Compressor, Timer, green `Local · Refresh` LAN chip)
   - Main Thermostat with mode/fan icons and clear usage legend
   - **Auto-Detecting Airflow Zones** powered by `custom:auto-entities` + `zone_number`/`zone_name` attributes — automatically renders your exact zones (whether 2, 4, 6, or 8) with your custom names, in order, with zero manual zone editing!
   - Self-explanatory One-Tap Presets (`Cool 22°C`, `Heat 21°C`, `Fan Med`) and dynamic `Start/Stop in 30m/60m` + `Cancel Timer` buttons
   - 24h Room Climate gradient ApexChart + 24h Compressor Activity history bar
   - *Requires HACS cards:* Mushroom, Auto-Entities, Button Card, ApexCharts Card, and Card Mod.
2. **[`examples/actron_dashboard_native.yaml`](examples/actron_dashboard_native.yaml)** *(Zero custom cards)*:
   - Built entirely with native Home Assistant cards (`thermostat`, `entity-filter`, `entities`, `button`, `history-graph`).

To import either dashboard: create a new dashboard in Home Assistant, open **Edit → ⋮ → Raw configuration editor**, paste the YAML, and save.

## Services

| Service | Data | Description |
|---|---|---|
| `actron_connect.refresh` | *(optional `entry_id`)* | Force an immediate poll from the unit. |
| `actron_connect.set_timer` | `minutes: 30` | Start an on/off timer (starts AC if currently off, stops AC if currently on). |
| `actron_connect.cancel_timer` | *(optional `entry_id`)* | Cancel the active timer. |
| `actron_connect.rename_zone` | `zone_index: 0`, `name: Living` | Rename a zone (in-memory in local mode; update Options or YAML to persist). |
| `actron_connect.set_zone_count` | `zone_count: 4` | Update active zone count. |
| `actron_connect.raw_emit` | `guid: "4"`, `data: {...}` | Send a raw `DA` JSON payload to a local endpoint (`4` or `5`) or Ninja GUID. |

## Local HTTP Protocol Notes

The ActronConnect Wi-Fi module exposes a lightweight HTTP server on port 80:

- `GET /1.json` (`/identify.json`) — Device ID, BlockID, firmware version (read once on startup)
- `GET /6.json` — Live state (`isOn`, `mode`, `fanSpeed`, `setPoint`, `roomTemp_oC`, `compressorActivity`, `enabledZones`, `liveTimer`)
- `GET /4.json?da=<url-encoded JSON>` — Write AC settings (`amOn`, `tempTarget`, `fanSpeed`, `mode`) or timer (`Action-Start-Timer-Minutes`: integer or `null`)
- `GET /5.json?da=<url-encoded JSON>` — Write 8-element zone enable array (e.g. `[1,1,1,0,0,0,0,0]`)

`/2.json` (which contains Wi-Fi credentials and API tokens) is **never queried** during normal operation.

## License

[MIT](LICENSE)
