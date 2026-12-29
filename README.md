<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo-dark.png">
    <img src="docs/logo-light.png" width="600" alt="THERMOSTATE">
  </picture>
</p>

# dirigera-thermostat

A small per-room thermostat for the **IKEA DIRIGERA** hub, with a phone-friendly web interface.

It reads room temperature and humidity from **IKEA TIMMERFLOTTE** sensors and switches cheap heaters (for example a €20 convector) on and off through **IKEA GRILLPLATS** smart plugs, using a target temperature per room. It runs on a Raspberry Pi (or any always-on machine) and needs **no third-party Python packages**.

<p align="center">
  <img src="docs/screenshots/phone-light-dock.png" width="270" alt="Phone, light theme, adjusting the target temperature">
  &nbsp;
  <img src="docs/screenshots/phone-dark-away.png" width="270" alt="Phone, dark theme, away mode active">
</p>

<p align="center">
  <img src="docs/screenshots/tablet-landscape.png" width="560" alt="Tablet in landscape: four cards per row">
</p>

<p align="center">
  <img src="docs/screenshots/desktop-dark.png" width="560" alt="Desktop, dark theme">
</p>

*(The screenshots come from `--demo` mode, which uses fake data.)*

**Project page:** [`docs/index.html`](docs/index.html) is a short write-up with a shopping list ("How I heat my house for under €500"). To publish it, replace `YOUR-NAME` in that file with your GitHub username, then enable GitHub Pages under *Settings → Pages → Deploy from a branch → `main` / `/docs`*.

## Features

- **Per-room targets**: tap a card, then `−` / `+` in steps of 0.5 °C. Settings survive restarts.
- **Live temperature and humidity** per room, plus an optional **outdoor sensor** next to the title.
- **Heating indicator**: a card turns amber while its heater is on.
- **Total power draw** (⚡ in watts or kW), if your plugs have energy metering.
- **Timer (boost)**: under the `−`/`+` in the dock, pick *30 min*, *1 h*, *2 h* or *3 h* to hold the temperature shown for that long, e.g. 20 °C for 30 minutes. After that the room goes back to its normal target. *Always* stops the timer. The card shows `⏱ 20.0° until 14:35`. A boost can't go past `max_temp`, it survives a restart, and away mode cancels it.
- **Away mode**: one button sets every room to a frost-protection temperature (14 °C by default). Tap again to go back to your own targets. Optionally it heats only during your **off-peak hours** (heures creuses).
- **Per-room on/off** switch.
- **Groups** (optional), for example a main house and a gite. Rooms are shown under a heading per group, and each group has its **own away button** and can have its **own `max_temp`**. You can put the gite on away when there are no guests while the main house keeps heating normally.
- **Fail-safe**: a silent, unreachable or broken sensor or plug switches that room's heating **off** and sends an e-mail (optional).
- **One room failing never stops the others.**
- **Responsive**: 2 cards per row on a phone, 3 on a tablet, 4 on a landscape iPad or desktop. Light and dark theme follow your device.
- English and Dutch interface (`"language": "en"` or `"nl"`).

## Hardware

| Part | What it does here |
|---|---|
| IKEA **DIRIGERA** hub | The smart-home hub. The thermostat talks to its local API. |
| IKEA **TIMMERFLOTTE** temperature & humidity sensor (E2314) | One per room. Provides temperature and humidity. |
| IKEA **GRILLPLATS** smart plug (E2491) | One per heater. Switches the heater and, where supported, reports power in watts. |
| A heater with a simple mechanical thermostat | For example a basic convector. |
| A Raspberry Pi, or any always-on computer | Runs `thermostat.py`. |

Tested with TIMMERFLOTTE sensors and GRILLPLATS plugs on a DIRIGERA. Any other temperature sensor or outlet that the hub exposes the same way should also work. Plugs without energy metering still switch fine, but count as 0 W in the total.

> IKEA, DIRIGERA, TIMMERFLOTTE and GRILLPLATS are trademarks of Inter IKEA Systems B.V. This is an independent hobby project and is not affiliated with or endorsed by IKEA. It uses the hub's local API, which is not an officially documented, supported interface and may change.

## Safety: please read

This project switches mains-powered heaters. Treat it as a convenience, never as your only protection.

- **Keep the heater's own thermostat as a safety net.** Switch the heater on at the device and set its knob *higher* than any target you will use (for example around 20–21 °C). Then the script decides, but a crashed Pi or hub can never leave the heater heating indefinitely.
- Don't use the heater's own timer or programme on top of this.
- **Check the plug's maximum load** in its manual. Heaters of 1500–2000 W are close to the limit of many smart plugs. Plug them straight into the wall socket, never via an extension lead or a power strip.
- **Mind your circuit.** A 16 A circuit carries roughly 3600 W. Several heaters switching on together (for example when away mode ends) can trip the breaker. Spread heaters over different circuits.
- This software comes with no warranty (see [LICENSE](LICENSE)).

## How it works

```
 TIMMERFLOTTE ──┐                                          ┌── GRILLPLATS ── heater
 TIMMERFLOTTE ──┼── DIRIGERA hub ◄── HTTPS (local) ── Pi ──┼── GRILLPLATS ── heater
 TIMMERFLOTTE ──┘                                          └── GRILLPLATS ── heater
                                                             │
                                          phone / tablet ◄───┘  web UI on port 8080
```

Every 15 seconds the script reads all devices from the hub. For each room it compares the sensor temperature with the target. It switches the plug on below `target − 0.5` and off above `target + 0.5` (the hysteresis keeps relays from clicking constantly), and leaves it alone in between.

## Quick start

### 1. Try the interface without any hardware

```bash
git clone https://github.com/<you>/dirigera-thermostat.git
cd dirigera-thermostat
python3 thermostat.py --demo
```

Open `http://localhost:8080`. Everything works with fake data and nothing is saved.

### 2. Get an access token from the hub

```bash
python3 tools/get_token.py <ip-of-your-dirigera>
```

When asked, press the action button on the bottom of the hub (you have 60 seconds). The token is saved to `~/dirigera_token`.

### 3. Find your device IDs

```bash
cp .env.example .env          # set DIRIGERA_IP
python3 tools/list_devices.py
```

This prints every temperature sensor and outlet with its ID, name, room and whether the plug has a power meter. Sensors and plugs have IDs ending in `_1`.

### 4. Configure your rooms

```bash
cp config.example.json config.json
```

Edit `config.json`: one entry per room with the `sensor` ID, the `heater` (plug) ID and a starting `target`.

```json
{
  "title": "My Home",
  "language": "en",
  "max_temp": 20.0,
  "away_temp": 14.0,
  "outdoor_sensor": "…_1",
  "rooms": [
    { "name": "Living room", "sensor": "…_1", "heater": "…_1", "target": 18.0 }
  ]
}
```

### 5. Test, then run

```bash
python3 thermostat.py --dry-run   # one round: shows what it would do, switches nothing
python3 thermostat.py             # for real
```

Open `http://<ip-of-the-pi>:8080` on your phone.

### 6. Start automatically at boot

```bash
sudo cp deploy/thermostat.service /etc/systemd/system/
# edit User= and the paths in the file first
sudo systemctl daemon-reload
sudo systemctl enable --now thermostat
journalctl -u thermostat -f        # follow the log
```

## Configuration

`config.json` (all keys except `rooms` are optional):

| Key | Default | Meaning |
|---|---|---|
| `title` | `"Heating"` | Page title and heading. |
| `language` | `"en"` | `"en"` or `"nl"`. Applies to the interface and e-mails. |
| `rooms` | required | List of `{ name, sensor, heater, target, group }`. Names must be unique. `group` is optional. |
| `groups` | none | List of `{ name, max_temp }`, in display order. Each group gets its own heading and away button. `max_temp` is optional (defaults to the global one). See below. |
| `outdoor_sensor` | none | Sensor ID shown next to the title (display only, never controls heating). |
| `away_temp` | `14.0` | Target for every room in away mode. |
| `away_includes_disabled_rooms` | `true` | Whether away mode also heats rooms you switched off (frost protection). |
| `offpeak_hours` | none | Off-peak windows, optionally per season (local time, may cross midnight). See below. |
| `away_peak_temp` | `8.0` | Frost floor in away mode outside the off-peak windows. |
| `boost_minutes` | `[30, 60, 120, 180]` | Durations (minutes) offered for a temporary target in the dock. |
| `max_heaters_on` | `0` | Maximum heaters on at the same time (`0` = no limit). Protects your main breaker. |
| `check_interval` | `15` | Seconds between checks. A change in the web UI is applied immediately. |
| `hysteresis` | `0.5` | On below `target − h`, off above `target + h`. |
| `stale_minutes` | `120` | A sensor silent for longer than this is distrusted (fail-safe). |
| `min_temp` / `max_temp` | `5` / `20` | Lowest and highest target. Nobody can set a room above `max_temp` in the web UI, and higher saved targets are lowered to it at start-up. |
| `web_port` | `8080` | Port of the web interface. |
| `hub_fail_mail_after` | `10` | E-mail after this many failed hub contacts in a row. |
| `room_fail_mail_after` | `10` | E-mail after this many failing rounds for one room. |

`.env` (secrets, never commit):

| Variable | Meaning |
|---|---|
| `DIRIGERA_IP` | IP address of the hub. Give it a fixed address or DHCP reservation. |
| `DIRIGERA_TOKEN_FILE` | Token file (default `~/dirigera_token`). |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_TO` | Optional e-mail alerts. For Gmail use an app password. Leave `SMTP_USER` empty to disable mail. |

Targets and on/off switches set in the web UI are stored in `settings.json`, keyed by **room name**. Renaming a room therefore resets it to the `target` from `config.json`.

## Groups

Split the rooms into groups, for example a main house and a gite:

```json
"groups": [
  { "name": "Main House", "max_temp": 20.0 },
  { "name": "Gite",       "max_temp": 21.0 }
],
"rooms": [
  { "name": "Living room", "sensor": "…_1", "heater": "…_1", "target": 18.0, "group": "Main House" },
  { "name": "Guest room",  "sensor": "…_1", "heater": "…_1", "target": 18.0, "group": "Gite" }
]
```

- Each group gets a heading with its own **Away mode** button. Away mode for one group doesn't affect the others. `away_temp` and the off-peak hours are shared.
- Each group's `max_temp` caps the targets in that group: `+` flashes red at that limit.
- `max_heaters_on` still counts all heaters together (one main breaker).
- Without `groups` everything works as before: no headings, one away button for the whole house.
- Away mode is saved per group in `settings.json`. An older `settings.json` with a single away switch applies it to every group.

## Off-peak hours in away mode

If your electricity is cheaper at night (in France: *heures creuses*), set the windows in `config.json`:

```json
"offpeak_hours": [["20:50", "04:50"]],
"away_peak_temp": 8.0
```

If the hours change with the season, give one entry per season (`from` and `to` are `MM-DD`, and a range may wrap around the new year). This example is the French *Enedis* layout with different winter and summer hours:

```json
"offpeak_hours": [
  { "from": "11-01", "to": "03-31", "windows": [["20:50", "04:50"]] },
  { "from": "04-01", "to": "10-31", "windows": [["23:50", "04:50"], ["14:20", "17:20"]] }
]
```

While away mode is on, rooms are heated towards `away_temp` (14 °C) only **inside** those windows. Outside them, heating only starts if a room falls below `away_peak_temp`, as frost protection. Set that to `5` to allow almost no daytime heating, or to the same value as `away_temp` to switch the feature off in practice. Normal mode is not affected.

Notes:

- Use the hours from your meter or your supplier's app. They differ per contract and region.
- The Pi's clock decides. Check it with `timedatectl` and set your time zone if needed (`sudo timedatectl set-timezone Europe/Paris`).
- When an off-peak window opens, every cold room wants to heat at once. With 2000 W heaters that is a lot: seven of them is 14 kW, more than most households can draw. Set **`max_heaters_on`** (subscribed power in W divided by heater power, rounded down, minus what the rest of the house needs). Extra rooms then wait their turn.

## Remote access

The web interface has **no login**. Keep it on your home network. To reach it from outside, use a VPN such as [Tailscale](https://tailscale.com) rather than opening a port on your router: install it on the Pi and open `http://<tailscale-ip-of-the-pi>:8080` from your phone. Tailscale starts at boot by default (`systemctl is-enabled tailscaled`); in the Tailscale admin console you may want to disable key expiry for the Pi.

## HTTP API

| Endpoint | Description |
|---|---|
| `GET /api/status` | `{ away, groups: [{ name, max, away }], outdoor, total_power, now, rooms: [{ name, group, max, temp, humidity, heater_on, problem, target, boost, enabled, power }] }`. `away` is true if any group is away. `target` is the normal target; `boost` is `null` or `{ target, until, minutes }` (`until` in epoch seconds, compare with `now`). |
| `POST /api/set` | `{ "name": "Living room", "target": 19.5 }` and/or `{ "name": "…", "enabled": false }` |
| `POST /api/set` | `{ "name": "…", "boost": 20, "minutes": 30 }` starts (or restarts) a timer; `{ "name": "…", "boost": 20.5 }` changes the temperature of the running one; `{ "name": "…", "boost": null }` stops it |
| `POST /api/set` | `{ "away": true }` switches away mode on or off for every group; `{ "away": true, "group": "Gite" }` for one group |

## Troubleshooting

- **"Plug unreachable" e-mail, then "back to normal".** Plugs can update their firmware on their own and are briefly offline. This is normal and resolves itself once the update has finished.
- **A card shows a red blinking dot.** Hover or read the line under the temperature: it names the problem (sensor silent, plug unreachable, …). The room's heater is off while the problem lasts.
- **Heater doesn't come back after a power cut.** Check that its own switch is on and its knob is set above your target. The GRILLPLATS can restore its previous on/off state after a power cut; the next check (within `check_interval`) corrects it if it's wrong.
- **The total shows too little.** Only plugs with energy metering report watts.
- **Double-tap zooms the page on iOS.** The interface already blocks this. If you added the page to your home screen long ago, remove and re-add it so iOS drops the old cached version.

## Development

```bash
python3 -m unittest discover -s tests -v   # no hub or network needed
python3 thermostat.py --demo               # UI with fake data
```

Project layout:

```
thermostat.py            thermostat loop + web interface (single file, standard library only)
config.example.json      example rooms and options
.env.example             example secrets
tools/get_token.py       get an access token from the hub
tools/list_devices.py    list sensors and plugs with their IDs
static/                  logo layers for the web interface (letters + rainbow-shadow mask, light/dark)
tests/test_logic.py      unit tests with a fake hub
deploy/thermostat.service  systemd unit
docs/screenshots/        images used in this README
```

## License

[MIT](LICENSE)
