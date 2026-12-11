from __future__ import annotations

import html
import json


META_MARKER = "[CIMA_QTN_META:"


def encode_quotation_meta(meta: dict) -> str:
    payload = json.dumps(meta or {}, ensure_ascii=False, separators=(",", ":"))
    return f"{META_MARKER}{payload}]"


def decode_quotation_meta(text: str | None) -> tuple[str, dict]:
    raw = str(text or "")
    idx = raw.rfind(META_MARKER)
    if idx < 0:
        return raw.strip(), {}
    end = raw.find("]", idx)
    if end < 0:
        return raw.strip(), {}
    json_part = raw[idx + len(META_MARKER) : end]
    clean_text = (raw[:idx] + raw[end + 1 :]).strip(" |\n")
    try:
        parsed = json.loads(json_part)
        return clean_text, parsed if isinstance(parsed, dict) else {}
    except Exception:
        return clean_text, {}


def build_quotation_document_html(
    *,
    quotation_name: str,
    customer_info: dict,
    items: list[dict],
    transaction_date: str,
    valid_till: str,
    subtotal_usd: float,
    discount_amount_usd: float,
    discount_pct: float,
    grand_total_usd: float,
    bs_rate: float = 0.0,
    price_list: str = "",
    seller_name: str = "",
    notes: str = "",
    company_name: str = "CIMA ELECTRONIC VE",
    logo_url: str = "/assets/cima_ve/images/cima-logo-color.png",
) -> str:
    """Genera el documento HTML/PDF imprimible de una Cotización / Presupuesto (sin afectar inventario)."""
    esc = html.escape
    cust_name = esc(str(customer_info.get("customer_name") or customer_info.get("customer") or "Cliente"))
    cust_rif = esc(str(customer_info.get("rif_cedula") or "N/A"))
    cust_email = esc(str(customer_info.get("email") or "N/A"))
    cust_phone = esc(str(customer_info.get("phone") or "N/A"))
    cust_addr = esc(str(customer_info.get("address") or ""))

    sub_val = round(float(subtotal_usd or 0.0), 2)
    disc_val = round(float(discount_amount_usd or 0.0), 2)
    disc_pct_val = round(float(discount_pct or 0.0), 2)
    tot_val = round(float(grand_total_usd or 0.0), 2)
    rate_val = float(bs_rate or 0.0)
    tot_bs = round(tot_val * rate_val, 2) if rate_val > 0 else 0.0

    rows_html = []
    item_savings_total = 0.0
    for idx, it in enumerate(items or [], start=1):
        code = esc(str(it.get("item_code") or ""))
        name = esc(str(it.get("item_name") or code))
        qty = float(it.get("qty") or 0.0)
        rate = float(it.get("rate") or 0.0)
        list_rate = float(it.get("price_list_rate") or 0.0)
        disc_pct_item = float(it.get("discount_percentage") or 0.0)
        amt = float(it.get("amount") or (qty * rate))
        if list_rate > rate + 0.005:
            item_savings_total += round((list_rate - rate) * qty, 2)
            pct_val = disc_pct_item if disc_pct_item > 0 else round(((list_rate - rate) / list_rate) * 100.0, 1)
            rate_cell = (
                f"<del style='color:#94a3b8;font-size:11px;'>${list_rate:,.2f}</del><br>"
                f"<strong>${rate:,.2f}</strong> "
                f"<span style='background:#fef3c7;color:#92400e;font-size:10px;padding:1px 4px;border-radius:4px;font-weight:700;'>-{pct_val:g}%</span>"
            )
        else:
            rate_cell = f"${rate:,.2f}"
        rows_html.append(
            f"<tr>"
            f"<td style='text-align:center;'>{idx}</td>"
            f"<td><code>{code}</code></td>"
            f"<td>{name}</td>"
            f"<td style='text-align:right;'>{qty:g}</td>"
            f"<td style='text-align:right;'>{rate_cell}</td>"
            f"<td style='text-align:right;font-weight:700;'>${amt:,.2f}</td>"
            f"</tr>"
        )

    item_savings_row = (
        f"<div class='tot-row'><span>Ahorro promo en productos:</span>"
        f"<span style='color:#b45309;font-weight:700;'>-${item_savings_total:,.2f}</span></div>"
        if item_savings_total > 0.005
        else ""
    )
    disc_row = (
        item_savings_row
        + (
            f"<div class='tot-row'><span>Descuento adicional{f' ({disc_pct_val:g}%)' if disc_pct_val > 0 else ''}:</span>"
            f"<span style='color:#b45309;font-weight:700;'>-${disc_val:,.2f}</span></div>"
            if disc_val > 0.005
            else ""
        )
    )
    bs_row = (
        f"<div class='tot-row' style='color:#1d4ed8;'><span>Equivalente aprox. en Bs (Tasa {rate_val:,.2f}):</span>"
        f"<strong>Bs. {tot_bs:,.2f}</strong></div>"
        if tot_bs > 0
        else ""
    )
    notes_box = (
        f"<div class='notes-box'><strong>Observaciones:</strong> {esc(notes)}</div>"
        if (notes or "").strip()
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Cotización {esc(quotation_name)} — {cust_name}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ font-family: Arial, Helvetica, sans-serif; color: #1e293b; margin: 0; padding: 16px; background: #fff; }}
    .wrap {{ max-width: 820px; margin: 0 auto; }}
    .hdr {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 14px; border-bottom: 3px solid #06c686; padding-bottom: 12px; margin-bottom: 14px; flex-wrap: wrap; }}
    .hdr-brand {{ display: flex; align-items: center; gap: 12px; }}
    .hdr-logo {{ max-height: 48px; width: auto; }}
    .hdr h1 {{ margin: 0; font-size: 19px; color: #1c2532; }}
    .badge {{ display: inline-block; background: #fef3c7; color: #92400e; border: 1px solid #fcd34d; padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 700; margin-top: 4px; }}
    .meta {{ text-align: right; font-size: 12px; color: #334155; }}
    .meta div {{ margin-bottom: 2px; }}
    .client-box {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 6px 14px; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; padding: 12px; font-size: 12.5px; margin-bottom: 14px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; margin-bottom: 14px; }}
    th, td {{ border: 1px solid #cbd5e1; padding: 7px 8px; text-align: left; }}
    th {{ background: #1c2532; color: #fff; font-size: 12px; }}
    .totals {{ max-width: 340px; margin-left: auto; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; padding: 12px; font-size: 13px; }}
    .tot-row {{ display: flex; justify-content: space-between; gap: 10px; margin-bottom: 6px; }}
    .tot-grand {{ border-top: 2px solid #06c686; padding-top: 8px; margin-top: 6px; font-size: 16px; font-weight: 800; color: #065f46; }}
    .notes-box {{ margin-top: 12px; padding: 10px 12px; background: #f8fafc; border-left: 4px solid #0d9488; border-radius: 6px; font-size: 12.5px; }}
    .disclaimer {{ margin-top: 16px; padding: 10px 12px; background: #fffbeb; border: 1px solid #fde68a; color: #92400e; border-radius: 8px; font-size: 11.5px; }}
    @media print {{ body {{ padding: 0; }} }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="hdr">
      <div class="hdr-brand">
        <img src="{esc(logo_url)}" alt="{esc(company_name)}" class="hdr-logo" onerror="this.style.display='none'" />
        <div>
          <h1>{esc(company_name)}</h1>
          <div style="font-size:13px;font-weight:700;color:#0f766e;">COTIZACIÓN / PRESUPUESTO</div>
          <span class="badge">Presupuesto informativo — No descuenta inventario</span>
        </div>
      </div>
      <div class="meta">
        <div><strong>N° Cotización:</strong> {esc(quotation_name)}</div>
        <div><strong>Fecha emisión:</strong> {esc(transaction_date)}</div>
        <div><strong>Válida hasta:</strong> {esc(valid_till)}</div>
        {f"<div><strong>Lista de precios:</strong> {esc(price_list)}</div>" if price_list else ""}
        {f"<div><strong>Asesor:</strong> {esc(seller_name)}</div>" if seller_name else ""}
      </div>
    </div>

    <div class="client-box">
      <div><strong>Cliente:</strong> {cust_name}</div>
      <div><strong>RIF / Cédula:</strong> {cust_rif}</div>
      <div><strong>Correo:</strong> {cust_email}</div>
      <div><strong>Teléfono:</strong> {cust_phone}</div>
      {f"<div style='grid-column:1 / -1;'><strong>Dirección:</strong> {cust_addr}</div>" if cust_addr else ""}
    </div>

    <table>
      <thead>
        <tr>
          <th style="width:36px;text-align:center;">#</th>
          <th style="width:120px;">Código</th>
          <th>Producto</th>
          <th style="width:70px;text-align:right;">Cant.</th>
          <th style="width:95px;text-align:right;">Precio Unit.</th>
          <th style="width:105px;text-align:right;">Subtotal</th>
        </tr>
      </thead>
      <tbody>{"".join(rows_html) or "<tr><td colspan='6' style='text-align:center;'>Sin productos</td></tr>"}</tbody>
    </table>

    <div class="totals">
      <div class="tot-row"><span>Subtotal:</span><strong>${sub_val:,.2f}</strong></div>
      {disc_row}
      <div class="tot-row tot-grand"><span>TOTAL ESTIMADO (USD):</span><span>${tot_val:,.2f}</span></div>
      {bs_row}
    </div>

    {notes_box}

    <div class="disclaimer">
      <strong>Importante:</strong> Este documento es una cotización estimada y <strong>no reserva ni descuenta inventario</strong> hasta que el cliente confirme el pedido y se emita la Nota de Entrega correspondiente. Precios sujetos a disponibilidad al momento de confirmar.
    </div>
  </div>
</body>
</html>"""
