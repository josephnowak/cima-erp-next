from __future__ import annotations

import csv
import html
import io
import json
import re
import urllib.error
import urllib.request
from datetime import date

from cima_ve.services.delivery_note_service import is_cash_payment_method

DESTINATION_BANKS = (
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
)

_BANK_ALIASES = {
    "banfanb": "Banfanb",
    "banco de la fuerza armada": "Banfanb",
    "bancamiga": "Bancamiga",
    "bnc": "BNC",
    "banco nacional de credito": "BNC",
    "banco nacional de crédito": "BNC",
    "punto": "Punto de Venta",
    "punto de venta": "Punto de Venta",
    "pos": "Punto de Venta",
    "zelle": "Zelle",
    "binance": "Binance USDT",
    "binance pay": "Binance USDT",
    "usdt": "Binance USDT",
    "mercantil panama": "Mercantil Panamá",
    "mercantil panamá": "Mercantil Panamá",
    "mony": "Mercantil Panamá",
    "zinli": "Zinli",
    "paypal": "PayPal",
    "cashea": "Cashea",
    "efectivo usd": "Efectivo USD",
    "contado usd": "Efectivo USD",
    "efectivo bs": "Efectivo Bs",
}


def normalize_destination_bank(raw_bank: str, fallback_method: str = "") -> str:
    clean = (raw_bank or "").strip()
    low = clean.lower()
    if low in _BANK_ALIASES:
        return _BANK_ALIASES[low]
    for alias, canonical in _BANK_ALIASES.items():
        if alias and alias in low:
            return canonical
    if clean:
        return clean
    return suggest_destination_bank(fallback_method)


def suggest_destination_bank(payment_method: str) -> str:
    low = (payment_method or "").strip().lower()
    if not low:
        return ""
    for alias, canonical in _BANK_ALIASES.items():
        if alias in low:
            return canonical
    return ""


def parse_flexible_amount(value: object) -> float:
    """Convierte montos en formato venezolano (15.420,50) o inglés (15,420.50 / 45.50) a float."""
    if isinstance(value, (int, float)):
        return round(max(float(value), 0.0), 2)
    raw = str(value or "").strip()
    if not raw:
        return 0.0
    cleaned = re.sub(r"[^0-9,.\-]", "", raw)
    if not cleaned:
        return 0.0
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            # 15.420,50 -> 15420.50
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            # 15,420.50 -> 15420.50
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) <= 2:
            cleaned = cleaned.replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    try:
        return round(max(float(cleaned), 0.0), 2)
    except ValueError:
        return 0.0


def _normalize_iso_date(raw: object) -> str:
    if isinstance(raw, date):
        return raw.isoformat()
    s = str(raw or "").strip()
    if not s:
        return ""
    # YYYY-MM-DD
    m_iso = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            return ""
    # DD/MM/YYYY or DD-MM-YYYY
    m_lat = re.search(r"(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})", s)
    if m_lat:
        d, mo, y = int(m_lat.group(1)), int(m_lat.group(2)), int(m_lat.group(3))
        if y < 100:
            y += 2000
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            return ""
    return ""


def parse_capture_ocr_response(raw_text: str) -> dict:
    """Normaliza la respuesta JSON devuelta por un modelo de visión sobre un capture de pago."""
    raw = str(raw_text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.IGNORECASE | re.DOTALL)
    candidate = fenced.group(1) if fenced else raw
    if not candidate.startswith("{"):
        m_obj = re.search(r"\{.*\}", candidate, re.DOTALL)
        if m_obj:
            candidate = m_obj.group(0)
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        return {
            "receipt_date": "",
            "sender_bank": "",
            "destination_bank": "",
            "reference": "",
            "amount_original": 0.0,
            "currency_original": "",
            "confidence": "low",
            "notes": "No se pudo interpretar automáticamente la imagen; completa los datos manualmente.",
        }
    if not isinstance(parsed, dict):
        parsed = {}

    curr_raw = str(parsed.get("currency_original") or parsed.get("currency") or "").strip().upper()
    if curr_raw in ("BS", "BS.", "VES", "BOLIVARES", "BOLÍVARES", "VEF"):
        currency = "VES"
    elif curr_raw in ("USD", "US$", "$", "USDT", "DOLARES", "DÓLARES"):
        currency = "USD"
    else:
        currency = ""

    dest_raw = str(parsed.get("destination_bank") or "").strip()
    dest_norm = normalize_destination_bank(dest_raw) if dest_raw else ""
    if dest_norm and dest_norm not in DESTINATION_BANKS:
        dest_norm = ""

    ref = re.sub(r"\s+", "", str(parsed.get("reference") or "").strip())
    conf = str(parsed.get("confidence") or "medium").strip().lower()
    if conf not in ("high", "medium", "low"):
        conf = "medium"

    return {
        "receipt_date": _normalize_iso_date(parsed.get("receipt_date") or parsed.get("date")),
        "sender_bank": str(parsed.get("sender_bank") or "").strip()[:100],
        "destination_bank": dest_norm,
        "reference": ref[:80],
        "amount_original": parse_flexible_amount(parsed.get("amount_original") or parsed.get("amount")),
        "currency_original": currency,
        "confidence": conf,
        "notes": str(parsed.get("notes") or "").strip()[:240],
    }


OCR_SYSTEM_PROMPT = (
    "Eres un extractor experto de comprobantes bancarios de Venezuela y divisas "
    "(Pago Móvil, Banfanb, Bancamiga, BNC, Banesco, BDV, Mercantil, Mercantil Panamá, "
    "Punto de Venta, Zelle, Binance USDT, Zinli, PayPal). "
    "Analiza la imagen del comprobante y responde ÚNICAMENTE con un JSON válido con estas claves exactas: "
    '{"receipt_date": "YYYY-MM-DD o vacío", "sender_bank": "Banco emisor o vacío", '
    '"destination_bank": "Uno de: Banfanb, Bancamiga, BNC, Punto de Venta, Zelle, Binance USDT, Mercantil Panamá, Zinli, PayPal, Cashea o vacío", '
    '"reference": "Número de referencia o confirmación sin espacios", '
    '"amount_original": 0.0, "currency_original": "VES o USD", '
    '"confidence": "high|medium|low", "notes": "breve observación si algún dato está borroso"}. '
    "Nunca inventes datos que no sean legibles en la imagen."
)


def extract_payment_capture_with_ai(
    provider: str,
    model: str,
    api_key: str,
    mime_type: str,
    base64_data: str,
) -> dict:
    """Llama a OpenAI, Gemini o Anthropic con la imagen en base64 y devuelve los campos extraídos."""
    prov = (provider or "").strip().lower()
    clean_key = (api_key or "").strip()
    if not clean_key:
        raise ValueError("No hay API Key de IA configurada en Configuración Cima VE.")

    clean_mime = (mime_type or "image/png").strip().lower()
    if clean_mime not in ("image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"):
        raise ValueError("La lectura con IA solo soporta imágenes (PNG, JPG, WEBP). Para PDF ingresa los datos manualmente.")
    if clean_mime == "image/jpg":
        clean_mime = "image/jpeg"

    if prov == "openai":
        url = "https://api.openai.com/v1/chat/completions"
        payload = {
            "model": model or "gpt-4o-mini",
            "temperature": 0,
            "max_tokens": 350,
            "messages": [
                {"role": "system", "content": OCR_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Extrae fecha, banco emisor, banco destino, referencia, monto y moneda de este comprobante."},
                        {"type": "image_url", "image_url": {"url": f"data:{clean_mime};base64,{base64_data}"}},
                    ],
                },
            ],
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {clean_key}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=28) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
        return parse_capture_ocr_response(text)

    if prov == "gemini":
        gem_model = (model or "gemini-2.0-flash").strip()
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{gem_model}:generateContent?key={clean_key}"
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": OCR_SYSTEM_PROMPT + "\nExtrae los datos de este comprobante."},
                        {"inline_data": {"mime_type": clean_mime, "data": base64_data}},
                    ],
                }
            ],
            "generationConfig": {"temperature": 0, "maxOutputTokens": 400},
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=28) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        parts = ((((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or [])
        text = "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
        return parse_capture_ocr_response(text)

    if prov == "anthropic":
        url = "https://api.anthropic.com/v1/messages"
        payload = {
            "model": model or "claude-3-5-haiku-latest",
            "max_tokens": 350,
            "system": OCR_SYSTEM_PROMPT,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image", "source": {"type": "base64", "media_type": clean_mime, "data": base64_data}},
                        {"type": "text", "text": "Extrae los datos de este comprobante en JSON."},
                    ],
                }
            ],
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "x-api-key": clean_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=28) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        blocks = data.get("content") or []
        text = "\n".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        return parse_capture_ocr_response(text)

    raise ValueError(f"Proveedor de IA no soportado para lectura de comprobantes: {provider}")


def summarize_reconciliation_receipts(receipts: list[dict]) -> dict:
    """Agrupa ingresos por Banco Receptor, detecta referencias duplicadas y calcula subtotales en USD y VES."""
    ref_counts: dict[str, int] = {}
    active_receipts: list[dict] = []
    for r in receipts or []:
        if (r.get("status") or "Activo") == "Anulado":
            continue
        item = dict(r)
        bank = normalize_destination_bank(item.get("destination_bank") or "", item.get("payment_method") or "") or "Sin banco asignado"
        item["destination_bank"] = bank
        ref_clean = re.sub(r"\s+", "", str(item.get("reference") or "").strip()).lower()
        item["_ref_norm"] = ref_clean
        is_cash = is_cash_payment_method(item.get("payment_method") or "") or bank in ("Efectivo USD", "Efectivo Bs")
        if ref_clean and not is_cash:
            ref_counts[ref_clean] = ref_counts.get(ref_clean, 0) + 1
        active_receipts.append(item)

    bank_order = {b: idx for idx, b in enumerate(DESTINATION_BANKS)}
    by_bank_map: dict[str, dict] = {}
    total_usd = 0.0
    total_ves = 0.0
    reconciled_count = 0
    duplicate_count = 0

    for item in active_receipts:
        ref_norm = item.pop("_ref_norm", "")
        dup_cnt = ref_counts.get(ref_norm, 0) if ref_norm else 0
        is_dup = dup_cnt > 1
        item["is_duplicate_reference"] = is_dup
        item["duplicate_count"] = dup_cnt
        if is_dup:
            duplicate_count += 1

        amt_usd = round(float(item.get("amount_usd") or 0.0), 2)
        amt_orig = round(float(item.get("amount_original") or 0.0), 2)
        curr_orig = (item.get("currency_original") or "USD").strip().upper()
        is_rec = bool(int(item.get("reconciled") or 0))
        if is_rec:
            reconciled_count += 1

        bank = item["destination_bank"]
        bucket = by_bank_map.setdefault(
            bank,
            {
                "destination_bank": bank,
                "count": 0,
                "reconciled_count": 0,
                "pending_count": 0,
                "duplicate_count": 0,
                "total_usd": 0.0,
                "total_ves": 0.0,
                "receipts": [],
            },
        )
        bucket["count"] += 1
        if is_rec:
            bucket["reconciled_count"] += 1
        else:
            bucket["pending_count"] += 1
        if is_dup:
            bucket["duplicate_count"] += 1
        bucket["total_usd"] += amt_usd
        total_usd += amt_usd
        if curr_orig == "VES" and amt_orig > 0:
            bucket["total_ves"] += amt_orig
            total_ves += amt_orig
        bucket["receipts"].append(item)

    by_bank = []
    for bucket in by_bank_map.values():
        bucket["total_usd"] = round(bucket["total_usd"], 2)
        bucket["total_ves"] = round(bucket["total_ves"], 2)
        bucket["receipts"].sort(
            key=lambda x: (str(x.get("receipt_date") or ""), str(x.get("registered_at") or ""), str(x.get("name") or "")),
            reverse=True,
        )
        by_bank.append(bucket)
    by_bank.sort(key=lambda b: (bank_order.get(b["destination_bank"], 999), b["destination_bank"].lower()))

    return {
        "totals": {
            "total_count": len(active_receipts),
            "reconciled_count": reconciled_count,
            "pending_count": max(len(active_receipts) - reconciled_count, 0),
            "duplicate_count": duplicate_count,
            "total_usd": round(total_usd, 2),
            "total_ves": round(total_ves, 2),
            "banks_count": len(by_bank),
        },
        "by_bank": by_bank,
        "receipts": active_receipts,
    }


def build_reconciliation_pdf_html(
    summary: dict,
    *,
    date_from: str = "",
    date_to: str = "",
    date_basis: str = "receipt_date",
) -> str:
    """Genera la Hoja de Conciliación Bancaria Semanal imprimible/PDF agrupada por banco receptor."""
    esc = html.escape
    t = summary.get("totals") or {}
    basis_label = "Fecha real del pago (capture)" if date_basis == "receipt_date" else "Fecha de registro en sistema"
    range_label = f"{esc(date_from or 'Inicio')} → {esc(date_to or 'Hoy')}"

    bank_sections = []
    for b in summary.get("by_bank") or []:
        rows_html = []
        for r in b.get("receipts") or []:
            curr = (r.get("currency_original") or "USD").upper()
            orig_amt = float(r.get("amount_original") or 0.0)
            usd_amt = float(r.get("amount_usd") or 0.0)
            amt_cell = (
                f"<strong>Bs. {orig_amt:,.2f}</strong><br><span style='color:#64748b;font-size:10px;'>(${usd_amt:,.2f})</span>"
                if curr == "VES" and orig_amt > 0
                else f"<strong>${usd_amt:,.2f}</strong>"
            )
            chk = "☑" if int(r.get("reconciled") or 0) else "☐"
            dup_tag = " <strong style='color:#dc2626;'>[DUP]</strong>" if r.get("is_duplicate_reference") else ""
            reg_str = str(r.get("registered_at") or "")[:16]
            rows_html.append(
                f"<tr>"
                f"<td style='text-align:center;font-size:14px;'>{chk}</td>"
                f"<td>{esc(str(r.get('receipt_date') or ''))}<br><span style='color:#64748b;font-size:10px;'>Reg: {esc(reg_str)}</span></td>"
                f"<td><strong>{esc(str(r.get('reference') or '—'))}</strong>{dup_tag}<br><span style='color:#64748b;font-size:10px;'>{esc(str(r.get('sender_bank') or r.get('payment_method') or ''))}</span></td>"
                f"<td style='text-align:right;'>{amt_cell}</td>"
                f"<td>{esc(str(r.get('customer_name') or r.get('customer') or ''))}<br><span style='color:#64748b;font-size:10px;'>Vend: {esc(str(r.get('seller_name') or r.get('seller_user') or ''))}</span></td>"
                f"<td style='font-size:10px;'>{esc(str(r.get('delivery_notes_summary') or ''))}</td>"
                f"</tr>"
            )
        ves_sub = f" · <strong>Bs. {float(b.get('total_ves') or 0):,.2f}</strong>" if float(b.get("total_ves") or 0) > 0 else ""
        bank_sections.append(
            f"<div style='margin-top:18px;page-break-inside:avoid;'>"
            f"<div style='background:#1c2532;color:#fff;padding:8px 12px;border-radius:6px 6px 0 0;font-size:13px;font-weight:700;'>"
            f"{esc(b['destination_bank'])} — {b['count']} operación(es) · Total: ${float(b.get('total_usd') or 0):,.2f}{ves_sub} "
            f"(Conciliadas: {b['reconciled_count']} / Pendientes: {b['pending_count']})"
            f"</div>"
            f"<table style='width:100%;border-collapse:collapse;font-size:11px;'>"
            f"<thead><tr style='background:#f1f5f9;'>"
            f"<th style='border:1px solid #cbd5e1;padding:5px;width:28px;'>OK</th>"
            f"<th style='border:1px solid #cbd5e1;padding:5px;text-align:left;'>Fecha Pago / Registro</th>"
            f"<th style='border:1px solid #cbd5e1;padding:5px;text-align:left;'>Referencia / Emisor</th>"
            f"<th style='border:1px solid #cbd5e1;padding:5px;text-align:right;'>Monto</th>"
            f"<th style='border:1px solid #cbd5e1;padding:5px;text-align:left;'>Cliente / Vendedor</th>"
            f"<th style='border:1px solid #cbd5e1;padding:5px;text-align:left;'>Notas Cubiertas</th>"
            f"</tr></thead><tbody>{''.join(rows_html)}</tbody></table></div>"
        )

    body_sections = "".join(bank_sections) or "<p style='color:#64748b;'>No hay operaciones en el rango seleccionado.</p>"
    return f"""<!DOCTYPE html>
<html lang="es">
<head><meta charset="utf-8"><title>Conciliación Bancaria Semanal — Cima Electronic</title></head>
<body style="font-family:Arial,sans-serif;color:#1e293b;margin:16px;">
  <div style="border-bottom:3px solid #06c686;padding-bottom:10px;margin-bottom:14px;">
    <h2 style="margin:0;color:#1c2532;">CIMA ELECTRONIC VE — Hoja de Conciliación Bancaria</h2>
    <div style="font-size:12px;color:#475569;margin-top:4px;">
      <strong>Período:</strong> {range_label} ({esc(basis_label)}) ·
      <strong>Operaciones:</strong> {t.get('total_count', 0)} (Conciliadas: {t.get('reconciled_count', 0)} · Pendientes: {t.get('pending_count', 0)}) ·
      <strong>Total USD:</strong> ${float(t.get('total_usd') or 0):,.2f} ·
      <strong>Total Bs:</strong> Bs. {float(t.get('total_ves') or 0):,.2f}
    </div>
  </div>
  {body_sections}
</body>
</html>"""


def build_reconciliation_csv(receipts: list[dict]) -> str:
    """Exporta las operaciones de conciliación bancaria en CSV UTF-8 con BOM para Excel."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "ID Operacion",
        "Banco Receptor",
        "Banco Emisor",
        "Metodo",
        "Referencia",
        "Referencia Duplicada",
        "Fecha Pago (Capture)",
        "Fecha Registro",
        "Moneda Capture",
        "Monto Capture",
        "Equivalente USD",
        "Tasa Bs/USD",
        "Cliente",
        "Vendedor",
        "Notas de Entrega",
        "Verificado Vendedor",
        "Leido IA",
        "Conciliado Banco",
        "Conciliado Por",
        "URL Capture",
    ])
    for r in receipts or []:
        writer.writerow([
            r.get("name") or "",
            r.get("destination_bank") or "",
            r.get("sender_bank") or "",
            r.get("payment_method") or "",
            r.get("reference") or "",
            "SI" if r.get("is_duplicate_reference") else "NO",
            r.get("receipt_date") or "",
            r.get("registered_at") or "",
            r.get("currency_original") or "USD",
            r.get("amount_original") or 0,
            r.get("amount_usd") or 0,
            r.get("exchange_rate") or 0,
            r.get("customer_name") or r.get("customer") or "",
            r.get("seller_name") or r.get("seller_user") or "",
            r.get("delivery_notes_summary") or "",
            "SI" if int(r.get("seller_verified") or 0) else "NO",
            "SI" if int(r.get("ai_extracted") or 0) else "NO",
            "SI" if int(r.get("reconciled") or 0) else "NO",
            r.get("reconciled_by") or "",
            r.get("screenshot_url") or "",
        ])
    return "\ufeff" + buf.getvalue()
