"""
Unduh data kualitas udara New York City dari OpenAQ API v3 ke CSV (format long).

Pemakaian (PowerShell):
    python -m pip install requests
    $env:OPENAQ_API_KEY="c5cea9f4b339ece77f6d0ee0ca9671211cf342c648e48504a988e55b4fc0bb8a"
    python collect_openaq_nyc.py --interval days
    python collect_openaq_nyc.py --interval days --from 2022-01-01T00:00:00Z --to 2026-11-30T23:59:59Z

Hasil di ./data_nyc:
    openaq_nyc_locations.csv     metadata stasiun, provider, lisensi, rentang data
    openaq_nyc_measurements.csv  pengukuran (long)
    .done_sensors.txt            penanda sensor selesai (bisa dilanjutkan)
"""
import argparse
import csv
import os
import sys
import time

import requests

BASE = "https://api.openaq.org/v3"
KEY = os.environ.get("OPENAQ_API_KEY")
PARAMS_WANTED = {"pm25", "pm10", "no2", "o3", "co", "so2"}
SLEEP = 1.1
NYC_BBOX = "-74.26,40.49,-73.70,40.92"
NYC_CENTER = "40.7128,-74.0060"

if not KEY:
    sys.exit("Set dulu environment variable OPENAQ_API_KEY (di jendela PowerShell yang sama)")

S = requests.Session()
S.headers.update({"X-API-Key": KEY})
REQ_COUNT = 0
LAST_HDR = {}


def get(path, params=None):
    for attempt in range(8):
        try:
            r = S.get(f"{BASE}{path}", params=params, timeout=60)
        except requests.RequestException as e:
            print(f"  jaringan error ({e}), coba lagi...")
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code in (401, 403):
            sys.exit(f"Error {r.status_code}: API key salah atau belum aktif.")
        if r.status_code == 429:
            try:
                wait = int(float(r.headers.get("x-ratelimit-reset", 60)))
            except ValueError:
                wait = 60
            print(f"  429 rate limit, tunggu {max(wait, 5) + 1}s")
            time.sleep(max(wait, 5) + 1)
            continue
        if r.status_code >= 500:
            time.sleep(5 * (attempt + 1))
            continue
        r.raise_for_status()
        global REQ_COUNT, LAST_HDR
        REQ_COUNT += 1
        LAST_HDR = {k: v for k, v in r.headers.items() if k.lower().startswith("x-ratelimit")}
        time.sleep(SLEEP)
        return r.json()
    raise RuntimeError(f"Gagal: {path}")


def paged(path, params):
    page = 1
    while True:
        data = get(path, dict(params, page=page))
        results = data.get("results", [])
        yield from results
        if len(results) < params.get("limit", 100):
            break
        page += 1


def find_locations(bbox):
    locs = list(paged("/locations", {"bbox": bbox, "limit": 1000}))
    if not locs:
        print("bbox kosong, coba titik + radius 25 km")
        locs = list(paged("/locations", {"coordinates": NYC_CENTER, "radius": 25000, "limit": 1000}))
    return locs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", choices=["hours", "days"], default="days")
    ap.add_argument("--from", dest="dfrom", default="2021-01-01T00:00:00Z")
    ap.add_argument("--to", dest="dto", default="2025-12-31T23:59:59Z")
    ap.add_argument("--bbox", default=NYC_BBOX)
    ap.add_argument("--out", default="data_nyc")
    ap.add_argument("--first-before", default="",
                    help="hanya lokasi yang datanya mulai SEBELUM tanggal ini, mis. 2022-01-01")
    ap.add_argument("--max-sensors", type=int, default=0,
                    help="mode tes: hanya unduh N sensor pertama (0 = semua)")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    locations = find_locations(a.bbox)
    print(f"{len(locations)} lokasi ditemukan di area New York")
    if not locations:
        sys.exit("0 lokasi. Kirim output ini ke tim.")

    sensors = []
    loc_path = os.path.join(a.out, "openaq_nyc_locations.csv")
    with open(loc_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["location_id", "name", "locality", "lat", "lon", "provider",
                    "is_mobile", "datetime_first", "datetime_last", "licenses", "parameters"])
        for loc in locations:
            sens = loc.get("sensors", [])
            pnames = sorted({s["parameter"]["name"] for s in sens})
            coords = loc.get("coordinates") or {}
            first = (loc.get("datetimeFirst") or {}).get("utc")
            last = (loc.get("datetimeLast") or {}).get("utc")
            w.writerow([
                loc["id"], loc.get("name"), loc.get("locality"),
                coords.get("latitude"), coords.get("longitude"),
                (loc.get("provider") or {}).get("name"), loc.get("isMobile"),
                first, last, str(loc.get("licenses")), ",".join(pnames),
            ])
            if loc.get("isMobile"):
                continue
            if last and last[:10] < a.dfrom[:10]:
                continue
            if first and first[:10] > a.dto[:10]:
                continue
            if a.first_before and (not first or first[:10] >= a.first_before[:10]):
                continue
            for s in sens:
                p = s["parameter"]
                if p["name"] in PARAMS_WANTED:
                    sensors.append((s["id"], loc["id"], p["name"], p.get("units")))
    print(f"{len(sensors)} sensor akan diunduh (polutan utama, stasiun tetap)")
    print("Metadata stasiun ->", loc_path)

    if a.max_sensors:
        sensors = sensors[:a.max_sensors]
        print(f"MODE TES: hanya {len(sensors)} sensor pertama")
    t_start = time.time()

    done_path = os.path.join(a.out, ".done_sensors.txt")
    done = set(open(done_path).read().split()) if os.path.exists(done_path) else set()
    meas_path = os.path.join(a.out, "openaq_nyc_measurements.csv")
    new_file = not os.path.exists(meas_path)
    d_from, d_to = a.dfrom[:10], a.dto[:10]

    with open(meas_path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(["location_id", "sensor_id", "parameter", "units", "datetime_utc", "value"])
        total = 0
        for i, (sid, lid, pname, units) in enumerate(sensors, 1):
            if str(sid) in done:
                continue
            rows, seen = [], set()
            try:
                for m in paged(f"/sensors/{sid}/{a.interval}", {
                    "datetime_from": a.dfrom, "datetime_to": a.dto, "limit": 1000,
                }):
                    dt = ((m.get("period") or {}).get("datetimeFrom") or {}).get("utc")
                    v = m.get("value")
                    if not dt or v is None:
                        continue
                    if dt[:10] < d_from or dt[:10] > d_to:   # filter rentang di sisi klien
                        continue
                    if dt in seen:                           # buang duplikat
                        continue
                    seen.add(dt)
                    rows.append([lid, sid, pname, units, dt, v])
            except (requests.RequestException, RuntimeError) as e:
                print(f"  sensor {sid} GAGAL, tidak ditandai selesai: {e}")
                continue
            w.writerows(rows)
            f.flush()
            with open(done_path, "a") as d:
                d.write(f"{sid}\n")
            total += len(rows)
            print(f"[{i}/{len(sensors)}] sensor {sid} ({pname}, lokasi {lid}): {len(rows)} baris | total sesi ini {total}")
            print(f"    request sejauh ini: {REQ_COUNT} | waktu: {time.time()-t_start:.0f}s | header limit: {LAST_HDR}")

    print("Selesai ->", meas_path)


if __name__ == "__main__":
    main()
