from __future__ import annotations

import json
import pathlib
import unittest

from cima_ve.services.commissions_service import (
    PAYOUT_TYPE_ADVANCE,
    PAYOUT_TYPE_SETTLEMENT,
    build_commission_receipt_html,
    classify_commission_notes,
    compute_payout_settlement,
    extract_note_paid_date,
    note_has_client_proof,
    resolve_commission_accounts,
    summarize_payout_history,
)


class CommissionsServiceTests(unittest.TestCase):
    def test_classify_notes_by_real_paid_date_anti_double_pay_and_future_partial_ceiling(self) -> None:
        notes = [
            # Emitted Nov 18, paid Nov 27 -> inside week Nov 24..Nov 30 by paid_date!
            {
                "name": "DN-PAID-1",
                "docstatus": 1,
                "ve_ne_estado": "Pagada",
                "posting_date": "2026-11-18",
                "ve_ne_fecha_resolucion": "2026-11-27 14:10:00",
                "seller_user": "daniela@cima.ve",
                "seller_name": "Daniela",
                "customer_name": "Cliente A",
                "grand_total": 500.0,
                "net_total": 500.0,
                "commission_amount": 50.0,
                "commission_option": "Mayor 10%",
                "ve_ne_metodo_pago": "Zelle",
                "ve_ne_comprobante_url": "/private/files/cap1.png",
            },
            # Paid Nov 20 (prior week), NOT settled yet -> carried over when include_prior_unsettled=True
            {
                "name": "DN-PRIOR-UNSETTLED",
                "docstatus": 1,
                "ve_ne_estado": "Pagada",
                "posting_date": "2026-11-15",
                "ve_ne_fecha_resolucion": "2026-11-20 10:00:00",
                "seller_user": "daniela@cima.ve",
                "seller_name": "Daniela",
                "customer_name": "Cliente B",
                "grand_total": 300.0,
                "net_total": 300.0,
                "commission_amount": 30.0,
                "commission_option": "Mayor 10%",
                "ve_ne_metodo_pago": "Pago Móvil / Bs",
                "ve_ne_comprobante_url": "",
            },
            # Already liquidated in an earlier payout -> MUST be excluded!
            {
                "name": "DN-ALREADY-PAID-COMM",
                "docstatus": 1,
                "ve_ne_estado": "Pagada",
                "posting_date": "2026-11-25",
                "ve_ne_fecha_resolucion": "2026-11-26 11:00:00",
                "seller_user": "daniela@cima.ve",
                "seller_name": "Daniela",
                "customer_name": "Cliente C",
                "grand_total": 200.0,
                "net_total": 200.0,
                "commission_amount": 20.0,
                "commission_option": "Mayor 10%",
                "ve_ne_metodo_pago": "Efectivo USD",
            },
            # Partial payment: client paid 50% ($100 of $200) -> goes to future, ceiling = $10
            {
                "name": "DN-PARTIAL",
                "docstatus": 1,
                "ve_ne_estado": "Pago Parcial",
                "posting_date": "2026-11-28",
                "seller_user": "daniela@cima.ve",
                "seller_name": "Daniela",
                "customer_name": "Cliente D",
                "grand_total": 200.0,
                "ve_ne_monto_total": 200.0,
                "ve_ne_monto_pagado": 100.0,
                "ve_ne_saldo_pendiente": 100.0,
                "commission_amount": 20.0,
                "commission_option": "Mayor 10%",
            },
        ]
        open_advances = [
            {"name": "CIMA-COM-2026-00001", "seller_user": "daniela@cima.ve", "status": "Pagada", "advance_remaining_usd": 15.0}
        ]

        res = classify_commission_notes(
            notes,
            settled_dn_names={"DN-ALREADY-PAID-COMM"},
            open_advances=open_advances,
            from_date="2026-11-24",
            to_date="2026-11-30",
            include_prior_unsettled=True,
            fallback_bs_rate=60.0,
        )

        self.assertEqual(extract_note_paid_date(notes[0]), "2026-11-27")
        self.assertTrue(note_has_client_proof(notes[0]))
        self.assertFalse(note_has_client_proof(notes[1]))
        self.assertTrue(note_has_client_proof(notes[2]))  # Efectivo USD

        self.assertEqual(len(res["payable_by_seller"]), 1)
        dan = res["payable_by_seller"][0]
        self.assertEqual([n["delivery_note"] for n in dan["notes"]], ["DN-PRIOR-UNSETTLED", "DN-PAID-1"])
        self.assertEqual(dan["gross_commission_usd"], 80.0)
        self.assertEqual(dan["open_advances_usd"], 15.0)
        self.assertEqual(dan["suggested_net_usd"], 65.0)
        self.assertEqual(dan["missing_proof_count"], 1)

        self.assertEqual(len(res["future_by_seller"]), 1)
        fut = res["future_by_seller"][0]
        self.assertEqual(fut["future_commission_usd"], 20.0)
        self.assertEqual(fut["partial_advance_ceiling_usd"], 10.0)
        self.assertEqual(fut["open_advances_usd"], 15.0)

    def test_compute_payout_settlement_deducts_advances_fifo_and_validates(self) -> None:
        selected = [
            {"delivery_note": "DN-1", "commission_usd_total": 50.0, "commission_usd_part": 50.0, "commission_bs_usd_equiv": 0.0, "commission_bs_amount": 0.0},
            {"delivery_note": "DN-2", "commission_usd_total": 30.0, "commission_usd_part": 0.0, "commission_bs_usd_equiv": 30.0, "commission_bs_amount": 1800.0},
        ]
        advances = [
            {"name": "ADV-1", "payout_date": "2026-11-25", "status": "Pagada", "advance_remaining_usd": 12.0},
            {"name": "ADV-2", "payout_date": "2026-11-28", "status": "Pagada", "advance_remaining_usd": 20.0},
        ]

        # Full automatic deduction (32 out of 80 -> net 48)
        full = compute_payout_settlement(selected, advances)
        self.assertEqual(full["gross_commission_usd"], 80.0)
        self.assertEqual(full["advances_deducted_usd"], 32.0)
        self.assertEqual(full["net_paid_usd"], 48.0)
        self.assertEqual(full["deductions"], [
            {"advance_payout": "ADV-1", "deducted_amount_usd": 12.0, "new_remaining_usd": 0.0},
            {"advance_payout": "ADV-2", "deducted_amount_usd": 20.0, "new_remaining_usd": 0.0},
        ])

        # Partial requested deduction (20 out of 32 -> ADV-1 cleared, ADV-2 left with 12)
        partial = compute_payout_settlement(selected, advances, requested_advance_deduction=20.0)
        self.assertEqual(partial["advances_deducted_usd"], 20.0)
        self.assertEqual(partial["net_paid_usd"], 60.0)
        self.assertEqual(partial["deductions"][1]["new_remaining_usd"], 12.0)

        with self.assertRaisesRegex(ValueError, "máximo aplicable"):
            compute_payout_settlement(selected, advances, requested_advance_deduction=40.0)

    def test_summarize_payout_history_and_resolve_accounts_and_receipt(self) -> None:
        payouts = [
            {"name": "P-1", "payout_type": PAYOUT_TYPE_ADVANCE, "status": "Pagada", "seller_user": "d@c.ve", "seller_name": "Daniela", "payout_date": "2026-11-10", "net_paid_usd": 20.0, "paid_bs_amount": 0.0},
            {"name": "P-2", "payout_type": PAYOUT_TYPE_SETTLEMENT, "status": "Pagada", "seller_user": "d@c.ve", "seller_name": "Daniela", "payout_date": "2026-11-14", "gross_commission_usd": 80.0, "advances_deducted_usd": 20.0, "net_paid_usd": 60.0, "paid_bs_amount": 0.0},
            {"name": "P-3", "payout_type": PAYOUT_TYPE_SETTLEMENT, "status": "Anulada", "seller_user": "d@c.ve", "seller_name": "Daniela", "payout_date": "2026-11-15", "gross_commission_usd": 99.0, "net_paid_usd": 99.0},
        ]
        summary = summarize_payout_history(payouts, month_filter="2026-11")
        self.assertEqual(summary["total_cash_paid_usd"], 80.0)
        self.assertEqual(summary["by_seller"][0]["gross_liquidated_usd"], 80.0)
        self.assertEqual(summary["by_seller"][0]["advances_given_usd"], 20.0)
        self.assertEqual(summary["by_seller"][0]["advances_deducted_usd"], 20.0)

        accounts = [
            {"name": "Comisiones sobre ventas - CEV", "account_name": "Comisiones sobre ventas", "root_type": "Expense", "account_type": ""},
            {"name": "Gastos anticipados - CEV", "account_name": "Gastos anticipados", "root_type": "Asset", "account_type": ""},
            {"name": "Banco Zelle - CEV", "account_name": "Banco Zelle", "root_type": "Asset", "account_type": "Bank"},
            {"name": "Caja Efectivo USD - CEV", "account_name": "Caja Efectivo USD", "root_type": "Asset", "account_type": "Cash"},
        ]
        resolved_zelle = resolve_commission_accounts("Zelle", accounts)
        self.assertEqual(resolved_zelle["expense_account"], "Comisiones sobre ventas - CEV")
        self.assertEqual(resolved_zelle["advance_account"], "Gastos anticipados - CEV")
        self.assertEqual(resolved_zelle["payment_account"], "Banco Zelle - CEV")

        receipt_html = build_commission_receipt_html(
            {
                "name": "CIMA-COM-2026-00002",
                "payout_type": PAYOUT_TYPE_SETTLEMENT,
                "seller_name": "Daniela",
                "payout_date": "2026-11-14",
                "payment_method": "Zelle",
                "reference": "Z-123",
                "gross_commission_usd": 80.0,
                "advances_deducted_usd": 20.0,
                "net_paid_usd": 60.0,
                "items": [{"delivery_note": "DN-1", "customer_name": "Cliente A", "paid_date": "2026-11-12", "commission_option": "Mayor 10%", "sale_amount_usd": 800.0, "commission_usd_total": 80.0}],
                "deducted_advances": [{"advance_payout": "CIMA-COM-2026-00001", "deducted_amount_usd": 20.0}],
            }
        )
        self.assertIn("CIMA-COM-2026-00002", receipt_html)
        self.assertIn("$60.00", receipt_html)
        self.assertIn("DN-1", receipt_html)

    def test_commissions_doctypes_and_page_wiring(self) -> None:
        root = pathlib.Path(__file__).resolve().parent.parent
        for dt in ("cima_commission_payout", "cima_commission_payout_item", "cima_commission_advance_deduction"):
            data = json.loads((root / "cima_ve" / "cima_ve" / "doctype" / dt / f"{dt}.json").read_text(encoding="utf-8"))
            self.assertEqual(data["module"], "Cima VE")
        page = json.loads((root / "cima_ve" / "cima_ve" / "page" / "comisiones_cima" / "comisiones_cima.json").read_text(encoding="utf-8"))
        self.assertEqual(page["page_name"], "comisiones-cima")
        self.assertIn("System Manager", {r["role"] for r in page["roles"]})
        self.assertIn("Accounts Manager", {r["role"] for r in page["roles"]})


if __name__ == "__main__":
    unittest.main()
