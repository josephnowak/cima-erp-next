from __future__ import annotations

import json
import mimetypes
import os

from cima_ve.api._compat import whitelist
from cima_ve.services.delivery_note_service import (
    get_payment_method_currency,
    parse_payment_history,
)
from cima_ve.services.reconciliation_service import (
    DESTINATION_BANKS,
    build_reconciliation_csv,
    build_reconciliation_pdf_html,
    extract_payment_capture_with_ai,
    normalize_destination_bank,
    parse_flexible_amount,
    summarize_reconciliation_receipts,
)

ALLOWED_RECONCILIATION_ROLES = ["System Manager", "Accounts Manager", "Sales Manager"]


def _require_reconciliation_access() -> None:
    import frappe

    frappe.only_for(ALLOWED_RECONCILIATION_ROLES)


def _get_vision_provider_config() -> tuple[str, str, str]:
    import frappe

    try:
        settings = frappe.get_single("Cima VE Settings")
    except Exception:
        return "", "", ""
    preferred = str(settings.get("assistant_provider") or "OpenAI").strip().lower()
    key_fields = [
        (preferred, {"openai": "assistant_openai_api_key", "gemini": "assistant_gemini_api_key", "anthropic": "assistant_anthropic_api_key"}.get(preferred, "")),
        ("openai", "assistant_openai_api_key"),
        ("gemini", "assistant_gemini_api_key"),
        ("anthropic", "assistant_anthropic_api_key"),
    ]
    default_vision_models = {
        "openai": "gpt-4o-mini",
        "gemini": "gemini-2.0-flash",
        "anthropic": "claude-3-5-haiku-latest",
    }
    seen = set()
    for prov, field in key_fields:
        if not prov or not field or prov in seen:
            continue
        seen.add(prov)
        if settings.get(field):
            try:
                key = (settings.get_password(field) or "").strip()
            except Exception:
                key = ""
            if key:
                configured_model = str(settings.get("assistant_model") or "").strip() if prov == preferred else ""
                return prov, (configured_model or default_vision_models[prov]), key
    return "", "", ""


def _find_duplicate_references(reference: str, exclude_name: str = "") -> list[dict]:
    import frappe

    clean_ref = (reference or "").strip()
    if not clean_ref or not frappe.db.table_exists("Cima Payment Receipt"):
        return []
    filters = [["status", "=", "Activo"], ["reference", "=", clean_ref]]
    if exclude_name:
        filters.append(["name", "!=", exclude_name])
    return (
        frappe.get_all(
            "Cima Payment Receipt",
            filters=filters,
            fields=["name", "destination_bank", "receipt_date", "amount_usd", "amount_original", "currency_original", "customer_name", "delivery_notes_summary"],
            limit_page_length=10,
        )
        or []
    )


@whitelist()
def extract_payment_capture(file_name: str, file_data_base64: str) -> dict:
    """Lee un capture de pago con IA (Visión) para pre-llenar fecha, banco, referencia y monto.
    Si no hay IA configurada o es PDF, responde amablemente para captura manual sin bloquear.
    """
    import frappe

    if not frappe.session.user or frappe.session.user == "Guest":
        frappe.throw("Debes iniciar sesión.", frappe.PermissionError)

    raw_b64 = (file_data_base64 or "").strip()
    mime_type = ""
    if "," in raw_b64 and raw_b64.startswith("data:"):
        header, raw_b64 = raw_b64.split(",", 1)
        mime_type = header.split(";")[0].replace("data:", "").strip().lower()
    if not mime_type:
        guessed, _ = mimetypes.guess_type(file_name or "capture.png")
        mime_type = (guessed or "image/png").lower()

    if not raw_b64:
        return {"ok": False, "ai_available": False, "message": "Archivo vacío."}

    ext = os.path.splitext((file_name or "").lower())[1]
    if ext == ".pdf" or mime_type == "application/pdf":
        return {
            "ok": False,
            "ai_available": False,
            "message": "Los archivos PDF no se leen automáticamente; completa los datos del pago manualmente y confírmalos.",
        }

    provider, model, api_key = _get_vision_provider_config()
    if not api_key:
        return {
            "ok": False,
            "ai_available": False,
            "message": "No hay clave de IA configurada en Configuración Cima VE; completa los datos del pago manualmente.",
        }

    try:
        extracted = extract_payment_capture_with_ai(provider, model, api_key, mime_type, raw_b64)
    except Exception as exc:
        frappe.log_error(frappe.get_traceback(), "Cima VE Capture OCR Error")
        return {
            "ok": False,
            "ai_available": True,
            "message": f"No se pudo leer el capture automáticamente ({str(exc)[:120]}). Completa los datos manualmente.",
        }

    duplicates = _find_duplicate_references(extracted.get("reference") or "")
    return {
        "ok": True,
        "ai_available": True,
        "provider": provider,
        "extracted": extracted,
        "duplicate_matches": duplicates,
    }


@whitelist()
def check_duplicate_reference(reference: str) -> dict:
    """Verifica en vivo si una referencia bancaria ya fue registrada en otro ingreso activo."""
    import frappe

    if not frappe.session.user or frappe.session.user == "Guest":
        frappe.throw("Debes iniciar sesión.", frappe.PermissionError)
    matches = _find_duplicate_references(reference)
    return {"is_duplicate": bool(matches), "matches": matches}


def create_payment_receipt_record(
    *,
    customer: str,
    customer_name: str,
    seller_user: str,
    seller_name: str,
    payment_method: str,
    destination_bank: str,
    sender_bank: str,
    reference: str,
    receipt_date: str,
    amount_usd: float,
    amount_original: float | None,
    currency_original: str,
    exchange_rate: float,
    screenshot_url: str,
    allocations: list[dict],
    results: list[dict],
    registered_by: str,
    ai_extracted: bool = False,
    seller_verified: bool = False,
) -> str:
    """Crea un único registro Cima Payment Receipt por operación bancaria (agrupando todas las notas cubiertas)."""
    import frappe
    from frappe.utils import now_datetime, today

    if not frappe.db.table_exists("Cima Payment Receipt"):
        return ""

    norm_bank = normalize_destination_bank(destination_bank, payment_method) or "Sin banco asignado"
    curr_orig = (currency_original or "").strip().upper()
    if curr_orig not in ("USD", "VES"):
        curr_orig = "VES" if get_payment_method_currency(payment_method) == "Bs" else "USD"

    amt_usd = round(float(amount_usd or 0.0), 2)
    if amount_original is not None and float(amount_original or 0.0) > 0:
        amt_orig = round(float(amount_original), 2)
    elif curr_orig == "VES" and exchange_rate > 0:
        amt_orig = round(amt_usd * float(exchange_rate), 2)
    else:
        amt_orig = amt_usd

    res_by_dn = {str(r.get("delivery_note") or ""): r for r in (results or []) if isinstance(r, dict)}
    alloc_rows = []
    dn_names = []
    for a in allocations or []:
        dn_name = str(a.get("delivery_note") or "").strip()
        if not dn_name:
            continue
        dn_names.append(dn_name)
        matched = res_by_dn.get(dn_name) or {}
        alloc_rows.append(
            {
                "delivery_note": dn_name,
                "allocated_amount_usd": round(float(a.get("allocated_amount") or 0.0), 2),
                "sales_invoice": matched.get("sales_invoice") or "",
                "payment_entry": matched.get("payment_entry") or "",
            }
        )
    summary_str = ", ".join(dn_names)
    clean_rdate = (receipt_date or "").strip()[:10] or str(today())

    doc = frappe.get_doc(
        {
            "doctype": "Cima Payment Receipt",
            "status": "Activo",
            "destination_bank": norm_bank,
            "sender_bank": (sender_bank or "").strip(),
            "payment_method": (payment_method or "").strip(),
            "reference": (reference or "").strip(),
            "receipt_date": clean_rdate,
            "registered_at": str(now_datetime()),
            "registered_by": registered_by or frappe.session.user,
            "customer": customer or None,
            "customer_name": customer_name or customer or "",
            "seller_user": seller_user or None,
            "seller_name": seller_name or seller_user or "",
            "amount_usd": amt_usd,
            "amount_original": amt_orig,
            "currency_original": curr_orig,
            "exchange_rate": float(exchange_rate or 0.0),
            "screenshot_url": (screenshot_url or "").strip(),
            "ai_extracted": 1 if ai_extracted else 0,
            "seller_verified": 1 if seller_verified else 0,
            "delivery_notes_summary": summary_str,
            "reconciled": 0,
            "allocations": alloc_rows,
        }
    )
    doc.flags.ignore_permissions = True
    doc.insert(ignore_permissions=True)
    return doc.name


def _fetch_reconciliation_receipts(
    *,
    from_date: str = "",
    to_date: str = "",
    date_basis: str = "receipt_date",
    destination_bank: str = "",
    status_filter: str = "all",
    search: str = "",
) -> list[dict]:
    import frappe

    if not frappe.db.table_exists("Cima Payment Receipt"):
        return []

    conditions = ["status = 'Activo'"]
    params: dict = {}
    date_col = "DATE(registered_at)" if date_basis == "registered_at" else "receipt_date"
    if (from_date or "").strip():
        conditions.append(f"{date_col} >= %(from_date)s")
        params["from_date"] = from_date.strip()
    if (to_date or "").strip():
        conditions.append(f"{date_col} <= %(to_date)s")
        params["to_date"] = to_date.strip()
    if (destination_bank or "").strip():
        conditions.append("destination_bank = %(destination_bank)s")
        params["destination_bank"] = destination_bank.strip()
    if status_filter == "reconciled":
        conditions.append("reconciled = 1")
    elif status_filter == "pending":
        conditions.append("reconciled = 0")
    if (search or "").strip():
        conditions.append(
            "(name LIKE %(q)s OR reference LIKE %(q)s OR customer_name LIKE %(q)s OR seller_name LIKE %(q)s OR delivery_notes_summary LIKE %(q)s OR sender_bank LIKE %(q)s)"
        )
        params["q"] = f"%{search.strip()}%"

    rows = frappe.db.sql(
        f"""
        SELECT
            name, status, destination_bank, sender_bank, payment_method, reference,
            receipt_date, registered_at, registered_by, customer, customer_name,
            seller_user, seller_name, amount_usd, amount_original, currency_original,
            exchange_rate, screenshot_url, ai_extracted, seller_verified,
            delivery_notes_summary, reconciled, reconciled_by, reconciled_at, reconcile_notes
        FROM `tabCima Payment Receipt`
        WHERE {" AND ".join(conditions)}
        ORDER BY receipt_date DESC, registered_at DESC, name DESC
        LIMIT 1000
        """,
        params,
        as_dict=True,
    )
    return rows or []


@whitelist()
def get_reconciliation_dashboard(
    from_date: str = "",
    to_date: str = "",
    date_basis: str = "receipt_date",
    destination_bank: str = "",
    status_filter: str = "all",
    search: str = "",
) -> dict:
    """Devuelve el tablero de Conciliación Bancaria agrupado por banco receptor."""
    _require_reconciliation_access()

    rows = _fetch_reconciliation_receipts(
        from_date=from_date,
        to_date=to_date,
        date_basis=date_basis,
        destination_bank=destination_bank,
        status_filter=status_filter,
        search=search,
    )
    summary = summarize_reconciliation_receipts(rows)
    return {
        **summary,
        "config": {
            "destination_banks": list(DESTINATION_BANKS),
        },
    }


@whitelist()
def toggle_receipt_reconciled(receipt_name: str, reconciled: int | bool = 1, reconcile_notes: str = "") -> dict:
    """Marca o desmarca un ingreso como Conciliado en Banco."""
    import frappe
    from frappe.utils import now_datetime

    _require_reconciliation_access()

    flag = bool(int(reconciled)) if isinstance(reconciled, (int, str)) else bool(reconciled)
    if not frappe.db.exists("Cima Payment Receipt", receipt_name):
        frappe.throw("No existe el registro de ingreso solicitado.")

    updates = {
        "reconciled": 1 if flag else 0,
        "reconciled_by": frappe.session.user if flag else "",
        "reconciled_at": str(now_datetime()) if flag else None,
    }
    if reconcile_notes is not None:
        updates["reconcile_notes"] = str(reconcile_notes or "").strip()
    frappe.db.set_value("Cima Payment Receipt", receipt_name, updates)
    return {"ok": True, "receipt": receipt_name, **updates}


@whitelist()
def update_receipt_details(
    receipt_name: str,
    destination_bank: str = "",
    sender_bank: str = "",
    receipt_date: str = "",
    reference: str = "",
    amount_original: float | str | None = None,
    currency_original: str = "",
    reconcile_notes: str = "",
) -> dict:
    """Permite a administración corregir banco receptor/emisor, fecha del capture, referencia o monto."""
    import frappe

    _require_reconciliation_access()

    if not frappe.db.exists("Cima Payment Receipt", receipt_name):
        frappe.throw("No existe el registro de ingreso solicitado.")

    updates: dict = {}
    if destination_bank:
        updates["destination_bank"] = normalize_destination_bank(destination_bank)
    if sender_bank is not None:
        updates["sender_bank"] = str(sender_bank or "").strip()
    if receipt_date:
        updates["receipt_date"] = str(receipt_date).strip()[:10]
    if reference is not None:
        updates["reference"] = str(reference or "").strip()
    if amount_original not in (None, ""):
        updates["amount_original"] = parse_flexible_amount(amount_original)
    if currency_original in ("USD", "VES"):
        updates["currency_original"] = currency_original
    if reconcile_notes is not None:
        updates["reconcile_notes"] = str(reconcile_notes or "").strip()

    if updates:
        frappe.db.set_value("Cima Payment Receipt", receipt_name, updates)
    return {"ok": True, "receipt": receipt_name, "updates": updates}


@whitelist()
def backfill_historical_payment_receipts() -> dict:
    """Importa pagos históricos existentes en Notas de Entrega que aún no tienen Cima Payment Receipt
    (agrupando por mismo capture o mismo cliente+referencia+fecha para mantener 1 transferencia = 1 fila).
    """
    import frappe

    _require_reconciliation_access()

    if not frappe.db.table_exists("Cima Payment Receipt"):
        return {"ok": False, "created": 0}

    existing_dns = {
        r["delivery_note"]
        for r in frappe.db.sql(
            """
            SELECT DISTINCT a.delivery_note
            FROM `tabCima Payment Receipt Allocation` a
            INNER JOIN `tabCima Payment Receipt` p ON p.name = a.parent
            WHERE p.status = 'Activo'
            """,
            as_dict=True,
        )
        if r.get("delivery_note")
    }

    dns = frappe.db.sql(
        """
        SELECT name, customer, customer_name, posting_date, ve_ne_estado, ve_ne_metodo_pago,
               ve_ne_referencia_pago, ve_ne_banco_pago, ve_ne_comprobante_url, ve_ne_monto_pagado,
               ve_ne_monto_pagado_bs, ve_ne_tasa_cambio, ve_ne_fecha_resolucion, ve_ne_usuario_resolucion,
               ve_ne_historial_pagos, ve_vendedor_usuario, ve_vendedor_nombre, owner
        FROM `tabDelivery Note`
        WHERE docstatus = 1 AND ve_ne_estado IN ('Pagada', 'Pago Parcial')
        ORDER BY posting_date ASC, name ASC
        LIMIT 500
        """,
        as_dict=True,
    )

    groups: dict[tuple, dict] = {}
    for dn in dns or []:
        if dn["name"] in existing_dns:
            continue
        hist = parse_payment_history(dn.get("ve_ne_historial_pagos") or "")
        entries = hist if hist else [
            {
                "amount": float(dn.get("ve_ne_monto_pagado") or 0.0),
                "amount_bs": float(dn.get("ve_ne_monto_pagado_bs") or 0.0),
                "exchange_rate": float(dn.get("ve_ne_tasa_cambio") or 0.0),
                "method": dn.get("ve_ne_metodo_pago") or "",
                "reference": dn.get("ve_ne_referencia_pago") or "",
                "screenshot_url": dn.get("ve_ne_comprobante_url") or "",
                "paid_at": str(dn.get("ve_ne_fecha_resolucion") or dn.get("posting_date") or ""),
                "user": dn.get("ve_ne_usuario_resolucion") or dn.get("owner") or "",
                "payment_entry": "",
            }
        ]
        for idx, h in enumerate(entries):
            amt = round(float(h.get("amount") or 0.0), 2)
            if amt <= 0:
                continue
            shot = (h.get("screenshot_url") or dn.get("ve_ne_comprobante_url") or "").strip()
            ref = (h.get("reference") or dn.get("ve_ne_referencia_pago") or "").strip()
            paid_at = str(h.get("paid_at") or dn.get("ve_ne_fecha_resolucion") or dn.get("posting_date") or "")
            p_date = paid_at[:10]
            # Group multi-note payments sharing the same capture OR same customer+ref+minute
            if shot:
                gkey = ("shot", dn.get("customer") or "", shot)
            elif ref:
                gkey = ("ref", dn.get("customer") or "", ref, p_date)
            else:
                gkey = ("single", dn["name"], idx)

            method = (h.get("method") or dn.get("ve_ne_metodo_pago") or "").strip()
            if "cruce con comisiones" in method.lower():
                continue
            bank_raw = (h.get("destination_bank") or dn.get("ve_ne_banco_pago") or "").strip()
            is_bs = get_payment_method_currency(method) == "Bs"
            g = groups.setdefault(
                gkey,
                {
                    "customer": dn.get("customer") or "",
                    "customer_name": dn.get("customer_name") or dn.get("customer") or "",
                    "seller_user": (dn.get("ve_vendedor_usuario") or dn.get("owner") or "").strip(),
                    "seller_name": (dn.get("ve_vendedor_nombre") or dn.get("ve_vendedor_usuario") or "").strip(),
                    "payment_method": method,
                    "destination_bank": bank_raw,
                    "sender_bank": (h.get("sender_bank") or "").strip(),
                    "reference": ref,
                    "receipt_date": p_date or str(dn.get("posting_date") or ""),
                    "amount_usd": 0.0,
                    "amount_bs": 0.0,
                    "currency_original": "VES" if is_bs else "USD",
                    "exchange_rate": float(h.get("exchange_rate") or dn.get("ve_ne_tasa_cambio") or 0.0),
                    "screenshot_url": shot,
                    "registered_by": (h.get("user") or dn.get("ve_ne_usuario_resolucion") or dn.get("owner") or "").strip(),
                    "allocations": [],
                    "results": [],
                },
            )
            g["amount_usd"] = round(g["amount_usd"] + amt, 2)
            g["amount_bs"] = round(g["amount_bs"] + float(h.get("amount_bs") or 0.0), 2)
            g["allocations"].append({"delivery_note": dn["name"], "allocated_amount": amt})
            g["results"].append({"delivery_note": dn["name"], "payment_entry": h.get("payment_entry") or "", "sales_invoice": ""})

    created = 0
    for g in groups.values():
        orig_amt = g["amount_bs"] if (g["currency_original"] == "VES" and g["amount_bs"] > 0) else g["amount_usd"]
        name = create_payment_receipt_record(
            customer=g["customer"],
            customer_name=g["customer_name"],
            seller_user=g["seller_user"],
            seller_name=g["seller_name"],
            payment_method=g["payment_method"],
            destination_bank=g["destination_bank"],
            sender_bank=g["sender_bank"],
            reference=g["reference"],
            receipt_date=g["receipt_date"],
            amount_usd=g["amount_usd"],
            amount_original=orig_amt,
            currency_original=g["currency_original"],
            exchange_rate=g["exchange_rate"],
            screenshot_url=g["screenshot_url"],
            allocations=g["allocations"],
            results=g["results"],
            registered_by=g["registered_by"],
        )
        if name:
            created += 1

    return {"ok": True, "created": created}


@whitelist()
def download_reconciliation_pdf(
    from_date: str = "",
    to_date: str = "",
    date_basis: str = "receipt_date",
    destination_bank: str = "",
    status_filter: str = "all",
    search: str = "",
) -> None:
    """Descarga la Hoja de Conciliación Bancaria Semanal en PDF agrupada por banco."""
    import frappe
    from frappe.utils.pdf import get_pdf

    _require_reconciliation_access()

    rows = _fetch_reconciliation_receipts(
        from_date=from_date,
        to_date=to_date,
        date_basis=date_basis,
        destination_bank=destination_bank,
        status_filter=status_filter,
        search=search,
    )
    summary = summarize_reconciliation_receipts(rows)
    html_doc = build_reconciliation_pdf_html(
        summary,
        date_from=from_date,
        date_to=to_date,
        date_basis=date_basis,
    )
    pdf_bytes = get_pdf(html_doc)
    frappe.local.response.filename = f"Conciliacion_Bancaria_{from_date or 'inicio'}_{to_date or 'hoy'}.pdf"
    frappe.local.response.filecontent = pdf_bytes
    frappe.local.response.type = "pdf"


@whitelist()
def download_reconciliation_csv(
    from_date: str = "",
    to_date: str = "",
    date_basis: str = "receipt_date",
    destination_bank: str = "",
    status_filter: str = "all",
    search: str = "",
) -> None:
    """Descarga la Conciliación Bancaria en formato CSV (compatible con Excel)."""
    import frappe

    _require_reconciliation_access()

    rows = _fetch_reconciliation_receipts(
        from_date=from_date,
        to_date=to_date,
        date_basis=date_basis,
        destination_bank=destination_bank,
        status_filter=status_filter,
        search=search,
    )
    summary = summarize_reconciliation_receipts(rows)
    csv_text = build_reconciliation_csv(summary["receipts"])
    frappe.local.response.filename = f"Conciliacion_Bancaria_{from_date or 'inicio'}_{to_date or 'hoy'}.csv"
    frappe.local.response.filecontent = csv_text.encode("utf-8")
    frappe.local.response.type = "download"
