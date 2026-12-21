import hmac
import os

from flask import Flask, jsonify, request

from scraper import TikTokError, scan

# Env API_KEY (jika ada) menang atas nilai ini. Repo harus PRIVATE.
API_KEY = os.environ.get("API_KEY") or "20aItrZgE76Uxq5ssDw2qZB5VtJWjZNWlYhJZyP84Yg"

app = Flask(__name__)
app.json.sort_keys = False
app.json.compact = False  # JSON berindentasi
app.json.ensure_ascii = False  # emoji tampil apa adanya


def error(message, status):
    return jsonify({"ok": False, "error": message}), status


def int_arg(name, default, low, high):
    value = int(request.args.get(name, default))
    return max(low, min(value, high))


@app.get("/")
def index():
    return jsonify({
        "name": "tiktok-wa-api",
        "endpoints": {
            "GET /api/health": "cek status",
            "GET /api/scan": "header X-API-Key; query: url, cursor, offset, pages (1-10), all (0/1), format (txt), replies (0/1), qr (0/1)",
        },
    })


@app.get("/api/health")
def health():
    return jsonify({"ok": True, "api_key_configured": bool(API_KEY)})


@app.get("/api/scan")
def scan_endpoint():
    if not hmac.compare_digest(request.headers.get("X-API-Key", "").encode(), API_KEY.encode()):
        return error("API key salah atau tidak ada", 401)

    url = request.args.get("url", "").strip()
    if not url:
        return error("Parameter 'url' wajib diisi (URL atau video ID TikTok)", 400)

    scan_all = request.args.get("all") == "1"
    try:
        data = scan(
            url,
            cursor=int_arg("cursor", 0, 0, 10**9),
            offset=int_arg("offset", 0, 0, 100),
            pages=1000 if scan_all else int_arg("pages", 2, 1, 10),
            budget=260 if scan_all else 45,
            replies=request.args.get("replies", "1" if scan_all else "0") == "1",
            use_qr=request.args.get("qr", "1") != "0",
        )
    except ValueError as e:
        return error(str(e), 400)
    except TikTokError as e:
        return error(f"TikTok: {e}", 502)
    if request.args.get("format") == "txt":
        lines = [f"{r['link_wa']}  ({r['sumber']})" + (f"\n  QR: {r['qr_gambar']}" if r.get("qr_gambar") else "")
                 for r in data["results"]]
        lines = lines or ["Tidak ada link grup WA."]
        if data["next"]:
            lines.append(f"BELUM SELESAI, lanjutkan dengan cursor={data['next']['cursor']} offset={data['next']['offset']}")
        else:
            lines.append("Semua komentar sudah dipindai.")
        return app.response_class("\n".join(lines) + "\n", mimetype="text/plain")
    return jsonify({"ok": True, **data})


if __name__ == "__main__":
    app.run(port=8000)
