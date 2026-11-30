from __future__ import annotations

import ast
import hashlib
import pathlib
import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from cima_ve.services.purchasing_service import (
    allocate_freight,
    shipment_event_needs_notification,
    validate_purchase_order_items,
    validate_receipt_lines,
    validate_receipt_request_id,
    validate_shipment_allocations,
    validate_shipment_input,
    validate_supplier_input,
)


class PurchasingServiceTests(unittest.TestCase):
    def test_internal_shipment_notifications_are_relevant_and_deduplicated(self) -> None:
        self.assertTrue(shipment_event_needs_notification("Seguimiento actualizado", False))
        self.assertTrue(shipment_event_needs_notification("Recepción confirmada", 0))
        self.assertFalse(shipment_event_needs_notification("Costos estimados actualizados", False))
        self.assertFalse(shipment_event_needs_notification("Seguimiento actualizado", True))

    def test_shipment_controller_source_is_valid_python(self) -> None:
        root = pathlib.Path(__file__).resolve().parent.parent
        source = (root / "cima_ve" / "cima_ve" / "doctype" / "cima_shipment" / "cima_shipment.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        shipment_class = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == "CimaShipment")
        self.assertIn("validate", {node.name for node in shipment_class.body if isinstance(node, ast.FunctionDef)})

    def test_allocate_freight_by_comparable_volume_and_preserve_rounding(self) -> None:
        result = allocate_freight(
            [
                {"line_id": "SHIP-1", "item_code": "SKU-1", "qty": 1, "unit_cost_base": 10, "unit_volume": 1, "volume_uom": "cm3"},
                {"line_id": "SHIP-2", "item_code": "SKU-2", "qty": 1, "unit_cost_base": 20, "unit_volume": 1, "volume_uom": "cm3"},
                {"line_id": "SHIP-3", "item_code": "SKU-3", "qty": 1, "unit_cost_base": 30, "unit_volume": 1, "volume_uom": "cm3"},
            ],
            [{"description": "Flete", "amount": "10", "currency": "USD", "exchange_rate": 1}],
            base_currency="USD",
        )
        self.assertEqual(result["basis_applied"], "volume")
        self.assertEqual([line["allocated_freight"] for line in result["lines"]], [3.33, 3.33, 3.34])
        self.assertAlmostEqual(sum(line["allocated_freight"] for line in result["lines"]), 10)
        self.assertAlmostEqual(result["rounding_adjustment"], 0.01)
        self.assertEqual(result["currency"], "USD")

    def test_allocate_freight_falls_back_to_value_and_converts_currency(self) -> None:
        result = allocate_freight(
            [
                {"line_id": "L1", "item_code": "SKU-1", "qty": 1, "unit_cost_base": 3, "unit_volume": 1, "volume_uom": "CBM"},
                {"line_id": "L2", "item_code": "SKU-2", "qty": 1, "unit_cost_base": 7},
            ],
            [{"description": "Flete", "amount": 1000, "currency": "CNY", "exchange_rate": 0.14}],
        )
        self.assertEqual(result["basis_applied"], "value")
        self.assertEqual(result["total_freight"], 140)
        self.assertEqual([line["allocated_freight"] for line in result["lines"]], [42, 98])
        self.assertTrue(result["warnings"])

        with self.assertRaisesRegex(ValueError, "costos base comparables"):
            allocate_freight(
                [
                    {"line_id": "L1", "item_code": "SKU-1", "qty": 1, "unit_cost_base": 0},
                    {"line_id": "L2", "item_code": "SKU-2", "qty": 1, "unit_cost_base": 7},
                ],
                [{"amount": 10, "exchange_rate": 1}],
            )
        quantity_split = allocate_freight(
            [
                {"line_id": "L1", "item_code": "SKU-1", "qty": 1, "unit_cost_base": 0},
                {"line_id": "L2", "item_code": "SKU-2", "qty": 1, "unit_cost_base": 7},
            ],
            [{"amount": 10, "exchange_rate": 1}],
            basis="quantity",
        )
        self.assertEqual([line["allocated_freight"] for line in quantity_split["lines"]], [5, 5])
        self.assertIsNone(quantity_split["lines"][0]["unit_landed_cost_estimate"])

    def test_allocate_freight_keeps_partial_receipt_shares_pending(self) -> None:
        lines = [
            {"line_id": "L1", "item_code": "SKU-1", "qty": 2, "unit_cost_base": 10, "unit_volume": 1, "volume_uom": "CBM"},
            {"line_id": "L2", "item_code": "SKU-2", "qty": 1, "unit_cost_base": 20, "unit_volume": 2, "volume_uom": "CBM"},
        ]
        charges = [{"amount": 10, "currency": "USD", "exchange_rate": 1}]
        first = allocate_freight(lines, charges, receipt_quantities={"L1": 1}, base_currency="USD")
        self.assertEqual(first["received_freight"], 2.5)
        self.assertEqual(first["pending_freight"], 7.5)
        next_lines = [dict(line, already_received_qty=1 if line["line_id"] == "L1" else 0) for line in lines]
        second = allocate_freight(next_lines, charges, receipt_quantities={"L1": 1, "L2": 1}, base_currency="USD")
        self.assertEqual(second["received_freight"], 7.5)
        self.assertEqual(second["cumulative_received_freight"], 10)
        self.assertEqual(second["pending_freight"], 0)
        self.assertEqual(sum(row["received_freight"] for row in (first["lines"] + second["lines"])), 10)

    def test_receipt_request_is_idempotent_key_and_quantity_is_bounded(self) -> None:
        self.assertEqual(validate_receipt_request_id("0123456789abcdef0123456789abcdef"), "0123456789abcdef0123456789abcdef")
        with self.assertRaisesRegex(ValueError, "idempotente"):
            validate_receipt_request_id("short")
        lines = validate_receipt_lines([{"shipment_line": "L1", "qty": "2.5"}], {"L1": 3})
        self.assertEqual(lines, [{"shipment_line": "L1", "qty": 2.5}])
        with self.assertRaisesRegex(ValueError, "supera lo pendiente"):
            validate_receipt_lines([{"shipment_line": "L1", "qty": 3.1}], {"L1": 3})
        with self.assertRaisesRegex(ValueError, "una sola vez"):
            validate_receipt_lines([{"shipment_line": "L1", "qty": 1}, {"shipment_line": "L1", "qty": 1}], {"L1": 3})

    def test_validate_supplier_input_normalizes_values_and_requires_identity(self) -> None:
        supplier = validate_supplier_input(
            {
                "supplier_name": "  Shenzhen Parts  ",
                "supplier_group": "All Supplier Groups",
                "country": "China",
                "currency": "usd",
                "email": "sales@example.cn",
                "phone": " +86 123 ",
                "payment_terms": "Net 30",
            }
        )
        self.assertEqual(supplier["supplier_name"], "Shenzhen Parts")
        self.assertEqual(supplier["currency"], "USD")
        self.assertEqual(supplier["phone"], "+86 123")

        for invalid in (
            {},
            {"supplier_name": "Supplier", "supplier_group": "Group"},
            {"supplier_name": "Supplier", "supplier_group": "Group", "country": "China", "email": "not-email"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_supplier_input(invalid)

    def test_purchase_order_items_require_positive_quantities_and_destination(self) -> None:
        items = validate_purchase_order_items(
            [{"item_code": "SKU-1", "qty": "3.5", "rate": "12.34567"}],
            "WH - CEV",
        )
        self.assertEqual(items[0]["qty"], 3.5)
        self.assertEqual(items[0]["rate"], 12.3457)
        self.assertEqual(items[0]["warehouse"], "WH - CEV")

        with self.assertRaisesRegex(ValueError, "al menos un producto"):
            validate_purchase_order_items([], "WH - CEV")
        with self.assertRaisesRegex(ValueError, "mayor a 0"):
            validate_purchase_order_items([{"item_code": "SKU-1", "qty": 0, "rate": 1}], "WH - CEV")
        with self.assertRaisesRegex(ValueError, "almacén destino"):
            validate_purchase_order_items([{"item_code": "SKU-1", "qty": 1, "rate": 1}], "")

    def test_shipment_requires_tracking_or_reason_when_in_transit(self) -> None:
        lines = [{"purchase_order": "PO-1", "purchase_order_item": "POI-1", "item_code": "SKU-1", "qty": 2}]
        draft = validate_shipment_input({"status": "Borrador", "lines": lines})
        self.assertEqual(draft["status"], "Borrador")

        with self.assertRaisesRegex(ValueError, "tracking"):
            validate_shipment_input({"status": "En tránsito", "lines": lines})

        with_tracking = validate_shipment_input(
            {"status": "En tránsito", "tracking_number": "CN-123", "eta": "2026-12-10", "lines": lines}
        )
        self.assertEqual(with_tracking["tracking_number"], "CN-123")
        with_exception = validate_shipment_input(
            {
                "status": "En tránsito",
                "tracking_unavailable_reason": "El transportista no asigna número",
                "lines": lines,
            }
        )
        self.assertTrue(with_exception["tracking_unavailable_reason"])

        with self.assertRaisesRegex(ValueError, "fecha estimada"):
            validate_shipment_input({"status": "Borrador", "eta": "not-a-date", "lines": lines})

    def test_shipment_allocation_accounts_for_received_and_other_shipments(self) -> None:
        requested = [
            {"purchase_order": "PO-1", "purchase_order_item": "POI-1", "item_code": "SKU-1", "qty": 3, "warehouse": "WH-1"},
            {"purchase_order": "PO-1", "purchase_order_item": "POI-1", "item_code": "SKU-1", "qty": 3, "warehouse": "WH-1"},
        ]
        purchase_items = {
            "POI-1": {
                "purchase_order": "PO-1",
                "item_code": "SKU-1",
                "qty": 10,
                "received_qty": 2,
                "warehouse": "WH-1",
            }
        }
        existing = {"POI-1": [{"qty": 3, "received_qty": 1}]}
        validated = validate_shipment_allocations(requested, purchase_items, existing)
        self.assertEqual(validated, requested)

        requested[1]["qty"] = 3.1
        with self.assertRaisesRegex(ValueError, "supera lo pendiente"):
            validate_shipment_allocations(requested, purchase_items, existing)

        requested[1]["qty"] = 1
        requested[1]["item_code"] = "SKU-OTHER"
        with self.assertRaisesRegex(ValueError, "no coincide"):
            validate_shipment_allocations(requested, purchase_items, existing)

        requested[1]["item_code"] = "SKU-1"
        requested[1]["warehouse"] = "WH-OTHER"
        with self.assertRaisesRegex(ValueError, "almacén no coincide"):
            validate_shipment_allocations(requested, purchase_items, existing)

    def test_purchase_order_uses_native_document_and_does_not_create_stock_entry(self) -> None:
        from cima_ve.api import purchasing as purchasing_api

        supplier = SimpleNamespace(disabled=0)
        order = SimpleNamespace(
            name="PO-NEW",
            items=[{"item_code": "SKU-1", "qty": 2}],
            currency="USD",
            grand_total=24,
            docstatus=1,
            insert=Mock(),
            submit=Mock(),
        )

        def get_doc(doctype_or_doc, name=None):
            if doctype_or_doc == "Supplier" and name == "SUP-1":
                return supplier
            self.assertEqual(doctype_or_doc["doctype"], "Purchase Order")
            return order

        frappe = SimpleNamespace(
            PermissionError=PermissionError,
            session=SimpleNamespace(user="buyer@example.com"),
            has_permission=Mock(return_value=True),
            throw=lambda message, exc=Exception: (_ for _ in ()).throw(exc(message)),
            db=SimpleNamespace(
                exists=Mock(return_value=True),
                get_value=Mock(return_value="Company A"),
            ),
            get_doc=Mock(side_effect=get_doc),
        )
        frappe_utils = SimpleNamespace(today=lambda: "2026-11-29", add_days=lambda _date, _days: "2026-12-29")

        with patch.dict(sys.modules, {"frappe": frappe, "frappe.utils": frappe_utils}):
            result = purchasing_api.create_purchase_order(
                supplier="SUP-1",
                items='[{"item_code":"SKU-1","qty":2,"rate":12,"warehouse":"WH-1"}]',
            )

        self.assertEqual(result["purchase_order"], "PO-NEW")
        order.insert.assert_called_once_with()
        order.submit.assert_called_once_with()
        self.assertFalse(any(call.args and isinstance(call.args[0], dict) and call.args[0].get("doctype") == "Stock Entry" for call in frappe.get_doc.call_args_list))

    def test_purchase_order_creation_requires_native_create_permission(self) -> None:
        from cima_ve.api import purchasing as purchasing_api

        class FakePermissionError(Exception):
            pass

        frappe = SimpleNamespace(
            PermissionError=FakePermissionError,
            session=SimpleNamespace(user="buyer@example.com"),
            has_permission=Mock(side_effect=FakePermissionError("denied")),
            throw=lambda message, exc=Exception: (_ for _ in ()).throw(exc(message)),
            get_doc=Mock(),
        )
        frappe_utils = SimpleNamespace(today=lambda: "2026-11-29", add_days=lambda _date, _days: "2026-12-29")
        with patch.dict(sys.modules, {"frappe": frappe, "frappe.utils": frappe_utils}):
            with self.assertRaises(FakePermissionError):
                purchasing_api.create_purchase_order(
                    supplier="SUP-1",
                    items='[{"item_code":"SKU-1","qty":1,"rate":1,"warehouse":"WH-1"}]',
                )
        frappe.get_doc.assert_not_called()

    def test_receive_shipment_uses_po_mapper_and_replays_idempotently(self) -> None:
        from cima_ve.api import purchasing as purchasing_api

        shipment_line = SimpleNamespace(
            name="SHIP-LINE-1",
            purchase_order="PO-1",
            purchase_order_item="POI-1",
            item_code="SKU-1",
            warehouse="WH-1",
            qty=5,
            received_qty=0,
        )
        shipment = SimpleNamespace(
            name="SHIP-1",
            status="En tránsito",
            company="CIMA",
            receipt_status="Pendiente",
            items=[shipment_line],
            reload=Mock(),
        )
        order = SimpleNamespace(name="PO-1", company="CIMA", supplier="SUP-1", docstatus=1, reload=Mock())
        mapped_item = SimpleNamespace(purchase_order_item="POI-1", qty=5, rate=12, warehouse="WH-1")
        created_receipts = {}

        class FakePurchaseReceipt:
            def __init__(self):
                self.name = "PR-1"
                self.items = [mapped_item]
                self.insert = Mock(side_effect=self._insert)
                self.submit = Mock()

            def set(self, fieldname, value):
                setattr(self, fieldname, value)

            def _insert(self):
                created_receipts[self.cima_receipt_request_id] = self.name

        receipt = FakePurchaseReceipt()
        mapper = ModuleType("erpnext.buying.doctype.purchase_order.mapper")
        mapper.make_purchase_receipt = Mock(return_value=receipt)
        module_names = (
            "erpnext",
            "erpnext.buying",
            "erpnext.buying.doctype",
            "erpnext.buying.doctype.purchase_order",
            "erpnext.buying.doctype.purchase_order.mapper",
        )
        erpnext_modules = {name: ModuleType(name) for name in module_names}
        erpnext_modules["erpnext.buying.doctype.purchase_order.mapper"] = mapper

        def db_get_value(doctype, filters, fieldname, **kwargs):
            if doctype == "Purchase Receipt":
                return created_receipts.get(filters.get("cima_receipt_request_id"))
            if doctype == "Purchase Order Item":
                return SimpleNamespace(qty=10, received_qty=0)
            return None

        frappe = SimpleNamespace(
            PermissionError=PermissionError,
            session=SimpleNamespace(user="buyer@example.com"),
            has_permission=Mock(return_value=True),
            throw=lambda message, exc=Exception: (_ for _ in ()).throw(exc(message)),
            db=SimpleNamespace(sql=Mock(return_value=[]), get_value=Mock(side_effect=db_get_value)),
            get_doc=Mock(side_effect=lambda doctype, name: shipment if doctype == "Cima Shipment" else order if doctype == "Purchase Order" else receipt),
        )
        frappe_utils = ModuleType("frappe.utils")
        frappe_utils.today = lambda: "2026-11-29"
        request_id = "0123456789abcdef"
        request_lines = '[{"shipment_line":"SHIP-LINE-1","qty":2}]'

        with (
            patch.dict(sys.modules, {"frappe": frappe, "frappe.utils": frappe_utils, **erpnext_modules}),
            patch.object(purchasing_api, "_get_received_quantities", return_value={}),
            patch.object(purchasing_api, "_get_shipment_allocations", return_value={}),
            patch.object(purchasing_api, "_build_shipment_cost_estimate", return_value={}),
        ):
            first = purchasing_api.receive_shipment("SHIP-1", request_id, request_lines)
            second = purchasing_api.receive_shipment("SHIP-1", request_id, request_lines)

        expected_key = hashlib.sha256(f"SHIP-1:{request_id}:PO-1".encode("utf-8")).hexdigest()
        self.assertEqual(first["purchase_receipts"], ["PR-1"])
        self.assertEqual(first["replayed"], False)
        self.assertEqual(second["purchase_receipts"], ["PR-1"])
        self.assertTrue(second["replayed"])
        self.assertEqual(receipt.cima_receipt_request_id, expected_key)
        self.assertEqual(receipt.cima_shipment, "SHIP-1")
        self.assertEqual(receipt.items[0].qty, 2)
        self.assertEqual(receipt.items[0].rate, 12)
        self.assertEqual(receipt.items[0].cima_shipment_line, "SHIP-LINE-1")
        mapper.make_purchase_receipt.assert_called_once_with("PO-1")
        receipt.submit.assert_called_once_with()

    def test_landed_cost_draft_uses_manual_item_amounts_without_submitting(self) -> None:
        from cima_ve.api import purchasing as purchasing_api

        class FakeMeta:
            def __init__(self, fieldnames, options=None):
                self.fields = [SimpleNamespace(fieldname=fieldname) for fieldname in fieldnames]
                self.by_name = {field.fieldname: field for field in self.fields}
                for fieldname, value in (options or {}).items():
                    self.by_name[fieldname].options = value

            def get_field(self, fieldname):
                return self.by_name.get(fieldname)

        voucher_meta = FakeMeta(
            ["company", "posting_date", "distribute_charges_based_on", "purchase_receipts", "items", "taxes", "cima_shipment", "cima_lcv_receipt_hash"],
            {
                "distribute_charges_based_on": "Qty\nAmount\nDistribute Manually",
                "purchase_receipts": "Landed Cost Purchase Receipt",
                "items": "Landed Cost Item",
                "taxes": "Landed Cost Taxes and Charges",
            },
        )
        metas = {
            "Landed Cost Voucher": voucher_meta,
            "Landed Cost Purchase Receipt": FakeMeta(["receipt_document_type", "receipt_document"]),
            "Landed Cost Item": FakeMeta(
                ["item_code", "receipt_document_type", "receipt_document", "purchase_receipt_item", "qty", "rate", "amount", "applicable_charges"]
            ),
            "Landed Cost Taxes and Charges": FakeMeta(
                ["description", "amount", "expense_account", "account_currency", "exchange_rate", "base_amount"]
            ),
        }
        shipment_line = SimpleNamespace(name="SHIP-LINE-1", item_code="SKU-1", qty=2)
        charge = SimpleNamespace(
            charge_type="Flete",
            description="Flete compartido",
            amount=20,
            currency="USD",
            exchange_rate=1,
            expense_account="EXP-USD - CIMA",
        )
        shipment = SimpleNamespace(
            name="SHIP-1",
            status="En tránsito",
            company="CIMA",
            allocation_basis="quantity",
            items=[shipment_line],
            charges=[charge],
            reload=Mock(),
        )
        receipt_header = SimpleNamespace(name="PR-1", company="CIMA", supplier="SUP-1", posting_date="2026-11-29", grand_total=10)
        receipt_item = SimpleNamespace(
            name="PRI-1",
            parent="PR-1",
            item_code="SKU-1",
            qty=1,
            base_rate=10,
            base_amount=10,
            warehouse="WH-1",
            cima_shipment_line="SHIP-LINE-1",
            landed_cost_voucher_amount=0,
        )

        class FakeVoucher:
            def __init__(self, values):
                self.name = "LCV-1"
                self.docstatus = 0
                self.values = values
                for key, value in values.items():
                    setattr(self, key, value)
                self.insert = Mock()
                self.submit = Mock()

        created_vouchers = []

        def get_doc(doctype, name=None):
            if doctype == "Cima Shipment":
                return shipment
            voucher = FakeVoucher(doctype)
            created_vouchers.append(voucher)
            return voucher

        def get_list(doctype, **kwargs):
            if doctype == "Purchase Receipt":
                return [receipt_header]
            if doctype == "Landed Cost Voucher":
                return []
            return []

        def get_all(doctype, **kwargs):
            if doctype == "Purchase Receipt Item":
                return [receipt_item]
            return []

        def get_value(doctype, name, fieldname, **kwargs):
            if doctype == "Company":
                return "USD"
            if doctype == "Account":
                return SimpleNamespace(company="CIMA", is_group=0, root_type="Expense", account_currency="USD")
            return None

        frappe = SimpleNamespace(
            PermissionError=PermissionError,
            session=SimpleNamespace(user="buyer@example.com"),
            has_permission=Mock(return_value=True),
            throw=lambda message, exc=Exception: (_ for _ in ()).throw(exc(message)),
            get_meta=Mock(side_effect=lambda doctype: metas[doctype]),
            get_list=Mock(side_effect=get_list),
            get_all=Mock(side_effect=get_all),
            get_doc=Mock(side_effect=get_doc),
            db=SimpleNamespace(sql=Mock(return_value=[]), get_value=Mock(side_effect=get_value)),
        )
        frappe_utils = ModuleType("frappe.utils")
        frappe_utils.today = lambda: "2026-11-29"
        cost_lines = [
            {
                "line_id": "SHIP-LINE-1",
                "item_code": "SKU-1",
                "qty": 2,
                "unit_cost_base": 10,
                "unit_volume": 1,
                "volume_uom": "CBM",
                "already_received_qty": 0,
            }
        ]

        with (
            patch.dict(sys.modules, {"frappe": frappe, "frappe.utils": frappe_utils}),
            patch.object(purchasing_api, "_get_shipment_cost_lines", return_value=(cost_lines, "USD")),
        ):
            result = purchasing_api.create_landed_cost_voucher_draft("SHIP-1")

        self.assertTrue(result["ok"])
        self.assertFalse(result["submitted"])
        self.assertEqual(result["total_landed_cost"], 10)
        voucher = created_vouchers[0]
        self.assertEqual(voucher.values["distribute_charges_based_on"], "Distribute Manually")
        self.assertEqual(voucher.values["items"][0]["purchase_receipt_item"], "PRI-1")
        self.assertEqual(voucher.values["items"][0]["applicable_charges"], 10)
        self.assertEqual(voucher.values["taxes"][0]["base_amount"], 10)
        voucher.insert.assert_called_once_with()
        voucher.submit.assert_not_called()

    def test_allocate_freight_supports_mixed_cbm_shipping_and_value_bank_fee(self) -> None:
        result = allocate_freight(
            [
                {"line_id": "L1", "item_code": "CABLE-USBC", "qty": 100, "unit_cost_base": 5, "cbm": 0.10},
                {"line_id": "L2", "item_code": "CORNETA-PRO", "qty": 10, "unit_cost_base": 100, "cbm": 0.50},
            ],
            [
                {"charge_type": "Flete", "description": "Flete marítimo", "amount": 600, "currency": "USD", "exchange_rate": 1},
                {"charge_type": "Comisión interbancaria", "description": "SWIFT", "amount": 150, "currency": "USD", "exchange_rate": 1},
            ],
            basis="volume",
            base_currency="USD",
            total_cbm=0.60,
        )
        self.assertEqual(result["basis_applied"], "volume")
        self.assertEqual(result["total_cbm"], 0.6)
        self.assertEqual(result["cost_per_cbm"], 1000.0)
        self.assertEqual(result["total_shipping"], 600.0)
        self.assertEqual(result["total_bank_fee"], 150.0)
        self.assertEqual(result["total_freight"], 750.0)

        l1, l2 = result["lines"]
        # L1: FOB 500 (1/3 of 1500) -> bank fee 50 ($0.50/u); CBM 0.10 (1/6 of 0.60) -> shipping 100 ($1.00/u) -> landed 6.50/u
        self.assertEqual(l1["allocated_shipping"], 100.0)
        self.assertEqual(l1["allocated_bank_fee"], 50.0)
        self.assertEqual(l1["allocated_freight"], 150.0)
        self.assertEqual(l1["unit_shipping"], 1.0)
        self.assertEqual(l1["unit_bank_fee"], 0.5)
        self.assertEqual(l1["unit_landed_cost_estimate"], 6.5)

        # L2: FOB 1000 (2/3 of 1500) -> bank fee 100 ($10/u); CBM 0.50 (5/6 of 0.60) -> shipping 500 ($50/u) -> landed 160/u
        self.assertEqual(l2["allocated_shipping"], 500.0)
        self.assertEqual(l2["allocated_bank_fee"], 100.0)
        self.assertEqual(l2["allocated_freight"], 600.0)
        self.assertEqual(l2["unit_shipping"], 50.0)
        self.assertEqual(l2["unit_bank_fee"], 10.0)
        self.assertEqual(l2["unit_landed_cost_estimate"], 160.0)

    def test_validate_shipment_input_accepts_cbm_and_bank_fee_charges(self) -> None:
        cleaned = validate_shipment_input(
            {
                "status": "Borrador",
                "carrier": "Maersk",
                "total_cbm": "1.25",
                "allocation_basis": "volume",
                "lines": [
                    {"purchase_order": "PO-1", "purchase_order_item": "POI-1", "item_code": "SKU-1", "qty": 10, "cbm": "0.75"},
                    {"purchase_order": "PO-1", "purchase_order_item": "POI-2", "item_code": "SKU-2", "qty": 5, "cbm": "0.50"},
                ],
                "charges": [
                    {"charge_type": "Flete", "amount": 500, "currency": "USD", "exchange_rate": 1, "allocation_basis": "volume"},
                    {"charge_type": "Comisión interbancaria", "amount": 45, "currency": "USD", "exchange_rate": 1, "allocation_basis": "value"},
                ],
            }
        )
        self.assertEqual(cleaned["total_cbm"], 1.25)
        self.assertEqual(cleaned["lines"][0]["cbm"], 0.75)
        self.assertEqual(cleaned["charges"][1]["charge_type"], "Comisión interbancaria")
        self.assertEqual(cleaned["charges"][1]["allocation_basis"], "value")

        with self.assertRaisesRegex(ValueError, "CBM total"):
            validate_shipment_input(
                {
                    "status": "Borrador",
                    "total_cbm": -1,
                    "lines": [{"purchase_order": "PO-1", "purchase_order_item": "POI-1", "item_code": "SKU-1", "qty": 1}],
                }
            )


if __name__ == "__main__":
    unittest.main()