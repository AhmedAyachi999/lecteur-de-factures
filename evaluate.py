"""Compare results/ with the correct values in expected/.

Three outcomes matter: right, flagged as unreadable, and WRONG without a flag."""
import argparse
import json
from pathlib import Path

from invoice_reader.combine import ID_FIELDS, MONEY, TEXT, amount, build, key, same_text

FIELDS = ("supplier", "supplier_tax_id", "client", "invoice_number", "invoice_date", "due_date",
          "subtotal", "tax", "stamp_duty", "other_charges", "discount", "total")

HERE = Path(__file__).parent
U = "UNREADABLE"


def judge(field, want, inv):
    options = want if isinstance(want, list) else [want]
    flagged = any(u["field"] == field for u in inv["unreadable"])
    if flagged:
        return "right" if U in options else "flagged"
    got = inv[field]
    for w in options:
        if w == U:
            continue
        if field in MONEY:
            if abs(float(got or 0) - (w or 0)) < 0.0005:
                return "right"
        elif w is None or got is None:
            if w == got:
                return "right"
        elif field in TEXT and (same_text(field, got, w) if field not in ID_FIELDS
                                else key(got) == key(w)):
            return "right"
        elif got == w:
            return "right"
    return "WRONG"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--results", type=Path, default=HERE / "results")
    ap.add_argument("--expected", type=Path, default=HERE / "expected")
    a = ap.parse_args()
    count = {f: {"right": 0, "flagged": 0, "WRONG": 0} for f in FIELDS}
    silent, lines, total_lines, hand, total_hand = [], 0, 0, 0, 0
    pages = 0
    for e in sorted(a.expected.glob("*.json")):
        r = a.results / "raw" / e.name
        if not r.exists():
            print(f"{e.stem}: no result yet")
            continue
        pages += 1
        want, raw = (json.loads(p.read_text(encoding="utf-8")) for p in (e, r))
        inv = build(raw["source"], raw["page"], raw["first"], raw["second"], turned=raw["turned"],
                    closeup=raw.get("closeup"))
        for f in FIELDS:
            verdict = judge(f, want[f], inv)
            count[f][verdict] += 1
            if verdict == "WRONG":
                silent.append(f"{e.stem} {f}: got {inv[f]}, should be {want[f]!r}"
                              f"{' (invoice is flagged for review)' if inv['review'] else '  <-- NOT FLAGGED'}")
        got = [amount(i) for i in inv["items"]]
        good = sum(g is not None and abs(float(g) - w) < 0.0005 for g, w in zip(got, want["line_amounts"]))
        lines, total_lines = lines + good, total_lines + len(want["line_amounts"])
        if good < len(want["line_amounts"]) or len(got) != len(want["line_amounts"]):
            print(f"{e.stem}: {good} of {len(want['line_amounts'])} line amounts right, {len(got)} lines read")
        for h in ("FN", "PN"):
            if want[h] not in (None, U):
                total_hand += 1
                hand += key(inv[h] or "") == key(want[h])
    print(f"\n{'field':18}{'right':>7}{'flagged':>9}{'WRONG':>7}")
    for f, c in count.items():
        print(f"{f:18}{c['right']:>7}{c['flagged']:>9}{c['WRONG']:>7}")
    tot = {k: sum(c[k] for c in count.values()) for k in ("right", "flagged", "WRONG")}
    print(f"{'ALL':18}{tot['right']:>7}{tot['flagged']:>9}{tot['WRONG']:>7}   ({pages} invoices)")
    print(f"line amounts {lines}/{total_lines}, handwritten numbers {hand}/{total_hand}")
    print("\nWrong values:" if silent else "\nNo wrong values.")
    print("\n".join(silent))


if __name__ == "__main__":
    main()
