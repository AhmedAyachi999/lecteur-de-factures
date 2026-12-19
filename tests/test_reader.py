import json
import sys
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).parent.parent))
import extract
from invoice_reader import images, model, reader
from invoice_reader.combine import build
from invoice_reader.export import to_french
from invoice_reader.parse import Unreadable, parse_date, parse_number, parse_sum

TODAY = date(2026, 12, 19)


@pytest.mark.parametrize("text,cur,want", [
    ("1 618,494", "TND", "1618.494"), ("700.000", "TND", "700"), ("7 809,869 DT", "TND", "7809.869"),
    ("1.234,567", "TND", "1234.567"), ("0,000", "TND", "0"), ("2 000,000", "TND", "2000"),
    ("1,234.50", "EUR", "1234.50"), ("1.234", "EUR", "1234"), ("45,00 €", "EUR", "45"),
    ("1.234.567", "EUR", "1234567"), ("20.000", "TND", "20"), ("10", "TND", "10"), ("1.999.000", "TND", "1999")])
def test_numbers(text, cur, want):
    assert parse_number(text, cur) == D(want)


@pytest.mark.parametrize("text", ["27.63?", "abc", "", "12-3", "1 999 000"])
def test_bad_numbers(text):
    with pytest.raises(Unreadable):
        parse_number(text)


def test_sum():
    assert parse_sum("2,254+0,687") == D("2.941")


@pytest.mark.parametrize("text,want", [
    ("04-06-26", "2026-06-04"), ("02/06/2026", "2026-06-02"), ("04/06/2026 13:32:46", "2026-06-04"),
    ("17 JUIN 2026", "2026-06-17"), ("Tunis, le 10/06/2026", "2026-06-10")])
def test_dates(text, want):
    assert parse_date(text) == want


@pytest.mark.parametrize("text", ["31/02/2026", "juin", "45/06/2026"])
def test_bad_dates(text):
    with pytest.raises(Unreadable):
        parse_date(text)


def row(name, qty, price, ht, **k):
    return dict(code="", name=name, qty=qty, unit="", price=price, rate="", ht=ht, vat="", ttc="") | k


def raw(**k):
    base = dict(supplier="Vega", supplier_tax_id="1851075/M/A/M/000", client="TSI", invoice_number="202606",
                invoice_date="02/06/2026", due_date="", currency="", subtotal="700.000", tax="133.000",
                stamp_duty="1.000", other_charges="", discount="", total="834.000",
                line_items=[row('Dev', '20.000', '35.000', '700.000')])
    return base | k


def make(a=None, b=None):
    a = a or raw()
    return build("x.pdf", 1, a, b or a, today=TODAY)


def test_good_invoice():
    inv = make()
    assert not inv["review"], inv["review"]
    assert inv["total"] == 834 and "due_date" in inv["absent"]
    assert inv["currency"] == "TND" and inv["currency_assumed"]


def test_unreadable_and_absent_are_different():
    inv = make(raw(tax="133.0?"))
    assert inv["tax"] is None and inv["review"]
    assert inv["unreadable"] == [{"field": "tax", "seen": ["133.0?"]}]
    assert "tax" not in inv["absent"]


def test_readings_that_disagree_are_unreadable():
    inv = make(raw(), raw(total="884.000"))
    assert inv["total"] is None
    assert inv["unreadable"][0]["seen"] == ["834.000", "884.000"]


def test_cut_off_digit_in_dinars():
    assert make(raw(tax="27.63"))["tax"] is None


def test_wrong_total_is_flagged():
    assert any("mais le total" in r for r in make(raw(total="835.000"))["review"])


def test_stamp_inside_subtotal():
    inv = make(raw(subtotal="525,082", tax="94,418", stamp_duty="1,000", total="619,500",
                   line_items=[row('a', '1', '524,082', '524,082')]))
    assert not inv["review"], inv["review"]


def test_rounding_allowed():
    inv = make(raw(subtotal="42,025", tax="2,254+0,687", stamp_duty="1,000", other_charges="1,270",
                   total="47,235", line_items=[row('a', '', '', '42,025')]))
    assert not inv["review"], inv["review"]


def test_line_errors():
    inv = make(raw(line_items=[row('a', '2', '35.000', '700.000')]))
    assert any("ligne 1" in r for r in inv["review"])
    inv = make(raw(line_items=[row('a', '1', '35.000', '35.000')]))
    assert any("différente des totaux" in r for r in inv["review"])


def test_missing_required_and_future_date():
    assert "numero_facture : non trouvé" in make(raw(invoice_number=""))["review"]
    assert any("futur" in r for r in make(raw(invoice_date="02/06/2027"))["review"])


def text_page():
    im = Image.new("RGB", (800, 1100), "white")
    d = ImageDraw.Draw(im)
    words = "facture client total montant date quantite article prix".split()
    for n, y in enumerate(range(100, 1000, 30)):
        line = " ".join(words[(n * 5 + k * k) % 8] for k in range(4 + n % 9))
        d.text((100, y), line, fill="black")
    return im


def test_sideways():
    im = text_page()
    assert not images.is_sideways(im)
    assert images.is_sideways(im.transpose(Image.ROTATE_90))


def test_cloud_models_refused():
    with pytest.raises(model.ModelError):
        model.ask("glm-5.3-flash:cloud", "x", [], {})


def test_command(tmp_path, monkeypatch):
    src, out = tmp_path / "in", tmp_path / "out"
    src.mkdir()
    text_page().save(src / "a.png")
    text_page().save(src / "b.pdf")
    (src / "broken.pdf").write_bytes(b"nope")
    calls = []
    monkeypatch.setattr(model, "installed", lambda m: True)
    monkeypatch.setattr(model, "ask", lambda *a, **k: calls.append(1) or raw())
    assert extract.main([str(src), "--out", str(out)]) == 1  # the broken file is reported
    assert json.loads((out / "a_p1.json").read_text())["entete"]["total_a_payer"] == 834.0
    assert (out / "b_p1.json").exists()
    n = len(calls)
    extract.main([str(src), "--out", str(out)])
    assert len(calls) == n  # finished invoices are skipped


def test_missing_model_stops_cleanly(tmp_path, monkeypatch):
    text_page().save(tmp_path / "a.png")
    monkeypatch.setattr(model, "installed", lambda m: False)
    assert extract.main([str(tmp_path), "--out", str(tmp_path / "out"), "--wait", "0"]) == 1


def test_heading_row_is_dropped():
    rows = [row(d, "", "", a) for d, a in
            (("Abonnements", "42,025"), ("a", "8,475"), ("b", "23,729"), ("c", "9,821"))]
    inv = make(raw(subtotal="42,025", tax="2,254+0,687", stamp_duty="1,270+1,000", total="47,235", line_items=rows))
    assert len(inv["items"]) == 3 and not inv["review"], inv["review"]


def test_lines_without_readable_totals_are_reported():
    inv = make(raw(subtotal="700.0?", total="834.0?"))
    assert any("non contrôlés" in r for r in inv["review"])


def test_tax_id_label_removed():
    assert make(raw(supplier_tax_id="M.F : 1527747W/B/M/000"))["supplier_tax_id"] == "1527747W/B/M/000"


@pytest.mark.parametrize("tax_id", ["0736439 SAM 000", "MF : 0736439SAM", "B 0369 55 2008"])
def test_own_or_odd_tax_id_is_not_accepted(tax_id):
    inv = make(raw(supplier_tax_id=tax_id))
    assert inv["supplier_tax_id"] is None and inv["review"]


@pytest.mark.parametrize("tax_id", ["1066461TAM000", "0587756X", "528908R/A/M/000", "0033164ANM000"])
def test_good_tax_ids(tax_id):
    assert make(raw(supplier_tax_id=tax_id))["supplier_tax_id"] == tax_id


def test_unused_discount_is_flagged():
    assert any("remise" in r for r in make(raw(discount="3.361"))["review"])
    good = make(raw(discount="4.000", total="830.000"))
    assert not good["review"], good["review"]


def agil(**k):
    return raw(supplier="AGIL", supplier_tax_id="002264HAM000", client_tax_id="0736439SAM000",
               subtotal="1 618,494", tax="307,513", other_charges="72,993", total_ttc="1 999,000",
               total="2 000,000", payment_method="payé par carte bancaire", payment_source="handwritten",
               line_items=[row("Super SP", "791,683", "2,044370", "1 618,494", rate="19,00", vat="307,513",
                               ttc="1 999,000")]) | k


def test_french_format():
    out = to_french(make(agil()))
    assert list(out["entete"])[:5] == ["numero_facture", "date_facture", "date_echeance", "fournisseur", "client"]
    assert out["entete"]["client"]["matricule_fiscal"] == "0736439SAM000"
    assert out["entete"]["total_ttc"] == 1999 and out["entete"]["total_a_payer"] == 2000
    assert out["lignes"][0]["lisibilite"] == "haute" and out["confiance_extraction"] == "haute"
    assert any("mode_paiement" in c for c in out["champs_incertains"]) and not out["a_verifier"]


def test_unreadable_total_in_french():
    out = to_french(make(agil(total="2 000,0?")))
    assert out["confiance_extraction"] == "basse" and "total_a_payer" in out["qualite_image"]["zones_illisibles"]


def test_name_in_code_column_is_moved():
    it = make(raw(line_items=[row("", "1", "700.000", "700.000", code="Super SP")]))["items"][0]
    assert it["name"] == "Super SP" and it["code"] is None


def test_single_amount_column_with_tax():
    inv = make(raw(line_items=[row("a", "1", "", "433.000"), row("b", "1", "", "400.000")]))
    assert not inv["review"], inv["review"]
    assert inv["items"][0]["ttc"] == 433 and inv["items"][0]["ht"] is None


def test_wrong_vat_on_line():
    assert any("19" in r for r in make(agil(line_items=[row("Super SP", "791,683", "2,044370", "1 618,494",
               rate="19,00", vat="317,513", ttc="1 999,000")]))["review"])


def test_lost_commas_are_restored_when_the_other_reading_proves_it():
    lost = agil(subtotal="1618494", tax="307513", other_charges="72993", total_ttc="1999000", total="2000000",
                line_items=[row("Super SP", "791,683", "2,044370", "1618494", rate="19,00", vat="307513", ttc="1999000")])
    inv = make(lost, agil())
    assert not inv["review"], inv["review"]
    assert inv["total"] == 2000 and inv["items"][0]["ht"] == D("1618.494")


def test_lost_commas_in_both_readings_are_unreadable():
    inv = make(agil(total="2000000"))
    assert inv["total"] is None and inv["review"]


def test_payment_seen_once_is_kept_but_uncertain():
    out = to_french(make(agil(payment_method="", payment_source=""), agil(payment_source="payé par carte bancaire")))
    assert out["entete"]["mode_paiement"] == "payé par carte bancaire"
    assert any("mode_paiement" in c for c in out["champs_incertains"])


@pytest.mark.parametrize("text,want", [("Facture N° 262275", "262275"), ("FV8-26+1002263", "FV8-26+1002263"),
                                       ("F 26118636", "F 26118636"), ("N° 0000035/2026", "0000035/2026")])
def test_invoice_number_label(text, want):
    assert make(raw(invoice_number=text))["invoice_number"] == want


def test_own_number_needs_one_good_reading():
    inv = make(raw(client_tax_id="736439 5/A/M 000"), raw(client_tax_id="M.F : 736439 S/A/M 000"))
    assert inv["client_tax_id"] == "736439 S/A/M 000" and not inv["review"]


def test_copied_price_column_is_dropped():
    inv = make(raw(line_items=[row("a", "2", "0.400", "0.400"), row("b", "1", "699.600", "699.600")]))
    assert inv["items"][0]["price"] is None and not inv["review"], inv["review"]


def test_rate_in_vat_column():
    it = make(raw(line_items=[row("a", "1,00", "700,000", "700,000", rate="19,00", vat="19,00")]))["items"][0]
    assert it["rate"] == 19 and it["vat"] is None


def test_supplier_number_when_the_other_reading_took_ours():
    inv = make(raw(supplier_tax_id="528908R/A/M/000"), raw(supplier_tax_id="0736439 SAM 000"))
    assert inv["supplier_tax_id"] == "528908R/A/M/000" and inv["once"] == ["supplier_tax_id"]


def test_ttc_copied_into_vat_column():
    it = make(raw(line_items=[row("a", "1", "700.000", "700.000", vat="833.000", ttc="833.000")]))["items"][0]
    assert it["vat"] is None and it["ttc"] == 833


def test_label_variants_on_own_number():
    assert make(raw(client_tax_id="MIP : 0736439SAM"), raw(client_tax_id="MF : 0736439SAM"))["client_tax_id"] == "0736439SAM"


def test_closeup_fills_only_what_is_missing():
    c = dict(supplier_tax_id="TVA: 1066461TAM000", supplier_address="Rue X, Tunis", payment_method="Paiement par virement",
             payment_source="printed")
    inv = build("x.pdf", 1, raw(supplier_tax_id=""), raw(supplier_tax_id=""), today=TODAY, closeup=c)
    assert inv["supplier_tax_id"] == "1066461TAM000" and inv["payment_method"] == "Paiement par virement"
    assert "supplier_tax_id" not in inv["absent"]
    assert build("x.pdf", 1, raw(), raw(), today=TODAY, closeup=c)["supplier_tax_id"] == "1851075/M/A/M/000"


def test_closeup_never_accepts_our_own_number():
    inv = build("x.pdf", 1, raw(supplier_tax_id=""), raw(supplier_tax_id=""), today=TODAY,
                closeup=dict(supplier_tax_id="MF : 0736439SAM"))
    assert inv["supplier_tax_id"] is None
