from __future__ import annotations

import json
from pathlib import Path
import unittest

from cima_ve.services.reconciliation_service import (
    DESTINATION_BANKS,
    build_reconciliation_csv,
    build_reconciliation_pdf_html,
    normalize_destination_bank,
    parse_capture_ocr_response,
    parse_flexible_amount,
    suggest_destination_bank,
    summarize_reconciliation_receipts,
)


class TestReconciliationService(unittest.TestCase):
    def test_destination_banks_include_all_cima_accounts(self) -> None:
        expected = {
            "Banfanb",
            "Bancamiga",
            "BNC",
            "Punto de Venta",
            "Zelle",
            "Binance USDT",
            "Mercantil Panamá",
            "Zinli",
            "PayPal",
            "Cashea",
            "Efectivo USD",
            "Efectivo Bs",
        }
        self.assertTrue(expected.issubset(set(DESTINATION_BANKS)))

    def test_normalize_and_suggest_destination_bank(self) -> None:
        self.assertEqual(normalize_destination_bank("banco de la fuerza armada"), "Banfanb")
        self.assertEqual(normalize_destination_bank("bancamiga"), "Bancamiga")
        self.assertEqual(normalize_destination_bank("Banco Nacional de Crédito"), "BNC")
        self.assertEqual(normalize_destination_bank("punto de venta"), "Punto de Venta")
        self.assertEqual(normalize_destination_bank("Mercantil Panama"), "Mercantil Panamá")
        self.assertEqual(normalize_destination_bank("mony"), "Mercantil Panamá")
        self.assertEqual(normalize_destination_bank("zinli"), "Zinli")
        self.assertEqual(normalize_destination_bank("paypal"), "PayPal")
        self.assertEqual(normalize_destination_bank("usdt"), "Binance USDT")
        self.assertEqual(normalize_destination_bank("", "Zelle"), "Zelle")
        self.assertEqual(suggest_destination_bank("Binance Pay"), "Binance USDT")

    def test_parse_flexible_amount(self) -> None:
        self.assertEqual(parse_flexible_amount("15.420,50"), 15420.5)
        self.assertEqual(parse_flexible_amount("Bs. 15.420,50"), 15420.5)
        self.assertEqual(parse_flexible_amount("15,420.50"), 15420.5)
        self.assertEqual(parse_flexible_amount("$45.50"), 45.5)
        self.assertEqual(parse_flexible_amount("45,5"), 45.5)
        self.assertEqual(parse_flexible_amount(120), 120.0)
        self.assertEqual(parse_flexible_amount(""), 0.0)

    def test_parse_capture_ocr_response_valid_and_fenced(self) -> None:
        fenced = """Aquí tienes los datos extraídos:
```json
{
  "receipt_date": "01/12/2026",
  "sender_bank": "Banesco",
  "destination_bank": "Banco Nacional de Credito",
  "reference": "0012 3456 789",
  "amount_original": "15.420,50",
  "currency_original": "Bs.",
  "confidence": "high",
  "notes": "Captura nítida"
}
```"""
        parsed = parse_capture_ocr_response(fenced)
        self.assertEqual(parsed["receipt_date"], "2026-12-01")
        self.assertEqual(parsed["sender_bank"], "Banesco")
        self.assertEqual(parsed["destination_bank"], "BNC")
        self.assertEqual(parsed["reference"], "00123456789")
        self.assertEqual(parsed["amount_original"], 15420.5)
        self.assertEqual(parsed["currency_original"], "VES")
        self.assertEqual(parsed["confidence"], "high")

    def test_parse_capture_ocr_response_invalid_fallback(self) -> None:
        parsed = parse_capture_ocr_response("imagen ilegible")
        self.assertEqual(parsed["confidence"], "low")
        self.assertEqual(parsed["reference"], "")
        self.assertEqual(parsed["amount_original"], 0.0)

    def test_summarize_groups_by_bank_and_flags_duplicate_references(self) -> None:
        receipts = [
            {
                "name": "ING-2026-00001",
                "status": "Activo",
                "destination_bank": "Banfanb",
                "sender_bank": "Banesco",
                "payment_method": "Pago Móvil / Bs",
                "reference": "99887766",
                "receipt_date": "2026-12-01",
                "registered_at": "2026-12-01 10:00:00",
                "amount_usd": 100.0,
                "amount_original": 5500.0,
                "currency_original": "VES",
                "reconciled": 1,
                "customer_name": "Cliente A",
                "seller_name": "Daniela",
                "delivery_notes_summary": "MAT-DN-2026-00001, MAT-DN-2026-00002",
            },
            {
                "name": "ING-2026-00002",
                "status": "Activo",
                "destination_bank": "Bancamiga",
                "sender_bank": "BDV",
                "payment_method": "Pago Móvil / Bs",
                "reference": "99887766",
                "receipt_date": "2026-12-01",
                "registered_at": "2026-12-01 11:00:00",
                "amount_usd": 50.0,
                "amount_original": 2750.0,
                "currency_original": "VES",
                "reconciled": 0,
                "customer_name": "Cliente B",
                "seller_name": "Genesis",
                "delivery_notes_summary": "MAT-DN-2026-00003",
            },
            {
                "name": "ING-2026-00003",
                "status": "Activo",
                "destination_bank": "Zelle",
                "sender_bank": "Chase",
                "payment_method": "Zelle",
                "reference": "ZEL-123",
                "receipt_date": "2026-12-01",
                "registered_at": "2026-12-01 12:00:00",
                "amount_usd": 200.0,
                "amount_original": 200.0,
                "currency_original": "USD",
                "reconciled": 0,
                "customer_name": "Cliente C",
                "seller_name": "Luis",
                "delivery_notes_summary": "MAT-DN-2026-00004",
            },
            {
                "name": "ING-2026-00004",
                "status": "Anulado",
                "destination_bank": "Zelle",
                "reference": "ZEL-123",
                "amount_usd": 999.0,
            },
        ]
        summary = summarize_reconciliation_receipts(receipts)
        self.assertEqual(summary["totals"]["total_count"], 3)
        self.assertEqual(summary["totals"]["reconciled_count"], 1)
        self.assertEqual(summary["totals"]["pending_count"], 2)
        self.assertEqual(summary["totals"]["duplicate_count"], 2)
        self.assertEqual(summary["totals"]["total_usd"], 350.0)
        self.assertEqual(summary["totals"]["total_ves"], 8250.0)
        self.assertEqual([b["destination_bank"] for b in summary["by_bank"]], ["Banfanb", "Bancamiga", "Zelle"])

        html_out = build_reconciliation_pdf_html(summary, date_from="2026-12-01", date_to="2026-12-07")
        self.assertIn("Hoja de Conciliación Bancaria", html_out)
        self.assertIn("Banfanb", html_out)
        self.assertIn("[DUP]", html_out)

        csv_out = build_reconciliation_csv(summary["receipts"])
        self.assertIn("Banco Receptor", csv_out)
        self.assertIn("ING-2026-00001", csv_out)
        self.assertIn("99887766", csv_out)

    def test_doctype_page_and_ui_wiring(self) -> None:
        root = Path(__file__).resolve().parents[1]
        dt_json = json.loads(
            (root / "cima_ve" / "cima_ve" / "doctype" / "cima_payment_receipt" / "cima_payment_receipt.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(dt_json["name"], "Cima Payment Receipt")
        fieldnames = {f["fieldname"] for f in dt_json["fields"]}
        self.assertTrue(
            {"destination_bank", "sender_bank", "receipt_date", "registered_at", "reference", "reconciled", "seller_verified", "ai_extracted"}.issubset(
                fieldnames
            )
        )

        page_json = json.loads(
            (root / "cima_ve" / "cima_ve" / "page" / "conciliacion_bancos" / "conciliacion_bancos.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(page_json["page_name"], "conciliacion-bancos")
        self.assertIn("Accounts Manager", [r["role"] for r in page_json["roles"]])

        ne_js = (root / "cima_ve" / "cima_ve" / "page" / "notas_entrega" / "notas_entrega.js").read_text(encoding="utf-8")
        self.assertIn("extract_payment_capture", ne_js)
        self.assertIn("ne-seller-verified", ne_js)
        self.assertIn("check_duplicate_reference", ne_js)
        self.assertIn("ne-attach-verified", ne_js)

        rec_js = (root / "cima_ve" / "cima_ve" / "page" / "conciliacion_bancos" / "conciliacion_bancos.js").read_text(
            encoding="utf-8"
        )
        self.assertIn("get_reconciliation_dashboard", rec_js)
        self.assertIn("toggle_receipt_reconciled", rec_js)
        self.assertIn("download_reconciliation_pdf", rec_js)
        self.assertIn("download_reconciliation_csv", rec_js)


if __name__ == "__main__":
    unittest.main()
