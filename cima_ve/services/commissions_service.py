from __future__ import annotations

import html
from datetime import date

from cima_ve.services.delivery_note_service import (
    allocate_amount_by_shares,
    compute_note_commission_currency_split,
    get_note_seller_shares,
    is_cash_payment_method,
    is_non_commission_channel,
    parse_payment_history,
)

PAYOUT_TYPE_SETTLEMENT = "Liquidación Semanal"
PAYOUT_TYPE_ADVANCE = "Avance"
VALID_PAYOUT_TYPES = (PAYOUT_TYPE_SETTLEMENT, PAYOUT_TYPE_ADVANCE)
VALID_PAYOUT_STATUSES = ("Pagada", "Anulada")
COMMISSION_OFFSET_METHOD = "Cruce con Comisiones"
ADVANCE_CATEGORIES = (
    "Almuerzo",
    "Pasaje / Transporte",
    "Adelanto de Comisión",
    "Préstamo Personal",
    "Otro",
)


def _to_iso_date(value: str | date | None) -> str:
    if isinstance(value, date):
        return value.isoformat()
    raw = str(value or "").strip()
    if not raw:
        return ""
    # Handles "YYYY-MM-DD HH:MM:SS" or "YYYY-MM-DD"
    part = raw.split(" ")[0].split("T")[0].strip()
    if len(part) == 10 and part[4] == "-" and part[7] == "-":
        return part
    return ""


def extract_note_paid_date(note: dict) -> str:
    """Devuelve la fecha real de cobro (YYYY-MM-DD) de una Nota de Entrega."""
    res_date = _to_iso_date(note.get("ve_ne_fecha_resolucion"))
    if res_date:
        return res_date
    hist = parse_payment_history(
        note.get("payment_history") if note.get("payment_history") is not None else note.get("ve_ne_historial_pagos")
    )
    if hist:
        dates = [_to_iso_date(h.get("paid_at")) for h in hist if _to_iso_date(h.get("paid_at"))]
        if dates:
            return max(dates)
    return _to_iso_date(note.get("posting_date"))


def note_has_client_proof(note: dict) -> bool:
    """True si la nota tiene capture adjunto de pago del cliente o fue cobrada en efectivo."""
    if (note.get("ve_ne_comprobante_url") or "").strip():
        return True
    hist = parse_payment_history(
        note.get("payment_history") if note.get("payment_history") is not None else note.get("ve_ne_historial_pagos")
    )
    if any((h.get("screenshot_url") or "").strip() for h in hist):
        return True
    method = (note.get("ve_ne_metodo_pago") or "").strip()
    if method and is_cash_payment_method(method):
        return True
    if hist and all(is_cash_payment_method(h.get("method") or "") for h in hist if (h.get("method") or "").strip()):
        return True
    return False


def _in_date_range(iso_date: str, from_date: str = "", to_date: str = "") -> bool:
    if not from_date and not to_date:
        return True
    if not iso_date:
        return False
    if from_date and iso_date < from_date:
        return False
    if to_date and iso_date > to_date:
        return False
    return True


def _is_note_settled_for_seller(
    dn_name: str,
    seller_user: str,
    settled_plain: set[str],
    settled_pairs: set[tuple[str, str]],
) -> bool:
    if dn_name in settled_plain:
        return True
    return (dn_name, (seller_user or "").strip().lower()) in settled_pairs


def classify_commission_notes(
    notes: list[dict],
    settled_dn_names: set[str] | set[tuple[str, str]] | list,
    open_advances: list[dict] | None = None,
    *,
    from_date: str = "",
    to_date: str = "",
    include_prior_unsettled: bool = True,
    fallback_bs_rate: float = 0.0,
    bcv_rate: float = 0.0,
    seller_filter: str = "",
) -> dict:
    """Clasifica Notas de Entrega activas en:
    - payable_by_seller: notas Pagadas al 100% cuya comisión aún no ha sido liquidada al vendedor.
    - future_by_seller: notas Pendientes o en Pago Parcial (comisión futura + tope sugerido para avance).
    Soporta ventas compartidas entre 2 vendedores liquidando cada parte independientemente.
    """
    settled_plain: set[str] = set()
    settled_pairs: set[tuple[str, str]] = set()
    for entry in settled_dn_names or []:
        if isinstance(entry, (tuple, list)) and len(entry) >= 2:
            dn_k = str(entry[0] or "").strip()
            s_k = str(entry[1] or "").strip().lower()
            if dn_k and s_k:
                settled_pairs.add((dn_k, s_k))
        else:
            dn_k = str(entry or "").strip()
            if dn_k:
                settled_plain.add(dn_k)

    clean_from = _to_iso_date(from_date)
    clean_to = _to_iso_date(to_date)
    clean_seller_filter = (seller_filter or "").strip().lower()

    advances_by_seller: dict[str, list[dict]] = {}
    for adv in open_advances or []:
        if (adv.get("status") or "Pagada") != "Pagada":
            continue
        rem = round(float(adv.get("advance_remaining_usd") or 0.0), 2)
        if rem <= 0.009:
            continue
        s_key = str(adv.get("seller_user") or "").strip().lower()
        if s_key:
            advances_by_seller.setdefault(s_key, []).append(adv)

    payable_sellers: dict[str, dict] = {}
    future_sellers: dict[str, dict] = {}
    payable_notes_all: list[dict] = []
    future_notes_all: list[dict] = []

    for n in notes or []:
        estado = (n.get("ve_ne_estado") or "").strip()
        if (
            estado == "Cancelada"
            or int(n.get("docstatus") or 0) == 2
            or n.get("commission_excluded")
            or is_non_commission_channel(
                n.get("ve_ne_origen"),
                n.get("canal_venta"),
                n.get("commission_option") or n.get("ve_ne_comision_opcion"),
            )
        ):
            continue

        comm_total = round(float(n.get("commission_amount") or n.get("ve_ne_comision_monto") or 0.0), 2)
        if comm_total <= 0:
            continue

        dn_name = str(n.get("name") or "").strip()
        shares = get_note_seller_shares(n)
        split = compute_note_commission_currency_split(n, fallback_bs_rate=fallback_bs_rate)
        paid_date = extract_note_paid_date(n)
        has_proof = note_has_client_proof(n)
        total_to_pay = round(float(n.get("total_to_pay") or n.get("ve_ne_monto_total") or n.get("grand_total") or n.get("amount") or 0.0), 2)
        paid_amount = round(float(n.get("paid_amount") if n.get("paid_amount") is not None else (n.get("ve_ne_monto_pagado") or 0.0)), 2)
        remaining_amount = round(float(n.get("remaining_amount") if n.get("remaining_amount") is not None else max(total_to_pay - paid_amount, 0.0)), 2)

        sale_base = round(float(n.get("net_total") or n.get("amount") or total_to_pay), 2)
        bcv_bs_total = round(split["commission_bs_usd_equiv"] * bcv_rate, 2) if bcv_rate > 0 else split["commission_bs"]

        sale_parts = allocate_amount_by_shares(sale_base, shares)
        comm_parts = allocate_amount_by_shares(comm_total, shares)
        usd_parts = allocate_amount_by_shares(split["commission_usd"], shares)
        bs_eq_parts = allocate_amount_by_shares(split["commission_bs_usd_equiv"], shares)
        bs_amt_parts = allocate_amount_by_shares(bcv_bs_total, shares)
        ratio_paid = min(max(paid_amount / total_to_pay, 0.0), 1.0) if total_to_pay > 0 else 0.0
        prop_comm_total = round(comm_total * ratio_paid, 2) if estado == "Pago Parcial" and paid_amount > 0 else 0.0
        prop_comm_parts = allocate_amount_by_shares(prop_comm_total, shares)

        for idx, sh in enumerate(shares):
            seller_user = sh["seller_user"]
            seller_name = sh["seller_name"]
            s_key = seller_user.lower()
            if clean_seller_filter and s_key != clean_seller_filter:
                continue

            sh_comm_total = comm_parts[idx]
            if sh_comm_total <= 0:
                continue
            sh_usd_part = usd_parts[idx]
            sh_bs_eq = bs_eq_parts[idx]
            sh_bs_amt = bs_amt_parts[idx]
            sh_sale_amt = sale_parts[idx]
            sh_prop_comm = prop_comm_parts[idx]

            if estado == "Pagada":
                if _is_note_settled_for_seller(dn_name, seller_user, settled_plain, settled_pairs):
                    continue
                in_period = _in_date_range(paid_date, clean_from, clean_to)
                is_prior = bool(clean_from and paid_date and paid_date < clean_from)
                if not in_period:
                    if not (include_prior_unsettled and is_prior):
                        continue

                row = {
                    "delivery_note": dn_name,
                    "customer": n.get("customer") or "",
                    "customer_name": n.get("customer_name") or n.get("customer") or "",
                    "posting_date": _to_iso_date(n.get("posting_date")),
                    "paid_date": paid_date,
                    "in_selected_period": in_period,
                    "is_prior_unsettled": is_prior,
                    "seller_user": seller_user,
                    "seller_name": seller_name,
                    "is_shared_sale": bool(sh["is_shared"]),
                    "share_pct": sh["share_pct"],
                    "partner_seller_name": sh["partner_name"],
                    "sale_amount_usd": sh_sale_amt,
                    "commission_option": n.get("commission_option") or n.get("ve_ne_comision_opcion") or "",
                    "commission_pct": float(n.get("commission_pct") or n.get("ve_ne_comision_pct") or 0.0),
                    "commission_usd_total": sh_comm_total,
                    "commission_usd_part": sh_usd_part,
                    "commission_bs_usd_equiv": sh_bs_eq,
                    "commission_bs_amount": sh_bs_amt,
                    "commission_bs_bcv_amount": sh_bs_amt,
                    "payment_method": n.get("ve_ne_metodo_pago") or "",
                    "has_client_proof": has_proof,
                    "client_proof_url": (n.get("ve_ne_comprobante_url") or "").strip(),
                }
                payable_notes_all.append(row)
                bucket = payable_sellers.setdefault(
                    s_key,
                    {
                        "seller_user": seller_user,
                        "seller_name": seller_name,
                        "notes": [],
                        "notes_count": 0,
                        "missing_proof_count": 0,
                        "sales_total_usd": 0.0,
                        "gross_commission_usd": 0.0,
                        "commission_usd_part": 0.0,
                        "commission_bs_usd_equiv": 0.0,
                        "commission_bs_amount": 0.0,
                        "commission_bs_bcv_amount": 0.0,
                        "open_advances_usd": 0.0,
                        "suggested_net_usd": 0.0,
                    },
                )
                bucket["notes"].append(row)
                bucket["notes_count"] += 1
                if not has_proof:
                    bucket["missing_proof_count"] += 1
                bucket["sales_total_usd"] += sh_sale_amt
                bucket["gross_commission_usd"] += sh_comm_total
                bucket["commission_usd_part"] += sh_usd_part
                bucket["commission_bs_usd_equiv"] += sh_bs_eq
                bucket["commission_bs_amount"] += sh_bs_amt
                bucket["commission_bs_bcv_amount"] += sh_bs_amt
            else:
                row = {
                    "delivery_note": dn_name,
                    "customer": n.get("customer") or "",
                    "customer_name": n.get("customer_name") or n.get("customer") or "",
                    "posting_date": _to_iso_date(n.get("posting_date")),
                    "due_date": _to_iso_date(n.get("ve_ne_fecha_vencimiento")),
                    "estado": estado,
                    "seller_user": seller_user,
                    "seller_name": seller_name,
                    "is_shared_sale": bool(sh["is_shared"]),
                    "share_pct": sh["share_pct"],
                    "partner_seller_name": sh["partner_name"],
                    "total_to_pay_usd": total_to_pay,
                    "client_paid_usd": paid_amount,
                    "client_remaining_usd": remaining_amount,
                    "commission_option": n.get("commission_option") or n.get("ve_ne_comision_opcion") or "",
                    "commission_usd_total": sh_comm_total,
                    "proportional_partial_commission_usd": sh_prop_comm,
                }
                future_notes_all.append(row)
                fb = future_sellers.setdefault(
                    s_key,
                    {
                        "seller_user": seller_user,
                        "seller_name": seller_name,
                        "notes": [],
                        "notes_count": 0,
                        "partial_notes_count": 0,
                        "client_paid_partial_usd": 0.0,
                        "client_remaining_usd": 0.0,
                        "future_commission_usd": 0.0,
                        "partial_advance_ceiling_usd": 0.0,
                        "open_advances_usd": 0.0,
                    },
                )
                fb["notes"].append(row)
                fb["notes_count"] += 1
                if estado == "Pago Parcial":
                    fb["partial_notes_count"] += 1
                    fb["client_paid_partial_usd"] += paid_amount
                    fb["partial_advance_ceiling_usd"] += sh_prop_comm
                fb["client_remaining_usd"] += remaining_amount
                fb["future_commission_usd"] += sh_comm_total

    # Attach open advances to sellers (even if a seller has no payable notes yet, attach to future or keep in open_advances)
    payable_list = []
    for s_key, b in payable_sellers.items():
        open_adv = round(sum(float(a.get("advance_remaining_usd") or 0.0) for a in advances_by_seller.get(s_key, [])), 2)
        b["sales_total_usd"] = round(b["sales_total_usd"], 2)
        b["gross_commission_usd"] = round(b["gross_commission_usd"], 2)
        b["commission_usd_part"] = round(b["commission_usd_part"], 2)
        b["commission_bs_usd_equiv"] = round(b["commission_bs_usd_equiv"], 2)
        b["commission_bs_amount"] = round(b["commission_bs_amount"], 2)
        b["commission_bs_bcv_amount"] = round(b["commission_bs_bcv_amount"], 2)
        b["open_advances_usd"] = open_adv
        b["suggested_net_usd"] = round(max(b["gross_commission_usd"] - open_adv, 0.0), 2)
        b["notes"].sort(key=lambda r: (r["paid_date"], r["delivery_note"]))
        payable_list.append(b)
    payable_list.sort(key=lambda r: r["gross_commission_usd"], reverse=True)

    future_list = []
    for s_key, fb in future_sellers.items():
        open_adv = round(sum(float(a.get("advance_remaining_usd") or 0.0) for a in advances_by_seller.get(s_key, [])), 2)
        fb["client_paid_partial_usd"] = round(fb["client_paid_partial_usd"], 2)
        fb["client_remaining_usd"] = round(fb["client_remaining_usd"], 2)
        fb["future_commission_usd"] = round(fb["future_commission_usd"], 2)
        fb["partial_advance_ceiling_usd"] = round(fb["partial_advance_ceiling_usd"], 2)
        fb["open_advances_usd"] = open_adv
        fb["notes"].sort(key=lambda r: (r["posting_date"], r["delivery_note"]))
        future_list.append(fb)
    future_list.sort(key=lambda r: r["future_commission_usd"], reverse=True)

    total_open_advances = round(
        sum(
            float(a.get("advance_remaining_usd") or 0.0)
            for advs in advances_by_seller.values()
            for a in advs
        ),
        2,
    )

    return {
        "payable_by_seller": payable_list,
        "future_by_seller": future_list,
        "totals": {
            "payable_commission_usd": round(sum(b["gross_commission_usd"] for b in payable_list), 2),
            "payable_notes_count": len(payable_notes_all),
            "open_advances_usd": total_open_advances,
            "future_commission_usd": round(sum(fb["future_commission_usd"] for fb in future_list), 2),
            "future_notes_count": len(future_notes_all),
        },
    }


def compute_payout_settlement(
    selected_notes: list[dict],
    open_advances: list[dict],
    requested_advance_deduction: float | None = None,
    selected_internal_notes: list[dict] | None = None,
) -> dict:
    """Calcula la liquidación de comisiones, descuento FIFO de avances abiertos y cruce FIFO de compras internas al mayor."""
    if not selected_notes:
        raise ValueError("Debes seleccionar al menos una Nota de Entrega cobrada para liquidar.")

    gross = round(sum(float(n.get("commission_usd_total") or 0.0) for n in selected_notes), 2)
    if gross <= 0:
        raise ValueError("Las notas seleccionadas no tienen comisión positiva para liquidar.")

    usd_part = round(sum(float(n.get("commission_usd_part") or 0.0) for n in selected_notes), 2)
    bs_usd_equiv = round(sum(float(n.get("commission_bs_usd_equiv") or 0.0) for n in selected_notes), 2)
    bs_amount = round(sum(float(n.get("commission_bs_amount") or 0.0) for n in selected_notes), 2)

    valid_advances = [
        a for a in (open_advances or [])
        if (a.get("status") or "Pagada") == "Pagada" and float(a.get("advance_remaining_usd") or 0.0) > 0.009
    ]
    valid_advances.sort(key=lambda a: (str(a.get("payout_date") or ""), str(a.get("name") or "")))
    total_available_adv = round(sum(float(a.get("advance_remaining_usd") or 0.0) for a in valid_advances), 2)
    max_deductible = round(min(gross, total_available_adv), 2)

    if requested_advance_deduction is None:
        target_deduction = max_deductible
    else:
        req = round(float(requested_advance_deduction or 0.0), 2)
        if req < 0:
            raise ValueError("El monto de avance a descontar no puede ser negativo.")
        if req > max_deductible + 0.01:
            raise ValueError(
                f"No puedes descontar ${req:.2f} en avances; el máximo aplicable es ${max_deductible:.2f}."
            )
        target_deduction = min(req, max_deductible)

    deductions: list[dict] = []
    remaining_to_deduct = target_deduction
    for adv in valid_advances:
        if remaining_to_deduct <= 0.009:
            break
        avail = round(float(adv.get("advance_remaining_usd") or 0.0), 2)
        take = round(min(avail, remaining_to_deduct), 2)
        if take > 0:
            deductions.append(
                {
                    "advance_payout": adv["name"],
                    "deducted_amount_usd": take,
                    "new_remaining_usd": round(max(avail - take, 0.0), 2),
                }
            )
            remaining_to_deduct = round(max(remaining_to_deduct - take, 0.0), 2)

    total_deducted = round(sum(d["deducted_amount_usd"] for d in deductions), 2)
    remaining_comm_for_internal = round(max(gross - total_deducted, 0.0), 2)

    # Apply FIFO commission offset to selected pending internal purchase Delivery Notes
    internal_candidates = [
        n for n in (selected_internal_notes or [])
        if float(n.get("remaining_amount") or 0.0) > 0.009
    ]
    internal_candidates.sort(
        key=lambda n: (_to_iso_date(n.get("posting_date")), str(n.get("delivery_note") or n.get("name") or ""))
    )
    internal_deductions: list[dict] = []
    for inote in internal_candidates:
        if remaining_comm_for_internal <= 0.009:
            break
        rem_note = round(float(inote.get("remaining_amount") or 0.0), 2)
        apply_amt = round(min(rem_note, remaining_comm_for_internal), 2)
        if apply_amt > 0:
            internal_deductions.append(
                {
                    "delivery_note": str(inote.get("delivery_note") or inote.get("name") or "").strip(),
                    "posting_date": _to_iso_date(inote.get("posting_date")),
                    "customer": str(inote.get("customer") or "").strip(),
                    "note_total_usd": round(float(inote.get("total_to_pay") or inote.get("amount") or rem_note), 2),
                    "applied_amount_usd": apply_amt,
                }
            )
            remaining_comm_for_internal = round(max(remaining_comm_for_internal - apply_amt, 0.0), 2)

    internal_deducted_total = round(sum(d["applied_amount_usd"] for d in internal_deductions), 2)
    net_paid = round(max(gross - total_deducted - internal_deducted_total, 0.0), 2)

    return {
        "gross_commission_usd": gross,
        "advances_deducted_usd": total_deducted,
        "internal_purchases_deducted_usd": internal_deducted_total,
        "net_paid_usd": net_paid,
        "paid_usd_portion": usd_part,
        "paid_bs_usd_equiv": bs_usd_equiv,
        "paid_bs_amount": bs_amount,
        "deductions": deductions,
        "internal_deductions": internal_deductions,
    }


def build_staff_receivables_summary(
    staff_members: list[dict],
    open_advances: list[dict],
    internal_pending_by_customer: dict[str, list[dict]],
    payable_by_seller: list[dict],
) -> dict:
    """Construye la Cuenta por Cobrar Equipo combinando avances en efectivo (almuerzo/pasaje/adelantos)
    y notas de entrega internas pendientes al mayor, junto con la comisión disponible para cruzar.
    """
    adv_by_user: dict[str, list[dict]] = {}
    for adv in open_advances or []:
        if (adv.get("status") or "Pagada") != "Pagada":
            continue
        rem = round(float(adv.get("advance_remaining_usd") or 0.0), 2)
        if rem <= 0.009:
            continue
        ukey = str(adv.get("seller_user") or "").strip().lower()
        if ukey:
            adv_by_user.setdefault(ukey, []).append(adv)

    comm_by_user: dict[str, float] = {
        str(b.get("seller_user") or "").strip().lower(): round(float(b.get("gross_commission_usd") or 0.0), 2)
        for b in (payable_by_seller or [])
        if b.get("seller_user")
    }

    rows: list[dict] = []
    total_adv = 0.0
    total_int = 0.0

    for st in staff_members or []:
        user = str(st.get("user") or st.get("staff_user") or "").strip()
        if not user:
            continue
        ukey = user.lower()
        name = str(st.get("fullname") or st.get("staff_name") or user).strip()
        linked_cust = str(st.get("linked_customer") or "").strip()
        linked_cust_name = str(st.get("linked_customer_name") or linked_cust).strip()

        u_advs = adv_by_user.get(ukey, [])
        adv_total = round(sum(float(a.get("advance_remaining_usd") or 0.0) for a in u_advs), 2)
        by_cat: dict[str, float] = {}
        for a in u_advs:
            cat = (a.get("advance_category") or "Adelanto de Comisión").strip() or "Adelanto de Comisión"
            by_cat[cat] = round(by_cat.get(cat, 0.0) + float(a.get("advance_remaining_usd") or 0.0), 2)

        int_notes = list(internal_pending_by_customer.get(linked_cust, [])) if linked_cust else []
        int_notes.sort(key=lambda n: (_to_iso_date(n.get("posting_date")), str(n.get("delivery_note") or n.get("name") or "")))
        int_total = round(sum(float(n.get("remaining_amount") or 0.0) for n in int_notes), 2)

        debt_total = round(adv_total + int_total, 2)
        avail_comm = comm_by_user.get(ukey, 0.0)
        net_pos = round(avail_comm - debt_total, 2)

        total_adv += adv_total
        total_int += int_total
        rows.append(
            {
                "staff_user": user,
                "staff_name": name,
                "linked_customer": linked_cust,
                "linked_customer_name": linked_cust_name,
                "open_advances_usd": adv_total,
                "open_advances_count": len(u_advs),
                "advances_by_category": by_cat,
                "open_advances": u_advs,
                "internal_notes": int_notes,
                "internal_notes_count": len(int_notes),
                "internal_debt_usd": int_total,
                "total_debt_usd": debt_total,
                "available_commission_usd": avail_comm,
                "net_position_usd": net_pos,
            }
        )

    rows.sort(key=lambda r: (r["total_debt_usd"], r["available_commission_usd"], r["staff_name"].lower()), reverse=True)
    return {
        "rows": rows,
        "totals": {
            "total_open_advances_usd": round(total_adv, 2),
            "total_internal_debt_usd": round(total_int, 2),
            "total_staff_debt_usd": round(total_adv + total_int, 2),
        },
    }


def summarize_payout_history(payouts: list[dict], month_filter: str = "") -> dict:
    """Resume cuánto se ha pagado realmente a cada vendedor (en el mes filtrado y total)."""
    clean_month = (month_filter or "").strip()[:7]  # YYYY-MM
    by_seller: dict[str, dict] = {}
    total_month_cash_paid = 0.0

    for p in payouts or []:
        if (p.get("status") or "Pagada") != "Pagada":
            continue
        p_date = _to_iso_date(p.get("payout_date"))
        if clean_month and not p_date.startswith(clean_month):
            continue
        seller_user = str(p.get("seller_user") or "").strip()
        seller_name = str(p.get("seller_name") or seller_user).strip()
        key = seller_user.lower()
        b = by_seller.setdefault(
            key,
            {
                "seller_user": seller_user,
                "seller_name": seller_name,
                "settlements_count": 0,
                "advances_count": 0,
                "gross_liquidated_usd": 0.0,
                "advances_given_usd": 0.0,
                "advances_deducted_usd": 0.0,
                "total_cash_paid_usd": 0.0,
                "total_bs_paid": 0.0,
            },
        )
        net = round(float(p.get("net_paid_usd") or 0.0), 2)
        bs_amt = round(float(p.get("paid_bs_amount") or 0.0), 2)
        if p.get("payout_type") == PAYOUT_TYPE_ADVANCE:
            b["advances_count"] += 1
            b["advances_given_usd"] += net
        else:
            b["settlements_count"] += 1
            b["gross_liquidated_usd"] += round(float(p.get("gross_commission_usd") or 0.0), 2)
            b["advances_deducted_usd"] += round(float(p.get("advances_deducted_usd") or 0.0), 2)
        b["total_cash_paid_usd"] += net
        b["total_bs_paid"] += bs_amt
        total_month_cash_paid += net

    rows = []
    for b in by_seller.values():
        b["gross_liquidated_usd"] = round(b["gross_liquidated_usd"], 2)
        b["advances_given_usd"] = round(b["advances_given_usd"], 2)
        b["advances_deducted_usd"] = round(b["advances_deducted_usd"], 2)
        b["total_cash_paid_usd"] = round(b["total_cash_paid_usd"], 2)
        b["total_bs_paid"] = round(b["total_bs_paid"], 2)
        rows.append(b)
    rows.sort(key=lambda r: r["total_cash_paid_usd"], reverse=True)
    return {
        "month": clean_month,
        "total_cash_paid_usd": round(total_month_cash_paid, 2),
        "by_seller": rows,
    }


def resolve_commission_accounts(payment_method: str, accounts: list[dict]) -> dict:
    """Resuelve las cuentas contables de ERPNext (gasto, anticipo y banco/caja) de forma segura."""
    clean_accounts = [a for a in (accounts or []) if a.get("name")]
    expense_acc = next(
        (
            a["name"]
            for a in clean_accounts
            if (a.get("root_type") or "") == "Expense"
            and any(k in (a.get("account_name") or a["name"]).lower() for k in ("comis", "commiss"))
        ),
        "",
    )
    if not expense_acc:
        expense_acc = next(
            (
                a["name"]
                for a in clean_accounts
                if (a.get("root_type") or "") == "Expense"
                and any(k in (a.get("account_name") or a["name"]).lower() for k in ("salar", "nomin", "payroll"))
            ),
            "",
        )

    advance_acc = next(
        (
            a["name"]
            for a in clean_accounts
            if (a.get("root_type") or "") == "Asset"
            and any(k in (a.get("account_name") or a["name"]).lower() for k in ("antic", "advanc", "adelant"))
        ),
        "",
    ) or expense_acc

    pm_low = (payment_method or "").strip().lower()
    cash_bank = [a for a in clean_accounts if (a.get("account_type") or "") in ("Bank", "Cash")]

    def _find_by_keywords(*keywords: str) -> str:
        for a in cash_bank:
            nm = (a.get("account_name") or a["name"]).lower()
            if any(k in nm for k in keywords):
                return a["name"]
        return ""

    bank_acc = ""
    if "zelle" in pm_low:
        bank_acc = _find_by_keywords("zelle")
    elif "binance" in pm_low or "usdt" in pm_low:
        bank_acc = _find_by_keywords("binance", "usdt")
    elif any(k in pm_low for k in ("móvil", "movil", "transf", "punto", "cashea")):
        bank_acc = _find_by_keywords("banco nacional", "pago móvil", "pago movil", "banco")
    elif "efectivo" in pm_low and "bs" in pm_low:
        bank_acc = _find_by_keywords("efectivo bs", "caja efectivo bs")
    elif "efectivo" in pm_low or "contado" in pm_low or "cash" in pm_low:
        bank_acc = _find_by_keywords("efectivo usd", "caja efectivo usd", "efectivo")

    if not bank_acc and cash_bank:
        bank_acc = cash_bank[0]["name"]

    receivable_acc = next(
        (
            a["name"]
            for a in clean_accounts
            if (a.get("account_type") or "") == "Receivable"
            or (
                (a.get("root_type") or "") == "Asset"
                and any(k in (a.get("account_name") or a["name"]).lower() for k in ("por cobrar", "debtor", "deudor"))
            )
        ),
        "",
    ) or advance_acc

    return {
        "expense_account": expense_acc,
        "advance_account": advance_acc,
        "receivable_account": receivable_acc,
        "payment_account": bank_acc,
    }


def build_commission_receipt_html(payout: dict) -> str:
    """Genera un comprobante HTML imprimible/PDF de liquidación o avance de comisión para el vendedor."""
    esc = html.escape
    p_name = esc(str(payout.get("name") or ""))
    p_type = esc(str(payout.get("payout_type") or PAYOUT_TYPE_SETTLEMENT))
    adv_cat = esc(str(payout.get("advance_category") or "").strip())
    seller = esc(str(payout.get("seller_name") or payout.get("seller_user") or ""))
    p_date = esc(str(payout.get("payout_date") or ""))
    period = (
        f"{esc(str(payout.get('period_from') or ''))} → {esc(str(payout.get('period_to') or ''))}"
        if payout.get("period_from") or payout.get("period_to")
        else "—"
    )
    method = esc(str(payout.get("payment_method") or "—"))
    ref = esc(str(payout.get("reference") or "—"))
    gross = float(payout.get("gross_commission_usd") or 0.0)
    deducted = float(payout.get("advances_deducted_usd") or 0.0)
    int_deducted = float(payout.get("internal_purchases_deducted_usd") or 0.0)
    net = float(payout.get("net_paid_usd") or 0.0)
    bs_amt = float(payout.get("paid_bs_amount") or 0.0)
    usd_part_p = float(payout.get("paid_usd_portion") or 0.0)
    bs_usd_eq_p = float(payout.get("paid_bs_usd_equiv") or 0.0)
    ex_rate_p = float(payout.get("exchange_rate") or 0.0)

    items = payout.get("items") or []
    items_rows = "".join(
        f"<tr>"
        f"<td>{esc(str(it.get('delivery_note') or ''))}</td>"
        f"<td>{esc(str(it.get('customer_name') or ''))}</td>"
        f"<td>{esc(str(it.get('paid_date') or ''))}</td>"
        f"<td>{esc(str(it.get('commission_option') or ''))}</td>"
        f"<td style='text-align:right;'>${float(it.get('sale_amount_usd') or 0):.2f}</td>"
        f"<td style='text-align:right;font-weight:700;'>${float(it.get('commission_usd_total') or 0):.2f}</td>"
        f"</tr>"
        for it in items
    )
    items_section = (
        f"<h3 style='margin:16px 0 8px;font-size:14px;'>Ventas Cobradas 100% Incluidas ({len(items)})</h3>"
        f"<table style='width:100%;border-collapse:collapse;font-size:12px;'>"
        f"<thead><tr style='background:#f1f5f9;'>"
        f"<th style='border:1px solid #cbd5e1;padding:6px;text-align:left;'>Nota</th>"
        f"<th style='border:1px solid #cbd5e1;padding:6px;text-align:left;'>Cliente</th>"
        f"<th style='border:1px solid #cbd5e1;padding:6px;text-align:left;'>Fecha Cobro</th>"
        f"<th style='border:1px solid #cbd5e1;padding:6px;text-align:left;'>Modalidad</th>"
        f"<th style='border:1px solid #cbd5e1;padding:6px;text-align:right;'>Venta</th>"
        f"<th style='border:1px solid #cbd5e1;padding:6px;text-align:right;'>Comisión</th>"
        f"</tr></thead><tbody>{items_rows}</tbody></table>"
        if items
        else ""
    )

    ded_rows = "".join(
        f"<li>Avance <strong>{esc(str(d.get('advance_payout') or ''))}</strong>: -${float(d.get('deducted_amount_usd') or 0):.2f}</li>"
        for d in (payout.get("deducted_advances") or [])
    )
    ded_section = f"<div style='margin-top:12px;font-size:12px;'><strong>Avances en efectivo descontados:</strong><ul>{ded_rows}</ul></div>" if ded_rows else ""

    int_rows = "".join(
        f"<li>Nota interna <strong>{esc(str(d.get('delivery_note') or ''))}</strong> ({esc(str(d.get('posting_date') or ''))}): -${float(d.get('applied_amount_usd') or 0):.2f}</li>"
        for d in (payout.get("deducted_internal_notes") or [])
    )
    int_section = f"<div style='margin-top:12px;font-size:12px;'><strong>Compras internas al mayor compensadas:</strong><ul>{int_rows}</ul></div>" if int_rows else ""

    split_lines = ""
    if usd_part_p > 0 or bs_usd_eq_p > 0:
        parts = []
        if usd_part_p > 0:
            parts.append(f"En Divisa ($): <strong>${usd_part_p:.2f}</strong>")
        if bs_usd_eq_p > 0:
            rate_txt = f" @ BCV Bs. {ex_rate_p:,.2f}" if ex_rate_p > 0 else " a tasa BCV"
            bs_txt = f" (Bs. {bs_amt:,.2f}{rate_txt})" if bs_amt > 0 else " a tasa BCV"
            parts.append(f"A Tasa BCV: <strong>${bs_usd_eq_p:.2f}</strong>{bs_txt}")
        split_lines = f"<div style='font-size:12.5px;margin-top:6px;color:#334155;'>Desglose por moneda: {' · '.join(parts)}</div>"
    elif bs_amt > 0:
        split_lines = f"<div><strong>Equivalente / Porción en Bs (BCV):</strong> Bs. {bs_amt:,.2f}</div>"
    cat_line = f"<br><strong>Concepto:</strong> {adv_cat}" if adv_cat else ""

    return f"""<!DOCTYPE html>
<html lang="es">
<head><meta charset="utf-8"><title>Comprobante {p_name}</title></head>
<body style="font-family:Arial,sans-serif;color:#1e293b;max-width:780px;margin:20px auto;padding:16px;">
  <div style="background:#1c2532;color:#fff;padding:16px 20px;border-radius:10px;border-bottom:4px solid #06c686;">
    <div style="font-size:18px;font-weight:700;">CIMA ELECTRONIC VE — Comprobante de {p_type}</div>
    <div style="font-size:12px;color:#cbd5e1;margin-top:4px;">Documento: {p_name} · Fecha de pago: {p_date}</div>
  </div>
  <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:12px;margin-top:14px;padding:12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;font-size:13px;">
    <div><strong>Persona / Vendedor:</strong> {seller}<br><strong>Período:</strong> {period}{cat_line}</div>
    <div><strong>Método:</strong> {method}<br><strong>Referencia:</strong> {ref}</div>
  </div>
  {items_section}
  {ded_section}
  {int_section}
  <div style="margin-top:16px;padding:14px;background:#ecfdf5;border:1px solid #10b981;border-radius:8px;font-size:14px;">
    {"<div><strong>Comisión bruta ganada:</strong> $" + f"{gross:.2f}</div>" if gross > 0 else ""}
    {"<div><strong>Avances en efectivo descontados:</strong> -$" + f"{deducted:.2f}</div>" if deducted > 0 else ""}
    {"<div><strong>Compras internas al mayor descontadas:</strong> -$" + f"{int_deducted:.2f}</div>" if int_deducted > 0 else ""}
    <div style="font-size:17px;font-weight:800;color:#065f46;margin-top:4px;">Neto transferido al vendedor: ${net:.2f}</div>
    {split_lines}
  </div>
</body>
</html>"""
