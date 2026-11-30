from __future__ import annotations

import math
import re
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from html import escape as html_escape
from urllib.parse import urlparse


SHIPMENT_STATUSES = {
    "Borrador",
    "En tránsito",
    "Llegado a puerto",
    "En aduana",
    "En destino",
    "Incidente",
    "Cancelado",
}

VALID_CHARGE_TYPES = {"Flete", "Comisión interbancaria", "Aduana", "Seguro", "Otro"}
VALID_ALLOCATION_BASES = {"volume", "value", "quantity"}


def _number(value: object, label: str, *, allow_zero: bool = True) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} debe ser un número válido.") from exc
    if not math.isfinite(number) or number < 0 or (not allow_zero and number == 0):
        qualifier = "mayor a 0" if not allow_zero else "no negativo"
        raise ValueError(f"{label} debe ser {qualifier}.")
    return number


def validate_supplier_input(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Los datos del proveedor son inválidos.")

    name = str(payload.get("supplier_name") or "").strip()
    supplier_group = str(payload.get("supplier_group") or "").strip()
    country = str(payload.get("country") or "").strip()
    if not name:
        raise ValueError("El nombre del proveedor es obligatorio.")
    if not supplier_group:
        raise ValueError("Selecciona un grupo de proveedores.")
    if not country:
        raise ValueError("Selecciona el país del proveedor.")

    supplier_type = str(payload.get("supplier_type") or "Company").strip()
    if supplier_type not in {"Company", "Individual"}:
        raise ValueError("El tipo de proveedor no es válido.")

    email = str(payload.get("email") or "").strip()
    if email and ("@" not in email or len(email) > 140):
        raise ValueError("El correo del proveedor no es válido.")

    currency = str(payload.get("currency") or "USD").strip().upper()
    if len(currency) != 3 or not currency.isalpha():
        raise ValueError("La moneda debe ser un código ISO de tres letras.")

    return {
        "supplier_name": name,
        "supplier_group": supplier_group,
        "supplier_type": supplier_type,
        "country": country,
        "currency": currency,
        "email": email,
        "phone": str(payload.get("phone") or "").strip(),
        "payment_terms": str(payload.get("payment_terms") or "").strip(),
    }


def validate_purchase_order_items(items: list[dict], warehouse: str) -> list[dict]:
    if not isinstance(items, list) or not items:
        raise ValueError("Agrega al menos un producto a la compra.")
    if len(items) > 200:
        raise ValueError("Una orden no puede tener más de 200 líneas.")

    default_warehouse = str(warehouse or "").strip()
    normalized = []
    for index, row in enumerate(items, start=1):
        if not isinstance(row, dict):
            raise ValueError(f"La línea #{index} de la compra no es válida.")
        item_code = str(row.get("item_code") or "").strip()
        if not item_code:
            raise ValueError(f"Línea #{index}: falta el producto.")
        qty = _number(row.get("qty"), f"Cantidad de {item_code}", allow_zero=False)
        rate = _number(row.get("rate"), f"Costo unitario de {item_code}")
        line_warehouse = str(row.get("warehouse") or default_warehouse).strip()
        if not line_warehouse:
            raise ValueError(f"Selecciona el almacén destino de {item_code}.")
        normalized.append(
            {
                "item_code": item_code,
                "qty": qty,
                "rate": round(rate, 4),
                "warehouse": line_warehouse,
            }
        )
    return normalized


def validate_shipment_input(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Los datos del embarque son inválidos.")
    lines = payload.get("lines")
    if not isinstance(lines, list) or not lines:
        raise ValueError("Selecciona al menos una línea de compra para el embarque.")
    if len(lines) > 500:
        raise ValueError("Un embarque no puede tener más de 500 líneas.")

    status = str(payload.get("status") or "Borrador").strip()
    if status not in SHIPMENT_STATUSES:
        raise ValueError("El estado del embarque no es válido.")

    eta = str(payload.get("eta") or "").strip()
    if eta:
        try:
            date.fromisoformat(eta)
        except ValueError as exc:
            raise ValueError("La fecha estimada de llegada no es válida.") from exc

    carrier = str(payload.get("carrier") or "").strip()
    tracking_number = str(payload.get("tracking_number") or "").strip()
    tracking_unavailable_reason = str(payload.get("tracking_unavailable_reason") or "").strip()
    if status == "En tránsito" and not tracking_number and not tracking_unavailable_reason:
        raise ValueError("Para pasar a En tránsito indica el tracking o explica por qué el transportista no lo proporciona.")

    allocation_basis = str(payload.get("allocation_basis") or "volume").strip().lower()
    if allocation_basis not in VALID_ALLOCATION_BASES:
        raise ValueError("La base de reparto debe ser volumen, valor de compra o cantidad.")
    total_cbm = _number(payload.get("total_cbm", 0), "CBM total del flete")
    charges = payload.get("charges") or []
    if not isinstance(charges, list) or len(charges) > 100:
        raise ValueError("Los cargos del embarque no son válidos.")
    normalized_charges = []
    for index, charge in enumerate(charges, start=1):
        if not isinstance(charge, dict):
            raise ValueError(f"El cargo #{index} del embarque no es válido.")
        charge_type = str(charge.get("charge_type") or "Flete").strip()
        if charge_type not in VALID_CHARGE_TYPES:
            raise ValueError(f"El tipo del cargo #{index} no es válido.")
        charge_basis = str(charge.get("allocation_basis") or "").strip().lower()
        if charge_basis and charge_basis not in VALID_ALLOCATION_BASES:
            raise ValueError(f"La base de reparto del cargo #{index} no es válida.")
        currency = str(charge.get("currency") or "").strip().upper()
        if len(currency) != 3 or not currency.isalpha():
            raise ValueError(f"La moneda del cargo #{index} debe ser un código de tres letras.")
        normalized_charges.append(
            {
                "charge_type": charge_type,
                "allocation_basis": charge_basis,
                "description": str(charge.get("description") or "").strip(),
                "amount": _number(charge.get("amount"), f"Monto del cargo #{index}"),
                "currency": currency,
                "exchange_rate": _number(charge.get("exchange_rate", 1), f"Tasa del cargo #{index}", allow_zero=False),
                "expense_account": str(charge.get("expense_account") or "").strip(),
            }
        )

    normalized_lines = []
    for index, row in enumerate(lines, start=1):
        if not isinstance(row, dict):
            raise ValueError(f"La línea #{index} del embarque no es válida.")
        purchase_order_item = str(row.get("purchase_order_item") or "").strip()
        item_code = str(row.get("item_code") or "").strip()
        if not purchase_order_item or not item_code:
            raise ValueError(f"Línea #{index}: falta la referencia de la orden o el producto.")
        qty = _number(row.get("qty"), f"Cantidad de {item_code}", allow_zero=False)
        line_cbm = _number(row.get("cbm", 0), f"CBM de {item_code}")
        normalized_lines.append(
            {
                "purchase_order": str(row.get("purchase_order") or "").strip(),
                "purchase_order_item": purchase_order_item,
                "item_code": item_code,
                "qty": qty,
                "cbm": round(line_cbm, 6),
                "warehouse": str(row.get("warehouse") or "").strip(),
            }
        )

    return {
        "carrier": carrier,
        "tracking_number": tracking_number,
        "tracking_unavailable_reason": tracking_unavailable_reason,
        "eta": eta,
        "total_cbm": round(total_cbm, 6),
        "allocation_basis": allocation_basis,
        "charges": normalized_charges,
        "status": status,
        "notes": str(payload.get("notes") or "").strip(),
        "lines": normalized_lines,
    }


def validate_shipment_allocations(
    requested_lines: list[dict],
    purchase_items: dict[str, dict],
    existing_allocations: dict[str, list[dict]],
) -> list[dict]:
    """Validate requested quantities against ordered, received, and in-transit amounts."""
    requested_by_row: dict[str, float] = {}
    for line in requested_lines:
        row_id = line["purchase_order_item"]
        po_row = purchase_items.get(row_id)
        if not po_row:
            raise ValueError(f"La línea de orden {row_id} no existe o no está disponible.")
        item_code = str(po_row.get("item_code") or "")
        if line["item_code"] != item_code:
            raise ValueError(f"El producto no coincide con la línea de orden {row_id}.")
        expected_order = str(po_row.get("purchase_order") or "")
        if line.get("purchase_order") and line["purchase_order"] != expected_order:
            raise ValueError(f"La orden no coincide con la línea {row_id}.")
        expected_warehouse = str(po_row.get("warehouse") or "")
        if line.get("warehouse") and line["warehouse"] != expected_warehouse:
            raise ValueError(f"El almacén no coincide con la línea de orden {row_id}.")
        requested_by_row[row_id] = requested_by_row.get(row_id, 0.0) + float(line["qty"])

    for row_id, requested_qty in requested_by_row.items():
        po_row = purchase_items.get(row_id)
        item_code = str(po_row.get("item_code") or "")

        ordered_qty = float(po_row.get("qty") or 0)
        received_qty = float(po_row.get("received_qty") or 0)
        outstanding_allocated = 0.0
        for allocation in existing_allocations.get(row_id, []):
            allocation_qty = float(allocation.get("qty") or 0)
            allocation_received = float(allocation.get("received_qty") or 0)
            outstanding_allocated += max(allocation_qty - allocation_received, 0.0)

        available_qty = max(ordered_qty - received_qty - outstanding_allocated, 0.0)
        if requested_qty - available_qty > 0.0001:
            raise ValueError(
                f"La cantidad para {item_code} supera lo pendiente de embarcar "
                f"({available_qty:g} disponible, {requested_qty:g} solicitado)."
            )

    return requested_lines


def _decimal(value: object, label: str, *, allow_zero: bool = True) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{label} debe ser un número válido.") from exc
    if not number.is_finite() or number < 0 or (not allow_zero and number == 0):
        qualifier = "mayor a 0" if not allow_zero else "no negativo"
        raise ValueError(f"{label} debe ser {qualifier}.")
    return number


def _money(value: Decimal, precision: int) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP)


def allocate_freight(
    lines: list[dict],
    charges: list[dict],
    basis: str = "volume",
    receipt_quantities: dict[str, float] | None = None,
    precision: int = 2,
    base_currency: str = "",
    total_cbm: float = 0.0,
) -> dict:
    """Allocate freight and bank/import charges to shipment lines while preserving every cent and pending share."""
    if not isinstance(lines, list) or not lines:
        raise ValueError("El embarque debe tener líneas para estimar el flete.")
    if not isinstance(charges, list):
        raise ValueError("Los cargos de flete no tienen un formato válido.")
    if precision < 0 or precision > 6:
        raise ValueError("La precisión monetaria debe estar entre 0 y 6.")

    normalized_lines = []
    seen_ids = set()
    volume_units = set()
    all_volumes_comparable = True
    for index, line in enumerate(lines, start=1):
        if not isinstance(line, dict):
            raise ValueError(f"La línea #{index} del embarque no es válida.")
        line_id = str(line.get("line_id") or line.get("shipment_line") or line.get("purchase_order_item") or "").strip()
        if not line_id or line_id in seen_ids:
            raise ValueError("Cada línea del embarque debe tener una referencia única.")
        seen_ids.add(line_id)
        item_code = str(line.get("item_code") or "").strip()
        if not item_code:
            raise ValueError(f"La línea {line_id} no tiene un artículo.")
        qty = _decimal(line.get("qty"), f"Cantidad de {item_code}", allow_zero=False)
        unit_cost = _decimal(
            line.get("unit_cost_base", line.get("base_rate", line.get("rate", 0))),
            f"Costo base de {item_code}",
        )
        explicit_cbm = _decimal(line.get("cbm", line.get("line_cbm", 0)), f"CBM de {item_code}")
        if explicit_cbm > 0:
            total_volume = explicit_cbm
            volume = explicit_cbm / qty
            volume_unit = "CBM"
            volume_units.add(volume_unit)
        else:
            volume = _decimal(line.get("unit_volume", line.get("volume", 0)), f"Volumen de {item_code}")
            volume_unit = str(line.get("volume_uom") or line.get("volume_unit") or "").strip()
            total_volume = qty * volume
            if volume <= 0 or not volume_unit:
                all_volumes_comparable = False
            else:
                volume_units.add(volume_unit)
        normalized_lines.append(
            {
                "line_id": line_id,
                "item_code": item_code,
                "qty": qty,
                "unit_cost_base": unit_cost,
                "unit_volume": volume,
                "total_volume": total_volume,
                "explicit_cbm": explicit_cbm,
                "volume_uom": volume_unit,
                "already_received_qty": _decimal(line.get("already_received_qty", 0), f"Cantidad recibida de {item_code}"),
            }
        )

    all_volumes_comparable = all_volumes_comparable and len(volume_units) == 1
    requested_basis = str(basis or "volume").strip().lower()
    if requested_basis not in VALID_ALLOCATION_BASES:
        raise ValueError("La base de reparto debe ser volumen, valor de compra o cantidad.")
    warnings = []
    effective_basis = requested_basis
    if requested_basis == "volume" and not all_volumes_comparable:
        effective_basis = "value"
        warnings.append("Faltan volúmenes comparables (CBM) por producto; se usó el valor de compra como base de reparto.")

    vol_weights = [line["total_volume"] for line in normalized_lines]
    val_weights = [line["qty"] * line["unit_cost_base"] for line in normalized_lines]
    qty_weights = [line["qty"] for line in normalized_lines]

    def _resolve_charge_weights(charge_basis: str) -> tuple[str, list[Decimal], Decimal]:
        eff = charge_basis
        if eff == "volume" and not all_volumes_comparable:
            eff = "value"
            warnings.append("Faltan volúmenes comparables (CBM) por producto; se usó el valor de compra como base de reparto.")
        if eff == "volume":
            ws = vol_weights
        elif eff == "value":
            ws = val_weights
            if any(weight <= 0 for weight in ws):
                raise ValueError("No hay costos base comparables para repartir el flete por valor; elige reparto por cantidad.")
        else:
            ws = qty_weights
        wt = sum(ws, Decimal(0))
        if wt <= 0:
            raise ValueError("No existe una base válida para repartir el flete.")
        return eff, ws, wt

    if len(charges) > 100:
        raise ValueError("Un embarque no puede tener más de 100 cargos.")
    normalized_charges = []
    for index, charge in enumerate(charges, start=1):
        if not isinstance(charge, dict):
            raise ValueError(f"El cargo #{index} no es válido.")
        charge_type = str(charge.get("charge_type") or "Flete").strip()
        explicit_basis = str(charge.get("allocation_basis") or "").strip().lower()
        if explicit_basis and explicit_basis not in VALID_ALLOCATION_BASES:
            raise ValueError(f"La base de reparto del cargo #{index} no es válida.")
        if explicit_basis:
            c_req_basis = explicit_basis
        elif charge_type == "Comisión interbancaria":
            c_req_basis = "value"
        else:
            c_req_basis = requested_basis
        amount = _decimal(charge.get("amount"), f"Monto del cargo #{index}")
        exchange_rate = _decimal(charge.get("exchange_rate", 1), f"Tasa del cargo #{index}", allow_zero=False)
        normalized_charges.append(
            {
                "charge_type": charge_type,
                "allocation_basis_requested": c_req_basis,
                "description": str(charge.get("description") or charge_type or f"Cargo #{index}"),
                "amount": amount,
                "currency": str(charge.get("currency") or "").strip(),
                "exchange_rate": exchange_rate,
                "base_amount": _money(amount * exchange_rate, precision),
            }
        )

    received = receipt_quantities or {}
    receipt_by_line = {line["line_id"]: Decimal(0) for line in normalized_lines}
    cumulative_received_by_line = {line["line_id"]: Decimal(0) for line in normalized_lines}
    pending_by_line = {line["line_id"]: Decimal(0) for line in normalized_lines}
    line_freight: dict[str, Decimal] = {line["line_id"]: Decimal(0) for line in normalized_lines}
    line_shipping: dict[str, Decimal] = {line["line_id"]: Decimal(0) for line in normalized_lines}
    line_bank_fee: dict[str, Decimal] = {line["line_id"]: Decimal(0) for line in normalized_lines}
    line_other: dict[str, Decimal] = {line["line_id"]: Decimal(0) for line in normalized_lines}
    line_receipt: dict[str, Decimal] = {line["line_id"]: Decimal(0) for line in normalized_lines}
    line_cumulative_received: dict[str, Decimal] = {line["line_id"]: Decimal(0) for line in normalized_lines}
    line_pending: dict[str, Decimal] = {line["line_id"]: Decimal(0) for line in normalized_lines}
    charge_results = []
    rounding_adjustment = Decimal(0)
    receipt_quantities_by_line = {}
    for line in normalized_lines:
        line_id = line["line_id"]
        receipt_qty = _decimal(received.get(line_id, 0), f"Cantidad recibida de {line['item_code']}")
        if line["already_received_qty"] + receipt_qty > line["qty"]:
            raise ValueError(f"La cantidad recibida de {line['item_code']} supera lo asignado al embarque.")
        receipt_quantities_by_line[line_id] = receipt_qty

    for charge in normalized_charges:
        total = charge["base_amount"]
        charge_basis_applied, weights, weight_total = _resolve_charge_weights(charge["allocation_basis_requested"])
        allocations = []
        allocated_so_far = Decimal(0)
        charge_allocated = Decimal(0)
        charge_receipt = Decimal(0)
        charge_cumulative_received = Decimal(0)
        charge_pending = Decimal(0)
        for index, (line, weight) in enumerate(zip(normalized_lines, weights)):
            if index == len(normalized_lines) - 1:
                allocation = total - allocated_so_far
                rounding_adjustment += allocation - _money(total * weight / weight_total, precision)
            else:
                allocation = _money(total * weight / weight_total, precision)
                allocated_so_far += allocation
            line_id = line["line_id"]
            previous_qty = line["already_received_qty"]
            receipt_qty = receipt_quantities_by_line[line_id]
            cumulative_qty = previous_qty + receipt_qty
            if cumulative_qty > line["qty"]:
                raise ValueError(f"La cantidad recibida de {line['item_code']} supera lo asignado al embarque.")
            previous_share = _money(allocation * previous_qty / line["qty"], precision)
            cumulative_share = _money(allocation * cumulative_qty / line["qty"], precision)
            receipt_share = cumulative_share - previous_share
            pending_share = allocation - cumulative_share
            line_freight[line_id] += allocation
            if charge["charge_type"] == "Comisión interbancaria":
                line_bank_fee[line_id] += allocation
            elif charge["charge_type"] == "Flete":
                line_shipping[line_id] += allocation
            else:
                line_other[line_id] += allocation
            line_receipt[line_id] += receipt_share
            line_cumulative_received[line_id] += cumulative_share
            line_pending[line_id] += pending_share
            receipt_by_line[line_id] += receipt_share
            cumulative_received_by_line[line_id] += cumulative_share
            pending_by_line[line_id] += pending_share
            charge_allocated += allocation
            charge_receipt += receipt_share
            charge_cumulative_received += cumulative_share
            charge_pending += pending_share
            allocations.append(
                {
                    "line_id": line_id,
                    "allocated": float(allocation),
                    "received": float(receipt_share),
                    "cumulative_received": float(cumulative_share),
                    "pending": float(pending_share),
                }
            )
        charge_results.append(
            {
                **charge,
                "allocation_basis_applied": charge_basis_applied,
                "allocated_amount": float(charge_allocated),
                "received_amount": float(charge_receipt),
                "cumulative_received_amount": float(charge_cumulative_received),
                "pending_amount": float(charge_pending),
                "allocations": allocations,
            }
        )

    result_lines = []
    sum_line_cbm = Decimal(0)
    for line in normalized_lines:
        line_id = line["line_id"]
        receipt_qty = receipt_quantities_by_line[line_id]
        cumulative_qty = line["already_received_qty"] + receipt_qty
        freight = line_freight[line_id]
        shipping = line_shipping[line_id]
        bank_fee = line_bank_fee[line_id]
        other_ch = line_other[line_id]
        line_cbm_val = line["total_volume"] if line["volume_uom"].upper() == "CBM" else line["explicit_cbm"]
        sum_line_cbm += line_cbm_val
        if line["unit_cost_base"] <= 0:
            warnings.append(f"{line['item_code']} no tiene costo base confiable; se muestra solo la estimación de flete.")
        result_lines.append(
            {
                "line_id": line_id,
                "item_code": line["item_code"],
                "qty": float(line["qty"]),
                "line_cbm": float(line_cbm_val),
                "received_qty": float(cumulative_qty),
                "receipt_qty": float(receipt_qty),
                "unit_cost_base": float(line["unit_cost_base"]),
                "allocated_freight": float(freight),
                "allocated_shipping": float(shipping),
                "allocated_bank_fee": float(bank_fee),
                "allocated_other_charges": float(other_ch),
                "received_freight": float(line_receipt[line_id]),
                "cumulative_received_freight": float(line_cumulative_received[line_id]),
                "pending_freight": float(line_pending[line_id]),
                "unit_freight": float(_money(freight / line["qty"], precision)),
                "unit_shipping": float(_money(shipping / line["qty"], precision)),
                "unit_bank_fee": float(_money(bank_fee / line["qty"], precision)),
                "unit_other_charges": float(_money(other_ch / line["qty"], precision)),
                "unit_landed_cost_estimate": (
                    float(_money(line["unit_cost_base"] + freight / line["qty"], precision))
                    if line["unit_cost_base"] > 0 else None
                ),
            }
        )

    total_shipping_dec = sum(line_shipping.values(), Decimal(0))
    total_bank_fee_dec = sum(line_bank_fee.values(), Decimal(0))
    total_other_dec = sum(line_other.values(), Decimal(0))
    declared_cbm = _decimal(total_cbm or 0, "CBM total del flete")
    effective_cbm = declared_cbm if declared_cbm > 0 else sum_line_cbm
    cost_per_cbm = float(_money(total_shipping_dec / effective_cbm, precision)) if (effective_cbm > 0 and total_shipping_dec > 0) else None

    return {
        "basis_requested": requested_basis,
        "basis_applied": effective_basis,
        "currency": str(base_currency or ""),
        "total_cbm": float(effective_cbm),
        "cost_per_cbm": cost_per_cbm,
        "total_freight": float(sum((charge["base_amount"] for charge in normalized_charges), Decimal(0))),
        "total_shipping": float(total_shipping_dec),
        "total_bank_fee": float(total_bank_fee_dec),
        "total_other_charges": float(total_other_dec),
        "received_freight": float(sum(receipt_by_line.values(), Decimal(0))),
        "cumulative_received_freight": float(sum(cumulative_received_by_line.values(), Decimal(0))),
        "pending_freight": float(sum(pending_by_line.values(), Decimal(0))),
        "rounding_adjustment": float(rounding_adjustment),
        "warnings": list(dict.fromkeys(warnings)),
        "charges": charge_results,
        "lines": result_lines,
    }


def validate_receipt_request_id(value: object) -> str:
    request_id = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", request_id):
        raise ValueError("La referencia idempotente de la recepción no es válida.")
    return request_id


def shipment_event_needs_notification(event_type: str, notification_sent: object = False) -> bool:
    relevant_events = {
        "Embarque creado",
        "Seguimiento actualizado",
        "Recepción confirmada",
        "Recepción cancelada",
    }
    return str(event_type or "") in relevant_events and not bool(notification_sent)


def validate_receipt_lines(lines: list[dict], pending_by_line: dict[str, float]) -> list[dict]:
    if not isinstance(lines, list) or not lines:
        raise ValueError("Selecciona al menos una línea para recibir.")
    if len(lines) > 500:
        raise ValueError("Una recepción no puede tener más de 500 líneas.")
    seen = set()
    result = []
    for index, line in enumerate(lines, start=1):
        if not isinstance(line, dict):
            raise ValueError(f"La línea #{index} de recepción no es válida.")
        line_id = str(line.get("shipment_line") or "").strip()
        if not line_id or line_id in seen:
            raise ValueError("Cada línea de embarque debe recibirse una sola vez por operación.")
        seen.add(line_id)
        qty = _number(line.get("qty"), f"Cantidad de recepción en {line_id}", allow_zero=False)
        pending = float(pending_by_line.get(line_id, 0) or 0)
        if qty - pending > 0.0001:
            raise ValueError(f"La cantidad a recibir supera lo pendiente en la línea {line_id} ({pending:g} disponible).")
        result.append({"shipment_line": line_id, "qty": qty})
    return result


def build_products_in_transit_pdf_html(items: list[dict], generated_on: str = "") -> str:
    """Render only the explicitly shareable product fields for an on-demand PDF."""
    rows = []
    for item in items or []:
        code = str(item.get("item_code") or "").strip()
        name = str(item.get("item_name") or code).strip()
        try:
            qty = float(item.get("qty_pending") or 0)
        except (TypeError, ValueError):
            continue
        if not code or not name or not math.isfinite(qty) or qty <= 0:
            continue
        eta = str(item.get("eta") or "ETA no informada").strip()
        image_url = str(item.get("website_image") or "").strip()
        parsed_image_url = urlparse(image_url)
        safe_image = bool(
            (parsed_image_url.scheme in {"http", "https"} and parsed_image_url.netloc)
            or image_url.startswith("/files/")
        )
        image_cell = (
            f'<img src="{html_escape(image_url, quote=True)}" alt="{html_escape(name, quote=True)}">'
            if safe_image else '<div class="no-image">Imagen no publicada</div>'
        )
        rows.append(
            f"""<article class="product">
                <div class="photo">{image_cell}</div>
                <div class="details"><h2>{html_escape(name)}</h2>
                    <p class="reference">Referencia: {html_escape(code)}</p>
                    <p class="quantity">Unidades en camino: {qty:g}</p>
                    <p class="eta">Llegada estimada: {html_escape(eta)}</p>
                </div>
            </article>"""
        )
    product_html = "".join(rows) or '<p class="empty">No hay productos autorizados y pendientes de recepción.</p>'
    return f"""<!doctype html>
    <html><head><meta charset="utf-8"><style>
      body {{ font-family: Arial, sans-serif; color: #1c2532; margin: 24px; }}
      header {{ border-bottom: 3px solid #06c686; margin-bottom: 18px; padding-bottom: 12px; }}
      h1 {{ font-size: 22px; margin: 0 0 6px; }}
      .disclaimer {{ font-size: 11px; color: #5c6b73; }}
      .product {{ display: flex; gap: 18px; border-bottom: 1px solid #d9e6e5; padding: 14px 0; page-break-inside: avoid; }}
      .photo {{ width: 110px; height: 110px; display: flex; align-items: center; justify-content: center; background: #f4f8f8; }}
      .photo img {{ max-width: 100%; max-height: 100%; object-fit: contain; }}
      .no-image {{ color: #64748b; font-size: 10px; text-align: center; }}
      .details h2 {{ font-size: 16px; margin: 2px 0 8px; }}
      .details p {{ margin: 4px 0; font-size: 12px; }}
      .reference {{ color: #475569; }} .quantity {{ font-weight: bold; }}
      .eta {{ color: #0b6e68; }} .empty {{ color: #64748b; }}
      footer {{ margin-top: 20px; font-size: 9px; color: #64748b; }}
    </style></head><body>
      <header><h1>Productos en camino</h1>
        <p class="disclaimer">Información estimada de mercancía pendiente. La ETA no promete disponibilidad ni fecha de entrega; el producto se confirma disponible solo al recibirse en almacén.</p>
        <p class="disclaimer">Generado: {html_escape(str(generated_on or ""))}</p>
      </header>
      <main>{product_html}</main>
      <footer>Consulte con CIMA Electronic VE para confirmar existencia y disponibilidad.</footer>
    </body></html>"""