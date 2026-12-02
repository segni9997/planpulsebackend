"""Tests for Woreda management, Office/Woreda execution consolidation, uncapped weighted math, AI analytics & configurable exports."""

from datetime import timedelta
from decimal import Decimal
import io
import zipfile

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import PermissionRule, Role, RoleAssignment, User
from organization.models import Cluster, Office, SubCity, Tenant, Woreda
from planning.models import ActionItem, FiscalYear, Goal, MeasurementUnit, Month, Quarter, Week, WeeklyActual


class WoredaAnalyticsAndExportTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Test Bureau", slug="test-bureau")
        self.subcity = SubCity.objects.create(tenant=self.tenant, name="SubCity A", code="SA")
        self.cluster = Cluster.objects.create(tenant=self.tenant, subcity=self.subcity, name="Cluster 1", sort_order=1)
        self.office_a = Office.objects.create(tenant=self.tenant, cluster=self.cluster, code="OA", name="Office A")
        self.office_b = Office.objects.create(tenant=self.tenant, cluster=self.cluster, code="OB", name="Office B")

        self.admin = User.objects.create_superuser("admin_t", "a@test.org", "pass", tenant=self.tenant)
        self.focal_role = Role.objects.create(tenant=self.tenant, name="Focal")
        for res, act in [("WOREDA", "VIEW"), ("SUMMARY_REPORT", "VIEW"), ("PLAN", "VIEW")]:
            PermissionRule.objects.create(role=self.focal_role, resource=res, action=act, scope="OWN_OFFICE")
        self.focal_user = User.objects.create_user("focal_a", "f@test.org", "pass", tenant=self.tenant, office=self.office_a)
        RoleAssignment.objects.create(user=self.focal_user, role=self.focal_role, office=self.office_a)

        today = timezone.localdate()
        self.fy = FiscalYear.objects.create(
            tenant=self.tenant,
            year=2019,
            label="2019",
            start_date=today - timedelta(days=30),
            end_date=today + timedelta(days=330),
            is_active=True,
        )
        self.quarter = Quarter.objects.create(
            fiscal_year=self.fy,
            sequence=1,
            label="Q1",
            start_date=today - timedelta(days=14),
            end_date=today + timedelta(days=76),
            is_active=True,
        )
        self.month = Month.objects.create(quarter=self.quarter, sequence=1, name="Tikimt")
        self.weeks = []
        for seq in range(1, 5):
            ws = self.quarter.start_date + timedelta(days=(seq - 1) * 7)
            we = ws + timedelta(days=6)
            self.weeks.append(
                Week.objects.create(
                    quarter=self.quarter,
                    month=self.month,
                    sequence=seq,
                    month_week=seq,
                    starts_on=ws,
                    ends_on=we,
                    deadline=timezone.now(),
                    is_closed=False,
                )
            )
        self.unit = MeasurementUnit.objects.create(code="COUNT", label="Count", symbol="#")
        self.goal_a = Goal.objects.create(tenant=self.tenant, office=self.office_a, code="GA", title="Goal A")
        self.goal_b = Goal.objects.create(tenant=self.tenant, office=self.office_b, code="GB", title="Goal B")

        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def test_woreda_crud_duplicate_and_delete_protection(self):
        res1 = self.client.post("/api/woredas/", {"name": "Woreda 01", "office_id": self.office_a.id}, format="json")
        self.assertEqual(res1.status_code, 201)
        w1_id = res1.data["id"]

        # Duplicate under same office rejected
        dup = self.client.post("/api/woredas/", {"name": "woreda 01", "office_id": self.office_a.id}, format="json")
        self.assertEqual(dup.status_code, 400)

        # Same name under different office allowed
        res2 = self.client.post("/api/woredas/", {"name": "Woreda 01", "office_id": self.office_b.id}, format="json")
        self.assertEqual(res2.status_code, 201)

        # Link action -> delete blocked
        ActionItem.objects.create(
            goal=self.goal_a,
            execution_level="WOREDA",
            woreda_id=w1_id,
            code="A1",
            title="Woreda Task",
            unit=self.unit,
            planned_target=Decimal("50"),
        )
        del_blocked = self.client.delete(f"/api/woredas/{w1_id}/")
        self.assertEqual(del_blocked.status_code, 400)

    def test_uncapped_weighted_math_and_no_double_counting(self):
        w1 = Woreda.objects.create(tenant=self.tenant, office=self.office_a, name="Woreda 01")
        # Office A has 1 Office-level action (planned 50, actual 60) + 1 Woreda-level action (planned 50, actual 60) -> 120 / 100 = 120%
        act_a_off = ActionItem.objects.create(goal=self.goal_a, execution_level="OFFICE", code="A1", title="Off A", unit=self.unit, planned_target=Decimal("50"))
        act_a_wor = ActionItem.objects.create(goal=self.goal_a, execution_level="WOREDA", woreda=w1, code="A2", title="Wor A", unit=self.unit, planned_target=Decimal("50"))
        # Office B has 1 Office-level action (planned 200, actual 150) -> 75%
        act_b = ActionItem.objects.create(goal=self.goal_b, execution_level="OFFICE", code="B1", title="Off B", unit=self.unit, planned_target=Decimal("200"))

        WeeklyActual.objects.create(action=act_a_off, week=self.weeks[0], planned_value=Decimal("50"), actual_value=Decimal("60"))
        WeeklyActual.objects.create(action=act_a_wor, week=self.weeks[0], planned_value=Decimal("50"), actual_value=Decimal("60"))
        WeeklyActual.objects.create(action=act_b, week=self.weeks[0], planned_value=Decimal("200"), actual_value=Decimal("150"))

        res = self.client.get("/api/reports/analytics/?level=overall")
        self.assertEqual(res.status_code, 200)
        # Combined: (120 + 150) / (100 + 200) = 270 / 300 = 90.0%
        self.assertEqual(res.data["summary"]["total_planned"], 300.0)
        self.assertEqual(res.data["summary"]["total_actual"], 270.0)
        self.assertEqual(res.data["summary"]["achievement_pct"], 90.0)
        # Office A uncapped > 100%
        off_a = next(o for o in res.data["offices"] if o["id"] == self.office_a.id)
        self.assertEqual(off_a["achievement_pct"], 120.0)
        # Insufficient history (< 2 reported weeks) -> forecast disabled
        self.assertFalse(res.data["forecast"]["available"])

        # Role scoping: focal_user only sees Office A
        self.client.force_authenticate(user=self.focal_user)
        scoped_res = self.client.get("/api/reports/analytics/?level=overall")
        self.assertEqual(scoped_res.status_code, 200)
        self.assertEqual(len(scoped_res.data["offices"]), 1)
        self.assertEqual(scoped_res.data["summary"]["achievement_pct"], 120.0)

    def test_configurable_exports_and_dynamic_toc(self):
        res_html = self.client.get("/api/reports/export/?type=pdf&sections=cover_page,table_of_contents,woreda_analysis,conclusion")
        self.assertEqual(res_html.status_code, 200)
        html = res_html.content.decode("utf-8")
        self.assertIn("የወረዳ አፈጻጸም ትንተና", html)
        self.assertIn("መደምደሚያ", html)
        self.assertNotIn("ማጠቃለያ መግለጫ", html)

        res_docx = self.client.get("/api/reports/export/?type=docx&sections=table_of_contents,overall_summary,conclusion")
        self.assertEqual(res_docx.status_code, 200)
        z = zipfile.ZipFile(io.BytesIO(res_docx.content))
        doc_xml = z.read("word/document.xml").decode("utf-8")
        self.assertIn("አጠቃላይ የአፈጻጸም ማጠቃለያ", doc_xml)
        self.assertIn("Ebrima", doc_xml)

        res_xlsx = self.client.get("/api/reports/export/?type=xlsx&workbook=1")
        self.assertEqual(res_xlsx.status_code, 200)
        zx = zipfile.ZipFile(io.BytesIO(res_xlsx.content))
        wb_xml = zx.read("xl/workbook.xml").decode("utf-8")
        self.assertIn("Woreda Breakdown", wb_xml)

    def test_batch_woredas_and_woreda_entry_rollup_as_focal_person(self):
        # Batch create Woredas under Office A
        batch_res = self.client.post(
            "/api/woredas/batch/",
            {
                "office_id": self.office_a.id,
                "items": [
                    {"name": "Woreda 10", "name_am": "ወረዳ 10", "code": "W10"},
                    {"name": "Woreda 11", "name_am": "ወረዳ 11", "code": "W11"},
                ],
            },
            format="json",
        )
        self.assertEqual(batch_res.status_code, 201)
        self.assertEqual(batch_res.data["created"], 2)
        w10_id = batch_res.data["results"][0]["id"]
        w11_id = batch_res.data["results"][1]["id"]

        # Duplicate in batch rejected
        dup_batch = self.client.post(
            "/api/woredas/batch/",
            {"office_id": self.office_a.id, "items": [{"name": "Woreda 10"}]},
            format="json",
        )
        self.assertEqual(dup_batch.status_code, 400)

        # Grant focal_user PLAN.UPDATE and WEEKLY_ACTUAL.CREATE/UPDATE
        PermissionRule.objects.create(role=self.focal_role, resource="PLAN", action="UPDATE", scope="OWN_OFFICE")
        PermissionRule.objects.create(role=self.focal_role, resource="WEEKLY_ACTUAL", action="CREATE", scope="OWN_OFFICE")
        PermissionRule.objects.create(role=self.focal_role, resource="WEEKLY_ACTUAL", action="UPDATE", scope="OWN_OFFICE")

        act = ActionItem.objects.create(
            goal=self.goal_a,
            execution_level="OFFICE",
            code="A-EXP",
            title="Expandable Office Task",
            unit=self.unit,
            planned_target=Decimal("100"),
        )
        self.client.force_authenticate(user=self.focal_user)
        save_res = self.client.post(
            "/api/woredas/entries/bulk/",
            {
                "items": [
                    {
                        "action_id": act.id,
                        "woreda_id": w10_id,
                        "week_id": self.weeks[2].id,
                        "planned_value": 40,
                        "actual_value": 50,
                    },
                    {
                        "action_id": act.id,
                        "woreda_id": w11_id,
                        "week_id": self.weeks[2].id,
                        "planned_value": 60,
                        "actual_value": 75,
                    },
                ]
            },
            format="json",
        )
        self.assertEqual(save_res.status_code, 200)
        self.assertEqual(save_res.data["saved"], 2)

        # Parent WeeklyActual must equal 40+60=100 planned and 50+75=125 actual (125%)
        parent = WeeklyActual.objects.get(action=act, week=self.weeks[2])
        self.assertEqual(parent.planned_value, Decimal("100.00"))
        self.assertEqual(parent.actual_value, Decimal("125.00"))

        analytics = self.client.get("/api/reports/analytics/?level=office").data
        self.assertEqual(analytics["summary"]["total_actual"], 125.0)
        self.assertEqual(analytics["summary"]["achievement_pct"], 125.0)
        self.assertEqual(len(analytics["woredas"]), 2)
