"""Response payload builders for weekly reporting and approvals."""

from accounts.i18n import translations_by_language

from .models import Approval, WeeklyActual


def translation_maps() -> dict:
    """Load every copy table once so a page of approvals stays at four queries."""

    return {
        "goal": translations_by_language("goal"),
        "action": translations_by_language("action"),
        "office": translations_by_language("office"),
        "cluster": translations_by_language("cluster"),
    }


def approval_payload(approval: Approval, copies: dict | None = None) -> dict:
    copies = copies or translation_maps()
    actual = approval.actual
    action = actual.action
    office = action.goal.office
    week = actual.week
    previous = (
        WeeklyActual.objects.filter(action=action, week__sequence=week.sequence - 1)
        .select_related("week")
        .first()
    )
    previous_value = float(previous.actual_value) if previous else None
    current_value = float(actual.actual_value)
    change = None
    if previous_value not in (None, 0):
        change = round((current_value - previous_value) / abs(previous_value) * 100, 1)

    return {
        "id": approval.id,
        "status": approval.status,
        "submitted_at": approval.submitted_at.isoformat(),
        "submitted_by": approval.submitted_by.label if approval.submitted_by else "",
        "submitted_by_initials": approval.submitted_by.badge if approval.submitted_by else "",
        "decided_at": approval.decided_at.isoformat() if approval.decided_at else None,
        "decided_by": approval.decided_by.label if approval.decided_by else "",
        "note": approval.note,
        "actual_id": actual.id,
        "action_id": action.id,
        "action": action.title,
        "action_am": action.title_am,
        "vision": getattr(action, "vision", "") or "",
        "vision_am": getattr(action, "vision_am", "") or "",
        "goal": action.goal.title,
        "goal_am": action.goal.title_am,
        "week_id": week.id,
        "week_sequence": week.sequence,
        "week_deadline": week.deadline.isoformat(),
        "office_id": office.id,
        "office": office.name,
        "office_am": office.name_am,
        "cluster": office.cluster.name,
        "cluster_am": office.cluster.name_am,
        "cluster_color": office.cluster.color,
        "unit": action.unit.symbol,
        "target": float(action.planned_target),
        "actual": current_value,
        "previous": previous_value,
        "change_pct": change,
        "remark": actual.variance_remark,
        "translations": {
            "goal": copies["goal"].get(action.goal_id, {}),
            "action": copies["action"].get(action.id, {}),
            "office": copies["office"].get(office.id, {}),
            "cluster": copies["cluster"].get(office.cluster_id, {}),
        },
    }
