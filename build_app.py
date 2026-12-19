"""Build "Lecteur de factures.exe" (run on Windows) and check that it starts.

Then, with the real model, read the small print of the test invoices."""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import settings
from invoice_reader import images
from invoice_reader.model import ModelError, urlopen
from invoice_reader.reader import make_upright, read_closeup

HERE = Path(__file__).parent
EXE = HERE / "dist" / "Lecteur de factures.exe"
LOG = open(HERE / "build.log", "w", encoding="utf-8")


def say(text):
    print(text, flush=True)
    print(text, file=LOG, flush=True)


def run(*cmd):
    r = subprocess.run([sys.executable, "-m", *cmd], cwd=HERE, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    LOG.write(r.stdout + r.stderr)
    if r.returncode:
        say(f"FAILED: {' '.join(cmd)}\n{r.stderr[-1500:]}")
        sys.exit(1)


def build():
    run("pip", "install", "--no-index", "--find-links", "wheels_build", "pyinstaller", "segno")
    run("PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed", "--name", EXE.stem,
        "--icon", "app.ico", "--add-data", f"app.html{os.pathsep}.",
        "--collect-all", "pypdfium2_raw", "--collect-all", "pypdfium2", "lanceur.py")
    say(f"built {EXE.name}: {EXE.stat().st_size / 1e6:.1f} MB")


def check():
    from app import CONFIG, OUT
    from lanceur import CRASH
    port_file = CONFIG.parent / "port.txt"
    for f in (port_file, CRASH):
        f.unlink(missing_ok=True)
    start = time.time()
    p = subprocess.Popen([str(EXE), "--no-browser"])
    while time.time() - start < 150:
        try:
            base = f"http://127.0.0.1:{int(port_file.read_text())}"
            say("ping " + urlopen(base + "/api/ping", timeout=3).read().decode() + f" on {base} after {time.time() - start:.0f}s")
            break
        except (OSError, ValueError):
            if p.poll() is not None or CRASH.exists():
                time.sleep(1)
                say(f"FAILED: closed with code {p.poll()}\n" + (CRASH.read_text(encoding="utf-8") if CRASH.exists() else "no detail"))
                break
            time.sleep(1)
    else:
        say("FAILED: no answer after 150 s")
    journal = OUT / "journal.txt"
    if journal.exists():
        LOG.write(journal.read_text(encoding="utf-8")[-3000:])
    if p.poll() is not None or not port_file.exists():
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        return
    page = urlopen(base + "/", timeout=5).read().decode("utf-8")
    token = re.search(r'T="([^"]+)"', page)[1]

    def call(path, data=None):
        r = urllib.request.Request(base + path, data=data, headers={"X-Token": token})
        return json.loads(urlopen(r, timeout=30).read())
    say("status " + json.dumps(call("/api/status"), ensure_ascii=False))
    # Opening a real PDF proves that the PDF library was packed. Stop before the model has worked long.
    pdf = next((HERE / "invoices").glob("*.pdf"))
    job = call("/api/upload?name=essai.pdf", pdf.read_bytes())["id"]
    for _ in range(40):
        j = next(x for x in call("/api/jobs") if x["id"] == job)
        if j["pages"] or j["state"] == "failed":
            break
        time.sleep(1)
    say(f"upload: {j['state']}, {len(j['pages'])} pages, error {j['error']}")
    call(f"/api/job/{job}/cancel", b"")
    call("/api/quit", b"")
    time.sleep(4)
    say(f"closed: {p.poll() is not None}")
    if p.poll() is None:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)


def closeups():
    out = HERE / "results" / "closeup"
    out.mkdir(parents=True, exist_ok=True)
    for f in sorted((HERE / "invoices").glob("*.pdf")):
        for n, page in enumerate(images.load_pages(f), 1):
            if (out / f"{f.stem}_p{n}.json").exists():
                continue
            start = time.time()
            try:
                page, _ = make_upright(page, settings.MODEL)
                r = read_closeup(page, settings.MODEL)
                (out / f"{f.stem}_p{n}.json").write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
                say(f"closeup p{n} ({time.time() - start:.0f}s) {json.dumps(r, ensure_ascii=False)}")
            except ModelError as e:
                say(f"closeup p{n} FAILED {e}")


if __name__ == "__main__":
    parts = [HERE / f for f in ("app.py", "app.html", "lanceur.py", "settings.py")] + list((HERE / "invoice_reader").glob("*.py"))
    if EXE.exists() and EXE.stat().st_mtime > max(f.stat().st_mtime for f in parts):
        say("already built")
    else:
        build()
    try:
        check()
    except Exception as e:
        say(f"FAILED check: {type(e).__name__}: {e}")
    closeups()
    say("ALL DONE")
