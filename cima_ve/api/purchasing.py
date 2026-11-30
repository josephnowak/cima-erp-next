from __future__ import annotations

import hashlib
import json
from decimal import Decimal, ROUND_HALF_UP

from cima_ve.api._compat import whitelist
from cima_ve.services.purchasing_service import (
    allocate_freight,
    build_products_in_transit_pdf_html,
    validate_purchase_order_items,
    validate_receipt_lines,
    validate_receipt_request_id,
    validate_shipment_allocations,
    validate_shipment_input,
    validate_supplier_input,
)


def _require_permission(doctype: str, permission: str, doc=None) -> None:
    import frappe

    user = frappe.session.user
    if not user or user == "Guest":
        frappe.throw("Debes iniciar sesión para gestionar compras y embarques.", frappe.PermissionError)
    frappe.has_permission(doctype, permission, doc=doc, throw=True)


def _parse_json(value, label: str):
    import frappe

    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            frappe.throw(f"Los datos de {label} no son válidos.")
    return value


def _clean_supplier_input(payload) -> dict:
    import frappe

    try:
        return validate_supplier_input(_parse_json(payload, "proveedor"))
    except ValueError as exc:
        frappe.throw(str(exc))


def _clean_purchase_items(items, warehouse: str) -> list[dict]:
    import frappe

    try:
        return validate_purchase_order_items(_parse_json(items, "productos"), warehouse)
    except ValueError as exc:
        frappe.throw(str(exc))


def _clean_shipment_input(payload) -> dict:
    import frappe

    try:
        return validate_shipment_input(_parse_json(payload, "embarque"))
    except ValueError as exc:
        frappe.throw(str(exc))


def _get_received_quantities(shipment_line_ids: list[str]) -> dict[str, float]:
    import frappe

    if not shipment_line_ids:
        return {}
    placeholders = ", ".join(["%s"] * len(shipment_line_ids))
    rows = frappe.db.sql(
        f"""
        SELECT receipt_item.cima_shipment_line, SUM(receipt_item.qty) AS received_qty
        FROM `tabPurchase Receipt Item` receipt_item
        INNER JOIN `tabPurchase Receipt` receipt ON receipt.name = receipt_item.parent
        WHERE receipt_item.cima_shipment_line IN ({placeholders})
            AND receipt.docstatus = 1 AND receipt.is_return = 0
        GROUP BY receipt_item.cima_shipment_line
        """,
        tuple(shipment_line_ids),
        as_dict=True,
    )
    return {row.cima_shipment_line: float(row.received_qty or 0) for row in rows}


def _get_shipment_allocations(row_ids: list[str], exclude_shipment: str = "") -> dict[str, list[dict]]:
    import frappe

    if not row_ids:
        return {}
    _require_permission("Cima Shipment", "read")
    placeholders = ", ".join(["%s"] * len(row_ids))
    values: list[str] = list(row_ids)
    cancel_filter = ""
    if exclude_shipment:
        cancel_filter = "AND shipment.name != %s"
        values.append(exclude_shipment)
    rows = frappe.db.sql(
        f"""
        SELECT line.purchase_order_item, line.qty,
            COALESCE(received.received_qty, 0) AS received_qty
        FROM `tabCima Shipment Line` line
        INNER JOIN `tabCima Shipment` shipment ON shipment.name = line.parent
        LEFT JOIN (
            SELECT receipt_item.cima_shipment_line, SUM(receipt_item.qty) AS received_qty
            FROM `tabPurchase Receipt Item` receipt_item
            INNER JOIN `tabPurchase Receipt` receipt ON receipt.name = receipt_item.parent
            WHERE receipt.docstatus = 1 AND receipt.is_return = 0
            GROUP BY receipt_item.cima_shipment_line
        ) received ON received.cima_shipment_line = line.name
        WHERE line.purchase_order_item IN ({placeholders})
            AND shipment.status != 'Cancelado'
            {cancel_filter}
        """,
        tuple(values),
        as_dict=True,
    )
    allocations: dict[str, list[dict]] = {}
    for row in rows:
        allocations.setdefault(row.purchase_order_item, []).append(
            {"qty": row.qty, "received_qty": row.received_qty}
        )
    return allocations


def _get_shipment_cost_lines(shipment_doc, receipt_quantities: dict[str, float] | None = None) -> tuple[list[dict], str]:
    import frappe

    order_docs = {}
    item_meta = frappe.get_meta("Item")
    item_fields = ["item_code"]
    if item_meta.has_field("volume"):
        item_fields.append("volume")
    if item_meta.has_field("volume_uom"):
        item_fields.append("volume_uom")
    item_codes = list({line.item_code for line in shipment_doc.items})
    item_rows = frappe.get_list("Item", filters={"item_code": ["in", item_codes]}, fields=item_fields, limit_page_length=1000) if item_codes else []
    item_by_code = {row.item_code: row for row in item_rows}
    received_quantities = _get_received_quantities([line.name for line in shipment_doc.items])

    cost_lines = []
    for line in shipment_doc.items:
        if line.purchase_order not in order_docs:
            order_doc = frappe.get_doc("Purchase Order", line.purchase_order)
            _require_permission("Purchase Order", "read", order_doc)
            order_docs[line.purchase_order] = order_doc
        order_doc = order_docs[line.purchase_order]
        po_row = frappe.db.get_value(
            "Purchase Order Item",
            line.purchase_order_item,
            ["rate", "base_rate"],
            as_dict=True,
        )
        rate = float((po_row or {}).get("base_rate") or 0)
        if rate <= 0 and po_row:
            rate = float(po_row.get("rate") or 0) * float(order_doc.conversion_rate or 1)
        item = item_by_code.get(line.item_code)
        cost_lines.append(
            {
                "line_id": line.name,
                "item_code": line.item_code,
                "qty": float(line.qty or 0),
                "cbm": float(getattr(line, "cbm", 0) or 0),
                "unit_cost_base": rate,
                "unit_volume": float(item.get("volume") or 0) if item else 0,
                "volume_uom": str(item.get("volume_uom") or "") if item else "",
                "already_received_qty": received_quantities.get(line.name, 0),
            }
        )

    company_currency = frappe.db.get_value("Company", shipment_doc.company, "default_currency") or ""
    return cost_lines, company_currency


def _build_shipment_cost_estimate(shipment_doc, receipt_quantities: dict[str, float] | None = None) -> dict:
    try:
        lines, company_currency = _get_shipment_cost_lines(shipment_doc, receipt_quantities)
        charges = [
            {
                "charge_type": getattr(charge, "charge_type", None) or "Flete",
                "allocation_basis": getattr(charge, "allocation_basis", None) or "",
                "description": charge.description or charge.charge_type,
                "amount": charge.amount,
                "currency": charge.currency,
                "exchange_rate": charge.exchange_rate,
            }
            for charge in shipment_doc.charges
        ]
        return allocate_freight(
            lines,
            charges,
            basis=shipment_doc.allocation_basis or "volume",
            receipt_quantities=receipt_quantities,
            base_currency=company_currency,
            total_cbm=float(getattr(shipment_doc, "total_cbm", 0) or 0),
        )
    except (AttributeError, TypeError, ValueError) as exc:
        return {"warnings": [str(exc)], "lines": [], "total_freight": 0, "currency": "", "basis_applied": ""}


def _get_purchase_order_rows(row_ids: list[str]) -> tuple[dict[str, dict], dict[str, object]]:
    import frappe

    if not row_ids:
        frappe.throw("Selecciona al menos una línea de orden.")

    rows: dict[str, dict] = {}
    orders: dict[str, object] = {}
    for row_id in set(row_ids):
        values = frappe.db.get_value(
            "Purchase Order Item",
            row_id,
            ["parent", "item_code", "qty", "received_qty", "warehouse"],
            as_dict=True,
        )
        if not values:
            frappe.throw(f"La línea de orden {row_id} no existe.")
        order_name = values.parent
        if order_name not in orders:
            order_doc = frappe.get_doc("Purchase Order", order_name)
            _require_permission("Purchase Order", "read", order_doc)
            if order_doc.docstatus != 1 or order_doc.status in {"Closed", "Cancelled", "Completed"}:
                frappe.throw(f"La orden {order_name} no está abierta para embarque.")
            orders[order_name] = order_doc
        values.purchase_order = order_name
        rows[row_id] = values
    return rows, orders


def _record_shipment_event(doc, event_type: str, details: str = "") -> None:
    from frappe.utils import now_datetime

    doc.append(
        "events",
        {
            "event_type": event_type,
            "event_time": now_datetime(),
            "source": "Manual",
            "details": details,
        },
    )


@whitelist()
def get_purchasing_bootstrap() -> dict:
    """Listas para crear proveedores y compras; se rige por permisos ERPNext."""
    import frappe

    _require_permission("Purchase Order", "read")
    _require_permission("Supplier", "read")
    _require_permission("Item", "read")

    suppliers = frappe.get_list(
        "Supplier",
        filters={"disabled": 0},
        fields=["name", "supplier_name", "supplier_group", "country", "default_currency"],
        order_by="supplier_name asc",
        page_length=500,
    )
    warehouses = frappe.get_list(
        "Warehouse",
        filters={"is_group": 0, "disabled": 0},
        fields=["name", "warehouse_name", "company"],
        order_by="name asc",
        page_length=500,
    )
    company = frappe.defaults.get_user_default("Company") or frappe.db.get_value(
        "Company", {}, "name", order_by="creation asc"
    )
    company_currency = frappe.db.get_value("Company", company, "default_currency") if company else ""
    currencies = frappe.get_all("Currency", pluck="name", order_by="name asc", limit_page_length=250)
    supplier_groups = frappe.get_all("Supplier Group", pluck="name", order_by="name asc", limit_page_length=250)
    countries = frappe.get_all("Country", pluck="name", order_by="name asc", limit_page_length=300)
    expense_accounts = []
    if company and frappe.has_permission("Account", "read"):
        expense_accounts = frappe.get_list(
            "Account",
            filters={
                "company": company,
                "root_type": "Expense",
                "is_group": 0,
                "disabled": 0,
            },
            fields=["name", "account_name", "account_currency"],
            order_by="name asc",
            page_length=500,
        )
        expense_accounts = [
            account for account in expense_accounts
            if not account.account_currency or account.account_currency == company_currency
        ]
    return {
        "suppliers": suppliers,
        "warehouses": warehouses,
        "default_warehouse": next((row.name for row in warehouses if row.name == "Almacén Principal White Point - CEV"), warehouses[0].name if warehouses else ""),
        "default_company": company or "",
        "company_currency": company_currency or "",
        "currencies": currencies,
        "supplier_groups": supplier_groups,
        "countries": countries,
        "expense_accounts": expense_accounts,
        "can_create_supplier": bool(frappe.has_permission("Supplier", "create")),
        "can_create_purchase_order": bool(
            frappe.has_permission("Purchase Order", "create")
            and frappe.has_permission("Purchase Order", "submit")
        ),
        "can_read_shipments": bool(frappe.has_permission("Cima Shipment", "read")),
        "can_create_shipment": bool(frappe.has_permission("Cima Shipment", "create")),
        "can_write_shipments": bool(frappe.has_permission("Cima Shipment", "write")),
        "can_receive_shipments": bool(
            frappe.has_permission("Purchase Receipt", "create")
            and frappe.has_permission("Purchase Receipt", "submit")
            and frappe.has_permission("Cima Shipment", "write")
        ),
        "can_create_landed_cost_voucher": bool(
            frappe.has_permission("Landed Cost Voucher", "read")
            and frappe.has_permission("Landed Cost Voucher", "create")
            and frappe.has_permission("Purchase Receipt", "read")
            and frappe.has_permission("Account", "read")
        ),
    }


@whitelist()
def search_purchase_items(query: str = "", limit: int = 50) -> list[dict]:
    """Busca artículos para añadir a una orden sin conceder permisos de inventario."""
    import frappe

    _require_permission("Purchase Order", "create")
    _require_permission("Item", "read")
    limit = min(max(int(limit or 50), 1), 100)
    filters = {"disabled": 0, "is_stock_item": 1}
    search = str(query or "").strip()
    or_filters = None
    if search:
        like = f"%{search}%"
        or_filters = [["Item", "item_code", "like", like], ["Item", "item_name", "like", like]]
    return frappe.get_list(
        "Item",
        filters=filters,
        or_filters=or_filters,
        fields=["item_code", "item_name", "stock_uom"],
        order_by="modified desc",
        page_length=limit,
    )


@whitelist(methods=["POST"])
def create_supplier(payload: str | dict) -> dict:
    """Crea un Supplier ERPNext y, si se indicó contacto, lo vincula al proveedor."""
    import frappe

    _require_permission("Supplier", "create")
    cleaned = _clean_supplier_input(payload)
    if not frappe.db.exists("Supplier Group", cleaned["supplier_group"]):
        frappe.throw("El grupo de proveedores seleccionado no existe.")
    if not frappe.db.exists("Country", cleaned["country"]):
        frappe.throw("El país seleccionado no existe.")
    if not frappe.db.exists("Currency", cleaned["currency"]):
        frappe.throw("La moneda seleccionada no existe.")
    if frappe.db.exists("Supplier", {"supplier_name": cleaned["supplier_name"]}):
        frappe.throw("Ya existe un proveedor con ese nombre.")

    supplier = frappe.get_doc(
        {
            "doctype": "Supplier",
            "supplier_name": cleaned["supplier_name"],
            "supplier_type": cleaned["supplier_type"],
            "supplier_group": cleaned["supplier_group"],
            "country": cleaned["country"],
            "default_currency": cleaned["currency"],
        }
    )
    supplier_meta = frappe.get_meta("Supplier")
    if cleaned["payment_terms"]:
        terms = cleaned["payment_terms"]
        if supplier_meta.has_field("default_payment_terms_template") and frappe.db.exists("Payment Terms Template", terms):
            supplier.default_payment_terms_template = terms
        elif supplier_meta.has_field("payment_terms") and supplier_meta.get_field("payment_terms").fieldtype in {"Data", "Small Text", "Text"}:
            supplier.payment_terms = terms
        elif supplier_meta.has_field("supplier_details"):
            existing_details = str(supplier.get("supplier_details") or "").strip()
            supplier.supplier_details = f"{existing_details}\nCondiciones de pago: {terms}".strip()
    supplier.insert()

    if cleaned["email"] or cleaned["phone"]:
        _require_permission("Contact", "create")
        contact_data = {
            "doctype": "Contact",
            "first_name": cleaned["supplier_name"],
            "links": [{"link_doctype": "Supplier", "link_name": supplier.name}],
        }
        if cleaned["email"]:
            contact_data["email_ids"] = [{"email_id": cleaned["email"], "is_primary": 1}]
        if cleaned["phone"]:
            contact_data["phone_nos"] = [{"phone": cleaned["phone"], "is_primary_phone": 1}]
        contact = frappe.get_doc(contact_data)
        contact.insert()
        supplier.reload()

    return {"ok": True, "supplier": supplier.name, "supplier_name": supplier.supplier_name}


@whitelist()
def get_supplier_history(supplier: str) -> dict:
    """Muestra documentos de compra y el desempeño global de los artículos comprados."""
    import frappe

    supplier_name = str(supplier or "").strip()
    if not supplier_name:
        frappe.throw("Selecciona un proveedor.")
    supplier_doc = frappe.get_doc("Supplier", supplier_name)
    _require_permission("Supplier", "read", supplier_doc)

    result = {
        "supplier": supplier_doc.name,
        "supplier_name": supplier_doc.supplier_name,
        "supplier_group": supplier_doc.supplier_group,
        "country": supplier_doc.country,
        "default_currency": supplier_doc.default_currency,
        "payment_terms": supplier_doc.get("default_payment_terms_template") or supplier_doc.get("payment_terms") or supplier_doc.get("supplier_details") or "",
        "orders": [],
        "receipts": [],
        "invoices": [],
        "contacts": [],
        "products": [],
        "product_sales": [],
        "sales_note": "Las ventas de estos artículos son globales y no se atribuyen a este proveedor.",
    }
    purchase_docs = {
        "Purchase Order": ("orders", ["name", "transaction_date", "status", "currency", "grand_total", "docstatus"]),
        "Purchase Receipt": ("receipts", ["name", "posting_date", "status", "currency", "grand_total", "docstatus"]),
        "Purchase Invoice": ("invoices", ["name", "posting_date", "status", "currency", "grand_total", "docstatus"]),
    }
    receipt_names = []
    for doctype, (key, fields) in purchase_docs.items():
        if not frappe.has_permission(doctype, "read"):
            continue
        date_field = "transaction_date" if doctype == "Purchase Order" else "posting_date"
        result[key] = frappe.get_list(
            doctype,
            filters={"supplier": supplier_name},
            fields=fields,
            order_by=f"{date_field} desc",
            page_length=200,
        )
        if doctype == "Purchase Receipt":
            receipt_names = [doc.name for doc in result[key]]

    if receipt_names:
        purchase_rows = frappe.get_all(
            "Purchase Receipt Item",
            filters={"parent": ["in", receipt_names], "docstatus": 1},
            fields=["parent", "item_code", "item_name", "qty"],
            limit_page_length=5000,
        )
    else:
        purchase_rows = []
    products: dict[str, dict] = {}
    for row in purchase_rows:
        product = products.setdefault(
            row.item_code,
            {"item_code": row.item_code, "item_name": row.item_name, "received_qty": 0.0, "receipt_line_count": 0},
        )
        product["received_qty"] += float(row.qty or 0)
        product["receipt_line_count"] += 1
    result["products"] = list(products.values())

    if frappe.has_permission("Contact", "read"):
        contact_links = frappe.get_all(
            "Dynamic Link",
            filters={"link_doctype": "Supplier", "link_name": supplier_name, "parenttype": "Contact"},
            fields=["parent"],
            limit_page_length=100,
        )
        contact_names = [row.parent for row in contact_links]
        if contact_names:
            contact_fields = ["name", "first_name"]
            contact_meta = frappe.get_meta("Contact")
            contact_fields.extend(field for field in ("email_id", "mobile_no") if contact_meta.has_field(field))
            result["contacts"] = frappe.get_list(
                "Contact",
                filters={"name": ["in", contact_names]},
                fields=contact_fields,
                page_length=100,
            )

    if products and frappe.has_permission("Sales Invoice", "read"):
        item_codes = list(products)
        placeholders = ", ".join(["%s"] * len(item_codes))
        sales_rows = frappe.db.sql(
            f"""
            SELECT item.item_code, invoice.company, company.default_currency AS currency,
                SUM(item.qty) AS qty, SUM(item.base_net_amount) AS net_amount
            FROM `tabSales Invoice Item` item
            INNER JOIN `tabSales Invoice` invoice ON invoice.name = item.parent
            INNER JOIN `tabCompany` company ON company.name = invoice.company
            WHERE item.item_code IN ({placeholders}) AND invoice.docstatus = 1
            GROUP BY item.item_code, invoice.company, company.default_currency
            """,
            tuple(item_codes),
            as_dict=True,
        )
        result["product_sales"] = sales_rows
    return result


@whitelist(methods=["POST"])
def create_purchase_order(supplier: str, items: str | list[dict], warehouse: str = "", schedule_date: str = "") -> dict:
    """Crea y envía una Purchase Order; no crea Stock Entry ni afecta el stock disponible."""
    import frappe
    from frappe.utils import add_days, today

    _require_permission("Purchase Order", "create")
    _require_permission("Supplier", "read")
    supplier_name = str(supplier or "").strip()
    if not supplier_name:
        frappe.throw("Selecciona un proveedor.")
    supplier_doc = frappe.get_doc("Supplier", supplier_name)
    _require_permission("Supplier", "read", supplier_doc)
    if supplier_doc.disabled:
        frappe.throw("El proveedor está deshabilitado.")

    cleaned_items = _clean_purchase_items(items, warehouse)
    company_by_warehouse: dict[str, str] = {}
    order_items = []
    for row in cleaned_items:
        if not frappe.db.exists("Item", row["item_code"]):
            frappe.throw(f"El artículo {row['item_code']} no existe.")
        warehouse_company = frappe.db.get_value("Warehouse", row["warehouse"], "company")
        if not warehouse_company:
            frappe.throw(f"El almacén {row['warehouse']} no existe o no tiene empresa asignada.")
        company_by_warehouse[row["warehouse"]] = warehouse_company
        order_items.append(
            {
                "item_code": row["item_code"],
                "qty": row["qty"],
                "rate": row["rate"],
                "warehouse": row["warehouse"],
                "schedule_date": schedule_date or add_days(today(), 30),
            }
        )
    companies = set(company_by_warehouse.values())
    if len(companies) != 1:
        frappe.throw("Todas las líneas de una orden deben pertenecer a la misma empresa.")

    order = frappe.get_doc(
        {
            "doctype": "Purchase Order",
            "supplier": supplier_name,
            "company": next(iter(companies)),
            "transaction_date": today(),
            "schedule_date": schedule_date or add_days(today(), 30),
            "items": order_items,
        }
    )
    _require_permission("Purchase Order", "submit", order)
    order.insert()
    order.submit()
    return {
        "ok": True,
        "purchase_order": order.name,
        "supplier": supplier_name,
        "items_count": len(order.items),
        "currency": order.currency,
        "grand_total": order.grand_total,
        "docstatus": order.docstatus,
    }


@whitelist()
def get_open_purchase_order_items(limit: int = 1000) -> list[dict]:
    """Líneas pendientes que se pueden repartir entre uno o varios embarques."""
    import frappe

    _require_permission("Purchase Order", "read")
    _require_permission("Cima Shipment", "read")
    limit = min(max(int(limit or 1000), 1), 2000)
    orders = frappe.get_list(
        "Purchase Order",
        filters={"docstatus": 1},
        fields=["name", "supplier", "company", "currency", "status"],
        order_by="transaction_date asc",
        page_length=1000,
    )
    order_docs = {}
    for row in orders:
        doc = frappe.get_doc("Purchase Order", row.name)
        _require_permission("Purchase Order", "read", doc)
        if doc.status not in {"Closed", "Cancelled", "Completed"}:
            order_docs[row.name] = doc
    if not order_docs:
        return []

    order_names = list(order_docs)
    order_placeholders = ", ".join(["%s"] * len(order_names))
    lines = frappe.db.sql(
        f"""
        SELECT name, parent, item_code, item_name, qty, received_qty, rate, warehouse
        FROM `tabPurchase Order Item`
        WHERE parent IN ({order_placeholders}) AND docstatus = 1
        ORDER BY parent, idx
        LIMIT %s
        """,
        tuple(order_names + [limit]),
        as_dict=True,
    )
    allocations = _get_shipment_allocations([row.name for row in lines])
    open_items = []
    for row in lines:
        po = order_docs.get(row.parent)
        if not po:
            continue
        assigned = sum(
            max(float(allocation.get("qty") or 0) - float(allocation.get("received_qty") or 0), 0.0)
            for allocation in allocations.get(row.name, [])
        )
        available = max(float(row.qty or 0) - float(row.received_qty or 0) - assigned, 0.0)
        if available <= 0.0001:
            continue
        open_items.append(
            {
                "purchase_order": row.parent,
                "purchase_order_item": row.name,
                "supplier": po.supplier,
                "company": po.company,
                "currency": po.currency,
                "item_code": row.item_code,
                "item_name": row.item_name,
                "ordered_qty": float(row.qty or 0),
                "received_qty": float(row.received_qty or 0),
                "assigned_qty": assigned,
                "qty_available": available,
                "rate": float(row.rate or 0),
                "warehouse": row.warehouse,
            }
        )
    return open_items


@whitelist(methods=["POST"])
def create_shipment(payload: str | dict) -> dict:
    """Asigna líneas de una o varias órdenes a un embarque sin mover inventario."""
    import frappe

    _require_permission("Cima Shipment", "create")
    _require_permission("Purchase Order", "read")
    cleaned = _clean_shipment_input(payload)
    if any(charge["expense_account"] for charge in cleaned["charges"]):
        _require_permission("Account", "read")
    requested_lines = cleaned["lines"]
    row_ids = [line["purchase_order_item"] for line in requested_lines]
    purchase_items, orders = _get_purchase_order_rows(row_ids)

    for order_name in sorted(orders):
        frappe.db.sql("SELECT name FROM `tabPurchase Order` WHERE name = %s FOR UPDATE", (order_name,))
    allocations = _get_shipment_allocations(list(set(row_ids)))
    try:
        validate_shipment_allocations(requested_lines, purchase_items, allocations)
    except ValueError as exc:
        frappe.throw(str(exc))

    companies = {order.company for order in orders.values()}
    if len(companies) != 1:
        frappe.throw("Un embarque solo puede consolidar órdenes de una misma empresa.")

    shipment = frappe.get_doc(
        {
            "doctype": "Cima Shipment",
            "company": next(iter(companies)),
            "carrier": cleaned["carrier"],
            "tracking_number": cleaned["tracking_number"],
            "tracking_unavailable_reason": cleaned["tracking_unavailable_reason"],
            "eta": cleaned["eta"] or None,
            "total_cbm": cleaned["total_cbm"],
            "status": cleaned["status"],
            "allocation_basis": cleaned["allocation_basis"],
            "notes": cleaned["notes"],
            "items": [
                {
                    "purchase_order": purchase_items[line["purchase_order_item"]].purchase_order,
                    "purchase_order_item": line["purchase_order_item"],
                    "item_code": line["item_code"],
                    "qty": line["qty"],
                    "cbm": line.get("cbm", 0),
                    "warehouse": line["warehouse"] or purchase_items[line["purchase_order_item"]].warehouse,
                }
                for line in requested_lines
            ],
            "charges": cleaned["charges"],
        }
    )
    _record_shipment_event(shipment, "Embarque creado", f"Estado inicial: {cleaned['status']}.")
    shipment.insert()
    return {"ok": True, "shipment": shipment.name, "status": shipment.status, "items_count": len(shipment.items)}


@whitelist()
def get_shipments(limit: int = 100) -> list[dict]:
    import frappe

    _require_permission("Cima Shipment", "read")
    limit = min(max(int(limit or 100), 1), 500)
    shipment_meta = frappe.get_meta("Cima Shipment")
    line_meta = frappe.get_meta("Cima Shipment Line")
    shipment_fields = [
        "name", "company", "carrier", "tracking_number", "tracking_unavailable_reason",
        "eta", "status", "receipt_status", "allocation_basis", "modified",
    ]
    if shipment_meta and shipment_meta.has_field("total_cbm"):
        shipment_fields.append("total_cbm")
    line_fields = ["name", "purchase_order", "purchase_order_item", "item_code", "qty", "warehouse"]
    if line_meta and line_meta.has_field("cbm"):
        line_fields.append("cbm")

    shipment_rows = frappe.get_list(
        "Cima Shipment",
        filters={"status": ["!=", "Cancelado"]},
        fields=shipment_fields,
        order_by="modified desc",
        page_length=limit,
    )
    for row in shipment_rows:
        shipment_doc = frappe.get_doc("Cima Shipment", row.name)
        _require_permission("Cima Shipment", "read", shipment_doc)
        row["total_cbm"] = float(getattr(shipment_doc, "total_cbm", 0) or 0)
        row["charges"] = [
            {
                "charge_type": charge.charge_type,
                "allocation_basis": getattr(charge, "allocation_basis", None) or "",
                "description": charge.description,
                "amount": charge.amount,
                "currency": charge.currency,
                "exchange_rate": charge.exchange_rate,
                "expense_account": charge.expense_account,
            }
            for charge in shipment_doc.charges
        ]
        row["items"] = frappe.get_all(
            "Cima Shipment Line",
            filters={"parent": row.name},
            fields=line_fields,
            order_by="idx asc",
        )
        received = _get_received_quantities([item.name for item in row["items"]])
        for item in row["items"]:
            item["cbm"] = float(item.get("cbm") or 0)
            item["received_qty"] = received.get(item.name, 0)
            item["qty_pending"] = max(float(item.qty or 0) - item["received_qty"], 0)
        row["cost_estimate"] = _build_shipment_cost_estimate(shipment_doc)
    return shipment_rows


@whitelist(methods=["POST"])
def update_shipment(
    shipment: str,
    status: str,
    carrier: str = "",
    tracking_number: str = "",
    tracking_unavailable_reason: str = "",
    eta: str = "",
    notes: str = "",
    total_cbm: float | str | None = None,
) -> dict:
    """Actualiza el seguimiento manual y conserva cada cambio como evento."""
    import frappe
    from frappe.utils import getdate

    doc = frappe.get_doc("Cima Shipment", str(shipment or "").strip())
    _require_permission("Cima Shipment", "write", doc)
    normalized_status = str(status or "").strip()
    if normalized_status not in {
        "Borrador", "En tránsito", "Llegado a puerto", "En aduana", "En destino", "Incidente", "Cancelado",
    }:
        frappe.throw("El estado del embarque no es válido.")
    normalized_eta = str(eta or "").strip()
    if normalized_eta:
        try:
            normalized_eta = str(getdate(normalized_eta))
        except Exception:
            frappe.throw("La fecha estimada de llegada no es válida.")
    if normalized_status == "En tránsito" and not str(tracking_number or "").strip() and not str(tracking_unavailable_reason or "").strip():
        frappe.throw("Para pasar a En tránsito indica el tracking o explica por qué el transportista no lo proporciona.")

    old_values = {
        "status": doc.status,
        "carrier": doc.carrier,
        "tracking_number": doc.tracking_number,
        "tracking_unavailable_reason": doc.tracking_unavailable_reason,
        "eta": str(doc.eta or ""),
    }
    doc.status = normalized_status
    doc.carrier = str(carrier or "").strip()
    doc.tracking_number = str(tracking_number or "").strip()
    doc.tracking_unavailable_reason = str(tracking_unavailable_reason or "").strip()
    doc.eta = normalized_eta or None
    if total_cbm not in (None, ""):
        try:
            cbm_val = float(total_cbm)
            if cbm_val < 0:
                raise ValueError
            doc.total_cbm = round(cbm_val, 6)
        except (TypeError, ValueError):
            frappe.throw("El CBM total del flete debe ser un número no negativo.")
    doc.notes = str(notes or "").strip()
    labels = {
        "status": "Estado",
        "carrier": "Naviera / Transportista",
        "tracking_number": "Tracking",
        "tracking_unavailable_reason": "Motivo sin tracking",
        "eta": "ETA",
    }
    changes = [
        f"{labels[key]}: {old_values[key] or '—'} → {str(getattr(doc, key) or '') or '—'}"
        for key in labels
        if old_values[key] != str(getattr(doc, key) or "")
    ]
    if changes:
        _record_shipment_event(doc, "Seguimiento actualizado", "; ".join(changes))
    doc.save()
    return {"ok": True, "shipment": doc.name, "status": doc.status}


@whitelist()
def get_shipment_cost_estimate(shipment: str) -> dict:
    import frappe

    doc = frappe.get_doc("Cima Shipment", str(shipment or "").strip())
    _require_permission("Cima Shipment", "read", doc)
    estimate = _build_shipment_cost_estimate(doc)
    estimate["shipment"] = doc.name
    estimate["allocation_basis"] = doc.allocation_basis
    return estimate


@whitelist(methods=["POST"])
def update_shipment_costs(
    shipment: str,
    charges: str | list[dict],
    allocation_basis: str = "volume",
    total_cbm: float | str | None = None,
    line_cbms: str | dict | list[dict] | None = None,
) -> dict:
    import frappe

    doc = frappe.get_doc("Cima Shipment", str(shipment or "").strip())
    _require_permission("Cima Shipment", "write", doc)
    normalized_charges = _parse_json(charges, "cargos")
    if normalized_charges and not frappe.has_permission("Account", "read"):
        frappe.throw("No tienes permiso para consultar cuentas de gasto.", frappe.PermissionError)

    cbm_map: dict[str, float] = {}
    if line_cbms not in (None, ""):
        parsed_cbms = _parse_json(line_cbms, "CBM por línea")
        if isinstance(parsed_cbms, dict):
            for k, v in parsed_cbms.items():
                cbm_map[str(k)] = float(v or 0)
        elif isinstance(parsed_cbms, list):
            for row in parsed_cbms:
                if isinstance(row, dict) and row.get("shipment_line"):
                    cbm_map[str(row["shipment_line"])] = float(row.get("cbm") or 0)

    data = {
        "status": doc.status,
        "carrier": doc.carrier,
        "tracking_number": doc.tracking_number,
        "tracking_unavailable_reason": doc.tracking_unavailable_reason,
        "eta": str(doc.eta or ""),
        "total_cbm": float(total_cbm) if total_cbm not in (None, "") else float(getattr(doc, "total_cbm", 0) or 0),
        "allocation_basis": allocation_basis,
        "charges": normalized_charges,
        "lines": [
            {
                "purchase_order": line.purchase_order,
                "purchase_order_item": line.purchase_order_item,
                "item_code": line.item_code,
                "qty": line.qty,
                "cbm": cbm_map[line.name] if line.name in cbm_map else float(getattr(line, "cbm", 0) or 0),
                "warehouse": line.warehouse,
            }
            for line in doc.items
        ],
    }
    cleaned = _clean_shipment_input(data)
    before = [
        (
            charge.charge_type, getattr(charge, "allocation_basis", None) or "",
            charge.description, charge.amount, charge.currency, charge.exchange_rate, charge.expense_account,
        )
        for charge in doc.charges
    ]
    after = [
        (
            charge["charge_type"], charge.get("allocation_basis") or "",
            charge["description"], charge["amount"],
            charge["currency"], charge["exchange_rate"], charge["expense_account"],
        )
        for charge in cleaned["charges"]
    ]
    old_basis = doc.allocation_basis
    old_total_cbm = float(getattr(doc, "total_cbm", 0) or 0)
    doc.allocation_basis = cleaned["allocation_basis"]
    doc.total_cbm = cleaned["total_cbm"]
    cbm_changed = old_total_cbm != cleaned["total_cbm"]
    for line, cleaned_line in zip(doc.items, cleaned["lines"]):
        if float(getattr(line, "cbm", 0) or 0) != cleaned_line["cbm"]:
            line.cbm = cleaned_line["cbm"]
            cbm_changed = True
    doc.charges = []
    for charge in cleaned["charges"]:
        doc.append("charges", charge)
    if before != after or old_basis != doc.allocation_basis or cbm_changed:
        _record_shipment_event(
            doc,
            "Costos estimados actualizados",
            f"Base de reparto: {doc.allocation_basis}; CBM total: {doc.total_cbm:g}; cargos configurados: {len(after)}.",
        )
    doc.save()
    return {"ok": True, "shipment": doc.name, "cost_estimate": _build_shipment_cost_estimate(doc)}


@whitelist(methods=["POST"])
def receive_shipment(shipment: str, request_id: str, lines: str | list[dict]) -> dict:
    """Creates submitted Purchase Receipts from native Purchase Orders; retries are idempotent."""
    import frappe
    from erpnext.buying.doctype.purchase_order.mapper import make_purchase_receipt
    from frappe.utils import today

    _require_permission("Purchase Receipt", "create")
    _require_permission("Purchase Receipt", "submit")
    _require_permission("Purchase Receipt", "read")
    shipment_name = str(shipment or "").strip()
    doc = frappe.get_doc("Cima Shipment", shipment_name)
    _require_permission("Cima Shipment", "write", doc)
    try:
        normalized_request_id = validate_receipt_request_id(request_id)
    except ValueError as exc:
        frappe.throw(str(exc))
    requested_rows = _parse_json(lines, "líneas de recepción")
    if not isinstance(requested_rows, list) or not requested_rows:
        frappe.throw("Selecciona cantidades para recibir.")

    frappe.db.sql("SELECT name FROM `tabCima Shipment` WHERE name = %s FOR UPDATE", (shipment_name,))
    doc.reload()
    if doc.status == "Cancelado":
        frappe.throw("No se puede recibir un embarque cancelado.")
    shipment_lines = {line.name: line for line in doc.items}
    requested_by_order: dict[str, list[dict]] = {}
    order_docs = {}
    requested_line_ids = set()
    for row in requested_rows:
        if not isinstance(row, dict):
            frappe.throw("Una línea de recepción no es válida.")
        line_id = str(row.get("shipment_line") or "").strip()
        if line_id in requested_line_ids:
            frappe.throw("Cada línea de embarque debe aparecer una sola vez por recepción.")
        requested_line_ids.add(line_id)
        shipment_line = shipment_lines.get(line_id)
        if not shipment_line:
            frappe.throw(f"La línea {line_id} no pertenece al embarque {doc.name}.")
        if shipment_line.purchase_order not in order_docs:
            order_doc = frappe.get_doc("Purchase Order", shipment_line.purchase_order)
            _require_permission("Purchase Order", "read", order_doc)
            order_docs[shipment_line.purchase_order] = order_doc
        order_doc = order_docs[shipment_line.purchase_order]
        if order_doc.docstatus != 1 or order_doc.company != doc.company:
            frappe.throw(f"La orden {order_doc.name} no está enviada o no pertenece a la empresa del embarque.")
        requested_by_order.setdefault(order_doc.name, []).append(
            {"shipment_line": line_id, "qty": row.get("qty")}
        )

    for order_name in sorted(order_docs):
        frappe.db.sql("SELECT name FROM `tabPurchase Order` WHERE name = %s FOR UPDATE", (order_name,))
    for order_doc in order_docs.values():
        order_doc.reload()

    request_keys = {
        order_name: hashlib.sha256(f"{shipment_name}:{normalized_request_id}:{order_name}".encode("utf-8")).hexdigest()
        for order_name in requested_by_order
    }
    existing_receipts = {}
    for order_name, idempotency_key in request_keys.items():
        existing_name = frappe.db.get_value(
            "Purchase Receipt", {"cima_receipt_request_id": idempotency_key}, "name"
        )
        if existing_name:
            existing_doc = frappe.get_doc("Purchase Receipt", existing_name)
            _require_permission("Purchase Receipt", "read", existing_doc)
            existing_receipts[order_name] = existing_doc

    new_requested_rows = [
        row
        for order_name, order_rows in requested_by_order.items()
        if order_name not in existing_receipts
        for row in order_rows
    ]
    receipt_names = [existing_doc.name for existing_doc in existing_receipts.values()]
    if new_requested_rows:
        line_ids = [line.name for line in doc.items]
        received_by_line = _get_received_quantities(line_ids)
        po_item_ids = list({shipment_lines[row["shipment_line"]].purchase_order_item for row in new_requested_rows})
        other_allocations = _get_shipment_allocations(po_item_ids, exclude_shipment=doc.name)
        po_item_rows = {}
        for item_id in po_item_ids:
            po_item_rows[item_id] = frappe.db.get_value(
                "Purchase Order Item", item_id, ["qty", "received_qty"], as_dict=True
            )
        pending_by_line = {}
        for line in doc.items:
            po_item = po_item_rows.get(line.purchase_order_item)
            if not po_item:
                continue
            other_outstanding = sum(
                max(float(allocation.get("qty") or 0) - float(allocation.get("received_qty") or 0), 0)
                for allocation in other_allocations.get(line.purchase_order_item, [])
            )
            order_remaining = max(
                float(po_item.qty or 0) - float(po_item.received_qty or 0) - other_outstanding,
                0,
            )
            line_remaining = max(float(line.qty or 0) - received_by_line.get(line.name, 0), 0)
            pending_by_line[line.name] = min(line_remaining, order_remaining)
        try:
            normalized_lines = validate_receipt_lines(new_requested_rows, pending_by_line)
        except ValueError as exc:
            frappe.throw(str(exc))

        lines_by_order: dict[str, list[dict]] = {}
        line_lookup = {row["shipment_line"]: row for row in normalized_lines}
        for order_name, order_rows in requested_by_order.items():
            if order_name in existing_receipts:
                continue
            lines_by_order[order_name] = order_rows

        for order_name, order_rows in lines_by_order.items():
            receipt_doc = make_purchase_receipt(order_name)
            mapped_items = {item.purchase_order_item: item for item in receipt_doc.items}
            selected_items = []
            po_doc = order_docs[order_name]
            for row in order_rows:
                shipment_line = shipment_lines[row["shipment_line"]]
                receipt_item = mapped_items.get(shipment_line.purchase_order_item)
                if not receipt_item:
                    frappe.throw(
                        f"La línea {shipment_line.purchase_order_item} ya no está disponible para recibir desde {order_name}."
                    )
                receipt_item.qty = line_lookup[row["shipment_line"]]["qty"]
                receipt_item.warehouse = shipment_line.warehouse
                receipt_item.cima_shipment_line = shipment_line.name
                selected_items.append(receipt_item)

            receipt_doc.set("items", selected_items)
            receipt_doc.posting_date = today()
            receipt_doc.cima_shipment = doc.name
            receipt_doc.cima_receipt_request_id = request_keys[order_name]
            _require_permission("Purchase Receipt", "submit", receipt_doc)
            receipt_doc.insert()
            receipt_doc.submit()
            receipt_names.append(receipt_doc.name)

    doc.reload()
    return {
        "ok": True,
        "shipment": doc.name,
        "receipt_status": doc.receipt_status,
        "purchase_receipts": receipt_names,
        "replayed": bool(existing_receipts) and not new_requested_rows,
        "cost_estimate": _build_shipment_cost_estimate(doc),
    }


def update_shipment_receipt_totals(doc, method=None) -> None:
    """Keep the shipment's displayed received totals synchronized with submitted native receipts."""
    import frappe

    shipment_name = doc.get("cima_shipment")
    if not shipment_name:
        return
    shipment = frappe.get_doc("Cima Shipment", shipment_name)
    received_by_line = _get_received_quantities([line.name for line in shipment.items])
    for line in shipment.items:
        line.received_qty = received_by_line.get(line.name, 0)

    if shipment.items and all(float(line.qty or 0) - float(line.received_qty or 0) <= 0.0001 for line in shipment.items):
        shipment.receipt_status = "Recibido total"
    elif any(float(line.received_qty or 0) > 0 for line in shipment.items):
        shipment.receipt_status = "Recibido parcial"
    else:
        shipment.receipt_status = "Pendiente"

    event_type = "Recepción confirmada" if method == "on_submit" else "Recepción cancelada"
    _record_shipment_event(shipment, event_type, f"{doc.name}; estado de recepción: {shipment.receipt_status}.")
    shipment.save(ignore_permissions=True)


def _lcv_manual_schema() -> tuple[dict | None, str]:
    import frappe

    try:
        voucher_meta = frappe.get_meta("Landed Cost Voucher")
        distribution_field = voucher_meta.get_field("distribute_charges_based_on")
        receipt_table = voucher_meta.get_field("purchase_receipts")
        item_table = voucher_meta.get_field("items")
        tax_table = voucher_meta.get_field("taxes")
        if not distribution_field or "Distribute Manually" not in (distribution_field.options or "").splitlines():
            return None, "Esta versión de ERPNext no ofrece reparto manual de cargos por ítem."
        if not receipt_table or not item_table or not tax_table:
            return None, "El Landed Cost Voucher instalado no tiene las tablas de recepciones, artículos y cargos esperadas."

        receipt_meta = frappe.get_meta(receipt_table.options)
        item_meta = frappe.get_meta(item_table.options)
        tax_meta = frappe.get_meta(tax_table.options)
        required_item_fields = {
            "item_code", "receipt_document_type", "receipt_document", "purchase_receipt_item",
            "qty", "rate", "amount", "applicable_charges",
        }
        if not required_item_fields.issubset({field.fieldname for field in item_meta.fields}):
            return None, "El artículo de Landed Cost Voucher no permite imputar cargos y enlazar la fila de recepción."
        if not {"receipt_document_type", "receipt_document"}.issubset({field.fieldname for field in receipt_meta.fields}):
            return None, "El Landed Cost Voucher no permite enlazar las recepciones ERPNext."
        required_tax_fields = {"description", "amount", "expense_account", "account_currency", "exchange_rate", "base_amount"}
        if not required_tax_fields.issubset({field.fieldname for field in tax_meta.fields}):
            return None, "La tabla de cargos no expone las cuentas, monedas y montos necesarios para conciliar el flete."
        required_header_fields = {"company", "posting_date", "distribute_charges_based_on", "cima_shipment", "cima_lcv_receipt_hash"}
        if not required_header_fields.issubset({field.fieldname for field in voucher_meta.fields}):
            return None, "Faltan campos de trazabilidad o control en Landed Cost Voucher; sincroniza los Custom Fields primero."
        return {
            "receipt_table": receipt_table.options,
            "item_table": item_table.options,
            "tax_table": tax_table.options,
        }, ""
    except Exception:
        return None, "No se pudo verificar el esquema de Landed Cost Voucher; el costo permanece como estimación."


@whitelist(methods=["POST"])
def create_landed_cost_voucher_draft(shipment: str) -> dict:
    """Create an exact manual-allocation LCV draft; never submit or alter valuation automatically."""
    import frappe
    from frappe.utils import today

    _require_permission("Landed Cost Voucher", "read")
    _require_permission("Landed Cost Voucher", "create")
    _require_permission("Purchase Receipt", "read")
    _require_permission("Account", "read")
    shipment_name = str(shipment or "").strip()
    doc = frappe.get_doc("Cima Shipment", shipment_name)
    _require_permission("Cima Shipment", "read", doc)
    frappe.db.sql("SELECT name FROM `tabCima Shipment` WHERE name = %s FOR UPDATE", (shipment_name,))
    doc.reload()

    schema, schema_warning = _lcv_manual_schema()
    if not schema:
        return {"ok": False, "estimate_only": True, "warning": schema_warning}
    if doc.status == "Cancelado":
        frappe.throw("No se puede valorar un embarque cancelado.")

    company_currency = frappe.db.get_value("Company", doc.company, "default_currency") or ""
    charge_rows = [charge for charge in doc.charges if float(charge.amount or 0) > 0]
    if not charge_rows:
        frappe.throw("Registra primero al menos un cargo de flete o importación.")
    for charge in charge_rows:
        if not charge.expense_account:
            frappe.throw(f"Asigna una cuenta de gasto aprobada al cargo {charge.description or charge.charge_type}.")
        account = frappe.db.get_value(
            "Account",
            charge.expense_account,
            ["company", "is_group", "root_type", "account_currency"],
            as_dict=True,
        )
        if (
            not account
            or account.company != doc.company
            or account.is_group
            or account.root_type != "Expense"
            or account.account_currency not in {None, "", company_currency}
        ):
            frappe.throw(
                f"La cuenta {charge.expense_account} debe ser imputable, de gasto y usar la moneda de la empresa para crear el borrador."
            )

    receipts = frappe.get_list(
        "Purchase Receipt",
        filters={"cima_shipment": doc.name, "docstatus": 1, "is_return": 0},
        fields=["name", "company", "supplier", "posting_date", "grand_total"],
        order_by="posting_date asc, name asc",
        page_length=1000,
    )
    if not receipts:
        frappe.throw("Primero registra y envía al menos una Purchase Receipt para este embarque.")

    vouchers = frappe.get_list(
        "Landed Cost Voucher",
        filters={"cima_shipment": doc.name, "docstatus": ["<", 2]},
        fields=["name", "docstatus", "cima_lcv_receipt_hash"],
        order_by="modified desc",
        page_length=500,
    )
    linked_receipts = set()
    if vouchers:
        voucher_names = [voucher.name for voucher in vouchers]
        voucher_receipts = frappe.get_all(
            schema["receipt_table"],
            filters={"parent": ["in", voucher_names]},
            fields=["parent", "receipt_document_type", "receipt_document"],
            limit_page_length=5000,
        )
        linked_receipts = {
            row.receipt_document
            for row in voucher_receipts
            if row.receipt_document_type == "Purchase Receipt" and row.receipt_document
        }
    uncosted_receipts = [receipt for receipt in receipts if receipt.name not in linked_receipts]
    open_drafts = [voucher for voucher in vouchers if int(voucher.docstatus or 0) == 0]
    if not uncosted_receipts:
        if vouchers:
            latest = frappe.get_doc("Landed Cost Voucher", vouchers[0].name)
            _require_permission("Landed Cost Voucher", "read", latest)
            return {
                "ok": True,
                "reused": True,
                "landed_cost_voucher": latest.name,
                "docstatus": latest.docstatus,
                "warning": "Las recepciones de este embarque ya están vinculadas a un Landed Cost Voucher.",
            }
        frappe.throw("No hay recepciones nuevas para asociar a un costo puesto en almacén.")
    if open_drafts:
        frappe.throw(
            f"El borrador {open_drafts[0].name} sigue abierto. Envíalo o cancélalo antes de valorar nuevas recepciones."
        )

    receipt_names = sorted(receipt.name for receipt in uncosted_receipts)
    receipt_hash = hashlib.sha256(f"{doc.name}|{'|'.join(receipt_names)}".encode("utf-8")).hexdigest()
    receipt_items = frappe.get_all(
        "Purchase Receipt Item",
        filters={"parent": ["in", receipt_names], "docstatus": 1},
        fields=[
            "name", "parent", "item_code", "qty", "base_rate", "base_amount", "warehouse",
            "cima_shipment_line", "landed_cost_voucher_amount",
        ],
        order_by="parent asc, idx asc",
        limit_page_length=10000,
    )
    if not receipt_items:
        frappe.throw("Las recepciones no tienen líneas de inventario para valorar.")

    receipt_qty_by_line: dict[str, float] = {}
    previous_costed_qty_by_line: dict[str, float] = {}
    for row in receipt_items:
        if not row.cima_shipment_line:
            frappe.throw(f"La línea de Purchase Receipt {row.name} no conserva su referencia al embarque.")
        if float(row.landed_cost_voucher_amount or 0) > 0:
            frappe.throw(f"La línea de recepción {row.name} ya tiene costo liquidado; no se duplicará su valoración.")
        if row.parent in receipt_names:
            receipt_qty_by_line[row.cima_shipment_line] = (
                receipt_qty_by_line.get(row.cima_shipment_line, 0) + float(row.qty or 0)
            )

    already_costed_receipt_names = sorted(linked_receipts)
    if already_costed_receipt_names:
        previous_rows = frappe.get_all(
            "Purchase Receipt Item",
            filters={"parent": ["in", already_costed_receipt_names], "docstatus": 1},
            fields=["cima_shipment_line", "qty"],
            limit_page_length=10000,
        )
        for row in previous_rows:
            if row.cima_shipment_line:
                previous_costed_qty_by_line[row.cima_shipment_line] = (
                    previous_costed_qty_by_line.get(row.cima_shipment_line, 0) + float(row.qty or 0)
                )

    cost_lines, _ = _get_shipment_cost_lines(doc)
    for line in cost_lines:
        line["already_received_qty"] = previous_costed_qty_by_line.get(line["line_id"], 0)
    charge_inputs = [
        {
            "charge_type": getattr(charge, "charge_type", None) or "Flete",
            "allocation_basis": getattr(charge, "allocation_basis", None) or "",
            "description": charge.description or charge.charge_type,
            "amount": charge.amount,
            "currency": charge.currency,
            "exchange_rate": charge.exchange_rate,
        }
        for charge in charge_rows
    ]
    try:
        allocation = allocate_freight(
            cost_lines,
            charge_inputs,
            basis=doc.allocation_basis or "volume",
            receipt_quantities=receipt_qty_by_line,
            base_currency=company_currency,
            total_cbm=float(getattr(doc, "total_cbm", 0) or 0),
        )
    except ValueError as exc:
        frappe.throw(f"No se puede crear el LCV con el reparto actual: {exc}")

    charge_by_line: dict[str, Decimal] = {}
    for charge in allocation["charges"]:
        for share in charge["allocations"]:
            line_id = share["line_id"]
            charge_by_line[line_id] = charge_by_line.get(line_id, Decimal(0)) + Decimal(str(share["received"]))

    receipt_lines_by_shipment_line: dict[str, list[object]] = {}
    for row in receipt_items:
        receipt_lines_by_shipment_line.setdefault(row.cima_shipment_line, []).append(row)

    precision = 2
    item_rows = []
    for line_id, rows in receipt_lines_by_shipment_line.items():
        line_charge_total = charge_by_line.get(line_id, Decimal(0))
        qty_total = sum((Decimal(str(row.qty or 0)) for row in rows), Decimal(0))
        if qty_total <= 0:
            frappe.throw(f"La línea {line_id} no tiene cantidad recibida válida para imputar.")
        allocated_so_far = Decimal(0)
        for index, row in enumerate(rows):
            if index == len(rows) - 1:
                applicable_charges = line_charge_total - allocated_so_far
            else:
                applicable_charges = (line_charge_total * Decimal(str(row.qty or 0)) / qty_total).quantize(
                    Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP
                )
                allocated_so_far += applicable_charges
            item_rows.append(
                {
                    "item_code": row.item_code,
                    "receipt_document_type": "Purchase Receipt",
                    "receipt_document": row.parent,
                    "purchase_receipt_item": row.name,
                    "qty": row.qty,
                    "rate": row.base_rate,
                    "amount": row.base_amount,
                    "applicable_charges": float(applicable_charges),
                    "description": row.item_code,
                }
            )

    tax_rows = []
    for charge, allocation_charge in zip(charge_rows, allocation["charges"]):
        amount = Decimal(str(allocation_charge["received_amount"])).quantize(
            Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP
        )
        if amount <= 0:
            continue
        tax_rows.append(
            {
                "description": charge.description or charge.charge_type,
                "expense_account": charge.expense_account,
                "account_currency": company_currency,
                "exchange_rate": 1,
                "amount": float(amount),
                "base_amount": float(amount),
            }
        )

    item_charge_total = sum((Decimal(str(row["applicable_charges"])) for row in item_rows), Decimal(0))
    tax_charge_total = sum((Decimal(str(row["base_amount"])) for row in tax_rows), Decimal(0))
    if item_charge_total != tax_charge_total:
        frappe.throw("La suma de cargos por artículo no cuadra con los cargos del Landed Cost Voucher.")
    if not tax_rows:
        frappe.throw("La recepción seleccionada no tiene un monto de flete para liquidar.")

    receipt_links = [
        {
            "receipt_document_type": "Purchase Receipt",
            "receipt_document": receipt.name,
            "supplier": receipt.supplier,
            "posting_date": receipt.posting_date,
            "grand_total": receipt.grand_total,
        }
        for receipt in uncosted_receipts
    ]
    voucher = frappe.get_doc(
        {
            "doctype": "Landed Cost Voucher",
            "company": doc.company,
            "posting_date": today(),
            "distribute_charges_based_on": "Distribute Manually",
            "purchase_receipts": receipt_links,
            "items": item_rows,
            "taxes": tax_rows,
            "cima_shipment": doc.name,
            "cima_lcv_receipt_hash": receipt_hash,
        }
    )
    _require_permission("Landed Cost Voucher", "create", voucher)
    voucher.insert()
    return {
        "ok": True,
        "landed_cost_voucher": voucher.name,
        "docstatus": voucher.docstatus,
        "receipt_names": receipt_names,
        "basis_applied": allocation["basis_applied"],
        "warnings": allocation["warnings"],
        "total_landed_cost": float(tax_charge_total),
        "currency": company_currency,
        "submitted": False,
    }


@whitelist()
def download_products_in_transit_pdf() -> None:
    """Download a non-persistent, allowlisted PDF for customer sharing."""
    import frappe
    from frappe.utils import get_url, today
    from frappe.utils.pdf import get_pdf

    _require_permission("Cima Shipment", "read")
    _require_permission("Purchase Order", "read")
    _require_permission("Item", "read")
    shipments = frappe.get_list(
        "Cima Shipment",
        filters={"status": ["!=", "Cancelado"]},
        fields=["name", "eta"],
        order_by="eta asc, modified desc",
        page_length=1000,
    )
    if not shipments:
        pdf_items = []
    else:
        shipment_by_name = {shipment.name: shipment for shipment in shipments}
        shipment_lines = frappe.get_all(
            "Cima Shipment Line",
            filters={"parent": ["in", list(shipment_by_name)]},
            fields=["name", "parent", "item_code", "qty"],
            order_by="parent asc, idx asc",
            limit_page_length=10000,
        )
        received_by_line = _get_received_quantities([line.name for line in shipment_lines])
        item_codes = sorted({line.item_code for line in shipment_lines if line.item_code})
        item_rows = frappe.get_list(
            "Item",
            filters={"item_code": ["in", item_codes], "disabled": 0},
            fields=["item_code", "item_name"],
            page_length=10000,
        ) if item_codes else []
        item_by_code = {item.item_code: item for item in item_rows}

        website_images = {}
        if item_codes and frappe.db.table_exists("Website Item"):
            for website_item in frappe.get_all(
                "Website Item",
                filters={"item_code": ["in", item_codes], "published": 1},
                fields=["item_code", "website_image"],
                order_by="modified desc",
                limit_page_length=10000,
            ):
                if website_item.website_image and website_item.item_code not in website_images:
                    website_images[website_item.item_code] = website_item.website_image

        grouped_items: dict[tuple[str, str], dict] = {}
        for line in shipment_lines:
            pending_qty = max(float(line.qty or 0) - received_by_line.get(line.name, 0), 0)
            item = item_by_code.get(line.item_code)
            if pending_qty <= 0 or not item:
                continue
            eta = str(shipment_by_name[line.parent].eta or "")
            key = (line.item_code, eta)
            product = grouped_items.setdefault(
                key,
                {
                    "item_code": line.item_code,
                    "item_name": item.item_name,
                    "qty_pending": 0.0,
                    "eta": eta,
                    "website_image": website_images.get(line.item_code, ""),
                },
            )
            product["qty_pending"] += pending_qty
        pdf_items = list(grouped_items.values())

    html = build_products_in_transit_pdf_html(pdf_items, generated_on=today())
    pdf_content = get_pdf(html)
    frappe.local.response.filename = f"productos-en-camino-{today()}.pdf"
    frappe.local.response.filecontent = pdf_content
    frappe.local.response.type = "pdf"