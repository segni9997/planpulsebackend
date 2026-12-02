"""Plain payload builders shared by the auth and bootstrap endpoints."""

from .models import PermissionRule
from .scoping import capability_scopes, capabilities, office_scope

# Which actions the access screen offers for each resource. The model itself
# allows every action on every resource; this is only the curated list the role
# editor shows, so weekly-actual controls never leak into the organization
# section and an obvious action is never buried under an irrelevant one.
RESOURCE_ACTIONS = {
    "PLAN": ["VIEW", "CREATE", "UPDATE", "DELETE", "LOCK", "SUBMIT"],
    "WEEKLY_ACTUAL": ["VIEW", "CREATE", "UPDATE", "SUBMIT", "EDIT_PAST"],
    "APPROVAL": ["VIEW_QUEUE", "APPROVE", "REJECT"],
    "SUMMARY_REPORT": ["VIEW", "EXPORT"],
    "DETAILED_RECORD": ["VIEW", "EXPORT"],
    "ROLE_PERMISSION": ["VIEW", "CREATE", "UPDATE", "DELETE", "ASSIGN", "UNLOCK"],
    "ORG_STRUCTURE": ["VIEW", "CREATE", "UPDATE", "DELETE"],
    # One switch, one meaning: the role may open, rename and remove any
    # sub-city instead of only working inside its own container.
    "SUBCITY": ["MANAGE_ALL"],
    "AUDIT_LOG": ["VIEW"],
    # Years, quarters and the settings that shape them. Creation and activation
    # are split on purpose: a planner may add the next quarter without being the
    # one who decides when the workspace switches to it.
    "PLANNING_CALENDAR": ["VIEW", "CREATE", "UPDATE", "ACTIVATE"],
    "WOREDA": ["VIEW", "CREATE", "UPDATE", "DELETE"],
}

# One short sentence per action that is not obvious from its label. The access
# screen renders it under the action so a reader never has to guess.
ACTION_HINTS = {
    "EDIT_PAST": "Correct weekly actuals in weeks that are already closed, without reopening the calendar.",
    "LOCK": "Close or lock a reporting week so it stops accepting entries.",
    "SUBMIT": "Send an office week to the approval queue; submitted values leave draft.",
    "APPROVE": "Accept a submitted week so its values are frozen.",
    "REJECT": "Return a submitted week to the office as draft with a note.",
    "VIEW_QUEUE": "Open the approval queue and see what is waiting for a decision.",
    "ACTIVATE": "Switch the workspace to a quarter: the dashboard, the weekly grid and every entry point follow it.",
    "MANAGE_ALL": "Lets this role see and manage every sub-city, instead of staying inside the one its people belong to.",
    "UNLOCK": "Clear the wait after too many wrong passwords, so a locked account can sign in again.",
}


def permission_catalog() -> list[dict]:
    """Resources with their actions as `{code, label, hint}` objects.

    The UI renders the label and stores the code; sending objects instead of bare
    codes keeps the two from drifting apart.
    """

    action_labels = dict(PermissionRule.ACTIONS)
    return [
        {
            "resource": resource,
            "label": label,
            "actions": [
                {"code": code, "label": action_labels[code], "hint": ACTION_HINTS.get(code, "")}
                for code in RESOURCE_ACTIONS[resource]
            ],
        }
        for resource, label in PermissionRule.RESOURCES
    ]


def user_payload(user) -> dict:
    scope = office_scope(user)
    return {
        "id": user.id,
        "username": user.username,
        "name": user.label,
        "initials": user.badge,
        "email": user.email,
        "is_staff": user.is_staff,
        "is_superuser": user.is_superuser,
        "language": user.language,
        "tenant_id": user.tenant_id,
        "subcity_id": user.subcity_id,
        "subcity": user.subcity.name if user.subcity else None,
        "office_id": user.office_id,
        "office": user.office.name if user.office else None,
        "roles": [assignment.role.name for assignment in user.role_assignments.select_related("role")],
        "capabilities": capability_scopes(user),
        "read_scope": capabilities(user),
        "scope": {
            "all_access": scope.all_access,
            "office_count": len(scope.office_ids) if not scope.all_access else None,
        },
    }
