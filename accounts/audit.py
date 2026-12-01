"""Write audit events.

Every mutation in the workspace funnels through :func:`record`, so the audit
screen can answer who changed what, from where, and when. One row per event,
with the details kept in the JSON payload.
"""

from __future__ import annotations

from .models import AuditLog


def client_details(request) -> dict:
    """IP and user agent of the calling browser, when we have a request."""

    if request is None:
        return {}
    meta = request.META
    forwarded = meta.get("HTTP_X_FORWARDED_FOR", "")
    ip = forwarded.split(",")[0].strip() or meta.get("REMOTE_ADDR") or ""
    details: dict[str, str] = {}
    if ip:
        details["ip"] = ip[:45]
    agent = (meta.get("HTTP_USER_AGENT") or "").strip()[:160]
    if agent:
        details["agent"] = agent
    return details


def changed(before: dict, after: dict) -> bool:
    """Whether two snapshots differ, field by field.

    An edit that saves nothing is not an event: the views use this to skip the
    row instead of filling the trail with “nothing changed” noise.
    """

    return any(before.get(key) != after.get(key) for key in set(before) | set(after))


def record(
    *,
    user=None,
    resource: str,
    action: str,
    entity_id: str | int = "",
    request=None,
    tenant_id: int | None = None,
    **payload,
):
    """Persist one audit row. Returns None when the tenant cannot be resolved."""

    tenant = tenant_id or getattr(user, "tenant_id", None)
    if not tenant:
        return None
    return AuditLog.objects.create(
        tenant_id=tenant,
        actor=user if getattr(user, "pk", None) else None,
        resource=resource[:32],
        action=action[:16],
        entity_id=str(entity_id)[:64],
        payload={**payload, **client_details(request)},
    )
