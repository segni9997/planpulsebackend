from django.core.exceptions import PermissionDenied, ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.scoping import has_capability, scope_offices

from .models import PlanSubmission, Quarter
from .services import decide_plan_submission, scoped_actions, submit_plan


def _payload(submission):
    return {
        "id": submission.id,
        "office_id": submission.office_id,
        "office": submission.office.name,
        "cluster": submission.office.cluster.name,
        "quarter_id": submission.quarter_id,
        "quarter": submission.quarter.label,
        "fiscal_year": submission.quarter.fiscal_year.label,
        "status": submission.status,
        "submitted_by": submission.submitted_by.display_name if submission.submitted_by else "",
        "submitted_by_id": submission.submitted_by_id,
        "submitted_at": submission.submitted_at.isoformat() if submission.submitted_at else None,
        "decided_by": submission.decided_by.display_name if submission.decided_by else "",
        "decided_at": submission.decided_at.isoformat() if submission.decided_at else None,
        "note": submission.note,
    }


class PlanSubmissionListView(APIView):
    def get(self, request):
        if not (
            has_capability(request.user, "PLAN", "VIEW", "CREATE", "UPDATE", "SUBMIT")
            or has_capability(request.user, "APPROVAL", "VIEW_QUEUE", "APPROVE", "REJECT")
        ):
            return Response({"detail": "You cannot view plan submissions."}, status=403)

        submissions = PlanSubmission.objects.filter(
            office__tenant_id=request.user.tenant_id,
            office__in=scope_offices(request.user),
        ).select_related("office__cluster", "quarter__fiscal_year", "submitted_by", "decided_by")
        quarter_id = request.query_params.get("quarter_id")
        if quarter_id:
            submissions = submissions.filter(quarter_id=quarter_id)
        status = request.query_params.get("status")
        if status:
            submissions = submissions.filter(status__in=status.upper().split(","))
        return Response({"results": [_payload(item) for item in submissions]})

    def post(self, request):
        try:
            quarter_id = int(request.data.get("quarter_id"))
        except (TypeError, ValueError):
            return Response({"detail": "quarter_id is required and must be numeric."}, status=400)
        quarter = Quarter.objects.filter(
            pk=quarter_id,
            fiscal_year__tenant_id=request.user.tenant_id,
        ).first()
        if quarter is None:
            return Response({"detail": "Quarter not found."}, status=404)
        office_id = request.data.get("office_id")
        if office_id:
            try:
                office_ids = [int(office_id)]
            except (TypeError, ValueError):
                return Response({"detail": "office_id must be numeric."}, status=400)
        else:
            office_ids = list(
                scoped_actions(request.user, quarter)
                .values_list("goal__office_id", flat=True)
                .distinct()
            )
        if not office_ids:
            return Response({"detail": "No plans are available to submit for this quarter."}, status=400)
        try:
            with transaction.atomic():
                submissions = [submit_plan(request.user, office_id, quarter) for office_id in office_ids]
        except PermissionDenied as exc:
            return Response({"detail": str(exc)}, status=403)
        except DjangoValidationError as exc:
            return Response({"detail": exc.messages[0], "errors": exc.messages[:15]}, status=400)
        submissions = PlanSubmission.objects.filter(pk__in=[item.pk for item in submissions]).select_related(
            "office__cluster", "quarter__fiscal_year", "submitted_by", "decided_by"
        )
        return Response({"results": [_payload(item) for item in submissions]})


class PlanSubmissionDecisionView(APIView):
    def post(self, request, submission_id: int):
        decision = str(request.data.get("decision", "")).upper()
        if decision not in {"APPROVE", "REJECT"}:
            return Response({"detail": "decision must be APPROVE or REJECT."}, status=400)
        submission = PlanSubmission.objects.filter(
            pk=submission_id,
            office__tenant_id=request.user.tenant_id,
            office__in=scope_offices(request.user),
        ).select_related("office__cluster", "quarter__fiscal_year", "submitted_by", "decided_by").first()
        if submission is None:
            return Response({"detail": "Plan submission not found in your scope."}, status=404)
        try:
            submission = decide_plan_submission(
                request.user,
                submission,
                decision,
                str(request.data.get("note", "")),
            )
        except PermissionDenied as exc:
            return Response({"detail": str(exc)}, status=403)
        except DjangoValidationError as exc:
            return Response({"detail": exc.messages[0]}, status=400)
        return Response(_payload(submission))


class PlanSubmissionAmendView(APIView):
    """Reopen submitted or approved office plans for amendment with an audit reason."""

    def post(self, request):
        if not (
            has_capability(request.user, "PLAN", "UPDATE")
            or has_capability(request.user, "PLAN", "CREATE")
            or has_capability(request.user, "PLAN", "SUBMIT")
        ):
            return Response({"detail": "You cannot amend plans."}, status=403)

        quarter_id = request.data.get("quarter_id")
        if not quarter_id:
            return Response({"detail": "quarter_id is required.", "field": "quarter_id"}, status=400)
        quarter = Quarter.objects.filter(pk=quarter_id, fiscal_year__tenant_id=request.user.tenant_id).first()
        if quarter is None:
            return Response({"detail": "Quarter not found."}, status=404)

        qs = PlanSubmission.objects.filter(
            office__tenant_id=request.user.tenant_id,
            office__in=scope_offices(request.user),
            quarter=quarter,
            status__in=["PENDING", "APPROVED"],
        ).select_related("office__cluster", "quarter__fiscal_year", "submitted_by", "decided_by")

        office_id = request.data.get("office_id")
        if office_id:
            qs = qs.filter(office_id=office_id)

        reason = str(request.data.get("reason") or "").strip()[:500]
        submissions = list(qs)
        if not submissions:
            return Response({"detail": "No submitted or approved plans found to amend."}, status=400)

        from accounts.audit import record

        for submission in submissions:
            submission.status = "DRAFT"
            if reason:
                submission.note = reason
            submission.save(update_fields=["status", "note"])
            record(
                user=request.user,
                resource="PLAN",
                action="UPDATE",
                entity_id=f"plan:{submission.id}",
                request=request,
                kind="plan_amendment",
                office=submission.office.name,
                quarter=quarter.label,
                reason=reason,
            )

        return Response({
            "reopened_count": len(submissions),
            "results": [_payload(item) for item in submissions],
        })

