import json
import pathlib
import unittest

from cima_ve.services.seller_pos_service import (
    build_seller_invoice_summary,
    compute_custom_price_breakdown,
    filter_inventory_items,
    validate_quick_invoice_input,
)


class SellerPosServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sample_items = [
            {
                "item_code": "TV-LG-55",
                "item_name": "Televisor LG 55 UHD",
                "item_group": "Televisores",
                "stock_qty": 8,
                "price": 420.0,
            },
            {
                "item_code": "AIR-WP-12",
                "item_name": "Aire Acondicionado White Point 12000 BTU",
                "item_group": "Climatización",
                "stock_qty": 0,
                "price": 310.0,
            },
            {
                "item_code": "LIC-OS-01",
                "item_name": "Licuadora Oster Clásica",
                "item_group": "Electrodomésticos",
                "stock_qty": 15,
                "price": 55.0,
            },
        ]

    def test_filter_inventory_by_query_and_stock(self) -> None:
        found = filter_inventory_items(self.sample_items, query="white point")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["item_code"], "AIR-WP-12")

        in_stock = filter_inventory_items(self.sample_items, only_in_stock=True)
        self.assertEqual([r["item_code"] for r in in_stock], ["TV-LG-55", "LIC-OS-01"])

    def test_validate_quick_invoice_input_rejects_invalid(self) -> None:
        with self.assertRaises(ValueError):
            validate_quick_invoice_input("", [{"item_code": "TV-LG-55", "qty": 1, "rate": 100}])

        with self.assertRaises(ValueError):
            validate_quick_invoice_input("Cliente Prueba", [])

        with self.assertRaises(ValueError):
            validate_quick_invoice_input("Cliente Prueba", [{"item_code": "TV-LG-55", "qty": 0, "rate": 100}])

    def test_validate_quick_invoice_input_allows_omitted_rate_for_pricing_rules(self) -> None:
        parsed = validate_quick_invoice_input(
            "Cliente Prueba",
            [{"item_code": "TV-LG-55", "qty": 100}],
        )
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].qty, 100.0)
        self.assertEqual(parsed[0].unit_price, 0.0)

    def test_compute_custom_price_breakdown(self) -> None:
        discounted = compute_custom_price_breakdown(3.0, 2.8)
        self.assertTrue(discounted["has_discount"])
        self.assertTrue(discounted["price_changed"])
        self.assertEqual(discounted["price_list_rate"], 3.0)
        self.assertEqual(discounted["rate"], 2.8)
        self.assertAlmostEqual(discounted["discount_amount"], 0.2, places=4)
        self.assertAlmostEqual(discounted["discount_percentage"], 6.67, places=2)

        increased = compute_custom_price_breakdown(3.0, 3.5)
        self.assertFalse(increased["has_discount"])
        self.assertTrue(increased["price_changed"])
        self.assertEqual(increased["discount_amount"], 0.0)
        self.assertEqual(increased["discount_percentage"], 0.0)

        same = compute_custom_price_breakdown(3.0, 3.0)
        self.assertFalse(same["has_discount"])
        self.assertFalse(same["price_changed"])

    def test_build_seller_invoice_summary_with_igtf(self) -> None:
        summary = build_seller_invoice_summary(
            [
                {"item_code": "TV-LG-55", "item_name": "TV LG 55", "qty": 1, "rate": 100.0},
                {"item_code": "LIC-OS-01", "item_name": "Licuadora", "qty": 2, "rate": 25.0},
            ],
            apply_igtf=True,
        )
        self.assertEqual(summary.taxable_base, 150.0)
        self.assertEqual(summary.iva_amount, 24.0)
        self.assertEqual(summary.igtf_amount, 5.22)
        self.assertEqual(summary.grand_total, 179.22)

    def test_frappe_page_and_workspace_json_valid(self) -> None:
        root = pathlib.Path(__file__).resolve().parent.parent
        page_json = root / "cima_ve" / "cima_ve" / "page" / "venta_rapida" / "venta_rapida.json"
        page_js = root / "cima_ve" / "cima_ve" / "page" / "venta_rapida" / "venta_rapida.js"
        workspace_json = root / "cima_ve" / "fixtures" / "workspace.json"

        page_data = json.loads(page_json.read_text(encoding="utf-8"))
        self.assertEqual(page_data["page_name"], "venta-rapida")
        self.assertEqual(page_data["module"], "Cima VE")

        js_text = page_js.read_text(encoding="utf-8")
        self.assertIn("data-qty-input", js_text)
        self.assertIn("preview_cart_pricing", js_text)
        self.assertIn("cima-sales-channel", js_text)
        self.assertNotIn("cima-sales-person", js_text)
        self.assertNotIn("cima-payment-method", js_text)
        self.assertNotIn("cima-apply-igtf", js_text)
        self.assertIn("e.target.select()", js_text)
        self.assertEqual(page_data["title"], "Facturación Rápida")

        seller_pos_py = (root / "cima_ve" / "api" / "seller_pos.py").read_text(encoding="utf-8")
        storefront_py = (root / "cima_ve" / "api" / "storefront.py").read_text(encoding="utf-8")
        self.assertIn("_apply_required_sales_metadata", seller_pos_py)
        self.assertIn("_apply_required_sales_metadata", storefront_py)

        ws_data = json.loads(workspace_json.read_text(encoding="utf-8"))
        self.assertEqual(len(ws_data), 3)
        self.assertEqual(ws_data[0]["label"], "Facturación Rápida")
        self.assertEqual(len(ws_data[0]["shortcuts"]), 2)
        self.assertEqual(ws_data[0]["shortcuts"][0]["link_to"], "venta-rapida")
        self.assertEqual(ws_data[0]["shortcuts"][1]["link_to"], "notas-entrega")
        self.assertEqual(ws_data[1]["label"], "Administración Cima")
        self.assertEqual([r["role"] for r in ws_data[1]["roles"]], ["System Manager"])
        self.assertEqual(len(ws_data[1]["shortcuts"]), 11)
        admin_links = [s["link_to"] for s in ws_data[1]["shortcuts"]]
        self.assertIn("comisiones-cima", admin_links)
        self.assertIn("conciliacion-bancos", admin_links)
        self.assertIn("carga-productos", admin_links)
        self.assertIn("asistente-cima", admin_links)
        self.assertIn("gastos-cima", admin_links)
        self.assertIn("reportes-cima", admin_links)
        self.assertIn("bi-cima", admin_links)
        self.assertNotIn("tienda-cima", admin_links)
        self.assertEqual(ws_data[2]["label"], "Compras Cima")
        self.assertEqual([r["role"] for r in ws_data[2]["roles"]], ["Purchase Manager", "Purchase User"])
        self.assertIn("ve_vendedor_usuario", seller_pos_py)
        self.assertIn("is_admin", seller_pos_py)
        self.assertIn("seller_options", seller_pos_py)
        self.assertIn("cima-logged-seller-badge", js_text)
        self.assertIn("cima-seller-select", js_text)
        self.assertIn("data-admin-only=\"1\"", js_text)
        self.assertIn("isAdmin()", js_text)
        self.assertIn("data-add-custom-price", js_text)
        self.assertIn("data-edit-price", js_text)
        self.assertIn("openCustomPriceDialog", js_text)

        ne_js = (root / "cima_ve" / "cima_ve" / "page" / "notas_entrega" / "notas_entrega.js").read_text(encoding="utf-8")
        self.assertIn("has_discount", ne_js)
        self.assertIn("Con descuento", ne_js)

        dn_py = (root / "cima_ve" / "api" / "delivery_notes.py").read_text(encoding="utf-8")
        self.assertIn("discounted_items", dn_py)
        self.assertIn("price_list_rate", dn_py)

        for admin_page in ("metricas_ventas", "clientes_consumo"):
            p_json = root / "cima_ve" / "cima_ve" / "page" / admin_page / f"{admin_page}.json"
            p_data = json.loads(p_json.read_text(encoding="utf-8"))
            self.assertEqual([r["role"] for r in p_data["roles"]], ["System Manager"], admin_page)

        ne_json = json.loads((root / "cima_ve" / "cima_ve" / "page" / "notas_entrega" / "notas_entrega.json").read_text(encoding="utf-8"))
        self.assertEqual({r["role"] for r in ne_json["roles"]}, {"Sales User", "Sales Manager", "System Manager"})

        for api_file in ("sales_metrics.py", "client_consumption.py", "delivery_notes.py"):
            api_text = (root / "cima_ve" / "api" / api_file).read_text(encoding="utf-8")
            self.assertIn('frappe.only_for("System Manager")', api_text, api_file)

        # Phone / WhatsApp capture in POS customer creation and checkout
        self.assertIn("cima-customer-phone", js_text)
        self.assertIn('fieldname: "mobile_no"', js_text)
        self.assertIn("customer_phone", js_text)
        self.assertIn("mobile_no", seller_pos_py)
        self.assertIn("customer_phone", dn_py)

    def test_quick_create_customer_normalizes_and_saves_whatsapp_phone(self) -> None:
        import sys
        import types
        from unittest.mock import patch
        from cima_ve.api import seller_pos

        inserted_docs = []

        class FakeDoc:
            def __init__(self, data):
                self.data = dict(data)
                for k, v in data.items():
                    setattr(self, k, v)
                self.name = f"{data.get('doctype')}-001"

            def insert(self, ignore_permissions=False):
                inserted_docs.append(self)
                return self

            def db_set(self, field, value, update_modified=False):
                setattr(self, field, value)

        class FakeThrow(Exception):
            pass

        fake_frappe = types.ModuleType("frappe")
        fake_frappe.throw = lambda msg, *a, **kw: (_ for _ in ()).throw(FakeThrow(msg))
        fake_frappe.get_doc = lambda data: FakeDoc(data)

        with patch.dict(sys.modules, {"frappe": fake_frappe}):
            with self.assertRaises(FakeThrow):
                seller_pos.quick_create_customer(
                    customer_name="Cliente Sin Telefono",
                    rif_cedula="V-12345678",
                    email="cliente@example.com",
                    mobile_no="",
                )

            with self.assertRaises(FakeThrow):
                seller_pos.quick_create_customer(
                    customer_name="Cliente Tel Corto",
                    rif_cedula="V-12345678",
                    email="cliente@example.com",
                    mobile_no="0414",
                )

            res = seller_pos.quick_create_customer(
                customer_name="Juan Perez",
                rif_cedula="v-18765432",
                email="JUAN@Example.com",
                mobile_no="0414-123-4567",
            )
            self.assertEqual(res["mobile_no"], "+584141234567")
            self.assertEqual(res["email_id"], "juan@example.com")
            self.assertEqual(len(inserted_docs), 2)
            cust_doc, contact_doc = inserted_docs[0], inserted_docs[1]
            self.assertEqual(cust_doc.mobile_no, "+584141234567")
            self.assertEqual(contact_doc.phone_nos, [{"phone": "+584141234567", "is_primary_mobile_no": 1}])

    def test_search_customers_falls_back_to_contact_phone(self) -> None:
        import sys
        import types
        from unittest.mock import patch
        from cima_ve.api import seller_pos

        fake_frappe = types.ModuleType("frappe")
        fake_frappe.get_all = lambda doctype, **kwargs: [
            {"name": "C1", "customer_name": "Con Tel", "tax_id": "V-1", "ve_rif_cedula": "V-1", "email_id": "a@a.com", "mobile_no": "+584121112233"},
            {"name": "C2", "customer_name": "Desde Contacto", "tax_id": "V-2", "ve_rif_cedula": "V-2", "email_id": "b@b.com", "mobile_no": ""},
        ]
        fake_frappe.db = types.SimpleNamespace(
            sql=lambda query, params=None, as_dict=False: [
                {"customer": "C2", "phone": "+584249998877"}
            ]
        )

        with patch.dict(sys.modules, {"frappe": fake_frappe}):
            rows = seller_pos.search_customers("")
            self.assertEqual(rows[0]["mobile_no"], "+584121112233")
            self.assertEqual(rows[1]["mobile_no"], "+584249998877")


if __name__ == "__main__":
    unittest.main()
