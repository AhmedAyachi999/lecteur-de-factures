"""Write an invoice in the French JSON format."""
from .combine import MONEY, NAMES


def to_french(inv):
    bad = {u["field"]: u["seen"] for u in inv["unreadable"]}
    verified = inv.get("verified", False)  # a person confirmed every doubtful field
    blurred = inv.get("blurred", list(bad))
    uncertain = [f"{NAMES[f]} : illisible, même à la vérification" for f in bad] if verified else [f"{NAMES[f]} : lu " + " puis ".join(f"« {s} »" if s else "« rien »" for s in seen)
                 for f, seen in bad.items()]
    uncertain += [f"{NAMES[f]} : vu dans une seule des deux lectures, à vérifier" for f in inv["once"]]
    uncertain += [f"{NAMES[f]} : vu seulement en gros plan, à vérifier" for f in inv["closeup"]]
    if inv["payment_method"] and inv["payment_handwritten"] and "payment_method" not in inv["once"] + inv["closeup"]:
        uncertain.append("mode_paiement : écrit à la main, à vérifier")
    if "supplier_tax_id" in inv["absent"] and inv["currency"] == "TND" and not verified:
        uncertain.append("fournisseur.matricule_fiscal : non trouvé, mais souvent imprimé en petit en bas de page")
    if inv["currency_assumed"]:
        uncertain.append("devise : absente de la facture, TND supposé")
    problems = []
    if inv["turned"]:
        problems.append("page de travers, redressée automatiquement")
    if blurred:
        problems.append("champs flous, coupés ou lus différemment")
    key_bad = {"total", "subtotal"} & set(bad)
    return {
        "fichier_source": inv["source"], "page": inv["page"],
        "entete": {
            "numero_facture": inv["invoice_number"],
            "date_facture": inv["invoice_date"],
            "date_echeance": inv["due_date"],
            "fournisseur": {"raison_sociale": inv["supplier"], "matricule_fiscal": inv["supplier_tax_id"],
                            "adresse": inv["supplier_address"]},
            "client": {"raison_sociale": inv["client"], "matricule_fiscal": inv["client_tax_id"],
                       "adresse": inv["client_address"]},
            "devise": inv["currency"],
            "mode_paiement": inv["payment_method"],
            **{NAMES[f]: inv[f] for f in MONEY}},
        "lignes": [{
            "numero_ligne": n, "code_article": it["code"], "designation": it["name"],
            "quantite": it["qty"], "unite": it["unit"], "prix_unitaire_ht": it["price"],
            "taux_tva": it["rate"], "montant_ht": it["ht"], "montant_tva": it["vat"],
            "montant_ttc": it["ttc"], "lisibilite": it["trust"]} for n, it in enumerate(inv["items"], 1)],
        "manuscrit": {"FN": inv["FN"], "PN": inv["PN"], "verifie": verified},
        "qualite_image": {
            "niveau": "mauvaise" if len(blurred) > 3 else "moyenne" if blurred else "bonne",
            "problemes_detectes": problems,
            "zones_illisibles": [NAMES[f] for f in bad]},
        "confiance_extraction": "basse" if key_bad else "moyenne" if inv["review"] else "haute",
        "champs_incertains": uncertain,
        "champs_absents": [NAMES[f] for f in inv["absent"]],
        "a_verifier": bool(bad) if verified else bool(inv["review"]),
        "raisons_verification": inv["review"],
    }
