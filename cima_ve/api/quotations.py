from __future__ import annotations

import json

from cima_ve.api._compat import whitelist
from cima_ve.services.delivery_note_service import compute_delivery_note_discounts
from cima_ve.services.quotation_service import (
    PREVENTA_ALLOWED_METHODS,
    build_quotation_document_html,
    compute_preventa_payment_split,
    decode_quotation_meta,
    encode_quotation_meta,
    evaluate_vip_eligibility,
    is_preventa_price_list,
    summarize_preventa_quotas,
)
from cima_ve.services.seller_pos_service import (
    compute_custom_price_breakdown,
    validate_quick_invoice_input,
)


def _parse_bool_flag(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(int(value))
    raw = str(value or "").strip().lower()
    if raw in ("1", "true", "yes", "si", "sí"):
        return True
    if raw in ("0", "false", "no", ""):
        return False
    return bool(raw)


def _get_preventa_payment_info() -> dict:
    """Lee los datos de pago en divisas (Zelle, Binance Pay, WhatsApp) desde Cima VE Settings."""
    import frappe

    defaults = {
        "zelle_info": "",
        "binance_pay_info": "",
        "notify_whatsapp_number": "+58 424-347-2198",
    }
    try:
        get_single_val = getattr(frappe.db, "get_single_value", None)
        if callable(get_single_val):
            defaults["zelle_info"] = (get_single_val("Cima VE Settings", "zelle_info") or "").strip()
            defaults["binance_pay_info"] = (get_single_val("Cima VE Settings", "binance_pay_info") or "").strip()
            wa = (get_single_val("Cima VE Settings", "notify_whatsapp_number") or "").strip()
            if wa:
                defaults["notify_whatsapp_number"] = wa
    except Exception:
        pass
    return defaults


def _can_view_all_quotations(user: str) -> bool:
    import frappe

    if user == "Administrator":
        return True
    roles = set(frappe.get_roles(user) or [])
    return bool(roles.intersection({"System Manager", "Accounts Manager", "Sales Manager", "Cima POS Tablet"}))


@whitelist()
def check_preventa_vip_eligibility(customer: str) -> dict:
    """Verifica de forma sugerida (no bloqueante) si el cliente cumple requisitos Preventa VIP."""
    import frappe
    from frappe.utils import today

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión para consultar elegibilidad VIP.", frappe.PermissionError)

    cust = (customer or "").strip()
    if not cust:
        return {"ok": True, "customer": "", **evaluate_vip_eligibility(last_purchase_date=None)}

    dn_rows = frappe.db.sql(
        """
        SELECT name, posting_date, grand_total, ve_ne_estado, ve_ne_monto_pagado, ve_ne_saldo_pendiente
        FROM `tabDelivery Note`
        WHERE docstatus = 1 AND is_return = 0 AND customer = %(customer)s
        ORDER BY posting_date DESC
        LIMIT 200
        """,
        {"customer": cust},
        as_dict=True,
    ) or []

    si_rows = frappe.db.sql(
        """
        SELECT name, posting_date, outstanding_amount
        FROM `tabSales Invoice`
        WHERE docstatus = 1 AND is_return = 0 AND customer = %(customer)s
        ORDER BY posting_date DESC
        LIMIT 200
        """,
        {"customer": cust},
        as_dict=True,
    ) or []

    last_dates: list[str] = []
    open_count = 0
    open_balance = 0.0

    for dn in dn_rows:
        pdate = str(dn.get("posting_date") or "")[:10]
        if pdate:
            last_dates.append(pdate)
        estado = str(dn.get("ve_ne_estado") or "").strip().lower()
        if estado in ("pendiente", "pago parcial"):
            stored_rem = float(dn.get("ve_ne_saldo_pendiente") or 0.0)
            calc_rem = max(float(dn.get("grand_total") or 0.0) - float(dn.get("ve_ne_monto_pagado") or 0.0), 0.0)
            rem = stored_rem if stored_rem > 0.01 else calc_rem
            if rem > 0.01:
                open_count += 1
                open_balance = round(open_balance + rem, 2)

    for si in si_rows:
        pdate = str(si.get("posting_date") or "")[:10]
        if pdate:
            last_dates.append(pdate)
        out_amt = float(si.get("outstanding_amount") or 0.0)
        if out_amt > 0.01:
            open_count += 1
            open_balance = round(open_balance + out_amt, 2)

    last_purchase = max(last_dates) if last_dates else None
    evaluation = evaluate_vip_eligibility(
        last_purchase_date=last_purchase,
        open_notes_count=open_count,
        open_balance_usd=open_balance,
        reference_date=str(today()),
        max_days=30,
    )
    return {"ok": True, "customer": cust, **evaluation}


@whitelist()
def create_quick_quotation(
    customer: str,
    items: str | list[dict],
    price_list: str = "",
    warehouse: str = "",
    sales_channel: str = "Detal",
    commission_option: str = "",
    valid_till: str = "",
    notes: str = "",
    manual_discount_enabled: int | bool = 0,
    manual_discount_percentage: float | str = 0.0,
    apply_auto_discount: int | bool = 1,
    seller_user: str = "",
    co_seller_user: str = "",
    primary_seller_pct: float | str = 50.0,
    is_preventa_vip: int | bool = 0,
    deposit_pct: float | str = 40.0,
    vip_exception_note: str = "",
) -> dict:
    """Crea una Cotización (Quotation) oficial en ERPNext SIN descontar inventario ni generar deuda."""
    import frappe
    from frappe.utils import add_days, today
    from cima_ve.api.delivery_notes import _get_auto_discount_config, _get_exchange_rate_snapshot
    from cima_ve.api.seller_pos import (
        _resolve_co_seller,
        _resolve_company_and_currency,
        _resolve_effective_seller,
    )

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión para crear cotizaciones.", frappe.PermissionError)

    effective_seller_user, seller_name, _ = _resolve_effective_seller(requested_seller_user=seller_user)
    co_user, co_name, _, resolved_primary_pct = _resolve_co_seller(
        co_seller_user=co_seller_user,
        primary_seller_user=effective_seller_user,
        primary_seller_pct=primary_seller_pct,
    )
    parsed_items = json.loads(items) if isinstance(items, str) else items
    validated = validate_quick_invoice_input(customer, parsed_items)

    custom_price_map: dict[str, float] = {}
    for raw_row in parsed_items:
        code = str(raw_row.get("item_code") or "").strip()
        if code and raw_row.get("is_custom_price") and raw_row.get("rate") is not None:
            custom_price_map[code] = max(float(raw_row.get("rate") or 0.0), 0.0)

    company, currency = _resolve_company_and_currency(price_list)
    qtn_items = []
    for row in validated:
        item_dict: dict = {"item_code": row.item_code, "qty": row.qty}
        if warehouse:
            item_dict["warehouse"] = warehouse
        if row.item_code in custom_price_map:
            item_dict["rate"] = custom_price_map[row.item_code]
            item_dict["ignore_pricing_rule"] = 1
        qtn_items.append(item_dict)

    tx_date = str(today())
    v_till = (valid_till or "").strip()[:10] or str(add_days(tx_date, 7))
    if v_till < tx_date:
        v_till = str(add_days(tx_date, 7))

    auto_flag = (
        bool(int(apply_auto_discount))
        if isinstance(apply_auto_discount, (int, str)) and str(apply_auto_discount).strip() != ""
        else bool(apply_auto_discount)
    )
    manual_flag = (
        bool(int(manual_discount_enabled))
        if isinstance(manual_discount_enabled, (int, str)) and str(manual_discount_enabled).strip() != ""
        else bool(manual_discount_enabled)
    )
    try:
        manual_pct = float(manual_discount_percentage or 0.0)
    except (TypeError, ValueError):
        manual_pct = 0.0

    doc = frappe.get_doc(
        {
            "doctype": "Quotation",
            "quotation_to": "Customer",
            "party_name": customer,
            "company": company,
            "currency": currency,
            "order_type": "Sales",
            "transaction_date": tx_date,
            "valid_till": v_till,
            "selling_price_list": price_list or None,
            "ignore_pricing_rule": 0,
            "items": qtn_items,
        }
    )
    doc.run_method("set_missing_values")

    if custom_price_map:
        # Congelar Pricing Rules en el documento padre tras set_missing_values() para que
        # doc.insert()/validate() no sobrescriba precios personalizados (ej. Promo Diciembre PRLE-0001).
        doc.ignore_pricing_rule = 1
        for item_doc in doc.items:
            if item_doc.item_code in custom_price_map:
                custom_rate = custom_price_map[item_doc.item_code]
                orig_rate = float(getattr(item_doc, "price_list_rate", 0) or 0)
                bd = compute_custom_price_breakdown(orig_rate, custom_rate)
                if item_doc.meta.has_field("pricing_rules"):
                    item_doc.pricing_rules = ""
                item_doc.rate = bd["rate"]
                item_doc.discount_amount = bd["discount_amount"]
                item_doc.discount_percentage = 0.0
                if item_doc.meta.has_field("ignore_pricing_rule"):
                    item_doc.ignore_pricing_rule = 1

    doc.run_method("calculate_taxes_and_totals")

    subtotal_before = round(float(doc.net_total or doc.total or doc.grand_total or 0.0), 2)
    auto_cfg_enabled, auto_tiers = _get_auto_discount_config()
    disc_info = compute_delivery_note_discounts(
        subtotal=subtotal_before,
        auto_discount_enabled=bool(auto_cfg_enabled and auto_flag),
        tiers=auto_tiers,
        manual_discount_enabled=manual_flag,
        manual_discount_percentage=manual_pct,
    )
    if disc_info["total_discount_amount"] > 0:
        doc.apply_discount_on = "Net Total"
        doc.discount_amount = disc_info["total_discount_amount"]
        doc.additional_discount_percentage = disc_info["effective_discount_pct"]
        doc.run_method("calculate_taxes_and_totals")

    vip_flag = _parse_bool_flag(is_preventa_vip) or is_preventa_price_list(price_list)
    try:
        dep_pct_val = float(deposit_pct or 40.0)
    except (TypeError, ValueError):
        dep_pct_val = 40.0
    if dep_pct_val <= 0 or dep_pct_val > 100:
        dep_pct_val = 40.0
    clean_vip_exc = (vip_exception_note or "").strip()

    meta_payload = {
        "seller_user": effective_seller_user,
        "seller_name": seller_name,
        "co_seller_user": co_user,
        "co_seller_name": co_name,
        "primary_seller_pct": resolved_primary_pct if co_user else 100.0,
        "sales_channel": sales_channel or "Detal",
        "commission_option": commission_option or sales_channel or "Detal",
        "warehouse": warehouse or "",
        "apply_auto_discount": 1 if auto_flag else 0,
        "manual_discount_enabled": 1 if manual_flag else 0,
        "manual_discount_percentage": round(manual_pct, 2),
        "custom_prices": custom_price_map,
        "is_preventa_vip": 1 if vip_flag else 0,
        "deposit_pct": round(dep_pct_val, 2),
        "deposit_paid_usd": 0.0,
        "deposit_payments": [],
        "vip_exception_note": clean_vip_exc,
    }
    clean_notes = (notes or "").strip()
    doc.terms = f"{clean_notes}\n{encode_quotation_meta(meta_payload)}".strip()

    doc.flags.ignore_permissions = True
    doc.insert(ignore_permissions=True)
    doc.submit()

    doc_res = get_quotation_document(doc.name)
    fx = _get_exchange_rate_snapshot()
    grand_total_val = round(float(doc.grand_total or 0.0), 2)
    split = compute_preventa_payment_split(grand_total_val, dep_pct_val, 0.0)
    return {
        "ok": True,
        "quotation": doc.name,
        "customer": customer,
        "customer_name": doc.customer_name or customer,
        "transaction_date": tx_date,
        "valid_till": v_till,
        "subtotal": subtotal_before,
        "discount_amount": disc_info["total_discount_amount"],
        "grand_total": grand_total_val,
        "currency": doc.currency or currency,
        "apply_auto_discount": auto_flag,
        "is_preventa_vip": vip_flag,
        "deposit_pct": split["deposit_pct"] if vip_flag else 0.0,
        "deposit_required_usd": split["deposit_required_usd"] if vip_flag else 0.0,
        "balance_on_arrival_usd": split["balance_on_arrival_usd"] if vip_flag else 0.0,
        "deposit_paid_usd": 0.0,
        "deposit_status": split["deposit_status"] if vip_flag else "",
        "vip_exception_note": clean_vip_exc,
        "html": doc_res.get("html") or "",
        "pdf_url": doc_res.get("pdf_url") or "",
        "exchange_rate": fx,
    }


@whitelist()
def get_quick_quotations(status: str = "", search: str = "") -> dict:
    """Lista las cotizaciones recientes (sin descontar inventario) visibles para el usuario actual."""
    import frappe

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión para ver cotizaciones.", frappe.PermissionError)

    can_all = _can_view_all_quotations(current_user)
    conditions = ["q.docstatus IN (1, 2)"]
    params: dict = {}
    if (status or "").strip():
        conditions.append("q.status = %(status)s")
        params["status"] = status.strip()
    if (search or "").strip():
        conditions.append("(q.name LIKE %(q)s OR q.party_name LIKE %(q)s OR q.customer_name LIKE %(q)s)")
        params["q"] = f"%{search.strip()}%"

    rows = frappe.db.sql(
        f"""
        SELECT q.name, q.party_name AS customer, q.customer_name, q.transaction_date, q.valid_till,
               q.grand_total, q.total, q.discount_amount, q.additional_discount_percentage,
               q.status, q.docstatus, q.selling_price_list, q.owner, q.terms, q.creation
        FROM `tabQuotation` q
        WHERE {" AND ".join(conditions)}
        ORDER BY q.creation DESC
        LIMIT 100
        """,
        params,
        as_dict=True,
    ) or []

    q_names = [r["name"] for r in rows]
    items_by_q: dict[str, list[dict]] = {}
    if q_names:
        for it in frappe.get_all(
            "Quotation Item",
            filters={"parent": ["in", q_names]},
            fields=["parent", "item_code", "item_name", "qty", "rate", "amount"],
            order_by="idx asc",
            limit_page_length=1000,
        ) or []:
            items_by_q.setdefault(it["parent"], []).append(it)

    cust_ids = sorted({r["customer"] for r in rows if r.get("customer")})
    email_by_cust: dict[str, str] = {}
    phone_by_cust: dict[str, str] = {}
    if cust_ids:
        for c in frappe.get_all(
            "Customer",
            filters={"name": ["in", cust_ids]},
            fields=["name", "email_id", "mobile_no"],
            limit_page_length=500,
        ) or []:
            email_by_cust[c["name"]] = (c.get("email_id") or "").strip()
            phone_by_cust[c["name"]] = (c.get("mobile_no") or "").strip()

    result = []
    for r in rows:
        clean_notes, meta = decode_quotation_meta(r.get("terms"))
        seller_u = (meta.get("seller_user") or r.get("owner") or "").strip()
        if not can_all and seller_u.lower() != current_user.lower() and (r.get("owner") or "").lower() != current_user.lower():
            continue
        q_items = items_by_q.get(r["name"], [])
        grand_total_val = round(float(r.get("grand_total") or 0.0), 2)
        is_vip = bool(meta.get("is_preventa_vip")) or is_preventa_price_list(r.get("selling_price_list"))
        dep_pct_val = float(meta.get("deposit_pct") or 40.0)
        dep_paid_val = float(meta.get("deposit_paid_usd") or 0.0)
        split = compute_preventa_payment_split(grand_total_val, dep_pct_val, dep_paid_val) if is_vip else None
        result.append(
            {
                "name": r["name"],
                "customer": r.get("customer") or "",
                "customer_name": r.get("customer_name") or r.get("customer") or "",
                "customer_email": email_by_cust.get(r.get("customer") or "", ""),
                "customer_phone": phone_by_cust.get(r.get("customer") or "", ""),
                "transaction_date": str(r.get("transaction_date") or "")[:10],
                "valid_till": str(r.get("valid_till") or "")[:10],
                "grand_total": grand_total_val,
                "discount_amount": round(float(r.get("discount_amount") or 0.0), 2),
                "apply_auto_discount": int(meta.get("apply_auto_discount") if meta.get("apply_auto_discount") is not None else 1),
                "status": "Cancelada" if int(r.get("docstatus") or 0) == 2 else (r.get("status") or "Open"),
                "docstatus": int(r.get("docstatus") or 0),
                "selling_price_list": r.get("selling_price_list") or "",
                "seller_user": seller_u,
                "seller_name": meta.get("seller_name") or frappe.utils.get_fullname(seller_u) or seller_u,
                "converted_dn": meta.get("converted_dn") or "",
                "notes": clean_notes,
                "items": q_items,
                "items_count": len(q_items),
                "is_preventa_vip": is_vip,
                "deposit_pct": split["deposit_pct"] if split else 0.0,
                "deposit_required_usd": split["deposit_required_usd"] if split else 0.0,
                "balance_on_arrival_usd": split["balance_on_arrival_usd"] if split else 0.0,
                "deposit_paid_usd": split["deposit_paid_usd"] if split else 0.0,
                "deposit_remaining_usd": split["deposit_remaining_usd"] if split else 0.0,
                "deposit_status": split["deposit_status"] if split else "",
                "is_confirmed": split["is_confirmed"] if split else False,
                "vip_exception_note": (meta.get("vip_exception_note") or "").strip(),
            }
        )

    return {"quotations": result, "count": len(result)}


@whitelist()
def get_quotation_document(quotation: str) -> dict:
    """Devuelve el HTML y la URL PDF de una Cotización para mostrarla en el visor móvil integrado."""
    import frappe
    from urllib.parse import urlencode
    from cima_ve.api.delivery_notes import _get_exchange_rate_snapshot

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión.", frappe.PermissionError)

    q_name = (quotation or "").strip()
    if not q_name or not frappe.db.exists("Quotation", q_name):
        frappe.throw("No existe la cotización solicitada.")

    doc = frappe.get_doc("Quotation", q_name)
    clean_notes, meta = decode_quotation_meta(getattr(doc, "terms", ""))
    seller_u = (meta.get("seller_user") or doc.owner or "").strip()
    if not _can_view_all_quotations(current_user) and seller_u.lower() != current_user.lower() and (doc.owner or "").lower() != current_user.lower():
        frappe.throw("No tienes permiso para ver esta cotización.", frappe.PermissionError)

    cust_name = doc.party_name or ""
    cust_doc = frappe.db.get_value(
        "Customer",
        cust_name,
        ["customer_name", "tax_id", "ve_rif_cedula", "email_id", "mobile_no", "primary_address"],
        as_dict=True,
    ) or {}
    customer_info = {
        "customer": cust_name,
        "customer_name": cust_doc.get("customer_name") or doc.customer_name or cust_name,
        "rif_cedula": cust_doc.get("ve_rif_cedula") or cust_doc.get("tax_id") or "",
        "email": cust_doc.get("email_id") or "",
        "phone": cust_doc.get("mobile_no") or "",
        "address": cust_doc.get("primary_address") or "",
    }
    fx = _get_exchange_rate_snapshot()
    bs_rate = float(fx.get("adjusted_rate") or fx.get("bcv_rate") or 0.0)
    items_list = [
        {
            "item_code": it.item_code,
            "item_name": it.item_name or it.item_code,
            "qty": float(it.qty or 0),
            "price_list_rate": float(getattr(it, "price_list_rate", 0) or 0),
            "discount_percentage": float(getattr(it, "discount_percentage", 0) or 0),
            "rate": float(it.rate or 0),
            "amount": float(it.amount or 0),
        }
        for it in (doc.items or [])
    ]
    subtotal_usd = round(sum(it["amount"] for it in items_list), 2)
    seller_label = meta.get("seller_name") or frappe.utils.get_fullname(seller_u) or seller_u
    pdf_url = f"/api/method/cima_ve.api.quotations.download_quotation_pdf?{urlencode({'quotation': q_name})}"

    is_vip = bool(meta.get("is_preventa_vip")) or is_preventa_price_list(doc.selling_price_list)
    dep_pct_val = float(meta.get("deposit_pct") or 40.0)
    dep_paid_val = float(meta.get("deposit_paid_usd") or 0.0)
    dep_payments = meta.get("deposit_payments") if isinstance(meta.get("deposit_payments"), list) else []
    vip_exc_note = (meta.get("vip_exception_note") or "").strip()
    payment_info = _get_preventa_payment_info() if is_vip else None

    doc_html = build_quotation_document_html(
        quotation_name=doc.name,
        customer_info=customer_info,
        items=items_list,
        transaction_date=str(doc.transaction_date or "")[:10],
        valid_till=str(doc.valid_till or "")[:10],
        subtotal_usd=subtotal_usd,
        discount_amount_usd=float(doc.discount_amount or 0.0),
        discount_pct=float(doc.additional_discount_percentage or 0.0),
        grand_total_usd=float(doc.grand_total or 0.0),
        bs_rate=bs_rate,
        price_list=doc.selling_price_list or "",
        seller_name=seller_label,
        notes=clean_notes,
        is_preventa_vip=is_vip,
        deposit_pct=dep_pct_val,
        deposit_paid_usd=dep_paid_val,
        deposit_payments=dep_payments,
        payment_info=payment_info,
        vip_exception_note=vip_exc_note,
    )
    return {
        "ok": True,
        "quotation": doc.name,
        "is_preventa_vip": is_vip,
        "html": doc_html,
        "pdf_url": pdf_url,
    }


@whitelist()
def download_quotation_pdf(quotation: str) -> None:
    """Genera y descarga el PDF oficial de una Cotización o Reserva Preventa VIP."""
    import frappe
    from frappe.utils.pdf import get_pdf

    res = get_quotation_document(quotation)
    doc_html = res.get("html") or ""
    logo_rel = "/assets/cima_ve/images/cima-logo-color.png"
    try:
        logo_abs = frappe.utils.get_url(logo_rel)
        if logo_abs and logo_rel in doc_html:
            doc_html = doc_html.replace(logo_rel, logo_abs)
    except Exception:
        pass

    pdf_bytes = get_pdf(doc_html)
    prefix = "Reserva_Preventa_VIP" if res.get("is_preventa_vip") else "Cotizacion"
    frappe.local.response.filename = f"{prefix}_{res['quotation']}.pdf"
    frappe.local.response.filecontent = pdf_bytes
    frappe.local.response.type = "pdf"


@whitelist()
def record_preventa_deposit(
    quotation: str,
    amount_usd: float | str,
    payment_method: str = "Zelle",
    reference: str = "",
    payment_date: str = "",
    notes: str = "",
) -> dict:
    """Registra el anticipo en divisas (USD) de una Reserva Preventa VIP y regenera su PDF con sello."""
    import frappe
    from frappe.utils import today

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión para registrar anticipos.", frappe.PermissionError)

    q_name = (quotation or "").strip()
    if not q_name or not frappe.db.exists("Quotation", q_name):
        frappe.throw("No existe la reserva/cotización indicada.")

    doc = frappe.get_doc("Quotation", q_name)
    if doc.docstatus != 1:
        frappe.throw("La reserva debe estar activa para registrar un anticipo.")

    clean_notes, meta = decode_quotation_meta(getattr(doc, "terms", ""))
    seller_u = (meta.get("seller_user") or doc.owner or "").strip()
    if not _can_view_all_quotations(current_user) and seller_u.lower() != current_user.lower() and (doc.owner or "").lower() != current_user.lower():
        frappe.throw("No tienes permiso para registrar pagos en esta reserva.", frappe.PermissionError)

    try:
        amt = round(float(amount_usd), 2)
    except (TypeError, ValueError):
        amt = 0.0
    if amt <= 0:
        frappe.throw("El monto del anticipo en USD debe ser mayor a 0.")

    method_clean = (payment_method or "Zelle").strip()
    if method_clean not in PREVENTA_ALLOWED_METHODS:
        frappe.throw(
            f"Preventa VIP es exclusiva en Divisas (USD). Métodos permitidos: {', '.join(PREVENTA_ALLOWED_METHODS)}."
        )

    pdate = (payment_date or "").strip()[:10] or str(today())
    ref_clean = (reference or "").strip()
    note_clean = (notes or "").strip()

    payments = meta.get("deposit_payments")
    if not isinstance(payments, list):
        payments = []
    payments.append(
        {
            "payment_date": pdate,
            "amount_usd": amt,
            "payment_method": method_clean,
            "reference": ref_clean,
            "notes": note_clean,
            "recorded_by": current_user,
        }
    )
    total_paid = round(sum(float(p.get("amount_usd") or 0.0) for p in payments), 2)
    dep_pct_val = float(meta.get("deposit_pct") or 40.0)
    meta["is_preventa_vip"] = 1
    meta["deposit_pct"] = dep_pct_val
    meta["deposit_payments"] = payments
    meta["deposit_paid_usd"] = total_paid

    updated_terms = f"{clean_notes}\n{encode_quotation_meta(meta)}".strip()
    frappe.db.set_value("Quotation", doc.name, {"terms": updated_terms}, update_modified=False)
    doc.terms = updated_terms
    doc.flags.ignore_permissions = True
    ref_txt = f" (Ref: {ref_clean})" if ref_clean else ""
    doc.add_comment(
        "Comment",
        f"Anticipo Preventa VIP registrado por {current_user}: ${amt:,.2f} USD vía {method_clean}{ref_txt}. Total acumulado: ${total_paid:,.2f} USD.",
    )

    split = compute_preventa_payment_split(float(doc.grand_total or 0.0), dep_pct_val, total_paid)
    doc_res = get_quotation_document(doc.name)
    return {
        "ok": True,
        "quotation": doc.name,
        **split,
        "deposit_payments": payments,
        "html": doc_res.get("html") or "",
        "pdf_url": doc_res.get("pdf_url") or "",
    }


@whitelist()
def get_preventa_reserved_quotas() -> dict:
    """Devuelve el consolidado de cupos reservados en Preventa VIP por producto (confirmados vs pendientes)."""
    import frappe

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión para consultar cupos de Preventa VIP.", frappe.PermissionError)

    rows = frappe.db.sql(
        """
        SELECT q.name, q.party_name AS customer, q.customer_name, q.grand_total,
               q.status, q.selling_price_list, q.terms
        FROM `tabQuotation` q
        WHERE q.docstatus = 1 AND COALESCE(q.status, '') != 'Ordered'
        ORDER BY q.creation DESC
        LIMIT 500
        """,
        as_dict=True,
    ) or []

    vip_rows = []
    vip_names = []
    for r in rows:
        _, meta = decode_quotation_meta(r.get("terms"))
        if meta.get("converted_dn"):
            continue
        is_vip = bool(meta.get("is_preventa_vip")) or is_preventa_price_list(r.get("selling_price_list"))
        if not is_vip:
            continue
        vip_names.append(r["name"])
        vip_rows.append(
            {
                "name": r["name"],
                "customer": r.get("customer") or "",
                "customer_name": r.get("customer_name") or "",
                "grand_total": float(r.get("grand_total") or 0.0),
                "deposit_pct": float(meta.get("deposit_pct") or 40.0),
                "deposit_paid_usd": float(meta.get("deposit_paid_usd") or 0.0),
                "items": [],
            }
        )

    if vip_names:
        items_by_q: dict[str, list[dict]] = {}
        for it in frappe.get_all(
            "Quotation Item",
            filters={"parent": ["in", vip_names]},
            fields=["parent", "item_code", "item_name", "qty"],
            order_by="idx asc",
            limit_page_length=5000,
        ) or []:
            items_by_q.setdefault(it["parent"], []).append(it)
        for vr in vip_rows:
            vr["items"] = items_by_q.get(vr["name"], [])

    summary = summarize_preventa_quotas(vip_rows)
    return {"ok": True, **summary}


@whitelist()
def convert_quotation_to_delivery_note(
    quotation: str,
    fecha_vencimiento: str = "",
    customer_email: str = "",
    customer_phone: str = "",
    warehouse: str = "",
) -> dict:
    """Convierte una Cotización aprobada por el cliente en Nota de Entrega real (ahí sí descuenta inventario)."""
    import frappe
    from frappe.utils import add_days, today
    from cima_ve.api.delivery_notes import create_quick_delivery_note

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión.", frappe.PermissionError)

    q_name = (quotation or "").strip()
    if not q_name or not frappe.db.exists("Quotation", q_name):
        frappe.throw("No existe la cotización indicada.")

    doc = frappe.get_doc("Quotation", q_name)
    if doc.docstatus != 1:
        frappe.throw("La cotización debe estar activa para convertirla en Nota de Entrega.")

    clean_notes, meta = decode_quotation_meta(getattr(doc, "terms", ""))
    seller_u = (meta.get("seller_user") or doc.owner or "").strip()
    if not _can_view_all_quotations(current_user) and seller_u.lower() != current_user.lower() and (doc.owner or "").lower() != current_user.lower():
        frappe.throw("No tienes permiso para convertir esta cotización.", frappe.PermissionError)
    if meta.get("converted_dn"):
        frappe.throw(f"Esta cotización ya fue convertida en la Nota de Entrega {meta['converted_dn']}.")

    due_date = (fecha_vencimiento or "").strip()[:10] or str(add_days(today(), 7))
    target_wh = (warehouse or meta.get("warehouse") or "").strip()
    custom_prices = meta.get("custom_prices") or {}

    dn_items = []
    for it in doc.items or []:
        row: dict = {"item_code": it.item_code, "qty": float(it.qty or 0)}
        # Preserve exact quoted unit price
        row["rate"] = float(it.rate or 0)
        row["is_custom_price"] = True if (it.item_code in custom_prices or abs(float(it.rate or 0) - float(it.price_list_rate or 0)) > 0.005) else False
        dn_items.append(row)

    is_vip = bool(meta.get("is_preventa_vip")) or is_preventa_price_list(doc.selling_price_list)
    dep_paid = round(float(meta.get("deposit_paid_usd") or 0.0), 2)
    origin_label = f"Origen Reserva Preventa VIP: {doc.name}" if is_vip else f"Origen Cotización: {doc.name}"
    note_parts = [p for p in (clean_notes, origin_label) if p]
    if is_vip and dep_paid > 0.005:
        split = compute_preventa_payment_split(
            float(doc.grand_total or 0.0),
            float(meta.get("deposit_pct") or 40.0),
            dep_paid,
        )
        note_parts.append(
            f"[PREVENTA VIP · ANTICIPO RECIBIDO: ${split['deposit_paid_usd']:,.2f} USD · SALDO PENDIENTE AL ARRIBO: ${split['total_remaining_usd']:,.2f} USD]"
        )

    dn_res = create_quick_delivery_note(
        customer=doc.party_name,
        items=dn_items,
        price_list=doc.selling_price_list or "",
        warehouse=target_wh,
        sales_channel=meta.get("sales_channel") or "Detal",
        commission_option=meta.get("commission_option") or meta.get("sales_channel") or "Detal",
        notes=" | ".join(note_parts),
        manual_discount_enabled=int(meta.get("manual_discount_enabled") or 0),
        manual_discount_percentage=float(meta.get("manual_discount_percentage") or 0.0),
        apply_auto_discount=int(meta.get("apply_auto_discount") if meta.get("apply_auto_discount") is not None else 1),
        fecha_vencimiento=due_date,
        customer_email=customer_email or "",
        customer_phone=customer_phone or "",
        seller_user=meta.get("seller_user") or "",
        co_seller_user=meta.get("co_seller_user") or "",
        primary_seller_pct=meta.get("primary_seller_pct") if meta.get("primary_seller_pct") is not None else 50.0,
    )

    dn_name = dn_res.get("delivery_note") or ""
    meta["converted_dn"] = dn_name
    updated_terms = f"{clean_notes}\n{encode_quotation_meta(meta)}".strip()
    frappe.db.set_value("Quotation", doc.name, {"terms": updated_terms, "status": "Ordered"}, update_modified=False)
    doc.flags.ignore_permissions = True
    doc.add_comment("Comment", f"Convertida a Nota de Entrega {dn_name} por {current_user}.")

    return {"ok": True, "quotation": doc.name, "delivery_note": dn_name, "delivery_note_result": dn_res}


@whitelist()
def cancel_quick_quotation(quotation: str, reason: str = "") -> dict:
    """Cancela una Cotización abierta (no afecta inventario)."""
    import frappe

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión.", frappe.PermissionError)

    q_name = (quotation or "").strip()
    if not q_name or not frappe.db.exists("Quotation", q_name):
        frappe.throw("No existe la cotización solicitada.")

    doc = frappe.get_doc("Quotation", q_name)
    _, meta = decode_quotation_meta(getattr(doc, "terms", ""))
    seller_u = (meta.get("seller_user") or doc.owner or "").strip()
    if not _can_view_all_quotations(current_user) and seller_u.lower() != current_user.lower() and (doc.owner or "").lower() != current_user.lower():
        frappe.throw("No tienes permiso para anular esta cotización.", frappe.PermissionError)
    if doc.docstatus == 2:
        frappe.throw("Esta cotización ya está cancelada.")

    doc.flags.ignore_permissions = True
    doc.cancel()
    clean_reason = (reason or "").strip() or "Cliente no confirmó compra"
    doc.add_comment("Comment", f"Cotización anulada por {current_user}. Motivo: {clean_reason}")
    return {"ok": True, "quotation": doc.name, "status": "Cancelada"}
