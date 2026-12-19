"""Compare two readings of one invoice and check the result."""
import re
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher

from settings import OWN_TAX_IDS

from .parse import (THREE_DECIMALS, Unreadable, decimals, parse_currency,
                    parse_date, parse_number, parse_sum)

ID_FIELDS = ("invoice_number", "supplier_tax_id", "client_tax_id")
LOOSE = ("supplier_address", "client_address", "payment_method")  # no review needed
TEXT = ("supplier", "client") + ID_FIELDS + LOOSE
DATES = ("invoice_date", "due_date")
MONEY = ("subtotal", "tax", "stamp_duty", "other_charges", "discount", "total_ttc", "total")
FIELDS = TEXT + DATES + MONEY
REQUIRED = ("supplier", "invoice_number", "invoice_date", "total")
ITEM_NUMBERS = {"qty": "quantite", "price": "prix_unitaire_ht", "rate": "taux_tva",
                "ht": "montant_ht", "vat": "montant_tva", "ttc": "montant_ttc"}
NAMES = {
    "supplier": "fournisseur.raison_sociale", "supplier_tax_id": "fournisseur.matricule_fiscal",
    "supplier_address": "fournisseur.adresse", "client": "client.raison_sociale",
    "client_tax_id": "client.matricule_fiscal", "client_address": "client.adresse",
    "payment_method": "mode_paiement", "invoice_number": "numero_facture",
    "invoice_date": "date_facture", "due_date": "date_echeance", "subtotal": "total_ht",
    "tax": "total_tva", "stamp_duty": "timbre_fiscal", "other_charges": "autres_montants",
    "discount": "remise", "total_ttc": "total_ttc", "total": "total_a_payer"}
TOLERANCE = Decimal("0.010")
ZERO = Decimal(0)


def key(text):
    return re.sub(r"[\W_]", "", text.casefold())


def same_text(field, a, b):
    ka, kb = key(a), key(b)
    if field in ID_FIELDS:
        return ka == kb
    return ka in kb or kb in ka or SequenceMatcher(None, ka, kb).ratio() >= (
        0.6 if field in LOOSE else 0.8)


def no_comma(text, currency):
    """1618494 in dinars: the decimal comma was probably lost."""
    return currency in THREE_DECIMALS and bool(re.fullmatch(r"\s*\d[\d\s]{3,}\s*", text or ""))


def restore_comma(text):
    digits = re.sub(r"\s", "", text)
    return digits[:-3] + "," + digits[-3:]


def repair_commas(first, second, currency):
    """If one reading lost its commas and the other proves it, put them back."""
    out = [dict(first), dict(second)]
    for me, other in ((0, 1), (1, 0)):
        proofs = 0
        for f in MONEY:
            a, b = out[me].get(f, ""), out[other].get(f, "")
            if no_comma(a, currency) and b and not no_comma(b, currency):
                try:
                    if parse_number(restore_comma(a), currency) == parse_sum(b, currency):
                        out[me][f] = restore_comma(a)
                        proofs += 1
                except Unreadable:
                    pass
        if proofs and out[me].get("line_items"):
            out[me]["line_items"] = [
                {k: restore_comma(v) if k in ("price", "ht", "vat", "ttc") and no_comma(v, currency) else v
                 for k, v in it.items()} for it in out[me]["line_items"]]
    return out


def strip_label(text):
    """'M.F : 1527747W/B/M/000' -> '1527747W/B/M/000'"""
    return re.sub(r"(?i)^\s*([a-z][a-z. ]*:|m\.?\s*f\.?(?=\s*\d)|tva(?=\s*\d))\s*", "", text).strip()


def is_own(text):
    k = key(text).upper().lstrip("0")
    return any(k.startswith(o.lstrip("0")) for o in OWN_TAX_IDS)


def convert(field, text, currency):
    """Raw text -> value. Raises Unreadable if any character was marked '?'."""
    if "?" in text:
        raise Unreadable(text)
    if field in DATES:
        return parse_date(text)
    if field in MONEY:
        if any(no_comma(t, currency) for t in text.split("+")):
            raise Unreadable(text)
        value = parse_sum(text, currency)
        last = text.split("+")[-1]
        if currency in THREE_DECIMALS and value and decimals(last) in (1, 2):
            raise Unreadable(text)  # 27.63 in dinars: a digit is cut off
        return value
    if field.endswith("_tax_id"):
        text = strip_label(text)
        k = key(text).upper()
        own = is_own(text)
        # A Tunisian matricule fiscal: digits, one to three letters, up to three digits.
        odd = currency == "TND" and not re.fullmatch(r"\d{6,8}[A-Z]{1,3}\d{0,3}", k)
        if odd or (own and field == "supplier_tax_id"):
            raise Unreadable(text)
    if field == "invoice_number":
        text = re.sub(r"(?i)^\s*(b\.?l\.?\s*/?\s*)?(facture)?\s*(n\s*[°ºo]\.?)?\s*:?\s*(?=\S*\d)", "", text)
    return text


def merge(field, first, second, currency):
    """-> (value, status, seen). status: ok, absent or unreadable"""
    seen = [(t or "").strip() for t in (first, second)]
    if field == "payment_method" and any(seen) and not all(seen):
        return max(seen), "once", seen  # often handwritten: keep it, marked as uncertain
    if not any(seen):
        return None, "absent", seen
    if field.endswith("_tax_id"):  # seen by one reading only, the other found nothing or our own
        good = []
        for t in seen:
            try:
                good.append(convert(field, t, currency) if t else None)
            except Unreadable:
                good.append(None if field == "supplier_tax_id" and is_own(strip_label(t)) else False)
        if False not in good and good.count(None) == 1:
            return good[0] or good[1], "once", seen
    if field == "client_tax_id":  # our own number: one good reading is enough
        plain = [strip_label(t) for t in seen]
        if all(is_own(t) for t in plain):
            # The letter after the digits is the one that gets misread (5 for S).
            for t in sorted(plain, key=lambda t: not re.search(
                    r"^0*(" + "|".join(o.lstrip("0") for o in OWN_TAX_IDS) + r")[A-Z]", key(t).upper())):
                try:
                    return convert(field, t, currency), "ok", seen
                except Unreadable:
                    pass
    values = []
    for text in seen:
        try:
            values.append(convert(field, text, currency) if text else None)
        except Unreadable:
            return None, "unreadable", seen
    a, b = values
    if a is None or b is None:
        # Printed zero and "not there" mean the same thing for an amount.
        if field in MONEY and not (a or b):
            return ZERO, "ok", seen
        return None, "unreadable", seen
    agree = same_text(field, a, b) if field in TEXT else a == b
    return (a, "ok", seen) if agree else (None, "unreadable", seen)


def find_currency(first, second, default):
    for text in (first.get("currency", ""), second.get("currency", "")):
        try:
            return parse_currency(text), False
        except Unreadable:
            pass
    return default, True


def read_items(raw_items, currency):
    items = []
    for raw in raw_items:
        item = {"code": raw.get("code", "").strip() or None,
                "name": raw.get("name", "").strip() or None,
                "unit": raw.get("unit", "").strip() or None}
        if item["code"] and not item["name"]:  # a name in the code column
            item["code"], item["name"] = None, item["code"]
        bad = ["designation"] if "?" in (item["name"] or "") else []
        item["seen"] = {}  # what was read where the value could not be used
        for f, french in ITEM_NUMBERS.items():
            text = raw.get(f, "").strip()
            try:
                if f in ("ht", "vat", "ttc") and no_comma(text, currency):
                    raise Unreadable(text)
                item[f] = parse_number(text, currency if f in ("price", "ht", "vat", "ttc") else "TND") if text else None
            except Unreadable:
                item[f], item["seen"][f] = None, text
                bad.append(french)
        if item["vat"] in (7, 13, 19) and item["rate"] in (None, item["vat"]):
            item["rate"], item["vat"] = item["vat"], None  # a "TVA" column that holds the rate
        if item["vat"] and item["vat"] == item["ttc"]:
            item["vat"] = None  # there is no VAT column: the next one was copied
        item["unreadable"] = bad
        items.append(item)
    if any(i["qty"] not in (None, 1) for i in items) and all(
            i["price"] is not None and i["price"] == i["ht"] for i in items):
        for i in items:  # there is no price column: the amount was copied into it
            i["price"] = None
    return items


def amount(it):
    return it["ht"] if it["ht"] is not None else it["ttc"]


def drop_headings(items):
    """Remove a row with no quantity or price whose amount is the sum of the rows below it."""
    for n, it in enumerate(items):
        below = [amount(i) for i in items[n + 1:]]
        if (len(below) >= 2 and amount(it) and None not in below and it["qty"] is None
                and it["price"] is None and sum(below) == amount(it)):
            return items[:n] + items[n + 1:]
    return items


def check_lines(inv, why):
    """Check the lines and set how far each one can be trusted."""
    items = inv["items"]
    if not items:
        why.append("aucune ligne trouvée")
        return
    for n, it in enumerate(items, 1):
        it["bad"] = bool(it["unreadable"])
        if it["unreadable"]:
            why.append(f"ligne {n} : lecture impossible ({', '.join(it['unreadable'])})")
        q, p, ht, vat, ttc, rate = (it[k] for k in ("qty", "price", "ht", "vat", "ttc", "rate"))
        if None not in (q, p) and amount(it) is not None:
            a, slack = amount(it), Decimal("0.001") * (abs(q) + 1) + Decimal("0.001")
            rates = (0,) if ht is not None else (0, 7, 13, 19)
            if all(abs(q * p * (1 + Decimal(r) / 100) - a) > slack * (2 if r else 1) for r in rates):
                why.append(f"ligne {n} : {q} x {p} ne donne pas {a}")
                it["bad"] = True
        if None not in (ht, vat, rate) and abs(ht * rate / 100 - vat) > Decimal("0.005"):
            why.append(f"ligne {n} : {rate} % de {ht} ne donne pas {vat}")
            it["bad"] = True
        if None not in (ht, vat, ttc) and all(
                abs(ht + vat + o - ttc) > TOLERANCE for o in (0, inv["other_charges"] or 0)):
            why.append(f"ligne {n} : {ht} + {vat} ne donne pas {ttc}")
            it["bad"] = True

    stamp, tol = inv["stamp_duty"] or ZERO, TOLERANCE + Decimal("0.001") * len(items)
    sub = inv["subtotal"]
    ht_bases = [] if sub is None else [sub, sub - stamp]
    ttc_bases = [b for f in ("total_ttc", "total") if inv[f] for b in (inv[f], inv[f] - stamp)]
    if sub is not None and inv["tax"] is not None:
        ttc_bases.append(sub + inv["tax"])
    near = lambda total, bases: any(abs(total - b) <= tol for b in bases)
    verified = False
    if all(it["ht"] is not None for it in items):
        total = sum(it["ht"] for it in items)
        if not ht_bases and not ttc_bases:
            why.append("montants des lignes non contrôlés, car aucun total n'est lisible "
                       "(HT ou TTC à confirmer) : comparer chaque ligne avec le scan")
        elif near(total, ht_bases):
            verified = True
        elif near(total, ttc_bases) and all(it["ttc"] is None for it in items):
            for it in items:  # the only amount column includes tax
                it["ht"], it["ttc"] = None, it["ht"]
            verified = True
        else:
            hint = ""
            if sub is not None and not stamp and abs(sub - total - 1) <= tol:
                hint = " (écart de 1.000 avec le total HT : le timbre fiscal y est peut-être inclus)"
            why.append(f"la somme des lignes est {total}, différente des totaux{hint}")
    elif all(it["ttc"] is not None for it in items):
        total = sum(it["ttc"] for it in items)
        verified = near(total, ttc_bases)
        if not verified:
            why.append(f"la somme des lignes TTC est {total}, différente des totaux" if ttc_bases else
                       "montants des lignes non contrôlés, car aucun total n'est lisible : "
                       "comparer chaque ligne avec le scan")
    elif not any(it["unreadable"] for it in items):
        why.append("il manque des montants de ligne")
    for it in items:
        it["trust"] = "basse" if it["bad"] else "haute" if verified else "moyenne"


def check(inv, today=None):
    """Return the reasons why a person should look at this invoice."""
    why = []
    unreadable = {u["field"] for u in inv["unreadable"]}
    why += [f"{NAMES[f]} : non trouvé" for f in REQUIRED if inv[f] is None and f not in unreadable]
    why += [f"{NAMES[f]} : lecture impossible" for f in FIELDS if f in unreadable and f not in LOOSE + ("client_tax_id",)]
    if inv["invoice_date"] and inv["invoice_date"] > (today or date.today()).isoformat():
        why.append("date_facture est dans le futur")

    amt = {f: inv[f] or ZERO for f in MONEY}
    stamp, net, total = amt["stamp_duty"], amt["subtotal"] + amt["tax"] + amt["other_charges"], inv["total"]
    if total and inv["subtotal"] is None:
        if "subtotal" not in unreadable:
            why.append("total_ht non trouvé : le total n'a pas pu être contrôlé")
    elif total and not unreadable & set(MONEY):
        # Some invoices already count stamp duty or the discount in the subtotal.
        fits = lambda d: any(abs(net + s - d - total) <= TOLERANCE for s in (0, stamp))
        if amt["discount"] and fits(0) and not fits(amt["discount"]):
            why.append(f"la remise de {amt['discount']} n'est pas déduite du total : "
                       "vérifier que c'est bien une remise")
        elif not fits(0) and not fits(amt["discount"]):
            why.append(f"les montants donnent {net + stamp - amt['discount']}, "
                       f"mais le total à payer est {total}")
    ttc = inv["total_ttc"]
    if ttc and total and all(abs(ttc + s - d - total) > TOLERANCE for s in (0, stamp)
                             for d in (0, amt["discount"])):
        why.append(f"total_ttc {ttc} et total_a_payer {total} ne correspondent pas")
    check_lines(inv, why)
    return why


def build(source, page, first, second, default_currency="TND", today=None, turned=0, closeup=None):
    currency, assumed = find_currency(first, second, default_currency)
    first, second = repair_commas(first, second, currency)
    inv = {"source": source, "page": page, "turned": turned, "currency": currency,
           "currency_assumed": assumed, "unreadable": [], "absent": [],
           "once": [], "closeup": []}
    for f in FIELDS:
        inv[f], status, seen = merge(f, first.get(f), second.get(f), currency)
        if status == "unreadable":
            inv["unreadable"].append({"field": f, "seen": list(dict.fromkeys(seen))})
        elif status == "once":
            inv["once"].append(f)
        elif status == "absent":
            inv["absent"].append(f)
    for f in ("supplier_tax_id", "supplier_address", "payment_method"):
        text = ((closeup or {}).get(f) or "").strip()
        if inv[f] is None and text:
            try:
                value = convert(f, text, currency)
            except Unreadable:
                continue
            if f == "supplier_address" and inv["client_address"] and same_text(f, value, inv["client_address"]):
                continue
            inv[f] = value
            inv["closeup"].append(f)
            inv["absent"] = [x for x in inv["absent"] if x != f]
            inv["unreadable"] = [u for u in inv["unreadable"] if u["field"] != f]
    inv["payment_handwritten"] = any(
        r.get("payment_source") and r["payment_source"] in ("handwritten", r.get("payment_method"))
        for r in (first, second, closeup or {}))
    inv["items"] = drop_headings(read_items(first.get("line_items", []), currency))
    inv["FN"] = first.get("handwritten_fn", "").strip() or None
    inv["PN"] = first.get("handwritten_pn", "").strip() or None
    inv["review"] = check(inv, today)
    return inv
