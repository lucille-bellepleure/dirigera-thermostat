#!/usr/bin/env python3
"""
dirigera-thermostat: a per-room thermostat for the IKEA DIRIGERA hub,
with a small web interface. Standard library only, no pip install needed.

  python3 thermostat.py --demo      -> web UI with fake data (no hub needed)
  python3 thermostat.py --dry-run   -> one round, logs what it would do, switches nothing
  python3 thermostat.py             -> real thermostat loop + web UI (default port 8080)

Rooms, device IDs and options live in config.json (see config.example.json).
Secrets (hub IP, mail account) live in .env (see .env.example).
Targets and switches set in the web UI are stored in settings.json.

Safety: if a sensor or plug is unreachable or stale, the heating for that room
is switched OFF and you get an e-mail. An error in one room never stops the others.
The web UI has NO authentication: only expose it on your own network or VPN.
"""
import html
import json
import os
import smtplib
import socket
import ssl
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def load_env_file(path):
    """Reads KEY=VALUE lines from a .env file. Real environment variables win."""
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    except FileNotFoundError:
        pass


load_env_file(os.path.join(BASE_DIR, ".env"))

DEMO = "--demo" in sys.argv
DRY_RUN = "--dry-run" in sys.argv

# ---------- texts (UI and e-mails) ----------
STRINGS = {
    "en": {
        "away_bar": "Away mode: all rooms at {temp}°",
        "away_bar_offpeak": "Away mode: {temp}° during off-peak hours ({hours}), otherwise {low}° minimum",
        "away_btn": "Away mode", "lower": "Lower", "higher": "Higher",
        "heat_off": "Turn heating off", "heat_on": "Turn heating on",
        "problem": "Problem", "updated": "Updated", "no_conn": "No connection to the Pi",
        "p_missing": "sensor not found in the hub", "p_unreachable": "sensor unreachable",
        "p_notemp": "no temperature available", "p_stale": "sensor silent for {min} min",
        "p_plug": "plug unreachable", "p_switch": "error while switching: {err}",
        "p_wait": "waiting: at most {n} heaters at a time",
        "m_problem_s": "Heating {name}: problem",
        "m_problem_b": "{name}: {problem}. Heating was switched off if possible.",
        "m_ok_s": "Heating {name}: back to normal", "m_ok_b": "{name} is working normally again.",
        "m_hub_s": "Heating: hub unreachable",
        "m_hub_b": "The DIRIGERA was unreachable {n} times in a row. Heaters stay in their last state.",
        "m_fail_s": "Heating {name}: keeps failing",
        "m_fail_b": "{name} has failed {n} rounds in a row:\n{err}\n\nThe other rooms keep running.",
        "m_fixed_b": "{name} no longer reports errors.",
        "forever": "Always", "until": "until {time}", "then": "then {temp}°", "min": "min", "hour": "h",
    },
    "nl": {
        "away_bar": "Weg-modus: alle kamers op {temp}°",
        "away_bar_offpeak": "Weg-modus: {temp}° in de daluren ({hours}), anders minimaal {low}°",
        "away_btn": "Weg-modus", "lower": "Lager", "higher": "Hoger",
        "heat_off": "Verwarming uitzetten", "heat_on": "Verwarming aanzetten",
        "problem": "Probleem", "updated": "Bijgewerkt", "no_conn": "Geen verbinding met de Pi",
        "p_missing": "sensor niet gevonden in de hub", "p_unreachable": "sensor niet bereikbaar",
        "p_notemp": "geen temperatuur beschikbaar", "p_stale": "sensor al {min} min stil",
        "p_plug": "stekker niet bereikbaar", "p_switch": "fout bij schakelen: {err}",
        "p_wait": "wacht: maximaal {n} verwarmingen tegelijk",
        "m_problem_s": "Verwarming {name}: probleem",
        "m_problem_b": "{name}: {problem}. Verwarming is uit gezet indien mogelijk.",
        "m_ok_s": "Verwarming {name}: weer in orde", "m_ok_b": "{name} werkt weer normaal.",
        "m_hub_s": "Verwarming: hub niet bereikbaar",
        "m_hub_b": "De DIRIGERA is {n} keer na elkaar niet bereikbaar. De verwarmingen blijven in hun laatste stand staan.",
        "m_fail_s": "Verwarming {name}: blijft fouten geven",
        "m_fail_b": "{name} geeft al {n} rondes na elkaar een fout:\n{err}\n\nDe andere kamers worden gewoon verder geregeld.",
        "m_fixed_b": "{name} geeft geen fouten meer.",
        "forever": "Altijd", "until": "tot {time}", "then": "daarna {temp}°", "min": "min", "hour": "u",
    },
}


# ---------- configuration ----------
def load_config():
    path = os.environ.get("THERMOSTAT_CONFIG", os.path.join(BASE_DIR, "config.json"))
    if not os.path.exists(path):
        example = os.path.join(BASE_DIR, "config.example.json")
        if DEMO and os.path.exists(example):
            path = example
        else:
            sys.exit(f"Config file not found: {path}\n"
                     "Copy config.example.json to config.json and fill in your device IDs "
                     "(tools/list_devices.py shows them).")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


CFG = load_config()
TITLE = CFG.get("title", "Heating")
LANG = CFG.get("language", "en") if CFG.get("language", "en") in STRINGS else "en"
TEXT = STRINGS[LANG]

WEB_PORT = int(CFG.get("web_port", 8080))
MIN_TEMP = float(CFG.get("min_temp", 5.0))        # lowest target selectable in the UI
MAX_TEMP = float(CFG.get("max_temp", 20.0))       # highest target allowed (UI, API, saved settings)
AWAY_TEMP = float(CFG.get("away_temp", 14.0))     # target for every room in away mode
# In away mode, also heat rooms you switched off in the UI (frost protection)? Set false to keep them off.
AWAY_INCLUDES_DISABLED = bool(CFG.get("away_includes_disabled_rooms", True))
# Off-peak hours (e.g. French "heures creuses"). When set, away mode heats to AWAY_TEMP only inside
# these windows; outside them it only keeps rooms above AWAY_PEAK_TEMP (frost floor). Two forms:
#   all year:  [["20:50", "04:50"]]
#   seasonal:  [{"from": "11-01", "to": "03-31", "windows": [["20:50", "04:50"]]},
#               {"from": "04-01", "to": "10-31", "windows": [["23:50", "04:50"], ["14:20", "17:20"]]}]
AWAY_PEAK_TEMP = float(CFG.get("away_peak_temp", 8.0))
# Maximum number of heaters on at the same time (0 = no limit). Protects your main breaker.
MAX_HEATERS_ON = int(CFG.get("max_heaters_on", 0))
# Durations (minutes) offered for a temporary target ("boost"): e.g. 20° for 30 minutes,
# after which the room goes back to its normal target.
BOOST_MINUTES = [int(m) for m in CFG.get("boost_minutes", [30, 60, 120, 180]) if int(m) > 0]


def _hm(text):
    hours, minutes = text.split(":")
    return int(hours) * 60 + int(minutes)


def _parse_schedules(raw):
    schedules = []
    try:
        if raw and isinstance(raw[0], list):   # simple form: one set of windows for the whole year
            raw = [{"windows": raw}]
        for entry in raw or []:
            season = None
            if entry.get("from") or entry.get("to"):
                season = (tuple(int(x) for x in entry["from"].split("-")),
                          tuple(int(x) for x in entry["to"].split("-")))   # (month, day) pairs
            schedules.append({
                "season": season,
                "windows": [(_hm(a), _hm(b)) for a, b in entry["windows"]],
                "text": ", ".join(f"{a}–{b}" for a, b in entry["windows"]),
            })
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        sys.exit('config.json: "offpeak_hours" must look like [["20:50", "04:50"]] or a list of '
                 '{"from": "11-01", "to": "03-31", "windows": [["20:50", "04:50"]]}')
    return schedules


OFFPEAK_SCHEDULES = _parse_schedules(CFG.get("offpeak_hours"))


def active_schedule(now=None):
    """The off-peak schedule that applies on this date, or None."""
    now = now or datetime.now()
    today = (now.month, now.day)
    for sch in OFFPEAK_SCHEDULES:
        if sch["season"] is None:
            return sch
        first, last = sch["season"]
        if (first <= today <= last) if first <= last else (today >= first or today <= last):
            return sch
    return None


def in_offpeak(now=None):
    """True if the (local) time falls in an off-peak window. Windows may cross midnight."""
    now = now or datetime.now()
    sch = active_schedule(now)
    if not sch:
        return False
    minute = now.hour * 60 + now.minute
    for start, end in sch["windows"]:
        if start <= end:
            if start <= minute < end:
                return True
        elif minute >= start or minute < end:
            return True
    return False


def away_target():
    """Target temperature for every room while away mode is on."""
    if OFFPEAK_SCHEDULES and not in_offpeak():
        return AWAY_PEAK_TEMP
    return AWAY_TEMP


def away_text():
    if OFFPEAK_SCHEDULES:
        sch = active_schedule()
        return tr("away_bar_offpeak", temp=f"{AWAY_TEMP:g}", low=f"{AWAY_PEAK_TEMP:g}",
                  hours=sch["text"] if sch else "–")
    return tr("away_bar", temp=f"{AWAY_TEMP:g}")
CHECK_INTERVAL = int(CFG.get("check_interval", 15))   # seconds between checks
HYSTERESIS = float(CFG.get("hysteresis", 0.5))    # on below target-0.5, off above target+0.5
STALE_MINUTES = int(CFG.get("stale_minutes", 120))    # sensor silent longer than this = not trusted
HUB_FAIL_MAIL_AFTER = int(CFG.get("hub_fail_mail_after", 10))
ROOM_FAIL_MAIL_AFTER = int(CFG.get("room_fail_mail_after", 10))
OUTDOOR_SENSOR = CFG.get("outdoor_sensor")        # optional, display only

ROOMS = CFG["rooms"]
_names = [r["name"] for r in ROOMS]
if len(set(_names)) != len(_names):
    sys.exit("config.json: room names must be unique")
for _r in ROOMS:
    for _k in ("name", "sensor", "heater"):
        if _k not in _r:
            sys.exit(f"config.json: room {_r!r} is missing '{_k}'")
    _r.setdefault("target", 18.0)

# Groups (optional), e.g. a main house and a gite. Each group has its own away mode and may
# have its own max_temp. Rooms name their group with "group"; rooms without one go in an
# unnamed group (no heading). Without "groups" in the config everything works as one house.
#   "groups": [{"name": "Main House", "max_temp": 20.0}, {"name": "Gite", "max_temp": 21.0}]
GROUPS = []                # [{"name": str, "max_temp": float}] in display order
for _g in CFG.get("groups", []):
    _g = {"name": _g} if isinstance(_g, str) else dict(_g)
    if not _g.get("name"):
        sys.exit("config.json: every group needs a \"name\"")
    GROUPS.append({"name": _g["name"], "max_temp": float(_g.get("max_temp", MAX_TEMP))})
for _r in ROOMS:
    _r["group"] = _r.get("group") or ""
    if not any(g["name"] == _r["group"] for g in GROUPS):
        if _r["group"]:
            print(f"config.json: room {_r['name']!r} names group {_r['group']!r}, which is not "
                  "in \"groups\"; added with the default max_temp", flush=True)
            GROUPS.append({"name": _r["group"], "max_temp": MAX_TEMP})
        else:
            GROUPS.insert(0, {"name": "", "max_temp": MAX_TEMP})

HUB_IP = os.environ.get("DIRIGERA_IP", "")
TOKEN_FILE = os.path.expanduser(os.environ.get("DIRIGERA_TOKEN_FILE", "~/dirigera_token"))
SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
MAIL_TO = os.environ.get("MAIL_TO", SMTP_USER)

if DEMO:   # demo never touches the real settings file
    SETTINGS_FILE = os.path.join(tempfile.gettempdir(), "thermostat-demo-settings.json")
else:
    SETTINGS_FILE = os.environ.get("THERMOSTAT_SETTINGS", os.path.join(BASE_DIR, "settings.json"))

TOKEN = None   # read in main()
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE   # the hub uses a self-signed certificate

LOCK = threading.Lock()
WAKE = threading.Event()   # lets the loop react immediately when you change something in the UI
SETTINGS = {}              # room name -> {"target": float, "enabled": bool, "boost"?: {"target", "until", "minutes"}}
STATE = {}                 # room name -> last measured state
AWAY = {}                  # group name -> away mode on (rooms of that group at AWAY_TEMP)
OUTDOOR = {"temp": None, "humidity": None}
ROOM_FAILS = {}            # room name -> consecutive rounds with an error
WAITING = set()         # rooms waiting because of max_heaters_on
LAST_LOG = {}              # room name -> last logged (temp, target, heater) to avoid log spam


def tr(key, **kw):
    return TEXT[key].format(**kw)


def log(msg):
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


# ---------- groups ----------
def group_of(room):
    return room.get("group") or ""


def group_max(group):
    """Highest target allowed in this group (its own max_temp, else the global one)."""
    for g in GROUPS:
        if g["name"] == group:
            return g["max_temp"]
    return MAX_TEMP


def is_away(group):
    return bool(AWAY.get(group, False))


def set_away(on, group=None):
    """Away mode on/off for one group, or for every group when group is None."""
    names = [group] if group is not None else [g["name"] for g in GROUPS] + [""]
    for name in names:
        AWAY[name] = bool(on)
    if on:   # away mode wins: a running boost is cancelled, so it doesn't come back afterwards
        for room in ROOMS:
            if group_of(room) in names:
                SETTINGS.get(room["name"], {}).pop("boost", None)


def room_by_name(name):
    return next((r for r in ROOMS if r["name"] == name), None)


# ---------- settings ----------
def clamp_target(value, group=None):
    value = round(float(value) * 2) / 2   # steps of 0.5
    top = group_max(group) if group is not None else MAX_TEMP
    return max(MIN_TEMP, min(top, value))


def load_settings():
    saved = {}
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
    except (FileNotFoundError, ValueError):
        pass
    for room in ROOMS:
        s = saved.get(room["name"], {})
        SETTINGS[room["name"]] = {
            "target": clamp_target(s.get("target", room["target"]), group_of(room)),
            "enabled": bool(s.get("enabled", True)),
        }
        b = s.get("boost")
        try:
            if b and float(b["until"]) > time.time():
                SETTINGS[room["name"]]["boost"] = {
                    "target": clamp_target(b["target"], group_of(room)),
                    "until": float(b["until"]), "minutes": int(b.get("minutes", 0))}
        except (KeyError, TypeError, ValueError):
            pass
    away = saved.get("__away__", False)
    if isinstance(away, dict):          # per group
        set_away(False)
        for group, on in away.items():
            AWAY[group] = bool(on)
    else:                               # older settings.json: one switch for the whole house
        set_away(bool(away))


def save_settings():
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({**SETTINGS, "__away__": dict(AWAY)}, f, indent=2, ensure_ascii=False)
    os.replace(tmp, SETTINGS_FILE)


def set_state(name, **kw):
    with LOCK:
        STATE.setdefault(name, {}).update(kw, updated=time.time())


# ---------- boost (temporary target) ----------
def active_boost(name, now=None):
    """The running boost of a room, or None. Call with LOCK held."""
    b = SETTINGS.get(name, {}).get("boost")
    return b if b and b["until"] > (now or time.time()) else None


def effective_target(name):
    """Target that applies right now (boost if one is running). Call with LOCK held."""
    b = active_boost(name)
    return b["target"] if b else SETTINGS[name]["target"]


def start_boost(name, target, minutes):
    """Temporary target for this room for `minutes`. Call with LOCK held."""
    room = room_by_name(name)
    SETTINGS[name]["boost"] = {"target": clamp_target(target, group_of(room)),
                               "until": time.time() + float(minutes) * 60, "minutes": int(minutes)}


def expire_boosts():
    """Removes boosts that have run out, so the room goes back to its normal target."""
    now = time.time()
    with LOCK:
        ended = [n for n, s in SETTINGS.items() if s.get("boost") and s["boost"]["until"] <= now]
        for name in ended:
            del SETTINGS[name]["boost"]
            log(f"{name}: boost ended, back to {SETTINGS[name]['target']:.1f}°C")
        if ended:
            save_settings()


# ---------- hub ----------
def api(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"https://{HUB_IP}:8443/v1{path}",
        data=data,
        method=method,
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, context=CTX, timeout=15) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None


def set_heater(room, on):
    if DRY_RUN:
        log(f"[dry-run] {room['name']}: heating {'ON' if on else 'OFF'}")
        return
    api("PATCH", f"/devices/{room['heater']}", [{"attributes": {"isOn": on}}])
    log(f"{room['name']}: heating {'ON' if on else 'OFF'}")


def send_mail(subject, body):
    if not SMTP_USER or not SMTP_PASSWORD:
        log(f"Mail not configured (.env), not sent: {subject}")
        return
    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = SMTP_USER
        msg["To"] = MAIL_TO
        msg.set_content(f"{body}\n\n(sent by {socket.gethostname()})")
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as smtp:
            smtp.login(SMTP_USER, SMTP_PASSWORD)
            smtp.send_message(msg)
        log(f"Mail sent: {subject}")
    except Exception as e:
        log(f"Sending mail failed: {e}")


def sensor_problem(dev):
    """Returns a text describing the problem, or None if the sensor is fine."""
    if dev is None:
        return tr("p_missing")
    if not dev.get("isReachable"):
        return tr("p_unreachable")
    if dev.get("attributes", {}).get("currentTemperature") is None:
        return tr("p_notemp")
    last_seen = dev.get("lastSeen")
    if last_seen:
        try:
            seen = datetime.fromisoformat(last_seen.replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - seen).total_seconds() / 60
            if age > STALE_MINUTES:
                return tr("p_stale", min=f"{age:.0f}")
        except ValueError:
            pass
    return None


# ---------- thermostat ----------
def control_room(room, devices, alerted, limit=None):
    """Controls one room. An error here stops only this room, not the rest."""
    name = room["name"]
    with LOCK:
        cfg = dict(SETTINGS[name])
        cfg["target"] = effective_target(name)
        boosted = active_boost(name) is not None
        away = is_away(group_of(room))
    if away:
        cfg["target"] = away_target()
        if AWAY_INCLUDES_DISABLED:
            cfg["enabled"] = True

    sensor = devices.get(room["sensor"])
    heater = devices.get(room["heater"])
    temp = sensor.get("attributes", {}).get("currentTemperature") if sensor else None
    heater_ok = heater is not None and heater.get("isReachable")
    is_on = bool(heater["attributes"].get("isOn")) if heater else False

    # Humidity lives in the sibling device of the sensor (same id, ending in _2).
    hum_dev = devices.get(room["sensor"].rsplit("_", 1)[0] + "_2")
    humidity = hum_dev.get("attributes", {}).get("currentRH") if hum_dev else None

    # Power (watts) lives in the sibling device of the plug (ending in _2).
    # A plug that is off can keep reporting its last reading, so count 0 W then.
    pwr_dev = devices.get(room["heater"].rsplit("_", 1)[0] + "_2")
    power = (pwr_dev.get("attributes", {}).get("currentActivePower") or 0) \
        if (pwr_dev and heater_ok and is_on) else 0

    problem = sensor_problem(sensor)
    if not heater_ok:
        problem = (problem + "; " if problem else "") + tr("p_plug")
    set_state(name, temp=temp, humidity=humidity, heater_on=is_on, problem=problem, power=power)

    # Switched off by you in the web UI: heating off, nothing else to do.
    if not cfg["enabled"]:
        if heater_ok and is_on:
            set_heater(room, False)
            set_state(name, temp=temp, heater_on=False, problem=problem, power=0)
        return

    if problem:
        log(f"{name}: PROBLEM - {problem}")
        if heater_ok and is_on:
            set_heater(room, False)   # fail-safe
            set_state(name, temp=temp, heater_on=False, problem=problem, power=0)
        if name not in alerted:
            send_mail(tr("m_problem_s", name=name), tr("m_problem_b", name=name, problem=problem))
            alerted.add(name)
        return

    if name in alerted:
        alerted.discard(name)
        send_mail(tr("m_ok_s", name=name), tr("m_ok_b", name=name))

    target = cfg["target"]
    if temp <= target - HYSTERESIS:
        want = True
    elif temp >= target + HYSTERESIS:
        want = False
    else:
        want = is_on   # inside the margin: leave as is

    # Cap on simultaneous heaters (protects the main breaker): extra rooms wait their turn.
    if want and not is_on and limit is not None:
        if limit["free"] <= 0:
            want = False
            if name not in WAITING:
                WAITING.add(name)
                log(f"{name}: waiting, at most {MAX_HEATERS_ON} heaters on at a time")
        else:
            limit["free"] -= 1
            WAITING.discard(name)
    else:
        WAITING.discard(name)

    snapshot = (round(temp, 1), target, is_on)
    if LAST_LOG.get(name) != snapshot:   # log only when something changed
        LAST_LOG[name] = snapshot
        log(f"{name}: {temp:.1f}°C (target {target:.1f}{' away' if away else ''}"
            f"{' boost' if boosted and not away else ''}) "
            f"heating {'on' if is_on else 'off'}")
    if want != is_on:
        set_heater(room, want)
        set_state(name, temp=temp, heater_on=want, problem=None, **({} if want else {"power": 0}))


def run_once(alerted):
    # If this fails the hub itself is unreachable: thermostat_loop handles that.
    devices = {d["id"]: d for d in api("GET", "/devices")}

    limit = None
    if MAX_HEATERS_ON > 0:
        running = sum(1 for r in ROOMS
                      if (devices.get(r["heater"]) or {}).get("attributes", {}).get("isOn"))
        limit = {"free": MAX_HEATERS_ON - running}

    if OUTDOOR_SENSOR:
        out_sensor = devices.get(OUTDOOR_SENSOR)
        out_hum = devices.get(OUTDOOR_SENSOR.rsplit("_", 1)[0] + "_2")
        with LOCK:
            if sensor_problem(out_sensor):
                OUTDOOR.update(temp=None, humidity=None)   # stale/unreachable: show nothing
            else:
                OUTDOOR["temp"] = out_sensor["attributes"]["currentTemperature"]
                OUTDOOR["humidity"] = out_hum.get("attributes", {}).get("currentRH") if out_hum else None

    for room in ROOMS:
        name = room["name"]
        try:
            control_room(room, devices, alerted, limit)
            if ROOM_FAILS.get(name, 0) >= ROOM_FAIL_MAIL_AFTER:
                send_mail(tr("m_ok_s", name=name), tr("m_fixed_b", name=name))
            ROOM_FAILS[name] = 0
        except Exception as e:
            ROOM_FAILS[name] = ROOM_FAILS.get(name, 0) + 1
            log(f"{name}: ERROR ({ROOM_FAILS[name]}x in a row): {e}")
            set_state(name, problem=tr("p_switch", err=e))
            if ROOM_FAILS[name] == ROOM_FAIL_MAIL_AFTER:
                send_mail(tr("m_fail_s", name=name),
                          tr("m_fail_b", name=name, n=ROOM_FAILS[name], err=e))


def thermostat_loop():
    alerted = set()
    hub_failures = 0
    hub_mailed = False

    while True:
        expire_boosts()
        try:
            run_once(alerted)
            hub_failures = 0
            hub_mailed = False
        except Exception as e:
            hub_failures += 1
            log(f"Hub error ({hub_failures}x): {e}")
            if hub_failures >= HUB_FAIL_MAIL_AFTER and not hub_mailed:
                send_mail(tr("m_hub_s"), tr("m_hub_b", n=hub_failures))
                hub_mailed = True

        if DRY_RUN:
            return
        WAKE.wait(CHECK_INTERVAL)
        WAKE.clear()


# ---------- demo mode (fake data, no hub) ----------
DEMO_TEMPS = [17.6, 18.4, 15.2, 15.1, 18.1, 9.0]
DEMO_HUMIDITY = [52, 45, 61, 68, 38, 65]
DEMO_WATTS = [1500, 1000, 1200, 1200, 2000, 800]


def demo_loop():
    OUTDOOR.update(temp=3.4, humidity=87)
    while True:
        expire_boosts()
        with LOCK:
            for i, room in enumerate(ROOMS):
                away = is_away(group_of(room))
                s = SETTINGS[room["name"]]
                enabled = s["enabled"] or (away and AWAY_INCLUDES_DISABLED)
                goal = away_target() if away else effective_target(room["name"])
                temp = DEMO_TEMPS[i % len(DEMO_TEMPS)]
                on = enabled and temp < goal
                STATE.setdefault(room["name"], {}).update(
                    temp=temp, humidity=DEMO_HUMIDITY[i % len(DEMO_HUMIDITY)],
                    heater_on=on, problem=None,
                    power=DEMO_WATTS[i % len(DEMO_WATTS)] if on else 0)
        WAKE.wait(1)
        WAKE.clear()


# ---------- web interface ----------
PAGE = """<!doctype html>
<html lang="__LANG__">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  html, body, * {
    touch-action: manipulation;
    -webkit-user-select: none;
    user-select: none;
    -webkit-touch-callout: none;
    -webkit-tap-highlight-color: transparent;
  }
  :root { --bg:#f4f5f7; --card:#fff; --text:#1c1e21; --muted:#6b7280; --accent:#e8590c; --ok:#2f9e44; --bad:#c92a2a; --btn:#eceef1; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#16181d; --card:#22252c; --text:#f1f3f5; --muted:#9aa0aa; --btn:#323640; }
  }
  * { box-sizing: border-box; }
  body { margin:0; padding:16px; background:var(--bg); color:var(--text); font-family:system-ui,-apple-system,sans-serif; }
  body { padding-bottom:220px; }
  h1 { font-size:1.3rem; margin:4px 0 16px; text-align:center; }
  .grid { display:grid; gap:10px; max-width:1200px; margin:0 auto; grid-template-columns:repeat(2,1fr); }
  .group { max-width:1200px; margin:0 auto 18px; }
  .ghead { display:flex; align-items:center; justify-content:space-between; margin:6px 2px 10px; }
  .ghead h2 { font-size:1.05rem; margin:0; color:var(--muted); font-weight:600; }
  .gaway { display:flex; align-items:center; gap:6px; border:0; border-radius:18px; padding:6px 12px;
           background:var(--card); color:var(--muted); box-shadow:0 1px 4px rgba(0,0,0,.15); cursor:pointer; font-size:.85rem; }
  .gaway.on { background:var(--accent); color:#fff; }
  .gaway:active { transform:scale(.94); }
  .gaway svg { width:16px; height:16px; }
  .gbar { text-align:center; color:var(--accent); font-weight:600; font-size:.85rem; margin:-4px 0 10px; }
  .card { background:var(--card); border-radius:14px; padding:12px 14px; box-shadow:0 1px 4px rgba(0,0,0,.12); }
  .card.off { opacity:.65; }
  .card.heat { background:#d29f2d; color:#1c1e21; --text:#1c1e21; --muted:#4d3b0e; --btn:rgba(255,255,255,.4); --ok:#14532d; }
  .card.heat .now span.hum.low { color:#8f1515; }
  .card.heat .now span.hum.ok { opacity: 0.80; }
  .card.heat .now span.hum.high { color:#0b3d75; }
  .head { display:flex; justify-content:space-between; align-items:center; }
  .name { font-size:1rem; font-weight:600; }
  .right { display:flex; align-items:center; gap:8px; }
  .dot { width:12px; height:12px; border-radius:50%; background:#e03131; animation:pulse 1.6s ease-in-out infinite; }
  @keyframes pulse { 0%, 100% { opacity:1; } 50% { opacity:.15; } }
  .pwr { width:30px; height:30px; padding:0; border:0; border-radius:50%; background:var(--btn); color:var(--muted); display:flex; align-items:center; justify-content:center; cursor:pointer; }
  .pwr.on { color:var(--text); }
  .pwr:active { transform:scale(.92); }
  .now { font-size:2rem; font-weight:300; margin:4px 0 0; }
  .now span { font-size:1.4rem; font-weight:300; color:var(--muted); }
  .now span.hum { font-weight:600; }
  .now span.hum.low { color:#e03131; }
  .now span.hum.ok { opacity: 0.80; }
  .now span.hum.high { color:#1c7ed6; }
  .problem { color:var(--bad); font-size:.8rem; }
  .card { cursor:pointer; }
  .card.sel { outline:2px solid var(--muted); outline-offset:2px; }
  #dock { position:fixed; left:0; right:0; bottom:0; max-width:520px; margin:0 auto; z-index:10;
          background:var(--card); border-radius:20px 20px 0 0; box-shadow:0 -4px 18px rgba(0,0,0,.28);
          padding:14px 24px calc(18px + env(safe-area-inset-bottom));
          transform:translateY(130%); transition:transform .25s ease; }
  #dock.show { transform:translateY(0); }
  #dname { text-align:center; font-weight:600; font-size:1rem; color:var(--muted); margin-bottom:6px; }
  .dctrl { display:flex; align-items:center; justify-content:space-between; }
  .dctrl button { width:64px; height:64px; border:0; border-radius:50%; background:var(--btn); color:var(--text); font-size:2rem; cursor:pointer; }
  .dctrl button:active { transform:scale(.94); }
  #dval { font-size:2.4rem; font-weight:300; }
  .chips { display:flex; flex-wrap:wrap; justify-content:center; gap:8px; margin-top:12px; }
  .chips button { border:0; border-radius:16px; padding:7px 13px; background:var(--btn); color:var(--text); font-size:.9rem; cursor:pointer; }
  .chips button.on { background:var(--accent); color:#fff; }
  .chips button:active { transform:scale(.94); }
  #dinfo { text-align:center; color:var(--accent); font-weight:600; font-size:.85rem; min-height:1.2em; margin-top:8px; }
  .boost { font-size:.8rem; font-weight:600; margin-top:2px; }
  /* Flash red when + or − would go past max_temp / min_temp */
  @keyframes limitflash { 0%,60% { background:var(--bad); color:#fff; } 100% { background:var(--btn); color:var(--text); } }
  @keyframes limittext { 0%,60% { color:var(--bad); } 100% { color:var(--text); } }
  .dctrl button.limit { animation:limitflash .7s ease-out; }
  #dval.limit { animation:limittext .7s ease-out; }
  #foot { text-align:center; margin-top:16px; color:var(--muted); font-size:.8rem; }
  #away { position:fixed; left:0; right:0; margin:0 auto; bottom:calc(16px + env(safe-area-inset-bottom));
          width:56px; height:56px; border:0; border-radius:50%; background:var(--card); color:var(--muted);
          box-shadow:0 2px 10px rgba(0,0,0,.3); display:flex; align-items:center; justify-content:center;
          cursor:pointer; z-index:5; }
  #away.on { background:var(--accent); color:#fff; }
  #away:active { transform:scale(.94); }
  #awaybar { display:none; text-align:center; margin:-6px 0 14px; color:var(--accent); font-weight:600; font-size:.9rem; }
  #power { text-align:center; color:var(--muted); font-size:.95rem; margin:-8px 0 14px; }
  /* The THERMOSTATE logo, made like the mplur.io one: letters on top, the 3D shadow as a mask
     over a slowly drifting rainbow. One pair of images per theme (static/logo-*-{light,dark}.png). */
  h1.brand { display:flex; flex-wrap:wrap; align-items:center; justify-content:center; gap:4px 10px; }
  .logo { position:relative; display:inline-block; width:min(100%, 380px); aspect-ratio:900 / 65; }
  .logo::before, .logo::after { content:''; position:absolute; inset:0; }
  .logo::before {
    background:linear-gradient(90deg, #ff4d4d, #ff9f1a, #ffe14d, #3ddc84, #36c5ff, #7c6cff, #e65cff, #ff4d4d) 0 0 / 200% 100%;
    -webkit-mask:url('static/logo-shadow-light.png') center / contain no-repeat;
    mask:url('static/logo-shadow-light.png') center / contain no-repeat;
    animation:rainbow 14s linear infinite;
  }
  .logo::after { background:url('static/logo-letters-light.png') center / contain no-repeat; }
  @media (prefers-color-scheme: dark) {
    .logo::before { -webkit-mask-image:url('static/logo-shadow-dark.png'); mask-image:url('static/logo-shadow-dark.png'); }
    .logo::after { background-image:url('static/logo-letters-dark.png'); }
  }
  @keyframes rainbow { to { background-position:-200% 0; } }
  @media (prefers-reduced-motion: reduce) { .logo::before { animation:none; } }
  #outdoor { font-size:.75em; font-weight:400; color:var(--muted); margin-left:6px; white-space:nowrap; }

  /* Tablet / small screen: 3 columns, bigger cards */
  @media (min-width:700px) {
    body { padding:24px; padding-bottom:240px; }
    h1 { font-size:1.6rem; margin-bottom:22px; }
    .logo { width:460px; }
    .grid { grid-template-columns:repeat(3,1fr); gap:16px; }
    .card { padding:18px 20px; border-radius:18px; }
    .name { font-size:1.2rem; }
    .now { font-size:2.8rem; margin-top:10px; }
    .now span { font-size:1.8rem; }
    .pwr { width:38px; height:38px; }
    .pwr svg { width:22px; height:22px; }
    .problem { font-size:.95rem; }
    #away { width:64px; height:64px; }
    #dock { max-width:600px; }
  }

  /* iPad landscape / desktop: 4 columns, even bigger */
  @media (min-width:1000px) {
    .grid { grid-template-columns:repeat(4,1fr); gap:20px; }
    .card { padding:22px 24px; }
    .name { font-size:1.35rem; }
    .now { font-size:3.2rem; }
    .now span { font-size:2rem; }
  }
</style>
</head>
<body>
<h1 class="brand"><span class="logo" role="img" aria-label="__TITLE__"></span><span id="outdoor"></span></h1>
<div id="power"></div>
<div id="awaybar">__AWAYBAR__</div>
<div id="groups"></div>
<div id="foot"></div>
<button id="away"></button>
<div id="dock">
  <div id="dname"></div>
  <div class="dctrl"><button id="dmin">−</button><span id="dval"></span><button id="dplus">+</button></div>
  <div class="chips" id="dchips"></div>
  <div id="dinfo"></div>
</div>
<script>
const T = __T__;
const MIN = __MIN__, MAX = __MAX__;
const BOOSTS = __BOOSTS__;   // minutes offered for a temporary target
let data = [];
let clockSkew = 0;           // server time minus this device's time (seconds)
let openTarget = null;       // normal target of the selected room when the dock opened
let selected = null, hideTimer = null;
let away = false;          // any group away (one-house setups: the whole house)
let groups = [];           // [{name, max, away}]
let awayText = "";
let lastKey = "";

const POWER_SVG = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.8 0"/></svg>';
const EXIT_SVG = '<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="M16 17l5-5-5-5"/><path d="M21 12H9"/></svg>';

document.getElementById("away").setAttribute("aria-label", T.away_btn);
document.getElementById("dmin").setAttribute("aria-label", T.lower);
document.getElementById("dplus").setAttribute("aria-label", T.higher);

function fmt(t) { return (t === null || t === undefined) ? "–" : t.toFixed(1); }

function humHtml(h) {
  if (h === null || h === undefined) return "";
  const cls = h < 40 ? "low" : (h <= 60 ? "ok" : "high");
  return '<span class="hum ' + cls + '">' + Math.round(h) + '%</span>';
}

function shown(r) { return r.boost ? r.boost.target : r.target; }   // target that applies now

function clock(until) {      // server epoch seconds -> "14:35" on this device
  return new Date((until - clockSkew) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function durLabel(m) {
  return m < 60 ? m + " " + T.min : (m / 60).toLocaleString() + " " + T.hour;
}

function single() {          // no groups configured: one house, one away button at the bottom
  return groups.length <= 1 && !(groups[0] && groups[0].name);
}

function groupAway(name) {
  const g = groups.find(g => g.name === name);
  return g ? g.away : away;
}

function makeCard(r) {
  const card = document.createElement("div");
  card.className = "card" + (r.enabled ? "" : " off") + ((r.enabled && r.heater_on) ? " heat" : "") + (r.name === selected ? " sel" : "");
  const chip = r.problem ? '<span class="dot" title="' + T.problem + '"></span>' : '';
  const label = r.enabled ? T.heat_off : T.heat_on;
  card.innerHTML =
    '<div class="head"><span class="name"></span>' +
    '<span class="right">' + chip +
    '<button class="pwr ' + (r.enabled ? "on" : "") + '" title="' + label + '" aria-label="' + label + '">' + POWER_SVG + '</button>' +
    '</span></div>' +
    '<div class="now">' + fmt(r.temp) + '° ' + humHtml(r.humidity) + '</div>' +
    (r.boost ? '<div class="boost">⏱ ' + fmt(r.boost.target) + '° ' + T.until.replace("{time}", clock(r.boost.until)) + '</div>' : '') +
    '<div class="problem"></div>';
  card.querySelector(".name").textContent = r.name;
  card.querySelector(".problem").textContent = r.problem || "";
  card.querySelector(".pwr").onclick = (e) => { e.stopPropagation(); if (groupAway(r.group)) return; change(r, { enabled: !r.enabled }); };
  card.onclick = () => (selected === r.name ? hideDock() : selectRoom(r.name));
  return card;
}

function render() {
  const one = single();
  const btn = document.getElementById("away");
  btn.style.display = one ? "" : "none";
  btn.className = away ? "on" : "";
  btn.innerHTML = EXIT_SVG;
  document.getElementById("awaybar").style.display = (one && away) ? "block" : "none";

  const wrap = document.getElementById("groups");
  wrap.innerHTML = "";
  for (const g of (groups.length ? groups : [{ name: "", away: away }])) {
    const sec = document.createElement("section");
    sec.className = "group";
    if (!one) {
      const head = document.createElement("div");
      head.className = "ghead";
      head.innerHTML = '<h2></h2><button class="gaway' + (g.away ? " on" : "") + '">' + EXIT_SVG + '<span></span></button>';
      head.querySelector("h2").textContent = g.name;
      head.querySelector("span").textContent = T.away_btn;
      head.querySelector("button").setAttribute("aria-label", T.away_btn + (g.name ? " " + g.name : ""));
      head.querySelector("button").onclick = (e) => { e.stopPropagation(); toggleAway(g); };
      sec.appendChild(head);
      if (g.away) {
        const bar = document.createElement("div");
        bar.className = "gbar";
        bar.textContent = awayText;
        sec.appendChild(bar);
      }
    }
    const grid = document.createElement("div");
    grid.className = "grid";
    for (const r of data) if ((r.group || "") === g.name) grid.appendChild(makeCard(r));
    sec.appendChild(grid);
    wrap.appendChild(sec);
  }
  renderDock();
}

function selectedRoom() { return data.find(r => r.name === selected); }

function renderDock() {
  const r = selectedRoom();
  if (r) {
    document.getElementById("dname").textContent = r.name;
    document.getElementById("dval").textContent = fmt(shown(r)) + "°";
    const chips = document.getElementById("dchips");
    chips.innerHTML = "";
    for (const m of [0].concat(BOOSTS)) {          // 0 = "Always" (normal target, no timer)
      const b = document.createElement("button");
      b.textContent = m ? durLabel(m) : T.forever;
      b.className = (r.boost ? r.boost.minutes === m : m === 0) ? "on" : "";
      b.onclick = () => pickTimer(m);
      chips.appendChild(b);
    }
    document.getElementById("dinfo").textContent = r.boost
      ? T.until.replace("{time}", clock(r.boost.until)) + ", " + T.then.replace("{temp}", fmt(r.target))
      : "";
  }
}

function resetHide() {
  clearTimeout(hideTimer);
  hideTimer = setTimeout(hideDock, 4000);
}

function selectRoom(name) {
  const room = data.find(r => r.name === name);
  if (!room || groupAway(room.group)) return;   // nothing to adjust in away mode
  selected = name;
  openTarget = room.target;
  render();
  document.getElementById("dock").classList.add("show");
  resetHide();
}

function hideDock() {
  clearTimeout(hideTimer);
  selected = null;
  document.getElementById("dock").classList.remove("show");
  render();
}

function flashLimit(button) {
  for (const el of [button, document.getElementById("dval")]) {
    el.classList.remove("limit");
    void el.offsetWidth;            // restart the animation on repeated taps
    el.classList.add("limit");
  }
}

function nudge(delta) {
  const r = selectedRoom();
  if (!r) return;
  resetHide();
  const next = shown(r) + delta;
  if (next > (r.max ?? MAX) + 0.01 || next < MIN - 0.01) {      // already at the limit: flash, don't change
    flashLimit(document.getElementById(delta > 0 ? "dplus" : "dmin"));
    return;
  }
  if (r.boost) change(r, { boost: next }, { boost: Object.assign({}, r.boost, { target: next }) });
  else change(r, { target: next });
}

function pickTimer(minutes) {
  // Always: stop the boost, back to the normal target.
  // A duration: the temperature shown now holds for that long. If you first pressed + under
  // "Always", the normal target goes back to what it was when you opened the dock.
  const r = selectedRoom();
  if (!r) return;
  resetHide();
  if (!minutes) {
    if (r.boost) change(r, { boost: null });
    return;
  }
  const temp = shown(r);
  const base = r.boost ? r.target : openTarget;
  change(r, { boost: temp, minutes: minutes, target: base },
         { target: base, boost: { target: temp, minutes: minutes, until: Date.now() / 1000 + clockSkew + minutes * 60 } });
}

document.getElementById("dmin").onclick = () => nudge(-0.5);
document.getElementById("dplus").onclick = () => nudge(0.5);
document.addEventListener("click", (e) => {
  if (!selected) return;
  if (e.target.closest("#dock")) resetHide();
  else if (!e.target.closest(".card")) hideDock();
});

async function change(room, patch, local) {
  // patch: sent to the server; local: applied to the card right away (defaults to patch)
  Object.assign(room, local || patch);
  if (patch.target !== undefined) room.target = Math.max(MIN, Math.min(room.max ?? MAX, room.target));
  render();
  try {
    await fetch("api/set", { method: "POST", headers: { "Content-Type": "application/json" },
                             body: JSON.stringify(Object.assign({ name: room.name }, patch, patch.target !== undefined ? { target: room.target } : {})) });
  } catch (e) {}
  setTimeout(load, 1500);
}

async function toggleAway(group) {
  // group: one group's away mode; nothing (the bottom button): the whole house
  const body = {};
  if (group && group.name !== undefined && !single()) {
    group.away = !group.away;
    body.away = group.away;
    body.group = group.name;
    away = groups.some(g => g.away);
  } else {
    away = !away;
    for (const g of groups) g.away = away;
    body.away = away;
  }
  hideDock();
  try {
    await fetch("api/set", { method: "POST", headers: { "Content-Type": "application/json" },
                             body: JSON.stringify(body) });
  } catch (e) {}
  setTimeout(load, 1500);
}
document.getElementById("away").onclick = () => toggleAway();

async function load() {
  try {
    const r = await fetch("api/status");
    const j = await r.json();
    if (j.now) clockSkew = j.now - Date.now() / 1000;
    const w = j.total_power || 0;
    document.getElementById("power").textContent =
      "⚡ " + (w >= 1000 ? (w / 1000).toFixed(1).replace(".", ",") + " kW" : Math.round(w) + " W");
    if (j.away_text) { document.getElementById("awaybar").textContent = j.away_text; awayText = j.away_text; }
    const o = j.outdoor;
    document.getElementById("outdoor").textContent =
      (o && o.temp != null)
        ? Math.round(o.temp) + "° " + (o.humidity != null ? Math.round(o.humidity) + "%" : "")
        : "";
    // Only redraw when something visible changed (power is not on the cards),
    // so a tap is never lost because the button was replaced under your finger.
    const key = JSON.stringify(j.rooms.map(({ power, ...rest }) => rest)) + j.away + JSON.stringify(j.groups);
    if (key !== lastKey) {
      lastKey = key;
      data = j.rooms;
      away = j.away;
      groups = j.groups || [];
      render();
    }
    document.getElementById("foot").textContent = T.updated + " " + new Date().toLocaleTimeString();
  } catch (e) {
    document.getElementById("foot").textContent = T.no_conn;
  }
}

// Block double-tap zoom, but still count the second tap as a click
let lastTap = 0;
document.addEventListener("touchend", (e) => {
  const now = Date.now();
  if (now - lastTap < 350) {
    e.preventDefault();
    const target = e.target.closest && e.target.closest("button, .card");
    if (target) target.click();
  }
  lastTap = now;
}, { passive: false });

// Block pinch zoom (iOS)
document.addEventListener("gesturestart", (e) => e.preventDefault());

load();
setInterval(load, 10000);
</script>
</body>
</html>
"""


def status_payload():
    out = []
    with LOCK:
        for room in ROOMS:
            name = room["name"]
            st = STATE.get(name, {})
            group = group_of(room)
            out.append({
                "name": name,
                "group": group,
                "max": group_max(group),
                "temp": st.get("temp"),
                "humidity": st.get("humidity"),
                "heater_on": st.get("heater_on", False),
                "problem": st.get("problem"),
                "target": SETTINGS[name]["target"],          # normal target
                "boost": dict(active_boost(name)) if active_boost(name) else None,
                # effective state: in away mode a switched-off room may still heat
                "enabled": SETTINGS[name]["enabled"] or (is_away(group) and AWAY_INCLUDES_DISABLED),
                # only count power while the plug is really on
                "power": (st.get("power") or 0) if st.get("heater_on") else 0,
            })
        total = sum(r["power"] for r in out)
        groups = [{"name": g["name"], "max": g["max_temp"], "away": is_away(g["name"])}
                  for g in GROUPS if any(group_of(r) == g["name"] for r in ROOMS)]
        return {"away": any(g["away"] for g in groups), "groups": groups, "outdoor": dict(OUTDOOR),
                "now": time.time(),
                "total_power": total, "away_text": away_text(), "rooms": out}


def render_page():
    return (PAGE.replace("__T__", json.dumps(TEXT))
                .replace("__AWAYBAR__", html.escape(away_text()))
                .replace("__TITLE__", html.escape(TITLE))
                .replace("__LANG__", LANG)
                .replace("__MIN__", str(MIN_TEMP))
                .replace("__MAX__", str(MAX_TEMP))
                .replace("__BOOSTS__", json.dumps(BOOST_MINUTES)))


STATIC_FILES = {f"logo-{part}-{theme}.png" for part in ("letters", "shadow") for theme in ("light", "dark")}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        raw = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.startswith("/static/") and self.path[8:] in STATIC_FILES:
            try:
                with open(os.path.join(BASE_DIR, "static", self.path[8:]), "rb") as f:
                    raw = f.read()
            except OSError:
                return self._send(404, "{}")
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "max-age=86400")
            self.end_headers()
            self.wfile.write(raw)
        elif self.path in ("/", "/index.html"):
            self._send(200, render_page(), "text/html")
        elif self.path == "/api/status":
            self._send(200, json.dumps(status_payload()))
        else:
            self._send(404, "{}")

    def do_POST(self):
        if self.path != "/api/set":
            return self._send(404, "{}")
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length))

            # Away mode on/off (no room name): for one "group", or for every group
            if "away" in body and "name" not in body:
                group = body.get("group")
                if group is not None and not any(g["name"] == group for g in GROUPS):
                    return self._send(400, '{"error":"unknown group"}')
                with LOCK:
                    set_away(body["away"], group)
                    save_settings()
                log(f"Web: away mode {'ON' if body['away'] else 'OFF'}"
                    + (f" for {group}" if group else ""))
                WAKE.set()
                return self._send(200, json.dumps(status_payload()))

            name = body["name"]
            with LOCK:
                if name not in SETTINGS:
                    return self._send(400, '{"error":"unknown room"}')
                if "target" in body:
                    SETTINGS[name]["target"] = clamp_target(body["target"], group_of(room_by_name(name)))
                if "enabled" in body:
                    SETTINGS[name]["enabled"] = bool(body["enabled"])
                if "boost" in body:
                    # {"boost": 20, "minutes": 30} starts (or restarts) a boost,
                    # {"boost": 20.5} changes the temperature of the running one, {"boost": null} stops it
                    if body["boost"] is None:
                        SETTINGS[name].pop("boost", None)
                    elif body.get("minutes"):
                        start_boost(name, body["boost"], body["minutes"])
                    elif active_boost(name):
                        SETTINGS[name]["boost"]["target"] = clamp_target(
                            body["boost"], group_of(room_by_name(name)))
                    else:
                        return self._send(400, '{"error":"no boost running: give minutes"}')
                save_settings()
            log(f"Web: {name} -> {SETTINGS[name]}")
            WAKE.set()   # let the thermostat react right away
            self._send(200, json.dumps(status_payload()))
        except Exception as e:
            self._send(400, json.dumps({"error": str(e)}))


def main():
    global TOKEN
    load_settings()
    if not DEMO:
        if not HUB_IP:
            sys.exit("DIRIGERA_IP is not set (put it in .env, see .env.example).")
        try:
            TOKEN = open(TOKEN_FILE, encoding="utf-8").read().strip()
        except FileNotFoundError:
            sys.exit(f"Token file {TOKEN_FILE} not found. Run: python3 tools/get_token.py {HUB_IP}")
    if DRY_RUN:
        thermostat_loop()
        return
    server = ThreadingHTTPServer(("0.0.0.0", WEB_PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log(f"Web interface on port {WEB_PORT}" + (" (DEMO mode, fake data)" if DEMO else ""))
    if DEMO:
        demo_loop()
    else:
        thermostat_loop()


if __name__ == "__main__":
    main()
