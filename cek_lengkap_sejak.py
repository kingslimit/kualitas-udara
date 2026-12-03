"""
cek_lengkap_sejak.py
Untuk tiap stasiun India yang punya 5 polutan (pm25, o3, no2, co, so2), hitung
SEJAK KAPAN kelimanya sama-sama punya data (irisan rentang tanggal sensor).

    lengkap_sejak  = tanggal pertama TERBARU di antara 5 sensor (semua sudah mulai)
    lengkap_sampai = tanggal terakhir TERAWAL di antara 5 sensor (belum ada yang berhenti)

Tidak ada filter tahun. Hasil hanya menunjukkan rentang, bukan jumlah hari terisi
(sensor bisa bolong di tengah; itu dicek nanti di Spark).

Butuh cek_kota_india.py di folder yang sama.

Pakai (PowerShell):
    $env:OPENAQ_API_KEY="key_kamu"
    python cek_lengkap_sejak.py --provider CPCB
    python cek_lengkap_sejak.py --provider CPCB --limit 30     # uji kecil
    python cek_lengkap_sejak.py --provider CPCB --min-tahun 4  # ranking kota

Output: data_in/india_lengkap_sejak.csv
"""
import argparse
import csv
import json
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import date

import requests

from cek_kota_india import (REQUIRED, Client, fetch_locations, get_city,
                            params_of, utc_date)

PARAMS = sorted(REQUIRED)


def sensor_ranges(c, loc_id):
    """{parameter: (first, last)}; kalau ada beberapa sensor sama, ambil rentang terluas."""
    data = c.get(f"/locations/{loc_id}/sensors")
    found = {}
    for s in data.get("results", []):
        name = (s.get("parameter") or {}).get("name")
        if name not in REQUIRED:
            continue
        f, l = utc_date(s.get("datetimeFirst")), utc_date(s.get("datetimeLast"))
        if name in found:
            of, ol = found[name]
            f = min(x for x in (f, of) if x) if (f or of) else None
            l = max(x for x in (l, ol) if x) if (l or ol) else None
        found[name] = (f, l)
    return found


def overlap(found):
    """Return (status, sejak, sampai, hari)."""
    if not REQUIRED <= set(found):
        return "sensor_kurang", "", "", 0
    firsts = [found[p][0] for p in PARAMS]
    lasts = [found[p][1] for p in PARAMS]
    if not all(firsts) or not all(lasts):
        return "tanggal_kosong", "", "", 0
    s, e = max(firsts), min(lasts)
    if s > e:
        return "tidak_beririsan", s, e, 0
    days = (date.fromisoformat(e) - date.fromisoformat(s)).days + 1
    return "ok", s, e, days


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", default="IN")
    ap.add_argument("--provider", default="", help="mis. CPCB")
    ap.add_argument("--limit", type=int, default=None, help="batasi jumlah lokasi (uji)")
    ap.add_argument("--min-tahun", type=float, default=3,
                    help="minimal lama irisan (tahun) untuk ranking kota")
    ap.add_argument("--sebelum", type=int, default=None,
                    help="hanya cek stasiun yang metadata-nya mulai <= tahun ini (mis. 2018)")
    ap.add_argument("--aktif-sampai", default=None,
                    help="hanya cek stasiun yang data terakhirnya >= tanggal ini (YYYY-MM-DD)")
    ap.add_argument("--sejak-maks", default=None,
                    help="syarat akhir: lengkap_sejak <= tanggal ini (mis. 2018-12-31)")
    ap.add_argument("--sampai-min", default=None,
                    help="syarat akhir: lengkap_sampai >= tanggal ini (mis. 2026-11-01)")
    ap.add_argument("--out", default="data_in")
    a = ap.parse_args()

    key = os.environ.get("OPENAQ_API_KEY")
    if not key:
        sys.exit('Set dulu: $env:OPENAQ_API_KEY="key_kamu"')
    os.makedirs(a.out, exist_ok=True)
    c = Client(key)

    print(f"Mengambil lokasi negara {a.iso} ...")
    locs = fetch_locations(c, a.iso, a.limit)

    cand = []
    for loc in locs:
        provider = (loc.get("provider") or {}).get("name", "")
        if a.provider and a.provider.lower() not in provider.lower():
            continue
        if loc.get("isMobile") or not REQUIRED <= params_of(loc):
            continue
        city, _ = get_city(loc)
        coords = loc.get("coordinates") or {}
        cand.append({
            "location_id": loc.get("id"), "name": loc.get("name"), "city": city,
            "provider": provider, "lat": coords.get("latitude"),
            "lon": coords.get("longitude"),
            "loc_first": utc_date(loc.get("datetimeFirst")),
            "loc_last": utc_date(loc.get("datetimeLast")),
        })
    print(f"Stasiun dengan 5 polutan (metadata): {len(cand)}")

    # Saringan gratis dari metadata lokasi (tanpa request tambahan).
    # Irisan lengkap tidak mungkin mulai sebelum sensor tertua, dan tidak mungkin
    # berakhir setelah sensor terbaru, jadi saringan ini tidak membuang yang valid.
    if a.sebelum:
        lim = f"{a.sebelum}-12-31"
        cand = [r for r in cand if r["loc_first"] and r["loc_first"] <= lim]
        print(f"  setelah --sebelum {a.sebelum}: {len(cand)}")
    if a.aktif_sampai:
        cand = [r for r in cand if r["loc_last"] and r["loc_last"] >= a.aktif_sampai]
        print(f"  setelah --aktif-sampai {a.aktif_sampai}: {len(cand)}")
    total = len(cand)
    est = total * 1.2 / 60
    print(f"Akan dicek: {total} stasiun (perkiraan {est:.1f} menit)")

    # Cache hasil per stasiun, supaya kalau terputus tidak mengulang dari awal.
    cache_path = os.path.join(a.out, ".lengkap_cache.jsonl")
    cache = {}
    if os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                    cache[d["id"]] = {k: tuple(v) for k, v in d["found"].items()}
                except (ValueError, KeyError):
                    pass
        print(f"Cache: {len(cache)} stasiun sudah pernah dicek")

    def process(r):
        """Return True kalau memanggil API (untuk jeda), False kalau dari cache."""
        requested = False
        found = cache.get(r["location_id"])
        if found is None:
            found = sensor_ranges(c, r["location_id"])
            cache[r["location_id"]] = found
            with open(cache_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"id": r["location_id"], "found": found}) + "\n")
            requested = True
        for p in PARAMS:
            r[f"{p}_first"], r[f"{p}_last"] = found.get(p, ("", ""))
            r[f"{p}_first"] = r[f"{p}_first"] or ""
            r[f"{p}_last"] = r[f"{p}_last"] or ""
        r["status"], r["lengkap_sejak"], r["lengkap_sampai"], r["hari"] = overlap(found)
        r["tahun"] = round(r["hari"] / 365.25, 2)
        return requested

    errors = []
    for i, r in enumerate(cand, 1):
        requested = True
        try:
            requested = process(r)
        except (RuntimeError, requests.RequestException) as e:
            errors.append((r, str(e)))
            r["status"] = "error"
        if requested:
            time.sleep(1.1)  # di bawah 60 request/menit
        print(f"\r  {i}/{total} ({i / total * 100:5.1f}%)", end="", flush=True)
    print()

    if errors:
        print(f"{len(errors)} stasiun error, ulang setelah jeda 30 detik ...")
        time.sleep(30)
        for r, _ in errors:
            try:
                process(r)
            except (RuntimeError, requests.RequestException) as e:
                r["status"] = "error"
                print(f"  tetap gagal: {r['location_id']} -> {e}")
            time.sleep(1.1)

    # tulis CSV
    fields = (["location_id", "name", "city", "provider", "lat", "lon",
               "loc_first", "loc_last"]
              + [f"{p}_{k}" for p in PARAMS for k in ("first", "last")]
              + ["status", "lengkap_sejak", "lengkap_sampai", "hari", "tahun"])
    path = os.path.join(a.out, "india_lengkap_sejak.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, restval="", extrasaction="ignore")
        w.writeheader()
        w.writerows(cand)

    ok = [r for r in cand if r["status"] == "ok"]

    print("\n=== RINGKASAN ===")
    for st, n in Counter(r["status"] for r in cand).most_common():
        print(f"  {st:<16} {n}")

    if ok:
        print("\nStasiun lengkap, dikelompokkan menurut tahun MULAI lengkap:")
        by_year = Counter(r["lengkap_sejak"][:4] for r in ok)
        for y in sorted(by_year):
            print(f"  sejak {y}: {by_year[y]}")

        print("\nStasiun menurut lama irisan lengkap:")
        for th in (1, 2, 3, 4, 5, 6, 7, 8):
            n = sum(1 for r in ok if r["tahun"] >= th)
            print(f"  >= {th} tahun: {n}")

        print("\nRentang irisan tiap stasiun:")
        print(f"  paling awal mulai : {min(r['lengkap_sejak'] for r in ok)}")
        print(f"  paling akhir mulai: {max(r['lengkap_sejak'] for r in ok)}")
        print(f"  paling awal selesai : {min(r['lengkap_sampai'] for r in ok)}")
        print(f"  paling akhir selesai: {max(r['lengkap_sampai'] for r in ok)}")

        keep = [r for r in ok if r["tahun"] >= a.min_tahun]
        by_city = defaultdict(list)
        for r in keep:
            by_city[r["city"]].append(r)
        ranking = sorted(by_city.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        print(f"\nKota dengan stasiun lengkap >= {a.min_tahun:g} tahun "
              f"({len(keep)} stasiun, {len(ranking)} kota):")
        print(f"{'No':>3}  {'Kota':<26}{'Stasiun':>8}  {'Sejak (paling awal)':>20}")
        for i, (city, rs) in enumerate(ranking[:20], 1):
            print(f"{i:>3}  {city:<26}{len(rs):>8}  "
                  f"{min(r['lengkap_sejak'] for r in rs):>20}")

    if a.sejak_maks or a.sampai_min:
        sel = [r for r in ok
               if (not a.sejak_maks or r["lengkap_sejak"] <= a.sejak_maks)
               and (not a.sampai_min or r["lengkap_sampai"] >= a.sampai_min)]
        print(f"\n=== MEMENUHI SYARAT: lengkap sejak <= {a.sejak_maks or '-'}, "
              f"aktif sampai >= {a.sampai_min or '-'} ===")
        print(f"Jumlah stasiun: {len(sel)}")
        by_city = defaultdict(list)
        for r in sel:
            by_city[r["city"]].append(r)
        ranking = sorted(by_city.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        print(f"Jumlah kota   : {len(ranking)}")
        print(f"{'No':>3}  {'Kota':<26}{'Stasiun':>8}")
        for i, (city, rs) in enumerate(ranking[:25], 1):
            print(f"{i:>3}  {city:<26}{len(rs):>8}")
        sel_path = os.path.join(a.out, "india_lengkap_terpilih.csv")
        with open(sel_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields, restval="", extrasaction="ignore")
            w.writeheader()
            w.writerows(sel)
        with open(os.path.join(a.out, "india_location_ids.txt"), "w") as f:
            f.write("\n".join(str(r["location_id"]) for r in sel))
        print(f"File terpilih: {sel_path} (+ india_location_ids.txt)")

    print(f"\nFile: {path}")


if __name__ == "__main__":
    main()