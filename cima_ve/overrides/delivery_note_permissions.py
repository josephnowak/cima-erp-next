from __future__ import annotations

"""Restringe el acceso a Notas de Entrega:
- System Manager: acceso total.
- Cima POS Tablet: lectura/impresión para consultar y registrar pagos en caja, sin escritura/cancelación/eliminación.
- Otros usuarios (vendedores): solo ven sus propias Notas de Entrega.
"""

SHARED_POS_ROLE = "Cima POS Tablet"
READ_ONLY_PTYPES = {"", "read", "select", "print", "email", "report"}


def _is_admin(user: str, roles: list[str] | None = None) -> bool:
    if user == "Administrator":
        return True
    if roles is None:
        import frappe

        roles = frappe.get_roles(user)
    return "System Manager" in (roles or [])


def _is_shared_pos(user: str, roles: list[str] | None = None) -> bool:
    if not user or user in ("Guest", "Administrator"):
        return False
    if roles is None:
        import frappe

        roles = frappe.get_roles(user)
    role_set = set(roles or [])
    return SHARED_POS_ROLE in role_set and "System Manager" not in role_set


def get_permission_query_conditions(user: str | None = None, doctype: str | None = None) -> str:
    import frappe

    user = (user or frappe.session.user or "").strip()
    roles = frappe.get_roles(user) if user and user != "Administrator" else []
    if _is_admin(user, roles) or _is_shared_pos(user, roles):
        return ""
    escaped = frappe.db.escape(user)
    primary_cond = (
        "(LOWER(COALESCE(NULLIF(`tabDelivery Note`.`ve_vendedor_usuario`, ''), "
        f"`tabDelivery Note`.`owner`)) = LOWER({escaped}))"
    )
    try:
        has_co = frappe.get_meta("Delivery Note").has_field("ve_co_vendedor_usuario")
    except Exception:
        has_co = False
    if has_co:
        return f"({primary_cond} OR LOWER(COALESCE(`tabDelivery Note`.`ve_co_vendedor_usuario`, '')) = LOWER({escaped}))"
    return primary_cond


def has_permission(doc, ptype: str | None = None, user: str | None = None, **kwargs) -> bool:
    """En Frappe v16 has_permission debe devolver True explícito (None se evalúa como falsy/denegado)."""
    import frappe

    user = (user or frappe.session.user or "").strip()
    roles = frappe.get_roles(user) if user and user != "Administrator" else []
    if _is_admin(user, roles):
        return True
    if _is_shared_pos(user, roles):
        return (ptype or "read").strip().lower() in READ_ONLY_PTYPES
    if not doc or isinstance(doc, str):
        return True
    seller = ((getattr(doc, "ve_vendedor_usuario", None) or "").strip() or (getattr(doc, "owner", None) or "").strip())
    co_seller = (getattr(doc, "ve_co_vendedor_usuario", None) or "").strip()
    if seller and seller.lower() == user.lower():
        return True
    if co_seller and co_seller.lower() == user.lower():
        return True
    return False
