import pathlib
import sys
import types
import unittest
from unittest.mock import patch

from cima_ve.services.quotation_service import (
    build_quotation_document_html,
    compute_preventa_payment_split,
    decode_quotation_meta,
    encode_quotation_meta,
    evaluate_vip_eligibility,
    is_preventa_price_list,
    summarize_preventa_quotas,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


class QuotationServiceTests(unittest.TestCase):
    def test_encode_and_decode_quotation_meta_roundtrip(self):
        meta = {
            "seller_user": "ventas@cima.com",
            "seller_name": "Alexander Daniel",
            "apply_auto_discount": 0,
            "warehouse": "Almacén Principal - CEV",
            "custom_prices": {"CAR-TAC40CER": 7.0},
            "deposit_payments": [{"amount_usd": 120.0, "reference": "ZEL-[001]"}],
        }
        token = encode_quotation_meta(meta)
        terms = f"Validez 7 días\n{token}"
        clean_notes, decoded = decode_quotation_meta(terms)
        self.assertEqual(clean_notes, "Validez 7 días")
        self.assertEqual(decoded["seller_user"], "ventas@cima.com")
        self.assertEqual(decoded["apply_auto_discount"], 0)
        self.assertEqual(decoded["custom_prices"], {"CAR-TAC40CER": 7.0})
        self.assertEqual(decoded["deposit_payments"][0]["reference"], "ZEL-[001]")

    def test_decode_quotation_meta_handles_plain_text(self):
        clean_notes, decoded = decode_quotation_meta("Sin metadatos")
        self.assertEqual(clean_notes, "Sin metadatos")
        self.assertEqual(decoded, {})

    def test_build_quotation_document_html_includes_non_stock_notice_and_totals(self):
        html = build_quotation_document_html(
            quotation_name="SAL-QTN-2026-00001",
            customer_info={"customer_name": "Holu", "rif_cedula": "J-50000000-1", "email": "holu@example.com"},
            items=[
                {"item_code": "CAR-TAC40CER", "item_name": "TACO 40W CERTIFICADO", "qty": 100, "rate": 7.0, "amount": 700.0},
            ],
            transaction_date="2026-12-08",
            valid_till="2026-12-15",
            subtotal_usd=700.0,
            discount_amount_usd=0.0,
            discount_pct=0.0,
            grand_total_usd=700.0,
            bs_rate=55.5,
            price_list="Mayor",
            seller_name="Alexander",
            notes="Precios netos sin descuento por volumen.",
        )
        self.assertIn("COTIZACIÓN", html)
        self.assertIn("SAL-QTN-2026-00001", html)
        self.assertIn("Holu", html)
        self.assertIn("No descuenta inventario", html)
        self.assertIn("700.00", html)
        self.assertIn("Bs.", html)
        self.assertIn("Mayor", html)

    def test_pdfs_render_crossed_out_list_price_and_50pct_badge(self):
        from cima_ve.services.delivery_note_service import build_delivery_note_document_html

        q_html = build_quotation_document_html(
            quotation_name="SAL-QTN-2026-00002",
            customer_info={"customer_name": "Cliente Promo"},
            items=[
                {
                    "item_code": "CON-ARO18",
                    "item_name": "Aro de Luz 18 - RGB",
                    "qty": 1,
                    "price_list_rate": 80.0,
                    "discount_percentage": 50.0,
                    "rate": 40.0,
                    "amount": 40.0,
                },
            ],
            transaction_date="2026-12-11",
            valid_till="2026-12-18",
            subtotal_usd=40.0,
            discount_amount_usd=10.0,
            discount_pct=25.0,
            grand_total_usd=30.0,
            price_list="Promo Diciembre 50% (Cashea)",
        )
        self.assertIn("$80.00</del>", q_html)
        self.assertIn("<strong>$40.00</strong>", q_html)
        self.assertIn("-50%", q_html)
        self.assertIn("Ahorro promo en productos", q_html)

        dn_html = build_delivery_note_document_html(
            customer_info={"customer_name": "Cliente Promo"},
            notes=[
                {
                    "name": "MAT-DN-2026-00500",
                    "posting_date": "2026-12-11",
                    "ve_ne_estado": "Pendiente",
                    "total_to_pay": 30.0,
                    "paid_amount": 0.0,
                    "remaining_amount": 30.0,
                    "discount_amount": 10.0,
                    "items": [
                        {
                            "item_code": "CON-ARO18",
                            "item_name": "Aro de Luz 18 - RGB",
                            "qty": 1,
                            "price_list_rate": 80.0,
                            "discount_percentage": 50.0,
                            "rate": 40.0,
                            "amount": 40.0,
                        }
                    ],
                }
            ],
        )
        self.assertIn("$80.00</del>", dn_html)
        self.assertIn("<strong>$40.00</strong>", dn_html)
        self.assertIn("-50%", dn_html)
        self.assertIn("-$50.00", dn_html)

    def test_is_preventa_price_list(self):
        self.assertTrue(is_preventa_price_list("Preventa VIP 2027"))
        self.assertTrue(is_preventa_price_list("Preventa VIP Volumen 2027"))
        self.assertTrue(is_preventa_price_list("  PREVENTA especial "))
        self.assertFalse(is_preventa_price_list("Mayor"))
        self.assertFalse(is_preventa_price_list(""))
        self.assertFalse(is_preventa_price_list(None))

    def test_evaluate_vip_eligibility_is_always_advisory_only(self):
        ok = evaluate_vip_eligibility(
            last_purchase_date="2026-12-01",
            open_notes_count=0,
            open_balance_usd=0.0,
            reference_date="2026-12-15",
            max_days=30,
        )
        self.assertTrue(ok["eligible"])
        self.assertTrue(ok["advisory_only"])
        self.assertEqual(ok["warnings"], [])
        self.assertEqual(ok["days_since_last_purchase"], 14)

        stale = evaluate_vip_eligibility(
            last_purchase_date="2026-10-01",
            open_notes_count=0,
            open_balance_usd=0.0,
            reference_date="2026-12-15",
            max_days=30,
        )
        self.assertFalse(stale["eligible"])
        self.assertTrue(stale["advisory_only"])
        self.assertEqual(len(stale["warnings"]), 1)

        with_debt = evaluate_vip_eligibility(
            last_purchase_date=None,
            open_notes_count=2,
            open_balance_usd=185.5,
            reference_date="2026-12-15",
            max_days=30,
        )
        self.assertFalse(with_debt["eligible"])
        self.assertTrue(with_debt["advisory_only"])
        self.assertEqual(len(with_debt["warnings"]), 2)
        self.assertEqual(with_debt["open_balance_usd"], 185.5)

    def test_compute_preventa_payment_split_and_quotas(self):
        s0 = compute_preventa_payment_split(1000.0, 40.0, 0.0)
        self.assertEqual(s0["deposit_required_usd"], 400.0)
        self.assertEqual(s0["balance_on_arrival_usd"], 600.0)
        self.assertFalse(s0["is_confirmed"])
        self.assertEqual(s0["deposit_status"], "Pendiente 40%")

        s1 = compute_preventa_payment_split(1000.0, 40.0, 200.0)
        self.assertFalse(s1["is_confirmed"])
        self.assertEqual(s1["deposit_status"], "Abono Parcial")
        self.assertEqual(s1["deposit_remaining_usd"], 200.0)

        s2 = compute_preventa_payment_split(1000.0, 40.0, 400.0)
        self.assertTrue(s2["is_confirmed"])
        self.assertEqual(s2["deposit_status"], "Cupo Confirmado (40% Pagado)")
        self.assertEqual(s2["total_remaining_usd"], 600.0)

        s3 = compute_preventa_payment_split(1000.0, 40.0, 1000.0)
        self.assertTrue(s3["is_confirmed"])
        self.assertEqual(s3["deposit_status"], "Pagado Total")

        summary = summarize_preventa_quotas(
            [
                {
                    "name": "Q-1",
                    "grand_total": 500.0,
                    "deposit_pct": 40.0,
                    "deposit_paid_usd": 200.0,
                    "items": [{"item_code": "PK88", "item_name": "Sendem PK88", "qty": 20}],
                },
                {
                    "name": "Q-2",
                    "grand_total": 250.0,
                    "deposit_pct": 40.0,
                    "deposit_paid_usd": 0.0,
                    "items": [{"item_code": "PK88", "item_name": "Sendem PK88", "qty": 10}],
                },
            ]
        )
        self.assertEqual(summary["total_reservations"], 2)
        self.assertEqual(summary["confirmed_reservations"], 1)
        self.assertEqual(summary["pending_reservations"], 1)
        self.assertEqual(summary["total_deposits_paid_usd"], 200.0)
        self.assertEqual(summary["items"][0]["item_code"], "PK88")
        self.assertEqual(summary["items"][0]["confirmed_qty"], 20.0)
        self.assertEqual(summary["items"][0]["pending_qty"], 10.0)
        self.assertEqual(summary["items"][0]["total_reserved_qty"], 30.0)

    def test_build_quotation_document_html_preventa_vip_hides_bs_and_shows_payment_info(self):
        html = build_quotation_document_html(
            quotation_name="SAL-QTN-2026-00050",
            customer_info={"customer_name": "Tienda VIP Maracay", "rif_cedula": "J-50111222-3"},
            items=[
                {"item_code": "PK88", "item_name": "SENDEM PK88 10000mAh", "qty": 20, "rate": 12.6, "amount": 252.0},
            ],
            transaction_date="2026-12-16",
            valid_till="2026-12-23",
            subtotal_usd=252.0,
            discount_amount_usd=0.0,
            discount_pct=0.0,
            grand_total_usd=252.0,
            bs_rate=55.5,
            price_list="Preventa VIP 2027",
            seller_name="Alexander",
            is_preventa_vip=True,
            deposit_pct=40.0,
            deposit_paid_usd=100.8,
            deposit_payments=[
                {
                    "payment_date": "2026-12-16",
                    "amount_usd": 100.8,
                    "payment_method": "Zelle",
                    "reference": "ZEL-998877",
                }
            ],
            payment_info={
                "zelle_info": "pagos@cima.com",
                "binance_pay_info": "alexandermigueld@gmail.com",
                "notify_whatsapp_number": "+584243472198",
            },
            vip_exception_note="Cliente se compromete a cancelar factura abierta el viernes.",
        )
        self.assertIn("ORDEN DE RESERVA · PREVENTA VIP 2027", html)
        self.assertIn("ANTICIPO 40% PARA BLOQUEAR CUPO HOY", html)
        self.assertIn("$100.80 USD", html)
        self.assertIn("$151.20 USD", html)
        self.assertIn("CUPO CONFIRMADO — ANTICIPO REGISTRADO", html)
        self.assertIn("ZEL-998877", html)
        self.assertIn("pagos@cima.com", html)
        self.assertIn("alexandermigueld@gmail.com", html)
        self.assertIn("Compromiso comercial acordado", html)
        self.assertNotIn("Bs.", html)
        self.assertNotIn("Equivalente aprox.", html)


class _FakeMeta:
    def has_field(self, _name):
        return True


class _FakeQuotationDoc:
    def __init__(self, payload):
        self.name = "SAL-QTN-2026-00099"
        self.doctype = "Quotation"
        self.docstatus = 0
        self.owner = "alex@cima.com"
        self.party_name = payload["party_name"]
        self.customer_name = payload["party_name"]
        self.company = payload["company"]
        self.currency = payload["currency"]
        self.transaction_date = payload["transaction_date"]
        self.valid_till = payload["valid_till"]
        self.selling_price_list = payload.get("selling_price_list")
        self.terms = ""
        self.discount_amount = 0.0
        self.additional_discount_percentage = 0.0
        self.net_total = 0.0
        self.total = 0.0
        self.grand_total = 0.0
        self.meta = _FakeMeta()
        self.flags = types.SimpleNamespace(ignore_permissions=False)
        self.items = []
        for row in payload["items"]:
            rate = float(row.get("rate", 10.0))
            qty = float(row.get("qty", 1.0))
            self.items.append(
                types.SimpleNamespace(
                    item_code=row["item_code"],
                    item_name=row["item_code"],
                    qty=qty,
                    rate=rate,
                    price_list_rate=rate,
                    discount_amount=0.0,
                    discount_percentage=0.0,
                    amount=round(qty * rate, 2),
                    meta=_FakeMeta(),
                )
            )

    def run_method(self, name):
        if name == "calculate_taxes_and_totals":
            total = round(sum(float(i.qty) * float(i.rate) for i in self.items), 2)
            for i in self.items:
                i.amount = round(float(i.qty) * float(i.rate), 2)
            self.total = total
            self.net_total = total
            self.grand_total = round(max(total - float(self.discount_amount or 0.0), 0.0), 2)

    def insert(self, ignore_permissions=False):
        return self

    def submit(self):
        self.docstatus = 1
        return self

    def add_comment(self, *_args, **_kwargs):
        return None


class QuotationApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import cima_ve.api.delivery_notes  # noqa: F401
        import cima_ve.api.quotations  # noqa: F401
        import cima_ve.api.seller_pos  # noqa: F401

    def _make_fake_frappe(self, created_docs):
        fake_frappe = types.ModuleType("frappe")
        fake_frappe.session = types.SimpleNamespace(user="alex@cima.com")
        fake_frappe.PermissionError = PermissionError
        fake_frappe.throw = lambda msg, exc=Exception: (_ for _ in ()).throw(exc(msg))
        fake_frappe.get_roles = lambda _u: ["System Manager"]

        def fake_get_doc(arg, name=None):
            if isinstance(arg, dict):
                doc = _FakeQuotationDoc(arg)
                created_docs[doc.name] = doc
                return doc
            if arg == "Quotation" and name in created_docs:
                return created_docs[name]
            raise KeyError((arg, name))

        fake_frappe.get_doc = fake_get_doc
        fake_frappe.db = types.SimpleNamespace(
            exists=lambda dt, nm: dt == "Quotation" and nm in created_docs,
            get_value=lambda _dt, _nm, _fields=None, as_dict=False: {
                "customer_name": "Holu",
                "tax_id": "J-50000000-1",
                "ve_rif_cedula": "J-50000000-1",
                "email_id": "holu@example.com",
                "mobile_no": "",
                "primary_address": "",
            }
            if as_dict
            else "Holu",
            set_value=lambda dt, nm, vals, update_modified=False: setattr(created_docs[nm], "terms", vals.get("terms", created_docs[nm].terms)),
        )
        fake_utils = types.ModuleType("frappe.utils")
        fake_utils.today = lambda: "2026-12-08"
        fake_utils.add_days = lambda _d, _n: "2026-12-15"
        fake_utils.get_fullname = lambda u: "Alexander Daniel" if u == "alex@cima.com" else u
        fake_frappe.utils = fake_utils
        return fake_frappe, fake_utils

    def test_create_quick_quotation_respects_apply_auto_discount_toggle(self):
        from cima_ve.api.quotations import create_quick_quotation

        created_docs = {}
        fake_frappe, fake_utils = self._make_fake_frappe(created_docs)
        tiers = [
            {"label": "Compra $500 - $1,000", "min_amount": 500, "max_amount": 1000, "discount_percentage": 4.76},
        ]

        with patch.dict(sys.modules, {"frappe": fake_frappe, "frappe.utils": fake_utils}), \
             patch("cima_ve.api.seller_pos._resolve_company_and_currency", return_value=("Cima", "USD")), \
             patch("cima_ve.api.seller_pos._resolve_effective_seller", return_value=("alex@cima.com", "Alexander", "")), \
             patch("cima_ve.api.delivery_notes._get_auto_discount_config", return_value=(True, tiers)), \
             patch("cima_ve.api.delivery_notes._get_exchange_rate_snapshot", return_value={"adjusted_rate": 50.0, "bcv_rate": 50.0}):

            # With apply_auto_discount=0: $700 stays $700 (no >$500 discount!)
            res_no_disc = create_quick_quotation(
                customer="Holu",
                items=[{"item_code": "CAR-TAC40CER", "qty": 100, "rate": 7.0, "is_custom_price": True}],
                price_list="Mayor",
                apply_auto_discount=0,
            )
            self.assertEqual(res_no_disc["discount_amount"], 0.0)
            self.assertEqual(res_no_disc["grand_total"], 700.0)
            self.assertFalse(res_no_disc["apply_auto_discount"])

            # With apply_auto_discount=1: $700 gets 4.76% = $33.32 discount -> $666.68
            res_with_disc = create_quick_quotation(
                customer="Holu",
                items=[{"item_code": "CAR-TAC40CER", "qty": 100, "rate": 7.0, "is_custom_price": True}],
                price_list="Mayor",
                apply_auto_discount=1,
            )
            self.assertEqual(res_with_disc["discount_amount"], 33.32)
            self.assertEqual(res_with_disc["grand_total"], 666.68)
            self.assertTrue(res_with_disc["apply_auto_discount"])

    def test_convert_quotation_forwards_apply_auto_discount_flag(self):
        from cima_ve.api.quotations import convert_quotation_to_delivery_note, create_quick_quotation

        created_docs = {}
        fake_frappe, fake_utils = self._make_fake_frappe(created_docs)
        tiers = [{"label": "Compra $500 - $1,000", "min_amount": 500, "max_amount": 1000, "discount_percentage": 4.76}]
        captured = {}

        def fake_create_dn(**kwargs):
            captured.update(kwargs)
            return {"delivery_note": "MAT-DN-2026-00999", "grand_total": 700.0}

        with patch.dict(sys.modules, {"frappe": fake_frappe, "frappe.utils": fake_utils}), \
             patch("cima_ve.api.seller_pos._resolve_company_and_currency", return_value=("Cima", "USD")), \
             patch("cima_ve.api.seller_pos._resolve_effective_seller", return_value=("alex@cima.com", "Alexander", "")), \
             patch("cima_ve.api.delivery_notes._get_auto_discount_config", return_value=(True, tiers)), \
             patch("cima_ve.api.delivery_notes._get_exchange_rate_snapshot", return_value={"adjusted_rate": 50.0, "bcv_rate": 50.0}), \
             patch("cima_ve.api.delivery_notes.create_quick_delivery_note", side_effect=fake_create_dn):

            q = create_quick_quotation(
                customer="Holu",
                items=[{"item_code": "CAR-TAC40CER", "qty": 100, "rate": 7.0, "is_custom_price": True}],
                price_list="Mayor",
                apply_auto_discount=0,
            )
            conv = convert_quotation_to_delivery_note(
                quotation=q["quotation"],
                fecha_vencimiento="2026-12-20",
                customer_email="holu@example.com",
            )
            self.assertEqual(conv["delivery_note"], "MAT-DN-2026-00999")
            self.assertEqual(captured["apply_auto_discount"], 0)
            self.assertEqual(captured["customer"], "Holu")
            self.assertEqual(captured["items"][0]["rate"], 7.0)

    def test_preventa_vip_quotation_deposit_and_conversion_flow(self):
        from cima_ve.api.quotations import (
            convert_quotation_to_delivery_note,
            create_quick_quotation,
            record_preventa_deposit,
        )

        created_docs = {}
        fake_frappe, fake_utils = self._make_fake_frappe(created_docs)
        captured = {}

        def fake_create_dn(**kwargs):
            captured.update(kwargs)
            return {"delivery_note": "MAT-DN-2026-01050", "grand_total": 500.0}

        with patch.dict(sys.modules, {"frappe": fake_frappe, "frappe.utils": fake_utils}), \
             patch("cima_ve.api.seller_pos._resolve_company_and_currency", return_value=("Cima", "USD")), \
             patch("cima_ve.api.seller_pos._resolve_effective_seller", return_value=("alex@cima.com", "Alexander", "")), \
             patch("cima_ve.api.delivery_notes._get_auto_discount_config", return_value=(False, [])), \
             patch("cima_ve.api.delivery_notes._get_exchange_rate_snapshot", return_value={"adjusted_rate": 55.0, "bcv_rate": 55.0}), \
             patch("cima_ve.api.delivery_notes.create_quick_delivery_note", side_effect=fake_create_dn):

            q = create_quick_quotation(
                customer="Holu",
                items=[{"item_code": "PK88", "qty": 40, "rate": 12.5, "is_custom_price": True}],
                price_list="Preventa VIP 2027",
                apply_auto_discount=0,
                vip_exception_note="Compromiso de pago antes del viernes",
            )
            self.assertTrue(q["is_preventa_vip"])
            self.assertEqual(q["grand_total"], 500.0)
            self.assertEqual(q["deposit_required_usd"], 200.0)
            self.assertEqual(q["balance_on_arrival_usd"], 300.0)
            self.assertEqual(q["deposit_status"], "Pendiente 40%")
            self.assertNotIn("Bs.", q["html"])
            self.assertIn("Compromiso de pago antes del viernes", q["html"])

            with self.assertRaises(Exception):
                record_preventa_deposit(
                    quotation=q["quotation"],
                    amount_usd=200.0,
                    payment_method="Pago Móvil",
                )

            dep = record_preventa_deposit(
                quotation=q["quotation"],
                amount_usd=200.0,
                payment_method="Zelle",
                reference="ZELLE-12345",
            )
            self.assertTrue(dep["ok"])
            self.assertTrue(dep["is_confirmed"])
            self.assertEqual(dep["deposit_paid_usd"], 200.0)
            self.assertEqual(dep["total_remaining_usd"], 300.0)
            self.assertIn("CUPO CONFIRMADO", dep["html"])
            self.assertIn("ZELLE-12345", dep["html"])

            conv = convert_quotation_to_delivery_note(
                quotation=q["quotation"],
                fecha_vencimiento="2026-12-25",
                customer_email="holu@example.com",
            )
            self.assertEqual(conv["delivery_note"], "MAT-DN-2026-01050")
            self.assertIn("PREVENTA VIP", captured["notes"])
            self.assertIn("$200.00 USD", captured["notes"])
            self.assertIn("$300.00 USD", captured["notes"])


class QuotationFrontendWiringTests(unittest.TestCase):
    def test_venta_rapida_js_contains_quotation_and_auto_discount_controls(self):
        js = (REPO_ROOT / "cima_ve/cima_ve/page/venta_rapida/venta_rapida.js").read_text(encoding="utf-8")
        for token in (
            "cima-btn-quote",
            "cima-apply-auto-discount",
            "cima-view-quotations",
            "tab-quotations",
            "cima_ve.api.quotations.create_quick_quotation",
            "cima_ve.api.quotations.get_quick_quotations",
            "cima_ve.api.quotations.convert_quotation_to_delivery_note",
            "cima_ve.api.quotations.cancel_quick_quotation",
            "apply_auto_discount",
            "cima-enable-preventa-vip",
            "cima-vip-eligibility-box",
            "cima-vip-exception-note",
            "cima_ve.api.quotations.check_preventa_vip_eligibility",
            "cima_ve.api.quotations.record_preventa_deposit",
            "cima_ve.api.quotations.get_preventa_reserved_quotas",
            "open-preventa-quotas",
        ):
            self.assertIn(token, js, f"Missing expected quotation/discount token in venta_rapida.js: {token}")

    def test_custom_price_freezes_parent_ignore_pricing_rule(self):
        from cima_ve.api.quotations import create_quick_quotation

        created_docs = {}
        fake_frappe, fake_utils = QuotationApiTests()._make_fake_frappe(created_docs)

        with patch.dict(sys.modules, {"frappe": fake_frappe, "frappe.utils": fake_utils}), \
             patch("cima_ve.api.seller_pos._resolve_company_and_currency", return_value=("Cima", "USD")), \
             patch("cima_ve.api.seller_pos._resolve_effective_seller", return_value=("valeria0205sz@gmail.com", "Daniela", "")), \
             patch("cima_ve.api.delivery_notes._get_auto_discount_config", return_value=(False, [])), \
             patch("cima_ve.api.delivery_notes._get_exchange_rate_snapshot", return_value={"adjusted_rate": 1100.0, "bcv_rate": 950.0}):

            q = create_quick_quotation(
                customer="Anyelis colmenares",
                items=[{"item_code": "JUG-ALAS1", "qty": 2, "rate": 25.0, "is_custom_price": True}],
                price_list="Promo Diciembre 50% (Cashea)",
                apply_auto_discount=0,
            )
            doc = created_docs[q["quotation"]]
            self.assertEqual(doc.ignore_pricing_rule, 1)
            self.assertEqual(doc.items[0].rate, 25.0)
            self.assertEqual(doc.items[0].discount_percentage, 0.0)
            self.assertEqual(doc.grand_total, 50.0)

        dn_py = (REPO_ROOT / "cima_ve/api/delivery_notes.py").read_text(encoding="utf-8")
        self.assertIn("doc.ignore_pricing_rule = 1", dn_py)
        self.assertIn('item_doc.pricing_rules = ""', dn_py)


if __name__ == "__main__":
    unittest.main()
