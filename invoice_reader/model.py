"""Talk to the local Ollama model."""
import base64
import http.client
import json
import urllib.error
import urllib.request

URL = "http://127.0.0.1:11434/api/chat"
# Never through a company proxy: invoices only travel inside this computer.
urlopen = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
S = {"type": "string"}
HEADER = ["supplier", "supplier_tax_id", "supplier_address", "client", "client_tax_id",
          "client_address", "invoice_number", "invoice_date", "due_date", "currency",
          "payment_method", "payment_source", "subtotal", "tax", "stamp_duty", "other_charges",
          "discount", "total_ttc", "total"]
ITEM = ["code", "name", "qty", "unit", "price", "rate", "ht", "vat", "ttc"]


def obj(names, **more):
    props = {n: S for n in names} | more
    return {"type": "object", "properties": props, "required": list(props)}


SOURCE = {"type": "string", "enum": ["printed", "handwritten", ""]}
SHORT_SCHEMA = obj(HEADER, payment_source=SOURCE)
FULL_SCHEMA = obj(HEADER + ["handwritten_fn", "handwritten_pn"],
                  payment_source=SOURCE,
                  line_items={"type": "array", "items": obj(ITEM)})

RULES = """You copy fields from a scanned invoice into JSON. Most are Tunisian invoices in French, sometimes with Arabic.

Rules:
- Copy the printed characters exactly, with every comma, point and space in amounts: 1 618,494 and never 1618494. Do not calculate, correct, complete or translate anything.
- If a character cannot be read with certainty (faint, smudged, cut off, or under a stamp), write ? in its place. Example: 27.63?
- If the invoice does not show a field, use an empty string "".
- Never guess. A ? is always better than a wrong digit.
- Ignore pale text showing through from the back of the paper, rubber stamps and handwriting, unless a field asks for it.

Fields:
- supplier: company that issued the invoice (logo or letterhead), not the client
- supplier_tax_id: the supplier's own Matricule Fiscal (MF, TVA), usually in the letterhead or footer. Never the one printed next to the client. "" if only the client's is shown.
- supplier_address: the supplier's postal address, in the letterhead or in the small print at the bottom
- client: who the invoice is addressed to
- client_tax_id: the Matricule Fiscal printed next to the client
- client_address: the client's postal address
- invoice_number: N° facture / Facture N° / Numéro / N° BLF. Not the client code or a handwritten number.
- invoice_date: date of the invoice, as printed
- due_date: date échéance / à payer avant
- currency: as printed (TND, DT, dinars)
- payment_method: how it is or was paid, printed or handwritten, like "payé par carte bancaire" or "Espèce"
- payment_source: printed, handwritten, or "" if there is no payment method
- subtotal: total before tax (Total HT, Total Hors Taxes)
- tax: total TVA. If there are several TVA amounts and no printed total, join them with +, like 2,254+0,687
- stamp_duty: timbre fiscal / droit de timbre sur facture
- other_charges: other amounts added to the total, such as "montant non assujetti à la TVA" or a stamp duty on telephone services. Join several with +
- discount: remise / escompte taken off the total. Not a fee such as "frais de remise".
- total_ttc: Total TTC, if printed
- total: the final amount to pay (Net à payer, Total Net, Montant NET). If there is none, the Total TTC.
"""
FULL_EXTRA = """- line_items: every row of the table of products or services, in order, each once. Skip totals, tax rows and a heading row whose amount is the sum of the rows below it. Use "" for anything that has no column of its own.
  code: article code or reference, only if the table has such a column
  name: name of the product or service, always filled
  qty: quantity. unit: unit of measure. price: unit price before tax. rate: TVA rate
  ht: line amount before tax, or the only amount column. vat: line TVA amount. ttc: line amount including tax
- handwritten_fn: the handwritten number after "FN" at the top of the page
- handwritten_pn: the handwritten number after "PN" at the top of the page
"""


CLOSEUP_SCHEMA = obj(["supplier_tax_id", "supplier_address", "payment_method"], payment_source=SOURCE)
CLOSEUP = """Two pictures of one invoice: the whole page, then an enlarged view of the bottom of the page.
Copy these fields exactly as printed. Use "" if a field is not there, and ? for a character you cannot read. Never guess.

- supplier_tax_id: the tax number of the company that ISSUED the invoice (Matricule Fiscal, M.F., MF, TVA, matricule). Look in the small print at the bottom. It starts with digits followed by letters, like 1234567X or 1234567XAM000. Not the client's number, not a bank account (RIB) and not a trade register number (RC, registre de commerce).
- supplier_address: postal address of the company that issued the invoice, often in the small print at the bottom (Siège social). Not the client's address.
- payment_method: how the invoice is or was paid, printed or handwritten anywhere on the page, such as "Paiement par virement", "payé par carte bancaire", "Espèce", "chèque"
- payment_source: printed, handwritten, or "" if there is no payment method
"""


class ModelError(RuntimeError):
    pass


def installed(model):
    """True if the model is on this computer."""
    name = model if ":" in model else model + ":latest"
    try:
        with urlopen(URL.replace("/chat", "/tags"), timeout=20) as r:
            return name in [m["name"] for m in json.load(r)["models"]]
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise ModelError(f"Cannot reach Ollama ({e}). Is it running?") from e


def pull(model, progress):
    """Download a model. progress(done_bytes, total_bytes, text) is called along the way."""
    req = urllib.request.Request(URL.replace("/chat", "/pull"), json.dumps({"model": model}).encode(),
                                 {"Content-Type": "application/json"})
    layers = {}
    try:
        with urlopen(req, timeout=600) as r:
            for line in r:
                d = json.loads(line)
                if d.get("error"):
                    raise ModelError(d["error"])
                if d.get("total"):
                    layers[d.get("digest")] = (d.get("completed", 0), d["total"])
                progress(sum(a for a, _ in layers.values()), sum(b for _, b in layers.values()), d.get("status", ""))
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise ModelError(f"Download stopped ({e}).") from e


def ask(model, prompt, pngs, schema, max_tokens=6500, timeout=3000):
    if "cloud" in model:
        raise ModelError(f"{model} is a cloud model. Invoices must stay on this computer.")
    body = {
        "model": model, "stream": False, "format": schema, "keep_alive": "30m",
        "messages": [{"role": "user", "content": prompt,
                      "images": [base64.b64encode(p).decode() for p in pngs]}],
        "options": {"temperature": 0, "num_ctx": 12288, "num_predict": max_tokens},
    }
    req = urllib.request.Request(URL, json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as r:
            reply = json.load(r)
    except urllib.error.HTTPError as e:
        raise ModelError(f"Ollama said: {e.read().decode(errors='replace')[:300]}") from e
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise ModelError(f"Cannot reach Ollama ({e}). Is it running?") from e
    if reply.get("done_reason") == "length":
        raise ModelError("The answer was cut off (invoice too long).")
    try:
        return json.loads(reply["message"]["content"])
    except ValueError as e:
        raise ModelError("The model did not return valid JSON.") from e
