"""
tes_openaq_2023_2024.py
Uji KECIL: apakah OpenAQ punya data harian 2023-2024 untuk stasiun India kita?
Hanya beberapa stasiun x beberapa sensor (sekitar 10-20 request), tidak mengubah data_in.

Pakai (PowerShell, dari folder repo):
    $env:OPENAQ_API_KEY="key_kamu"
    python tes_openaq_2023_2024.py
    python tes_openaq_2023_2024.py --stasiun 5631 50 235     # pilih sendiri
    python tes_openaq_2023_2024.py --jumlah 5                 # 5 stasiun pertama yang punya PM2.5

Output:
    - ringkasan di layar (jumlah hari per tahun per sensor, rentang sensor menurut OpenAQ)
    - data_in/tes_2023_2024.csv  (baris harian hasil uji)

API key dibaca dari environment variable OPENAQ_API_KEY. Jangan ditulis di file.
"""
import argparse
import csv
import os
import sys
import time
from collections import Counter

import requests

BASE = "https://api.openaq.org/v3"
PAUSE = 1.05  # di bawah 60 request/menit


def get(session, path, params=None):
    for coba in range(5):
        r = session.get(BASE + path, params=params, timeout=60)
        if r.status_code == 429:
            tunggu = int(r.headers.get("x-ratelimit-reset", 20)) + 1
            print(f"  (429, tunggu {tunggu} dtk)")
            time.sleep(tunggu)
            continue
        if r.status_code >= 400:
            print(f"  GAGAL {r.status_code} {path}: {r.text[:200]}")
            return None
        time.sleep(PAUSE)
        return r.json()
    return None


def pilih_stasiun(path_lokasi, jumlah):
    """Ambil stasiun dari openaq_locations.csv yang punya sensor PM2.5 dan NO2."""
    with open(path_lokasi, newline="", encoding="utf-8") as f:
        baris = list(csv.DictReader(f))
    hasil = [r for r in baris if r.get("sensor_pm25") and r.get("sensor_no2")]
    return hasil[:jumlah]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lokasi", default=os.path.join("data_in", "openaq_locations.csv"))
    ap.add_argument("--stasiun", nargs="*", type=int, help="location_id (opsional)")
    ap.add_argument("--jumlah", type=int, default=3, help="jumlah stasiun kalau --stasiun tidak diisi")
    ap.add_argument("--from", dest="dfrom", default="2023-01-01")
    ap.add_argument("--to", dest="dto", default="2024-12-31")
    ap.add_argument("--keluar", default=os.path.join("data_in", "tes_2023_2024.csv"))
    a = ap.parse_args()

    key = os.environ.get("OPENAQ_API_KEY")
    if not key:
        sys.exit('Set dulu: $env:OPENAQ_API_KEY="key_kamu"')
    if not os.path.exists(a.lokasi):
        sys.exit(f"{a.lokasi} tidak ada. Jalankan dari folder repo.")

    with open(a.lokasi, newline="", encoding="utf-8") as f:
        semua = {int(r["location_id"]): r for r in csv.DictReader(f)}
    if a.stasiun:
        stasiun = [semua[i] for i in a.stasiun if i in semua]
    else:
        stasiun = pilih_stasiun(a.lokasi, a.jumlah)
    if not stasiun:
        sys.exit("Tidak ada stasiun yang cocok.")

    s = requests.Session()
    s.headers["X-API-Key"] = key
    baris_out = []

    for st in stasiun:
        lid = int(st["location_id"])
        print(f"\n=== Stasiun {lid}: {st['name']} ({st['city']}) ===")
        for param in ("pm25", "no2"):
            sid = st.get(f"sensor_{param}")
            if not sid:
                print(f"  {param}: tidak ada sensor di CSV")
                continue
            sid = int(float(sid))

            # 1) rentang aktif sensor menurut OpenAQ
            meta = get(s, f"/sensors/{sid}")
            if meta and meta.get("results"):
                m = meta["results"][0]
                awal = ((m.get("datetimeFirst") or {}).get("utc") or "")[:10]
                akhir = ((m.get("datetimeLast") or {}).get("utc") or "")[:10]
                print(f"  {param} (sensor {sid}): OpenAQ mencatat aktif {awal or '?'} .. {akhir or '?'}")

            # 2) data harian 2023-2024
            data = get(s, f"/sensors/{sid}/days", {
                "datetime_from": f"{a.dfrom}T00:00:00Z",
                "datetime_to": f"{a.dto}T23:59:59Z",
                "limit": 1000})
            hasil = (data or {}).get("results", [])
            per_tahun = Counter()
            for r in hasil:
                if r.get("value") is None:
                    continue
                df = (r.get("period") or {}).get("datetimeFrom") or {}
                hari = (df.get("local") or "")[:10]
                if not hari:
                    continue
                per_tahun[hari[:4]] += 1
                cov = r.get("coverage") or {}
                baris_out.append({
                    "location_id": lid, "sensor_id": sid, "parameter": param,
                    "units": (r.get("parameter") or {}).get("units", ""),
                    "date_local": hari, "value": r.get("value"),
                    "percent_coverage": cov.get("percentCoverage"),
                })
            if per_tahun:
                print(f"  {param}: {sum(per_tahun.values())} hari  -> {dict(sorted(per_tahun.items()))}")
            else:
                print(f"  {param}: 0 hari di {a.dfrom}..{a.dto}")

    if baris_out:
        os.makedirs(os.path.dirname(a.keluar) or ".", exist_ok=True)
        with open(a.keluar, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(baris_out[0].keys()))
            w.writeheader()
            w.writerows(baris_out)
        print(f"\nTersimpan: {a.keluar} ({len(baris_out)} baris)")
    else:
        print("\nTidak ada data 2023-2024 yang kembali dari API untuk stasiun/sensor yang diuji.")


if __name__ == "__main__":
    main()
