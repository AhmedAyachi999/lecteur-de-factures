"""What a person confirms or corrects before the JSON is written."""
import copy
import json
from decimal import Decimal

from . import combine
from .combine import DATES, FIELDS, ITEM_NUMBERS, MONEY, NAMES, REQUIRED, is_own, no_comma, strip_label
from .parse import THREE_DECIMALS, Unreadable, decimals, parse_currency, parse_date, parse_number, parse_sum

LABELS = {
    "supplier": "Fournisseur", "supplier_tax_id": "Matricule fiscal du fournisseur",
    "supplier_address": "Adresse du fournisseur", "client": "Client",
    "client_tax_id": "Matricule fiscal du client", "client_address": "Adresse du client",
    "invoice_number": "Numéro de facture", "invoice_date": "Date de facture",
    "due_date": "Date d'échéance", "currency": "Devise", "payment_method": "Mode de paiement",
    "subtotal": "Total HT", "tax": "Total TVA", "stamp_duty": "Timbre fiscal",
    "other_charges": "Autres montants", "discount": "Remise", "total_ttc": "Total TTC",
    "total": "Total à payer", "FN": "FN (manuscrit)", "PN": "PN (manuscrit)"}
CELLS = ("code", "name", "unit", "qty", "price", "rate", "ht", "vat", "ttc")
CELL_MONEY = ("price", "ht", "vat", "ttc")
HAND = ("FN", "PN")


class Refused(ValueError):
    """The text typed by the person cannot be used; the message says why."""


def show(field, value, currency):
    """A value the way a person writes it: 1618,494 and 17/06/2026."""
    if value is None:
        return ""
    if field in DATES:
        return "/".join(reversed(value.split("-")))
    if field in MONEY + CELL_MONEY:
        least = 3 if currency in THREE_DECIMALS else 2
        places = max(least, -value.as_tuple().exponent)
        return f"{value:.{places}f}".replace(".", ",")
    if isinstance(value, Decimal):
        return f"{value:f}".replace(".", ",")
    return str(value)


def doubts(inv):
    """field -> why it must be confirmed"""
    why = {}
    for u in inv["unreadable"]:
        seen = [s for s in u["seen"] if s]
        why[u["field"]] = ("Illisible en partie" if any("?" in s for s in seen) else
                           "Lu différemment les deux fois" if len(seen) > 1 else
                           "Vu dans une seule des deux lectures" if "" in u["seen"] else "Lecture douteuse")
    if inv.get("verified"):
        return {f: "Marqué illisible" for f in why}
    why |= {f: "Vu dans une seule des deux lectures" for f in inv["once"]}
    why |= {f: "Vu seulement en gros plan" for f in inv["closeup"]}
    if inv["payment_method"] and inv["payment_handwritten"]:
        why.setdefault("payment_method", "Écrit à la main")
    if inv["supplier_tax_id"] is None and inv["currency"] == "TND":
        why.setdefault("supplier_tax_id", "Non trouvé. Souvent imprimé en petit en bas de page")
    for f in REQUIRED:
        if inv[f] is None:
            why.setdefault(f, "Non trouvé")
    if any(r.startswith("date_facture est dans le futur") for r in inv["review"]):
        why.setdefault("invoice_date", "Cette date est dans le futur")
    if inv["currency_assumed"]:
        why["currency"] = "Absente de la facture, TND supposé"
    why |= {f: "Écrit à la main" for f in HAND if inv[f]}
    return why


def needed(inv):
    """Must a person look before the JSON is written?"""
    return not inv.get("verified") and bool(doubts(inv) or inv["review"])


def form(inv):
    why, cur = doubts(inv), inv["currency"]
    seen = {u["field"]: [s for s in u["seen"] if s] for u in inv["unreadable"]}
    fields = [{"id": f, "label": LABELS[f], "value": show(f, inv[f], cur), "ask": f in why,
               "why": why.get(f), "seen": seen.get(f, [])} for f in LABELS]
    lines = []
    for n, it in enumerate(inv["items"]):
        told = [r.split(" : ", 1)[1] for r in inv["review"] if r.startswith(f"ligne {n + 1} : ")]
        raw = it.get("seen", {})
        lines.append({"n": n, "ask": it["trust"] == "basse", "why": told}
                     | {c: show(c, it[c], cur) or raw.get(c, "") for c in CELLS})
    # A field or line that is asked about already says what is wrong with it.
    said = tuple(f"{NAMES[f]} " for f in why if f in NAMES) + tuple(
        f"ligne {x['n'] + 1} : " for x in lines if x["ask"])
    return {"fields": fields, "lines": lines,
            "warnings": [r for r in inv["review"] if not (said and r.startswith(said))]}


def read_amount(text, currency, strict):
    if any(no_comma(t, currency) for t in text.split("+")):
        raise Refused("Ajoutez la virgule et les millimes. Exemple : 1618,494")
    try:
        value = parse_sum(text, currency) if strict else parse_number(text, currency)
    except Unreadable:
        raise Refused("Montant non compris. Exemple : 1618,494") from None
    if strict and currency in THREE_DECIMALS and decimals(text.split("+")[-1]) in (1, 2):
        raise Refused("Écrivez les trois chiffres après la virgule. Exemple : 27,630")
    return value


def read_field(field, text, currency):
    text = (text or "").strip()
    if not text:
        raise Refused("Écrivez la valeur, ou choisissez Absent ou Illisible")
    if "?" in text:
        raise Refused("Remplacez le « ? », ou choisissez Illisible")
    if field in DATES:
        try:
            return parse_date(text)
        except Unreadable:
            raise Refused("Date non comprise. Exemple : 17/06/2026") from None
    if field in MONEY:
        return read_amount(text, currency, strict=True)
    if field == "currency":
        try:
            return parse_currency(text)
        except Unreadable:
            raise Refused("Devise non comprise. Exemple : TND") from None
    if field.endswith("_tax_id"):
        text = strip_label(text)
        if field == "supplier_tax_id" and is_own(text):
            raise Refused("C'est le matricule de votre entreprise, pas celui du fournisseur")
    return text


def read_cell(cell, text, currency):
    if not text:
        return None
    if "?" in text:
        raise Refused("Remplacez le « ? », ou videz la case")
    if cell in CELL_MONEY:
        return read_amount(text, currency, strict=False)
    if cell in ("qty", "rate"):
        try:
            return parse_number(text.replace("%", ""), "TND")
        except Unreadable:
            raise Refused("Nombre non compris") from None
    return text


def read_lines(inv, rows, errors):
    """The lines as the person left them. Unchanged cells keep their exact value."""
    old, cur, items = form(inv)["lines"], inv["currency"], []
    for i, row in enumerate(rows):
        n = row.get("n")
        known = isinstance(n, int) and 0 <= n < len(old)
        texts = {c: str(row.get(c) or "").strip() for c in CELLS}
        if not known and not any(texts.values()):
            continue  # an added line that was left empty
        item = {"unreadable": [], "human": True}
        for c in CELLS:
            if known and texts[c] == old[n][c] and ITEM_NUMBERS.get(c, "designation" if c == "name" else c) \
                    not in inv["items"][n]["unreadable"]:
                item[c] = inv["items"][n][c]
                continue
            try:
                item[c] = read_cell(c, texts[c], cur)
            except Refused as e:
                errors[f"line:{i}:{c}"] = str(e)
        if known and old[n]["ask"] and not row.get("ok"):
            errors.setdefault(f"line:{i}", "Ligne à confirmer")
        items.append(item)
    return items


def apply(inv, answers, rows):
    """-> (corrected invoice, errors by field, checks that still fail)"""
    new, errors = copy.deepcopy(inv), {}
    new.setdefault("blurred", [u["field"] for u in inv["unreadable"]])
    asked, settled = doubts(inv), set()
    shown = {x["id"]: x["value"] for x in form(inv)["fields"]}
    # The currency decides how amounts are read, so it comes first.
    for f in sorted(LABELS, key=lambda f: f != "currency"):
        a = answers.get(f)
        if a is None:
            if f in asked:
                errors[f] = "À confirmer"
            continue
        action, value = a.get("a"), None
        if action == "ok":
            try:
                text = str(a.get("v") or "").strip()
                same = text and text == shown[f] and inv[f] is not None
                value = inv[f] if same else read_field(f, text, new["currency"])
            except Refused as e:
                errors[f] = str(e)
                continue
        elif action not in ("absent", "illegible") or f == "currency":
            errors[f] = "À confirmer"
            continue
        new[f] = value
        new["absent"] = [x for x in new["absent"] if x != f]
        new["unreadable"] = [u for u in new["unreadable"] if u["field"] != f]
        if action == "illegible" and f in FIELDS:
            seen = next((u["seen"] for u in inv["unreadable"] if u["field"] == f), [])
            new["unreadable"].append({"field": f, "seen": seen})
        elif action == "absent" and f in FIELDS:
            new["absent"].append(f)
        if action != "ok":
            settled.add(f)
    if rows is not None:
        new["items"] = read_lines(inv, rows, errors)
    elif any(it["trust"] == "basse" for it in inv["items"]) and not inv.get("verified"):
        errors["lines"] = "Lignes à confirmer"
    if errors:
        return new, errors, []
    new.update(once=[], closeup=[], currency_assumed=False, payment_handwritten=False, verified=True)
    new["review"] = combine.check(new)
    for it in new["items"]:
        if it.get("human"):
            it["trust"] = "haute"
    # Do not warn again about what the person has just said.
    known = tuple(f"{NAMES[f]} " for f in settled if f in NAMES)
    warnings = [r for r in new["review"] if not (known and r.startswith(known))]
    return new, {}, warnings


def dumps(data):
    def plain(o):
        if isinstance(o, Decimal):
            return {"$n": str(o)}
        raise TypeError(type(o))
    return json.dumps(data, ensure_ascii=False, default=plain)


def loads(text):
    return json.loads(text, object_hook=lambda d: Decimal(d["$n"]) if set(d) == {"$n"} else d)
