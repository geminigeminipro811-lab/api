"""Cek apakah link undangan grup WhatsApp masih aktif (lewat halaman undangannya)."""
import html
import re
from concurrent.futures import ThreadPoolExecutor

import requests

TITLE_RE = re.compile(r'<meta\s+property="og:title"\s+content="([^"]*)"', re.IGNORECASE)
GENERIC_TITLES = {"whatsapp group invite", "undangan grup whatsapp"}


def check_link(link):
    """Kembalikan ("aktif" | "mati" | "tidak_diketahui", nama_grup)."""
    try:
        resp = requests.get(link, timeout=(4, 8), headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US"})
        resp.raise_for_status()
    except requests.RequestException:
        return "tidak_diketahui", ""
    match = TITLE_RE.search(resp.text)
    if not match:
        return "tidak_diketahui", ""
    name = html.unescape(match.group(1)).strip()
    if not name or name.lower() in GENERIC_TITLES:
        return "mati", ""
    return "aktif", name


def filter_active(data):
    """Buang link mati dari hasil scan. Link yang tidak bisa dicek tetap disimpan."""
    links = data["links"]
    with ThreadPoolExecutor(max_workers=8) as pool:
        status = dict(zip(links, pool.map(check_link, links)))
    dead = [link for link in links if status[link][0] == "mati"]

    # Pengaman: kalau SEMUA dianggap mati, kemungkinan pengecekannya yang bermasalah
    if len(dead) > 3 and len(dead) == len(links):
        data["warnings"].append("Cek link aktif tidak bisa dipercaya, semua link ditampilkan")
        return data

    kept = []
    for row in data["results"]:
        state, name = status[row["link_wa"]]
        if state != "mati":
            kept.append({**row, "status": state, "nama_grup": name})
    unknown = sum(r["status"] == "tidak_diketahui" for r in kept)
    if unknown:
        data["warnings"].append(f"{unknown} link tidak bisa dicek, tetap ditampilkan")
    data.update(results=kept, links=[r["link_wa"] for r in kept], total=len(kept), link_mati=dead)
    return data
