from __future__ import annotations

import json

from cima_ve.api._compat import whitelist
from cima_ve.services.delivery_note_service import (
    DEFAULT_AUTO_DISCOUNT_TIERS,
    DEFAULT_COMMISSION_RULES,
    DEFAULT_NOTIFICATION_EMAILS,
    DEFAULT_NOTIFICATION_WHATSAPP,
    DEFAULT_WHATSAPP_ORDERS_CHAT_ID,
    DEFAULT_WHATSAPP_PAYMENTS_CHAT_ID,
    allocate_client_payment_fifo,
    append_payment_history,
    build_cashea_financed_reference,
    build_client_delivery_note_email_html,
    build_delivery_note_document_html,
    build_delivery_note_notification_payload,
    build_payment_registered_whatsapp_payload,
    compute_cashea_payment_split,
    compute_delivery_note_discounts,
    compute_delivery_note_settlement_totals,
    compute_historical_bs_payment,
    compute_margin_commission,
    compute_note_commission_currency_split,
    compute_partial_payment_state,
    get_payment_method_currency,
    is_cash_payment_method,
    is_non_commission_channel,
    parse_auto_discount_tiers,
    parse_commission_rules,
    parse_service_parts_input,
    resolve_commission_basis,
    resolve_commission_rule,
    summarize_client_delivery_notes,
    summarize_delivery_notes,
    summarize_seller_commissions,
    validate_due_date,
    validate_package_discount_margin,
)
from cima_ve.services.seller_pos_service import (
    compute_custom_price_breakdown,
    validate_quick_invoice_input,
)


def _get_tax_rates() -> tuple[float, float]:
    import frappe

    settings = frappe.get_single("Cima VE Settings")
    return float(settings.iva_rate or 16.0), float(settings.igtf_rate or 3.0)


def _get_auto_discount_config() -> tuple[bool, list[dict]]:
    import frappe

    try:
        settings = frappe.get_single("Cima VE Settings")
        enabled = (
            bool(int(settings.auto_discount_enabled or 0))
            if settings.meta.has_field("auto_discount_enabled")
            else True
        )
        raw_tiers = settings.auto_discount_tiers if settings.meta.has_field("auto_discount_tiers") else None
        return enabled, parse_auto_discount_tiers(raw_tiers)
    except Exception:
        return True, [dict(t) for t in DEFAULT_AUTO_DISCOUNT_TIERS]


def _get_commission_config() -> tuple[bool, list[dict]]:
    import frappe

    try:
        settings = frappe.get_single("Cima VE Settings")
        enabled = (
            bool(int(settings.commission_enabled or 0))
            if settings.meta.has_field("commission_enabled")
            else True
        )
        raw_rules = settings.commission_rules if settings.meta.has_field("commission_rules") else None
        return enabled, parse_commission_rules(raw_rules)
    except Exception:
        return True, [dict(r) for r in DEFAULT_COMMISSION_RULES]


def _resolve_items_unit_costs(item_codes: list[str], warehouses: list[str] | None = None) -> tuple[dict[tuple[str, str], float], dict[str, float]]:
    """Devuelve mapas de costo unitario desde Bin.valuation_rate e Item.valuation_rate / last_purchase_rate."""
    import frappe

    bin_costs: dict[tuple[str, str], float] = {}
    item_costs: dict[str, float] = {}
    clean_codes = sorted({c for c in item_codes if c})
    if not clean_codes:
        return bin_costs, item_costs

    clean_wh = sorted({w for w in (warehouses or []) if w})
    if clean_wh:
        for b in frappe.get_all(
            "Bin",
            filters={"item_code": ["in", clean_codes], "warehouse": ["in", clean_wh]},
            fields=["item_code", "warehouse", "valuation_rate"],
            limit_page_length=2000,
        ):
            vr = float(b.get("valuation_rate") or 0.0)
            if vr > 0:
                bin_costs[(b["item_code"], b["warehouse"])] = vr

    for it in frappe.get_all(
        "Item",
        filters={"name": ["in", clean_codes]},
        fields=["name", "valuation_rate", "last_purchase_rate"],
        limit_page_length=2000,
    ):
        vr = float(it.get("valuation_rate") or 0.0) or float(it.get("last_purchase_rate") or 0.0)
        if vr > 0:
            item_costs[it["name"]] = vr

    return bin_costs, item_costs


def _compute_dn_items_total_cost(
    dn_items: list,
    default_warehouse: str = "",
    bin_costs: dict[tuple[str, str], float] | None = None,
    item_costs: dict[str, float] | None = None,
) -> float:
    """Calcula el costo total de los productos de una Nota de Entrega."""
    if bin_costs is None or item_costs is None:
        codes = [getattr(r, "item_code", None) or r.get("item_code") for r in dn_items]
        whs = [getattr(r, "warehouse", None) or r.get("warehouse") or default_warehouse for r in dn_items]
        bin_costs, item_costs = _resolve_items_unit_costs(codes, whs)

    total_cost = 0.0
    for row in dn_items:
        code = getattr(row, "item_code", None) if not isinstance(row, dict) else row.get("item_code")
        qty = float((getattr(row, "qty", None) if not isinstance(row, dict) else row.get("qty")) or 0.0)
        wh = (getattr(row, "warehouse", None) if not isinstance(row, dict) else row.get("warehouse")) or default_warehouse
        inc = float((getattr(row, "incoming_rate", None) if not isinstance(row, dict) else row.get("incoming_rate")) or 0.0)
        unit_cost = inc if inc > 0 else (bin_costs.get((code, wh), 0.0) or item_costs.get(code, 0.0))
        total_cost += qty * max(unit_cost, 0.0)
    return round(total_cost, 2)


def _compute_reliable_dn_items_cost(dn_items: list, default_warehouse: str = "") -> float:
    """Use only submitted-document valuation sources; never substitute last purchase rate for a margin check."""
    import frappe

    def value(row, fieldname):
        return row.get(fieldname) if isinstance(row, dict) else getattr(row, fieldname, None)

    item_codes = sorted({str(value(row, "item_code") or "") for row in dn_items if value(row, "item_code")})
    warehouses = sorted({str(value(row, "warehouse") or default_warehouse or "") for row in dn_items if value(row, "item_code")})
    bin_costs = {}
    if item_codes and warehouses:
        for row in frappe.get_all(
            "Bin",
            filters={"item_code": ["in", item_codes], "warehouse": ["in", warehouses]},
            fields=["item_code", "warehouse", "valuation_rate"],
            limit_page_length=5000,
        ):
            rate = float(row.valuation_rate or 0)
            if rate > 0:
                bin_costs[(row.item_code, row.warehouse)] = rate
    item_costs = {}
    if item_codes:
        for row in frappe.get_all(
            "Item",
            filters={"name": ["in", item_codes]},
            fields=["name", "valuation_rate"],
            limit_page_length=2000,
        ):
            if float(row.valuation_rate or 0) > 0:
                item_costs[row.name] = float(row.valuation_rate)

    total_cost = 0.0
    for row in dn_items:
        item_code = str(value(row, "item_code") or "")
        warehouse = str(value(row, "warehouse") or default_warehouse or "")
        qty = float(value(row, "qty") or 0)
        incoming_rate = float(value(row, "incoming_rate") or 0)
        unit_cost = incoming_rate or bin_costs.get((item_code, warehouse), 0.0) or item_costs.get(item_code, 0.0)
        if unit_cost <= 0:
            frappe.throw(f"No hay costo confiable para {item_code}; se bloquea el descuento del paquete.")
        total_cost += qty * unit_cost
    return round(total_cost, 2)


def _get_exchange_rate_snapshot() -> dict:
    try:
        from cima_ve.api.exchange_rates import get_current_exchange_rates

        return get_current_exchange_rates()
    except Exception:
        return {"bcv_rate": 0.0, "adjusted_rate": 0.0, "applied_brecha_pct": 0.0}


def _generate_delivery_note_pdf_bytes_for_doc(
    doc,
    *,
    bs_rate: float = 0.0,
    client_email: str = "",
    client_phone: str = "",
) -> bytes | None:
    """Genera los bytes del PDF de una Nota de Entrega individual para adjuntar en correo y WhatsApp."""
    try:
        import frappe
        from frappe.utils.pdf import get_pdf

        cust_name = str(getattr(doc, "customer", "") or "")
        cust_doc = {}
        if cust_name:
            cust_doc = frappe.db.get_value(
                "Customer",
                cust_name,
                ["customer_name", "tax_id", "ve_rif_cedula", "email_id", "mobile_no", "primary_address"],
                as_dict=True,
            ) or {}

        customer_info = {
            "customer": cust_name,
            "customer_name": cust_doc.get("customer_name") or getattr(doc, "customer_name", None) or cust_name,
            "rif_cedula": cust_doc.get("ve_rif_cedula") or cust_doc.get("tax_id") or "",
            "email": client_email or cust_doc.get("email_id") or getattr(doc, "ve_ne_cliente_email", "") or "",
            "phone": client_phone or cust_doc.get("mobile_no") or getattr(doc, "ve_ne_cliente_telefono", "") or "",
            "address": cust_doc.get("primary_address") or getattr(doc, "ve_ne_envio_direccion", "") or "",
        }
        items_list = [
            {
                "item_code": r.item_code,
                "item_name": getattr(r, "item_name", None) or r.item_code,
                "qty": float(getattr(r, "qty", 0) or 0),
                "price_list_rate": float(getattr(r, "price_list_rate", 0) or 0),
                "discount_percentage": float(getattr(r, "discount_percentage", 0) or 0),
                "rate": float(getattr(r, "rate", 0) or 0),
                "amount": float(getattr(r, "amount", 0) or 0),
            }
            for r in (getattr(doc, "items", None) or [])
        ]
        grand_total = float(getattr(doc, "grand_total", 0.0) or 0.0)
        estado = (getattr(doc, "ve_ne_estado", None) or "Pendiente").strip()
        paid_amt = float(getattr(doc, "ve_ne_monto_pagado", 0.0) or 0.0)
        stored_rem = float(getattr(doc, "ve_ne_saldo_pendiente", 0.0) or 0.0)
        if estado in ("Pagada", "Cancelada"):
            rem_amt = 0.0
        elif stored_rem > 0.005:
            rem_amt = stored_rem
        else:
            rem_amt = round(max(grand_total - paid_amt, 0.0), 2)
        note_row = {
            "name": doc.name,
            "posting_date": str(getattr(doc, "posting_date", "") or frappe.utils.today()),
            "ve_ne_fecha_vencimiento": str(getattr(doc, "ve_ne_fecha_vencimiento", "") or ""),
            "ve_ne_estado": estado,
            "total_to_pay": grand_total,
            "grand_total": grand_total,
            "amount": grand_total,
            "paid_amount": paid_amt,
            "remaining_amount": rem_amt,
            "discount_amount": float(getattr(doc, "discount_amount", 0.0) or 0.0),
            "items": items_list,
        }
        logo_abs = "/assets/cima_ve/images/cima-logo-color.png"
        try:
            logo_abs = frappe.utils.get_url(logo_abs)
        except Exception:
            pass

        doc_html = build_delivery_note_document_html(
            customer_info=customer_info,
            notes=[note_row],
            bs_rate=bs_rate,
            logo_url=logo_abs,
            generated_at=str(getattr(doc, "posting_date", "") or frappe.utils.today()),
        )
        return get_pdf(doc_html)
    except Exception:
        try:
            import frappe
            frappe.log_error(frappe.get_traceback(), "Cima VE Delivery Note PDF Generation Error")
        except Exception:
            pass
        return None


def _post_whatsapp_webhook(webhook_url: str, token: str, payload_dict: dict) -> bool:
    import urllib.request

    clean_url = str(webhook_url or "").strip()
    if not clean_url or not clean_url.lower().startswith(("http://", "https://")) or not (payload_dict.get("to") or "").strip():
        return False
    body = json.dumps(payload_dict).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(clean_url, data=body, headers=headers, method="POST")
    urllib.request.urlopen(req, timeout=12)
    return True


def enqueue_delivery_note_created_notifications(delivery_note: str, extra_info: dict | None = None) -> None:
    import frappe

    def enqueue():
        try:
            frappe.enqueue(
                "cima_ve.api.delivery_notes._run_delivery_note_created_notifications",
                queue="default",
                delivery_note=delivery_note,
                extra_info=extra_info,
            )
        except Exception:
            frappe.logger("cima_ve").exception("Could not queue notifications for Delivery Note %s", delivery_note)

    frappe.db.after_commit.add(enqueue)


def _run_delivery_note_created_notifications(delivery_note: str, extra_info: dict | None = None) -> None:
    import frappe

    doc = frappe.get_doc("Delivery Note", delivery_note)
    if doc.docstatus == 1:
        send_delivery_note_created_notifications(doc, extra_info=extra_info)


def send_delivery_note_created_notifications(doc, extra_info: dict | None = None) -> dict:
    """Envía correo y WhatsApp con el PDF de la Nota de Entrega al cliente y a CIMA."""
    import base64
    import frappe

    extra = extra_info or {}
    settings = frappe.get_single("Cima VE Settings")
    raw_emails = (settings.get("notify_order_email") or "").strip() if settings.meta.has_field("notify_order_email") else ""
    target_wa = (settings.get("notify_whatsapp_number") or "").strip() if settings.meta.has_field("notify_whatsapp_number") else ""
    webhook_url = (settings.get("whatsapp_webhook_url") or "").strip() if settings.meta.has_field("whatsapp_webhook_url") else ""
    orders_chat_id = (
        (settings.get("whatsapp_orders_chat_id") or "").strip()
        if settings.meta.has_field("whatsapp_orders_chat_id")
        else ""
    ) or DEFAULT_WHATSAPP_ORDERS_CHAT_ID

    fx = _get_exchange_rate_snapshot()
    bs_rate = float(fx.get("adjusted_rate") or fx.get("bcv_rate") or 0.0)
    posting_date = str(getattr(doc, "posting_date", "") or extra.get("posting_date") or frappe.utils.today())
    due_date = str(getattr(doc, "ve_ne_fecha_vencimiento", "") or extra.get("due_date") or "")
    seller_name = getattr(doc, "ve_vendedor_nombre", None) or getattr(doc, "owner", "") or ""
    customer_name = getattr(doc, "customer_name", None) or doc.customer

    client_email = (
        getattr(doc, "ve_ne_cliente_email", None)
        or extra.get("customer_email")
        or _resolve_customer_email(doc.customer)
        or ""
    ).strip()
    client_phone = (
        getattr(doc, "ve_ne_cliente_telefono", None)
        or extra.get("customer_phone")
        or _resolve_customer_phone(doc.customer)
        or ""
    ).strip()

    items_list = [
        {
            "item_code": r.item_code,
            "item_name": r.item_name or r.item_code,
            "qty": float(r.qty or 0),
            "rate": float(r.rate or 0),
            "amount": float(r.amount or 0),
        }
        for r in (doc.items or [])
    ]

    payload = build_delivery_note_notification_payload(
        delivery_note=doc.name,
        customer_name=customer_name,
        seller_name=seller_name,
        origin=getattr(doc, "ve_ne_origen", None) or extra.get("origin") or "Facturación Rápida",
        items=items_list,
        grand_total=float(doc.grand_total or 0.0),
        bs_rate=bs_rate,
        discount_total=float(getattr(doc, "discount_amount", 0.0) or 0.0),
        delivery_provider=getattr(doc, "ve_ne_envio_proveedor", None) or extra.get("delivery_provider") or "",
        delivery_cost=float(getattr(doc, "ve_ne_envio_costo", None) or extra.get("delivery_cost") or 0.0),
        delivery_address=getattr(doc, "ve_ne_envio_direccion", None) or extra.get("delivery_address") or "",
        customer_email=client_email,
        customer_phone=client_phone,
        payment_method=getattr(doc, "ve_ne_metodo_pago", None) or extra.get("payment_method") or "",
        payment_reference=getattr(doc, "ve_ne_referencia_pago", None) or extra.get("payment_reference") or "",
        payment_bank=getattr(doc, "ve_ne_banco_pago", None) or extra.get("payment_bank") or "",
        screenshot_url=getattr(doc, "ve_ne_comprobante_url", None) or extra.get("screenshot_url") or "",
        whatsapp_number=target_wa or DEFAULT_NOTIFICATION_WHATSAPP,
        email_recipients_raw=raw_emails or ", ".join(DEFAULT_NOTIFICATION_EMAILS),
        due_date=due_date,
        posting_date=posting_date,
    )

    pdf_bytes = _generate_delivery_note_pdf_bytes_for_doc(
        doc,
        bs_rate=bs_rate,
        client_email=client_email,
        client_phone=client_phone,
    )
    pdf_filename = f"Nota_de_Entrega_{doc.name}.pdf"
    pdf_attachments = [{"fname": pdf_filename, "fcontent": pdf_bytes}] if pdf_bytes else None
    pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii") if pdf_bytes else ""

    # 1. Correo a CIMA (único correo para control de pedidos, con PDF adjunto)
    email_sent = False
    try:
        frappe.sendmail(
            recipients=payload["email_recipients"],
            subject=payload["subject"],
            message=payload["html"],
            attachments=pdf_attachments,
            now=True,
        )
        email_sent = True
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Cima VE Delivery Note Email Notification Error")

    # 2. Correo + mensaje WhatsApp para el cliente (con PDF adjunto)
    client_mail = build_client_delivery_note_email_html(
        delivery_note=doc.name,
        customer_name=customer_name,
        items=items_list,
        grand_total=float(doc.grand_total or 0.0),
        bs_rate=bs_rate,
        due_date=due_date,
        seller_name=seller_name,
        discount_total=float(getattr(doc, "discount_amount", 0.0) or 0.0),
        posting_date=posting_date,
        customer_phone=client_phone,
    )

    client_email_sent = False
    if client_email and "@" in client_email:
        try:
            frappe.sendmail(
                recipients=[client_email],
                subject=client_mail["subject"],
                message=client_mail["html"],
                attachments=pdf_attachments,
                now=True,
            )
            client_email_sent = True
        except Exception:
            frappe.log_error(frappe.get_traceback(), "Cima VE Delivery Note Client Email Error")

    # 3. WhatsApp a CIMA y al cliente (ambos con PDF en base64 si está disponible)
    whatsapp_sent = False
    client_whatsapp_sent = False
    if webhook_url:
        token = ""
        try:
            token = settings.get_password("whatsapp_api_token") or ""
        except Exception:
            token = ""

        common_wa_meta = {
            "delivery_note": doc.name,
            "posting_date": posting_date,
            "customer_name": customer_name,
            "grand_total": float(doc.grand_total or 0.0),
        }
        if pdf_b64:
            common_wa_meta["pdf_filename"] = pdf_filename
            common_wa_meta["pdf_base64"] = pdf_b64
            common_wa_meta["media_type"] = "application/pdf"

        try:
            whatsapp_sent = _post_whatsapp_webhook(
                webhook_url,
                token,
                {
                    **common_wa_meta,
                    "event": "delivery_note_created",
                    "recipient_type": "company",
                    "chat_id": orders_chat_id,
                    "to": payload["whatsapp_number"],
                    "message": payload["text"],
                },
            )
        except Exception:
            frappe.log_error(frappe.get_traceback(), "Cima VE Delivery Note WhatsApp Notification Error")

        if client_phone:
            try:
                client_whatsapp_sent = _post_whatsapp_webhook(
                    webhook_url,
                    token,
                    {
                        **common_wa_meta,
                        "event": "delivery_note_client",
                        "recipient_type": "client",
                        "chat_id": "",
                        "to": client_phone,
                        "message": client_mail["whatsapp_text"],
                    },
                )
            except Exception:
                frappe.log_error(frappe.get_traceback(), "Cima VE Delivery Note Client WhatsApp Notification Error")

    return {
        "email_sent": email_sent,
        "client_email_sent": client_email_sent,
        "client_email": client_email,
        "email_recipients": payload["email_recipients"],
        "whatsapp_sent": whatsapp_sent,
        "whatsapp_number": payload["whatsapp_number"],
        "whatsapp_chat_id": orders_chat_id,
        "whatsapp_url": payload["whatsapp_url"],
        "client_whatsapp_sent": client_whatsapp_sent,
        "client_whatsapp_number": client_phone,
        "client_whatsapp_url": client_mail.get("whatsapp_url") or "",
        "pdf_attached": bool(pdf_bytes),
    }


def send_client_payment_whatsapp_notification(
    *,
    customer: str,
    customer_name: str,
    payment_amount: float,
    payment_method: str,
    reference: str = "",
    registered_by: str = "",
    allocations: list[dict] | None = None,
    results: list[dict] | None = None,
    total_pending_after: float = 0.0,
    screenshot_url: str = "",
) -> dict:
    """Envía el comprobante del pago registrado al grupo de WhatsApp Capture de pagos vía webhook."""
    import frappe

    settings = frappe.get_single("Cima VE Settings")
    target_wa = (
        (settings.get("notify_whatsapp_number") or "").strip()
        if settings.meta.has_field("notify_whatsapp_number")
        else ""
    )
    webhook_url = (
        (settings.get("whatsapp_webhook_url") or "").strip()
        if settings.meta.has_field("whatsapp_webhook_url")
        else ""
    )
    payments_chat_id = (
        (settings.get("whatsapp_payments_chat_id") or "").strip()
        if settings.meta.has_field("whatsapp_payments_chat_id")
        else ""
    ) or DEFAULT_WHATSAPP_PAYMENTS_CHAT_ID

    fx = _get_exchange_rate_snapshot()
    bs_rate = float(fx.get("adjusted_rate") or fx.get("bcv_rate") or 0.0)

    res_by_dn = {
        str(r.get("delivery_note") or ""): r
        for r in (results or [])
        if isinstance(r, dict) and r.get("delivery_note")
    }
    enriched_allocs: list[dict] = []
    total_paid_bs = 0.0
    for alloc in allocations or []:
        dn_name = str(alloc.get("delivery_note") or "")
        matched = res_by_dn.get(dn_name) or {}
        total_paid_bs += float(matched.get("paid_now_bs") or 0.0)
        enriched_allocs.append(
            {
                **alloc,
                "new_estado": matched.get("ve_ne_estado") or alloc.get("new_estado") or "",
            }
        )

    abs_screenshot = (screenshot_url or "").strip()
    if abs_screenshot and abs_screenshot.startswith("/"):
        try:
            abs_screenshot = frappe.utils.get_url(abs_screenshot)
        except Exception:
            pass

    registered_by_label = registered_by
    if registered_by:
        try:
            registered_by_label = frappe.utils.get_fullname(registered_by) or registered_by
        except Exception:
            registered_by_label = registered_by

    payload = build_payment_registered_whatsapp_payload(
        customer_name=customer_name or customer,
        payment_amount=payment_amount,
        payment_method=payment_method,
        reference=reference,
        registered_by=registered_by_label,
        allocations=enriched_allocs,
        total_pending_after=total_pending_after,
        bs_rate=bs_rate,
        paid_now_bs=total_paid_bs,
        screenshot_url=abs_screenshot,
        whatsapp_number=target_wa or DEFAULT_NOTIFICATION_WHATSAPP,
        chat_id=payments_chat_id,
    )

    whatsapp_sent = False
    if webhook_url:
        token = ""
        try:
            token = settings.get_password("whatsapp_api_token") or ""
        except Exception:
            token = ""
        try:
            whatsapp_sent = _post_whatsapp_webhook(webhook_url, token, payload)
        except Exception:
            frappe.log_error(frappe.get_traceback(), "Cima VE Payment WhatsApp Notification Error")

    return {
        "whatsapp_sent": whatsapp_sent,
        "chat_id": payments_chat_id,
        "whatsapp_number": payload["to"],
    }


def _resolve_tax_account(company: str, keyword: str = "") -> str:
    import frappe

    filters = {"company": company, "is_group": 0, "account_type": "Tax"}
    accounts = frappe.get_all("Account", filters=filters, pluck="name", limit=20)
    if keyword and accounts:
        match = next((a for a in accounts if keyword.lower() in a.lower()), "")
        if match:
            return match
    if accounts:
        return accounts[0]

    liab = frappe.get_all(
        "Account",
        filters={"company": company, "is_group": 0, "root_type": "Liability"},
        pluck="name",
        limit=1,
    )
    if liab:
        return liab[0]
    any_acc = frappe.get_all("Account", filters={"company": company, "is_group": 0}, pluck="name", limit=1)
    return any_acc[0] if any_acc else ""


def _resolve_customer_phone(customer: str, override_phone: str = "") -> str:
    import frappe

    candidate = (override_phone or "").strip()
    if not candidate and customer:
        candidate = (frappe.db.get_value("Customer", customer, "mobile_no") or "").strip()
    if not candidate and customer:
        links = frappe.get_all(
            "Dynamic Link",
            filters={"link_doctype": "Customer", "link_name": customer, "parenttype": "Contact"},
            pluck="parent",
            limit=5,
        )
        for contact_name in links:
            c_phone = (
                frappe.db.get_value("Contact", contact_name, "mobile_no")
                or frappe.db.get_value("Contact", contact_name, "phone")
                or ""
            ).strip()
            if c_phone:
                candidate = c_phone
                break
    return candidate


def _resolve_customer_email(customer: str, override_email: str = "") -> str:
    import frappe

    candidate = (override_email or "").strip().lower()
    if not candidate:
        candidate = (frappe.db.get_value("Customer", customer, "email_id") or "").strip().lower()
    if not candidate:
        links = frappe.get_all(
            "Dynamic Link",
            filters={"link_doctype": "Customer", "link_name": customer, "parenttype": "Contact"},
            pluck="parent",
            limit=5,
        )
        for contact_name in links:
            c_email = (frappe.db.get_value("Contact", contact_name, "email_id") or "").strip().lower()
            if c_email:
                candidate = c_email
                break
    return candidate


def _resolve_service_parts_selling_prices(
    item_codes: list[str],
    preferred_price_list: str = "",
) -> dict[str, tuple[float, str]]:
    """Resuelve el precio de venta (NUNCA el costo de importación) de repuestos en inventario.
    Prioridad: lista activa (si no es promo inflada) -> Detal USD -> Mayor -> cualquier lista de venta -> standard_rate.
    Devuelve {item_code: (precio_venta_usd, nombre_lista)}.
    """
    import frappe

    clean_codes = sorted({str(c or "").strip() for c in (item_codes or []) if str(c or "").strip()})
    if not clean_codes:
        return {}

    pref = (preferred_price_list or "").strip()
    if "promo" in pref.lower():
        pref = ""

    price_rows = frappe.get_all(
        "Item Price",
        filters={"item_code": ["in", clean_codes], "selling": 1},
        fields=["item_code", "price_list", "price_list_rate"],
        limit_page_length=2000,
    ) or []

    by_item: dict[str, dict[str, float]] = {}
    for row in price_rows:
        rate = float(row.get("price_list_rate") or 0.0)
        pl = str(row.get("price_list") or "").strip()
        if rate > 0 and pl and "promo" not in pl.lower():
            by_item.setdefault(row["item_code"], {})[pl] = round(rate, 2)

    std_rows = frappe.get_all(
        "Item",
        filters={"name": ["in", clean_codes]},
        fields=["name", "standard_rate"],
        limit_page_length=500,
    ) or []
    std_by_item = {r["name"]: round(float(r.get("standard_rate") or 0.0), 2) for r in std_rows}

    preferred_order = [pl for pl in (pref, "Detal USD", "Mayor", "Standard Selling") if pl]
    result: dict[str, tuple[float, str]] = {}
    for code in clean_codes:
        pl_map = by_item.get(code) or {}
        chosen_price = 0.0
        chosen_pl = ""
        for pl in preferred_order:
            if pl in pl_map and pl_map[pl] > 0:
                chosen_price = pl_map[pl]
                chosen_pl = pl
                break
        if chosen_price <= 0 and pl_map:
            first_pl = sorted(pl_map.keys())[0]
            chosen_price = pl_map[first_pl]
            chosen_pl = first_pl
        if chosen_price <= 0:
            chosen_price = max(std_by_item.get(code, 0.0), 0.0)
            chosen_pl = "Precio Estándar" if chosen_price > 0 else ""
        result[code] = (round(chosen_price, 2), chosen_pl)
    return result


@whitelist()
def search_service_parts(
    query: str = "",
    warehouse: str = "",
    price_list: str = "",
    limit: int = 25,
) -> list[dict]:
    """Busca repuestos en inventario con stock disponible mostrando SOLO su precio de venta (nunca el costo interno de CIMA)."""
    import frappe

    user = (getattr(frappe.session, "user", None) or "").strip()
    if not user or user == "Guest":
        frappe.throw("Debes iniciar sesión para consultar repuestos.", frappe.PermissionError)

    q = (query or "").strip()
    wh = (warehouse or "").strip()
    lim = min(max(int(limit or 25), 1), 60)

    conditions = ["i.disabled = 0", "i.is_stock_item = 1"]
    params: dict = {"limit": lim}
    wh_join = ""
    if wh:
        wh_join = "AND b.warehouse = %(warehouse)s"
        params["warehouse"] = wh
    if q:
        conditions.append("(i.item_code LIKE %(q)s OR i.item_name LIKE %(q)s OR COALESCE(i.item_group, '') LIKE %(q)s)")
        params["q"] = f"%{q}%"

    where_sql = " AND ".join(conditions)
    rows = frappe.db.sql(
        f"""
        SELECT
            i.item_code,
            i.item_name,
            i.item_group,
            COALESCE(SUM(b.actual_qty), 0) AS stock_qty
        FROM `tabItem` i
        LEFT JOIN `tabBin` b ON b.item_code = i.item_code {wh_join}
        WHERE {where_sql}
        GROUP BY i.item_code, i.item_name, i.item_group
        HAVING stock_qty > 0
        ORDER BY
            CASE
                WHEN LOWER(COALESCE(i.item_group, '')) LIKE '%%pantalla%%' THEN 0
                WHEN LOWER(COALESCE(i.item_group, '')) LIKE '%%bater%%' THEN 1
                ELSE 2
            END ASC,
            i.item_name ASC
        LIMIT %(limit)s
        """,
        params,
        as_dict=True,
    )
    selling_map = _resolve_service_parts_selling_prices(
        [r["item_code"] for r in (rows or [])],
        preferred_price_list=price_list,
    )
    for r in rows or []:
        sell_price, pl_used = selling_map.get(r["item_code"], (0.0, ""))
        r["stock_qty"] = round(float(r.get("stock_qty") or 0.0), 4)
        r["unit_price"] = round(float(sell_price or 0.0), 2)
        r["price_list_used"] = pl_used
    return rows or []


def _validate_service_internal_parts_stock(
    internal_parts: list[dict],
    warehouse: str,
    price_list: str = "",
) -> dict[str, dict]:
    """Verifica que los repuestos internos existan, sean de inventario, tengan stock y resuelve su precio de venta."""
    import frappe

    if not internal_parts:
        return {}
    if not warehouse:
        frappe.throw("Debe seleccionarse un almacén para descontar repuestos internos de inventario.")

    codes = [row["item_code"] for row in internal_parts]
    items_meta = {
        row["name"]: row
        for row in frappe.get_all(
            "Item",
            filters={"name": ["in", codes]},
            fields=["name", "item_name", "is_stock_item", "stock_uom", "standard_rate"],
            limit_page_length=200,
        )
    }
    bins_meta = {
        row["item_code"]: row
        for row in frappe.get_all(
            "Bin",
            filters={"item_code": ["in", codes], "warehouse": warehouse},
            fields=["item_code", "actual_qty"],
            limit_page_length=200,
        )
    }
    selling_map = _resolve_service_parts_selling_prices(codes, preferred_price_list=price_list)

    resolved: dict[str, dict] = {}
    for row in internal_parts:
        code = row["item_code"]
        qty = float(row["qty"])
        meta = items_meta.get(code)
        if not meta:
            frappe.throw(f"El repuesto interno '{code}' no existe en el inventario.")
        if not int(meta.get("is_stock_item") or 0):
            frappe.throw(f"El artículo '{meta.get('item_name') or code}' no es un artículo de inventario.")
        bin_row = bins_meta.get(code) or {}
        avail = float(bin_row.get("actual_qty") or 0.0)
        if avail + 1e-6 < qty:
            frappe.throw(
                f"Stock insuficiente para el repuesto '{meta.get('item_name') or code}' ({code}): "
                f"disponible {avail:g}, requerido {qty:g} en {warehouse}."
            )
        sell_price, pl_used = selling_map.get(code, (0.0, ""))
        resolved[code] = {
            "item_code": code,
            "item_name": meta.get("item_name") or code,
            "stock_uom": meta.get("stock_uom") or "Unidad",
            "qty": qty,
            "unit_selling_price": round(max(float(sell_price or 0.0), 0.0), 2),
            "price_list_used": pl_used,
        }
    return resolved


def _issue_service_internal_parts(
    dn_doc,
    internal_parts: list[dict],
    resolved_meta: dict[str, dict],
    warehouse: str,
) -> tuple[str, float, str]:
    """Crea y confirma una Salida de Inventario (Material Issue) para los repuestos usados en Servicio Técnico.
    Descuenta del margen del técnico el PRECIO DE VENTA del repuesto (como si lo comprara aparte, nunca el costo interno de CIMA).
    Devuelve (stock_entry_name, total_selling_price_deducted, detalle_legible).
    """
    import frappe

    if not internal_parts:
        return "", 0.0, ""

    se_items = []
    for row in internal_parts:
        code = row["item_code"]
        qty = float(row["qty"])
        se_items.append(
            {
                "item_code": code,
                "qty": qty,
                "s_warehouse": warehouse,
                "uom": (resolved_meta.get(code) or {}).get("stock_uom") or "Unidad",
            }
        )

    se = frappe.get_doc(
        {
            "doctype": "Stock Entry",
            "stock_entry_type": "Material Issue",
            "company": dn_doc.company,
            "posting_date": dn_doc.posting_date,
            "from_warehouse": warehouse,
            "remarks": (
                f"Repuestos internos de Servicio Técnico para Nota de Entrega {dn_doc.name} "
                f"({getattr(dn_doc, 'customer_name', '') or dn_doc.customer})"
            ),
            "items": se_items,
        }
    )
    se.flags.ignore_permissions = True
    se.insert(ignore_permissions=True)
    se.submit()
    se.reload()

    total_deducted = 0.0
    detail_parts: list[str] = []
    for se_row in se.items or []:
        qty = float(getattr(se_row, "qty", 0.0) or 0.0)
        meta = resolved_meta.get(se_row.item_code) or {}
        unit_sell = float(meta.get("unit_selling_price") or 0.0)
        line_amount = round(max(qty * unit_sell, 0.0), 2)
        total_deducted += line_amount
        label = meta.get("item_name") or se_row.item_code
        qty_str = int(qty) if float(qty).is_integer() else qty
        detail_parts.append(f"{label} [{se_row.item_code}] × {qty_str} (${line_amount:.2f})")

    return se.name, round(total_deducted, 2), "; ".join(detail_parts)


def _cancel_linked_service_parts_stock_entry(dn_doc) -> str:
    """Si la Nota de Entrega tiene una salida de repuestos de Servicio Técnico confirmada, la cancela para devolver el stock."""
    import frappe

    se_name = (
        getattr(dn_doc, "ve_ne_repuestos_stock_entry", "")
        if dn_doc.meta.has_field("ve_ne_repuestos_stock_entry")
        else ""
    )
    se_name = str(se_name or "").strip()
    if not se_name or not frappe.db.exists("Stock Entry", se_name):
        return ""
    se = frappe.get_doc("Stock Entry", se_name)
    if int(getattr(se, "docstatus", 0) or 0) == 1:
        se.flags.ignore_permissions = True
        se.cancel()
        return se.name
    return ""


@whitelist()
def create_quick_delivery_note(
    customer: str,
    items: str | list[dict],
    price_list: str = "",
    warehouse: str = "",
    sales_channel: str = "Detal",
    sales_person: str = "",
    notes: str = "",
    manual_discount_enabled: int | bool = 0,
    manual_discount_percentage: float | str = 0.0,
    apply_auto_discount: int | bool = 1,
    commission_option: str = "",
    fecha_vencimiento: str = "",
    customer_email: str = "",
    customer_phone: str = "",
    seller_user: str = "",
    co_seller_user: str = "",
    primary_seller_pct: float | str = 50.0,
    client_package: int | bool = 0,
    service_internal_parts: str | list[dict] | None = None,
    service_external_cost: float | str = 0.0,
    service_external_detail: str = "",
) -> dict:
    """Crea y confirma una Nota de Entrega (Delivery Note): descuenta inventario sin cobrar dinero aún."""
    import frappe
    from cima_ve.api.seller_pos import (
        _apply_required_sales_metadata,
        _resolve_co_seller,
        _resolve_company_and_currency,
        _resolve_effective_seller,
    )

    try:
        svc_parts = parse_service_parts_input(
            internal_parts=service_internal_parts,
            external_cost=service_external_cost,
            external_detail=service_external_detail,
        )
    except ValueError as exc:
        frappe.throw(str(exc))

    session_user = (getattr(frappe.session, "user", None) or "").strip()
    effective_seller_user, seller_name, resolved_sales_person = _resolve_effective_seller(
        requested_seller_user=seller_user,
        requested_sales_person=sales_person,
    )
    co_user, co_name, co_sales_person, resolved_primary_pct = _resolve_co_seller(
        co_seller_user=co_seller_user,
        primary_seller_user=effective_seller_user,
        primary_seller_pct=primary_seller_pct,
    )

    try:
        validated_due_date = validate_due_date(fecha_vencimiento)
    except ValueError as exc:
        frappe.throw(str(exc))

    import re
    from cima_ve.services.credit_reminders_service import normalize_whatsapp_phone

    resolved_email = _resolve_customer_email(customer, customer_email)
    raw_phone_override = (customer_phone or "").strip()
    if raw_phone_override:
        norm_override = normalize_whatsapp_phone(raw_phone_override)
        if len(re.sub(r"\D+", "", norm_override)) < 10:
            frappe.throw("El teléfono WhatsApp del cliente no es válido (ej: 04141234567 o +584141234567).")
        resolved_phone = norm_override
    else:
        resolved_phone = normalize_whatsapp_phone(_resolve_customer_phone(customer))

    if not resolved_email or "@" not in resolved_email or "." not in resolved_email.split("@")[-1]:
        frappe.throw("El correo electrónico del cliente es obligatorio para emitir la Nota de Entrega.")

    if customer_email:
        existing_cust_email = (frappe.db.get_value("Customer", customer, "email_id") or "").strip()
        if not existing_cust_email:
            try:
                frappe.db.set_value("Customer", customer, "email_id", resolved_email, update_modified=False)
            except Exception:
                pass

    if resolved_phone:
        existing_cust_phone = (frappe.db.get_value("Customer", customer, "mobile_no") or "").strip()
        if not existing_cust_phone:
            try:
                frappe.db.set_value("Customer", customer, "mobile_no", resolved_phone, update_modified=False)
            except Exception:
                pass

    parsed_items = json.loads(items) if isinstance(items, str) else items
    validated = validate_quick_invoice_input(customer, parsed_items)
    custom_price_map: dict[str, float] = {}
    for raw_row in parsed_items:
        code = str(raw_row.get("item_code") or "").strip()
        if code and raw_row.get("is_custom_price") and raw_row.get("rate") is not None:
            custom_price_map[code] = max(float(raw_row.get("rate") or 0.0), 0.0)

    company, currency = _resolve_company_and_currency(price_list)

    dn_items = []
    for row in validated:
        item_dict: dict = {
            "item_code": row.item_code,
            "qty": row.qty,
        }
        if warehouse:
            item_dict["warehouse"] = warehouse
        if row.item_code in custom_price_map:
            item_dict["rate"] = custom_price_map[row.item_code]
            item_dict["ignore_pricing_rule"] = 1
        dn_items.append(item_dict)

    default_remark = (
        f"Nota de Entrega ({seller_name}, emitida por {session_user}) — Pendiente por cobrar"
        if effective_seller_user.lower() != session_user.lower()
        else f"Nota de Entrega ({seller_name}) — Pendiente por cobrar"
    )

    doc = frappe.get_doc(
        {
            "doctype": "Delivery Note",
            "company": company,
            "customer": customer,
            "currency": currency,
            "selling_price_list": price_list or None,
            "set_warehouse": warehouse or None,
            "ignore_pricing_rule": 0,
            "ve_vendedor_usuario": effective_seller_user,
            "ve_vendedor_nombre": seller_name,
            "ve_ne_estado": "Pendiente",
            "ve_ne_fecha_vencimiento": validated_due_date,
            "ve_ne_cliente_email": resolved_email,
            "ve_ne_cliente_telefono": resolved_phone,
            "remarks": (notes or default_remark).strip(),
            "items": dn_items,
        }
    )
    comm_enabled, comm_rules = _get_commission_config()
    selected_comm_input = (commission_option or sales_channel or "").strip()
    matched_rule = resolve_commission_rule(selected_comm_input, comm_rules)
    effective_channel = (matched_rule.get("channel") if matched_rule else sales_channel) or "Detal"
    comm_label = (matched_rule.get("label") if matched_rule else selected_comm_input) or effective_channel
    comm_pct = float(matched_rule.get("percentage") or 0.0) if (comm_enabled and matched_rule) else 0.0
    comm_basis = resolve_commission_basis(matched_rule, comm_label, effective_channel)

    if is_non_commission_channel(sales_channel=effective_channel, commission_option=selected_comm_input):
        comm_pct = 0.0
        lowered = f"{selected_comm_input} {effective_channel}".lower()
        if "mercado" in lowered:
            effective_channel = "MercadoLibre"
            comm_label = "MercadoLibre (Sin comisión)"
            if doc.meta.has_field("ve_ne_origen"):
                doc.ve_ne_origen = "MercadoLibre"
        elif "tienda" in lowered:
            effective_channel = "Tienda Web"
            comm_label = "Tienda Web (Sin comisión)"
            if doc.meta.has_field("ve_ne_origen"):
                doc.ve_ne_origen = "Tienda Web"
        elif "consumo interno" in lowered or "equipo" in lowered:
            effective_channel = "Consumo Interno"
            comm_label = "Consumo Interno / Equipo (Sin comisión)"

    _apply_required_sales_metadata(
        doc,
        sales_channel=effective_channel,
        sales_person=resolved_sales_person,
        seller_user=effective_seller_user,
        co_sales_person=co_sales_person,
        primary_seller_pct=resolved_primary_pct if co_user else 100.0,
    )
    if co_user:
        if doc.meta.has_field("ve_co_vendedor_usuario"):
            doc.ve_co_vendedor_usuario = co_user
        if doc.meta.has_field("ve_co_vendedor_nombre"):
            doc.ve_co_vendedor_nombre = co_name
        if doc.meta.has_field("ve_vendedor_pct"):
            doc.ve_vendedor_pct = resolved_primary_pct
    elif doc.meta.has_field("ve_vendedor_pct"):
        doc.ve_vendedor_pct = 100.0
    doc.run_method("set_missing_values")

    if custom_price_map:
        # ERPNext v16 Delivery Note Item no tiene ignore_pricing_rule; solo existe en el documento padre.
        # set_missing_values() ya aplicó Pricing Rules a los ítems sin precio personalizado; congelamos
        # el padre para evitar que doc.insert()/validate() sobrescriba los precios personalizados (ej. PRLE-0001).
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

    subtotal_before_global = round(float(doc.net_total or doc.total or doc.grand_total or 0.0), 2)
    auto_disc_cfg_enabled, auto_disc_tiers = _get_auto_discount_config()
    apply_auto_flag = (
        bool(int(apply_auto_discount))
        if isinstance(apply_auto_discount, (int, str)) and str(apply_auto_discount).strip() != ""
        else bool(apply_auto_discount)
    )
    auto_disc_enabled = bool(auto_disc_cfg_enabled and apply_auto_flag)
    manual_disc_flag = (
        bool(int(manual_discount_enabled))
        if isinstance(manual_discount_enabled, (int, str)) and str(manual_discount_enabled).strip() != ""
        else bool(manual_discount_enabled)
    )
    try:
        manual_disc_pct = float(manual_discount_percentage or 0.0)
    except (TypeError, ValueError):
        manual_disc_pct = 0.0

    disc_info = compute_delivery_note_discounts(
        subtotal=subtotal_before_global,
        auto_discount_enabled=auto_disc_enabled,
        tiers=auto_disc_tiers,
        manual_discount_enabled=manual_disc_flag,
        manual_discount_percentage=manual_disc_pct,
    )

    if disc_info["total_discount_amount"] > 0:
        doc.apply_discount_on = "Net Total"
        doc.discount_amount = disc_info["total_discount_amount"]
        doc.additional_discount_percentage = disc_info["effective_discount_pct"]
        doc.run_method("calculate_taxes_and_totals")

    if doc.meta.has_field("ve_ne_subtotal_sin_descuento"):
        doc.ve_ne_subtotal_sin_descuento = disc_info["subtotal"]
    if doc.meta.has_field("ve_ne_descuento_auto_pct"):
        doc.ve_ne_descuento_auto_pct = disc_info["auto_discount_pct"]
    if doc.meta.has_field("ve_ne_descuento_auto_monto"):
        doc.ve_ne_descuento_auto_monto = disc_info["auto_discount_amount"]
    if doc.meta.has_field("ve_ne_descuento_auto_etiqueta"):
        doc.ve_ne_descuento_auto_etiqueta = disc_info["auto_discount_label"]
    if doc.meta.has_field("ve_ne_descuento_manual_pct"):
        doc.ve_ne_descuento_manual_pct = disc_info["manual_discount_pct"]
    if doc.meta.has_field("ve_ne_descuento_manual_monto"):
        doc.ve_ne_descuento_manual_monto = disc_info["manual_discount_amount"]

    discounted_items: list[dict] = []
    for item_doc in doc.items:
        orig_rate = float(getattr(item_doc, "price_list_rate", 0) or 0)
        final_rate = float(getattr(item_doc, "rate", 0) or 0)
        disc_pct = float(getattr(item_doc, "discount_percentage", 0) or 0)
        disc_amt = float(getattr(item_doc, "discount_amount", 0) or 0)
        if disc_pct > 0 or disc_amt > 0 or (orig_rate > 0 and final_rate < orig_rate - 0.0001):
            discounted_items.append(
                {
                    "item_code": item_doc.item_code,
                    "item_name": item_doc.item_name or item_doc.item_code,
                    "price_list_rate": orig_rate,
                    "rate": final_rate,
                    "discount_percentage": disc_pct,
                    "discount_amount": disc_amt,
                }
            )

    if discounted_items:
        disc_summary = "; ".join(
            f"{d['item_code']} (${d['price_list_rate']:.2f} -> ${d['rate']:.2f})"
            for d in discounted_items
        )
        doc.remarks = f"{doc.remarks} | Descuento en: {disc_summary}".strip(" |")
    if disc_info["auto_discount_amount"] > 0:
        doc.remarks = (
            f"{doc.remarks} | Descuento automático {disc_info['auto_discount_pct']:.2f}% "
            f"({disc_info['auto_discount_label']}): -${disc_info['auto_discount_amount']:.2f}"
        ).strip(" |")
    if disc_info["manual_discount_amount"] > 0:
        doc.remarks = (
            f"{doc.remarks} | Descuento manual {disc_info['manual_discount_pct']:.2f}%: "
            f"-${disc_info['manual_discount_amount']:.2f}"
        ).strip(" |")

    parts_warehouse = doc.set_warehouse or warehouse
    resolved_internal_parts = _validate_service_internal_parts_stock(
        svc_parts["internal_parts"],
        parts_warehouse,
        price_list=price_list,
    )

    doc.flags.ignore_permissions = True
    doc.insert(ignore_permissions=True)
    package_flag = (
        bool(int(client_package))
        if isinstance(client_package, (int, str)) and str(client_package).strip() != ""
        else bool(client_package)
    )
    has_package_discount = bool(
        float(disc_info["total_discount_amount"] or 0) > 0
        or float(getattr(doc, "additional_discount_amount", 0) or 0) > 0
        or any(
            float(getattr(item, "discount_amount", 0) or 0) > 0
            or float(getattr(item, "discount_percentage", 0) or 0) > 0
            or float(getattr(item, "price_list_rate", 0) or 0) - float(getattr(item, "rate", 0) or 0) > 0.0001
            for item in doc.items
        )
        or bool(discounted_items)
    )
    if package_flag and has_package_discount:
        try:
            settings = frappe.get_single("Cima VE Settings")
            minimum_margin_pct = float(
                settings.package_min_margin_pct
                if settings.meta.has_field("package_min_margin_pct")
                and settings.package_min_margin_pct is not None
                else 15
            )
        except Exception:
            minimum_margin_pct = 15.0
        total_cost = _compute_reliable_dn_items_cost(doc.items, default_warehouse=doc.set_warehouse or warehouse)
        net_sale_base = float(
            getattr(doc, "base_net_total", 0)
            or (float(doc.net_total or 0) * float(doc.conversion_rate or 1))
        )
        try:
            validate_package_discount_margin(net_sale_base, total_cost, minimum_margin_pct)
        except ValueError as exc:
            frappe.throw(str(exc))
    doc.submit()
    doc.reload()

    parts_se_name, internal_parts_cost, internal_parts_detail = _issue_service_internal_parts(
        doc,
        svc_parts["internal_parts"],
        resolved_internal_parts,
        parts_warehouse,
    )
    external_part_cost = float(svc_parts["external_cost"] or 0.0)
    external_part_detail = svc_parts["external_detail"]

    dn_items_cost = _compute_dn_items_total_cost(doc.items, default_warehouse=parts_warehouse)
    total_cost = round(dn_items_cost + internal_parts_cost + external_part_cost, 2)
    net_sale = float(doc.net_total or doc.grand_total or 0.0)
    initial_total = round(float(doc.grand_total or 0.0), 2)
    if doc.meta.has_field("ve_ne_monto_total"):
        doc.db_set("ve_ne_monto_total", initial_total, update_modified=False)
    if doc.meta.has_field("ve_ne_monto_pagado"):
        doc.db_set("ve_ne_monto_pagado", 0.0, update_modified=False)
    if doc.meta.has_field("ve_ne_saldo_pendiente"):
        doc.db_set("ve_ne_saldo_pendiente", initial_total, update_modified=False)
    comm_calc = compute_margin_commission(net_sale, total_cost, comm_pct, basis=comm_basis)
    if doc.meta.has_field("ve_ne_comision_opcion"):
        doc.db_set("ve_ne_comision_opcion", comm_label, update_modified=False)
    if doc.meta.has_field("ve_ne_comision_pct"):
        doc.db_set("ve_ne_comision_pct", comm_calc["commission_pct"], update_modified=False)
    if doc.meta.has_field("ve_ne_comision_base"):
        doc.db_set("ve_ne_comision_base", comm_calc["commission_basis"], update_modified=False)
    if doc.meta.has_field("ve_ne_costo_total"):
        doc.db_set("ve_ne_costo_total", comm_calc["total_cost"], update_modified=False)
    if doc.meta.has_field("ve_ne_margen_ganancia"):
        doc.db_set("ve_ne_margen_ganancia", comm_calc["margin_amount"], update_modified=False)
    if doc.meta.has_field("ve_ne_comision_monto"):
        doc.db_set("ve_ne_comision_monto", comm_calc["commission_amount"], update_modified=False)
    if doc.meta.has_field("ve_ne_repuesto_externo_monto"):
        doc.db_set("ve_ne_repuesto_externo_monto", external_part_cost, update_modified=False)
    if doc.meta.has_field("ve_ne_repuesto_externo_detalle"):
        doc.db_set("ve_ne_repuesto_externo_detalle", external_part_detail, update_modified=False)
    if doc.meta.has_field("ve_ne_repuestos_inventario_costo"):
        doc.db_set("ve_ne_repuestos_inventario_costo", internal_parts_cost, update_modified=False)
    if doc.meta.has_field("ve_ne_repuestos_inventario_detalle"):
        doc.db_set("ve_ne_repuestos_inventario_detalle", internal_parts_detail, update_modified=False)
    if doc.meta.has_field("ve_ne_repuestos_stock_entry"):
        doc.db_set("ve_ne_repuestos_stock_entry", parts_se_name, update_modified=False)

    if parts_se_name or external_part_cost > 0:
        parts_comment_bits = []
        if internal_parts_detail:
            parts_comment_bits.append(f"Repuestos inventario ({parts_se_name}): {internal_parts_detail}")
        if external_part_cost > 0:
            parts_comment_bits.append(f"Repuesto externo: ${external_part_cost:.2f} ({external_part_detail})")
        doc.add_comment(
            "Comment",
            f"Servicio Técnico — {' | '.join(parts_comment_bits)} · Margen neto: ${comm_calc['margin_amount']:.2f} · Comisión: ${comm_calc['commission_amount']:.2f}.",
        )

    enqueue_delivery_note_created_notifications(doc.name)

    return {
        "delivery_note": doc.name,
        "status": doc.status,
        "ve_ne_estado": getattr(doc, "ve_ne_estado", None) or "Pendiente",
        "fecha_vencimiento": getattr(doc, "ve_ne_fecha_vencimiento", None) or validated_due_date,
        "customer_email": resolved_email,
        "customer_phone": resolved_phone,
        "currency": doc.currency,
        "net_total": float(doc.net_total or 0),
        "grand_total": float(doc.grand_total or 0),
        "has_discount": bool(discounted_items or disc_info["has_global_discount"]),
        "discounted_items": discounted_items,
        "discount_info": disc_info,
        "commission": {
            "option": comm_label,
            **comm_calc,
        },
        "service_parts": {
            "has_parts": bool(parts_se_name or external_part_cost > 0),
            "internal_parts_stock_entry": parts_se_name,
            "internal_parts_cost": internal_parts_cost,
            "internal_parts_detail": internal_parts_detail,
            "external_part_cost": external_part_cost,
            "external_part_detail": external_part_detail,
            "total_parts_cost": round(internal_parts_cost + external_part_cost, 2),
        },
        "notifications": {"scheduled": True},
        "seller": {
            "user": getattr(doc, "ve_vendedor_usuario", None) or effective_seller_user,
            "fullname": getattr(doc, "ve_vendedor_nombre", None) or seller_name,
            "sales_person": resolved_sales_person,
            "share_pct": resolved_primary_pct if co_user else 100.0,
        },
        "co_seller": (
            {
                "user": co_user,
                "fullname": co_name,
                "sales_person": co_sales_person,
                "share_pct": round(100.0 - resolved_primary_pct, 2),
            }
            if co_user
            else None
        ),
        "is_shared_sale": bool(co_user),
    }


@whitelist()
def get_delivery_notes(
    status: str = "",
    from_date: str = "",
    to_date: str = "",
    seller: str = "",
    search: str = "",
    page: int | None = None,
    page_size: int = 25,
) -> dict:
    """Lista Notas de Entrega. Admin ve todas; otros usuarios solo ven las propias."""
    return _get_delivery_notes(status, from_date, to_date, seller, search, page=page, page_size=page_size)


def _get_delivery_note_items(names: list[str], *, cost_only: bool = False) -> dict[str, list[dict]]:
    import frappe

    if not names:
        return {}
    fields = ["parent", "item_code", "qty", "warehouse", "incoming_rate"]
    if not cost_only:
        fields += ["item_name", "price_list_rate", "rate", "discount_percentage", "discount_amount", "amount"]
    items = frappe.get_all(
        "Delivery Note Item",
        filters={"parenttype": "Delivery Note", "parent": ["in", names]},
        fields=fields,
        order_by="parent asc, idx asc",
    )
    grouped: dict[str, list[dict]] = {}
    for it in items:
        if not cost_only:
            orig_rate = float(it.get("price_list_rate") or 0)
            final_rate = float(it.get("rate") or 0)
            it["has_discount"] = bool(
                float(it.get("discount_percentage") or 0) > 0
                or float(it.get("discount_amount") or 0) > 0
                or (orig_rate > 0 and final_rate < orig_rate - 0.0001)
            )
        grouped.setdefault(it["parent"], []).append(it)
    return grouped


def _set_delivery_note_items(note: dict, items: list[dict]) -> None:
    note["items"] = items
    note["discounted_items_count"] = sum(1 for it in items if it.get("has_discount"))
    note["has_discount"] = bool(note["discounted_items_count"] or note.get("has_global_discount"))


def _get_delivery_notes(
    status: str = "",
    from_date: str = "",
    to_date: str = "",
    seller: str = "",
    search: str = "",
    *,
    page: int | None = None,
    page_size: int = 25,
    customer: str = "",
    delivery_note: str = "",
    include_items: bool = True,
) -> dict:
    import frappe

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión para ver Notas de Entrega.", frappe.PermissionError)

    is_admin = "System Manager" in frappe.get_roles(current_user)
    if current_user == "Administrator":
        is_admin = True
    is_shared_pos = (not is_admin) and ("Cima POS Tablet" in (frappe.get_roles(current_user) or []))
    can_view_all = is_admin or is_shared_pos

    dn_meta = frappe.get_meta("Delivery Note")
    has_estado = dn_meta.has_field("ve_ne_estado")
    has_fecha_venc = dn_meta.has_field("ve_ne_fecha_vencimiento")
    has_vendedor_user = dn_meta.has_field("ve_vendedor_usuario")
    has_vendedor_name = dn_meta.has_field("ve_vendedor_nombre")
    has_co_vendedor_user = dn_meta.has_field("ve_co_vendedor_usuario")
    has_co_vendedor_name = dn_meta.has_field("ve_co_vendedor_nombre")
    has_vendedor_pct = dn_meta.has_field("ve_vendedor_pct")
    has_fecha_res = dn_meta.has_field("ve_ne_fecha_resolucion")
    has_user_res = dn_meta.has_field("ve_ne_usuario_resolucion")
    has_metodo = dn_meta.has_field("ve_ne_metodo_pago")
    has_iva = dn_meta.has_field("ve_ne_aplica_iva")
    has_igtf = dn_meta.has_field("ve_ne_aplica_igtf")
    has_factura = dn_meta.has_field("ve_ne_factura")
    has_motivo = dn_meta.has_field("ve_ne_motivo_cancelacion")
    has_monto_total = dn_meta.has_field("ve_ne_monto_total")
    has_monto_pagado = dn_meta.has_field("ve_ne_monto_pagado")
    has_saldo_pendiente = dn_meta.has_field("ve_ne_saldo_pendiente")
    has_historial_pagos = dn_meta.has_field("ve_ne_historial_pagos")
    has_sub_sin_desc = dn_meta.has_field("ve_ne_subtotal_sin_descuento")
    has_desc_auto_pct = dn_meta.has_field("ve_ne_descuento_auto_pct")
    has_desc_auto_monto = dn_meta.has_field("ve_ne_descuento_auto_monto")
    has_desc_auto_etiq = dn_meta.has_field("ve_ne_descuento_auto_etiqueta")
    has_desc_manual_pct = dn_meta.has_field("ve_ne_descuento_manual_pct")
    has_desc_manual_monto = dn_meta.has_field("ve_ne_descuento_manual_monto")
    has_origen = dn_meta.has_field("ve_ne_origen")
    has_ref_pago = dn_meta.has_field("ve_ne_referencia_pago")
    has_banco_pago = dn_meta.has_field("ve_ne_banco_pago")
    has_comprobante = dn_meta.has_field("ve_ne_comprobante_url")
    has_envio_prov = dn_meta.has_field("ve_ne_envio_proveedor")
    has_envio_costo = dn_meta.has_field("ve_ne_envio_costo")
    has_envio_dir = dn_meta.has_field("ve_ne_envio_direccion")
    has_cli_email = dn_meta.has_field("ve_ne_cliente_email")
    has_cli_tel = dn_meta.has_field("ve_ne_cliente_telefono")
    has_canal_venta = dn_meta.has_field("canal_venta")
    has_com_opcion = dn_meta.has_field("ve_ne_comision_opcion")
    has_com_pct = dn_meta.has_field("ve_ne_comision_pct")
    has_com_base = dn_meta.has_field("ve_ne_comision_base")
    has_costo_total = dn_meta.has_field("ve_ne_costo_total")
    has_margen = dn_meta.has_field("ve_ne_margen_ganancia")
    has_com_monto = dn_meta.has_field("ve_ne_comision_monto")
    has_rep_ext_monto = dn_meta.has_field("ve_ne_repuesto_externo_monto")
    has_rep_ext_det = dn_meta.has_field("ve_ne_repuesto_externo_detalle")
    has_rep_int_costo = dn_meta.has_field("ve_ne_repuestos_inventario_costo")
    has_rep_int_det = dn_meta.has_field("ve_ne_repuestos_inventario_detalle")
    has_rep_se = dn_meta.has_field("ve_ne_repuestos_stock_entry")
    has_tasa_cambio = dn_meta.has_field("ve_ne_tasa_cambio")
    has_monto_bs = dn_meta.has_field("ve_ne_monto_bs")
    has_monto_pagado_bs = dn_meta.has_field("ve_ne_monto_pagado_bs")

    conditions = ["dn.docstatus IN (1, 2)"]
    params: dict = {}

    if from_date:
        conditions.append("dn.posting_date >= %(from_date)s")
        params["from_date"] = from_date
    if to_date:
        conditions.append("dn.posting_date <= %(to_date)s")
        params["to_date"] = to_date
    if not can_view_all:
        if has_vendedor_user:
            primary_expr = "LOWER(COALESCE(NULLIF(dn.ve_vendedor_usuario, ''), dn.owner)) = LOWER(%(current_user)s)"
            if has_co_vendedor_user:
                conditions.append(
                    f"({primary_expr} OR LOWER(COALESCE(dn.ve_co_vendedor_usuario, '')) = LOWER(%(current_user)s))"
                )
            else:
                conditions.append(primary_expr)
        else:
            conditions.append("LOWER(dn.owner) = LOWER(%(current_user)s)")
        params["current_user"] = current_user
    elif seller:
        if has_vendedor_user:
            primary_expr = "COALESCE(NULLIF(dn.ve_vendedor_usuario, ''), dn.owner) = %(seller)s"
            if has_co_vendedor_user:
                conditions.append(
                    f"({primary_expr} OR COALESCE(dn.ve_co_vendedor_usuario, '') = %(seller)s)"
                )
            else:
                conditions.append(primary_expr)
        else:
            conditions.append("dn.owner = %(seller)s")
        params["seller"] = seller
    if search:
        conditions.append("(dn.name LIKE %(q)s OR dn.customer LIKE %(q)s OR dn.customer_name LIKE %(q)s)")
        params["q"] = f"%{search.strip()}%"
    if delivery_note:
        conditions.append("dn.name = %(delivery_note)s")
        params["delivery_note"] = delivery_note
    elif customer:
        conditions.append("dn.customer = %(customer)s")
        params["customer"] = customer

    select_cols = [
        "dn.name",
        "dn.docstatus",
        "dn.posting_date",
        "dn.posting_time",
        "dn.creation",
        "dn.owner",
        "dn.customer",
        "dn.customer_name",
        "dn.currency",
        "dn.total",
        "dn.net_total",
        "dn.grand_total",
        "dn.discount_amount",
        "dn.additional_discount_percentage",
        "dn.total_qty",
        "dn.status",
        "COALESCE(NULLIF(dn.ve_vendedor_usuario, ''), dn.owner) AS seller_user" if has_vendedor_user else "dn.owner AS seller_user",
        "dn.ve_vendedor_nombre AS seller_name" if has_vendedor_name else "'' AS seller_name",
        "dn.ve_co_vendedor_usuario AS co_seller_user" if has_co_vendedor_user else "'' AS co_seller_user",
        "dn.ve_co_vendedor_nombre AS co_seller_name" if has_co_vendedor_name else "'' AS co_seller_name",
        "dn.ve_vendedor_pct AS ve_vendedor_pct" if has_vendedor_pct else "100 AS ve_vendedor_pct",
        "dn.ve_ne_estado AS ve_ne_estado" if has_estado else "'' AS ve_ne_estado",
        "dn.ve_ne_fecha_vencimiento AS ve_ne_fecha_vencimiento" if has_fecha_venc else "NULL AS ve_ne_fecha_vencimiento",
        "dn.ve_ne_fecha_resolucion AS ve_ne_fecha_resolucion" if has_fecha_res else "NULL AS ve_ne_fecha_resolucion",
        "dn.ve_ne_usuario_resolucion AS ve_ne_usuario_resolucion" if has_user_res else "'' AS ve_ne_usuario_resolucion",
        "dn.ve_ne_metodo_pago AS ve_ne_metodo_pago" if has_metodo else "'' AS ve_ne_metodo_pago",
        "dn.ve_ne_aplica_iva AS ve_ne_aplica_iva" if has_iva else "0 AS ve_ne_aplica_iva",
        "dn.ve_ne_aplica_igtf AS ve_ne_aplica_igtf" if has_igtf else "0 AS ve_ne_aplica_igtf",
        "dn.ve_ne_factura AS ve_ne_factura" if has_factura else "'' AS ve_ne_factura",
        "dn.ve_ne_motivo_cancelacion AS ve_ne_motivo_cancelacion" if has_motivo else "'' AS ve_ne_motivo_cancelacion",
        "dn.ve_ne_monto_total AS ve_ne_monto_total" if has_monto_total else "0 AS ve_ne_monto_total",
        "dn.ve_ne_monto_pagado AS ve_ne_monto_pagado" if has_monto_pagado else "0 AS ve_ne_monto_pagado",
        "dn.ve_ne_saldo_pendiente AS ve_ne_saldo_pendiente" if has_saldo_pendiente else "0 AS ve_ne_saldo_pendiente",
        "dn.ve_ne_historial_pagos AS ve_ne_historial_pagos" if has_historial_pagos else "'' AS ve_ne_historial_pagos",
        "dn.ve_ne_subtotal_sin_descuento AS ve_ne_subtotal_sin_descuento" if has_sub_sin_desc else "0 AS ve_ne_subtotal_sin_descuento",
        "dn.ve_ne_descuento_auto_pct AS ve_ne_descuento_auto_pct" if has_desc_auto_pct else "0 AS ve_ne_descuento_auto_pct",
        "dn.ve_ne_descuento_auto_monto AS ve_ne_descuento_auto_monto" if has_desc_auto_monto else "0 AS ve_ne_descuento_auto_monto",
        "dn.ve_ne_descuento_auto_etiqueta AS ve_ne_descuento_auto_etiqueta" if has_desc_auto_etiq else "'' AS ve_ne_descuento_auto_etiqueta",
        "dn.ve_ne_descuento_manual_pct AS ve_ne_descuento_manual_pct" if has_desc_manual_pct else "0 AS ve_ne_descuento_manual_pct",
        "dn.ve_ne_descuento_manual_monto AS ve_ne_descuento_manual_monto" if has_desc_manual_monto else "0 AS ve_ne_descuento_manual_monto",
        "dn.ve_ne_origen AS ve_ne_origen" if has_origen else "'Facturación Rápida' AS ve_ne_origen",
        "dn.ve_ne_referencia_pago AS ve_ne_referencia_pago" if has_ref_pago else "'' AS ve_ne_referencia_pago",
        "dn.ve_ne_banco_pago AS ve_ne_banco_pago" if has_banco_pago else "'' AS ve_ne_banco_pago",
        "dn.ve_ne_comprobante_url AS ve_ne_comprobante_url" if has_comprobante else "'' AS ve_ne_comprobante_url",
        "dn.ve_ne_envio_proveedor AS ve_ne_envio_proveedor" if has_envio_prov else "'' AS ve_ne_envio_proveedor",
        "dn.ve_ne_envio_costo AS ve_ne_envio_costo" if has_envio_costo else "0 AS ve_ne_envio_costo",
        "dn.ve_ne_envio_direccion AS ve_ne_envio_direccion" if has_envio_dir else "'' AS ve_ne_envio_direccion",
        "dn.ve_ne_cliente_email AS ve_ne_cliente_email" if has_cli_email else "'' AS ve_ne_cliente_email",
        "dn.ve_ne_cliente_telefono AS ve_ne_cliente_telefono" if has_cli_tel else "'' AS ve_ne_cliente_telefono",
        "dn.canal_venta AS canal_venta" if has_canal_venta else "'' AS canal_venta",
        "dn.ve_ne_comision_opcion AS ve_ne_comision_opcion" if has_com_opcion else "'' AS ve_ne_comision_opcion",
        "dn.ve_ne_comision_pct AS ve_ne_comision_pct" if has_com_pct else "0 AS ve_ne_comision_pct",
        "dn.ve_ne_comision_base AS ve_ne_comision_base" if has_com_base else "'' AS ve_ne_comision_base",
        "dn.ve_ne_costo_total AS ve_ne_costo_total" if has_costo_total else "0 AS ve_ne_costo_total",
        "dn.ve_ne_margen_ganancia AS ve_ne_margen_ganancia" if has_margen else "0 AS ve_ne_margen_ganancia",
        "dn.ve_ne_comision_monto AS ve_ne_comision_monto" if has_com_monto else "0 AS ve_ne_comision_monto",
        "dn.ve_ne_repuesto_externo_monto AS ve_ne_repuesto_externo_monto" if has_rep_ext_monto else "0 AS ve_ne_repuesto_externo_monto",
        "dn.ve_ne_repuesto_externo_detalle AS ve_ne_repuesto_externo_detalle" if has_rep_ext_det else "'' AS ve_ne_repuesto_externo_detalle",
        "dn.ve_ne_repuestos_inventario_costo AS ve_ne_repuestos_inventario_costo" if has_rep_int_costo else "0 AS ve_ne_repuestos_inventario_costo",
        "dn.ve_ne_repuestos_inventario_detalle AS ve_ne_repuestos_inventario_detalle" if has_rep_int_det else "'' AS ve_ne_repuestos_inventario_detalle",
        "dn.ve_ne_repuestos_stock_entry AS ve_ne_repuestos_stock_entry" if has_rep_se else "'' AS ve_ne_repuestos_stock_entry",
        "dn.ve_ne_tasa_cambio AS ve_ne_tasa_cambio" if has_tasa_cambio else "0 AS ve_ne_tasa_cambio",
        "dn.ve_ne_monto_bs AS ve_ne_monto_bs" if has_monto_bs else "0 AS ve_ne_monto_bs",
        "dn.ve_ne_monto_pagado_bs AS ve_ne_monto_pagado_bs" if has_monto_pagado_bs else "0 AS ve_ne_monto_pagado_bs",
    ]

    rows = frappe.db.sql(
        f"""
        SELECT {", ".join(select_cols)}
        FROM `tabDelivery Note` dn
        WHERE {" AND ".join(conditions)}
        ORDER BY dn.creation DESC, dn.name DESC
        {"" if customer or delivery_note else "LIMIT 300"}
        """,
        params,
        as_dict=True,
    )

    items_by_dn = _get_delivery_note_items([r["name"] for r in rows]) if page is None and include_items else {}
    comm_enabled, comm_rules = _get_commission_config()
    fallback_rules = {}
    if comm_enabled:
        for r in rows:
            if (
                int(r.get("docstatus") or 0) == 2
                or (r.get("ve_ne_estado") or "").strip() == "Cancelada"
                or float(r.get("ve_ne_comision_pct") or 0.0) > 0
                or is_non_commission_channel(r.get("ve_ne_origen"), r.get("canal_venta"), r.get("ve_ne_comision_opcion"))
            ):
                continue
            rule = resolve_commission_rule(r.get("ve_ne_comision_opcion") or r.get("canal_venta") or "", comm_rules)
            if rule:
                fallback_rules[r["name"]] = rule

    cost_items = (
        items_by_dn if page is None and include_items
        else _get_delivery_note_items(list(fallback_rules), cost_only=True)
    )
    missing_costs = [
        it for name in fallback_rules for it in cost_items.get(name, [])
        if float(it.get("incoming_rate") or 0) <= 0
    ]
    bin_costs, item_costs = _resolve_items_unit_costs(
        [it["item_code"] for it in missing_costs if it.get("item_code")],
        [it["warehouse"] for it in missing_costs if it.get("warehouse")],
    )
    seller_names = {}

    for r in rows:
        if page is None and include_items:
            _set_delivery_note_items(r, items_by_dn.get(r["name"], []))
        if not r.get("seller_name") and r.get("seller_user"):
            user = r["seller_user"]
            if user not in seller_names:
                seller_names[user] = frappe.utils.get_fullname(user) or user
            r["seller_name"] = seller_names[user]
        if not r.get("co_seller_name") and r.get("co_seller_user"):
            co_u = r["co_seller_user"]
            if co_u not in seller_names:
                seller_names[co_u] = frappe.utils.get_fullname(co_u) or co_u
            r["co_seller_name"] = seller_names[co_u]

        is_cancelled = int(r.get("docstatus") or 0) == 2 or (r.get("ve_ne_estado") or "") == "Cancelada"
        is_excluded_channel = is_non_commission_channel(
            r.get("ve_ne_origen"),
            r.get("canal_venta"),
            r.get("ve_ne_comision_opcion"),
        )
        if is_excluded_channel:
            r["ve_ne_comision_pct"] = 0.0
            r["ve_ne_comision_monto"] = 0.0
        elif comm_enabled and not is_cancelled:
            stored_pct = float(r.get("ve_ne_comision_pct") or 0.0)
            net_sale = float(r.get("net_total") or r.get("grand_total") or 0.0)
            if stored_pct <= 0.0:
                rule = fallback_rules.get(r["name"])
                if rule:
                    calc_cost = _compute_dn_items_total_cost(
                        cost_items.get(r["name"], []),
                        bin_costs=bin_costs,
                        item_costs=item_costs,
                    )
                    calc_cost = round(
                        calc_cost
                        + float(r.get("ve_ne_repuesto_externo_monto") or 0.0)
                        + float(r.get("ve_ne_repuestos_inventario_costo") or 0.0),
                        2,
                    )
                    rule_basis = resolve_commission_basis(rule, r.get("ve_ne_comision_opcion"), r.get("canal_venta"))
                    calc = compute_margin_commission(
                        net_sale,
                        calc_cost,
                        float(rule.get("percentage") or 0.0),
                        basis=rule_basis,
                    )
                    r["ve_ne_comision_opcion"] = rule.get("label") or ""
                    r["ve_ne_comision_pct"] = calc["commission_pct"]
                    r["ve_ne_comision_base"] = calc["commission_basis"]
                    r["ve_ne_costo_total"] = calc["total_cost"]
                    r["ve_ne_margen_ganancia"] = calc["margin_amount"]
                    r["ve_ne_comision_monto"] = calc["commission_amount"]
                    r["_commission_computed_fallback"] = True
            else:
                stored_cost = float(r.get("ve_ne_costo_total") or 0.0)
                stored_basis = resolve_commission_basis(
                    r.get("ve_ne_comision_base"),
                    r.get("ve_ne_comision_opcion"),
                    r.get("canal_venta"),
                )
                calc = compute_margin_commission(net_sale, stored_cost, stored_pct, basis=stored_basis)
                stored_comm = round(float(r.get("ve_ne_comision_monto") or 0.0), 2)
                if abs(stored_comm - calc["commission_amount"]) > 0.01:
                    r["ve_ne_comision_monto"] = calc["commission_amount"]
                    r["_commission_computed_fallback"] = True

    summarized = summarize_delivery_notes(rows)
    if status == "Pendiente":
        summarized["notes"] = [
            n for n in summarized["notes"] if n["ve_ne_estado"] in ("Pendiente", "Pago Parcial")
        ]
    elif status:
        summarized["notes"] = [n for n in summarized["notes"] if n["ve_ne_estado"] == status]

    fx_snapshot = _get_exchange_rate_snapshot()
    current_bs_rate = float(fx_snapshot.get("adjusted_rate") or fx_snapshot.get("bcv_rate") or 0.0)

    filtered_active = [n for n in summarized["notes"] if n.get("ve_ne_estado") != "Cancelada"]
    for n in summarized["notes"]:
        split = compute_note_commission_currency_split(n, fallback_bs_rate=current_bs_rate)
        n["commission_usd"] = split["commission_usd"]
        n["commission_bs_usd_equiv"] = split["commission_bs_usd_equiv"]
        n["commission_bs"] = split["commission_bs"]

    summarized["summary"]["filtered_commission"] = round(
        sum(float(n.get("commission_amount") or 0.0) for n in filtered_active), 2
    )
    summarized["summary"]["filtered_commission_usd"] = round(
        sum(float(n.get("commission_usd") or 0.0) for n in filtered_active), 2
    )
    summarized["summary"]["filtered_commission_bs_usd_equiv"] = round(
        sum(float(n.get("commission_bs_usd_equiv") or 0.0) for n in filtered_active), 2
    )
    summarized["summary"]["filtered_commission_bs"] = round(
        sum(float(n.get("commission_bs") or 0.0) for n in filtered_active), 2
    )
    summarized["summary"]["filtered_margin"] = round(
        sum(float(n.get("margin_amount") or 0.0) for n in filtered_active), 2
    )
    summarized["summary"]["filtered_cost"] = round(
        sum(float(n.get("cost_total") or 0.0) for n in filtered_active), 2
    )
    summarized["summary"]["filtered_paid_commission"] = round(
        sum(float(n.get("commission_amount") or 0.0) for n in filtered_active if n.get("ve_ne_estado") == "Pagada"),
        2,
    )
    summarized["summary"]["filtered_pending_commission"] = round(
        sum(float(n.get("commission_amount") or 0.0) for n in filtered_active if n.get("ve_ne_estado") != "Pagada"),
        2,
    )
    summarized["commission_by_seller"] = summarize_seller_commissions(summarized["notes"], current_bs_rate=current_bs_rate)
    summarized["clients"] = summarize_client_delivery_notes(summarized["notes"])

    if page is not None:
        size = min(max(int(page_size), 1), 100)
        total = len(summarized["notes"])
        # Keep every client's notes together on the same page whenever they fit within `size`,
        # so a client card is never cut in half across pages. Only chunk a single client when
        # that individual client has more than `size` notes.
        client_pages: list[list[dict]] = []
        bucket_clients: list[dict] = []
        bucket_notes = 0
        for client in summarized["clients"]:
            c_notes = client.get("notes") or []
            if len(c_notes) > size:
                if bucket_clients:
                    client_pages.append(bucket_clients)
                    bucket_clients = []
                    bucket_notes = 0
                for idx in range(0, len(c_notes), size):
                    client_pages.append([{**client, "notes": c_notes[idx : idx + size]}])
            else:
                if bucket_clients and bucket_notes + len(c_notes) > size:
                    client_pages.append(bucket_clients)
                    bucket_clients = [client]
                    bucket_notes = len(c_notes)
                else:
                    bucket_clients.append(client)
                    bucket_notes += len(c_notes)
        if bucket_clients:
            client_pages.append(bucket_clients)

        pages = max(len(client_pages), 1)
        current_page = min(max(int(page), 1), pages)
        visible_clients = client_pages[current_page - 1] if client_pages else []
        visible = [n for client in visible_clients for n in (client.get("notes") or [])]
        visible_items = _get_delivery_note_items([n["name"] for n in visible])
        for n in visible:
            _set_delivery_note_items(n, visible_items.get(n["name"], []))
        summarized["clients"] = visible_clients
        summarized["notes"] = visible
        summarized["pagination"] = {"page": current_page, "page_size": size, "total": total, "pages": pages}

    # Always attach real unfiltered customer totals on paginated/list views when any filter is active
    # so the UI never under-reports a client's real pending balance or hides notes silently.
    has_active_filter = bool(status or seller or from_date or to_date)
    visible_customer_ids = [c["customer"] for c in (summarized.get("clients") or []) if c.get("customer")]
    real_totals_by_customer: dict[str, dict] = {}
    if has_active_filter and not customer and not delivery_note and visible_customer_ids:
        rt_conds = ["dn.docstatus = 1", "dn.customer IN %(customers)s"]
        rt_params: dict = {"customers": tuple(visible_customer_ids)}
        if has_estado:
            rt_conds.append("COALESCE(NULLIF(dn.ve_ne_estado, ''), 'Pendiente') != 'Cancelada'")
        if not can_view_all:
            if has_vendedor_user:
                rt_primary = "LOWER(COALESCE(NULLIF(dn.ve_vendedor_usuario, ''), dn.owner)) = LOWER(%(current_user)s)"
                if has_co_vendedor_user:
                    rt_conds.append(
                        f"({rt_primary} OR LOWER(COALESCE(dn.ve_co_vendedor_usuario, '')) = LOWER(%(current_user)s))"
                    )
                else:
                    rt_conds.append(rt_primary)
            else:
                rt_conds.append("LOWER(dn.owner) = LOWER(%(current_user)s)")
            rt_params["current_user"] = current_user
        total_expr = "CASE WHEN COALESCE(dn.ve_ne_monto_total, 0) > 0 THEN dn.ve_ne_monto_total ELSE dn.grand_total END" if has_monto_total else "dn.grand_total"
        paid_expr = "COALESCE(dn.ve_ne_monto_pagado, 0)" if has_monto_pagado else "0"
        estado_expr = "COALESCE(NULLIF(dn.ve_ne_estado, ''), 'Pendiente')" if has_estado else "'Pendiente'"
        try:
            rt_rows = frappe.db.sql(
                f"""
                SELECT
                    dn.customer AS customer,
                    COUNT(*) AS real_total_notes_count,
                    SUM(CASE WHEN {estado_expr} IN ('Pendiente', 'Pago Parcial') THEN 1 ELSE 0 END) AS real_pending_notes_count,
                    SUM(CASE WHEN {estado_expr} IN ('Pendiente', 'Pago Parcial') THEN GREATEST(({total_expr}) - ({paid_expr}), 0) ELSE 0 END) AS real_pending_amount
                FROM `tabDelivery Note` dn
                WHERE {" AND ".join(rt_conds)}
                GROUP BY dn.customer
                """,
                rt_params,
                as_dict=True,
            ) or []
            for row in rt_rows:
                if isinstance(row, dict) and "real_total_notes_count" in row and row.get("customer"):
                    real_totals_by_customer[row["customer"]] = {
                        "real_total_notes_count": int(row.get("real_total_notes_count") or 0),
                        "real_pending_notes_count": int(row.get("real_pending_notes_count") or 0),
                        "real_pending_amount": round(float(row.get("real_pending_amount") or 0.0), 2),
                    }
        except Exception:
            real_totals_by_customer = {}

    for client in summarized.get("clients") or []:
        visible_active = [n for n in (client.get("notes") or []) if n.get("ve_ne_estado") != "Cancelada"]
        filtered_pending = round(float(client.get("pending_amount") or 0.0), 2)
        rt = real_totals_by_customer.get(client.get("customer") or "")
        if rt:
            client["real_total_notes_count"] = rt["real_total_notes_count"]
            client["real_pending_notes_count"] = rt["real_pending_notes_count"]
            client["real_pending_amount"] = rt["real_pending_amount"]
            client["hidden_notes_count"] = max(rt["real_total_notes_count"] - len(visible_active), 0)
            client["hidden_pending_amount"] = round(max(rt["real_pending_amount"] - filtered_pending, 0.0), 2)
        else:
            client["real_total_notes_count"] = len(visible_active)
            client["real_pending_notes_count"] = int(client.get("pending_notes_count") or 0)
            client["real_pending_amount"] = filtered_pending
            client["hidden_notes_count"] = 0
            client["hidden_pending_amount"] = 0.0

    iva_rate, igtf_rate = _get_tax_rates()
    modes = frappe.get_all("Mode of Payment", filters={"enabled": 1}, pluck="name", order_by="name asc")
    payment_options = modes or ["Efectivo USD", "Efectivo Bs", "Contado USD", "Pago Móvil / Bs", "Cashea", "Punto de Venta", "Zelle", "Binance Pay", "Transferencia Bancaria"]
    for default_m in ["Efectivo USD", "Efectivo Bs", "Contado USD", "Pago Móvil / Bs", "Cashea", "Punto de Venta", "Zelle", "Binance Pay", "Transferencia Bancaria"]:
        if default_m not in payment_options:
            payment_options.append(default_m)

    if can_view_all:
        sellers = sorted(
            {
                u
                for n in rows
                for u in (n.get("seller_user"), n.get("co_seller_user"))
                if u
            }
        )
        seller_options = [
            {"user": u, "fullname": seller_names.get(u) or frappe.utils.get_fullname(u) or u}
            for u in sellers
        ]
    else:
        seller_options = [
            {"user": current_user, "fullname": frappe.utils.get_fullname(current_user) or current_user}
        ]

    all_selectable_sellers = []
    if is_admin:
        try:
            from cima_ve.api.seller_pos import _fetch_enabled_sales_persons, _get_selectable_sellers

            all_selectable_sellers = _get_selectable_sellers(
                current_user,
                _fetch_enabled_sales_persons(),
                exclude_current=False,
            )
        except Exception:
            all_selectable_sellers = seller_options

    if is_shared_pos:
        summarized["commission_by_seller"] = []
        for key in (
            "filtered_commission",
            "filtered_commission_usd",
            "filtered_commission_bs_usd_equiv",
            "filtered_commission_bs",
            "filtered_margin",
            "filtered_cost",
            "filtered_paid_commission",
            "filtered_pending_commission",
        ):
            summarized["summary"][key] = 0.0
        for note in summarized.get("notes") or []:
            for field in (
                "cost_total",
                "margin_amount",
                "commission_amount",
                "commission_pct",
                "commission_usd",
                "commission_bs_usd_equiv",
                "commission_bs",
            ):
                if field in note:
                    note[field] = 0.0
            note["commission_option"] = ""
        for client in summarized.get("clients") or []:
            for note in client.get("notes") or []:
                for field in (
                    "cost_total",
                    "margin_amount",
                    "commission_amount",
                    "commission_pct",
                    "commission_usd",
                    "commission_bs_usd_equiv",
                    "commission_bs",
                ):
                    if field in note:
                        note[field] = 0.0
                note["commission_option"] = ""

    from cima_ve.services.reconciliation_service import DESTINATION_BANKS

    user_roles = set(frappe.get_roles(current_user) or [])
    can_process_warranty = bool(
        is_admin
        or user_roles.intersection({"System Manager", "Accounts Manager", "Sales Manager", "Stock Manager", "Almacén CIMA", "Cima POS Tablet"})
    )

    summarized["config"] = {
        "is_admin": is_admin,
        "is_shared_pos": is_shared_pos,
        "can_filter_sellers": can_view_all,
        "can_process_warranty": can_process_warranty,
        "can_edit_shared_sellers": is_admin,
        "show_financials": not is_shared_pos,
        "current_user": current_user,
        "iva_rate": iva_rate,
        "igtf_rate": igtf_rate,
        "payment_methods": payment_options,
        "payment_method_currencies": {m: get_payment_method_currency(m) for m in payment_options},
        "destination_banks": list(DESTINATION_BANKS),
        "sellers": seller_options,
        "all_sellers": all_selectable_sellers or seller_options,
        "exchange_rate": fx_snapshot,
        "commission_enabled": comm_enabled and not is_shared_pos,
        "commission_rules": [] if is_shared_pos else comm_rules,
    }
    return summarized


@whitelist()
def update_delivery_note_sellers(
    delivery_note: str,
    seller_user: str = "",
    co_seller_user: str = "",
    primary_seller_pct: float | str = 50.0,
) -> dict:
    """Asigna o actualiza los vendedores (1 o 2 en venta compartida) y su % de comisión en una Nota de Entrega existente."""
    import frappe
    from cima_ve.api.seller_pos import _resolve_co_seller, _resolve_effective_seller

    frappe.only_for(["System Manager", "Accounts Manager", "Sales Manager"])

    dn_name = (delivery_note or "").strip()
    if not dn_name or not frappe.db.exists("Delivery Note", dn_name):
        frappe.throw("No existe la Nota de Entrega indicada.")

    doc = frappe.get_doc("Delivery Note", dn_name)
    if doc.docstatus == 2 or (getattr(doc, "ve_ne_estado", None) or "") == "Cancelada":
        frappe.throw("No se pueden cambiar los vendedores de una Nota de Entrega cancelada.")

    if frappe.db.table_exists("Cima Commission Payout"):
        settled = frappe.db.sql(
            """
            SELECT p.name, p.seller_name
            FROM `tabCima Commission Payout Item` i
            INNER JOIN `tabCima Commission Payout` p ON p.name = i.parent
            WHERE p.status = 'Pagada' AND i.delivery_note = %(dn)s
            LIMIT 1
            """,
            {"dn": dn_name},
            as_dict=True,
        )
        if settled:
            frappe.throw(
                f"Esta nota ya fue liquidada en el pago de comisión {settled[0]['name']} ({settled[0].get('seller_name') or ''}). "
                "Anula primero esa liquidación si necesitas cambiar el reparto de vendedores."
            )

    target_primary = (seller_user or "").strip() or (getattr(doc, "ve_vendedor_usuario", None) or doc.owner or "").strip()
    primary_user, primary_name, _ = _resolve_effective_seller(requested_seller_user=target_primary)
    co_user, co_name, _, resolved_primary_pct = _resolve_co_seller(
        co_seller_user=co_seller_user,
        primary_seller_user=primary_user,
        primary_seller_pct=primary_seller_pct,
    )

    updates: dict = {}
    if doc.meta.has_field("ve_vendedor_usuario"):
        updates["ve_vendedor_usuario"] = primary_user
    if doc.meta.has_field("ve_vendedor_nombre"):
        updates["ve_vendedor_nombre"] = primary_name
    if doc.meta.has_field("ve_co_vendedor_usuario"):
        updates["ve_co_vendedor_usuario"] = co_user or None
    if doc.meta.has_field("ve_co_vendedor_nombre"):
        updates["ve_co_vendedor_nombre"] = co_name or None
    if doc.meta.has_field("ve_vendedor_pct"):
        updates["ve_vendedor_pct"] = resolved_primary_pct if co_user else 100.0

    if updates:
        frappe.db.set_value("Delivery Note", dn_name, updates, update_modified=True)

    current_user = frappe.session.user
    if co_user:
        co_pct = round(100.0 - resolved_primary_pct, 2)
        audit_msg = (
            f"Venta configurada como compartida por {current_user}: "
            f"{primary_name} ({resolved_primary_pct:.0f}%) + {co_name} ({co_pct:.0f}%)."
        )
    else:
        audit_msg = f"Vendedor actualizado por {current_user}: {primary_name} (100%)."
    doc.flags.ignore_permissions = True
    doc.add_comment("Comment", audit_msg)

    return {
        "ok": True,
        "delivery_note": dn_name,
        "seller_user": primary_user,
        "seller_name": primary_name,
        "co_seller_user": co_user,
        "co_seller_name": co_name,
        "seller_share_pct": resolved_primary_pct if co_user else 100.0,
        "co_seller_share_pct": round(100.0 - resolved_primary_pct, 2) if co_user else 0.0,
        "is_shared_sale": bool(co_user),
    }


@whitelist()
def send_overdue_delivery_notes_report() -> dict:
    """Dispara manualmente el reporte por correo de Notas de Entrega vencidas sin pago completo (solo System Manager)."""
    import frappe
    from cima_ve.tasks import send_monday_overdue_delivery_notes_alert

    frappe.only_for("System Manager")
    return send_monday_overdue_delivery_notes_alert(force=True)


@whitelist()
def sync_pending_delivery_note_balances() -> dict:
    """Sincroniza en BD ve_ne_monto_total, ve_ne_saldo_pendiente y ve_ne_referencia_pago en Notas de Entrega existentes (solo System Manager)."""
    import frappe
    from cima_ve.services.delivery_note_service import parse_payment_history

    frappe.only_for("System Manager")

    dn_meta = frappe.get_meta("Delivery Note")
    has_total = dn_meta.has_field("ve_ne_monto_total")
    has_rem = dn_meta.has_field("ve_ne_saldo_pendiente")
    has_ref = dn_meta.has_field("ve_ne_referencia_pago")
    has_hist = dn_meta.has_field("ve_ne_historial_pagos")

    rows = frappe.db.sql(
        """
        SELECT name, grand_total, ve_ne_estado, ve_ne_monto_total, ve_ne_monto_pagado,
               ve_ne_saldo_pendiente, ve_ne_referencia_pago, ve_ne_historial_pagos
        FROM `tabDelivery Note`
        WHERE docstatus = 1
        """,
        as_dict=True,
    ) or []

    updated = 0
    for r in rows:
        estado = (r.get("ve_ne_estado") or "Pendiente").strip()
        gt = round(float(r.get("grand_total") or 0.0), 2)
        stored_total = round(float(r.get("ve_ne_monto_total") or 0.0), 2)
        paid = round(float(r.get("ve_ne_monto_pagado") or 0.0), 2)
        stored_rem = round(float(r.get("ve_ne_saldo_pendiente") or 0.0), 2)

        eff_total = stored_total if stored_total > 0 else gt
        expected_rem = 0.0 if estado in ("Pagada", "Cancelada") else round(max(eff_total - paid, 0.0), 2)

        updates: dict = {}
        if has_total and abs(stored_total - eff_total) > 0.01:
            updates["ve_ne_monto_total"] = eff_total
        if has_rem and abs(stored_rem - expected_rem) > 0.01:
            updates["ve_ne_saldo_pendiente"] = expected_rem
        if has_ref and has_hist and not (r.get("ve_ne_referencia_pago") or "").strip():
            hist = parse_payment_history(r.get("ve_ne_historial_pagos") or "")
            last_ref = next((str(h.get("reference") or "").strip() for h in reversed(hist) if (h.get("reference") or "").strip()), "")
            if last_ref:
                updates["ve_ne_referencia_pago"] = last_ref

        if updates:
            frappe.db.set_value("Delivery Note", r["name"], updates, update_modified=False)
            updated += 1

    return {"ok": True, "scanned": len(rows), "updated": updated}


@whitelist()
def update_delivery_note_payment_method(delivery_note: str, payment_method: str) -> dict:
    """Permite a administración corregir el método de pago registrado en una Nota de Entrega ya pagada."""
    import frappe
    from cima_ve.services.delivery_note_service import parse_payment_history

    frappe.only_for("System Manager")

    dn_name = (delivery_note or "").strip()
    new_method = (payment_method or "").strip()
    if not dn_name or not new_method:
        frappe.throw("Debes indicar la Nota de Entrega y el método de pago.")
    dn = frappe.get_doc("Delivery Note", dn_name)
    old_method = (getattr(dn, "ve_ne_metodo_pago", "") or "").strip()

    updates: dict = {"ve_ne_metodo_pago": new_method}
    if dn.meta.has_field("ve_ne_historial_pagos"):
        hist = parse_payment_history(getattr(dn, "ve_ne_historial_pagos", "") or "")
        for h in hist:
            if not old_method or (h.get("method") or "").strip() == old_method:
                h["method"] = new_method
        if hist:
            updates["ve_ne_historial_pagos"] = json.dumps(hist, ensure_ascii=False)
    frappe.db.set_value("Delivery Note", dn_name, updates, update_modified=False)

    if frappe.db.table_exists("Cima Payment Receipt Allocation"):
        parents = frappe.db.sql(
            "SELECT DISTINCT parent FROM `tabCima Payment Receipt Allocation` WHERE delivery_note = %(dn)s",
            {"dn": dn_name},
            as_dict=True,
        ) or []
        from cima_ve.services.reconciliation_service import suggest_destination_bank

        sugg_bank = suggest_destination_bank(new_method)
        for row in parents:
            rec_updates = {"payment_method": new_method}
            if sugg_bank:
                rec_updates["destination_bank"] = sugg_bank
            frappe.db.set_value("Cima Payment Receipt", row["parent"], rec_updates)

    return {"ok": True, "delivery_note": dn_name, "old_method": old_method, "payment_method": new_method}


WARRANTY_ALLOWED_ROLES = [
    "System Manager",
    "Accounts Manager",
    "Sales Manager",
    "Stock Manager",
    "Almacén CIMA",
    "Cima POS Tablet",
]
WARRANTY_WAREHOUSE_NAME = "Garantías / Defectuosos"


def _ensure_warranty_warehouse(company: str) -> str:
    import frappe
    from cima_ve.services.delivery_note_service import is_warranty_warehouse_name

    existing = frappe.get_all(
        "Warehouse",
        filters={"company": company, "is_group": 0, "disabled": 0},
        fields=["name", "warehouse_name"],
        limit_page_length=100,
    ) or []
    for wh in existing:
        if is_warranty_warehouse_name(wh.get("warehouse_name") or wh.get("name")):
            return wh["name"]

    parent_groups = frappe.get_all(
        "Warehouse",
        filters={"company": company, "is_group": 1},
        pluck="name",
        order_by="lft asc",
        limit_page_length=5,
    ) or []
    parent_wh = parent_groups[0] if parent_groups else None

    wh_doc = frappe.get_doc(
        {
            "doctype": "Warehouse",
            "warehouse_name": WARRANTY_WAREHOUSE_NAME,
            "company": company,
            "parent_warehouse": parent_wh,
            "is_group": 0,
        }
    )
    wh_doc.flags.ignore_permissions = True
    wh_doc.insert(ignore_permissions=True)
    return wh_doc.name


@whitelist()
def register_warranty_exchange(
    delivery_note: str,
    item_code: str,
    qty: float | str = 1,
    reason: str = "",
    replacement_item_code: str = "",
) -> dict:
    """Registra un cambio por garantía sobre una Nota de Entrega sin alterar pagos, facturas ni comisiones:
    - Mismo modelo (1 a 1): Material Transfer de Almacén Principal -> Garantías / Defectuosos
      (descuenta 1 unidad buena entregada al cliente e ingresa 1 unidad dañada al almacén de garantías).
    - Otro modelo: Material Issue del reemplazo desde Almacén Principal + Material Receipt del dañado en Garantías / Defectuosos.
    """
    import frappe
    from frappe.utils import today
    from cima_ve.services.delivery_note_service import (
        build_warranty_receipt_html,
        validate_warranty_exchange_input,
    )

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión para registrar garantías.", frappe.PermissionError)
    frappe.only_for(WARRANTY_ALLOWED_ROLES)

    dn_name = (delivery_note or "").strip()
    if not dn_name or not frappe.db.exists("Delivery Note", dn_name):
        frappe.throw("No existe la Nota de Entrega indicada.")
    dn = frappe.get_doc("Delivery Note", dn_name)
    if dn.docstatus != 1 or (getattr(dn, "ve_ne_estado", "") or "") == "Cancelada":
        frappe.throw("Solo se pueden registrar garantías sobre Notas de Entrega activas (no canceladas).")

    dn_items = [
        {
            "item_code": getattr(row, "item_code", ""),
            "item_name": getattr(row, "item_name", ""),
            "qty": float(getattr(row, "qty", 0) or 0),
            "warehouse": getattr(row, "warehouse", ""),
            "incoming_rate": float(getattr(row, "incoming_rate", 0) or 0),
        }
        for row in (getattr(dn, "items", None) or [])
    ]
    try:
        plan = validate_warranty_exchange_input(
            dn_items,
            item_code=item_code,
            qty=qty,
            replacement_item_code=replacement_item_code,
            reason=reason,
        )
    except ValueError as exc:
        frappe.throw(str(exc))

    company = dn.company
    source_wh = (plan["source_warehouse"] or getattr(dn, "set_warehouse", "") or "").strip()
    if not source_wh:
        whs = frappe.get_all("Warehouse", filters={"company": company, "is_group": 0, "disabled": 0}, pluck="name", limit_page_length=1)
        source_wh = whs[0] if whs else ""
    if not source_wh:
        frappe.throw("No se pudo determinar el almacén principal para entregar el reemplazo.")

    repl_code = plan["replacement_item_code"]
    if not plan["is_same_model"] and not frappe.db.exists("Item", repl_code):
        frappe.throw(f"No existe el producto de reemplazo '{repl_code}'.")
    repl_name = (
        plan["item_name"]
        if plan["is_same_model"]
        else (frappe.db.get_value("Item", repl_code, "item_name") or repl_code)
    )

    avail_qty = float(
        frappe.db.get_value("Bin", {"item_code": repl_code, "warehouse": source_wh}, "actual_qty") or 0.0
    )
    if avail_qty + 1e-6 < plan["qty"]:
        frappe.throw(
            f"Stock insuficiente en {source_wh} para entregar el reemplazo '{repl_name}': "
            f"disponible {avail_qty:g}, requerido {plan['qty']:g}."
        )

    is_admin_or_sysmgr = current_user == "Administrator" or "System Manager" in (frappe.get_roles(current_user) or [])
    if not is_admin_or_sysmgr:
        frappe.set_user("Administrator")

    stock_entries: list[str] = []
    try:
        warranty_wh = _ensure_warranty_warehouse(company)
        remark_base = (
            f"Cambio por garantía — Cliente: {dn.customer_name or dn.customer} — "
            f"Nota: {dn.name} — Falla: {plan['reason']} (por {current_user})"
        )

        if plan["is_same_model"]:
            ste = frappe.get_doc(
                {
                    "doctype": "Stock Entry",
                    "stock_entry_type": "Material Transfer",
                    "purpose": "Material Transfer",
                    "company": company,
                    "posting_date": today(),
                    "remarks": remark_base,
                    "items": [
                        {
                            "item_code": plan["item_code"],
                            "qty": plan["qty"],
                            "s_warehouse": source_wh,
                            "t_warehouse": warranty_wh,
                        }
                    ],
                }
            )
            ste.flags.ignore_permissions = True
            ste.insert(ignore_permissions=True)
            ste.submit()
            stock_entries.append(ste.name)
        else:
            # 1) Deliver replacement from main warehouse
            ste_out = frappe.get_doc(
                {
                    "doctype": "Stock Entry",
                    "stock_entry_type": "Material Issue",
                    "purpose": "Material Issue",
                    "company": company,
                    "posting_date": today(),
                    "remarks": f"{remark_base} [Salida reemplazo: {repl_code}]",
                    "items": [
                        {
                            "item_code": repl_code,
                            "qty": plan["qty"],
                            "s_warehouse": source_wh,
                        }
                    ],
                }
            )
            ste_out.flags.ignore_permissions = True
            ste_out.insert(ignore_permissions=True)
            ste_out.submit()
            stock_entries.append(ste_out.name)

            # 2) Receive defective unit into warranty warehouse
            val_rate = plan["incoming_rate"] or float(
                frappe.db.get_value("Bin", {"item_code": plan["item_code"], "warehouse": source_wh}, "valuation_rate")
                or frappe.db.get_value("Item", plan["item_code"], "valuation_rate")
                or 0.0
            )
            in_item: dict = {
                "item_code": plan["item_code"],
                "qty": plan["qty"],
                "t_warehouse": warranty_wh,
            }
            if val_rate > 0:
                in_item["basic_rate"] = val_rate
            else:
                in_item["allow_zero_valuation_rate"] = 1

            ste_in = frappe.get_doc(
                {
                    "doctype": "Stock Entry",
                    "stock_entry_type": "Material Receipt",
                    "purpose": "Material Receipt",
                    "company": company,
                    "posting_date": today(),
                    "remarks": f"{remark_base} [Ingreso defectuoso: {plan['item_code']}]",
                    "items": [in_item],
                }
            )
            ste_in.flags.ignore_permissions = True
            ste_in.insert(ignore_permissions=True)
            ste_in.submit()
            stock_entries.append(ste_in.name)

        dn.flags.ignore_permissions = True
        dn.add_comment(
            "Comment",
            f"🔁 Cambio por Garantía registrado por {current_user} el {today()}: "
            f"Devuelto {plan['qty']:g}x {plan['item_name']} ({plan['item_code']}) -> {warranty_wh} | "
            f"Entregado {plan['qty']:g}x {repl_name} ({repl_code}) desde {source_wh} | "
            f"Falla: {plan['reason']} | Mov. Stock: {', '.join(stock_entries)}",
        )
    finally:
        if not is_admin_or_sysmgr:
            frappe.set_user(current_user)

    processed_name = frappe.utils.get_fullname(current_user) or current_user
    receipt_html = build_warranty_receipt_html(
        delivery_note=dn.name,
        customer_name=dn.customer_name or dn.customer,
        exchange_date=str(today()),
        processed_by=processed_name,
        returned_item_code=plan["item_code"],
        returned_item_name=plan["item_name"],
        replacement_item_code=repl_code,
        replacement_item_name=repl_name,
        qty=plan["qty"],
        reason=plan["reason"],
        source_warehouse=source_wh,
        warranty_warehouse=warranty_wh,
        stock_entries=stock_entries,
        is_same_model=plan["is_same_model"],
    )

    return {
        "ok": True,
        "delivery_note": dn.name,
        "is_same_model": plan["is_same_model"],
        "source_warehouse": source_wh,
        "warranty_warehouse": warranty_wh,
        "stock_entries": stock_entries,
        "html": receipt_html,
    }


@whitelist()
def calculate_seller_commissions(
    status: str = "",
    from_date: str = "",
    to_date: str = "",
    seller: str = "",
    search: str = "",
    persist_missing: int | bool = 1,
) -> dict:
    """Calcula (y opcionalmente guarda en Notas de Entrega históricas) el resumen de comisiones por vendedor."""
    import frappe

    frappe.only_for("System Manager")

    data = get_delivery_notes(
        status=status,
        from_date=from_date,
        to_date=to_date,
        seller=seller,
        search=search,
    )
    notes = data.get("notes") or []
    should_persist = bool(int(persist_missing)) if isinstance(persist_missing, (int, str)) else bool(persist_missing)
    persisted_count = 0

    if should_persist:
        dn_meta = frappe.get_meta("Delivery Note")
        can_write = all(
            dn_meta.has_field(f)
            for f in (
                "ve_ne_comision_opcion",
                "ve_ne_comision_pct",
                "ve_ne_costo_total",
                "ve_ne_margen_ganancia",
                "ve_ne_comision_monto",
            )
        )
        if can_write:
            for n in notes:
                if n.get("_commission_computed_fallback") and n.get("ve_ne_estado") != "Cancelada":
                    frappe.db.set_value(
                        "Delivery Note",
                        n["name"],
                        {
                            "ve_ne_comision_opcion": n.get("commission_option") or "",
                            "ve_ne_comision_pct": float(n.get("commission_pct") or 0.0),
                            "ve_ne_costo_total": float(n.get("cost_total") or 0.0),
                            "ve_ne_margen_ganancia": float(n.get("margin_amount") or 0.0),
                            "ve_ne_comision_monto": float(n.get("commission_amount") or 0.0),
                        },
                        update_modified=False,
                    )
                    persisted_count += 1
            if persisted_count:
                frappe.db.commit()

    by_seller = data.get("commission_by_seller") or []
    summary = data.get("summary") or {}
    return {
        "ok": True,
        "persisted_count": persisted_count,
        "notes_count": len([n for n in notes if n.get("ve_ne_estado") != "Cancelada"]),
        "total_sales": round(sum(b["sales_total"] for b in by_seller), 2),
        "total_cost": round(sum(b["cost_total"] for b in by_seller), 2),
        "total_margin": round(sum(b["margin_total"] for b in by_seller), 2),
        "total_commission": round(sum(b["commission_total"] for b in by_seller), 2),
        "paid_commission": round(sum(b["paid_commission"] for b in by_seller), 2),
        "pending_commission": round(sum(b["pending_commission"] for b in by_seller), 2),
        "by_seller": by_seller,
        "summary": summary,
    }


@whitelist()
def cancel_delivery_note(delivery_note: str, reason: str = "") -> dict:
    """Cancela una Nota de Entrega pendiente, devolviendo el inventario automáticamente y registrando fecha/usuario."""
    import frappe
    from frappe.utils import now_datetime

    frappe.only_for("System Manager")

    dn = frappe.get_doc("Delivery Note", delivery_note)
    if dn.docstatus == 2 or getattr(dn, "ve_ne_estado", "") == "Cancelada":
        frappe.throw("Esta Nota de Entrega ya está cancelada.")
    if dn.docstatus != 1:
        frappe.throw("Solo se pueden cancelar Notas de Entrega confirmadas.")
    if (
        getattr(dn, "ve_ne_estado", "") in ("Pagada", "Pago Parcial")
        or getattr(dn, "ve_ne_factura", "")
        or float(getattr(dn, "ve_ne_monto_pagado", 0) or 0) > 0
    ):
        frappe.throw("Esta Nota de Entrega ya tiene pagos registrados o factura asociada.")

    resolved_at = str(now_datetime())
    resolved_by = frappe.session.user
    clean_reason = (reason or "").strip() or "Cancelada desde Notas de Entrega"

    dn.flags.ignore_permissions = True
    dn.cancel()
    cancelled_parts_se = _cancel_linked_service_parts_stock_entry(dn)
    dn.db_set("ve_ne_estado", "Cancelada")
    dn.db_set("ve_ne_fecha_resolucion", resolved_at)
    dn.db_set("ve_ne_usuario_resolucion", resolved_by)
    dn.db_set("ve_ne_motivo_cancelacion", clean_reason)
    parts_txt = f" Salida de repuestos {cancelled_parts_se} cancelada y devuelta a inventario." if cancelled_parts_se else ""
    dn.add_comment("Comment", f"Nota de Entrega CANCELADA por {resolved_by} el {resolved_at}. Motivo: {clean_reason}. Inventario restaurado.{parts_txt}")

    return {
        "ok": True,
        "delivery_note": dn.name,
        "ve_ne_estado": "Cancelada",
        "cancelled_parts_stock_entry": cancelled_parts_se,
        "fecha_resolucion": resolved_at,
        "usuario_resolucion": resolved_by,
    }


def _cancel_linked_payment_receipts(
    delivery_note: str,
    cancelled_payment_entries: list[str] | None = None,
    reason: str = "",
) -> list[str]:
    """Anula (o ajusta si era multi-nota) los Cima Payment Receipt activos vinculados a una Nota/Pago revertido
    para evitar registros fantasma en Conciliación Bancaria."""
    import frappe

    db = getattr(frappe, "db", None)
    if (
        db is None
        or not hasattr(db, "table_exists")
        or not db.table_exists("Cima Payment Receipt")
        or not db.table_exists("Cima Payment Receipt Allocation")
    ):
        return []

    pe_set = {str(p or "").strip() for p in (cancelled_payment_entries or []) if str(p or "").strip()}
    params: dict = {"dn": delivery_note}
    where_parts = ["a.delivery_note = %(dn)s"]
    if pe_set:
        where_parts.append("a.payment_entry IN %(pes)s")
        params["pes"] = tuple(sorted(pe_set))

    parent_rows = frappe.db.sql(
        f"""
        SELECT DISTINCT a.parent
        FROM `tabCima Payment Receipt Allocation` a
        INNER JOIN `tabCima Payment Receipt` p ON p.name = a.parent
        WHERE p.status = 'Activo' AND ({' OR '.join(where_parts)})
        """,
        params,
        as_dict=True,
    ) or []

    affected: list[str] = []
    note_msg = (reason or f"Anulado automáticamente al revertir/deshacer pago de {delivery_note}").strip()
    for pr in parent_rows:
        rec_name = pr.get("parent")
        if not rec_name:
            continue
        rec = frappe.get_doc("Cima Payment Receipt", rec_name)
        if (rec.status or "") != "Activo":
            continue
        remaining_allocs = [
            a for a in (rec.allocations or [])
            if str(a.delivery_note or "").strip() != delivery_note
            and (not pe_set or str(a.payment_entry or "").strip() not in pe_set)
        ]
        prev_notes = (rec.reconcile_notes or "").strip()
        merged_notes = f"{prev_notes} | {note_msg}" if prev_notes else note_msg
        if not remaining_allocs:
            frappe.db.set_value(
                "Cima Payment Receipt",
                rec.name,
                {"status": "Anulado", "reconcile_notes": merged_notes[:500]},
            )
            affected.append(rec.name)
        else:
            # Recibo multi-nota: conservar solo las notas no revertidas y recalcular monto USD
            new_usd = round(sum(float(a.allocated_amount_usd or 0.0) for a in remaining_allocs), 2)
            new_summary = ", ".join(str(a.delivery_note or "").strip() for a in remaining_allocs if a.delivery_note)
            rec.allocations = remaining_allocs
            rec.amount_usd = new_usd
            if (rec.currency_original or "").upper() == "USD":
                rec.amount_original = new_usd
            elif float(rec.exchange_rate or 0.0) > 0:
                rec.amount_original = round(new_usd * float(rec.exchange_rate), 2)
            rec.delivery_notes_summary = new_summary
            rec.reconcile_notes = merged_notes[:500]
            if new_usd <= 0.009:
                rec.status = "Anulado"
            rec.flags.ignore_permissions = True
            rec.save(ignore_permissions=True)
            affected.append(rec.name)
    return affected


@whitelist()
def revert_delivery_note(delivery_note: str, reason: str = "") -> dict:
    """Revierte una Nota de Entrega (pendiente, pago parcial o pagada), cancelando pagos/factura y devolviendo inventario."""
    import frappe
    from frappe.utils import now_datetime
    from cima_ve.services.delivery_note_service import parse_payment_history

    frappe.only_for("System Manager")

    dn = frappe.get_doc("Delivery Note", delivery_note)
    if dn.docstatus == 2 or getattr(dn, "ve_ne_estado", "") == "Cancelada":
        frappe.throw("Esta Nota de Entrega ya está cancelada.")
    if dn.docstatus != 1:
        frappe.throw("Solo se pueden revertir Notas de Entrega confirmadas.")

    resolved_at = str(now_datetime())
    resolved_by = frappe.session.user
    clean_reason = (reason or "").strip() or "Revertida desde Notas de Entrega"

    reverted_payment_entries: list[str] = []
    reverted_invoice = ""
    si_name = (getattr(dn, "ve_ne_factura", "") or "").strip()
    si = None
    pe_names: list[str] = []

    if si_name:
        si = frappe.get_doc("Sales Invoice", si_name)
        fiscal_ctrl = (getattr(si, "ve_numero_control", "") or "").strip()
        if fiscal_ctrl:
            frappe.throw(
                f"La factura {si.name} tiene número de control fiscal ({fiscal_ctrl}). Emite una Nota de Crédito en lugar de revertir."
            )

        linked_pes = frappe.get_all(
            "Payment Entry Reference",
            filters={
                "reference_doctype": "Sales Invoice",
                "reference_name": si.name,
            },
            pluck="parent",
            limit_page_length=0,
        )
        pe_names.extend([p for p in (linked_pes or []) if p])

    hist_raw = getattr(dn, "ve_ne_historial_pagos", "") if dn.meta.has_field("ve_ne_historial_pagos") else ""
    for entry in parse_payment_history(hist_raw):
        pe_id = (entry.get("payment_entry") or "").strip()
        if pe_id:
            pe_names.append(pe_id)

    seen_pes: set[str] = set()
    for pe_name in pe_names:
        if pe_name in seen_pes:
            continue
        seen_pes.add(pe_name)
        pe = frappe.get_doc("Payment Entry", pe_name)
        if pe.docstatus == 1:
            pe.flags.ignore_permissions = True
            pe.cancel()
            reverted_payment_entries.append(pe.name)

    if si_name:
        # Recargar la factura tras cancelar los Payment Entries para evitar TimestampMismatchError
        si = frappe.get_doc("Sales Invoice", si_name)
    if si and si.docstatus == 1:
        si.flags.ignore_permissions = True
        si.cancel()
        reverted_invoice = si.name

    dn = frappe.get_doc("Delivery Note", delivery_note)
    dn.flags.ignore_permissions = True
    dn.cancel()
    cancelled_parts_se = _cancel_linked_service_parts_stock_entry(dn)
    cancelled_receipts = _cancel_linked_payment_receipts(
        dn.name,
        reverted_payment_entries,
        reason=f"Anulado al revertir nota {dn.name}: {clean_reason}",
    )
    dn.db_set("ve_ne_estado", "Cancelada")
    dn.db_set("ve_ne_fecha_resolucion", resolved_at)
    dn.db_set("ve_ne_usuario_resolucion", resolved_by)
    dn.db_set("ve_ne_motivo_cancelacion", clean_reason)
    if dn.meta.has_field("ve_ne_monto_pagado"):
        dn.db_set("ve_ne_monto_pagado", 0.0)
    if dn.meta.has_field("ve_ne_saldo_pendiente"):
        dn.db_set("ve_ne_saldo_pendiente", 0.0)
    if dn.meta.has_field("ve_ne_monto_pagado_bs"):
        dn.db_set("ve_ne_monto_pagado_bs", 0.0)

    extra_parts = []
    if reverted_invoice:
        extra_parts.append(f"Factura revertida: {reverted_invoice}")
    if reverted_payment_entries:
        extra_parts.append(f"Pagos revertidos: {', '.join(reverted_payment_entries)}")
    if cancelled_parts_se:
        extra_parts.append(f"Salida de repuestos cancelada: {cancelled_parts_se}")
    if cancelled_receipts:
        extra_parts.append(f"Ingresos conciliación anulados: {', '.join(cancelled_receipts)}")
    extra_txt = f" ({'; '.join(extra_parts)})" if extra_parts else ""

    dn.add_comment(
        "Comment",
        f"Nota de Entrega REVERTIDA por {resolved_by} el {resolved_at}. Motivo: {clean_reason}. Inventario restaurado.{extra_txt}",
    )

    return {
        "ok": True,
        "delivery_note": dn.name,
        "ve_ne_estado": "Cancelada",
        "reverted_invoice": reverted_invoice,
        "reverted_payment_entries": reverted_payment_entries,
        "cancelled_parts_stock_entry": cancelled_parts_se,
        "fecha_resolucion": resolved_at,
        "usuario_resolucion": resolved_by,
    }


@whitelist()
def undo_delivery_note_payment(delivery_note: str, reason: str = "") -> dict:
    """Anula únicamente el pago y la factura asociada a una Nota de Entrega (solo admin),
    dejando la Nota de Entrega activa en estado Pendiente sin devolver inventario ni borrar productos.
    """
    import frappe
    from frappe.utils import now_datetime
    from cima_ve.services.delivery_note_service import parse_payment_history

    frappe.only_for("System Manager")

    dn = frappe.get_doc("Delivery Note", delivery_note)
    if dn.docstatus != 1 or getattr(dn, "ve_ne_estado", "") == "Cancelada":
        frappe.throw("Solo se puede deshacer el pago de Notas de Entrega activas (no canceladas).")

    has_payment = bool(
        getattr(dn, "ve_ne_estado", "") in ("Pagada", "Pago Parcial")
        or (getattr(dn, "ve_ne_factura", "") or "").strip()
        or float(getattr(dn, "ve_ne_monto_pagado", 0) or 0) > 0
    )
    if not has_payment:
        frappe.throw("Esta Nota de Entrega no tiene pagos registrados para deshacer.")

    resolved_at = str(now_datetime())
    resolved_by = frappe.session.user
    clean_reason = (reason or "").strip() or "Pago deshecho desde Notas de Entrega"

    cancelled_payment_entries: list[str] = []
    cancelled_invoice = ""
    si_name = (getattr(dn, "ve_ne_factura", "") or "").strip()
    si = None
    pe_names: list[str] = []

    if si_name:
        si = frappe.get_doc("Sales Invoice", si_name)
        fiscal_ctrl = (getattr(si, "ve_numero_control", "") or "").strip()
        if fiscal_ctrl:
            frappe.throw(
                f"La factura {si.name} tiene número de control fiscal ({fiscal_ctrl}). Emite una Nota de Crédito en lugar de deshacer el pago."
            )
        linked_pes = frappe.get_all(
            "Payment Entry Reference",
            filters={
                "reference_doctype": "Sales Invoice",
                "reference_name": si.name,
            },
            pluck="parent",
            limit_page_length=0,
        )
        pe_names.extend([p for p in (linked_pes or []) if p])

    hist_raw = getattr(dn, "ve_ne_historial_pagos", "") if dn.meta.has_field("ve_ne_historial_pagos") else ""
    for entry in parse_payment_history(hist_raw):
        pe_id = (entry.get("payment_entry") or "").strip()
        if pe_id:
            pe_names.append(pe_id)

    seen_pes: set[str] = set()
    for pe_name in pe_names:
        if pe_name in seen_pes:
            continue
        seen_pes.add(pe_name)
        pe = frappe.get_doc("Payment Entry", pe_name)
        if pe.docstatus == 1:
            pe.flags.ignore_permissions = True
            pe.cancel()
            cancelled_payment_entries.append(pe.name)

    if si_name:
        si = frappe.get_doc("Sales Invoice", si_name)
    if si and si.docstatus == 1:
        si.flags.ignore_permissions = True
        si.cancel()
        cancelled_invoice = si.name

    cancelled_receipts = _cancel_linked_payment_receipts(
        delivery_note,
        cancelled_payment_entries,
        reason=f"Anulado al deshacer pago de {delivery_note}: {clean_reason}",
    )

    dn = frappe.get_doc("Delivery Note", delivery_note)
    base_total = round(float(getattr(dn, "grand_total", 0) or 0.0), 2)
    dn.db_set("ve_ne_estado", "Pendiente")
    dn.db_set("ve_ne_fecha_resolucion", None)
    dn.db_set("ve_ne_usuario_resolucion", "")
    dn.db_set("ve_ne_metodo_pago", "")
    dn.db_set("ve_ne_aplica_iva", 0)
    dn.db_set("ve_ne_aplica_igtf", 0)
    dn.db_set("ve_ne_factura", "")
    if dn.meta.has_field("ve_ne_monto_total"):
        dn.db_set("ve_ne_monto_total", base_total)
    if dn.meta.has_field("ve_ne_monto_pagado"):
        dn.db_set("ve_ne_monto_pagado", 0.0)
    if dn.meta.has_field("ve_ne_saldo_pendiente"):
        dn.db_set("ve_ne_saldo_pendiente", base_total)
    if dn.meta.has_field("ve_ne_monto_pagado_bs"):
        dn.db_set("ve_ne_monto_pagado_bs", 0.0)
    if dn.meta.has_field("ve_ne_historial_pagos"):
        dn.db_set("ve_ne_historial_pagos", "")
    if dn.meta.has_field("ve_ne_comprobante_url"):
        dn.db_set("ve_ne_comprobante_url", "")

    extra_parts = []
    if cancelled_invoice:
        extra_parts.append(f"Factura anulada: {cancelled_invoice}")
    if cancelled_payment_entries:
        extra_parts.append(f"Pagos anulados: {', '.join(cancelled_payment_entries)}")
    if cancelled_receipts:
        extra_parts.append(f"Ingresos conciliación anulados: {', '.join(cancelled_receipts)}")
    extra_txt = f" ({'; '.join(extra_parts)})" if extra_parts else ""
    dn.flags.ignore_permissions = True
    dn.add_comment(
        "Comment",
        f"Pago DESHECHO por {resolved_by} el {resolved_at}. Motivo: {clean_reason}. Nota conservada en Pendiente sin tocar inventario.{extra_txt}",
    )

    return {
        "ok": True,
        "delivery_note": dn.name,
        "ve_ne_estado": "Pendiente",
        "cancelled_invoice": cancelled_invoice,
        "cancelled_payment_entries": cancelled_payment_entries,
        "remaining_amount": base_total,
    }


@whitelist()
def purge_cancelled_delivery_notes(include_orphan_sales_docs: bool = False) -> dict:
    """Elimina permanentemente Notas de Entrega ya canceladas (docstatus=2) y sus facturas/pagos cancelados vinculados."""
    import frappe
    from cima_ve.services.delivery_note_service import parse_payment_history

    frappe.only_for("System Manager")

    cancelled_dns = frappe.get_all(
        "Delivery Note",
        filters={"docstatus": 2},
        fields=["name", "ve_ne_factura", "ve_ne_historial_pagos"],
        limit_page_length=500,
    )

    deleted_pes: list[str] = []
    deleted_invoices: list[str] = []
    deleted_orders: list[str] = []
    deleted_dns: list[str] = []
    errors: list[dict] = []

    seen_pes: set[str] = set()
    seen_invoices: set[str] = set()
    seen_orders: set[str] = set()

    for row in cancelled_dns or []:
        hist_raw = row.get("ve_ne_historial_pagos") or ""
        for entry in parse_payment_history(hist_raw):
            pe_name = (entry.get("payment_entry") or "").strip()
            if pe_name and pe_name not in seen_pes:
                seen_pes.add(pe_name)
                try:
                    pe = frappe.get_doc("Payment Entry", pe_name)
                    if pe.docstatus == 2:
                        frappe.delete_doc("Payment Entry", pe_name, force=True, ignore_permissions=True)
                        deleted_pes.append(pe_name)
                except Exception as exc:
                    errors.append({"doctype": "Payment Entry", "name": pe_name, "error": str(exc)})

        si_name = (row.get("ve_ne_factura") or "").strip()
        if si_name and si_name not in seen_invoices:
            seen_invoices.add(si_name)
            try:
                si = frappe.get_doc("Sales Invoice", si_name)
                if si.docstatus == 2:
                    frappe.delete_doc("Sales Invoice", si_name, force=True, ignore_permissions=True)
                    deleted_invoices.append(si_name)
            except Exception as exc:
                errors.append({"doctype": "Sales Invoice", "name": si_name, "error": str(exc)})

    for row in cancelled_dns or []:
        dn_name = row["name"]
        try:
            frappe.delete_doc("Delivery Note", dn_name, force=True, ignore_permissions=True)
            deleted_dns.append(dn_name)
        except Exception as exc:
            errors.append({"doctype": "Delivery Note", "name": dn_name, "error": str(exc)})

    if include_orphan_sales_docs and str(include_orphan_sales_docs).lower() not in {"0", "false", "no"}:
        for dt, seen, bucket in [
            ("Payment Entry", seen_pes, deleted_pes),
            ("Sales Invoice", seen_invoices, deleted_invoices),
            ("Sales Order", seen_orders, deleted_orders),
        ]:
            cancelled_rows = frappe.get_all(
                dt,
                filters={"docstatus": 2},
                pluck="name",
                limit_page_length=500,
            )
            for doc_name in cancelled_rows or []:
                if doc_name in seen:
                    continue
                seen.add(doc_name)
                try:
                    frappe.delete_doc(dt, doc_name, force=True, ignore_permissions=True)
                    bucket.append(doc_name)
                except Exception as exc:
                    errors.append({"doctype": dt, "name": doc_name, "error": str(exc)})

    return {
        "ok": len(errors) == 0,
        "deleted_delivery_notes": deleted_dns,
        "deleted_invoices": deleted_invoices,
        "deleted_sales_orders": deleted_orders,
        "deleted_payment_entries": deleted_pes,
        "errors": errors,
    }


def _can_user_settle_delivery_note(dn, user: str) -> bool:
    """Admins y la tablet de caja (Cima POS Tablet) pueden cobrar cualquier Nota de Entrega; vendedores solo las suyas."""
    import frappe

    clean_user = (user or "").strip()
    if not clean_user or clean_user == "Guest":
        return False
    roles = set(frappe.get_roles(clean_user) or [])
    if clean_user == "Administrator" or "System Manager" in roles or "Cima POS Tablet" in roles:
        return True
    seller_user = (getattr(dn, "ve_vendedor_usuario", None) or "").strip() or (getattr(dn, "owner", None) or "").strip()
    return bool(seller_user and seller_user.lower() == clean_user.lower())


@whitelist()
def upload_delivery_note_payment_proof(delivery_note: str, file_name: str, file_data_base64: str) -> dict:
    """Sube una captura o comprobante de pago para una Nota de Entrega propia (o cualquiera si es admin)."""
    import base64
    import os
    import frappe

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión para subir comprobantes.", frappe.PermissionError)

    dn = frappe.get_doc("Delivery Note", delivery_note)
    if not _can_user_settle_delivery_note(dn, current_user):
        frappe.throw("Solo puedes subir comprobantes para tus propias Notas de Entrega.", frappe.PermissionError)

    clean_name = os.path.basename((file_name or "comprobante.png").strip()) or "comprobante.png"
    ext = os.path.splitext(clean_name)[1].lower()
    if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf"}:
        frappe.throw("Formato no soportado. Sube una imagen (PNG, JPG, WEBP) o PDF.")

    raw_b64 = (file_data_base64 or "").strip()
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    if not raw_b64:
        frappe.throw("El archivo está vacío.")

    try:
        content = base64.b64decode(raw_b64)
    except Exception:
        frappe.throw("No se pudo decodificar el archivo adjunto.")

    if len(content) > 5 * 1024 * 1024:
        frappe.throw("El comprobante supera el tamaño máximo permitido de 5 MB.")

    is_admin_or_sysmgr = current_user == "Administrator" or "System Manager" in frappe.get_roles(current_user)
    if not is_admin_or_sysmgr:
        frappe.set_user("Administrator")
    try:
        file_doc = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": clean_name,
                "attached_to_doctype": "Delivery Note",
                "attached_to_name": dn.name,
                "is_private": 1,
                "content": content,
            }
        )
        file_doc.flags.ignore_permissions = True
        file_doc.insert(ignore_permissions=True)
        dn_meta = getattr(dn, "meta", None)
        if dn_meta and dn_meta.has_field("ve_ne_comprobante_url"):
            frappe.db.set_value("Delivery Note", dn.name, "ve_ne_comprobante_url", file_doc.file_url)
    finally:
        if not is_admin_or_sysmgr:
            frappe.set_user(current_user)

    return {
        "file_id": file_doc.name,
        "file_url": file_doc.file_url,
        "file_name": file_doc.file_name,
    }


@whitelist()
def attach_payment_proof_to_delivery_notes(
    delivery_notes: str | list[str],
    file_name: str,
    file_data_base64: str,
    reference: str = "",
    notify_whatsapp: int | bool = 1,
    destination_bank: str = "",
    sender_bank: str = "",
    receipt_date: str = "",
    amount_original: float | str | None = None,
    currency_original: str = "",
    ai_extracted: int | bool = 0,
    seller_verified: int | bool = 0,
) -> dict:
    """Adjunta un comprobante/capture único a una o varias Notas de Entrega ya pagadas o con pago parcial,
    sin revertir facturas ni alterar el inventario.
    """
    import base64
    import os
    import frappe
    from frappe.utils import now_datetime
    from cima_ve.services.delivery_note_service import parse_payment_history

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión para adjuntar comprobantes.", frappe.PermissionError)

    raw_list = json.loads(delivery_notes) if isinstance(delivery_notes, str) else delivery_notes
    if not isinstance(raw_list, list):
        frappe.throw("Debes seleccionar al menos una Nota de Entrega.")
    clean_names: list[str] = []
    seen: set[str] = set()
    for item in raw_list:
        name = str(item or "").strip()
        if name and name not in seen:
            seen.add(name)
            clean_names.append(name)
    if not clean_names:
        frappe.throw("Debes seleccionar al menos una Nota de Entrega.")

    docs = []
    for name in clean_names:
        dn = frappe.get_doc("Delivery Note", name)
        if not _can_user_settle_delivery_note(dn, current_user):
            frappe.throw(
                f"No tienes permiso para adjuntar comprobantes a la Nota de Entrega {dn.name}.",
                frappe.PermissionError,
            )
        if dn.docstatus != 1 or getattr(dn, "ve_ne_estado", "") not in ("Pagada", "Pago Parcial"):
            frappe.throw(
                f"La Nota de Entrega {dn.name} debe estar en estado Pagada o Pago Parcial para adjuntar un comprobante."
            )
        docs.append(dn)

    clean_name = os.path.basename((file_name or "comprobante.png").strip()) or "comprobante.png"
    ext = os.path.splitext(clean_name)[1].lower()
    if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf"}:
        frappe.throw("Formato no soportado. Sube una imagen (PNG, JPG, WEBP) o PDF.")

    raw_b64 = (file_data_base64 or "").strip()
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    if not raw_b64:
        frappe.throw("El archivo está vacío.")

    try:
        content = base64.b64decode(raw_b64)
    except Exception:
        frappe.throw("No se pudo decodificar el archivo adjunto.")

    if len(content) > 5 * 1024 * 1024:
        frappe.throw("El comprobante supera el tamaño máximo permitido de 5 MB.")

    clean_ref = (reference or "").strip()
    attached_at = str(now_datetime())
    is_admin_or_sysmgr = current_user == "Administrator" or "System Manager" in (frappe.get_roles(current_user) or [])

    if not is_admin_or_sysmgr:
        frappe.set_user("Administrator")
    try:
        file_doc = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": clean_name,
                "attached_to_doctype": "Delivery Note",
                "attached_to_name": docs[0].name,
                "is_private": 1,
                "content": content,
            }
        )
        file_doc.flags.ignore_permissions = True
        file_doc.insert(ignore_permissions=True)
        file_url = file_doc.file_url

        allocations = []
        results = []
        total_paid_usd = 0.0
        total_pending_after = 0.0
        last_method = ""

        for dn in docs:
            dn_meta = getattr(dn, "meta", None)
            if dn_meta and dn_meta.has_field("ve_ne_comprobante_url"):
                frappe.db.set_value("Delivery Note", dn.name, "ve_ne_comprobante_url", file_url)
            if clean_ref and dn_meta and dn_meta.has_field("ve_ne_referencia_pago"):
                frappe.db.set_value("Delivery Note", dn.name, "ve_ne_referencia_pago", clean_ref)
            if dn_meta and dn_meta.has_field("ve_ne_historial_pagos"):
                hist = parse_payment_history(getattr(dn, "ve_ne_historial_pagos", "") or "")
                if hist:
                    updated_missing = False
                    for entry in hist:
                        if not (entry.get("screenshot_url") or "").strip():
                            entry["screenshot_url"] = file_url
                            if clean_ref and not (entry.get("reference") or "").strip():
                                entry["reference"] = clean_ref
                            updated_missing = True
                    if not updated_missing:
                        hist[-1]["screenshot_url"] = file_url
                        if clean_ref:
                            hist[-1]["reference"] = clean_ref
                    frappe.db.set_value(
                        "Delivery Note",
                        dn.name,
                        "ve_ne_historial_pagos",
                        json.dumps(hist, ensure_ascii=False),
                    )
            dn.flags.ignore_permissions = True
            dn.add_comment(
                "Comment",
                f"Comprobante de pago adjuntado por {current_user} el {attached_at}: {file_url}"
                + (f" | Ref: {clean_ref}" if clean_ref else ""),
            )
            paid_amt = float(getattr(dn, "ve_ne_monto_pagado", 0) or getattr(dn, "grand_total", 0) or 0.0)
            rem_amt = float(getattr(dn, "ve_ne_saldo_pendiente", 0) or 0.0)
            total_paid_usd += paid_amt
            total_pending_after += rem_amt
            if not last_method:
                last_method = (getattr(dn, "ve_ne_metodo_pago", "") or "").strip()
            allocations.append(
                {
                    "delivery_note": dn.name,
                    "allocated_amount": round(paid_amt, 2),
                    "new_estado": getattr(dn, "ve_ne_estado", "") or "Pagada",
                }
            )
            results.append(
                {
                    "delivery_note": dn.name,
                    "ve_ne_estado": getattr(dn, "ve_ne_estado", "") or "Pagada",
                    "paid_now_bs": float(getattr(dn, "ve_ne_monto_pagado_bs", 0) or 0.0),
                }
            )
    finally:
        if not is_admin_or_sysmgr:
            frappe.set_user(current_user)

    should_notify = (
        bool(int(notify_whatsapp))
        if isinstance(notify_whatsapp, (int, str)) and str(notify_whatsapp).strip() != ""
        else bool(notify_whatsapp)
    )
    whatsapp_notif = {"whatsapp_sent": False, "chat_id": DEFAULT_WHATSAPP_PAYMENTS_CHAT_ID}
    if should_notify and docs:
        try:
            first_dn = docs[0]
            whatsapp_notif = send_client_payment_whatsapp_notification(
                customer=getattr(first_dn, "customer", "") or "",
                customer_name=getattr(first_dn, "customer_name", None) or getattr(first_dn, "customer", "") or "",
                payment_amount=round(total_paid_usd, 2),
                payment_method=last_method or "Comprobante adjunto",
                reference=clean_ref,
                registered_by=current_user,
                allocations=allocations,
                results=results,
                total_pending_after=round(total_pending_after, 2),
                screenshot_url=file_url,
            )
        except Exception:
            frappe.log_error(frappe.get_traceback(), "Cima VE Attach Proof WhatsApp Error")

    payment_receipt_name = ""
    if docs:
        try:
            from cima_ve.api.reconciliation import create_payment_receipt_record

            first_dn = docs[0]
            fx = _get_exchange_rate_snapshot()
            bs_rate = float(fx.get("adjusted_rate") or fx.get("bcv_rate") or 0.0)
            parsed_orig = float(amount_original) if amount_original not in (None, "") else None
            payment_receipt_name = create_payment_receipt_record(
                customer=getattr(first_dn, "customer", "") or "",
                customer_name=getattr(first_dn, "customer_name", None) or getattr(first_dn, "customer", "") or "",
                seller_user=(getattr(first_dn, "ve_vendedor_usuario", None) or getattr(first_dn, "owner", "") or "").strip(),
                seller_name=(getattr(first_dn, "ve_vendedor_nombre", None) or getattr(first_dn, "ve_vendedor_usuario", "") or "").strip(),
                payment_method=last_method or "Comprobante adjunto",
                destination_bank=destination_bank or (getattr(first_dn, "ve_ne_banco_pago", "") or ""),
                sender_bank=sender_bank,
                reference=clean_ref,
                receipt_date=receipt_date,
                amount_usd=round(total_paid_usd, 2),
                amount_original=parsed_orig,
                currency_original=currency_original,
                exchange_rate=bs_rate,
                screenshot_url=file_url,
                allocations=allocations,
                results=results,
                registered_by=current_user,
                ai_extracted=bool(int(ai_extracted)) if isinstance(ai_extracted, (int, str)) and str(ai_extracted).strip() != "" else bool(ai_extracted),
                seller_verified=bool(int(seller_verified)) if isinstance(seller_verified, (int, str)) and str(seller_verified).strip() != "" else bool(seller_verified),
            )
            if destination_bank:
                for dn in docs:
                    if getattr(dn, "meta", None) and dn.meta.has_field("ve_ne_banco_pago"):
                        frappe.db.set_value("Delivery Note", dn.name, "ve_ne_banco_pago", destination_bank.strip())
        except Exception:
            if hasattr(frappe, "log_error") and hasattr(frappe, "get_traceback"):
                frappe.log_error(frappe.get_traceback(), "Cima VE Attach Proof Receipt Record Error")

    return {
        "ok": True,
        "file_id": file_doc.name,
        "file_url": file_url,
        "file_name": file_doc.file_name,
        "delivery_notes": [d.name for d in docs],
        "payment_receipt": payment_receipt_name,
        "whatsapp_notification": whatsapp_notif,
    }


@whitelist()
def mark_delivery_note_paid(
    delivery_note: str,
    payment_method: str,
    apply_iva: int | bool = 0,
    apply_igtf: int | bool = 0,
    reference: str = "",
    paid_amount: float | str | None = None,
    screenshot_url: str = "",
) -> dict:
    """Bloqueado: los pagos ahora se registran directamente por cliente (FIFO sobre las notas más antiguas)."""
    import frappe

    frappe.throw(
        "El pago individual por Nota de Entrega está deshabilitado. "
        "Registra el pago directamente por cliente para aplicarlo a sus notas más antiguas."
    )


def _get_client_pending_notes(customer: str, seller: str = "") -> list[dict]:
    return _get_delivery_notes(
        status="Pendiente", customer=customer, seller=seller, include_items=False,
    )["notes"]


@whitelist()
def get_client_payment_context(customer: str, seller: str = "") -> dict:
    import frappe

    customer = (customer or "").strip()
    if not customer:
        frappe.throw("Debes seleccionar un cliente.")
    groups = summarize_client_delivery_notes(_get_client_pending_notes(customer, seller))
    if not groups:
        return {}
    client = groups[0]
    return {
        "customer": client["customer"],
        "customer_name": client["customer_name"],
        "pending_amount": client["pending_amount"],
        "notes": [
            {key: n.get(key) for key in ("name", "posting_date", "ve_ne_estado", "remaining_amount")}
            for n in client["notes"]
        ],
    }


@whitelist()
def register_client_payment(
    customer: str,
    payment_method: str,
    paid_amount: float | str,
    apply_iva: int | bool = 0,
    apply_igtf: int | bool = 0,
    reference: str = "",
    screenshot_url: str = "",
    seller: str = "",
    destination_bank: str = "",
    sender_bank: str = "",
    receipt_date: str = "",
    amount_original: float | str | None = None,
    currency_original: str = "",
    ai_extracted: int | bool = 0,
    seller_verified: int | bool = 0,
) -> dict:
    """Registra un pago de cliente, lo distribuye FIFO en sus Notas de Entrega pendientes más antiguas
    y crea un registro único en Cima Payment Receipt para Conciliación Bancaria.
    """
    import frappe
    from cima_ve.api.reconciliation import create_payment_receipt_record

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión para registrar pagos.", frappe.PermissionError)

    clean_customer = (customer or "").strip()
    if not clean_customer:
        frappe.throw("Debes seleccionar un cliente.")

    if not is_cash_payment_method(payment_method) and not (screenshot_url or "").strip():
        frappe.throw(
            "Debes adjuntar la foto o captura del comprobante de pago antes de registrar este pago."
        )

    roles = set(frappe.get_roles(current_user) or [])
    is_admin = current_user == "Administrator" or "System Manager" in roles
    is_shared_pos = (not is_admin) and ("Cima POS Tablet" in roles)
    client_notes = _get_client_pending_notes(clean_customer, seller if (is_admin or is_shared_pos) else "")

    try:
        req_amt = float(paid_amount)
    except (TypeError, ValueError):
        frappe.throw("El monto a pagar debe ser un número válido.")

    try:
        plan = allocate_client_payment_fifo(client_notes, req_amt)
    except ValueError as exc:
        frappe.throw(str(exc))

    clean_dest_bank = (destination_bank or "").strip()
    results: list[dict] = []
    if not is_admin:
        frappe.set_user("Administrator")
    try:
        for alloc in plan["allocations"]:
            dn_doc = frappe.get_doc("Delivery Note", alloc["delivery_note"])
            res = _mark_delivery_note_paid_impl(
                dn=dn_doc,
                resolved_by=current_user,
                payment_method=payment_method,
                apply_iva=apply_iva,
                apply_igtf=apply_igtf,
                reference=reference,
                paid_amount=alloc["allocated_amount"],
                screenshot_url=screenshot_url,
            )
            if clean_dest_bank and dn_doc.meta.has_field("ve_ne_banco_pago"):
                frappe.db.set_value("Delivery Note", dn_doc.name, "ve_ne_banco_pago", clean_dest_bank)
            if (reference or "").strip() and dn_doc.meta.has_field("ve_ne_referencia_pago"):
                frappe.db.set_value("Delivery Note", dn_doc.name, "ve_ne_referencia_pago", (reference or "").strip())
            results.append(res)
    finally:
        if not is_admin:
            frappe.set_user(current_user)

    customer_label = clean_customer
    first_seller_user = current_user
    first_seller_name = ""
    if client_notes:
        customer_label = str(client_notes[0].get("customer_name") or clean_customer).strip() or clean_customer
        first_seller_user = str(client_notes[0].get("seller_user") or current_user).strip() or current_user
        first_seller_name = str(client_notes[0].get("seller_name") or first_seller_user).strip()

    payment_receipt_name = ""
    try:
        fx = _get_exchange_rate_snapshot()
        bs_rate = float(fx.get("adjusted_rate") or fx.get("bcv_rate") or 0.0)
        parsed_orig = float(amount_original) if amount_original not in (None, "") else None
        payment_receipt_name = create_payment_receipt_record(
            customer=clean_customer,
            customer_name=customer_label,
            seller_user=first_seller_user,
            seller_name=first_seller_name,
            payment_method=payment_method,
            destination_bank=clean_dest_bank,
            sender_bank=sender_bank,
            reference=reference,
            receipt_date=receipt_date,
            amount_usd=plan["payment_amount"],
            amount_original=parsed_orig,
            currency_original=currency_original,
            exchange_rate=bs_rate,
            screenshot_url=screenshot_url,
            allocations=plan["allocations"],
            results=results,
            registered_by=current_user,
            ai_extracted=bool(int(ai_extracted)) if isinstance(ai_extracted, (int, str)) and str(ai_extracted).strip() != "" else bool(ai_extracted),
            seller_verified=bool(int(seller_verified)) if isinstance(seller_verified, (int, str)) and str(seller_verified).strip() != "" else bool(seller_verified),
        )
    except Exception:
        if hasattr(frappe, "log_error") and hasattr(frappe, "get_traceback"):
            frappe.log_error(frappe.get_traceback(), "Cima VE Payment Receipt Record Error")

    whatsapp_notif = {"whatsapp_sent": False, "chat_id": DEFAULT_WHATSAPP_PAYMENTS_CHAT_ID}
    try:
        whatsapp_notif = send_client_payment_whatsapp_notification(
            customer=clean_customer,
            customer_name=customer_label,
            payment_amount=plan["payment_amount"],
            payment_method=payment_method,
            reference=reference,
            registered_by=current_user,
            allocations=plan["allocations"],
            results=results,
            total_pending_after=plan["total_pending_after"],
            screenshot_url=screenshot_url,
        )
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Cima VE Payment WhatsApp Notification Error")

    return {
        "ok": True,
        "customer": clean_customer,
        "payment_receipt": payment_receipt_name,
        "payment_amount": plan["payment_amount"],
        "total_pending_before": plan["total_pending_before"],
        "total_pending_after": plan["total_pending_after"],
        "allocations": plan["allocations"],
        "results": results,
        "whatsapp_notification": whatsapp_notif,
    }


@whitelist()
def register_cashea_split_payment(
    customer: str,
    total_amount: float | str,
    initial_amount: float | str | None = None,
    initial_pct: float | str = 40.0,
    initial_method: str = "Pago Móvil",
    initial_destination_bank: str = "",
    apply_iva: int | bool = 0,
    apply_igtf: int | bool = 0,
    reference: str = "",
    cashea_reference: str = "",
    screenshot_url: str = "",
    cashea_screenshot_url: str = "",
    seller: str = "",
    sender_bank: str = "",
    receipt_date: str = "",
    amount_original: float | str | None = None,
    currency_original: str = "",
    ai_extracted: int | bool = 0,
    seller_verified: int | bool = 0,
) -> dict:
    """Registra una venta con Cashea dividida en 2 asientos/recibos en un solo paso:
    1) Inicial pagada en tienda (ej. 40% en Pago Móvil / Punto de Venta / Efectivo -> cuenta real)
    2) Saldo financiado por Cashea (ej. 60% -> método y cuenta 'Cashea')
    Así la Nota de Entrega queda Pagada al 100% (liberando comisiones) y Conciliación Bancaria
    separa exactamente lo recibido en banco/caja vs. lo liquidado por Cashea.
    """
    import frappe

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión para registrar pagos.", frappe.PermissionError)

    clean_customer = (customer or "").strip()
    if not clean_customer:
        frappe.throw("Debes seleccionar un cliente.")

    clean_initial_method = (initial_method or "").strip() or "Pago Móvil"
    clean_proof = (screenshot_url or "").strip()
    clean_cashea_proof = (cashea_screenshot_url or "").strip() or clean_proof
    if not clean_cashea_proof:
        frappe.throw(
            "Debes adjuntar el capture o comprobante del pago/orden Cashea antes de registrar."
        )

    # Si el vendedor eligió Cashea como método de la inicial, registrar un solo pago Cashea por el 100%
    if "cashea" in clean_initial_method.lower():
        single = register_client_payment(
            customer=clean_customer,
            payment_method="Cashea",
            paid_amount=total_amount,
            apply_iva=apply_iva,
            apply_igtf=apply_igtf,
            reference=cashea_reference or reference,
            screenshot_url=clean_cashea_proof,
            seller=seller,
            destination_bank="Cashea",
            sender_bank=sender_bank or "Cashea",
            receipt_date=receipt_date,
            amount_original=amount_original,
            currency_original=currency_original or "USD",
            ai_extracted=ai_extracted,
            seller_verified=seller_verified,
        )
        return {
            **single,
            "split": False,
            "payment_receipts": [single["payment_receipt"]] if single.get("payment_receipt") else [],
        }

    try:
        split = compute_cashea_payment_split(
            total_usd=float(total_amount),
            initial_usd=float(initial_amount) if initial_amount not in (None, "") else None,
            initial_pct=float(initial_pct or 40.0),
        )
    except (TypeError, ValueError) as exc:
        frappe.throw(str(exc))

    initial_is_cash = is_cash_payment_method(clean_initial_method)
    if not initial_is_cash and not clean_proof:
        frappe.throw("Debes adjuntar el comprobante de pago de la inicial antes de registrar.")

    # Validar antes de aplicar que el saldo pendiente del cliente cubre el total solicitado
    roles = set(frappe.get_roles(current_user) or [])
    is_admin = current_user == "Administrator" or "System Manager" in roles
    is_shared_pos = (not is_admin) and ("Cima POS Tablet" in roles)
    pending_notes = _get_client_pending_notes(clean_customer, seller if (is_admin or is_shared_pos) else "")
    try:
        allocate_client_payment_fifo(pending_notes, split["total_usd"])
    except ValueError as exc:
        frappe.throw(str(exc))

    # Tramo 1: Inicial pagada en tienda (cuenta real para Conciliación Bancaria)
    res_initial = register_client_payment(
        customer=clean_customer,
        payment_method=clean_initial_method,
        paid_amount=split["initial_usd"],
        apply_iva=apply_iva,
        apply_igtf=apply_igtf,
        reference="" if initial_is_cash else (reference or "").strip(),
        screenshot_url=clean_proof,
        seller=seller,
        destination_bank=(initial_destination_bank or "").strip(),
        sender_bank="" if initial_is_cash else (sender_bank or "").strip(),
        receipt_date=receipt_date,
        amount_original=amount_original if amount_original not in (None, "") else split["initial_usd"],
        currency_original=currency_original,
        ai_extracted=ai_extracted,
        seller_verified=seller_verified,
    )

    # Tramo 2: Saldo financiado por Cashea (cuenta 'Cashea', liquida el 100% de la nota)
    cashea_ref = build_cashea_financed_reference(
        initial_reference=reference,
        cashea_reference=cashea_reference,
    )
    res_cashea = register_client_payment(
        customer=clean_customer,
        payment_method="Cashea",
        paid_amount=split["financed_usd"],
        apply_iva=0,
        apply_igtf=0,
        reference=cashea_ref,
        screenshot_url=clean_cashea_proof,
        seller=seller,
        destination_bank="Cashea",
        sender_bank="Cashea (Financiado)",
        receipt_date=receipt_date,
        amount_original=split["financed_usd"],
        currency_original="USD",
        ai_extracted=0,
        seller_verified=1,
    )

    receipts = [r for r in (res_initial.get("payment_receipt"), res_cashea.get("payment_receipt")) if r]
    dn_seen: list[str] = []
    merged_allocs: list[dict] = []
    for alloc in (res_initial.get("allocations") or []) + (res_cashea.get("allocations") or []):
        dn_key = alloc.get("delivery_note")
        if dn_key and dn_key not in dn_seen:
            dn_seen.append(dn_key)
            merged_allocs.append(alloc)

    return {
        "ok": True,
        "split": True,
        "customer": clean_customer,
        "payment_amount": split["total_usd"],
        "initial_amount": split["initial_usd"],
        "financed_amount": split["financed_usd"],
        "initial_pct": split["initial_pct"],
        "initial_method": clean_initial_method,
        "payment_receipt": ", ".join(receipts),
        "payment_receipts": receipts,
        "total_pending_before": res_initial.get("total_pending_before"),
        "total_pending_after": res_cashea.get("total_pending_after"),
        "allocations": merged_allocs,
        "initial_payment": res_initial,
        "cashea_payment": res_cashea,
    }


@whitelist()
def get_delivery_note_document(
    delivery_note: str = "",
    customer: str = "",
    status_filter: str = "active",
) -> dict:
    """Genera el documento HTML imprimible (tipo factura) para una Nota de Entrega o todas las de un cliente."""
    import frappe
    from frappe.utils import today

    current_user = frappe.session.user
    if not current_user or current_user == "Guest":
        frappe.throw("Debes iniciar sesión para generar documentos.", frappe.PermissionError)

    dn_name = (delivery_note or "").strip()
    cust_name = (customer or "").strip()
    if not dn_name and not cust_name:
        frappe.throw("Debes indicar una Nota de Entrega o un Cliente.")

    data = _get_delivery_notes(delivery_note=dn_name, customer=cust_name)
    all_notes = data.get("notes") or []

    if dn_name:
        selected = [n for n in all_notes if n.get("name") == dn_name]
        if not selected:
            frappe.throw("No tienes acceso o no existe la Nota de Entrega solicitada.", frappe.PermissionError)
        cust_name = str(selected[0].get("customer") or cust_name)
    else:
        selected = [n for n in all_notes if str(n.get("customer") or "").strip() == cust_name]
        if status_filter == "pending":
            selected = [n for n in selected if n.get("ve_ne_estado") in ("Pendiente", "Pago Parcial")]
        elif status_filter == "active":
            selected = [n for n in selected if n.get("ve_ne_estado") != "Cancelada"]
        if not selected:
            frappe.throw("No hay Notas de Entrega disponibles para este cliente.")

    selected.sort(
        key=lambda row: (
            str(row.get("posting_date") or ""),
            str(row.get("creation") or ""),
            str(row.get("name") or ""),
        )
    )

    cust_doc = frappe.db.get_value(
        "Customer",
        cust_name,
        ["customer_name", "tax_id", "ve_rif_cedula", "email_id", "mobile_no", "primary_address"],
        as_dict=True,
    ) or {}

    customer_info = {
        "customer": cust_name,
        "customer_name": cust_doc.get("customer_name") or selected[0].get("customer_name") or cust_name,
        "rif_cedula": cust_doc.get("ve_rif_cedula") or cust_doc.get("tax_id") or "",
        "email": cust_doc.get("email_id") or selected[0].get("ve_ne_cliente_email") or "",
        "phone": cust_doc.get("mobile_no") or selected[0].get("ve_ne_cliente_telefono") or "",
        "address": cust_doc.get("primary_address") or selected[0].get("ve_ne_envio_direccion") or "",
    }
    fx = (data.get("config") or {}).get("exchange_rate") or {}
    bs_rate = float(fx.get("adjusted_rate") or fx.get("bcv_rate") or 0.0)
    from urllib.parse import urlencode

    pdf_query = urlencode(
        {
            k: v
            for k, v in {
                "delivery_note": dn_name,
                "customer": "" if dn_name else cust_name,
                "status_filter": status_filter,
            }.items()
            if v
        }
    )
    pdf_download_url = f"/api/method/cima_ve.api.delivery_notes.download_delivery_note_pdf?{pdf_query}"
    doc_html = build_delivery_note_document_html(
        customer_info=customer_info,
        notes=selected,
        bs_rate=bs_rate,
        generated_at=str(today()),
        pdf_download_url=pdf_download_url,
    )
    return {
        "ok": True,
        "customer": cust_name,
        "notes_count": len(selected),
        "html": doc_html,
        "pdf_url": pdf_download_url,
    }


@whitelist()
def download_delivery_note_pdf(
    delivery_note: str = "",
    customer: str = "",
    status_filter: str = "active",
) -> None:
    """Genera y descarga el PDF de una Nota de Entrega o estado de cuenta de un cliente."""
    import frappe
    from frappe.utils.pdf import get_pdf

    res = get_delivery_note_document(
        delivery_note=delivery_note,
        customer=customer,
        status_filter=status_filter,
    )
    doc_html = res.get("html") or ""
    logo_rel = "/assets/cima_ve/images/cima-logo-color.png"
    try:
        logo_abs = frappe.utils.get_url(logo_rel)
        if logo_abs and logo_rel in doc_html:
            doc_html = doc_html.replace(logo_rel, logo_abs)
    except Exception:
        pass

    pdf_bytes = get_pdf(doc_html)
    dn_clean = (delivery_note or "").strip()
    cust_clean = (res.get("customer") or customer or "Cliente").strip().replace(" ", "_")
    filename = f"Nota_de_Entrega_{dn_clean}.pdf" if dn_clean else f"Notas_de_Entrega_{cust_clean}.pdf"

    frappe.local.response.filename = filename
    frappe.local.response.filecontent = pdf_bytes
    frappe.local.response.type = "pdf"


def _mark_delivery_note_paid_impl(
    dn,
    resolved_by: str,
    payment_method: str,
    apply_iva: int | bool = 0,
    apply_igtf: int | bool = 0,
    reference: str = "",
    paid_amount: float | str | None = None,
    screenshot_url: str = "",
) -> dict:
    import frappe
    from frappe.utils import now_datetime, today
    from cima_ve.api.seller_pos import _apply_required_sales_metadata
    if dn.docstatus != 1:
        frappe.throw("La Nota de Entrega no está activa (puede estar cancelada o en borrador).")
    if getattr(dn, "ve_ne_estado", "") == "Pagada":
        frappe.throw(f"Esta Nota de Entrega ya fue pagada en su totalidad (Factura {getattr(dn, 've_ne_factura', '')}).")

    clean_method = (payment_method or "").strip()
    if not clean_method:
        frappe.throw("Selecciona un método de pago.")

    is_cash = is_cash_payment_method(clean_method)
    clean_reference = "" if is_cash else (reference or "").strip()
    clean_screenshot = (screenshot_url or "").strip()

    requested_amount: float | None = None
    if paid_amount not in (None, ""):
        try:
            requested_amount = float(paid_amount)
        except (TypeError, ValueError):
            frappe.throw("El monto a pagar debe ser un número válido.")

    existing_invoice = (getattr(dn, "ve_ne_factura", "") or "").strip()
    iva_rate, igtf_rate = _get_tax_rates()

    if not existing_invoice:
        iva_flag = bool(int(apply_iva)) if isinstance(apply_iva, (int, str)) else bool(apply_iva)
        igtf_flag = bool(int(apply_igtf)) if isinstance(apply_igtf, (int, str)) else bool(apply_igtf)

        totals = compute_delivery_note_settlement_totals(
            net_total=float(dn.net_total or dn.grand_total or 0.0),
            apply_iva=iva_flag,
            apply_igtf=igtf_flag,
            iva_rate=iva_rate,
            igtf_rate=igtf_rate,
        )
        try:
            payment_state = compute_partial_payment_state(totals["grand_total"], 0.0, requested_amount)
        except ValueError as exc:
            frappe.throw(str(exc))

        from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice

        si = make_sales_invoice(dn.name)
        si.update_stock = 0
        si.set("taxes", [])
        si.ve_igtf_aplicado = 1 if igtf_flag else 0

        seller_user = getattr(dn, "ve_vendedor_usuario", None) or dn.owner or frappe.session.user
        seller_name = getattr(dn, "ve_vendedor_nombre", None) or frappe.utils.get_fullname(seller_user) or seller_user
        si.ve_vendedor_usuario = seller_user
        si.ve_vendedor_nombre = seller_name

        if iva_flag and totals["iva_amount"] > 0:
            iva_acc = _resolve_tax_account(dn.company, "iva")
            if iva_acc:
                si.append(
                    "taxes",
                    {
                        "charge_type": "Actual",
                        "account_head": iva_acc,
                        "description": f"IVA ({iva_rate:g}%)",
                        "tax_amount": totals["iva_amount"],
                    },
                )

        if igtf_flag and totals["igtf_amount"] > 0:
            igtf_acc = _resolve_tax_account(dn.company, "igtf")
            if igtf_acc:
                si.append(
                    "taxes",
                    {
                        "charge_type": "Actual",
                        "account_head": igtf_acc,
                        "description": f"IGTF Divisas ({igtf_rate:g}%)",
                        "tax_amount": totals["igtf_amount"],
                    },
                )

        si.remarks = f"Liquidación Nota de Entrega {dn.name} | Método: {clean_method}" + (f" | Ref: {clean_reference}" if clean_reference else "")
        _apply_required_sales_metadata(
            si,
            sales_channel=getattr(dn, "canal_venta", "Detal") or "Detal",
            seller_user=seller_user,
        )
        si.flags.ignore_fiscal_stamp = True
        si.insert(ignore_permissions=True)
        si.submit()
    else:
        si = frappe.get_doc("Sales Invoice", existing_invoice)
        iva_flag = bool(getattr(dn, "ve_ne_aplica_iva", 0))
        igtf_flag = bool(getattr(dn, "ve_ne_aplica_igtf", 0))
        total_to_pay = round(float(si.grand_total or getattr(dn, "ve_ne_monto_total", 0) or 0.0), 2)
        already_paid_si = round(max(total_to_pay - float(si.outstanding_amount or 0.0), 0.0), 2)
        already_paid_dn = round(float(getattr(dn, "ve_ne_monto_pagado", 0) or 0.0), 2)
        already_paid = max(already_paid_si, already_paid_dn)
        try:
            payment_state = compute_partial_payment_state(total_to_pay, already_paid, requested_amount)
        except ValueError as exc:
            frappe.throw(str(exc))

    pay_amt = payment_state["payment_amount"]
    payment_entry_name = ""
    from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

    pe = get_payment_entry("Sales Invoice", si.name)
    if frappe.db.exists("Mode of Payment", clean_method):
        pe.mode_of_payment = clean_method
    pe.paid_amount = pay_amt
    pe.received_amount = pay_amt
    if getattr(pe, "references", None):
        pe.references[0].allocated_amount = pay_amt
    pe.reference_no = (clean_reference or dn.name)[:140]
    pe.reference_date = today()
    pe.remarks = f"Pago Nota de Entrega {dn.name} ({clean_method}) — ${pay_amt:.2f}"
    pe.insert(ignore_permissions=True)
    pe.submit()
    payment_entry_name = pe.name

    resolved_at = str(now_datetime())
    new_estado = payment_state["estado"]
    total_to_pay = payment_state["total_to_pay"]
    new_paid_total = payment_state["new_paid_total"]
    new_remaining = payment_state["new_remaining"]

    fx = _get_exchange_rate_snapshot()
    current_bs_rate = float(fx.get("adjusted_rate") or fx.get("bcv_rate") or 0.0)
    existing_hist = getattr(dn, "ve_ne_historial_pagos", "") if dn.meta.has_field("ve_ne_historial_pagos") else ""
    from cima_ve.services.delivery_note_service import parse_payment_history

    prior_history = parse_payment_history(existing_hist)
    bs_calc = compute_historical_bs_payment(
        total_to_pay_usd=total_to_pay,
        paid_now_usd=pay_amt,
        current_bs_rate=current_bs_rate,
        existing_history=prior_history,
        is_fully_paid=payment_state["is_fully_paid"],
    )

    history_list, history_json = append_payment_history(
        existing_hist,
        {
            "amount": pay_amt,
            "amount_bs": bs_calc["paid_now_bs"],
            "exchange_rate": bs_calc["exchange_rate"],
            "method": clean_method,
            "reference": clean_reference,
            "screenshot_url": clean_screenshot,
            "paid_at": resolved_at,
            "user": resolved_by,
            "payment_entry": payment_entry_name,
            "paid_total_after": new_paid_total,
            "remaining_after": new_remaining,
        },
    )

    dn.db_set("ve_ne_estado", new_estado)
    dn.db_set("ve_ne_fecha_resolucion", resolved_at)
    dn.db_set("ve_ne_usuario_resolucion", resolved_by)
    dn.db_set("ve_ne_metodo_pago", clean_method)
    dn.db_set("ve_ne_aplica_iva", 1 if iva_flag else 0)
    dn.db_set("ve_ne_aplica_igtf", 1 if igtf_flag else 0)
    dn.db_set("ve_ne_factura", si.name)
    if clean_reference and dn.meta.has_field("ve_ne_referencia_pago"):
        dn.db_set("ve_ne_referencia_pago", clean_reference)
    if clean_screenshot and dn.meta.has_field("ve_ne_comprobante_url"):
        dn.db_set("ve_ne_comprobante_url", clean_screenshot)
    if dn.meta.has_field("ve_ne_monto_total"):
        dn.db_set("ve_ne_monto_total", total_to_pay)
    if dn.meta.has_field("ve_ne_monto_pagado"):
        dn.db_set("ve_ne_monto_pagado", new_paid_total)
    if dn.meta.has_field("ve_ne_saldo_pendiente"):
        dn.db_set("ve_ne_saldo_pendiente", new_remaining)
    if dn.meta.has_field("ve_ne_historial_pagos"):
        dn.db_set("ve_ne_historial_pagos", history_json)
    if dn.meta.has_field("ve_ne_tasa_cambio") and bs_calc["exchange_rate"] > 0:
        dn.db_set("ve_ne_tasa_cambio", bs_calc["exchange_rate"])
    if dn.meta.has_field("ve_ne_monto_pagado_bs"):
        dn.db_set("ve_ne_monto_pagado_bs", bs_calc["paid_total_bs"])
    if dn.meta.has_field("ve_ne_monto_bs") and bs_calc["total_bs"] > 0:
        dn.db_set("ve_ne_monto_bs", bs_calc["total_bs"])

    bs_comment = (
        f" (Bs. {bs_calc['paid_now_bs']:,.2f} @ {bs_calc['exchange_rate']:.2f})"
        if bs_calc["paid_now_bs"] > 0
        else ""
    )
    comment_msg = (
        f"Pago registrado por {resolved_by} el {resolved_at}: "
        f"Abono ${pay_amt:.2f}{bs_comment} ({clean_method}) | "
        f"Acumulado: ${new_paid_total:.2f} / ${total_to_pay:.2f} | "
        f"Saldo pendiente: ${new_remaining:.2f} | Estado: {new_estado} | Factura: {si.name}"
        + (f" | Ref: {clean_reference}" if clean_reference else "")
        + (f" | Captura: {clean_screenshot}" if clean_screenshot else "")
        + (f" | Comprobante: {payment_entry_name}" if payment_entry_name else "")
    )
    dn.flags.ignore_permissions = True
    dn.add_comment("Comment", comment_msg)
    if si:
        si.flags.ignore_permissions = True
        si.add_comment("Comment", comment_msg)

    return {
        "ok": True,
        "delivery_note": dn.name,
        "sales_invoice": si.name,
        "payment_entry": payment_entry_name,
        "grand_total": total_to_pay,
        "paid_now": pay_amt,
        "paid_total": new_paid_total,
        "remaining_amount": new_remaining,
        "exchange_rate": bs_calc["exchange_rate"],
        "paid_now_bs": bs_calc["paid_now_bs"],
        "paid_total_bs": bs_calc["paid_total_bs"],
        "total_bs": bs_calc["total_bs"],
        "ve_ne_estado": new_estado,
        "fecha_resolucion": resolved_at,
        "usuario_resolucion": resolved_by,
        "metodo_pago": clean_method,
        "apply_iva": iva_flag,
        "apply_igtf": igtf_flag,
        "payment_history": history_list,
    }


@whitelist()
def preview_credit_due_reminders(reference_date: str = "") -> dict:
    """Vista previa (solo admin, sin enviar nada) de los recordatorios de vencimiento que dispararían en la fecha indicada."""
    import frappe
    from cima_ve.tasks import send_daily_credit_due_reminders

    frappe.only_for("System Manager")
    return send_daily_credit_due_reminders(reference_date=reference_date, dry_run=True, force=True)


@whitelist()
def get_credit_due_reminder_preview(delivery_note: str) -> dict:
    """Devuelve datos de contacto, vista previa del mensaje y enlace wa.me para recordar pago de una Nota de Entrega a crédito."""
    import frappe
    from datetime import date
    from frappe.utils import today
    from cima_ve.services.credit_reminders_service import (
        build_credit_due_reminder_payload,
        compute_note_remaining_usd,
        normalize_whatsapp_phone,
        parse_sent_reminders_log,
    )
    from cima_ve.tasks import _get_credit_reminder_settings

    if not frappe.session.user or frappe.session.user == "Guest":
        frappe.throw("Debes iniciar sesión.", frappe.PermissionError)

    dn = frappe.get_doc("Delivery Note", delivery_note)
    if dn.docstatus != 1 or (getattr(dn, "ve_ne_estado", "") or "") in ("Pagada", "Cancelada"):
        frappe.throw("Solo se pueden enviar recordatorios para Notas de Entrega activas con saldo pendiente.")

    note_dict = {
        "grand_total": getattr(dn, "grand_total", 0),
        "net_total": getattr(dn, "net_total", 0),
        "ve_ne_monto_total": getattr(dn, "ve_ne_monto_total", 0),
        "ve_ne_monto_pagado": getattr(dn, "ve_ne_monto_pagado", 0),
        "ve_ne_saldo_pendiente": getattr(dn, "ve_ne_saldo_pendiente", 0),
    }
    total_usd, paid_usd, remaining_usd = compute_note_remaining_usd(note_dict)
    due_str = str(getattr(dn, "ve_ne_fecha_vencimiento", "") or "")[:10]
    today_obj = date.fromisoformat(str(today())[:10])
    try:
        due_obj = date.fromisoformat(due_str) if due_str else today_obj
    except ValueError:
        due_obj = today_obj
    offset_days = (today_obj - due_obj).days

    settings = frappe.get_single("Cima VE Settings")
    cfg = _get_credit_reminder_settings(settings)
    fx = _get_exchange_rate_snapshot()
    bs_rate = float(fx.get("adjusted_rate") or fx.get("bcv_rate") or 0.0)

    client_email = (
        str(getattr(dn, "ve_ne_cliente_email", "") or "").strip()
        or _resolve_customer_email(dn.customer)
        or ""
    ).strip()
    client_phone = normalize_whatsapp_phone(
        str(getattr(dn, "ve_ne_cliente_telefono", "") or "").strip()
        or _resolve_customer_phone(dn.customer)
        or ""
    )
    payload = build_credit_due_reminder_payload(
        delivery_note=dn.name,
        customer_name=getattr(dn, "customer_name", None) or dn.customer,
        posting_date=str(getattr(dn, "posting_date", "") or "")[:10],
        due_date=due_str or str(today())[:10],
        total_usd=total_usd,
        paid_usd=paid_usd,
        remaining_usd=remaining_usd,
        offset_days=offset_days,
        bs_rate=bs_rate,
        customer_phone=client_phone,
        store_whatsapp=cfg["store_whatsapp"],
        payment_info=cfg["payment_info"],
    )
    sent_log = (
        parse_sent_reminders_log(getattr(dn, "ve_ne_recordatorios_enviados", ""))
        if dn.meta.has_field("ve_ne_recordatorios_enviados")
        else {}
    )
    return {
        "ok": True,
        "delivery_note": dn.name,
        "customer": dn.customer,
        "customer_name": getattr(dn, "customer_name", None) or dn.customer,
        "due_date": due_str,
        "offset_days": offset_days,
        "remaining_usd": remaining_usd,
        "client_email": client_email,
        "client_phone": client_phone,
        "webhook_configured": bool(cfg["webhook_url"]),
        "sent_log": sent_log,
        **payload,
    }


@whitelist()
def send_credit_due_reminder_manual(
    delivery_note: str,
    customer_email: str = "",
    customer_phone: str = "",
    send_email: int | bool = 1,
    send_whatsapp: int | bool = 1,
) -> dict:
    """Envía manualmente un recordatorio de pago por WhatsApp y/o correo electrónico al cliente."""
    import frappe
    from datetime import date
    from frappe.utils import today
    from cima_ve.services.credit_reminders_service import normalize_whatsapp_phone
    from cima_ve.tasks import _dispatch_credit_reminder_for_note, _get_credit_reminder_settings

    if not frappe.session.user or frappe.session.user == "Guest":
        frappe.throw("Debes iniciar sesión.", frappe.PermissionError)

    dn = frappe.get_doc("Delivery Note", delivery_note)
    if dn.docstatus != 1 or (getattr(dn, "ve_ne_estado", "") or "") in ("Pagada", "Cancelada"):
        frappe.throw("Solo se pueden enviar recordatorios para Notas de Entrega activas con saldo pendiente.")

    clean_email = (customer_email or "").strip()
    clean_phone = normalize_whatsapp_phone(customer_phone)
    if clean_email and dn.meta.has_field("ve_ne_cliente_email"):
        dn.db_set("ve_ne_cliente_email", clean_email, update_modified=False)
    if clean_phone and dn.meta.has_field("ve_ne_cliente_telefono"):
        dn.db_set("ve_ne_cliente_telefono", clean_phone, update_modified=False)
    # También completar teléfono/correo en ficha del Cliente si estaban vacíos para futuros recordatorios automáticos
    if dn.customer:
        if clean_phone and not (frappe.db.get_value("Customer", dn.customer, "mobile_no") or "").strip():
            frappe.db.set_value("Customer", dn.customer, "mobile_no", clean_phone, update_modified=False)
        if clean_email and "@" in clean_email and not (frappe.db.get_value("Customer", dn.customer, "email_id") or "").strip():
            frappe.db.set_value("Customer", dn.customer, "email_id", clean_email, update_modified=False)

    due_str = str(getattr(dn, "ve_ne_fecha_vencimiento", "") or "")[:10]
    today_obj = date.fromisoformat(str(today())[:10])
    try:
        due_obj = date.fromisoformat(due_str) if due_str else today_obj
    except ValueError:
        due_obj = today_obj
    offset_days = (today_obj - due_obj).days

    settings = frappe.get_single("Cima VE Settings")
    cfg = _get_credit_reminder_settings(settings)
    fx = _get_exchange_rate_snapshot()
    bs_rate = float(fx.get("adjusted_rate") or fx.get("bcv_rate") or 0.0)

    email_flag = bool(int(send_email)) if isinstance(send_email, (int, str)) else bool(send_email)
    wa_flag = bool(int(send_whatsapp)) if isinstance(send_whatsapp, (int, str)) else bool(send_whatsapp)

    res = _dispatch_credit_reminder_for_note(
        dn,
        offset_days=offset_days,
        cfg=cfg,
        bs_rate=bs_rate,
        override_email=clean_email,
        override_phone=clean_phone,
        send_email=email_flag,
        send_whatsapp=wa_flag,
        record_milestone=True,
        milestone_key_override=f"manual:{str(today())[:10]}",
    )
    return {"ok": True, **res}
