"""Read scanned invoices with a local model and write one JSON file per invoice.

    python extract.py                      reads invoices/, writes results/
    python extract.py scans --out out --model qwen3-vl:4b-instruct
"""
import argparse
import json
import sys
import time
from decimal import Decimal
from pathlib import Path

import settings
from invoice_reader import images, model
from invoice_reader.combine import build
from invoice_reader.export import to_french
from invoice_reader.model import ModelError
from invoice_reader.reader import read_page

HERE = Path(__file__).parent


class Encoder(json.JSONEncoder):
    def default(self, o):
        return float(o) if isinstance(o, Decimal) else super().default(o)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, cls=Encoder, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", nargs="?", default=HERE / "invoices", type=Path)
    ap.add_argument("--out", default=HERE / "results", type=Path)
    ap.add_argument("--model", default=settings.MODEL)
    ap.add_argument("--currency", default=settings.CURRENCY, help="used when the invoice shows none")
    ap.add_argument("--wait", type=int, default=60, metavar="MINUTES",
                    help="how long to wait for a model that is still downloading")
    ap.add_argument("--redo", action="store_true", help="read invoices again even if a result exists")
    ap.add_argument("--recheck", action="store_true",
                    help="apply the checks again to saved readings, without the model")
    a = ap.parse_args(argv)
    if a.recheck:
        for r in sorted((a.out / "raw").glob("*.json")):
            raw = json.loads(r.read_text(encoding="utf-8"))
            inv = build(raw["source"], raw["page"], raw["first"], raw["second"], a.currency, turned=raw["turned"],
                        closeup=raw.get("closeup"))
            save(a.out / r.name, to_french(inv))
            print(f"{r.stem}  " + ("à vérifier : " + " ; ".join(inv["review"]) if inv["review"] else "ok"))
        return 0
    files = [a.folder] if a.folder.is_file() else sorted(
        p for p in a.folder.glob("*") if p.suffix.lower() in images.EXTENSIONS)
    if not files:
        print(f"No PDF or image files in {a.folder}")
        return 1

    a.out.mkdir(parents=True, exist_ok=True)
    log = open(a.out / "run.log", "a", encoding="utf-8")

    def say(text):
        print(text, flush=True)
        print(text, file=log, flush=True)

    say(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} model {a.model}")
    try:
        if not model.installed(a.model):
            say(f"{a.model} is not installed. Waiting up to {a.wait} min in case it is downloading. "
                f"If it is not, run: ollama pull {a.model}")
            end = time.time() + a.wait * 60
            while not model.installed(a.model):
                if time.time() > end:
                    say("Gave up waiting.")
                    return 1
                time.sleep(10)
            say(f"{time.strftime('%H:%M:%S')} model is ready")
    except ModelError as e:
        say(f"FAILED: {e}")
        return 1
    ok = review = failed = skipped = 0
    for f in files:
        try:
            for n, page in enumerate(images.load_pages(f), 1):
                name = f"{f.stem}_p{n}"
                target = a.out / f"{name}.json"
                if target.exists() and not a.redo:
                    skipped += 1
                    continue
                start = time.time()
                try:
                    inv, raw = read_page(page, f.name, n, a.model, a.currency)
                except ModelError as e:
                    failed += 1
                    say(f"{name}  FAILED: {e}")
                    continue
                save(a.out / "raw" / f"{name}.json", raw)
                save(target, to_french(inv))
                took = f"({time.time() - start:.0f}s)"
                if inv["review"]:
                    review += 1
                    say(f"{name}  à vérifier {took} : " + " ; ".join(inv["review"]))
                else:
                    ok += 1
                    say(f"{name}  ok {took}")
        except Exception as e:  # a broken file must not stop the others
            failed += 1
            say(f"{f.name}  FAILED: {type(e).__name__}: {e}")
    say(f"Done: {ok} ok, {review} need review, {failed} failed, {skipped} skipped (already done)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
