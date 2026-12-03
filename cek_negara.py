"""
Hitung stasiun "lengkap" per negara di OpenAQ API v3.

Lengkap = stasiun tetap yang punya pm25, o3, no2, co, so2
          dan data pertama <= 2021-01-01, data terakhir >= 2025-01-01.
"Hampir lengkap" = punya pm25 + minimal 3 dari 4 polutan lainnya (kondisi sama).

Pakai (PowerShell):
    $env:OPENAQ_API_KEY="key_kamu"
    python cek_negara.py                      # negara default
    python cek_negara.py US IN DE FR ID       # pilih sendiri (kode ISO 2 huruf)

Catatan: negara besar (misalnya US) butuh puluhan request; batas gratis
60 request/menit, jadi skrip memberi jeda otomatis.
"""
import os
import sys
import time

import requests

BASE = "https://api.openaq.org/v3"
KEY = os.environ.get("OPENAQ_API_KEY")
NEED = {"pm25", "o3", "no2", "co", "so2"}
FIRST_MAX = "2021-01-01"
LAST_MIN = "2025-01-01"
DEFAULT = ["US", "IN", "CN", "DE", "FR", "GB", "ES", "AU", "TH", "MN", "ID"]

if not KEY:
    sys.exit("Set dulu environment variable OPENAQ_API_KEY")

S = requests.Session()
S.headers.update({"X-API-Key": KEY})


def get(path, params):
    for attempt in range(6):
        r = S.get(f"{BASE}{path}", params=params, timeout=60)
        if r.status_code == 429:
            wait = int(r.headers.get("x-ratelimit-reset", 60))
            print(f"  429 rate limit, tunggu {wait}s")
            time.sleep(max(wait, 5) + 1)
            continue
        if r.status_code >= 500:
            time.sleep(5 * (attempt + 1))
            continue
        r.raise_for_status()
        time.sleep(1.1)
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


def main():
    codes = [c.upper() for c in sys.argv[1:]] or DEFAULT
    countries = {c.get("code"): c for c in paged("/countries", {"limit": 1000})}

    print(f"{'negara':<28}{'lokasi':>8}{'tetap':>8}{'lengkap(5/5)':>14}{'hampir(pm25+3)':>16}")
    for code in codes:
        c = countries.get(code)
        if not c:
            print(f"{code:<28}tidak ditemukan")
            continue
        total = fixed = complete = almost = 0
        providers = {}
        for loc in paged("/locations", {"countries_id": c["id"], "limit": 1000}):
            total += 1
            if loc.get("isMobile"):
                continue
            fixed += 1
            names = {s["parameter"]["name"] for s in loc.get("sensors", [])}
            first = ((loc.get("datetimeFirst") or {}).get("utc") or "9999")[:10]
            last = ((loc.get("datetimeLast") or {}).get("utc") or "")[:10]
            if not (first <= FIRST_MAX and last >= LAST_MIN):
                continue
            if NEED <= names:
                complete += 1
                p = (loc.get("provider") or {}).get("name", "?")
                providers[p] = providers.get(p, 0) + 1
            elif "pm25" in names and len(names & (NEED - {"pm25"})) >= 3:
                almost += 1
        label = f"{c.get('name')} ({code})"
        print(f"{label:<28}{total:>8}{fixed:>8}{complete:>14}{almost:>16}")
        if providers:
            top = sorted(providers.items(), key=lambda kv: -kv[1])[:3]
            print("    provider teratas:", ", ".join(f"{k}:{v}" for k, v in top))


if __name__ == "__main__":
    main()
