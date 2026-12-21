"""Logika scraping komentar TikTok untuk link/QR grup WhatsApp (tanpa state di disk)."""
import io
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin, urlparse

import requests
import zxingcpp
from PIL import Image, ImageOps

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0.0.0 Safari/537.36"
)
LANG = "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7"
WIB = timezone(timedelta(hours=7))  # server Vercel memakai UTC
TIMEOUT = (4, 8)  # (connect, read) supaya proxy mati cepat dilewati
# Env PROXY_LIST_URL menimpa sumber proxy; isi "off" untuk tanpa proxy
PROXY_LIST_URL = os.environ.get("PROXY_LIST_URL") or "https://api.ikyyxd.my.id/v2l/proxy-free/ikyy-xsample"
PROXY_CACHE_SECONDS = 600
PROXY_TRIES = 3
_proxy_cache = {"at": 0.0, "items": []}
# Ingatan sementara (selama instance server hidup)
BAD_PROXY_SECONDS = 600
_bad_proxies = {}
_good_proxy = {"url": None}
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_REPLY_PAGES = 5

WA_LINK_RE = re.compile(
    r"(?:https?://)?(?:www\.)?chat\.whatsapp\.com/(?:invite/)?([A-Za-z0-9_-]{15,32})(?![A-Za-z0-9_-])(?:\?[^\s\"'<>)\],;]*)?",
    re.IGNORECASE,
)
VIDEO_ID_RE = re.compile(r"/(?:video|photo)/(\d+)")


class TikTokError(Exception):
    """TikTok menolak atau mengembalikan respons yang tidak bisa dipakai."""


def extract_wa_links(text):
    codes = dict.fromkeys(m.group(1) for m in WA_LINK_RE.finditer(text or ""))
    return [f"https://chat.whatsapp.com/{c}" for c in codes]


def _check_tiktok_url(url):
    """Hanya host tiktok.com, supaya API tidak bisa dipakai membuka URL sembarang."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (host == "tiktok.com" or host.endswith(".tiktok.com")):
        raise ValueError("URL harus mengarah ke tiktok.com")


def resolve_video(session, url_or_id):
    text = url_or_id.strip()
    if re.fullmatch(r"\d{15,22}", text):
        return text, f"https://www.tiktok.com/@_/video/{text}"
    if not text.startswith(("http://", "https://")):
        text = "https://" + text
    text = text.replace("http://", "https://", 1)

    # Redirect diikuti manual agar setiap hop dicek
    for _ in range(6):
        _check_tiktok_url(text)
        match = VIDEO_ID_RE.search(urlparse(text).path)
        if match:
            return match.group(1), text
        resp = session.get(text, timeout=TIMEOUT, allow_redirects=False)
        location = resp.headers.get("location")
        if not location:
            html = re.search(r"/(?:video|photo)/(\d{15,22})", resp.text)
            if html:
                return html.group(1), f"https://www.tiktok.com/@_/video/{html.group(1)}"
            break
        text = urljoin(text, location)
    raise ValueError("Tidak bisa mengambil video_id dari URL tersebut")


def _parse_proxies(entries):
    items = []
    for entry in entries:
        parts = str(entry).strip().split(":")
        if len(parts) == 4 and parts[1].isdigit():
            host, port, user, password = parts
            items.append(f"http://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}")
    return items


def pick_proxies(proxies):
    """Proxy terakhir yang berhasil dulu; yang baru saja gagal dilewati."""
    now = time.monotonic()
    usable = [p for p in proxies if now - _bad_proxies.get(p, -BAD_PROXY_SECONDS) >= BAD_PROXY_SECONDS]
    usable = usable or proxies
    random.shuffle(usable := list(usable))
    if _good_proxy["url"] in usable:
        usable.remove(_good_proxy["url"])
        usable.insert(0, _good_proxy["url"])
    return usable[:PROXY_TRIES]


def load_proxies():
    """Daftar "ip:port:user:pass" -> URL proxy HTTP. Disimpan sebentar di memori."""
    own = os.environ.get("PROXIES", "")  # proxy milik sendiri: ip:port:user:pass,ip:port:user:pass
    if own:
        return _parse_proxies(own.split(","))
    if PROXY_LIST_URL.lower() == "off":
        return []
    if _proxy_cache["items"] and time.monotonic() - _proxy_cache["at"] < PROXY_CACHE_SECONDS:
        return _proxy_cache["items"]
    try:
        resp = requests.get(PROXY_LIST_URL, timeout=TIMEOUT)
        resp.raise_for_status()
        items = _parse_proxies(resp.json())
    except (requests.RequestException, ValueError, TypeError):
        return _proxy_cache["items"]
    _proxy_cache.update(at=time.monotonic(), items=items)
    return items


def proxy_label(proxy):
    """ip:port saja, tanpa username/password."""
    return proxy.rsplit("@", 1)[-1] if proxy else "direct"


def _clean(message):
    return re.sub(r"//[^/\s'@]+@", "//***@", str(message))


def _short(error):
    """Pesan error ringkas untuk respons API."""
    text = _clean(error)
    if "ProxyError" in text or "Unable to connect to proxy" in text:
        return "proxy tidak bisa dihubungi"
    if "timed out" in text.lower():
        return "timeout"
    return text[:150]


def new_session(proxy=None):
    session = requests.Session()
    if proxy:
        session.proxies = {"http": proxy, "https": proxy}
        session.trust_env = False  # jangan sampai ditimpa env HTTPS_PROXY
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": LANG})
    return session


def warmup(session, video_url):
    """Ambil cookie tamu (ttwid, msToken). Kegagalan di sini tidak fatal."""
    for url in ("https://www.tiktok.com/", video_url):
        try:
            session.get(url, timeout=TIMEOUT, headers={"Accept": "text/html,*/*;q=0.8"})
        except (requests.exceptions.ProxyError, requests.exceptions.ConnectTimeout):
            raise
        except requests.RequestException:
            pass


def api_get_json(session, url, params, referer):
    for cookie in session.cookies:
        if cookie.name == "msToken" and cookie.value:
            params["msToken"] = cookie.value
    try:
        resp = session.get(
            url,
            params=params,
            timeout=TIMEOUT,
            headers={"Accept": "application/json, text/plain, */*", "Referer": referer},
        )
        if resp.status_code != 200:
            raise TikTokError(f"HTTP {resp.status_code}")
        if not resp.text.strip():
            raise TikTokError("respons kosong (kemungkinan filter anti-bot)")
        data = resp.json()
    except (requests.RequestException, ValueError) as e:
        raise TikTokError(str(e)) from e
    if data.get("status_code", 0) != 0:
        raise TikTokError(f"status_code={data.get('status_code')} {data.get('status_msg', '')}")
    return data


def image_candidates(comment):
    """Daftar URL per gambar komentar, resolusi terbesar lebih dulu."""

    def urls(obj):
        if isinstance(obj, str):
            return [obj] if obj.startswith(("http://", "https://")) else []
        if isinstance(obj, dict):
            return [u for x in obj.get("url_list") or [] for u in urls(x)]
        return []

    items = []
    for key in ("image_list", "images", "comment_images"):
        if isinstance(comment.get(key), list):
            items.extend(comment[key])
    if isinstance(comment.get("image"), dict):
        items.append(comment["image"])

    keys = ("origin_url", "large_url", "display_image", "medium_url", "crop_url", "thumb_url")
    results = []
    for item in items:
        found = []
        if isinstance(item, dict):
            for key in keys:
                found.extend(urls(item.get(key)))
        found = list(dict.fromkeys(found or urls(item)))
        if found:
            results.append(found)
    return results


def _variants(img):
    """Variasi gambar untuk screenshot QR yang sulit dibaca (dibuat satu per satu)."""
    rgb = img.convert("RGB")
    yield ImageOps.expand(rgb, border=20, fill=(255, 255, 255))
    gray = ImageOps.grayscale(rgb)
    w, h = gray.size
    if max(w, h) < 1600:
        gray = gray.resize((w * 2, h * 2), Image.Resampling.LANCZOS)
    contrast = ImageOps.autocontrast(gray)
    yield ImageOps.expand(contrast, border=24, fill=255)
    gw, gh = contrast.size
    yield contrast.crop((int(gw * 0.08), int(gh * 0.12), int(gw * 0.92), int(gh * 0.88)))
    for threshold in (140, 185):
        yield contrast.point(lambda p, t=threshold: 255 if p > t else 0)


def decode_qr(image_bytes):
    for variant in _variants(Image.open(io.BytesIO(image_bytes))):
        texts = [r.text for r in zxingcpp.read_barcodes(variant)]
        links = extract_wa_links("\n".join(texts))
        if links:
            return links
    return []


def scan_image(urls):
    """Kembalikan (link_wa, pesan_error)."""
    error = "gagal mengunduh gambar"
    for url in urls:
        try:
            with requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT, stream=True) as r:
                r.raise_for_status()
                content = r.raw.read(MAX_IMAGE_BYTES + 1, decode_content=True)
            if len(content) > MAX_IMAGE_BYTES:
                error = "gambar terlalu besar"
                continue
            return decode_qr(content), ""
        except Exception as e:  # gambar rusak / jaringan: coba URL berikutnya
            error = str(e)
    return [], error


def _process(comment, results, seen, warnings, use_qr):
    cid = str(comment.get("cid") or "")
    if not cid:
        return
    ts = comment.get("create_time")
    user = comment.get("user") or {}
    text = comment.get("text") or ""
    base = {
        "cid": cid,
        "waktu": datetime.fromtimestamp(ts, WIB).strftime("%Y-%m-%d %H:%M:%S") if ts else "",
        "username": user.get("unique_id") or user.get("nickname") or "unknown",
        "komentar_asli": " ".join(text.split()),
    }

    def add(link, source, image=""):
        if link not in seen:
            seen.add(link)
            results.append({**base, "sumber": source, "link_wa": link,
                            **({"qr_gambar": image} if image else {})})

    for link in extract_wa_links(text):
        add(link, "TEKS")
    if use_qr:
        for urls in image_candidates(comment):
            links, error = scan_image(urls)
            if error:
                warnings.append(f"QR cid={cid}: {error}")
            for link in links:
                add(link, "QR", urls[0])
    for reply in comment.get("reply_comment") or []:
        _process(reply, results, seen, warnings, use_qr)


def scan(url_or_id, cursor=0, offset=0, pages=2, replies=False, use_qr=True, budget=45):
    """Scan beberapa halaman komentar. Berhenti sebelum batas waktu dan beri posisi lanjutan."""
    start = time.monotonic()
    deadline = start + budget

    def fetch(session, video_id, video_url, page_cursor):
        return api_get_json(
            session,
            "https://www.tiktok.com/api/comment/list/",
            {"aid": "1988", "aweme_id": video_id, "count": 20, "cursor": page_cursor,
             "app_language": "id-ID", "region": "ID"},
            video_url,
        )

    # Coba beberapa proxy acak, terakhir koneksi langsung
    proxies = load_proxies()
    attempts = pick_proxies(proxies) + [None]
    errors = []
    for proxy in attempts:
        if proxy and errors and time.monotonic() - start > budget / 2:
            continue  # waktu menipis, langsung ke percobaan terakhir
        session = new_session(proxy)
        try:
            video_id, video_url = resolve_video(session, url_or_id)
            warmup(session, video_url)
            data = fetch(session, video_id, video_url, cursor)
            _good_proxy["url"] = proxy
            break
        except (TikTokError, requests.RequestException) as e:
            if proxy:
                _bad_proxies[proxy] = time.monotonic()
            errors.append(f"{proxy_label(proxy)}: {_short(e)}")
    else:
        raise TikTokError("semua percobaan gagal | " + " | ".join(errors))

    results, seen, warnings = [], set(), [f"Gagal lewat {e}" for e in errors]
    has_more, pages_done, processed = True, 0, 0

    while has_more and pages_done < pages:
        if pages_done:
            time.sleep(0.5)
            for retry in range(PROXY_TRIES):
                try:
                    data = fetch(session, video_id, video_url, cursor)
                    break
                except TikTokError as e:
                    failure = _short(e)
                    proxy = random.choice(proxies) if proxies and retry < PROXY_TRIES - 2 else None
                    session = new_session(proxy)
                    try:
                        warmup(session, video_url)
                    except requests.RequestException:
                        pass
            else:
                warnings.append(f"Berhenti di cursor={cursor}: {failure}")
                break

        comments = data.get("comments") or []
        for index in range(offset, len(comments)):
            # minimal satu komentar diproses per request supaya posisi selalu maju
            if processed and time.monotonic() > deadline:
                return {**_response(video_id, results, warnings, cursor, index, True, True), "proxy": proxy_label(proxy)}
            comment = comments[index]
            _process(comment, results, seen, warnings, use_qr)
            processed += 1

            if replies and int(comment.get("reply_comment_total") or 0) > 0:
                complete = _scan_replies(session, video_id, video_url, str(comment.get("cid")),
                                         results, seen, warnings, use_qr, deadline)
                if not complete and processed > 1:
                    return {**_response(video_id, results, warnings, cursor, index, True, True),
                            "proxy": proxy_label(proxy)}

        offset = 0
        pages_done += 1
        has_more = bool(data.get("has_more")) and bool(comments)
        cursor = data.get("cursor", cursor + len(comments))
        if time.monotonic() > deadline:
            break

    return {**_response(video_id, results, warnings, cursor, 0, has_more, False), "proxy": proxy_label(proxy)}


def _scan_replies(session, video_id, referer, cid, results, seen, warnings, use_qr, deadline):
    cursor = 0
    for _ in range(MAX_REPLY_PAGES):
        if time.monotonic() > deadline:
            warnings.append(f"Balasan cid={cid} belum lengkap (batas waktu)")
            return False
        try:
            data = api_get_json(
                session,
                "https://www.tiktok.com/api/comment/list/reply/",
                {"aid": "1988", "item_id": video_id, "comment_id": cid, "count": 20,
                 "cursor": cursor, "app_language": "id-ID", "region": "ID"},
                referer,
            )
        except TikTokError as e:
            warnings.append(f"Balasan cid={cid}: {_short(e)}")
            return True
        for reply in data.get("comments") or []:
            _process(reply, results, seen, warnings, use_qr)
        if not data.get("has_more"):
            return True
        cursor = data.get("cursor", cursor + 20)
    return True


def _response(video_id, results, warnings, cursor, offset, has_more, timed_out):
    return {
        "video_id": video_id,
        "total": len(results),
        "links": [r["link_wa"] for r in results],
        "results": results,
        "has_more": has_more,
        "next": {"cursor": cursor, "offset": offset} if has_more else None,
        "timed_out": timed_out,
        "warnings": warnings,
    }
