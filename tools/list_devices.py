#!/usr/bin/env python3
"""
Lists the temperature sensors and outlets known to your DIRIGERA hub, with the
IDs you need in config.json.

  python3 tools/list_devices.py            (uses DIRIGERA_IP from .env)
  python3 tools/list_devices.py <hub-ip>

Standard library only.
"""
import json
import os
import ssl
import sys
import urllib.request

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_env_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except FileNotFoundError:
        pass


def summarize(devices):
    """Returns (sensors, outlets), each a list of dicts. Pure function, easy to test."""
    by_id = {d["id"]: d for d in devices}
    sensors, outlets = [], []
    for d in devices:
        attrs = d.get("attributes", {})
        base = d["id"].rsplit("_", 1)[0]
        room = (d.get("room") or {}).get("name", "").strip()
        if "currentTemperature" in attrs:
            hum = by_id.get(base + "_2", {}).get("attributes", {}).get("currentRH")
            sensors.append({"id": d["id"], "name": attrs.get("customName"), "room": room,
                            "temp": attrs["currentTemperature"], "humidity": hum,
                            "model": attrs.get("model"), "reachable": d.get("isReachable")})
        elif d.get("type") == "outlet":
            meter = "currentActivePower" in by_id.get(base + "_2", {}).get("attributes", {})
            outlets.append({"id": d["id"], "name": attrs.get("customName"), "room": room,
                            "on": attrs.get("isOn"), "power_meter": meter,
                            "model": attrs.get("model"), "reachable": d.get("isReachable")})
    return sensors, outlets


def main():
    load_env_file(os.path.join(BASE_DIR, ".env"))
    ip = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("DIRIGERA_IP", "")
    if not ip:
        sys.exit("Give the hub IP as argument or set DIRIGERA_IP in .env")
    token_file = os.path.expanduser(os.environ.get("DIRIGERA_TOKEN_FILE", "~/dirigera_token"))
    token = open(token_file, encoding="utf-8").read().strip()

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(f"https://{ip}:8443/v1/devices",
                                 headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, context=ctx, timeout=15) as r:
        devices = json.load(r)

    sensors, outlets = summarize(devices)
    print('\nTemperature sensors  ->  "sensor" (and "outdoor_sensor") in config.json')
    for s in sensors:
        hum = f", {s['humidity']}%" if s["humidity"] is not None else ""
        print(f"  {s['id']}\n      {s['name']!r} [{s['room']}] {s['temp']:.1f}°C{hum}  ({s['model']})")
    print('\nOutlets  ->  "heater" in config.json')
    for o in outlets:
        meter = "power meter: yes" if o["power_meter"] else "power meter: no (counts as 0 W)"
        state = "on" if o["on"] else "off"
        reach = "" if o["reachable"] else "  UNREACHABLE"
        print(f"  {o['id']}\n      {o['name']!r} [{o['room']}] {state}, {meter}  ({o['model']}){reach}")
    print()


if __name__ == "__main__":
    main()
