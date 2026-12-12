"""Server HTTPS: primește cadre de la telefoane și le arată pe dashboard.

Rulare: python3 server.py   (contractul API e în PLAN.md)
"""
import json
import os
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).parent
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8443"))
MAX_FRAME = 2_000_000
STALE_MS = 3000

# Modulele AI sunt opționale: serverul merge și fără ele.
try:
    from ai.score import score
except ImportError:
    def score(cam, jpeg):
        return 0.0
try:
    from ai.director import choose
except ImportError:
    def choose(scores, current):
        return current if current in scores else min(scores, default=None)

lock = threading.Lock()
cameras = {}  # id -> {"jpeg", "score", "time"}
commands = {}  # id -> comandă în așteptare
live = None


def state():
    global live
    now = time.monotonic()
    with lock:
        active = [
            {"id": cam, "score": c["score"], "age": int((now - c["time"]) * 1000)}
            for cam, c in sorted(cameras.items())
            if (now - c["time"]) * 1000 < STALE_MS
        ]
        live = choose({c["id"]: c["score"] for c in active}, live)
        return {"live": live, "cameras": active}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive: fără un handshake TLS la fiecare cadru
    timeout = 30

    def reply(self, body, ctype="application/json", status=200):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        pages = {"/": "index.html", "/camera": "camera.html"}
        if path in pages:
            return self.reply((ROOT / "web" / pages[path]).read_bytes(), "text/html; charset=utf-8")
        if path == "/cameras":
            return self.reply(state())
        if path.startswith("/frame/") and path.endswith(".jpg"):
            cam = path[len("/frame/"):-len(".jpg")]
            frame = cameras.get(int(cam)) if cam.isdigit() else None
            if frame:
                return self.reply(frame["jpeg"], "image/jpeg")
        self.reply({"error": "not found"}, status=404)

    def do_POST(self):
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 <= length <= MAX_FRAME:
            self.close_connection = True
            return self.reply({"error": "frame too big"}, status=413)
        body = self.rfile.read(length)
        cam = query.get("cam", "")
        if not cam.isdigit():
            return self.reply({"error": "cam must be a number"}, status=400)
        cam = int(cam)
        if url.path == "/frame" and body:
            value = score(cam, body)
            with lock:
                cameras[cam] = {"jpeg": body, "score": value, "time": time.monotonic()}
                command = commands.pop(cam, None)
            return self.reply({"command": command})
        if url.path == "/command" and query.get("action") == "flip":
            with lock:
                commands[cam] = "flip"
            return self.reply({"ok": True})
        self.reply({"error": "not found"}, status=404)

    def log_message(self, *args):
        pass  # ~25 de cereri pe secundă ar umple terminalul


def lan_ip():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))  # nu trimite nimic, doar alege interfața
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def certificate():
    cert, key = ROOT / "certs" / "cert.pem", ROOT / "certs" / "key.pem"
    if not (cert.exists() and key.exists()):
        cert.parent.mkdir(exist_ok=True)
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "7",
             "-subj", "/CN=hackstage", "-keyout", str(key), "-out", str(cert)],
            check=True, capture_output=True,
        )
    return cert, key


def main():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*certificate())
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    # handshake-ul se face în firul cererii, ca un telefon lent să nu blocheze restul
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    ip = lan_ip()
    print(f"Dashboard:  https://localhost:{PORT}/")
    for cam in (1, 2, 3):
        print(f"Telefon {cam}:  https://{ip}:{PORT}/camera?cam={cam}")
    server.serve_forever()


if __name__ == "__main__":
    main()
