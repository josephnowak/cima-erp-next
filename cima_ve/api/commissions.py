from __future__ import annotations

import base64
import json
import os

from cima_ve.api._compat import whitelist
from cima_ve.services.commissions_service import (
    ADVANCE_CATEGORIES,
    COMMISSION_OFFSET_METHOD,
    PAYOUT_TYPE_ADVANCE,
    PAYOUT_TYPE_SETTLEMENT,
    build_commission_receipt_html,
    build_staff_receivables_summary,
    classify_commission_notes,
    compute_payout_settlement,
    resolve_commission_accounts,
    summarize_payout_history,
)
from cima_ve.services.delivery_note_service import (
    get_payment_method_currency,
    is_cash_payment_method,
)

ALLOWED_COMMISSION_ROLES = ["System Manager", "Accounts Manager", "Sales Manager"]
COMMISSION_BILL_CATEGORY = "Comisiones de Vendedores"
COMMISSION_BILL_GROUP = "Nómina y Personal"
EXCLUDED_STAFF_USERS = {
    "administrator",
    "guest",
    "integration@api.com",
    "cimaelectronicvecaja@gmail.com",
}


def _require_commission_access() -> None:
    import frappe

    frappe.only_for(ALLOWED_COMMISSION_ROLES)


def _get_default_company() -> str:
    import frappe

    companies = frappe.get_all("Company", pluck="name", order_by="creation asc", limit_page_length=1)
    return companies[0] if companies else ""


def _map_bill_payment_method(method: str) -> str:
    low = (method or "").strip().lower()
    if "zelle" in low:
        return "Zelle"
    if "móvil" in low or "movil" in low or "efectivo bs" in low:
        return "Pago Móvil / Bs"
    if "transf" in low:
        return "Transferencia"
    if "cashea" in low:
        return "Cashea"
    if "punto" in low:
        return "Punto de Venta"
    if "efectivo" in low or "contado" in low or "cash" in low:
        return "Contado USD"
    return "Otro"


def _get_settled_delivery_note_keys() -> set[tuple[str, str]]:
    """Devuelve el conjunto de (delivery_note, seller_user.lower()) ya liquidados en pagos activos.
    Usar la pareja (nota, vendedor) permite liquidar independientemente la mitad de cada vendedor
    en ventas compartidas entre 2 vendedores."""
    import frappe

    if not frappe.db.table_exists("Cima Commission Payout"):
        return set()
    rows = frappe.db.sql(
        """
        SELECT DISTINCT i.delivery_note, LOWER(COALESCE(p.seller_user, '')) AS seller_user
        FROM `tabCima Commission Payout Item` i
        INNER JOIN `tabCima Commission Payout` p ON p.name = i.parent
        WHERE p.status = 'Pagada' AND i.delivery_note IS NOT NULL AND i.delivery_note != ''
        """,
        as_dict=True,
    )
    return {
        (str(r["delivery_note"]).strip(), str(r.get("seller_user") or "").strip().lower())
        for r in (rows or [])
        if r.get("delivery_note")
    }


def _get_settled_delivery_note_names() -> set[str]:
    return {dn for dn, _seller in _get_settled_delivery_note_keys()}


def _get_payout_records(seller: str = "") -> list[dict]:
    import frappe

    if not frappe.db.table_exists("Cima Commission Payout"):
        return []
    filters: dict = {}
    if (seller or "").strip():
        filters["seller_user"] = seller.strip()
    payout_meta = frappe.get_meta("Cima Commission Payout")
    fields = [
        "name",
        "payout_type",
        "status",
        "seller_user",
        "seller_name",
        "payout_date",
        "period_from",
        "period_to",
        "gross_commission_usd",
        "advances_deducted_usd",
        "net_paid_usd",
        "advance_remaining_usd",
        "paid_usd_portion",
        "paid_bs_usd_equiv",
        "paid_bs_amount",
        "exchange_rate",
        "payment_method",
        "reference",
        "proof_url",
        "cima_bill",
        "journal_entry",
        "notes",
        "owner",
        "creation",
    ]
    if payout_meta.has_field("advance_category"):
        fields.append("advance_category")
    if payout_meta.has_field("internal_purchases_deducted_usd"):
        fields.append("internal_purchases_deducted_usd")

    payouts = frappe.get_all(
        "Cima Commission Payout",
        filters=filters,
        fields=fields,
        order_by="payout_date desc, creation desc",
        limit_page_length=500,
    )
    if not payouts:
        return []

    names = [p["name"] for p in payouts]
    items_rows = frappe.get_all(
        "Cima Commission Payout Item",
        filters={"parent": ["in", names]},
        fields=[
            "parent",
            "delivery_note",
            "customer_name",
            "posting_date",
            "paid_date",
            "sale_amount_usd",
            "commission_option",
            "commission_usd_total",
            "commission_usd_part",
            "commission_bs_usd_equiv",
            "commission_bs_amount",
            "has_client_proof",
        ],
        order_by="idx asc",
        limit_page_length=2000,
    )
    ded_rows = frappe.get_all(
        "Cima Commission Advance Deduction",
        filters={"parent": ["in", names]},
        fields=["parent", "advance_payout", "deducted_amount_usd"],
        order_by="idx asc",
        limit_page_length=1000,
    )
    int_ded_rows = []
    if frappe.db.table_exists("Cima Commission Internal Deduction"):
        int_ded_rows = frappe.get_all(
            "Cima Commission Internal Deduction",
            filters={"parent": ["in", names]},
            fields=[
                "parent",
                "delivery_note",
                "posting_date",
                "customer",
                "note_total_usd",
                "applied_amount_usd",
                "sales_invoice",
                "payment_entry",
            ],
            order_by="idx asc",
            limit_page_length=1000,
        ) or []
    items_map: dict[str, list[dict]] = {}
    for row in items_rows or []:
        items_map.setdefault(row["parent"], []).append(row)
    ded_map: dict[str, list[dict]] = {}
    for row in ded_rows or []:
        ded_map.setdefault(row["parent"], []).append(row)
    int_ded_map: dict[str, list[dict]] = {}
    for row in int_ded_rows or []:
        int_ded_map.setdefault(row["parent"], []).append(row)

    for p in payouts:
        p.setdefault("advance_category", "")
        p.setdefault("internal_purchases_deducted_usd", 0.0)
        p["items"] = items_map.get(p["name"], [])
        p["deducted_advances"] = ded_map.get(p["name"], [])
        p["deducted_internal_notes"] = int_ded_map.get(p["name"], [])
        p["items_count"] = len(p["items"])
    return payouts


def _get_staff_members_and_links() -> list[dict]:
    import frappe

    users = frappe.get_all(
        "User",
        filters={"enabled": 1, "user_type": "System User"},
        fields=["name", "full_name"],
        order_by="full_name asc, name asc",
        limit_page_length=200,
    ) or []

    links_map: dict[str, dict] = {}
    if frappe.db.table_exists("Cima Staff Account"):
        for row in frappe.get_all(
            "Cima Staff Account",
            fields=["staff_user", "staff_name", "linked_customer", "is_active", "notes"],
            limit_page_length=200,
        ) or []:
            ukey = str(row.get("staff_user") or "").strip().lower()
            if ukey:
                links_map[ukey] = row

    cust_names: dict[str, str] = {}
    linked_cust_ids = sorted({str(v.get("linked_customer") or "").strip() for v in links_map.values() if v.get("linked_customer")})
    if linked_cust_ids:
        for c in frappe.get_all(
            "Customer",
            filters={"name": ["in", linked_cust_ids]},
            fields=["name", "customer_name"],
            limit_page_length=200,
        ) or []:
            cust_names[c["name"]] = c.get("customer_name") or c["name"]

    staff: list[dict] = []
    for u in users:
        uid = str(u.get("name") or "").strip()
        if not uid or uid.lower() in EXCLUDED_STAFF_USERS:
            continue
        link = links_map.get(uid.lower()) or {}
        if link and not int(link.get("is_active") if link.get("is_active") is not None else 1):
            continue
        linked_cust = str(link.get("linked_customer") or "").strip()
        staff.append(
            {
                "user": uid,
                "fullname": (u.get("full_name") or link.get("staff_name") or uid).strip(),
                "linked_customer": linked_cust,
                "linked_customer_name": cust_names.get(linked_cust, linked_cust),
                "notes": (link.get("notes") or "").strip(),
            }
        )
    return staff


def _get_pending_internal_notes_by_customer(customers: list[str]) -> dict[str, list[dict]]:
    import frappe

    clean_custs = sorted({str(c or "").strip() for c in (customers or []) if str(c or "").strip()})
    if not clean_custs:
        return {}
    rows = frappe.db.sql(
        """
        SELECT
            dn.name AS delivery_note,
            dn.customer,
            dn.customer_name,
            dn.posting_date,
            dn.grand_total,
            COALESCE(dn.ve_ne_estado, 'Pendiente') AS ve_ne_estado,
            COALESCE(dn.ve_ne_monto_total, 0) AS ve_ne_monto_total,
            COALESCE(dn.ve_ne_monto_pagado, 0) AS ve_ne_monto_pagado,
            COALESCE(dn.ve_ne_saldo_pendiente, 0) AS ve_ne_saldo_pendiente
        FROM `tabDelivery Note` dn
        WHERE dn.docstatus = 1
          AND dn.customer IN %(customers)s
          AND COALESCE(NULLIF(dn.ve_ne_estado, ''), 'Pendiente') IN ('Pendiente', 'Pago Parcial')
        ORDER BY dn.posting_date ASC, dn.name ASC
        """,
        {"customers": tuple(clean_custs)},
        as_dict=True,
    ) or []

    by_cust: dict[str, list[dict]] = {}
    for r in rows:
        tot = round(float(r.get("ve_ne_monto_total") or 0.0) or float(r.get("grand_total") or 0.0), 2)
        paid = round(float(r.get("ve_ne_monto_pagado") or 0.0), 2)
        rem = round(max(tot - paid, 0.0), 2)
        if rem <= 0.009:
            continue
        by_cust.setdefault(r["customer"], []).append(
            {
                "delivery_note": r["delivery_note"],
                "customer": r["customer"],
                "customer_name": r.get("customer_name") or r["customer"],
                "posting_date": str(r.get("posting_date") or "")[:10],
                "estado": r.get("ve_ne_estado") or "Pendiente",
                "total_to_pay": tot,
                "paid_amount": paid,
                "remaining_amount": rem,
            }
        )
    return by_cust


@whitelist()
def save_staff_customer_link(staff_user: str, linked_customer: str = "", notes: str = "") -> dict:
    """Vincula o desvincula un miembro del equipo con su Cliente interno para cruzar compras al mayor con comisiones."""
    import frappe

    _require_commission_access()

    clean_user = (staff_user or "").strip()
    if not clean_user or not frappe.db.exists("User", clean_user):
        frappe.throw("Usuario del equipo no válido.")
    clean_cust = (linked_customer or "").strip()
    if clean_cust and not frappe.db.exists("Customer", clean_cust):
        frappe.throw(f"No existe el cliente '{clean_cust}'.")

    staff_name = frappe.utils.get_fullname(clean_user) or clean_user
    if frappe.db.exists("Cima Staff Account", clean_user):
        frappe.db.set_value(
            "Cima Staff Account",
            clean_user,
            {
                "staff_name": staff_name,
                "linked_customer": clean_cust or None,
                "is_active": 1,
                "notes": (notes or "").strip(),
            },
        )
    else:
        doc = frappe.get_doc(
            {
                "doctype": "Cima Staff Account",
                "staff_user": clean_user,
                "staff_name": staff_name,
                "linked_customer": clean_cust or None,
                "is_active": 1,
                "notes": (notes or "").strip(),
            }
        )
        doc.flags.ignore_permissions = True
        doc.insert(ignore_permissions=True)

    return {"ok": True, "staff_user": clean_user, "linked_customer": clean_cust}


def _save_proof_attachment(parent_name: str, file_name: str, file_data_base64: str) -> str:
    import frappe

    raw_b64 = (file_data_base64 or "").strip()
    if not raw_b64:
        return ""
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    clean_name = os.path.basename((file_name or "comprobante_comision.png").strip()) or "comprobante_comision.png"
    ext = os.path.splitext(clean_name)[1].lower()
    if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf"}:
        frappe.throw("Formato de comprobante no soportado. Sube PNG, JPG, WEBP o PDF.")
    try:
        content = base64.b64decode(raw_b64)
    except Exception:
        frappe.throw("No se pudo decodificar el archivo adjunto.")
    if len(content) > 5 * 1024 * 1024:
        frappe.throw("El comprobante supera el tamaño máximo permitido de 5 MB.")

    file_doc = frappe.get_doc(
        {
            "doctype": "File",
            "file_name": clean_name,
            "attached_to_doctype": "Cima Commission Payout",
            "attached_to_name": parent_name,
            "is_private": 1,
            "content": content,
        }
    )
    file_doc.flags.ignore_permissions = True
    file_doc.insert(ignore_permissions=True)
    return file_doc.file_url


def _ensure_commission_bill_category() -> str:
    import frappe

    if frappe.db.exists("Cima Bill Category", COMMISSION_BILL_CATEGORY):
        return COMMISSION_BILL_CATEGORY
    cat = frappe.get_doc(
        {
            "doctype": "Cima Bill Category",
            "category_name": COMMISSION_BILL_CATEGORY,
            "parent_group": COMMISSION_BILL_GROUP,
            "description": "Pagos y avances de comisiones de vendedores (generado automáticamente por Comisiones Cima).",
            "is_active": 1,
        }
    )
    cat.flags.ignore_permissions = True
    cat.insert(ignore_permissions=True)
    return cat.name


def _create_linked_cima_bill(
    *,
    payout_name: str,
    payout_type: str,
    seller_name: str,
    payout_date: str,
    amount_usd: float,
    payment_method: str,
    reference: str,
    notes: str,
    advance_category: str = "",
) -> str:
    import frappe

    amt = round(float(amount_usd or 0.0), 2)
    if amt <= 0 or not frappe.db.table_exists("Cima Bill"):
        return ""
    try:
        cat = _ensure_commission_bill_category()
        if payout_type == PAYOUT_TYPE_ADVANCE:
            title_prefix = f"Avance ({advance_category})" if advance_category else "Avance Equipo"
        else:
            title_prefix = "Comisión Semanal"
        bill = frappe.get_doc(
            {
                "doctype": "Cima Bill",
                "bill_title": f"{title_prefix} — {seller_name} ({payout_name})",
                "bill_category": cat,
                "bill_date": payout_date,
                "amount": amt,
                "currency": "USD",
                "payment_method": _map_bill_payment_method(payment_method),
                "status": "Pagada",
                "supplier_name": seller_name,
                "reference_number": (reference or payout_name)[:140],
                "notes": (notes or f"Generado desde {payout_name}").strip(),
            }
        )
        bill.flags.ignore_permissions = True
        bill.insert(ignore_permissions=True)
        return bill.name
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Cima VE Commission Bill Creation Error")
        return ""


def _create_commission_journal_entry_draft(
    *,
    payout_name: str,
    payout_type: str,
    seller_name: str,
    payout_date: str,
    gross_usd: float,
    advances_deducted_usd: float,
    net_paid_usd: float,
    payment_method: str,
    reference: str,
    internal_purchases_deducted_usd: float = 0.0,
) -> str:
    """Crea un borrador de Journal Entry balanceado en ERPNext para control contable de comisiones y cruces internos."""
    import frappe

    company = _get_default_company()
    if not company:
        return ""
    try:
        accounts = frappe.get_all(
            "Account",
            filters={"company": company, "is_group": 0},
            fields=["name", "account_name", "root_type", "account_type", "account_currency"],
            limit_page_length=300,
        )
        resolved = resolve_commission_accounts(payment_method, accounts)
        exp_acc = resolved["expense_account"]
        adv_acc = resolved["advance_account"]
        rec_acc = resolved.get("receivable_account") or adv_acc
        pay_acc = resolved["payment_account"]

        je_rows: list[dict] = []
        if payout_type == PAYOUT_TYPE_ADVANCE:
            amt = round(float(net_paid_usd or 0.0), 2)
            if amt <= 0 or not adv_acc or not pay_acc:
                return ""
            je_rows.append({"account": adv_acc, "debit_in_account_currency": amt, "credit_in_account_currency": 0.0})
            je_rows.append({"account": pay_acc, "debit_in_account_currency": 0.0, "credit_in_account_currency": amt})
        else:
            gross = round(float(gross_usd or 0.0), 2)
            ded = round(float(advances_deducted_usd or 0.0), 2)
            int_ded = round(float(internal_purchases_deducted_usd or 0.0), 2)
            net = round(float(net_paid_usd or 0.0), 2)
            if gross <= 0 or not exp_acc:
                return ""
            if ded > 0 and not adv_acc:
                return ""
            if int_ded > 0 and not rec_acc:
                return ""
            if net > 0 and not pay_acc:
                return ""
            je_rows.append({"account": exp_acc, "debit_in_account_currency": gross, "credit_in_account_currency": 0.0})
            if ded > 0:
                je_rows.append({"account": adv_acc, "debit_in_account_currency": 0.0, "credit_in_account_currency": ded})
            if int_ded > 0:
                je_rows.append({"account": rec_acc, "debit_in_account_currency": 0.0, "credit_in_account_currency": int_ded})
            if net > 0:
                je_rows.append({"account": pay_acc, "debit_in_account_currency": 0.0, "credit_in_account_currency": net})

        total_dr = round(sum(r["debit_in_account_currency"] for r in je_rows), 2)
        total_cr = round(sum(r["credit_in_account_currency"] for r in je_rows), 2)
        if total_dr <= 0 or abs(total_dr - total_cr) > 0.01:
            return ""

        je = frappe.get_doc(
            {
                "doctype": "Journal Entry",
                "voucher_type": "Journal Entry",
                "company": company,
                "posting_date": payout_date,
                "cheque_no": (reference or payout_name)[:140],
                "cheque_date": payout_date,
                "user_remark": f"{payout_type} {payout_name} — {seller_name} ({payment_method})",
                "accounts": je_rows,
            }
        )
        je.flags.ignore_permissions = True
        je.insert(ignore_permissions=True)
        return je.name
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Cima VE Commission Journal Entry Draft Error")
        return ""


@whitelist()
def get_commissions_dashboard(
    from_date: str = "",
    to_date: str = "",
    seller: str = "",
    include_prior_unsettled: int | bool = 1,
    month: str = "",
) -> dict:
    """Panel completo de Comisiones Cima:
    - Comisiones por Pagar (notas cobradas 100% aún sin liquidar al vendedor)
    - Pendientes a Futuro (notas Pendientes y Pago Parcial con tope de avance sugerido)
    - Avances abiertos por descontar
    - Historial pagado semanal y acumulado mensual por vendedor
    """
    import frappe
    from frappe.utils import today
    from cima_ve.api.delivery_notes import _get_delivery_notes, _get_exchange_rate_snapshot

    _require_commission_access()

    include_prior = (
        bool(int(include_prior_unsettled))
        if isinstance(include_prior_unsettled, (int, str)) and str(include_prior_unsettled).strip() != ""
        else bool(include_prior_unsettled)
    )

    dn_data = _get_delivery_notes(status="", seller=(seller or "").strip(), include_items=False)
    all_notes = dn_data.get("notes") or []
    fx = _get_exchange_rate_snapshot()
    bcv_rate = float(fx.get("bcv_rate") or 0.0)
    bs_rate = bcv_rate or float(fx.get("adjusted_rate") or 0.0)

    settled_dns = _get_settled_delivery_note_keys()
    all_payouts = _get_payout_records(seller=(seller or "").strip())
    open_advances = [
        p for p in all_payouts
        if p.get("payout_type") == PAYOUT_TYPE_ADVANCE
        and p.get("status") == "Pagada"
        and float(p.get("advance_remaining_usd") or 0.0) > 0.009
    ]

    classified = classify_commission_notes(
        all_notes,
        settled_dns,
        open_advances,
        from_date=from_date,
        to_date=to_date,
        include_prior_unsettled=include_prior,
        fallback_bs_rate=bs_rate,
        bcv_rate=bs_rate,
        seller_filter=(seller or "").strip(),
    )

    active_month = (month or str(today())[:7]).strip()[:7]
    monthly_summary = summarize_payout_history(all_payouts, month_filter=active_month)

    staff_members = _get_staff_members_and_links()
    linked_customers = [s["linked_customer"] for s in staff_members if s.get("linked_customer")]
    internal_by_customer = _get_pending_internal_notes_by_customer(linked_customers)
    staff_receivables = build_staff_receivables_summary(
        staff_members,
        open_advances,
        internal_by_customer,
        classified["payable_by_seller"],
    )
    rec_by_user = {r["staff_user"].lower(): r for r in staff_receivables["rows"]}
    for b in classified["payable_by_seller"]:
        sr = rec_by_user.get(str(b.get("seller_user") or "").lower()) or {}
        int_notes = sr.get("internal_notes") or []
        int_debt = round(float(sr.get("internal_debt_usd") or 0.0), 2)
        b["linked_customer"] = sr.get("linked_customer") or ""
        b["linked_customer_name"] = sr.get("linked_customer_name") or ""
        b["internal_notes"] = int_notes
        b["internal_notes_count"] = len(int_notes)
        b["internal_debt_usd"] = int_debt
        b["open_advances"] = sr.get("open_advances") or []
        b["suggested_net_usd"] = round(
            max(float(b.get("gross_commission_usd") or 0.0) - float(b.get("open_advances_usd") or 0.0) - int_debt, 0.0),
            2,
        )

    # Collect seller/staff dropdown list from staff + notes + payouts
    seller_map: dict[str, str] = {}
    for st in staff_members:
        if st.get("user"):
            seller_map[st["user"]] = st.get("fullname") or st["user"]
    for s in (dn_data.get("config") or {}).get("sellers") or []:
        if s.get("user") and s["user"] not in seller_map:
            seller_map[s["user"]] = s.get("fullname") or s["user"]
    for p in all_payouts:
        if p.get("seller_user") and p["seller_user"] not in seller_map:
            seller_map[p["seller_user"]] = p.get("seller_name") or p["seller_user"]
    sellers_list = sorted(
        [{"user": u, "fullname": fn} for u, fn in seller_map.items()],
        key=lambda x: x["fullname"].lower(),
    )

    customers_list = frappe.get_all(
        "Customer",
        filters={"disabled": 0},
        fields=["name", "customer_name"],
        order_by="customer_name asc",
        limit_page_length=500,
    ) or []

    return {
        "kpis": {
            **classified["totals"],
            "total_internal_debt_usd": staff_receivables["totals"]["total_internal_debt_usd"],
            "total_staff_debt_usd": staff_receivables["totals"]["total_staff_debt_usd"],
            "month": active_month,
            "month_cash_paid_usd": monthly_summary["total_cash_paid_usd"],
            "bcv_rate": bcv_rate,
            "bs_rate": bs_rate,
        },
        "payable_by_seller": classified["payable_by_seller"],
        "future_by_seller": classified["future_by_seller"],
        "open_advances": open_advances,
        "payouts": all_payouts,
        "monthly_by_seller": monthly_summary["by_seller"],
        "staff_receivables": staff_receivables["rows"],
        "config": {
            "sellers": sellers_list,
            "staff_members": staff_members,
            "advance_categories": list(ADVANCE_CATEGORIES),
            "customers": customers_list,
            "payment_methods": (dn_data.get("config") or {}).get("payment_methods")
            or ["Efectivo USD", "Efectivo Bs", "Pago Móvil / Bs", "Zelle", "Binance Pay", "Transferencia Bancaria"],
            "payment_method_currencies": (dn_data.get("config") or {}).get("payment_method_currencies") or {},
            "exchange_rate": fx,
        },
    }


@whitelist()
def create_commission_payout(
    seller_user: str,
    delivery_notes: str | list[str],
    payout_date: str = "",
    payment_method: str = "Efectivo USD",
    period_from: str = "",
    period_to: str = "",
    advance_deduction: float | str | None = None,
    internal_delivery_notes: str | list[str] = "",
    reference: str = "",
    file_name: str = "",
    file_data_base64: str = "",
    notes: str = "",
    create_journal_entry: int | bool = 1,
) -> dict:
    """Registra una liquidación semanal de comisiones para un vendedor, descuenta avances abiertos
    y cruza opcionalmente Notas de Entrega internas pendientes al mayor (sin contaminar Conciliación Bancaria).
    """
    import frappe
    from frappe.utils import today
    from cima_ve.api.delivery_notes import (
        _get_delivery_notes,
        _get_exchange_rate_snapshot,
        _mark_delivery_note_paid_impl,
    )

    _require_commission_access()

    clean_seller = (seller_user or "").strip()
    if not clean_seller:
        frappe.throw("Debes indicar el vendedor.")

    raw_dns = json.loads(delivery_notes) if isinstance(delivery_notes, str) else delivery_notes
    dn_names = list(dict.fromkeys(str(x or "").strip() for x in (raw_dns or []) if str(x or "").strip()))
    if not dn_names:
        frappe.throw("Debes seleccionar al menos una Nota de Entrega cobrada para liquidar.")

    already_settled = _get_settled_delivery_note_keys()
    dup = [n for n in dn_names if (n, clean_seller.lower()) in already_settled]
    if dup:
        frappe.throw(f"Estas notas ya fueron liquidadas a {clean_seller} en otro pago de comisión: {', '.join(dup)}")

    dn_data = _get_delivery_notes(status="", seller=clean_seller, include_items=False)
    fx = _get_exchange_rate_snapshot()
    bs_rate = float(fx.get("bcv_rate") or fx.get("adjusted_rate") or 0.0)
    all_payouts = _get_payout_records(seller=clean_seller)
    open_advances = [
        p for p in all_payouts
        if p.get("payout_type") == PAYOUT_TYPE_ADVANCE
        and p.get("status") == "Pagada"
        and float(p.get("advance_remaining_usd") or 0.0) > 0.009
    ]

    classified = classify_commission_notes(
        dn_data.get("notes") or [],
        already_settled,
        open_advances,
        include_prior_unsettled=True,
        fallback_bs_rate=bs_rate,
        bcv_rate=bs_rate,
        seller_filter=clean_seller,
    )
    seller_bucket = next(
        (b for b in classified["payable_by_seller"] if b["seller_user"].lower() == clean_seller.lower()),
        None,
    )
    payable_map = {n["delivery_note"]: n for n in (seller_bucket["notes"] if seller_bucket else [])}
    selected_notes = []
    for name in dn_names:
        if name not in payable_map:
            frappe.throw(
                f"La Nota de Entrega {name} no está disponible para liquidar a {clean_seller} (debe estar Pagada al 100% y sin liquidar)."
            )
        selected_notes.append(payable_map[name])

    # Parse optional internal purchase Delivery Notes to offset against commission
    raw_int = (
        json.loads(internal_delivery_notes)
        if isinstance(internal_delivery_notes, str) and internal_delivery_notes.strip()
        else (internal_delivery_notes if isinstance(internal_delivery_notes, list) else [])
    )
    int_dn_names = list(dict.fromkeys(str(x or "").strip() for x in (raw_int or []) if str(x or "").strip()))
    selected_internal_notes: list[dict] = []
    if int_dn_names:
        linked_cust = ""
        if frappe.db.table_exists("Cima Staff Account"):
            linked_cust = str(frappe.db.get_value("Cima Staff Account", clean_seller, "linked_customer") or "").strip()
        if not linked_cust:
            frappe.throw("Este vendedor no tiene un Cliente Interno vinculado para compensar compras al mayor.")
        pending_map = {
            n["delivery_note"]: n
            for n in (_get_pending_internal_notes_by_customer([linked_cust]).get(linked_cust) or [])
        }
        for iname in int_dn_names:
            if iname not in pending_map:
                frappe.throw(f"La nota interna {iname} no está pendiente por cobrar para el cliente {linked_cust}.")
            selected_internal_notes.append(pending_map[iname])

    req_ded = None if advance_deduction in (None, "") else float(advance_deduction)
    try:
        calc = compute_payout_settlement(
            selected_notes,
            open_advances,
            requested_advance_deduction=req_ded,
            selected_internal_notes=selected_internal_notes,
        )
    except ValueError as exc:
        frappe.throw(str(exc))

    clean_method = (payment_method or "Efectivo USD").strip()
    if calc["net_paid_usd"] > 0 and not is_cash_payment_method(clean_method) and not (file_data_base64 or "").strip():
        frappe.throw("Debes adjuntar el capture del pago al vendedor para métodos de pago electrónicos.")

    seller_name = (seller_bucket.get("seller_name") if seller_bucket else "") or frappe.utils.get_fullname(clean_seller) or clean_seller
    pay_date = (payout_date or str(today())).strip()
    is_bs_pay = get_payment_method_currency(clean_method) == "Bs"
    net_bs_amt = round(calc["net_paid_usd"] * bs_rate, 2) if (is_bs_pay and bs_rate > 0) else calc["paid_bs_amount"]

    doc_payload: dict = {
        "doctype": "Cima Commission Payout",
        "payout_type": PAYOUT_TYPE_SETTLEMENT,
        "status": "Pagada",
        "seller_user": clean_seller,
        "seller_name": seller_name,
        "payout_date": pay_date,
        "period_from": (period_from or "").strip() or None,
        "period_to": (period_to or "").strip() or None,
        "gross_commission_usd": calc["gross_commission_usd"],
        "advances_deducted_usd": calc["advances_deducted_usd"],
        "internal_purchases_deducted_usd": calc["internal_purchases_deducted_usd"],
        "net_paid_usd": calc["net_paid_usd"],
        "advance_remaining_usd": 0.0,
        "paid_usd_portion": calc["paid_usd_portion"],
        "paid_bs_usd_equiv": calc["paid_bs_usd_equiv"],
        "paid_bs_amount": net_bs_amt,
        "exchange_rate": bs_rate,
        "payment_method": clean_method if calc["net_paid_usd"] > 0 else COMMISSION_OFFSET_METHOD,
        "reference": (reference or "").strip(),
        "notes": (notes or "").strip(),
        "items": [
            {
                "delivery_note": n["delivery_note"],
                "customer_name": n["customer_name"],
                "posting_date": n["posting_date"] or None,
                "paid_date": n["paid_date"] or None,
                "sale_amount_usd": n["sale_amount_usd"],
                "commission_option": n["commission_option"],
                "commission_usd_total": n["commission_usd_total"],
                "commission_usd_part": n["commission_usd_part"],
                "commission_bs_usd_equiv": n["commission_bs_usd_equiv"],
                "commission_bs_amount": n["commission_bs_amount"],
                "has_client_proof": 1 if n["has_client_proof"] else 0,
            }
            for n in selected_notes
        ],
        "deducted_advances": [
            {
                "advance_payout": d["advance_payout"],
                "deducted_amount_usd": d["deducted_amount_usd"],
            }
            for d in calc["deductions"]
        ],
    }
    if calc["internal_deductions"]:
        doc_payload["deducted_internal_notes"] = [
            {
                "delivery_note": d["delivery_note"],
                "posting_date": d["posting_date"] or None,
                "customer": d["customer"] or None,
                "note_total_usd": d["note_total_usd"],
                "applied_amount_usd": d["applied_amount_usd"],
            }
            for d in calc["internal_deductions"]
        ]

    doc = frappe.get_doc(doc_payload)
    doc.insert()

    # Settle each deducted internal Delivery Note via "Cruce con Comisiones" (never creates a bank receipt)
    settled_internal: list[dict] = []
    if calc["internal_deductions"]:
        current_user = frappe.session.user
        for idx, d in enumerate(calc["internal_deductions"]):
            dn_doc = frappe.get_doc("Delivery Note", d["delivery_note"])
            res = _mark_delivery_note_paid_impl(
                dn_doc,
                resolved_by=current_user,
                payment_method=COMMISSION_OFFSET_METHOD,
                apply_iva=0,
                apply_igtf=0,
                reference=doc.name,
                paid_amount=d["applied_amount_usd"],
                screenshot_url="",
            )
            settled_internal.append(
                {
                    "delivery_note": d["delivery_note"],
                    "applied_amount_usd": d["applied_amount_usd"],
                    "sales_invoice": res.get("sales_invoice") or "",
                    "payment_entry": res.get("payment_entry") or "",
                }
            )
            if idx < len(getattr(doc, "deducted_internal_notes", None) or []):
                row_name = doc.deducted_internal_notes[idx].name
                frappe.db.set_value(
                    "Cima Commission Internal Deduction",
                    row_name,
                    {
                        "sales_invoice": res.get("sales_invoice") or "",
                        "payment_entry": res.get("payment_entry") or "",
                    },
                )

    proof_url = _save_proof_attachment(doc.name, file_name, file_data_base64)
    if proof_url:
        frappe.db.set_value("Cima Commission Payout", doc.name, "proof_url", proof_url)

    for d in calc["deductions"]:
        frappe.db.set_value("Cima Commission Payout", d["advance_payout"], "advance_remaining_usd", d["new_remaining_usd"])

    bill_notes = (
        notes
        or f"Liquidación de {len(selected_notes)} nota(s); bruto ${calc['gross_commission_usd']:.2f}, "
        f"avances -${calc['advances_deducted_usd']:.2f}, compras internas -${calc['internal_purchases_deducted_usd']:.2f}"
    )
    bill_name = _create_linked_cima_bill(
        payout_name=doc.name,
        payout_type=PAYOUT_TYPE_SETTLEMENT,
        seller_name=seller_name,
        payout_date=pay_date,
        amount_usd=calc["net_paid_usd"],
        payment_method=clean_method,
        reference=reference,
        notes=bill_notes,
    )
    if bill_name:
        frappe.db.set_value("Cima Commission Payout", doc.name, "cima_bill", bill_name)

    should_je = bool(int(create_journal_entry)) if isinstance(create_journal_entry, (int, str)) else bool(create_journal_entry)
    je_name = ""
    if should_je:
        je_name = _create_commission_journal_entry_draft(
            payout_name=doc.name,
            payout_type=PAYOUT_TYPE_SETTLEMENT,
            seller_name=seller_name,
            payout_date=pay_date,
            gross_usd=calc["gross_commission_usd"],
            advances_deducted_usd=calc["advances_deducted_usd"],
            internal_purchases_deducted_usd=calc["internal_purchases_deducted_usd"],
            net_paid_usd=calc["net_paid_usd"],
            payment_method=clean_method,
            reference=reference,
        )
        if je_name:
            frappe.db.set_value("Cima Commission Payout", doc.name, "journal_entry", je_name)

    return {
        "ok": True,
        "payout": doc.name,
        "gross_commission_usd": calc["gross_commission_usd"],
        "advances_deducted_usd": calc["advances_deducted_usd"],
        "internal_purchases_deducted_usd": calc["internal_purchases_deducted_usd"],
        "settled_internal_notes": settled_internal,
        "net_paid_usd": calc["net_paid_usd"],
        "proof_url": proof_url,
        "cima_bill": bill_name,
        "journal_entry": je_name,
    }


@whitelist()
def create_commission_advance(
    seller_user: str,
    amount_usd: float | str,
    payout_date: str = "",
    payment_method: str = "Efectivo USD",
    advance_category: str = "",
    reference: str = "",
    file_name: str = "",
    file_data_base64: str = "",
    notes: str = "",
    create_journal_entry: int | bool = 1,
) -> dict:
    """Registra un avance en efectivo (almuerzo, pasaje, adelanto, préstamo) a cuenta de un vendedor o miembro del equipo."""
    import frappe
    from frappe.utils import today
    from cima_ve.api.delivery_notes import _get_exchange_rate_snapshot

    _require_commission_access()

    clean_seller = (seller_user or "").strip()
    if not clean_seller:
        frappe.throw("Debes seleccionar el vendedor o miembro del equipo.")
    try:
        amt = round(float(amount_usd or 0.0), 2)
    except (TypeError, ValueError):
        frappe.throw("El monto del avance debe ser numérico.")
    if amt <= 0:
        frappe.throw("El monto del avance debe ser mayor a 0.")

    clean_method = (payment_method or "Efectivo USD").strip()
    if not is_cash_payment_method(clean_method) and not (file_data_base64 or "").strip():
        frappe.throw("Debes adjuntar el capture del pago del avance para métodos de pago electrónicos.")

    clean_cat = (advance_category or "").strip()
    if clean_cat not in ADVANCE_CATEGORIES:
        clean_cat = "Adelanto de Comisión"

    fx = _get_exchange_rate_snapshot()
    bs_rate = float(fx.get("bcv_rate") or fx.get("adjusted_rate") or 0.0)
    is_bs = get_payment_method_currency(clean_method) == "Bs"
    bs_amt = round(amt * bs_rate, 2) if (is_bs and bs_rate > 0) else 0.0
    seller_name = frappe.utils.get_fullname(clean_seller) or clean_seller
    pay_date = (payout_date or str(today())).strip()

    doc = frappe.get_doc(
        {
            "doctype": "Cima Commission Payout",
            "payout_type": PAYOUT_TYPE_ADVANCE,
            "advance_category": clean_cat,
            "status": "Pagada",
            "seller_user": clean_seller,
            "seller_name": seller_name,
            "payout_date": pay_date,
            "gross_commission_usd": 0.0,
            "advances_deducted_usd": 0.0,
            "internal_purchases_deducted_usd": 0.0,
            "net_paid_usd": amt,
            "advance_remaining_usd": amt,
            "paid_usd_portion": 0.0 if is_bs else amt,
            "paid_bs_usd_equiv": amt if is_bs else 0.0,
            "paid_bs_amount": bs_amt,
            "exchange_rate": bs_rate,
            "payment_method": clean_method,
            "reference": (reference or "").strip(),
            "notes": (notes or f"Avance: {clean_cat}").strip(),
        }
    )
    doc.insert()

    proof_url = _save_proof_attachment(doc.name, file_name, file_data_base64)
    if proof_url:
        frappe.db.set_value("Cima Commission Payout", doc.name, "proof_url", proof_url)

    bill_name = _create_linked_cima_bill(
        payout_name=doc.name,
        payout_type=PAYOUT_TYPE_ADVANCE,
        advance_category=clean_cat,
        seller_name=seller_name,
        payout_date=pay_date,
        amount_usd=amt,
        payment_method=clean_method,
        reference=reference,
        notes=notes or f"Avance ({clean_cat}) por descontar al equipo ({doc.name}).",
    )
    if bill_name:
        frappe.db.set_value("Cima Commission Payout", doc.name, "cima_bill", bill_name)

    should_je = bool(int(create_journal_entry)) if isinstance(create_journal_entry, (int, str)) else bool(create_journal_entry)
    je_name = ""
    if should_je:
        je_name = _create_commission_journal_entry_draft(
            payout_name=doc.name,
            payout_type=PAYOUT_TYPE_ADVANCE,
            seller_name=seller_name,
            payout_date=pay_date,
            gross_usd=0.0,
            advances_deducted_usd=0.0,
            net_paid_usd=amt,
            payment_method=clean_method,
            reference=reference,
        )
        if je_name:
            frappe.db.set_value("Cima Commission Payout", doc.name, "journal_entry", je_name)

    return {
        "ok": True,
        "payout": doc.name,
        "advance_category": clean_cat,
        "amount_usd": amt,
        "advance_remaining_usd": amt,
        "proof_url": proof_url,
        "cima_bill": bill_name,
        "journal_entry": je_name,
    }


@whitelist()
def cancel_commission_payout(payout_name: str, reason: str = "") -> dict:
    """Anula una liquidación o avance de comisión, restaurando saldos de avances y anulando el Cima Bill/borrador JE."""
    import frappe

    _require_commission_access()

    doc = frappe.get_doc("Cima Commission Payout", payout_name)
    if doc.status == "Anulada":
        frappe.throw("Este movimiento de comisión ya está anulado.")

    if doc.payout_type == PAYOUT_TYPE_ADVANCE:
        original = round(float(doc.net_paid_usd or 0.0), 2)
        remaining = round(float(doc.advance_remaining_usd or 0.0), 2)
        if remaining + 0.01 < original:
            frappe.throw(
                "Este avance ya fue descontado total o parcialmente en una liquidación semanal. Anula primero esa liquidación."
            )

    # Restore advances that were deducted by this settlement
    for row in getattr(doc, "deducted_advances", None) or []:
        adv_name = getattr(row, "advance_payout", "") or ""
        ded_amt = round(float(getattr(row, "deducted_amount_usd", 0.0) or 0.0), 2)
        if adv_name and ded_amt > 0 and frappe.db.exists("Cima Commission Payout", adv_name):
            cur_rem = float(frappe.db.get_value("Cima Commission Payout", adv_name, "advance_remaining_usd") or 0.0)
            frappe.db.set_value("Cima Commission Payout", adv_name, "advance_remaining_usd", round(cur_rem + ded_amt, 2))

    # Restore internal Delivery Notes that were offset by this settlement
    for irow in getattr(doc, "deducted_internal_notes", None) or []:
        idn = getattr(irow, "delivery_note", "") or ""
        if idn and frappe.db.exists("Delivery Note", idn):
            try:
                from cima_ve.api.delivery_notes import undo_delivery_note_payment

                undo_delivery_note_payment(
                    delivery_note=idn,
                    reason=f"Anulación de liquidación {doc.name}",
                )
            except Exception:
                frappe.log_error(frappe.get_traceback(), "Cima VE Cancel Commission Internal Offset Error")

    frappe.db.set_value("Cima Commission Payout", doc.name, "status", "Anulada")
    if doc.payout_type == PAYOUT_TYPE_ADVANCE:
        frappe.db.set_value("Cima Commission Payout", doc.name, "advance_remaining_usd", 0.0)

    if getattr(doc, "cima_bill", "") and frappe.db.exists("Cima Bill", doc.cima_bill):
        frappe.db.set_value("Cima Bill", doc.cima_bill, "status", "Anulada")

    if getattr(doc, "journal_entry", "") and frappe.db.exists("Journal Entry", doc.journal_entry):
        try:
            je = frappe.get_doc("Journal Entry", doc.journal_entry)
            je.flags.ignore_permissions = True
            if je.docstatus == 1:
                je.cancel()
            elif je.docstatus == 0:
                frappe.delete_doc("Journal Entry", je.name, ignore_permissions=True)
                frappe.db.set_value("Cima Commission Payout", doc.name, "journal_entry", "")
        except Exception:
            frappe.log_error(frappe.get_traceback(), "Cima VE Cancel Commission JE Error")

    clean_reason = (reason or "").strip() or "Anulado desde Comisiones Cima"
    doc.add_comment("Comment", f"Anulado por {frappe.session.user}. Motivo: {clean_reason}")

    return {"ok": True, "payout": doc.name, "status": "Anulada"}


@whitelist()
def download_commission_payout_pdf(payout_name: str) -> None:
    """Genera y descarga el comprobante PDF de una liquidación o avance de comisión."""
    import frappe
    from frappe.utils.pdf import get_pdf

    _require_commission_access()

    doc = frappe.get_doc("Cima Commission Payout", payout_name)
    payout_dict = doc.as_dict()
    html_doc = build_commission_receipt_html(payout_dict)
    pdf_bytes = get_pdf(html_doc)
    frappe.local.response.filename = f"Comision_{doc.name}.pdf"
    frappe.local.response.filecontent = pdf_bytes
    frappe.local.response.type = "pdf"
