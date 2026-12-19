"""Lecteur de factures: a local page where you drop a PDF and get the JSON.

Reading happens on this computer. Only this computer can open the page, unless
phone access is switched on: then phones on the chosen network can, with a code."""
import io
import ipaddress
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import socket
import webbrowser
import zipfile
from decimal import Decimal
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import settings
from invoice_reader import images, model, review
from invoice_reader.export import to_french
from invoice_reader.reader import read_page

PORT = 8765
NAME = "lecteur-de-factures"
BUNDLE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
OUT = Path.home() / "Documents" / "Factures JSON"
MAX_UPLOAD = 200 * 1024 * 1024
TOKEN = secrets.token_urlsafe(24)
JOBS, WORK = {}, queue.Queue()
PULL = {"active": False, "done": 0, "total": 0, "error": None}


PHONE = {"server": None, "ip": None, "port": 8766, "pin": None, "fails": [], "kind": "wifi",
         "wanted": False, "error": None, "host": None, "tunnel": None, "consent": None, "password": None}
PUBLIC_PORT = 8767
SESSIONS = {}  # phones that typed the right code: session -> expiry
CONFIG = Path(os.environ.get("APPDATA") or Path.home() / ".config") / "Lecteur de factures" / "reglages.json"
LOCK, CONFIRM = threading.Lock(), threading.Lock()


def log(text):
    try:
        OUT.mkdir(parents=True, exist_ok=True)
        with open(OUT / "journal.txt", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass


def dumps(data):
    return json.dumps(data, ensure_ascii=False, indent=2,
                      default=lambda o: float(o) if isinstance(o, Decimal) else str(o))


def find_ip(kind):
    """This computer's address on the office network ("wifi") or on the private
    Tailscale network ("partout"). No packet is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("100.100.100.100" if kind == "partout" else "192.0.2.1", 9))
            ip = ipaddress.ip_address(s.getsockname()[0])
        except OSError:
            return None
    private = ip in ipaddress.ip_network("100.64.0.0/10")
    if ip.is_loopback or ip.is_unspecified or private != (kind == "partout"):
        return None
    return str(ip)


def secret_key():
    """The public link has a long password; private networks a short code."""
    return "password" if PHONE["kind"] == "public" else "pin"


def new_password():
    letters = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(secrets.choice(letters) for _ in range(4)) for _ in range(4))


def phone_state():
    public = PHONE["kind"] == "public"
    on = PHONE["server"] is not None and (not public or PHONE["host"] is not None)
    link = None
    if on:
        link = f"https://{PHONE['host']}/" if public else f"http://{PHONE['ip']}:{PHONE['port']}/"
    return {"on": on, "kind": PHONE["kind"], "wanted": PHONE["wanted"], "link": link,
            "pin": PHONE[secret_key()] if on else None, "error": PHONE["error"], "consent": PHONE["consent"]}


def tailscale_exe():
    for p in (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe",
              shutil.which("tailscale")):
        if p and Path(p).exists():
            return str(p)
    return None


def tunnel_start():
    """Ask Tailscale for a public https address that leads to PUBLIC_PORT. It runs
    as our child process: when the app closes, the public address closes too."""
    exe = tailscale_exe()
    if not exe:
        PHONE["error"] = "Tailscale n'est pas installé sur cet ordinateur."
        return
    hide = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
    try:
        r = subprocess.run([exe, "status", "--json"], capture_output=True, timeout=20, **hide)
        name = (json.loads(r.stdout).get("Self") or {}).get("DNSName", "").rstrip(".").lower()
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        log(f"tailscale: {e}")
        name = ""
    if not name:
        PHONE["error"] = "Tailscale n'est pas connecté sur cet ordinateur."
        return
    p = subprocess.Popen([exe, "funnel", f"http://127.0.0.1:{PUBLIC_PORT}"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                         errors="replace", **hide)
    PHONE["tunnel"] = p

    def follow():
        last = ""
        for line in p.stdout:
            last = line.strip() or last
            if PHONE["tunnel"] is not p:
                continue
            if m := re.search(r"https://login\.tailscale\.com/\S+", line):
                PHONE["consent"] = m[0]
            elif f"https://{name}" in line.lower():
                PHONE.update(host=name, consent=None, error=None)
                log("public address open")
        if PHONE["tunnel"] is p:
            log(f"tunnel ended: {last}")
            PHONE.update(tunnel=None, host=None)
            if not PHONE["consent"]:
                PHONE["error"] = "Tailscale a fermé le lien public. Nouvel essai en cours. " + last[:160]
    threading.Thread(target=follow, daemon=True).start()


def tunnel_stop():
    p, PHONE["tunnel"] = PHONE["tunnel"], None
    PHONE.update(host=None, consent=None)
    if p and p.poll() is None:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()


def phone_save(on):
    try:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(json.dumps({"phone": on, "pin": PHONE["pin"], "password": PHONE["password"],
                                      "kind": PHONE["kind"]}), encoding="utf-8")
    except OSError as e:
        log(f"config: {e}")


def phone_start():
    """Open the page to one network only, on its own port and behind a code."""
    with LOCK:
        PHONE["wanted"] = True
        if PHONE["server"]:
            return
        if PHONE["kind"] == "public":
            PHONE["password"] = PHONE["password"] or new_password()
            try:
                server = Server(("127.0.0.1", PUBLIC_PORT), PhoneHandler)
            except OSError as e:
                log(f"public: {e}")
                PHONE["error"] = "Le lien public n'a pas pu démarrer : une autre copie de l'application est peut-être ouverte."
                return
            PHONE.update(server=server, ip="127.0.0.1", error=None)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            tunnel_start()
            return
        ip = find_ip(PHONE["kind"])
        if not ip:
            PHONE["error"] = ("Tailscale n'est pas connecté sur cet ordinateur. Ouvrez-le et connectez-vous : "
                              "l'accès démarrera tout seul." if PHONE["kind"] == "partout"
                              else "Cet ordinateur n'est connecté à aucun réseau.")
            return
        PHONE["pin"] = PHONE["pin"] or f"{secrets.randbelow(10 ** 6):06d}"
        try:
            server = Server((ip, PHONE["port"]), PhoneHandler)
        except OSError as e:
            log(f"phone: {e}")
            PHONE["error"] = "L'accès téléphone n'a pas pu démarrer."
            return
        PHONE.update(server=server, ip=ip, error=None)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        log(f"phone access on {ip}")


def phone_stop(new_code=False):
    with LOCK:
        PHONE.update(wanted=False, error=None)
        server, PHONE["server"] = PHONE["server"], None
        SESSIONS.clear()
        if new_code:
            PHONE[secret_key()] = None
        tunnel_stop()
    if server:
        server.shutdown()
        server.server_close()


def phone_watch():
    """Follow the chosen network when it comes, goes or changes address. Never
    move to the other network by itself."""
    while True:
        time.sleep(10)
        if not PHONE["wanted"]:
            continue
        if PHONE["kind"] == "public":
            if PHONE["server"] and not PHONE["tunnel"]:
                tunnel_start()
            continue
        ip = find_ip(PHONE["kind"])
        if PHONE["server"] and ip and ip != PHONE["ip"]:
            phone_stop()
            phone_start()
        elif not PHONE["server"] and ip:
            phone_start()


def stay_awake(on):
    """Keep Windows from going to sleep while an invoice is being read."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x00000001 if on else 0))


def status():
    try:
        ready, running = model.installed(settings.MODEL), True
    except model.ModelError:
        ready = running = False
    return {"app": NAME, "ollama": running, "model": ready, "model_name": settings.MODEL,
            "pull": PULL, "folder": str(OUT)}


def start_ollama():
    exe = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama app.exe"
    if sys.platform == "win32" and exe.exists() and not status()["ollama"]:
        subprocess.Popen([str(exe)], close_fds=True)


def pull():
    def progress(done, total, _):
        PULL.update(done=done, total=total)
    try:
        model.pull(settings.MODEL, progress)
    except model.ModelError as e:
        PULL["error"] = str(e)
        log(f"pull: {e}")
    finally:
        PULL["active"] = False


def safe_name(name):
    stem = re.sub(r"[^\w .()-]", "_", Path(name).stem).strip(" .")[:80]
    return stem or "facture"


KEPT = "a confirmer"  # subfolder: readings kept so that closing the app loses nothing


def write(path, data):
    """Never leave half a file behind."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def finish(job, n, inv, save=True):
    """Write the JSON of page n."""
    p, data = job["pages"][n - 1], to_french(inv)
    text, name = dumps(data), f"{job['stem']}_p{n}.json"
    if save:
        write(job["folder"] / name, text.encode("utf-8"))
    p.update(state="done", inv=inv, rev=p.get("rev", 0) + 1, json=text, file=name, review=data["a_verifier"],
             reasons=data["raisons_verification"], uncertain=data["champs_incertains"], supplier=inv["supplier"])


def keep(job, n):
    p, folder = job["pages"][n - 1], job["folder"] / KEPT
    folder.mkdir(exist_ok=True)
    write(folder / f"p{n}.json", review.dumps(
        {"name": job["name"], "stem": job["stem"], "pages": len(job["pages"]), "state": p["state"],
         "seconds": p["seconds"], "inv": p["inv"]}).encode("utf-8"))


def restore():
    """Bring back the files that still wait for a confirmation."""
    for folder in sorted(OUT.glob(f"*/{KEPT}")):
        try:
            saved = {int(f.stem[1:]): review.loads(f.read_text(encoding="utf-8")) for f in folder.glob("p*.json")}
            if not any(d["state"] == "review" for d in saved.values()):
                continue
            one = next(iter(saved.values()))
            jid = secrets.token_hex(6)
            job = {"id": jid, "name": one["name"], "stem": one["stem"], "state": "done", "cancel": False,
                   "folder": folder.parent, "path": None, "pages": [{"state": "cancelled"} for _ in range(one["pages"])]}
            for n, d in saved.items():
                p = job["pages"][n - 1]
                p.update(state=d["state"], inv=d["inv"], seconds=d["seconds"], supplier=d["inv"]["supplier"], rev=1)
                if (image := folder / f"p{n}.jpg").exists():
                    p["image"] = image.read_bytes()
                if d["state"] == "done":
                    finish(job, n, d["inv"], save=False)
            JOBS[jid] = job
        except Exception:
            log(f"{folder}: {traceback.format_exc()}")


def confirm(job, n, body):
    """The person's answers for page n -> (reply, http code)"""
    p = job["pages"][n - 1]
    with CONFIRM:
        if p["state"] not in ("review", "done") or "inv" not in p:
            return {"error": "Cette facture n'est pas prête."}, 409
        if body.get("rev") != p["rev"]:
            return {"error": "Cette facture vient d'être modifiée sur un autre appareil."}, 409
        rows = body.get("lines")
        if not isinstance(rows, list) or not isinstance(body.get("answers"), dict) or not all(
                isinstance(x, dict) for x in [*rows, *body["answers"].values()]):
            return {"error": "Demande incomprise."}, 400
        inv, errors, warnings = review.apply(p["inv"], body["answers"], rows)
        if body.get("check"):  # one value, just typed: is it usable?
            return {"saved": False, "errors": errors, "warnings": []}, 200
        if errors or (warnings and body.get("force") is not True):
            return {"saved": False, "errors": errors, "warnings": warnings}, 200
        finish(job, n, inv)
        keep(job, n)
        return {"saved": True}, 200


def work():
    while True:
        job = JOBS[WORK.get()]
        if job["cancel"]:
            job["state"] = "cancelled"
            continue
        job["state"] = "running"
        stay_awake(True)
        try:
            pages = list(images.load_pages(job["path"]))
            job["pages"] = [{"state": "waiting"} for _ in pages]
            for n, page in enumerate(pages, 1):
                p = job["pages"][n - 1]
                if job["cancel"]:
                    p["state"] = "cancelled"
                    continue
                p.update(state="running", started=time.time())
                preview = images.fit(page, 2200)
                try:
                    inv, raw = read_page(page, job["name"], n, settings.MODEL, settings.CURRENCY)
                    if raw["turned"]:
                        preview = preview.rotate(raw["turned"], expand=True)
                    p["seconds"] = round(time.time() - p["started"])
                    buf = io.BytesIO()
                    preview.save(buf, "JPEG", quality=80)
                    p.update(image=buf.getvalue(), inv=inv, rev=1, supplier=inv["supplier"])
                    (job["folder"] / KEPT).mkdir(exist_ok=True)
                    write(job["folder"] / KEPT / f"p{n}.jpg", p["image"])
                    if review.needed(inv):
                        p["state"] = "review"  # no JSON until a person has confirmed
                    else:
                        finish(job, n, inv)
                    keep(job, n)
                except Exception as e:
                    log(f"{job['name']} p{n}: {traceback.format_exc()}")
                    p.update(state="failed", error="Le modèle n'a pas répondu correctement. Vérifiez "
                             "qu'Ollama est ouvert, puis déposez de nouveau le fichier." if isinstance(e, model.ModelError)
                             else "Cette page n'a pas pu être lue.")
                if "image" not in p:
                    p["seconds"] = round(time.time() - p["started"])
                    buf = io.BytesIO()
                    preview.save(buf, "JPEG", quality=80)
                    p["image"] = buf.getvalue()
            job["state"] = "cancelled" if job["cancel"] else "done"
        except Exception:
            log(f"{job['name']}: {traceback.format_exc()}")
            job.update(state="failed", error="Ce fichier n'a pas pu être ouvert. Est-ce bien un PDF ou une image ?")
        finally:
            stay_awake(False)


def public(job):
    return {k: job.get(k) for k in ("id", "name", "state", "error")} | {
        "folder": str(job["folder"]),
        "pages": [{k: v for k, v in p.items() if k not in ("image", "inv")}
                  | {"has_image": "image" in p, "asks": len(review.doubts(p["inv"])) + sum(
                      i["trust"] == "basse" for i in p["inv"]["items"]) if p["state"] == "review" else 0}
                  for p in job["pages"]], "now": time.time()}


class Handler(BaseHTTPRequestHandler):
    phone = False
    timeout = 120
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def reply(self, body, kind="application/json; charset=utf-8", code=200, download=None, cookie=None):
        if not isinstance(body, bytes):
            body = (body if isinstance(body, str) else dumps(body)).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        if download:
            self.send_header("Content-Disposition",
                             "attachment; filename*=UTF-8''" + urllib.parse.quote(download))
        self.end_headers()
        self.wfile.write(body)

    def allowed(self, query, public_path):
        # Other web sites must not be able to read invoices through this page.
        port = self.server.server_address[1]
        if not self.phone and self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return False
        token = self.headers.get("X-Token") or query.get("t", [""])[0]
        return public_path or secrets.compare_digest(token, TOKEN)

    def route(self, method):
        url = urllib.parse.urlparse(self.path)
        query, path = urllib.parse.parse_qs(url.query), url.path
        size = int(self.headers.get("Content-Length") or 0)
        if not self.allowed(query, (method, path) in (("GET", "/"), ("GET", "/api/ping"))):
            self.close_connection = True
            return self.reply({"error": "refusé"}, code=403)
        if method == "GET" and path == "/":
            html = (BUNDLE / "app.html").read_text(encoding="utf-8").replace("__TOKEN__", TOKEN).replace(
                "__PHONE__", "true" if self.phone else "false")
            return self.reply(html, "text/html; charset=utf-8")
        if method == "GET" and path == "/api/ping":
            return self.reply({"app": NAME})
        if method == "GET" and path == "/api/status":
            return self.reply(status() | ({} if self.phone else {"phone": phone_state()}))
        if self.phone and (path in ("/api/pull", "/api/quit") or path.startswith("/api/phone") or path.endswith("/folder")):
            self.close_connection = True
            return self.reply({"error": "À faire sur l'ordinateur."}, code=403)
        if method == "POST" and path in ("/api/phone/on", "/api/phone/off", "/api/phone/code"):
            if path != "/api/phone/on":
                phone_stop(new_code=path.endswith("code"))
            kind = query.get("kind", [PHONE["kind"]])[0]
            if path == "/api/phone/on" and kind in ("wifi", "partout", "public"):
                phone_stop()
                PHONE["kind"] = kind
            if path != "/api/phone/off":
                phone_start()
            phone_save(path != "/api/phone/off")
            return self.reply(phone_state())
        if method == "GET" and path == "/api/phone/qr" and PHONE["server"]:
            import segno
            buf = io.BytesIO()
            segno.make(phone_state()["link"], error="m").save(buf, kind="svg", scale=6, border=2)
            return self.reply(buf.getvalue(), "image/svg+xml")
        if method == "GET" and path == "/api/jobs":
            return self.reply([public(j) for j in JOBS.values()])
        if method == "POST" and path == "/api/upload":
            name = Path(query.get("name", ["facture.pdf"])[0]).name
            if size <= 0 or size > MAX_UPLOAD or Path(name).suffix.lower() not in images.EXTENSIONS:
                self.close_connection = True
                return self.reply({"error": "Choisissez un PDF ou une image de moins de 200 Mo."}, code=400)
            data = self.rfile.read(size)
            stem, jid = safe_name(name), secrets.token_hex(6)
            folder = OUT / f"{time.strftime('%Y-%m-%d %Hh%M%S')} {stem}"
            folder.mkdir(parents=True, exist_ok=True)
            path_in = folder / (stem + Path(name).suffix.lower())
            path_in.write_bytes(data)
            JOBS[jid] = {"id": jid, "name": name, "stem": stem, "state": "waiting", "pages": [],
                         "folder": folder, "path": path_in, "cancel": False}
            WORK.put(jid)
            return self.reply({"id": jid})
        if size > 1 << 20:
            self.close_connection = True
            return self.reply({"error": "trop grand"}, code=413)
        sent = self.rfile.read(size) if size > 0 else b""
        if method == "POST" and path == "/api/pull":
            if not PULL["active"]:
                PULL.update(active=True, done=0, total=0, error=None)
                threading.Thread(target=pull, daemon=True).start()
            return self.reply({"ok": True})
        if method == "POST" and path == "/api/quit":
            self.reply({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return None
        m = re.fullmatch(r"/api/job/(\w+)/(cancel|folder|zip|image|json|form|confirm)(?:/(\d+))?", path)
        job = JOBS.get(m[1]) if m else None
        if not job:
            return self.reply({"error": "introuvable"}, code=404)
        what, n = m[2], int(m[3] or 0)
        if method == "POST" and what == "cancel":
            job["cancel"] = True
            return self.reply({"ok": True})
        if method == "POST" and what == "folder":
            if sys.platform == "win32":
                os.startfile(job["folder"])  # noqa: S606
            return self.reply({"ok": True})
        if method == "GET" and what == "zip":
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for p in job["pages"]:
                    if p.get("json"):
                        z.writestr(p["file"], p["json"])
            return self.reply(buf.getvalue(), "application/zip", download=job["stem"] + "_json.zip")
        if method == "GET" and 0 < n <= len(job["pages"]):
            p = job["pages"][n - 1]
            if what == "form" and "inv" in p:
                return self.reply(review.form(p["inv"]) | {"rev": p["rev"]})
            if what == "image" and "image" in p:
                return self.reply(p["image"], "image/jpeg")
            if what == "json" and "json" in p:
                return self.reply(p["json"], download=p["file"])
        if method == "POST" and what == "confirm" and 0 < n <= len(job["pages"]):
            try:
                body = json.loads(sent)
            except ValueError:
                body = None
            if not isinstance(body, dict):
                return self.reply({"error": "Demande incomprise."}, code=400)
            answer, code = confirm(job, n, body)
            return self.reply(answer, code=code)
        return self.reply({"error": "introuvable"}, code=404)

    def safely(self, method):
        try:
            self.route(method)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception:
            log(traceback.format_exc())
            self.close_connection = True
            try:
                self.reply({"error": "erreur interne"}, code=500)
            except OSError:
                pass

    def do_GET(self):
        self.safely("GET")

    def do_POST(self):
        self.safely("POST")


LOGIN = """<!DOCTYPE html><html lang="fr"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>Lecteur de factures</title><style>body{font:18px/1.5 system-ui,sans-serif;margin:0;background:#f3f5f6;color:#17212b}
form{max-width:360px;margin:12vh auto 0;padding:0 24px}h1{font-size:24px;margin:0 0 4px}p{color:#5b6773;margin:0 0 20px}
input,button{font:inherit;width:100%;box-sizing:border-box;padding:14px;border-radius:8px;border:1px solid #9fb0bd}
input{font-size:28px;letter-spacing:8px;text-align:center;margin-bottom:12px}button{background:#0b5c8a;color:#fff;font-weight:600;border:0}
.e{color:#a3182b;font-weight:600}</style><form method="post" action="/login"><h1>Lecteur de factures</h1>
<p><label for="pin">__ASK__</label></p>
<input id="pin" name="pin" __INPUT__ required autofocus><button>Ouvrir</button><p class="e" role="alert">__E__</p></form></html>"""


class PhoneHandler(Handler):
    """The same page for phones on the office network, behind the code."""
    phone = True

    def session(self):
        try:
            c = SimpleCookie(self.headers.get("Cookie", "")).get("lecteur")
        except CookieError:
            return False
        return bool(c) and SESSIONS.get(c.value, 0) > time.time()

    def login_page(self, error="", code=200, **kw):
        self.close_connection = True
        public = PHONE["kind"] == "public"
        html = LOGIN.replace("__E__", error).replace(
            "__ASK__", "Tapez le mot de passe." if public else "Tapez le code affiché sur l'ordinateur.").replace(
            "__INPUT__", 'type="password" autocomplete="current-password" maxlength="40" style="font-size:20px;letter-spacing:2px"'
            if public else 'inputmode="numeric" autocomplete="off" maxlength="6"')
        self.reply(html, "text/html; charset=utf-8", code, **kw)

    def safely(self, method):
        public = PHONE["kind"] == "public"
        want = PHONE["host"] if public else f"{PHONE['ip']}:{PHONE['port']}"
        if not want or (self.headers.get("Host") or "").lower().removesuffix(":443" if public else "") != want:
            self.close_connection = True
            return self.reply({"error": "refusé"}, code=403)
        if self.session():
            return super().safely(method)
        path = urllib.parse.urlparse(self.path).path
        if (method, path) == ("POST", "/login"):
            return self.login()
        if path == "/":
            return self.login_page()
        self.close_connection = True
        return self.reply({"error": "code demandé"}, code=401)

    def login(self):
        size = int(self.headers.get("Content-Length") or 0)
        given = urllib.parse.parse_qs(self.rfile.read(min(size, 200)).decode("ascii", "replace")).get("pin", [""])[0]
        public = PHONE["kind"] == "public"
        # Tailscale writes the visitor's address here; only it can reach this port.
        who = (self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip() if public else ""
        with LOCK:
            now = time.time()
            PHONE["fails"] = [f for f in PHONE["fails"] if f[0] > now - 900]
            if sum(f[1] == who for f in PHONE["fails"]) >= 5 or len(PHONE["fails"]) >= 200:
                return self.login_page("Trop d'essais. Réessayez dans 15 minutes.", 429)
            real = PHONE[secret_key()] or secrets.token_hex(16)
            if not secrets.compare_digest(given.strip().lower().encode(), real.encode()):
                PHONE["fails"].append((now, who))
                return self.login_page("Mot de passe incorrect." if public else "Code incorrect.", 403)
            sid = secrets.token_urlsafe(32)
            SESSIONS[sid] = now + 12 * 3600
        self.send_response(303)
        self.send_header("Location", "/")
        self.send_header("Set-Cookie", f"lecteur={sid}; HttpOnly; SameSite=Lax; Path=/; Max-Age=43200"
                         + ("; Secure" if public else ""))
        self.send_header("Content-Length", "0")
        self.end_headers()


def already_running():
    """The port of a copy that is already open, if any."""
    try:
        port = int((CONFIG.parent / "port.txt").read_text())
        with model.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
            return port if json.load(r).get("app") == NAME else None
    except (OSError, ValueError):
        return None


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"  # on Windows this would allow two copies


def main(open_page=True):
    if other := already_running():
        webbrowser.open(f"http://127.0.0.1:{other}/")
        return
    server = None
    for port in (PORT, 0):
        try:
            server = Server(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    restore()
    threading.Thread(target=work, daemon=True).start()
    threading.Thread(target=start_ollama, daemon=True).start()
    log("démarrage")
    try:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        (CONFIG.parent / "port.txt").write_text(str(server.server_address[1]))
    except OSError as e:
        log(f"port: {e}")
    try:
        saved = json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    if re.fullmatch(r"\d{6}", str(saved.get("pin"))):
        PHONE["pin"] = saved["pin"]
    if re.fullmatch(r"[a-z2-9]{4}(-[a-z2-9]{4}){3}", str(saved.get("password"))):
        PHONE["password"] = saved["password"]
    if saved.get("kind") in ("wifi", "partout", "public"):
        PHONE["kind"] = saved["kind"]
    if saved.get("phone"):
        phone_start()
    threading.Thread(target=phone_watch, daemon=True).start()
    if open_page:
        webbrowser.open(f"http://127.0.0.1:{server.server_address[1]}/")
    try:
        server.serve_forever()
    finally:
        tunnel_stop()


if __name__ == "__main__":
    try:
        main("--no-browser" not in sys.argv)
    except Exception:
        log(traceback.format_exc())
        raise
