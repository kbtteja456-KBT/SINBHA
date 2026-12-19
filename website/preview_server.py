"""Local preview server for the SINBHA 3D website (serves website/ + live /api/latest.json proxy)."""
import json
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SITE_DIR = Path(__file__).resolve().parent
REPO = "kbtteja456-KBT/sinbha-releases"

def build_manifest(host: str) -> dict:
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/releases?per_page=100",
        headers={"User-Agent": "sinbha-local-preview"},
    )
    with urllib.request.urlopen(req, timeout=12) as r:
        releases = json.loads(r.read().decode("utf-8"))
    releases = [x for x in releases if not x.get("draft")]
    releases.sort(key=lambda x: x.get("published_at", ""), reverse=True)
    win = next((x for x in releases if x["tag_name"].startswith("windows-v")), None)
    and_r = next((x for x in releases if x["tag_name"].startswith("android-v")), None)

    def pick(rel, name):
        return next((a for a in (rel or {}).get("assets", []) if a["name"] == name), None)

    win_exe = pick(win, "SINBHA-Setup.exe")
    and_apk = pick(and_r, "SINBHA.apk")
    return {
        "updated_at": win["published_at"] if win else "",
        "source": "sinbha-website-proxy",
        "windows": {
            "tag": win["tag_name"],
            "version": win["tag_name"].replace("windows-v", ""),
            "published_at": win["published_at"],
            "size_bytes": win_exe["size"] if win_exe else 0,
            "download_url": f"http://{host}/download/windows",
            "sha256": (win_exe.get("digest") or "").replace("sha256:", "") if win_exe else "",
            "notes": win.get("body", ""),
        } if win else None,
        "android": {
            "tag": and_r["tag_name"],
            "version": and_r["tag_name"].replace("android-v", ""),
            "published_at": and_r["published_at"],
            "size_bytes": and_apk["size"] if and_apk else 0,
            "download_url": f"http://{host}/download/android",
            "sha256": (and_apk.get("digest") or "").replace("sha256:", "") if and_apk else "",
            "notes": and_r.get("body", ""),
        } if and_r else None,
        "history": [
            {
                "tag": x["tag_name"],
                "platform": "windows" if x["tag_name"].startswith("windows-") else "android",
                "version": x["tag_name"].replace("windows-v", "").replace("android-v", ""),
                "published_at": x["published_at"],
                "name": x.get("name", x["tag_name"]),
            }
            for x in releases
            if x["tag_name"].startswith("windows-v") or x["tag_name"].startswith("android-v")
        ][:10],
    }

class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(SITE_DIR), **kwargs)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/api/latest", "/api/latest.json"):
            try:
                data = json.dumps(build_manifest(self.headers.get("Host", "127.0.0.1:4173"))).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
            except Exception as e:
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))
            return
        if path in ("/download/windows", "/download/android"):
            plat = "windows" if path.endswith("windows") else "android"
            try:
                req = urllib.request.Request(
                    f"https://api.github.com/repos/{REPO}/releases?per_page=100",
                    headers={"User-Agent": "sinbha-local-preview"},
                )
                with urllib.request.urlopen(req, timeout=12) as r:
                    releases = json.loads(r.read().decode("utf-8"))
                prefix = "windows-v" if plat == "windows" else "android-v"
                rel = sorted([x for x in releases if not x.get("draft") and x["tag_name"].startswith(prefix)], key=lambda x: x["published_at"], reverse=True)[0]
                asset_name = "SINBHA-Setup.exe" if plat == "windows" else "SINBHA.apk"
                url = next(a["browser_download_url"] for a in rel["assets"] if a["name"] == asset_name)
                self.send_response(302)
                self.send_header("Location", url)
                self.end_headers()
            except Exception as e:
                self.send_response(502)
                self.end_headers()
                self.wfile.write(str(e).encode("utf-8"))
            return
        super().do_GET()

if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", 4173), Handler)
    print("SINBHA 3D Preview running at http://127.0.0.1:4173")
    srv.serve_forever()
