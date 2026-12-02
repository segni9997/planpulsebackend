"""Behavioural tests for scoping, weekly reporting and the approval flow.

The suite seeds the real demo workspace so the assertions run against the same
shape of data the frontend receives.
"""

import csv
import io
import json
import zipfile
from unittest.mock import patch

from datetime import date, timedelta

import openpyxl
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import AuditLog, PermissionRule, Role, User
from organization.models import Office, Tenant
from planning.ethiopian import add_months, from_ethiopian, to_ethiopian
from planning.models import (
    ActionItem,
    Approval,
    FiscalYear,
    Goal,
    PeriodAllocation,
    PlanSubmission,
    Quarter,
    StatusThreshold,
    Week,
    WeeklyActual,
)
from planning.services import create_quarter_structure, week_of_quarter
from planning.plan_import_views import _parse_historical_rows, load_xlsx_rows, parse_xlsx_rows
from reporting.xlsx import build_historical_template


class SeededWorkspaceTest(APITestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=io.StringIO())

    def user(self, username):
        return User.objects.get(username=username)

    def revenue(self):
        return Office.objects.get(code="REV")

    def education(self):
        return Office.objects.get(code="EDU")

    def week(self, sequence):
        return Week.objects.get(sequence=sequence)

    def open_week(self):
        """The week whose dates hold today — the one the workspace reports in."""

        today = timezone.localdate()
        return Week.objects.get(starts_on__lte=today, ends_on__gte=today)

    def action(self, code):
        return ActionItem.objects.get(code=code)


class PlanImportTests(SeededWorkspaceTest):
    def excel_file(self, records=None):
        workbook = openpyxl.Workbook()
        worksheet = workbook.active
        worksheet["A2"] = "No"
        records = records or [(2019, 3, 12, [1] * 12, "")]
        for row_idx, (year, quarter, target, weeks, tags) in enumerate(records, start=4):
            row = [
                row_idx - 3,
                "Social Development",
                "Revenue Office",
                "Imported Goal",
                "Imported Objective",
                "Imported Action",
                "COUNT",
                year,
                quarter,
                target,
                *weeks,
                "Remarks",
                tags,
            ]
            for column, value in enumerate(row, start=1):
                worksheet.cell(row=row_idx, column=column, value=value)

        content = io.BytesIO()
        workbook.save(content)
        return SimpleUploadedFile(
            "plan.xlsx",
            content.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    def quarter(self):
        source = Quarter.objects.get(sequence=2)
        return create_quarter_structure(
            fiscal_year=source.fiscal_year,
            sequence=3,
            start=source.end_date + timedelta(days=1),
            end=source.end_date + timedelta(days=90),
            months=[("Month 1", "", ""), ("Month 2", "", ""), ("Month 3", "", "")],
        )

    def test_excel_import_uses_year_and_quarter_from_each_row(self):
        self.client.force_authenticate(self.user("hana"))
        target = self.quarter()

        response = self.client.post(
            "/api/plan/import-excel/",
            {"file": self.excel_file()},
            format="multipart",
        )

        self.assertEqual(response.status_code, 200, response.data)
        allocation = PeriodAllocation.objects.get(action__title="Imported Action")
        self.assertEqual(allocation.quarter, target)
        self.assertEqual(response.data["imported_quarters"], 1)
        self.assertEqual(
            WeeklyActual.objects.filter(action=allocation.action, week__quarter=target).count(),
            12,
        )

    def test_excel_import_accepts_multiple_quarters_across_years(self):
        self.client.force_authenticate(self.user("hana"))
        source = Quarter.objects.get(sequence=2)
        self.quarter()
        target_year = FiscalYear.objects.create(
            tenant=source.fiscal_year.tenant,
            label="Fiscal year 2020",
            year=2020,
            start_date=source.fiscal_year.start_date + timedelta(days=365),
            end_date=source.fiscal_year.end_date + timedelta(days=365),
        )
        self.create_quarter(
            target_year,
            1,
            source.start_date,
            source.end_date,
        )
        upload = self.excel_file([
            (2019, 3, 12, [1] * 12, "fleet, priority"),
            (2020, 1, 24, [2] * 12, "fleet, priority"),
        ])

        response = self.client.post(
            "/api/plan/import-excel/",
            {"file": upload},
            format="multipart",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["imported_actions"], 1)
        self.assertEqual(response.data["imported_quarters"], 2)
        action = ActionItem.objects.get(title="Imported Action")
        self.assertEqual(PeriodAllocation.objects.filter(action=action).count(), 2)
        self.assertEqual(
            set(PeriodAllocation.objects.filter(action=action).values_list("tags", flat=True)),
            {"fleet, priority"},
        )
        self.assertEqual(WeeklyActual.objects.filter(action=action).count(), 24)
        target_quarter = Quarter.objects.get(fiscal_year=target_year, sequence=1)
        list_response = self.client.get(
            "/api/actions/",
            {"quarter": target_quarter.id, "search": "priority"},
        )
        self.assertEqual(list_response.status_code, 200, list_response.data)
        self.assertEqual(list_response.data["rows"][0]["tags"], "fleet, priority")

    def test_excel_import_rejects_weekly_total_different_from_target(self):
        self.client.force_authenticate(self.user("hana"))
        self.quarter()

        response = self.client.post(
            "/api/plan/import-excel/",
            {"file": self.excel_file([(2019, 3, 13, [1] * 12, "")])},
            format="multipart",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("must equal target", response.data["errors"][0])
        self.assertFalse(Goal.objects.filter(title="Imported Goal").exists())

    def create_quarter(self, fiscal_year, sequence, start, end):
        return create_quarter_structure(
            fiscal_year=fiscal_year,
            sequence=sequence,
            start=start,
            end=end,
            months=[("Month 1", "", ""), ("Month 2", "", ""), ("Month 3", "", "")],
        )

    def test_previous_quarter_import_uses_the_selected_target(self):
        self.client.force_authenticate(self.user("hana"))
        source = Quarter.objects.get(sequence=2)
        target = self.create_quarter(
            source.fiscal_year,
            3,
            source.end_date + timedelta(days=1),
            source.end_date + timedelta(days=90),
        )
        source_allocation = PeriodAllocation.objects.filter(
            quarter=source,
            action__goal__office=self.revenue(),
        ).first()
        source_week_plan = WeeklyActual.objects.filter(
            action=source_allocation.action,
            week__quarter=source,
        ).first()

        response = self.client.post(
            "/api/plan/import-previous/",
            {"source_quarter_id": source.id, "target_quarter_id": target.id},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(PeriodAllocation.objects.filter(quarter=target).exists())
        self.assertEqual(
            response.data["copied_actions"],
            PeriodAllocation.objects.filter(quarter=target).count(),
        )
        self.assertEqual(response.data["target_quarter"], target.label)
        target_allocation = PeriodAllocation.objects.get(action=source_allocation.action, quarter=target)
        target_week_plan = WeeklyActual.objects.get(
            action=source_allocation.action,
            week__quarter=target,
            week__sequence=source_week_plan.week.sequence,
        )
        self.assertEqual(target_allocation.planned_target, source_allocation.planned_target)
        self.assertEqual(target_week_plan.planned_value, source_week_plan.planned_value)

    def test_previous_year_import_maps_quarters_by_sequence(self):
        self.client.force_authenticate(self.user("hana"))
        source = Quarter.objects.get(sequence=2)
        source_year = source.fiscal_year
        shift = timedelta(days=365)
        target_year = FiscalYear.objects.create(
            tenant=source_year.tenant,
            label=f"Fiscal year {source_year.year + 1}",
            year=source_year.year + 1,
            start_date=source_year.start_date + shift,
            end_date=source_year.end_date + shift,
        )
        self.create_quarter(
            target_year,
            source.sequence,
            source.start_date + shift,
            source.end_date + shift,
        )

        response = self.client.post(
            "/api/plan/import-previous/",
            {"source_year_id": source_year.id, "target_year_id": target_year.id},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        target = Quarter.objects.get(fiscal_year=target_year, sequence=source.sequence)
        self.assertEqual(PeriodAllocation.objects.filter(quarter=target).count(), PeriodAllocation.objects.filter(quarter=source).count())
        self.assertEqual(response.data["target_year"], target_year.label)

    def test_excel_import_requires_year_and_quarter_on_each_row(self):
        self.client.force_authenticate(self.user("hana"))

        response = self.client.post(
            "/api/plan/import-excel/",
            {"file": self.excel_file([(None, None, 12, [1] * 12, "")])},
            format="multipart",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("fiscal year and quarter", response.data["errors"][0].lower())
        self.assertFalse(Goal.objects.filter(title="Imported Goal").exists())

    def test_excel_import_cannot_target_another_tenant_quarter(self):
        self.client.force_authenticate(self.user("hana"))
        tenant = Tenant.objects.create(name="Other", slug="other")
        fiscal_year = FiscalYear.objects.create(
            tenant=tenant,
            label="Fiscal year 2020",
            year=2020,
            start_date=date(2020, 1, 1),
            end_date=date(2021, 1, 1),
        )
        Quarter.objects.create(
            fiscal_year=fiscal_year,
            label="Quarter 1",
            cycle_label="Quarter 1",
            sequence=1,
            start_date=date(2020, 1, 1),
            end_date=date(2020, 3, 25),
        )

        response = self.client.post(
            "/api/plan/import-excel/",
            {"file": self.excel_file([(2020, 1, 12, [1] * 12, "")])},
            format="multipart",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Goal.objects.filter(title="Imported Goal").exists())


class HistoricalQuarterImportTests(SeededWorkspaceTest):
    def historical_file(
        self,
        import_type,
        *,
        office=None,
        goal="Historical Goal",
        objective="Historical Objective",
        action="Historical Action",
        target=12,
        planned=None,
        actual=None,
        tags="archive, fleet",
        remark="Historical note",
    ):
        planned = planned or [1] * 12
        actual = actual or [0] * 12
        content = build_historical_template(year=2016, quarter=1, import_type=import_type)
        workbook = openpyxl.load_workbook(io.BytesIO(content))
        worksheet = workbook.active
        office = office or self.revenue()
        row = [
            1,
            office.cluster.name,
            office.name,
            goal,
            objective,
            action,
            "COUNT",
        ]
        if import_type in ("plan", "combined"):
            row.extend([target, *planned])
        if import_type in ("report", "combined"):
            row.extend(actual)
        row.extend([remark, tags])
        for column, value in enumerate(row, start=1):
            worksheet.cell(row=6, column=column, value=value)
        output = io.BytesIO()
        workbook.save(output)
        return SimpleUploadedFile(
            "historical.xlsx",
            output.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    def post_import(self, year, sequence, import_type, upload, preview=False):
        data = {
            "year": year,
            "quarter_sequence": sequence,
            "import_type": import_type,
            "file": upload,
        }
        if preview:
            data["preview"] = "true"
        return self.client.post("/api/plan/import-historical/", data, format="multipart")

    def test_preview_uses_standard_library_parser_without_creating_calendar_rows(self):
        self.client.force_authenticate(self.user("hana"))
        upload = self.historical_file("plan")

        with patch("planning.plan_import_views.HAS_OPENPYXL", False):
            preview = self.post_import(2016, 1, "plan", upload, preview=True)

        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual(preview.data["row_count"], 1)
        self.assertEqual(preview.data["preview_rows"][0]["tags"], "archive, fleet")
        self.assertFalse(FiscalYear.objects.filter(year=2016).exists())
        self.assertFalse(Quarter.objects.filter(fiscal_year__year=2016).exists())
        self.assertEqual(load_xlsx_rows(io.BytesIO(build_historical_template(
            year=2016,
            quarter=1,
            import_type="combined",
        )))[4][20], "Actual W1 / አፈጻጸም 1")
        self.assertTrue(parse_xlsx_rows(io.BytesIO(build_historical_template(
            year=2016,
            quarter=1,
            import_type="plan",
        ))))

    def test_parser_accepts_two_row_legacy_headers(self):
        headers = [
            "No", "Cluster", "Office", "Goal", "Objective", "Action", "Unit",
            "Plan Target", "Month 1",
        ] + [""] * 11 + ["Remarks", "Tags"]
        subheaders = [""] * 8 + [f"Plan W{week}" for week in range(1, 13)] + ["", ""]
        data = [
            1, "Social Development", "Revenue Office", "Legacy Goal",
            "Legacy Objective", "Legacy Action", "COUNT", 12, *([1] * 12),
            "Historical note", "legacy",
        ]

        rows, errors = _parse_historical_rows(
            [["Legacy plan"], headers, subheaders, data],
            "plan",
        )

        self.assertEqual(errors, [])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tags"], "legacy")
        self.assertEqual(sum(rows[0]["plan_values"]), rows[0]["target"])

    def test_plan_import_creates_historical_quarter_without_activating_it(self):
        self.client.force_authenticate(self.user("hana"))
        active_quarters_before = set(
            Quarter.objects.filter(is_active=True).values_list("id", flat=True)
        )

        response = self.post_import(2016, 1, "plan", self.historical_file("plan"))

        self.assertEqual(response.status_code, 200, response.data)
        quarter = Quarter.objects.get(fiscal_year__year=2016, sequence=1)
        weeks = list(quarter.weeks.order_by("sequence"))
        self.assertEqual(len(weeks), 12)
        self.assertEqual(weeks[0].starts_on, quarter.start_date)
        self.assertEqual(weeks[-1].ends_on, quarter.end_date)
        self.assertTrue(all(
            current.ends_on + timedelta(days=1) == following.starts_on
            for current, following in zip(weeks, weeks[1:])
        ))
        self.assertFalse(quarter.is_active)
        self.assertEqual(
            set(Quarter.objects.filter(is_active=True).values_list("id", flat=True)),
            active_quarters_before,
        )
        allocation = PeriodAllocation.objects.get(action__title="Historical Action", quarter=quarter)
        self.assertEqual(allocation.planned_target, 12)
        self.assertEqual(allocation.tags, "archive, fleet")
        self.assertEqual(
            sum(WeeklyActual.objects.filter(action=allocation.action, week__quarter=quarter).values_list("planned_value", flat=True)),
            12,
        )
        self.assertFalse(quarter.fiscal_year.is_active)
        self.assertTrue(
            AuditLog.objects.filter(
                resource="PLAN",
                action="CREATE",
                entity_id=f"historical-ingest-q:{quarter.id}",
            ).exists()
        )
        summaries = self.client.get("/api/plan/import-historical/")
        self.assertEqual(summaries.status_code, 200, summaries.data)
        self.assertTrue(any(
            item["year"] == 2016 and item["quarter_sequence"] == 1
            for item in summaries.data["quarters"]
        ))

    def test_combined_import_keeps_weekly_plan_and_actuals_separate(self):
        self.client.force_authenticate(self.user("hana"))
        upload = self.historical_file("combined", target=24, planned=[2] * 12, actual=[3] * 12)

        response = self.post_import(2017, 2, "combined", upload)

        self.assertEqual(response.status_code, 200, response.data)
        quarter = Quarter.objects.get(fiscal_year__year=2017, sequence=2)
        action = ActionItem.objects.get(title="Historical Action", goal__office=self.revenue())
        records = WeeklyActual.objects.filter(action=action, week__quarter=quarter).order_by("week__sequence")
        self.assertEqual(records.count(), 12)
        self.assertEqual({row.planned_value for row in records}, {2})
        self.assertEqual({row.actual_value for row in records}, {3})
        self.assertEqual({row.approval_status for row in records}, {"APPROVED"})
        self.assertEqual(response.data["total_actual"], 36)

    def test_report_only_updates_existing_quarter_actions(self):
        self.client.force_authenticate(self.user("hana"))
        quarter = Quarter.objects.get(sequence=2)
        target = create_quarter_structure(
            fiscal_year=quarter.fiscal_year,
            sequence=3,
            start=quarter.end_date + timedelta(days=1),
            end=quarter.end_date + timedelta(days=90),
            months=[("Month 1", "", ""), ("Month 2", "", ""), ("Month 3", "", "")],
        )
        allocation = PeriodAllocation.objects.filter(
            quarter=quarter,
            action__goal__office=self.revenue(),
        ).first()
        PeriodAllocation.objects.create(
            action=allocation.action,
            quarter=target,
            planned_target=allocation.planned_target,
        )
        for index, week in enumerate(target.weeks.order_by("sequence"), start=1):
            WeeklyActual.objects.create(
                action=allocation.action,
                week=week,
                planned_value=index,
            )
        old_plans = list(
            WeeklyActual.objects.filter(action=allocation.action, week__quarter=target)
            .order_by("week__sequence")
            .values_list("planned_value", flat=True)
        )
        upload = self.historical_file(
            "report",
            office=self.revenue(),
            goal=allocation.action.goal.title,
            objective=allocation.action.vision,
            action=allocation.action.title,
            actual=[4] * 12,
            tags="",
        )

        response = self.post_import(quarter.fiscal_year.year, 3, "report", upload)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            list(
                WeeklyActual.objects.filter(action=allocation.action, week__quarter=target)
                .order_by("week__sequence")
                .values_list("planned_value", flat=True)
            ),
            old_plans,
        )
        self.assertEqual(
            set(
                WeeklyActual.objects.filter(action=allocation.action, week__quarter=target)
                .values_list("approval_status", flat=True)
            ),
            {"APPROVED"},
        )
        self.assertEqual(response.data["total_target"], float(allocation.planned_target))

    def test_download_template_json_format(self):
        self.client.force_authenticate(self.user("hana"))
        response = self.client.get(
            "/api/plan/template/?historical=1&year=2016&quarter_sequence=1&import_type=combined&format=json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json; charset=utf-8")
        self.assertIn("historical_2016_q1_combined_template.json", response["Content-Disposition"])
        payload = json.loads(response.content.decode("utf-8"))
        self.assertEqual(payload["meta"]["year"], 2016)
        self.assertEqual(payload["meta"]["quarter_sequence"], 1)
        self.assertEqual(payload["meta"]["import_type"], "combined")
        self.assertTrue(len(payload["sample_records"]) > 0)
        sample = payload["sample_records"][0]
        self.assertEqual(
            list(sample),
            [
                "cluster", "office", "goal", "objective", "action", "unit",
                "target", "plan_values", "actual_values", "tags", "remark",
            ],
        )
        office = Office.objects.get(
            name__iexact=sample["office"],
            tenant_id=self.user("hana").tenant_id,
        )
        self.assertEqual(sample["cluster"], office.cluster.name)
        self.assertEqual(payload["records"], [])

    def test_import_historical_json_file(self):
        self.client.force_authenticate(self.user("hana"))
        payload = {
            "records": [
                {
                    "office": self.revenue().name,
                    "cluster": self.revenue().cluster.name,
                    "goal": "JSON Historical Goal",
                    "objective": "JSON Historical Objective",
                    "action": "JSON Historical Action",
                    "unit": "COUNT",
                    "target": 12,
                    "plan_values": [1] * 12,
                    "actual_values": [2] * 12,
                    "tags": "json-test",
                    "remark": "Uploaded via JSON file",
                }
            ]
        }
        json_file = SimpleUploadedFile(
            "historical.json",
            json.dumps(payload).encode("utf-8"),
            content_type="application/json",
        )
        response = self.client.post(
            "/api/plan/import-historical/",
            {
                "year": 2014,
                "quarter_sequence": 1,
                "import_type": "combined",
                "file": json_file,
            },
            format="multipart",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["imported_actions"], 1)
        quarter = Quarter.objects.get(fiscal_year__year=2014, sequence=1)
        action = ActionItem.objects.get(title="JSON Historical Action", goal__office=self.revenue())
        self.assertEqual(WeeklyActual.objects.filter(action=action, week__quarter=quarter).count(), 12)

    def test_import_historical_manual_direct_json_payload(self):
        self.client.force_authenticate(self.user("hana"))
        data = {
            "year": 2013,
            "quarter_sequence": 2,
            "import_type": "combined",
            "records": [
                {
                    "office": self.revenue().name,
                    "goal": "Manual Historical Goal",
                    "objective": "Manual Historical Objective",
                    "action": "Manual Historical Action",
                    "unit": "COUNT",
                    "target": 24,
                    "plan_values": [2] * 12,
                    "actual_values": [3] * 12,
                    "tags": "manual-entry",
                    "remark": "Entered manually on the page",
                }
            ],
        }
        response = self.client.post("/api/plan/import-historical/", data, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["imported_actions"], 1)
        quarter = Quarter.objects.get(fiscal_year__year=2013, sequence=2)
        action = ActionItem.objects.get(title="Manual Historical Action", goal__office=self.revenue())
        self.assertEqual(WeeklyActual.objects.filter(action=action, week__quarter=quarter).count(), 12)

    def test_forward_fill_on_empty_repeating_columns(self):
        headers = [
            "No", "Cluster", "Office", "Goal", "Objective", "Action", "Unit",
            "Plan Target", "Month 1",
        ] + [""] * 11 + ["Remarks", "Tags"]
        subheaders = [""] * 8 + [f"Plan W{week}" for week in range(1, 13)] + ["", ""]
        
        # Row 1 has Office and Goal. Rows 2 and 3 leave Office and Goal empty (simulating vertically merged cells)
        row1 = [
            1, "Social Development", "Revenue Office", "Strategic Goal 1",
            "Improve compliance", "Action 1", "COUNT", 12, *([1] * 12),
            "Remark 1", "tag1",
        ]
        row2 = [
            2, "", "", "",
            "", "Action 2 (under same goal)", "COUNT", 24, *([2] * 12),
            "Remark 2", "tag2",
        ]
        row3 = [
            3, "", "", "",
            "", "Action 3 (under same goal)", "PERCENT", 100, *([8] * 11 + [12]),
            "Remark 3", "tag3",
        ]

        rows, errors = _parse_historical_rows(
            [["Legacy plan"], headers, subheaders, row1, row2, row3],
            "plan",
        )

        self.assertEqual(errors, [])
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["office"], "Revenue Office")
        self.assertEqual(rows[0]["goal"], "Strategic Goal 1")
        self.assertEqual(rows[1]["office"], "Revenue Office")
        self.assertEqual(rows[1]["goal"], "Strategic Goal 1")
        self.assertEqual(rows[1]["action"], "Action 2 (under same goal)")
        self.assertEqual(rows[2]["office"], "Revenue Office")
        self.assertEqual(rows[2]["goal"], "Strategic Goal 1")
        self.assertEqual(rows[2]["action"], "Action 3 (under same goal)")

    def test_plan_ai_harmonize_endpoint(self):
        self.client.force_authenticate(self.user("hana"))
        
        # 1. Test algorithmic forward fill fallback when AI is not configured
        payload = {
            "rows": [
                {
                    "office": "Revenue Office",
                    "goal": "Revenue Modernization",
                    "objective": "Digitize tax registers",
                    "action": "Register online merchants",
                    "unit": "COUNT",
                    "target": 50,
                    "planWeeks": [4] * 12,
                    "actualWeeks": [3] * 12,
                },
                {
                    "office": "",  # Empty -> Should forward-fill from row 0
                    "goal": "",    # Empty -> Should forward-fill from row 0
                    "objective": "",
                    "action": "Audit high-volume filers",
                    "unit": "",    # Empty -> Should fallback or forward-fill
                    "target": 12,
                    "planWeeks": [1] * 12,
                    "actualWeeks": [1] * 12,
                },
            ]
        }
        response = self.client.post("/api/plan/ai-harmonize/", payload, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["success"])
        self.assertEqual(response.data["harmonized_count"], 2)
        rows = response.data["rows"]
        self.assertEqual(rows[0]["officeName"], "Revenue Office")
        self.assertEqual(rows[0]["goalTitle"], "Revenue Modernization")
        self.assertEqual(rows[1]["officeName"], "Revenue Office")
        self.assertEqual(rows[1]["goalTitle"], "Revenue Modernization")
        self.assertEqual(rows[1]["actionTitle"], "Audit high-volume filers")

        # 2. Test with mock Groq AI service returning harmonized metadata
        mock_ai_result = {
            "harmonized": [
                {
                    "index": 1,
                    "office": "Revenue Office",
                    "goal": "Enforcement & Compliance Enhancement",
                    "objective": "Maximize tax yield through forensic audits",
                    "unit": "COUNT",
                }
            ]
        }
        with patch("planning.plan_import_views.get_localization_service") as mock_service_getter:
            mock_service = mock_service_getter.return_value
            mock_service.is_configured.return_value = True
            mock_service._call_groq_json.return_value = mock_ai_result

            response_ai = self.client.post("/api/plan/ai-harmonize/", payload, format="json")
            self.assertEqual(response_ai.status_code, 200)
            self.assertTrue(response_ai.data["ai_enhanced"])
            ai_rows = response_ai.data["rows"]
            self.assertEqual(ai_rows[1]["goalTitle"], "Enforcement & Compliance Enhancement")
            self.assertEqual(ai_rows[1]["objective"], "Maximize tax yield through forensic audits")



class PlanSubmissionTests(SeededWorkspaceTest):
    def set_weekly_plan(self, office):
        quarter = Quarter.objects.get(sequence=2)
        weeks = list(quarter.weeks.order_by("sequence"))
        for action in ActionItem.objects.filter(goal__office=office):
            target = PeriodAllocation.objects.get(action=action, quarter=quarter).planned_target
            for index, week in enumerate(weeks):
                WeeklyActual.objects.update_or_create(
                    action=action,
                    week=week,
                    defaults={"planned_value": target if index == 0 else 0},
                )
        return quarter, weeks

    def test_submit_requires_the_weekly_plan_to_equal_the_quarter_target(self):
        self.client.force_authenticate(self.user("hana"))
        quarter = Quarter.objects.get(sequence=2)

        response = self.client.post(
            "/api/plan/submissions/",
            {"quarter_id": quarter.id, "office_id": self.revenue().id},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("must equal quarter target", response.data["detail"])
        self.assertFalse(PlanSubmission.objects.filter(office=self.revenue(), quarter=quarter).exists())

    def test_plan_submission_can_be_approved_and_editing_reopens_it(self):
        office = self.revenue()
        quarter, weeks = self.set_weekly_plan(office)
        self.client.force_authenticate(self.user("hana"))

        response = self.client.post(
            "/api/plan/submissions/",
            {"quarter_id": quarter.id, "office_id": office.id},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        submission = PlanSubmission.objects.get(office=office, quarter=quarter)
        self.assertEqual(submission.status, "PENDING")

        self.client.force_authenticate(self.user("admin"))
        response = self.client.post(
            f"/api/plan/submissions/{submission.id}/decision/",
            {"decision": "APPROVE"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        submission.refresh_from_db()
        self.assertEqual(submission.status, "APPROVED")

        action = ActionItem.objects.filter(goal__office=office).first()
        week = next(week for week in weeks if not week.is_locked)
        self.client.force_authenticate(self.user("hana"))
        plan_items = [{"action_id": action.id, "week_id": week.id, "planned_value": 120 if week.id == weeks[0].id else 0}]
        response = self.client.post(
            "/api/actuals/bulk/",
            {
                "items": plan_items
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        submission.refresh_from_db()
        self.assertEqual(submission.status, "DRAFT")


class ActionScopeTests(SeededWorkspaceTest):
    def test_central_coordinator_sees_every_action(self):
        self.client.force_authenticate(self.user("hana"))
        response = self.client.get("/api/actions/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 12)
        self.assertEqual(response.data["current_week"], self.open_week().sequence)
        self.assertEqual(len(response.data["rows"][0]["weeks"]), 12)

    @patch("django.utils.timezone.localdate", return_value=date(2026, 11, 20))
    def test_week_states_follow_the_calendar(self, _mock_today):
        self.client.force_authenticate(self.user("hana"))
        weeks = self.client.get("/api/bootstrap/").data["weeks"]
        # Week 1 is the seeded past week; the month-block week holding today is
        # open and the one after it is still upcoming.
        self.assertEqual([week["state"] for week in weeks[:3]], ["closed", "open", "upcoming"])
        self.assertTrue(weeks[0]["is_closed"])
        self.assertFalse(weeks[1]["is_closed"])

    def test_office_focal_person_sees_only_their_office(self):
        self.client.force_authenticate(self.user("abebe"))
        response = self.client.get("/api/actions/")
        self.assertEqual(response.data["count"], 2)
        self.assertEqual({row["office"] for row in response.data["rows"]}, {"Revenue Office"})

    def test_cluster_coordinator_sees_cluster_offices_only(self):
        self.client.force_authenticate(self.user("dawit"))
        response = self.client.get("/api/actions/")
        self.assertEqual({row["office"] for row in response.data["rows"]}, {"Education Office", "Health Office"})

    def test_office_query_parameter_cannot_escape_scope(self):
        self.client.force_authenticate(self.user("abebe"))
        response = self.client.get(f"/api/actions/?office={self.education().id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 0)

    def test_search_matches_goal_office_and_action(self):
        self.client.force_authenticate(self.user("hana"))
        response = self.client.get("/api/actions/?search=Health")
        self.assertTrue(all(row["office"] == "Health Office" for row in response.data["rows"]))
        self.assertEqual(response.data["count"], 2)


class ActualWriteTests(SeededWorkspaceTest):
    def test_drafts_can_be_saved_for_the_open_week(self):
        self.client.force_authenticate(self.user("abebe"))
        action = self.action("A-REV-1")
        week = self.open_week()
        response = self.client.post(
            "/api/actuals/bulk/",
            {
                "items": [
                    {
                        "action_id": action.id,
                        "week_id": week.id,
                        "actual_value": 11.5,
                        "variance_remark": "Two field days lost to rain.",
                    }
                ]
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        actual = WeeklyActual.objects.get(action=action, week=week)
        self.assertEqual(float(actual.actual_value), 11.5)
        self.assertEqual(actual.approval_status, "DRAFT")

    def test_closed_and_upcoming_weeks_reject_the_whole_batch(self):
        self.client.force_authenticate(self.user("abebe"))
        # Week 1 is closed by the calendar; clear its seeded lock so the plain
        # closed branch is the one under test. Week 4 has not opened yet.
        past = self.week(1)
        Week.objects.filter(pk=past.pk).update(is_locked=False)
        before = WeeklyActual.objects.get(action=self.action("A-REV-1"), week=past).actual_value
        response = self.client.post(
            "/api/actuals/bulk/",
            {
                "items": [
                    {"action_id": self.action("A-REV-1").id, "week_id": past.id, "actual_value": 1},
                    {"action_id": self.action("A-REV-1").id, "week_id": self.week(4).id, "actual_value": 2},
                ]
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        errors = " ".join(response.data["errors"])
        self.assertIn("closed", errors)
        self.assertIn("opens on", errors)
        self.assertEqual(WeeklyActual.objects.get(action=self.action("A-REV-1"), week=past).actual_value, before)
        self.assertFalse(WeeklyActual.objects.filter(action__code="A-REV-1", week__sequence=4).exists())

    def test_cannot_write_outside_the_office_scope(self):
        self.client.force_authenticate(self.user("abebe"))
        response = self.client.post(
            "/api/actuals/bulk/",
            {"items": [{"action_id": self.action("A-EDU-1").id, "week_id": self.open_week().id, "actual_value": 5}]},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("visibility scope", " ".join(response.data["errors"]))

    def test_submitted_rows_are_frozen(self):
        self.client.force_authenticate(self.user("abebe"))
        week = self.open_week()
        self.client.post(
            f"/api/weeks/{week.id}/submit/", {"office_id": self.revenue().id}, format="json"
        )
        response = self.client.post(
            "/api/actuals/bulk/",
            {"items": [{"action_id": self.action("A-REV-1").id, "week_id": week.id, "actual_value": 99}]},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("already submitted", " ".join(response.data["errors"]))

    def test_negative_values_are_rejected(self):
        self.client.force_authenticate(self.user("abebe"))
        response = self.client.post(
            "/api/actuals/bulk/",
            {"items": [{"action_id": self.action("A-REV-1").id, "week_id": self.open_week().id, "actual_value": -4}]},
            format="json",
        )
        self.assertEqual(response.status_code, 400)


class SubmitAndApproveTests(SeededWorkspaceTest):
    def submit_open_week(self):
        self.client.force_authenticate(self.user("abebe"))
        response = self.client.post(
            f"/api/weeks/{self.open_week().id}/submit/", {"office_id": self.revenue().id}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        return response.data["submitted"]

    def test_submit_moves_drafts_into_the_queue(self):
        submitted = self.submit_open_week()
        self.assertEqual(submitted, 2)
        pending = Approval.objects.filter(status="PENDING", actual__week=self.open_week())
        self.assertEqual(pending.count(), 2)

    def test_focal_person_cannot_submit_for_another_office(self):
        self.client.force_authenticate(self.user("abebe"))
        response = self.client.post(
            f"/api/weeks/{self.open_week().id}/submit/", {"office_id": self.education().id}, format="json"
        )
        self.assertEqual(response.status_code, 403)

    def test_approval_queue_is_scoped(self):
        self.submit_open_week()
        self.client.force_authenticate(self.user("dawit"))
        response = self.client.get("/api/approvals/?status=PENDING")
        self.assertEqual(response.status_code, 200)
        for item in response.data["results"]:
            self.assertIn(item["office"], {"Education Office", "Health Office"})

    def test_coordinator_approves_and_the_actual_becomes_read_only(self):
        self.submit_open_week()
        approval = Approval.objects.filter(status="PENDING", actual__week=self.open_week()).first()
        self.client.force_authenticate(self.user("hana"))
        response = self.client.post(
            f"/api/approvals/{approval.id}/decision/", {"decision": "APPROVE"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], "APPROVED")
        approval.actual.refresh_from_db()
        self.assertEqual(approval.actual.approval_status, "APPROVED")

        self.client.force_authenticate(self.user("abebe"))
        retry = self.client.post(
            "/api/actuals/bulk/",
            {
                "items": [
                    {
                        "action_id": approval.actual.action_id,
                        "week_id": approval.actual.week_id,
                        "actual_value": 1,
                    }
                ]
            },
            format="json",
        )
        self.assertEqual(retry.status_code, 400)

    def test_rejection_needs_a_reason_and_reopens_the_draft(self):
        self.submit_open_week()
        approval = Approval.objects.filter(status="PENDING", actual__week=self.open_week()).first()
        self.client.force_authenticate(self.user("hana"))

        blank = self.client.post(
            f"/api/approvals/{approval.id}/decision/", {"decision": "REJECT"}, format="json"
        )
        self.assertEqual(blank.status_code, 400)

        rejected = self.client.post(
            f"/api/approvals/{approval.id}/decision/",
            {"decision": "REJECT", "note": "Please attach the field register."},
            format="json",
        )
        self.assertEqual(rejected.status_code, 200)
        approval.actual.refresh_from_db()
        self.assertEqual(approval.actual.approval_status, "REJECTED")

        self.client.force_authenticate(self.user("abebe"))
        resaved = self.client.post(
            "/api/actuals/bulk/",
            {
                "items": [
                    {
                        "action_id": approval.actual.action_id,
                        "week_id": approval.actual.week_id,
                        "actual_value": 7,
                    }
                ]
            },
            format="json",
        )
        self.assertEqual(resaved.status_code, 200)
        approval.actual.refresh_from_db()
        self.assertEqual(approval.actual.approval_status, "DRAFT")

    def test_office_focal_person_cannot_decide(self):
        self.submit_open_week()
        approval = Approval.objects.filter(status="PENDING", actual__week=self.open_week()).first()
        self.client.force_authenticate(self.user("abebe"))
        response = self.client.post(
            f"/api/approvals/{approval.id}/decision/", {"decision": "APPROVE"}, format="json"
        )
        self.assertEqual(response.status_code, 403)

    def test_decided_submissions_cannot_be_decided_again(self):
        self.submit_open_week()
        approval = Approval.objects.filter(status="PENDING", actual__week=self.open_week()).first()
        self.client.force_authenticate(self.user("hana"))
        self.client.post(f"/api/approvals/{approval.id}/decision/", {"decision": "APPROVE"}, format="json")
        again = self.client.post(
            f"/api/approvals/{approval.id}/decision/", {"decision": "APPROVE"}, format="json"
        )
        self.assertEqual(again.status_code, 400)

    def test_submit_options_report_draft_counts(self):
        self.client.force_authenticate(self.user("abebe"))
        response = self.client.get(f"/api/weeks/{self.open_week().id}/submit-options/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([office["office_id"] for office in response.data["drafts"]], [self.revenue().id])
        self.assertEqual(response.data["drafts"][0]["drafts"], 2)


class OverviewAndExportTests(SeededWorkspaceTest):
    def test_overview_matches_the_seeded_cycle(self):
        self.client.force_authenticate(self.user("hana"))
        response = self.client.get("/api/reports/overview/")
        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertEqual(data["active_actions"], 12)
        self.assertEqual(data["active_goals"], 6)
        self.assertEqual(len(data["trend"]), 12)
        self.assertEqual(data["pending_approvals"], 4)
        self.assertEqual(data["clusters"], 4)
        self.assertEqual(sum(data["goal_states"].values()), 12)

    def test_overview_is_scoped_for_a_focal_person(self):
        self.client.force_authenticate(self.user("abebe"))
        data = self.client.get("/api/reports/overview/").data
        self.assertEqual(data["active_actions"], 2)
        self.assertEqual(data["clusters"], 1)
        self.assertEqual(data["pending_approvals"], 2)
        self.assertEqual(data["scope"], "restricted")

    def test_export_has_bom_twelve_weeks_and_matching_filters(self):
        self.client.force_authenticate(self.user("abebe"))
        response = self.client.get(f"/api/reports/export/?office={self.revenue().id}")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"\xef\xbb\xbf"))
        text = response.content.decode("utf-8-sig")
        lines = text.strip().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn("W12", lines[0])
        self.assertIn("Revenue Office", lines[1])

    def test_export_can_be_localized(self):
        self.client.force_authenticate(self.user("abebe"))
        response = self.client.get("/api/reports/export/?lang=am")
        text = response.content.decode("utf-8-sig")
        self.assertIn("የገቢ ጽ/ቤት", text)


class ReportThresholdAndExportTests(SeededWorkspaceTest):
    def csv_rows(self, query=""):
        response = self.client.get(f"/api/reports/export/?{query}")
        self.assertEqual(response.status_code, 200)
        return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))[1:]

    def test_thresholds_open_at_the_defaults_and_travel_with_the_overview(self):
        self.client.force_authenticate(self.user("hana"))
        thresholds = self.client.get("/api/reports/thresholds/")
        self.assertEqual(thresholds.status_code, 200)
        self.assertEqual((thresholds.data["green_min"], thresholds.data["amber_min"]), (80, 50))
        self.assertEqual(thresholds.data["on_track_color"], "#14958a")
        self.assertEqual(thresholds.data["at_risk_color"], "#d98b2b")
        self.assertEqual(thresholds.data["lagging_color"], "#c9453a")
        overview = self.client.get("/api/reports/overview/").data
        self.assertEqual(overview["thresholds"]["green_min"], 80)

    def test_saved_thresholds_move_the_cluster_bands(self):
        self.client.force_authenticate(self.user("hana"))
        saved = self.client.put(
            "/api/reports/thresholds/", {"green_min": 1, "amber_min": 0}, format="json"
        )
        self.assertEqual(saved.status_code, 200)
        data = self.client.get("/api/reports/overview/").data
        self.assertEqual(data["thresholds"]["amber_min"], 0)
        for cluster in data["cluster_progress"]:
            expected = "on_track" if cluster["completion"] >= 1 else "at_risk"
            self.assertEqual(cluster["status"], expected, cluster["name"])

        # One row per tenant, written to the audit log like every other setting.
        self.assertEqual(StatusThreshold.objects.filter(tenant_id=self.user("hana").tenant_id).count(), 1)
        self.assertTrue(AuditLog.objects.filter(resource="SUMMARY_REPORT", action="UPDATE").exists())

    def test_thresholds_need_report_and_plan_rights(self):
        self.client.force_authenticate(self.user("abebe"))
        refused = self.client.put(
            "/api/reports/thresholds/", {"green_min": 70, "amber_min": 40}, format="json"
        )
        self.assertEqual(refused.status_code, 403)

        # A cluster coordinator exports reports but never edits the plan.
        self.client.force_authenticate(self.user("dawit"))
        self.assertEqual(
            self.client.put("/api/reports/thresholds/", {"green_min": 70, "amber_min": 40}, format="json").status_code,
            403,
        )

        self.client.force_authenticate(self.user("hana"))
        inverted = self.client.put(
            "/api/reports/thresholds/", {"green_min": 40, "amber_min": 70}, format="json"
        )
        self.assertEqual(inverted.status_code, 400)
        self.assertEqual(
            self.client.put("/api/reports/thresholds/", {"green_min": "eighty"}, format="json").status_code,
            400,
        )
        self.assertEqual(self.client.get("/api/reports/thresholds/").data["green_min"], 80)

    def test_saved_colours_reach_the_screen_and_the_workbook(self):
        self.client.force_authenticate(self.user("hana"))
        saved = self.client.put(
            "/api/reports/thresholds/",
            {
                "green_min": 80,
                "amber_min": 50,
                "on_track_color": "#11AA55",
                "at_risk_color": "#22bb66",
                "lagging_color": "#33cc77",
            },
            format="json",
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.data["on_track_color"], "#11aa55")

        overview = self.client.get("/api/reports/overview/").data
        self.assertEqual(overview["thresholds"]["lagging_color"], "#33cc77")

        # The workbook paints the status column with the same three values.
        response = self.client.get("/api/reports/export/?type=xlsx")
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            styles = archive.read("xl/styles.xml").decode()
        self.assertIn("FF11AA55", styles)
        self.assertIn("FF33CC77", styles)
        self.assertNotIn("__ON_TRACK_FILL__", styles)

    def test_a_colour_that_is_not_hexadecimal_is_refused(self):
        self.client.force_authenticate(self.user("hana"))
        refused = self.client.put(
            "/api/reports/thresholds/",
            {"green_min": 80, "amber_min": 50, "at_risk_color": "orange"},
            format="json",
        )
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(
            self.client.get("/api/reports/thresholds/").data["at_risk_color"], "#d98b2b"
        )

    def test_xlsx_export_is_a_workbook_with_a_frozen_header(self):
        self.client.force_authenticate(self.user("hana"))
        response = self.client.get("/api/reports/export/?type=xlsx")
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml.sheet", response["Content-Type"])
        self.assertIn(".xlsx", response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"PK"))

        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            self.assertIn("xl/worksheets/sheet1.xml", archive.namelist())
            sheet = archive.read("xl/worksheets/sheet1.xml").decode()
            styles = archive.read("xl/styles.xml").decode()

        self.assertIn('state="frozen"', sheet)
        self.assertIn("<autoFilter", sheet)
        self.assertIn("<cols>", sheet)
        self.assertIn("FF14958A", styles)  # on-track fill
        self.assertIn("FFC9453A", styles)  # lagging fill

    def test_date_range_drops_the_weeks_outside_the_period(self):
        self.client.force_authenticate(self.user("hana"))
        week = self.week(2)
        header = self.client.get(
            f"/api/reports/export/?start={week.starts_on}&end={week.ends_on}"
        ).content.decode("utf-8-sig").splitlines()[0]
        self.assertIn("W2", header)
        self.assertNotIn("W1 (", header)
        self.assertNotIn("W12", header)

        backwards = self.client.get(f"/api/reports/export/?start={week.ends_on}&end={week.starts_on}")
        self.assertEqual(backwards.status_code, 400)
        self.assertEqual(self.client.get("/api/reports/export/?start=not-a-date").status_code, 400)

    def test_status_filter_keeps_only_rows_in_the_band(self):
        self.client.force_authenticate(self.user("hana"))
        everything = self.csv_rows()
        for band, label in (("on_track", "On track"), ("at_risk", "At risk"), ("lagging", "Lagging")):
            expected = [row for row in everything if row[-1] == label]
            self.assertEqual(self.csv_rows(f"status={band}"), expected, band)


class WeekCalendarTests(SeededWorkspaceTest):
    def test_week_list_reports_dates_counts_and_who_can_manage(self):
        self.client.force_authenticate(self.user("hana"))
        response = self.client.get("/api/weeks/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["can_manage"])
        self.assertTrue(response.data["today"])
        self.assertEqual(len(response.data["weeks"]), 12)

        first = response.data["weeks"][0]
        self.assertEqual(first["sequence"], 1)
        self.assertEqual(first["state"], "closed")
        self.assertTrue(first["is_closed"])
        self.assertEqual(first["actual_count"], WeeklyActual.objects.filter(week__sequence=1).count())

    def test_read_only_roles_see_the_calendar_but_cannot_change_it(self):
        self.client.force_authenticate(self.user("dawit"))
        listing = self.client.get("/api/weeks/")
        self.assertEqual(listing.status_code, 200)
        self.assertFalse(listing.data["can_manage"])

        blocked = self.client.patch(
            f"/api/weeks/{self.week(6).id}/", {"ends_on": "2026-12-20"}, format="json"
        )
        self.assertEqual(blocked.status_code, 403)

    def test_closing_and_deadline_changes_are_saved_and_audited(self):
        self.client.force_authenticate(self.user("hana"))
        week = self.week(6)
        closing = week.ends_on.isoformat()

        response = self.client.patch(
            f"/api/weeks/{week.id}/",
            {"deadline": closing, "is_closed": True},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        week.refresh_from_db()
        self.assertEqual(week.deadline.date().isoformat(), closing)
        self.assertTrue(week.is_closed)

        entry = AuditLog.objects.filter(action="LOCK", entity_id=f"week:{week.id}").first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.payload["kind"], "week")
        self.assertEqual(entry.payload["week"], 6)
        self.assertFalse(entry.payload["before"]["is_closed"])
        self.assertTrue(entry.payload["after"]["is_closed"])

    def test_a_closing_date_before_the_opening_date_is_rejected(self):
        self.client.force_authenticate(self.user("hana"))
        week = self.week(6)
        response = self.client.patch(
            f"/api/weeks/{week.id}/", {"ends_on": week.starts_on.isoformat()}, format="json"
        )
        self.assertEqual(response.status_code, 200)

        shorter = self.client.patch(
            f"/api/weeks/{week.id}/", {"starts_on": "2026-12-20"}, format="json"
        )
        self.assertEqual(shorter.status_code, 400)
        self.assertEqual(shorter.data["field"], "ends_on")

    def test_two_weeks_cannot_open_on_the_same_day(self):
        self.client.force_authenticate(self.user("hana"))
        taken = self.week(5).starts_on.isoformat()
        response = self.client.patch(
            f"/api/weeks/{self.week(6).id}/", {"starts_on": taken}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["field"], "starts_on")


class ServerPaginationTests(SeededWorkspaceTest):
    def test_the_approval_queue_pages_on_the_server(self):
        self.client.force_authenticate(self.user("abebe"))
        self.client.post(
            f"/api/weeks/{self.open_week().id}/submit/", {"office_id": self.revenue().id}, format="json"
        )

        self.client.force_authenticate(self.user("hana"))
        first = self.client.get("/api/approvals/?status=PENDING&limit=2").data
        self.assertEqual(first["limit"], 2)
        self.assertEqual(first["offset"], 0)
        self.assertEqual(len(first["results"]), 2)
        self.assertGreaterEqual(first["count"], 4)

        second = self.client.get("/api/approvals/?status=PENDING&limit=2&offset=2").data
        self.assertEqual(second["offset"], 2)
        self.assertEqual(second["count"], first["count"])
        self.assertNotEqual(
            [row["id"] for row in first["results"]],
            [row["id"] for row in second["results"]],
        )

    def test_the_history_tab_can_ask_for_two_statuses(self):
        self.client.force_authenticate(self.user("abebe"))
        self.client.post(
            f"/api/weeks/{self.open_week().id}/submit/", {"office_id": self.revenue().id}, format="json"
        )
        approval = Approval.objects.filter(status="PENDING", actual__week=self.open_week()).first()
        self.client.force_authenticate(self.user("hana"))
        self.client.post(
            f"/api/approvals/{approval.id}/decision/", {"decision": "APPROVE"}, format="json"
        )

        response = self.client.get("/api/approvals/?status=APPROVED,REJECTED&limit=50")
        self.assertEqual(response.status_code, 200)
        statuses = {row["status"] for row in response.data["results"]}
        self.assertTrue(statuses)
        self.assertLessEqual(statuses, {"APPROVED", "REJECTED"})

    def test_the_audit_trail_pages_with_the_same_envelope(self):
        self.client.force_authenticate(self.user("admin"))
        self.client.patch(
            f"/api/weeks/{self.week(6).id}/", {"is_locked": True}, format="json"
        )

        response = self.client.get("/api/audit/?limit=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["limit"], 1)
        self.assertEqual(len(response.data["results"]), 1)
        self.assertGreaterEqual(response.data["count"], 1)


class EditPastWeekTests(SeededWorkspaceTest):
    def grant_edit_past(self):
        role = Role.objects.get(name="Office focal person")
        PermissionRule.objects.create(
            role=role, resource="WEEKLY_ACTUAL", action="EDIT_PAST", scope="OWN_OFFICE"
        )

    def test_edit_past_appears_in_the_catalog_with_a_hint(self):
        self.client.force_authenticate(self.user("admin"))
        catalog = self.client.get("/api/bootstrap/").data["permission_catalog"]
        weekly = next(item for item in catalog if item["resource"] == "WEEKLY_ACTUAL")
        action = next(item for item in weekly["actions"] if item["code"] == "EDIT_PAST")
        self.assertEqual(action["label"], "Edit past weeks")
        self.assertTrue(action["hint"])

    def test_a_granted_role_can_correct_a_closed_week_and_is_audited(self):
        self.grant_edit_past()
        self.client.force_authenticate(self.user("abebe"))
        action = self.action("A-REV-1")
        # Week 1 is closed by the calendar; clear the seeded lock so the state under
        # test is “past, unlocked” — exactly what “Edit past weeks” reopens.
        past = self.week(1)
        Week.objects.filter(pk=past.pk).update(is_locked=False)
        before = WeeklyActual.objects.get(action=action, week=past).actual_value

        response = self.client.post(
            "/api/actuals/bulk/",
            {
                "items": [
                    {
                        "action_id": action.id,
                        "week_id": past.id,
                        "actual_value": 42,
                        "variance_remark": "Late field register.",
                    }
                ]
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)

        actual = WeeklyActual.objects.get(action=action, week=past)
        self.assertEqual(float(actual.actual_value), 42)
        self.assertEqual(actual.approval_status, "DRAFT")

        entry = AuditLog.objects.filter(action="EDIT_PAST", resource="WEEKLY_ACTUAL").first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.payload["week"], 1)
        self.assertEqual(entry.payload["before"], float(before))
        self.assertEqual(entry.payload["after"], 42.0)


class LockedWeekTests(SeededWorkspaceTest):
    """A calendar lock freezes the week for every role, super admins included."""

    def lock_week(self, sequence):
        week = self.week(sequence)
        week.is_locked = True
        week.save(update_fields=["is_locked"])
        return week

    def test_a_superuser_cannot_write_to_a_locked_week(self):
        week = self.lock_week(self.open_week().sequence)
        self.client.force_authenticate(self.user("admin"))
        action = self.action("A-REV-1")

        response = self.client.post(
            "/api/actuals/bulk/",
            {"items": [{"action_id": action.id, "week_id": week.id, "actual_value": 9}]},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("locked", str(response.data).lower())

    def test_an_edit_past_holder_cannot_write_to_a_locked_week(self):
        week = self.lock_week(1)
        role = Role.objects.get(name="Office focal person")
        PermissionRule.objects.create(
            role=role, resource="WEEKLY_ACTUAL", action="EDIT_PAST", scope="OWN_OFFICE"
        )
        self.client.force_authenticate(self.user("abebe"))
        action = self.action("A-REV-1")
        before = WeeklyActual.objects.get(action=action, week=week).actual_value

        response = self.client.post(
            "/api/actuals/bulk/",
            {"items": [{"action_id": action.id, "week_id": week.id, "actual_value": 42}]},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("locked", str(response.data).lower())
        self.assertEqual(WeeklyActual.objects.get(action=action, week=week).actual_value, before)

    def test_a_locked_week_cannot_be_submitted(self):
        week = self.lock_week(self.open_week().sequence)
        self.client.force_authenticate(self.user("abebe"))

        response = self.client.post(
            f"/api/weeks/{week.id}/submit/", {"office_id": self.revenue().id}, format="json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("locked", str(response.data).lower())

    def test_the_lock_reaches_bootstrap_and_the_grid_cells(self):
        week = self.lock_week(1)
        self.client.force_authenticate(self.user("hana"))

        bootstrap = self.client.get("/api/bootstrap/").data
        boot_week = next(item for item in bootstrap["weeks"] if item["sequence"] == week.sequence)
        self.assertTrue(boot_week["is_locked"])

        rows = self.client.get("/api/actions/").data["rows"]
        cell = next(row for row in rows if row["code"] == "A-REV-1")["weeks"][0]
        self.assertTrue(cell["locked"])
        self.assertEqual(cell["state"], "closed")


class ReportingWeekEffectsTests(SeededWorkspaceTest):
    def test_reopening_past_week_takes_effect_across_application(self):
        self.client.force_authenticate(self.user("hana"))
        week1 = self.week(1)
        # Week 1 is in the past and closed by the calendar; the seeded lock is not
        # what this test is about.
        Week.objects.filter(pk=week1.pk).update(is_locked=False)

        # Admin reopens week 1
        response = self.client.patch(
            f"/api/weeks/{week1.id}/",
            {"is_closed": False},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["state"], "open")
        self.assertFalse(response.data["is_closed"])

        # Bootstrap should now show week 1 as open and not closed
        bootstrap = self.client.get("/api/bootstrap/").data
        w1_boot = next(w for w in bootstrap["weeks"] if w["sequence"] == 1)
        self.assertEqual(w1_boot["state"], "open")
        self.assertFalse(w1_boot["is_closed"])

        # Actions list should now show week 1 cell as open and not closed
        actions = self.client.get("/api/actions/").data
        w1_cell = actions["rows"][0]["weeks"][0]
        self.assertEqual(w1_cell["sequence"], 1)
        self.assertEqual(w1_cell["state"], "open")
        self.assertFalse(w1_cell["is_closed"])

        # Reset week 1 actual for A-REV-1 to DRAFT
        action = self.action("A-REV-1")
        WeeklyActual.objects.filter(action=action, week=week1).update(approval_status="DRAFT")

        # Now regular focal person can write actuals without EDIT_PAST capability
        self.client.force_authenticate(self.user("abebe"))
        resp = self.client.post(
            "/api/actuals/bulk/",
            {
                "items": [
                    {
                        "action_id": action.id,
                        "week_id": week1.id,
                        "actual_value": 77.0,
                        "variance_remark": "Updated after week reopened.",
                    }
                ]
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        actual = WeeklyActual.objects.get(action=action, week=week1)
        self.assertEqual(float(actual.actual_value), 77.0)

    def test_extending_closing_date_reopens_closed_week(self):
        self.client.force_authenticate(self.user("hana"))
        today = timezone.localdate()
        week1 = self.week(1)
        # Week 1 is closed by the calendar and carries the seeded lock; the lock
        # always wins, so clear it before the closing date is what decides.
        Week.objects.filter(pk=week1.pk).update(is_locked=False)

        response = self.client.patch(
            f"/api/weeks/{week1.id}/",
            {"ends_on": today.isoformat()},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["state"], "open")
        self.assertFalse(response.data["is_closed"])

    def test_empty_deadline_gracefully_defaults_to_end_of_closing_date(self):
        self.client.force_authenticate(self.user("hana"))
        week = self.open_week()
        response = self.client.patch(
            f"/api/weeks/{week.id}/",
            {"deadline": None},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.data["deadline"])

    @patch("django.utils.timezone.localdate", return_value=date(2026, 11, 20))
    def test_opening_upcoming_week_early_takes_effect(self, _mock_today):
        self.client.force_authenticate(self.user("hana"))
        week4 = self.week(4)
        # Week 4 is upcoming
        self.assertEqual(week4.starts_on > timezone.localdate(), True)

        response = self.client.patch(
            f"/api/weeks/{week4.id}/",
            {"is_closed": False},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["state"], "open")
        self.assertFalse(response.data["is_closed"])
        self.assertEqual(response.data["starts_on"], timezone.localdate().isoformat())

        # Check bootstrap reflects week 4 as open
        bootstrap = self.client.get("/api/bootstrap/").data
        w4_boot = next(w for w in bootstrap["weeks"] if w["sequence"] == 4)
        self.assertEqual(w4_boot["state"], "open")
        self.assertFalse(w4_boot["is_closed"])

    def test_resaving_identical_dates_keeps_a_manual_close(self):
        self.client.force_authenticate(self.user("hana"))
        week = self.week(6)
        closed = self.client.patch(f"/api/weeks/{week.id}/", {"is_closed": True}, format="json")
        self.assertEqual(closed.data["state"], "closed")

        # The calendar used to resend every field on save; that must not read
        # as a date change and silently reopen the week.
        again = self.client.patch(
            f"/api/weeks/{week.id}/",
            {
                "starts_on": week.starts_on.isoformat(),
                "ends_on": week.ends_on.isoformat(),
                "deadline": week.deadline.isoformat(),
            },
            format="json",
        )
        self.assertEqual(again.status_code, 200, again.data)
        self.assertEqual(again.data["state"], "closed")
        self.assertTrue(again.data["is_closed"])

    def test_reopening_a_past_week_extends_it_to_today(self):
        self.client.force_authenticate(self.user("hana"))
        week = self.week(1)
        response = self.client.patch(f"/api/weeks/{week.id}/", {"is_closed": False}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["state"], "open")
        self.assertEqual(response.data["ends_on"], timezone.localdate().isoformat())

    def test_moving_the_closing_date_moves_the_deadline(self):
        self.client.force_authenticate(self.user("hana"))
        week = self.week(6)
        new_end = (week.starts_on + timezone.timedelta(days=9)).isoformat()
        response = self.client.patch(f"/api/weeks/{week.id}/", {"ends_on": new_end}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["deadline"][:10], new_end)

    def test_a_lock_survives_a_closing_date_change(self):
        self.client.force_authenticate(self.user("hana"))
        week = self.week(6)
        self.client.patch(f"/api/weeks/{week.id}/", {"is_locked": True}, format="json")
        later = (week.ends_on + timezone.timedelta(days=3)).isoformat()
        response = self.client.patch(f"/api/weeks/{week.id}/", {"ends_on": later}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["is_locked"])
        self.assertTrue(response.data["is_closed"])
        self.assertEqual(response.data["state"], "closed")


class CreateQuarterCommandTests(SeededWorkspaceTest):
    """`create_quarter` adds a quarter with its three months and twelve weeks."""

    def test_a_dry_run_changes_nothing(self):
        before = Quarter.objects.count()
        call_command("create_quarter", "--dry-run", stdout=io.StringIO())
        self.assertEqual(Quarter.objects.count(), before)

    def test_it_writes_three_months_and_four_weeks_to_each(self):
        start = from_ethiopian(2019, 5, 1)  # Tir 1
        call_command("create_quarter", "--start", start.isoformat(), stdout=io.StringIO())
        quarter = Quarter.objects.get(sequence=3)

        self.assertEqual(quarter.months.count(), 3)
        self.assertEqual(quarter.weeks.count(), 12)
        weeks = list(quarter.weeks.order_by("sequence"))
        # Week 1 of every month opens on that month's first day.
        self.assertEqual(weeks[0].starts_on, start)
        self.assertEqual(weeks[0].ends_on, start + timedelta(days=6))
        self.assertEqual(weeks[3].starts_on, start + timedelta(days=21))
        self.assertEqual(weeks[3].ends_on, add_months(start, 1) - timedelta(days=1))
        self.assertEqual(weeks[4].starts_on, add_months(start, 1))
        self.assertEqual([week.month_week for week in weeks[:5]], [1, 2, 3, 4, 1])
        self.assertEqual(weeks[-1].ends_on, add_months(start, 3) - timedelta(days=1))
        self.assertEqual(
            {week.month_id for week in weeks},
            set(quarter.months.values_list("id", flat=True)),
        )

    def test_activation_moves_the_dashboard_to_the_new_quarter(self):
        start = from_ethiopian(2019, 5, 1)
        call_command(
            "create_quarter", "--start", start.isoformat(), "--activate", stdout=io.StringIO()
        )

        self.assertEqual(list(Quarter.objects.filter(is_active=True).values_list("sequence", flat=True)), [3])
        self.client.force_authenticate(self.user("hana"))
        data = self.client.get("/api/weeks/").data
        self.assertEqual(data["quarter"]["label"], "Quarter 3")
        self.assertEqual(len(data["weeks"]), 12)


class PlanningCalendarTests(SeededWorkspaceTest):
    """The calendar screen: what ran, what runs, what comes next, and its rules."""

    def hana(self):
        self.client.force_authenticate(self.user("hana"))

    def test_it_shows_the_active_year_and_where_its_quarters_sit(self):
        self.hana()
        response = self.client.get("/api/calendar/")

        self.assertEqual(response.status_code, 200, response.data)
        year = response.data["years"][0]
        self.assertTrue(year["is_active"])
        self.assertEqual(year["year"], 2019)
        self.assertEqual([quarter["sequence"] for quarter in year["quarters"]], [2])
        self.assertTrue(year["quarters"][0]["is_active"])
        self.assertEqual(year["quarters"][0]["state"], "current")
        self.assertEqual(year["quarters"][0]["weeks"], 12)
        self.assertTrue(response.data["can"]["activate"])

    def test_the_year_is_numbered_by_the_ethiopian_year_it_belongs_to(self):
        """Hamle 1, 2018 to Sene 30, 2019 is budget year 2019, not 2018."""

        self.hana()
        year = self.client.get("/api/calendar/").data["years"][0]

        self.assertEqual(year["year"], 2019)
        self.assertEqual(year["label"], "Fiscal year 2019")
        self.assertEqual(year["start_date"], from_ethiopian(2018, 11, 1).isoformat())
        self.assertEqual(
            year["end_date"], (from_ethiopian(2019, 11, 1) - timedelta(days=1)).isoformat()
        )
        # The dates themselves say the same thing: it opens in 2018 and closes
        # in 2019, and September is where the number changes.
        self.assertEqual(to_ethiopian(date.fromisoformat(year["start_date"])), (2018, 11, 1))
        self.assertEqual(to_ethiopian(date.fromisoformat(year["end_date"])), (2019, 10, 30))

    def test_the_calendar_suggests_the_next_quarter_before_it_exists(self):
        self.hana()
        suggestion = self.client.get("/api/calendar/").data["suggestion"]

        self.assertEqual(suggestion["sequence"], 3)
        # The seeded cycle runs Hidar 1 to Tir 30, so the next one opens Yekatit 1.
        self.assertEqual(suggestion["start"], from_ethiopian(2019, 6, 1).isoformat())
        self.assertEqual(suggestion["end"], (add_months(from_ethiopian(2019, 6, 1), 3) - timedelta(days=1)).isoformat())
        self.assertEqual(suggestion["weeks"], 12)
        self.assertEqual(suggestion["months"], ["Yekatit", "Megabit", "Miazia"])

    def test_a_reader_cannot_add_a_quarter(self):
        self.client.force_authenticate(self.user("abebe"))
        self.assertEqual(self.client.get("/api/calendar/").status_code, 200)
        self.assertEqual(self.client.get("/api/calendar/").data["can"]["create"], False)
        response = self.client.post("/api/calendar/quarters/", {"start": "2027-01-25"}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_a_quarter_arrives_with_its_months_and_weeks(self):
        self.hana()
        start = from_ethiopian(2019, 5, 1).isoformat()
        response = self.client.post("/api/calendar/quarters/", {"start": start}, format="json")

        self.assertEqual(response.status_code, 201, response.data)
        quarter = Quarter.objects.get(sequence=3)
        self.assertEqual(quarter.months.count(), 3)
        self.assertEqual(quarter.weeks.count(), 12)
        self.assertFalse(quarter.is_active)
        self.assertEqual(response.data["suggestion"]["sequence"], 4)
        self.assertEqual(
            sorted(item["sequence"] for item in response.data["years"][0]["quarters"]), [2, 3]
        )

    def test_a_new_quarter_can_take_over_the_dashboard(self):
        self.hana()
        response = self.client.post(
            "/api/calendar/quarters/",
            {"start": from_ethiopian(2019, 5, 1).isoformat(), "activate": True},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["active_quarter_id"], Quarter.objects.get(sequence=3).id)
        self.assertEqual(list(Quarter.objects.filter(is_active=True).values_list("sequence", flat=True)), [3])

        data = self.client.get("/api/weeks/").data
        self.assertEqual(data["quarter"]["label"], "Quarter 3")
        self.assertTrue(
            AuditLog.objects.filter(resource="PLANNING_CALENDAR", action="CREATE").exists()
        )

    def test_switching_to_an_existing_quarter_is_audited(self):
        self.hana()
        upcoming = Quarter.objects.create(
            fiscal_year=FiscalYear.objects.get(year=2019),
            label="Quarter 3",
            cycle_label="3rd 90-day cycle",
            sequence=3,
            start_date=date(2027, 1, 25),
            end_date=date(2027, 4, 18),
            is_active=False,
        )
        response = self.client.post(f"/api/calendar/quarters/{upcoming.id}/activate/", {}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["active_quarter_id"], upcoming.id)
        self.assertFalse(Quarter.objects.filter(sequence=2, is_active=True).exists())
        self.assertTrue(FiscalYear.objects.get(year=2019).is_active)
        self.assertTrue(
            AuditLog.objects.filter(resource="PLANNING_CALENDAR", action="ACTIVATE").exists()
        )

    def test_activating_needs_the_activate_permission(self):
        self.client.force_authenticate(self.user("dawit"))
        quarter = Quarter.objects.get(sequence=2)
        response = self.client.post(f"/api/calendar/quarters/{quarter.id}/activate/", {}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_a_year_can_be_opened_before_its_first_quarter(self):
        self.hana()
        response = self.client.post("/api/calendar/years/", {"year": 2020}, format="json")

        self.assertEqual(response.status_code, 201, response.data)
        year = FiscalYear.objects.get(year=2020)
        # The demo year opens on Hamle 1, so the year named 2020 covers Hamle
        # 2019 to Sene 2020 — the budget year, not the calendar year.
        self.assertEqual(year.start_date, from_ethiopian(2019, 11, 1))
        self.assertEqual(year.end_date, from_ethiopian(2020, 11, 1) - timezone.timedelta(days=1))
        self.assertFalse(year.is_active)
        self.assertEqual(
            [item["year"] for item in response.data["years"]], [2020, 2019]
        )

    def test_the_deadline_setting_reaches_the_weeks_it_writes(self):
        self.hana()
        response = self.client.put(
            "/api/calendar/settings/", {"deadline_hour": 18, "quarters_per_year": 6}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["settings"]["deadline_hour"], 18)

        start = from_ethiopian(2019, 5, 1)
        created = self.client.post("/api/calendar/quarters/", {"start": start.isoformat()}, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        self.assertEqual(created.data["quarter"]["weeks"], 12)
        quarter = Quarter.objects.get(sequence=3)
        # The months decide the closing date, never a week count.
        self.assertEqual(quarter.end_date, add_months(start, 3) - timedelta(days=1))
        self.assertEqual(quarter.weeks.count(), 12)
        self.assertEqual(timezone.localtime(quarter.weeks.first().deadline).hour, 18)
        self.assertTrue(
            AuditLog.objects.filter(resource="PLANNING_CALENDAR", action="UPDATE").exists()
        )

    def test_the_year_start_setting_moves_the_next_fiscal_year(self):
        self.hana()
        self.client.put(
            "/api/calendar/settings/", {"year_start_month": 7, "year_start_day": 1}, format="json"
        )
        response = self.client.post("/api/calendar/quarters/", {"year": 2020}, format="json")

        self.assertEqual(response.status_code, 201, response.data)
        year = FiscalYear.objects.get(year=2020)
        # Megabit opens after the Ethiopian new year, so the year named 2020 is
        # the one that starts in 2020.
        self.assertEqual(year.start_date, from_ethiopian(2020, 7, 1))
        self.assertEqual(year.end_date, from_ethiopian(2021, 7, 1) - timezone.timedelta(days=1))

    def test_a_setting_outside_its_range_is_refused(self):
        self.hana()
        response = self.client.put("/api/calendar/settings/", {"deadline_hour": 40}, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["field"], "deadline_hour")
        self.assertEqual(self.client.get("/api/calendar/settings/").data["settings"]["deadline_hour"], 23)

    def test_a_quarter_number_beyond_the_year_is_refused(self):
        self.hana()
        response = self.client.post(
            "/api/calendar/quarters/", {"start": "2027-01-25", "sequence": 9}, format="json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["field"], "sequence")
        self.assertFalse(Quarter.objects.filter(sequence=9).exists())

    def test_the_dashboard_follows_the_dates_once_a_quarter_ends(self):
        """The flag on a finished quarter cannot hold the workspace back."""

        self.hana()
        today = timezone.localdate()
        year = FiscalYear.objects.get(year=2019)
        # Quarter 2 is the flagged one; pull it into the past so its run is over.
        Quarter.objects.filter(sequence=2).update(
            start_date=today - timedelta(days=120),
            end_date=today - timedelta(days=10),
            is_active=True,
        )
        running = Quarter.objects.create(
            fiscal_year=year,
            label="Quarter 3",
            cycle_label="3rd 90-day cycle",
            sequence=3,
            start_date=today - timedelta(days=3),
            end_date=today + timedelta(days=60),
        )

        data = self.client.get("/api/calendar/").data
        self.assertEqual(data["active_quarter_id"], running.id)
        self.assertEqual(data["years"][0]["year"], 2019)
        finished = next(item for item in data["years"][0]["quarters"] if item["sequence"] == 2)
        self.assertFalse(finished["is_active"])
        self.assertTrue(finished["is_pinned"])
        self.assertEqual(finished["state"], "past")
        self.assertEqual(self.client.get("/api/weeks/").data["quarter"]["label"], "Quarter 3")

    def test_a_finished_quarter_cannot_be_opened(self):
        self.hana()
        quarter = Quarter.objects.get(sequence=2)
        Quarter.objects.filter(pk=quarter.pk).update(
            start_date=date(2026, 1, 5), end_date=date(2026, 3, 29)
        )

        response = self.client.post(f"/api/calendar/quarters/{quarter.id}/activate/", {}, format="json")

        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(response.data["field"], "quarter")

    def test_week_one_of_each_month_opens_on_its_first_day(self):
        """The weeks are the calendar's, not an arithmetic guess from the start."""

        quarter = Quarter.objects.get(sequence=2)
        weeks = list(quarter.weeks.order_by("sequence"))
        start = quarter.start_date
        self.assertEqual(start, from_ethiopian(2019, 2, 1))
        self.assertEqual(quarter.months.count(), 3)
        self.assertEqual(len(weeks), 12)

        first = weeks[0]
        self.assertEqual((first.starts_on, first.ends_on), (start, start + timedelta(days=6)))
        # Week 4 takes the two days the four sevens leave in a 30-day month.
        self.assertEqual(weeks[3].ends_on, add_months(start, 1) - timedelta(days=1))
        # …and the second month restarts at day 1 with its own week 1.
        self.assertEqual((weeks[4].starts_on, weeks[4].month_week), (add_months(start, 1), 1))

        today = timezone.localdate()
        holding = next(week for week in weeks if week.starts_on <= today <= week.ends_on)
        self.assertEqual(week_of_quarter(quarter, today), holding.sequence)
        self.assertEqual(week_of_quarter(quarter, start), 1)


class PlanCreationAndSubCityAdminTests(SeededWorkspaceTest):
    def test_action_create_preserves_zero_weeks_and_uses_selected_quarter_id(self):
        hana = self.user("hana")
        self.client.force_authenticate(hana)
        target_quarter = Quarter.objects.filter(fiscal_year__tenant=hana.tenant).exclude(is_active=True).first()
        if target_quarter is None:
            target_quarter = Quarter.objects.filter(fiscal_year__tenant=hana.tenant).first()
        self.assertIsNotNone(target_quarter)
        office = self.revenue()
        weekly_plans = {str(seq): (10 if seq <= 10 else 0) for seq in range(1, 13)}
        res = self.client.post(
            "/api/actions/create/",
            {
                "office_id": office.id,
                "quarter_id": target_quarter.id,
                "goal": "Tax Modernization",
                "vision": "Digital Receipts",
                "action": "Deploy POS Terminals",
                "unit_code": "COUNT",
                "target": 100,
                "weekly_plans": weekly_plans,
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        action_id = res.data["id"]
        self.assertTrue(PeriodAllocation.objects.filter(action_id=action_id, quarter=target_quarter).exists())
        saved_weeks = {
            wa.week.sequence: float(wa.planned_value)
            for wa in WeeklyActual.objects.filter(action_id=action_id, week__quarter=target_quarter)
        }
        self.assertEqual(len(saved_weeks), 12)
        self.assertEqual(saved_weeks[11], 0.0)
        self.assertEqual(saved_weeks[12], 0.0)
        self.assertEqual(sum(saved_weeks.values()), 100.0)

    def test_new_subcity_admin_can_build_cluster_office_and_plan_from_scratch(self):
        self.client.force_authenticate(self.user("admin"))
        # 1. Create a brand new sub-city
        sc_res = self.client.post("/api/subcities/", {"name": "Kirkos Sub-City", "code": "KIR"}, format="json")
        self.assertEqual(sc_res.status_code, 201, sc_res.data)
        subcity_id = sc_res.data["id"]

        # 2. Sub-city administrator role is available
        roles_res = self.client.get("/api/roles/")
        self.assertEqual(roles_res.status_code, 200)
        sca_role = next((r for r in roles_res.data if r["name"] == "Sub-city administrator"), None)
        self.assertIsNotNone(sca_role)

        # 3. Create a Sub-city Administrator for the new sub-city
        user_res = self.client.post(
            "/api/users/",
            {
                "username": "kirkos_admin",
                "name": "Kirkos Admin",
                "password": "password123",
                "subcity_id": subcity_id,
                "role_id": sca_role["id"],
            },
            format="json",
        )
        self.assertEqual(user_res.status_code, 201, user_res.data)
        kirkos_admin = User.objects.get(username="kirkos_admin")

        # 4. Log in as kirkos_admin: starts with 0 clusters & 0 offices, creates Cluster -> Office -> Plan
        self.client.force_authenticate(kirkos_admin)
        self.assertEqual(self.client.get("/api/clusters/").data["count"], 0)
        self.assertEqual(self.client.get("/api/offices/").data["count"], 0)

        cl_res = self.client.post("/api/clusters/", {"name": "Economic Cluster", "subcity_id": subcity_id}, format="json")
        self.assertEqual(cl_res.status_code, 201, cl_res.data)
        cluster_id = cl_res.data["id"]

        off_res = self.client.post("/api/offices/", {"name": "Trade Office", "cluster_id": cluster_id}, format="json")
        self.assertEqual(off_res.status_code, 201, off_res.data)
        office_id = off_res.data["id"]

        act_res = self.client.post(
            "/api/actions/create/",
            {
                "office_id": office_id,
                "goal": "Market Stabilization",
                "action": "Inspect 120 Shops",
                "unit_code": "COUNT",
                "target": 120,
                "weekly_plans": {str(i): 10 for i in range(1, 13)},
            },
            format="json",
        )
        self.assertEqual(act_res.status_code, 201, act_res.data)
        self.assertEqual(act_res.data["office_id"], office_id)

        # 5. Submit and approve, then amend the plan back to DRAFT
        sub_res = self.client.post("/api/plan/submissions/", {"quarter_id": Quarter.objects.filter(fiscal_year__tenant=kirkos_admin.tenant, is_active=True).first().id}, format="json")
        self.assertEqual(sub_res.status_code, 200, sub_res.data)
        amend_res = self.client.post(
            "/api/plan/submissions/amend/",
            {"quarter_id": Quarter.objects.filter(fiscal_year__tenant=kirkos_admin.tenant, is_active=True).first().id, "reason": "Adjust Q2 targets"},
            format="json",
        )
        self.assertEqual(amend_res.status_code, 200, amend_res.data)
        self.assertEqual(amend_res.data["reopened_count"], 1)
        self.assertEqual(amend_res.data["results"][0]["status"], "DRAFT")


class OfficeWoredaAutoMappingAndSelectiveActionTests(SeededWorkspaceTest):
    def test_new_office_auto_maps_existing_woredas_and_selective_action_activation(self):
        self.client.force_authenticate(self.user("hana"))
        rev = self.revenue()
        # Batch-create 3 template Woredas under Revenue office
        batch = self.client.post(
            "/api/woredas/batch/",
            {
                "office_id": rev.id,
                "items": [
                    {"name": "Woreda 01", "code": "W01"},
                    {"name": "Woreda 02", "code": "W02"},
                    {"name": "Woreda 03", "code": "W03"},
                ],
            },
            format="json",
        )
        self.assertEqual(batch.status_code, 201, batch.data)

        # Creating a new Office in the same cluster should auto-map Woreda 01..03
        off_res = self.client.post(
            "/api/offices/",
            {"name": "New Test Office", "cluster_id": rev.cluster_id},
            format="json",
        )
        self.assertEqual(off_res.status_code, 201, off_res.data)
        new_office_id = off_res.data["id"]

        woredas_res = self.client.get(f"/api/woredas/?office={new_office_id}")
        self.assertEqual(woredas_res.status_code, 200)
        mapped = woredas_res.data["results"]
        mapped_names = {w["name"] for w in mapped}
        self.assertTrue({"Woreda 01", "Woreda 02", "Woreda 03"}.issubset(mapped_names))

        # 1. Office-level action should have no woreda breakdown
        office_act = self.client.post(
            "/api/actions/create/",
            {
                "office_id": new_office_id,
                "execution_level": "OFFICE",
                "goal": "Office Goal",
                "action": "Office Only Task",
                "unit_code": "COUNT",
                "target": 12,
            },
            format="json",
        )
        self.assertEqual(office_act.status_code, 201, office_act.data)

        # 2. Woreda-level action activating only a subset (2 of the 3 Woredas)
        subset_ids = [mapped[0]["id"], mapped[2]["id"]]
        woreda_act = self.client.post(
            "/api/actions/create/",
            {
                "office_id": new_office_id,
                "execution_level": "WOREDA",
                "woreda_ids": subset_ids,
                "goal": "Woreda Goal",
                "action": "Selective Woreda Task",
                "unit_code": "COUNT",
                "target": 20,
            },
            format="json",
        )
        self.assertEqual(woreda_act.status_code, 201, woreda_act.data)

        rows_res = self.client.get(f"/api/actions/?office={new_office_id}")
        self.assertEqual(rows_res.status_code, 200)
        by_title = {r["action"]: r for r in rows_res.data["rows"]}
        self.assertFalse(by_title["Office Only Task"]["has_woreda_breakdown"])
        self.assertEqual(by_title["Office Only Task"]["activated_woreda_ids"], [])
        self.assertTrue(by_title["Selective Woreda Task"]["has_woreda_breakdown"])
        self.assertEqual(set(by_title["Selective Woreda Task"]["activated_woreda_ids"]), set(subset_ids))

        # 3. Assign Woredas to already-added Office-level action via PATCH
        office_act_id = by_title["Office Only Task"]["id"]
        patch_res = self.client.patch(
            f"/api/actions/{office_act_id}/",
            {"execution_level": "WOREDA", "woreda_ids": [mapped[0]["id"], mapped[1]["id"]]},
            format="json",
        )
        self.assertEqual(patch_res.status_code, 200, patch_res.data)
        rows_after = {r["action"]: r for r in self.client.get(f"/api/actions/?office={new_office_id}").data["rows"]}
        self.assertTrue(rows_after["Office Only Task"]["has_woreda_breakdown"])
        self.assertEqual(set(rows_after["Office Only Task"]["activated_woreda_ids"]), {mapped[0]["id"], mapped[1]["id"]})

        # 4. Sync Woreda mapping on Office (keep only W01 and W02)
        sync_res = self.client.post(
            "/api/woredas/sync-mapping/",
            {"office_id": new_office_id, "codes": ["W01", "W02"]},
            format="json",
        )
        self.assertEqual(sync_res.status_code, 200, sync_res.data)
        self.assertEqual(sync_res.data["count"], 2)

        # 5. Creating a Woreda auto-propagates to all scoped Offices
        cw_res = self.client.post(
            "/api/woredas/",
            {"name": "Woreda 15", "name_am": "ወረዳ 15", "code": "W15"},
            format="json",
        )
        self.assertEqual(cw_res.status_code, 201, cw_res.data)
        created_wid = cw_res.data["id"]
        self.assertTrue(
            any(w["code"] == "W15" for w in self.client.get(f"/api/woredas/?office={new_office_id}").data["results"])
        )
        self.assertTrue(
            any(w["code"] == "W15" for w in self.client.get(f"/api/woredas/?office={rev.id}").data["results"])
        )

        # 6. Editing a Woreda auto-propagates across all Offices
        uw_res = self.client.patch(
            f"/api/woredas/{created_wid}/",
            {"name": "Special Woreda 15", "name_am": "ልዩ ወረዳ 15", "code": "SW15"},
            format="json",
        )
        self.assertEqual(uw_res.status_code, 200, uw_res.data)
        self.assertTrue(
            any(w["name"] == "Special Woreda 15" and w["code"] == "SW15" for w in self.client.get(f"/api/woredas/?office={new_office_id}").data["results"])
        )

        # 7. Quarter 3 starts empty of Goals/Actions by default, and migrates Goal/Objective/Action (partial) cleanly
        fy = Quarter.objects.filter(fiscal_year__tenant=self.user("hana").tenant, is_active=True).first().fiscal_year
        q2 = Quarter.objects.filter(fiscal_year=fy).order_by("sequence").last()
        q3 = Quarter.objects.create(
            fiscal_year=fy,
            label="Quarter 3",
            cycle_label="3ኛ ሩብ ዓመት",
            sequence=3,
            start_date=date(2026, 4, 1),
            end_date=date(2026, 6, 30),
            is_active=False,
        )
        q3_rows = self.client.get(f"/api/actions/?quarter={q3.id}&office={new_office_id}").data["rows"]
        self.assertEqual(len(q3_rows), 0)

        mig_res = self.client.post(
            "/api/plan/migrate-quarter/",
            {"target_quarter_id": q3.id, "source_quarter_id": q2.id, "action_ids": [office_act_id]},
            format="json",
        )
        self.assertEqual(mig_res.status_code, 200, mig_res.data)
        self.assertEqual(mig_res.data["migrated_goals"], 1)
        self.assertEqual(mig_res.data["migrated_actions"], 1)
        q3_after = self.client.get(f"/api/actions/?quarter={q3.id}&office={new_office_id}").data["rows"]
        self.assertEqual(len(q3_after), 1)
        self.assertEqual(q3_after[0]["target"], 0.0)
        self.assertFalse(q3_after[0]["has_woreda_breakdown"])




