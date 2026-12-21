"""Pengganti loop pantau script lama: panggil API berkala, simpan ke CSV + TXT."""
import csv
import os
import time
from pathlib import Path

import requests

API_URL = os.environ.get("API_URL") or input("URL API (https://xxx.vercel.app): ").strip()
API_KEY = os.environ.get("API_KEY") or "20aItrZgE76Uxq5ssDw2qZB5VtJWjZNWlYhJZyP84Yg"
FIELDS = ["cid", "waktu", "username", "sumber", "link_wa", "komentar_asli"]
CSV_PATH, TXT_PATH = Path("wa_grup_tiktok.csv"), Path("wa_links.txt")
FIRST_PAGES, POLL_PAGES, INTERVAL = 20, 2, 30


def load_seen():
    seen = set()
    if TXT_PATH.exists():
        seen.update(TXT_PATH.read_text(encoding="utf-8").split())
    return seen


def save(rows, seen):
    new = [r for r in rows if r["link_wa"] not in seen]
    if not new:
        return
    write_header = not CSV_PATH.exists() or CSV_PATH.stat().st_size == 0
    with CSV_PATH.open("a", newline="", encoding="utf-8-sig") as fc, TXT_PATH.open("a", encoding="utf-8") as ft:
        writer = csv.DictWriter(fc, fieldnames=FIELDS)
        if write_header:
            writer.writeheader()
        for r in new:
            seen.add(r["link_wa"])
            writer.writerow(r)
            ft.write(r["link_wa"] + "\n")
            print(f"[{r['sumber']}] @{r['username']} -> {r['link_wa']}")


def run_round(url, replies, total_pages, seen):
    position = {"cursor": 0, "offset": 0}
    pages_left = total_pages
    while position and pages_left > 0:
        resp = requests.get(
            API_URL.rstrip("/") + "/api/scan",
            params={"url": url, "pages": 1, "replies": replies, **position},
            headers={"X-API-Key": API_KEY},
            timeout=100,
        )
        try:
            data = resp.json()
        except ValueError:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        if not data.get("ok"):
            raise RuntimeError(data.get("error"))
        save(data["results"], seen)
        for warning in data["warnings"]:
            print(f"[WARN] {warning}")
        position = data["next"]
        if not data["timed_out"]:
            pages_left -= 1


def main():
    url = input("URL atau Video ID TikTok: ").strip()
    replies = 1 if input("Ikut scan balasan? (y/N): ").strip().lower() == "y" else 0
    seen = load_seen()
    pages = FIRST_PAGES
    try:
        while True:
            try:
                run_round(url, replies, pages, seen)
                pages = POLL_PAGES
                print(f"[INFO] Total tersimpan: {len(seen)}. Cek lagi {INTERVAL} detik.")
            except (requests.RequestException, RuntimeError) as e:
                print(f"[ERROR] {e}")
            time.sleep(INTERVAL)
    except KeyboardInterrupt:
        print("\nSelesai.")


if __name__ == "__main__":
    main()
