import json
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

from cima_ve.services.commissions_service import classify_commission_notes
from cima_ve.services.delivery_note_service import (
    allocate_amount_by_shares,
    get_note_seller_shares,
    summarize_delivery_notes,
    summarize_seller_commissions,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


class SharedSalesServiceTests(unittest.TestCase):
    def test_get_note_seller_shares_single_and_shared(self):
        single = get_note_seller_shares(
            {"seller_user": "camila@cima.com", "seller_name": "Camila Marcano"}
        )
        self.assertEqual(len(single), 1)
        self.assertEqual(single[0]["share_pct"], 100.0)
        self.assertFalse(single[0]["is_shared"])

        shared_50 = get_note_seller_shares(
            {
                "seller_user": "camila@cima.com",
                "seller_name": "Camila Marcano",
                "co_seller_user": "daniela@cima.com",
                "co_seller_name": "Daniela Sánchez",
                "ve_vendedor_pct": 50,
            }
        )
        self.assertEqual(len(shared_50), 2)
        self.assertEqual(shared_50[0]["share_pct"], 50.0)
        self.assertEqual(shared_50[1]["share_pct"], 50.0)
        self.assertEqual(shared_50[0]["partner_name"], "Daniela Sánchez")
        self.assertEqual(shared_50[1]["partner_name"], "Camila Marcano")

        shared_60 = get_note_seller_shares(
            {
                "seller_user": "camila@cima.com",
                "seller_name": "Camila Marcano",
                "co_seller_user": "daniela@cima.com",
                "co_seller_name": "Daniela Sánchez",
                "ve_vendedor_pct": 60,
            }
        )
        self.assertEqual(shared_60[0]["share_pct"], 60.0)
        self.assertEqual(shared_60[1]["share_pct"], 40.0)

    def test_allocate_amount_by_shares_preserves_exact_cents(self):
        shares = [
            {"seller_user": "a", "share_pct": 50.0},
            {"seller_user": "b", "share_pct": 50.0},
        ]
        parts = allocate_amount_by_shares(10.01, shares)
        self.assertEqual(parts, [5.01, 5.0])
        self.assertEqual(round(sum(parts), 2), 10.01)

    def test_summarize_seller_commissions_splits_shared_note_50_50(self):
        note = {
            "name": "MAT-DN-2026-00100",
            "docstatus": 1,
            "ve_ne_estado": "Pagada",
            "ve_ne_metodo_pago": "Efectivo USD",
            "seller_user": "camila@cima.com",
            "seller_name": "Camila Marcano",
            "co_seller_user": "daniela@cima.com",
            "co_seller_name": "Daniela Sánchez",
            "ve_vendedor_pct": 50,
            "net_total": 200.0,
            "grand_total": 200.0,
            "ve_ne_monto_total": 200.0,
            "ve_ne_monto_pagado": 200.0,
            "cost_total": 120.0,
            "margin_amount": 80.0,
            "commission_amount": 20.0,
            "ve_ne_comision_monto": 20.0,
            "ve_ne_comision_opcion": "Meta Ads / TikTok",
        }
        summarized = summarize_delivery_notes([note])
        self.assertTrue(summarized["notes"][0]["is_shared_sale"])
        self.assertEqual(summarized["notes"][0]["seller_share_pct"], 50.0)
        self.assertEqual(summarized["notes"][0]["co_seller_share_pct"], 50.0)

        by_seller = summarize_seller_commissions([note], current_bs_rate=50.0)
        self.assertEqual(len(by_seller), 2)
        for row in by_seller:
            self.assertEqual(row["sales_total"], 100.0)
            self.assertEqual(row["commission_total"], 10.0)
            self.assertEqual(row["paid_commission"], 10.0)
            self.assertEqual(row["commission_usd"], 10.0)

    def test_classify_commission_notes_settles_each_co_seller_independently(self):
        shared_paid = {
            "name": "MAT-DN-2026-00200",
            "docstatus": 1,
            "posting_date": "2026-12-09",
            "ve_ne_fecha_resolucion": "2026-12-09 15:00:00",
            "ve_ne_estado": "Pagada",
            "ve_ne_metodo_pago": "Zelle",
            "ve_ne_comprobante_url": "/files/capture.png",
            "customer": "Cliente TikTok",
            "customer_name": "Cliente TikTok",
            "seller_user": "camila@cima.com",
            "seller_name": "Camila Marcano",
            "co_seller_user": "daniela@cima.com",
            "co_seller_name": "Daniela Sánchez",
            "ve_vendedor_pct": 50,
            "net_total": 300.0,
            "grand_total": 300.0,
            "ve_ne_monto_total": 300.0,
            "ve_ne_monto_pagado": 300.0,
            "commission_amount": 30.0,
            "ve_ne_comision_monto": 30.0,
            "ve_ne_comision_opcion": "TikTok",
        }

        # Before either is paid: both girls see $15 each
        res_both = classify_commission_notes([shared_paid], set(), [], fallback_bs_rate=50.0, bcv_rate=50.0)
        self.assertEqual(len(res_both["payable_by_seller"]), 2)
        amounts = {b["seller_user"]: b["gross_commission_usd"] for b in res_both["payable_by_seller"]}
        self.assertEqual(amounts, {"camila@cima.com": 15.0, "daniela@cima.com": 15.0})
        for b in res_both["payable_by_seller"]:
            self.assertTrue(b["notes"][0]["is_shared_sale"])
            self.assertEqual(b["notes"][0]["share_pct"], 50.0)

        # After settling ONLY Camila's half: Daniela STILL has her $15 payable!
        settled_camila = {("MAT-DN-2026-00200", "camila@cima.com")}
        res_after_camila = classify_commission_notes(
            [shared_paid], settled_camila, [], fallback_bs_rate=50.0, bcv_rate=50.0
        )
        self.assertEqual(len(res_after_camila["payable_by_seller"]), 1)
        self.assertEqual(res_after_camila["payable_by_seller"][0]["seller_user"], "daniela@cima.com")
        self.assertEqual(res_after_camila["payable_by_seller"][0]["gross_commission_usd"], 15.0)

        # After settling BOTH: 0 payable
        settled_both = {
            ("MAT-DN-2026-00200", "camila@cima.com"),
            ("MAT-DN-2026-00200", "daniela@cima.com"),
        }
        res_done = classify_commission_notes([shared_paid], settled_both, [], fallback_bs_rate=50.0, bcv_rate=50.0)
        self.assertEqual(res_done["payable_by_seller"], [])

        # Seller filter isolates single bucket cleanly
        res_only_daniela = classify_commission_notes(
            [shared_paid], set(), [], fallback_bs_rate=50.0, bcv_rate=50.0, seller_filter="daniela@cima.com"
        )
        self.assertEqual(len(res_only_daniela["payable_by_seller"]), 1)
        self.assertEqual(res_only_daniela["payable_by_seller"][0]["seller_user"], "daniela@cima.com")


class SharedSalesPermissionsTests(unittest.TestCase):
    def test_both_primary_and_co_seller_have_permission(self):
        from cima_ve.overrides.delivery_note_permissions import has_permission

        fake_frappe = types.ModuleType("frappe")
        fake_frappe.session = types.SimpleNamespace(user="daniela@cima.com")
        fake_frappe.get_roles = lambda _u: ["Sales User"]

        dn = types.SimpleNamespace(
            owner="camila@cima.com",
            ve_vendedor_usuario="camila@cima.com",
            ve_co_vendedor_usuario="daniela@cima.com",
        )
        with patch.dict(sys.modules, {"frappe": fake_frappe}):
            self.assertTrue(has_permission(dn, ptype="read", user="camila@cima.com"))
            self.assertTrue(has_permission(dn, ptype="read", user="daniela@cima.com"))
            self.assertFalse(has_permission(dn, ptype="read", user="otro@cima.com"))


class SharedSalesWiringTests(unittest.TestCase):
    def test_custom_fields_include_shared_seller_columns(self):
        fields = json.loads((REPO_ROOT / "cima_ve/fixtures/custom_field.json").read_text(encoding="utf-8"))
        names = {f["name"] for f in fields}
        for req in (
            "Delivery Note-ve_co_vendedor_usuario",
            "Delivery Note-ve_co_vendedor_nombre",
            "Delivery Note-ve_vendedor_pct",
        ):
            self.assertIn(req, names)

    def test_frontend_pages_wire_shared_seller_controls(self):
        vr = (REPO_ROOT / "cima_ve/cima_ve/page/venta_rapida/venta_rapida.js").read_text(encoding="utf-8")
        for tok in ("cima-enable-shared-sale", "cima-co-seller-select", "cima-primary-seller-pct", "co_seller_user", "primary_seller_pct"):
            self.assertIn(tok, vr)

        ne = (REPO_ROOT / "cima_ve/cima_ve/page/notas_entrega/notas_entrega.js").read_text(encoding="utf-8")
        for tok in ("data-share-dn", "openShareSellersDialog", "update_delivery_note_sellers", "is_shared_sale"):
            self.assertIn(tok, ne)

        com = (REPO_ROOT / "cima_ve/cima_ve/page/comisiones_cima/comisiones_cima.js").read_text(encoding="utf-8")
        for tok in ("is_shared_sale", "partner_seller_name", "share_pct"):
            self.assertIn(tok, com)


if __name__ == "__main__":
    unittest.main()
