from __future__ import annotations

import pathlib
import sys
import types
import unittest
from unittest.mock import patch

from cima_ve.services.delivery_note_service import (
    build_cashea_financed_reference,
    compute_cashea_payment_split,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _make_fake_frappe():
    fake_frappe = types.ModuleType("frappe")

    class _FakePermissionError(Exception):
        pass

    def _throw(msg, exc=None):
        raise (exc(msg) if exc else RuntimeError(msg))

    fake_frappe.PermissionError = _FakePermissionError
    fake_frappe.throw = _throw
    fake_frappe.session = types.SimpleNamespace(user="valeria0205sz@gmail.com")
    fake_frappe.get_roles = lambda user: ["Sales User"]
    return fake_frappe


class CasheaSplitPaymentTests(unittest.TestCase):
    def test_compute_cashea_split_default_40pct(self):
        res = compute_cashea_payment_split(82.0)
        self.assertEqual(res["total_usd"], 82.0)
        self.assertEqual(res["initial_usd"], 32.8)
        self.assertEqual(res["financed_usd"], 49.2)
        self.assertEqual(res["initial_pct"], 40.0)
        self.assertEqual(res["financed_pct"], 60.0)
        self.assertEqual(round(res["initial_usd"] + res["financed_usd"], 2), 82.0)

    def test_compute_cashea_split_explicit_initial_and_rounding(self):
        res = compute_cashea_payment_split(25.0, initial_usd=10.0)
        self.assertEqual(res["initial_usd"], 10.0)
        self.assertEqual(res["financed_usd"], 15.0)
        self.assertEqual(res["initial_pct"], 40.0)

        odd = compute_cashea_payment_split(33.33, initial_pct=40.0)
        self.assertEqual(round(odd["initial_usd"] + odd["financed_usd"], 2), 33.33)

    def test_compute_cashea_split_validation_errors(self):
        for kwargs in (
            {"total_usd": 0},
            {"total_usd": 82.0, "initial_usd": 0},
            {"total_usd": 82.0, "initial_usd": 82.0},
            {"total_usd": 82.0, "initial_usd": 90.0},
            {"total_usd": 82.0, "initial_pct": 100.0},
        ):
            with self.assertRaises(ValueError):
                compute_cashea_payment_split(**kwargs)

    def test_build_cashea_financed_reference(self):
        self.assertEqual(build_cashea_financed_reference("9459", ""), "9459-CASHEA")
        self.assertEqual(build_cashea_financed_reference("9459-CASHEA", ""), "9459-CASHEA")
        self.assertEqual(build_cashea_financed_reference("9459", "CSH-7788"), "CSH-7788")
        self.assertEqual(build_cashea_financed_reference("", ""), "CASHEA-FINANCIADO")

    def test_register_cashea_split_payment_two_legs(self):
        fake_frappe = _make_fake_frappe()
        from cima_ve.api import delivery_notes as dn_api

        calls = []

        def fake_register(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return {
                    "ok": True,
                    "customer": kwargs["customer"],
                    "payment_receipt": "ING-2027-00010",
                    "payment_amount": kwargs["paid_amount"],
                    "total_pending_before": 82.0,
                    "total_pending_after": 49.2,
                    "allocations": [{"delivery_note": "MAT-DN-2027-00001", "allocated_amount": 32.8}],
                    "results": [{"ve_ne_estado": "Pago Parcial"}],
                }
            return {
                "ok": True,
                "customer": kwargs["customer"],
                "payment_receipt": "ING-2027-00011",
                "payment_amount": kwargs["paid_amount"],
                "total_pending_before": 49.2,
                "total_pending_after": 0.0,
                "allocations": [{"delivery_note": "MAT-DN-2027-00001", "allocated_amount": 49.2}],
                "results": [{"ve_ne_estado": "Pagada"}],
            }

        pending_stub = [
            {"name": "MAT-DN-2027-00001", "posting_date": "2027-01-02", "remaining_amount": 82.0}
        ]
        with patch.dict(sys.modules, {"frappe": fake_frappe}), patch.object(
            dn_api, "_get_client_pending_notes", return_value=pending_stub
        ), patch.object(dn_api, "register_client_payment", side_effect=fake_register):
            res = dn_api.register_cashea_split_payment(
                customer="Owen",
                total_amount=82.0,
                initial_amount=32.8,
                initial_method="Pago Móvil",
                initial_destination_bank="Banfanb",
                reference="9459",
                screenshot_url="/private/files/capture_owen.jpg",
                receipt_date="2027-01-02",
                amount_original=36621.2,
                currency_original="VES",
                seller_verified=1,
            )

        self.assertTrue(res["ok"])
        self.assertTrue(res["split"])
        self.assertEqual(res["payment_amount"], 82.0)
        self.assertEqual(res["initial_amount"], 32.8)
        self.assertEqual(res["financed_amount"], 49.2)
        self.assertEqual(res["total_pending_after"], 0.0)
        self.assertEqual(res["payment_receipts"], ["ING-2027-00010", "ING-2027-00011"])
        self.assertEqual(len(calls), 2)

        self.assertEqual(calls[0]["payment_method"], "Pago Móvil")
        self.assertEqual(calls[0]["destination_bank"], "Banfanb")
        self.assertEqual(calls[0]["paid_amount"], 32.8)
        self.assertEqual(calls[0]["reference"], "9459")
        self.assertEqual(calls[0]["amount_original"], 36621.2)
        self.assertEqual(calls[0]["currency_original"], "VES")

        self.assertEqual(calls[1]["payment_method"], "Cashea")
        self.assertEqual(calls[1]["destination_bank"], "Cashea")
        self.assertEqual(calls[1]["paid_amount"], 49.2)
        self.assertEqual(calls[1]["reference"], "9459-CASHEA")
        self.assertEqual(calls[1]["amount_original"], 49.2)
        self.assertEqual(calls[1]["currency_original"], "USD")

    def test_register_cashea_split_validates_total_before_applying(self):
        fake_frappe = _make_fake_frappe()
        from cima_ve.api import delivery_notes as dn_api

        pending_stub = [
            {"name": "MAT-DN-2027-00001", "posting_date": "2027-01-02", "remaining_amount": 50.0}
        ]
        with patch.dict(sys.modules, {"frappe": fake_frappe}), patch.object(
            dn_api, "_get_client_pending_notes", return_value=pending_stub
        ), patch.object(dn_api, "register_client_payment") as mock_reg:
            with self.assertRaises(RuntimeError):
                dn_api.register_cashea_split_payment(
                    customer="Owen",
                    total_amount=82.0,
                    initial_amount=32.8,
                    initial_method="Pago Móvil",
                    initial_destination_bank="Banfanb",
                    reference="9459",
                    screenshot_url="/private/files/capture.jpg",
                )
            mock_reg.assert_not_called()

    def test_register_cashea_split_cash_initial_and_single_cashea_fallback(self):
        fake_frappe = _make_fake_frappe()
        from cima_ve.api import delivery_notes as dn_api

        calls = []

        def fake_register(**kwargs):
            calls.append(kwargs)
            return {
                "ok": True,
                "customer": kwargs["customer"],
                "payment_receipt": f"ING-{len(calls)}",
                "payment_amount": kwargs["paid_amount"],
                "total_pending_before": 100.0,
                "total_pending_after": 0.0,
                "allocations": [{"delivery_note": "DN-1", "allocated_amount": kwargs["paid_amount"]}],
                "results": [],
            }

        pending_stub = [{"name": "DN-1", "posting_date": "2027-01-02", "remaining_amount": 100.0}]
        with patch.dict(sys.modules, {"frappe": fake_frappe}), patch.object(
            dn_api, "_get_client_pending_notes", return_value=pending_stub
        ), patch.object(dn_api, "register_client_payment", side_effect=fake_register):
            res_cash = dn_api.register_cashea_split_payment(
                customer="Cliente Cash",
                total_amount=100.0,
                initial_amount=40.0,
                initial_method="Efectivo USD",
                initial_destination_bank="Efectivo USD",
                cashea_reference="CSH-001",
                screenshot_url="/private/files/cashea_order.jpg",
            )
        self.assertTrue(res_cash["split"])
        self.assertEqual(calls[0]["reference"], "")
        self.assertEqual(calls[1]["reference"], "CSH-001")

        calls.clear()
        with patch.dict(sys.modules, {"frappe": fake_frappe}), patch.object(
            dn_api, "register_client_payment", side_effect=fake_register
        ):
            res_single = dn_api.register_cashea_split_payment(
                customer="Cliente Full",
                total_amount=100.0,
                initial_method="Cashea",
                reference="CSH-FULL",
                screenshot_url="/private/files/cashea_order.jpg",
            )
        self.assertFalse(res_single["split"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["payment_method"], "Cashea")
        self.assertEqual(calls[0]["paid_amount"], 100.0)

    def test_notas_entrega_js_contains_cashea_split_ui(self):
        js_text = (
            REPO_ROOT / "cima_ve" / "cima_ve" / "page" / "notas_entrega" / "notas_entrega.js"
        ).read_text(encoding="utf-8")
        self.assertIn("register_cashea_split_payment", js_text)
        self.assertIn("cashea_split_enabled", js_text)
        self.assertIn("cashea_initial_method", js_text)
        self.assertIn("cashea_initial_amount", js_text)


if __name__ == "__main__":
    unittest.main()
