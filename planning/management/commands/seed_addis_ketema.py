"""Reset operational data (keeping superuser admin) and seed Addis Ketema Sub-City (9 clusters, 33 offices) with Q1 replica + Q2 Plan & Reports."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.models import AuditLog, Language, PermissionRule, Role, RoleAssignment, Translation, User
from accounts.scoping import ensure_subcity_admin_role
from organization.models import Cluster, Office, SubCity, Tenant, Woreda
from planning.ethiopian import MONTHS, add_months, from_ethiopian
from planning.models import (
    ActionItem,
    Approval,
    FiscalYear,
    Goal,
    MeasurementUnit,
    Month,
    PeriodAllocation,
    PlanSubmission,
    Quarter,
    Week,
    WeeklyActual,
    WoredaWeeklyEntry,
)

CLUSTER_COLORS = ["teal", "blue", "amber", "violet", "rose", "teal", "blue", "amber", "violet"]

CLUSTER_SUPER_ADMIN_RULES = {
    "PLAN": ["VIEW", "CREATE", "UPDATE", "DELETE", "SUBMIT"],
    "WEEKLY_ACTUAL": ["VIEW", "CREATE", "UPDATE", "DELETE", "SUBMIT", "LOCK", "EDIT_PAST"],
    "APPROVAL": ["VIEW_QUEUE", "APPROVE", "REJECT"],
    "SUMMARY_REPORT": ["VIEW", "EXPORT"],
    "DETAILED_RECORD": ["VIEW", "EXPORT"],
    "ROLE_PERMISSION": ["VIEW", "CREATE", "UPDATE", "DELETE", "ASSIGN", "UNLOCK"],
    "ORG_STRUCTURE": ["VIEW", "CREATE", "UPDATE", "DELETE"],
    "AUDIT_LOG": ["VIEW", "EXPORT"],
    "PLANNING_CALENDAR": ["VIEW"],
}


def ensure_cluster_super_admin_role(tenant: Tenant) -> Role:
    role, _ = Role.objects.get_or_create(
        tenant=tenant,
        name="Cluster super admin",
        defaults={
            "description": "Full administrative and operational control within assigned cluster(s).",
            "is_system": True,
            "is_superuser_role": False,
        },
    )
    for resource, actions in CLUSTER_SUPER_ADMIN_RULES.items():
        for action in actions:
            PermissionRule.objects.get_or_create(
                role=role,
                resource=resource,
                action=action,
                defaults={"scope": "OWN_CLUSTER"},
            )
    return role


# Exact 9 Clusters, 33 Offices, Goals and Actions from the user's CSV seed
ADDIS_KETEMA_STRUCTURE = [
    {
        "cluster": ("Revenue, Finance & Project Works Cluster", "የገቢ፣ ፋይናንስና ፕሮጀክት ሥራዎች ክላስተር"),
        "offices": [
            {
                "office": ("Revenue Office", "ገቢ", "REV", 12000000, "ETB"),
                "goals": [
                    ("ግብ1፡-", ["ተግባር 1፡-", "ተግባር2፡-"]),
                    ("ግብ2፡-", ["ተግባር 1፡-"]),
                ],
            },
            {
                "office": ("Finance Office", "ፋይናንስ", "FIN", 120, "COUNT"),
                "goals": [
                    ("ግብ1፡-", ["ተግባር 1፡-"]),
                    ("ግብ2፡-", ["ተግባር 1፡-"]),
                ],
            },
            {
                "office": ("Design & Construction", "ዲዛይን እና ግንባታ", "DSN", 48, "COUNT"),
                "goals": [
                    ("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-"]),
                ],
            },
            {
                "office": ("Housing Administration", "ቤቶች አስተዳደር", "HSG", 240, "COUNT"),
                "goals": [
                    ("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-"]),
                ],
            },
            {
                "office": ("Land Development & Administration", "መሬት ልማት እና አስተዳደር", "LND", 180, "COUNT"),
                "goals": [
                    ("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-"]),
                ],
            },
            {
                "office": ("Early Childhood Program", "የቀዳማይ ልጅነት ፕሮግራም", "ECD", 60, "COUNT"),
                "goals": [
                    ("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-", ("ተግባር 1፡-", "leyunete")]),
                ],
            },
        ],
    },
    {
        "cluster": ("Volunteerism, Green Legacy, Dependency Reduction & Communication Cluster", "በጎ ፈቃድ፣ አረንጓዴ አሻራ፣ ልመናና ተረጂነት ቅነሳ እና ኮሚኒኬሽን (ክላስተር)"),
        "offices": [
            {
                "office": ("Public Participation & Volunteer Coordination", "የህብረተሰብ ተሳትፎ እና በጎ ፈቃድ ማስተባበሪያ", "VOL", 360, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-"])],
            },
            {
                "office": ("Urban Beautification & Green Development", "ከተማ ውበትና አረንጓዴ ልማት", "GRN", 120, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-"])],
            },
            {
                "office": ("Communication Office", "ኮሚኒኬሽን", "COM", 96, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-"])],
            },
            {
                "office": ("Begging & Dependency Reduction", "ልመና እና ተረጂነት ቅነሳ", "DEP", 120, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-"])],
            },
            {
                "office": ("Culture & Tourism", "ባህል እና ቱሪዝም", "CLT", 72, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-"])],
            },
        ],
    },
    {
        "cluster": ("Cost of Living Stabilization, Trade System & Addis Ababa Tamirt Cluster", "የኑሮ ውድነት ማረጋጋት፣ የንግድ ሥርዓት መግራትና አዲስ አበባ ታምርት /ክሊስተር/"),
        "offices": [
            {
                "office": ("Industry Development", "ኢንዱስትሪ ልማት", "IND", 84, "COUNT"),
                "goals": [("ግብ1፡-", [("ተግባር 1፡-", "report betefetebet ena kelaseter"), "ተግባር 1፡-"])],
            },
            {
                "office": ("Cooperatives Office", "ህብረት ስራ", "COP", 120, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-"])],
            },
            {
                "office": ("Trade Office", "ንግድ", "TRD", 600, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-"])],
            },
            {
                "office": ("Plan & Development", "ፕላን እና ልማት", "PLN", 48, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-"])],
            },
        ],
    },
    {
        "cluster": ("Job Creation & Urban Agriculture Cluster", "ሥራ ዕድል ፈጠራ እና ከተማ ግብርና (ክላስተር)"),
        "offices": [
            {
                "office": ("Labor & Job Creation", "ሰራተኛ እና ስራ እድል ፈጠራ", "JOB", 1200, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
            {
                "office": ("Women, Children & Social Affairs", "ሴቶች፣ ህፃናት እና ማህበራዊ ጉዳይ", "WCS", 240, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
            {
                "office": ("Youth & Sports", "ወጣቶች እና ስፖርት", "YTH", 180, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
            {
                "office": ("Farmers & Urban Agriculture", "አርሶ አደር እና ከተማ ግብርና", "AGR", 360, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
        ],
    },
    {
        "cluster": ("Good Governance, Service Delivery & Anti-Corruption Cluster", "መልካም አስተዳደር አገልግሎት አሰጣጥ እና ፀረሙስና ትግል /ክላስ"),
        "offices": [
            {
                "office": ("Good Governance & Grievance Resolution", "መልካም አስተደዳር ቅሬታና አቤቱታ አፈታት", "GVR", 240, "COUNT"),
                "goals": [
                    ("ግብ1፡-", ["ተግባር 1፡-"]),
                    ("ግብ2፡-", ["ተግባር 1፡-"]),
                ],
            },
            {
                "office": ("Public Service & Human Resource Development", "ፐብሊክ ሰርቪስ እና ሰው ሀብት ልማት", "PSR", 96, "PERCENT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
            {
                "office": ("Ethics & Anti-Corruption Monitoring", "የስነ-ምግባርና ፀረ-ሙስና ክትትል", "ETH", 60, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
        ],
    },
    {
        "cluster": ("Urban Transport Works Cluster", "የከተማ ትራንስፖርት ሥራዎች /ክላስተር/"),
        "offices": [
            {
                "office": ("Transport Office", "ትራንስፖርት", "TRN", 120, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
            {
                "office": ("Driver & Vehicle Licensing & Control", "አሽከርካሪ ተሸከርካሪ ፈቃድና ቁጥጥር", "DVL", 480, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
        ],
    },
    {
        "cluster": ("Infrastructure Coordination & Urban Sanitation Cluster", "የመሰረተ ልማት ቅንጅት እና የከተማ ጽዳት ስራዎች /ክላስተር/"),
        "offices": [
            {
                "office": ("Fire & Disaster Risk Management", "እሳት እና አደጋ ስጋት ስራ አመራር", "FRM", 72, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
            {
                "office": ("Sanitation Administration", "ጽዳት አስተዳደር", "SAN", 360, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
            {
                "office": ("Street Lighting Administration", "መብራት አስተዳደር", "LGT", 240, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
            {
                "office": ("Construction Permit & Control", "ግንባታ ፈቃድ እና ቁጥጥር", "CPC", 180, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
            {
                "office": ("Water & Sewerage", "ውሃ እና ፍሳሽ", "WTR", 120, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
        ],
    },
    {
        "cluster": ("Education & Health Cluster", "ትምህርት እና ጤና ክላስተር"),
        "offices": [
            {
                "office": ("Education Office", "ትምህርት", "EDU", 96, "PERCENT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
            {
                "office": ("Health Office", "ጤና", "HLT", 240, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-"])],
            },
        ],
    },
    {
        "cluster": ("Peace & Security Cluster", "ሠላምና ፀጥታ /ክላስተር/"),
        "offices": [
            {
                "office": ("Code Enforcement", "ደንብ ማስከበር", "ENF", 360, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-", "ተግባር 1፡-"])],
            },
            {
                "office": ("Peace & Security", "ሠላም እና ፀጥታ", "PSC", 240, "COUNT"),
                "goals": [("ግብ1፡-", ["ተግባር 1፡-", "ተግባር 1፡-"])],
            },
        ],
    },
]


def _build_quarter_calendar(fy: FiscalYear, sequence: int, label: str, q_start, month_indices: list[int], is_active: bool, closed_weeks: int) -> tuple[Quarter, list[Week]]:
    q_end = add_months(q_start, 3) - timedelta(days=1)
    quarter, _ = Quarter.objects.get_or_create(
        fiscal_year=fy,
        sequence=sequence,
        defaults={
            "label": label,
            "start_date": q_start,
            "end_date": q_end,
            "is_active": is_active,
        },
    )
    quarter.label = label
    quarter.start_date = q_start
    quarter.end_date = q_end
    quarter.is_active = is_active
    quarter.save(update_fields=["label", "start_date", "end_date", "is_active"])

    quarter.weeks.all().delete()
    quarter.months.all().delete()

    seq = 1
    for m_idx, et_month in enumerate(month_indices, start=1):
        m_en, m_am, _m_om = MONTHS[et_month - 1]
        m_start = add_months(q_start, m_idx - 1)
        m_end = add_months(q_start, m_idx) - timedelta(days=1)
        month = Month.objects.create(
            quarter=quarter,
            sequence=m_idx,
            name=m_en,
            name_am=m_am,
        )
        for mw in range(1, 5):
            w_start = m_start + timedelta(days=(mw - 1) * 7)
            w_end = m_end if mw == 4 else (w_start + timedelta(days=6))
            w_deadline = timezone.make_aware(
                datetime.combine(w_end, time(23, 59, 59)),
                timezone.get_current_timezone(),
            )
            Week.objects.create(
                quarter=quarter,
                month=month,
                sequence=seq,
                month_week=mw,
                starts_on=w_start,
                ends_on=w_end,
                deadline=w_deadline,
                is_closed=(seq <= closed_weeks),
            )
            seq += 1

    return quarter, list(quarter.weeks.order_by("sequence"))


class Command(BaseCommand):
    help = "Clear demo/seed data except admin and seed Addis Ketema Sub-City (9 clusters, 33 offices) with Q1 replica + Q2 Plan & Reports."

    def handle(self, *args, **options):
        with transaction.atomic():
            admin = User.objects.filter(is_superuser=True).first()
            if admin is None:
                tenant = Tenant.objects.first() or Tenant.objects.create(
                    name="Addis Ababa City Administration", slug="addis-ababa"
                )
                admin = User.objects.create_superuser(
                    "admin",
                    "admin@example.org",
                    "pass",
                    tenant=tenant,
                    display_name="System administrator",
                    initials="SA",
                )
            else:
                tenant = admin.tenant

            # 1. Clear operational / seed records except admin, tenant, roles, units, languages
            Approval.objects.all().delete()
            PlanSubmission.objects.all().delete()
            WeeklyActual.objects.all().delete()
            PeriodAllocation.objects.all().delete()
            ActionItem.objects.all().delete()
            Goal.objects.all().delete()
            AuditLog.objects.all().delete()
            Translation.objects.filter(entity__in=["subcity", "cluster", "office", "goal", "action"]).delete()
            RoleAssignment.objects.exclude(user=admin).delete()
            User.objects.exclude(pk=admin.pk).update(office=None, subcity=None)
            User.objects.exclude(pk=admin.pk).delete()
            admin.office = None
            admin.subcity = None
            admin.save(update_fields=["office", "subcity"])
            Woreda.objects.all().delete()
            Office.objects.all().delete()
            Cluster.objects.all().delete()
            SubCity.objects.all().delete()

            # Ensure Sub-city administrator role exists
            sca_role = ensure_subcity_admin_role(tenant)

            # Ensure standard units & languages exist
            units_map = {}
            for code, label, symbol in [
                ("COUNT", "Count", "#"),
                ("PERCENT", "Percent", "%"),
                ("ETB", "Birr (ETB)", "ETB"),
            ]:
                unit_obj, _ = MeasurementUnit.objects.get_or_create(
                    code=code,
                    defaults={"label": label, "symbol": symbol},
                )
                units_map[code] = unit_obj

            for code, name, native_name, is_default, order in [
                ("en", "English", "English", True, 1),
                ("am", "Amharic", "አማርኛ", False, 2),
                ("om", "Afaan Oromoo", "Afaan Oromoo", False, 3),
            ]:
                Language.objects.get_or_create(
                    code=code,
                    defaults={"name": name, "native_name": native_name, "is_default": is_default, "sort_order": order},
                )

            # 2. Ensure 2019 Fiscal Year with Quarter 1 (completed replica) & Quarter 2 (active)
            fy, _ = FiscalYear.objects.get_or_create(
                tenant=tenant,
                year=2019,
                defaults={"label": "2019 E.C.", "is_active": True},
            )
            FiscalYear.objects.filter(tenant=tenant).exclude(pk=fy.pk).update(is_active=False)
            if not fy.is_active:
                fy.is_active = True
                fy.save(update_fields=["is_active"])

            q1_start = from_ethiopian(2018, 11, 1)  # Hamle 1 (Q1)
            q2_start = from_ethiopian(2019, 2, 1)   # Tikimt 1 (Q2)
            q1, q1_weeks = _build_quarter_calendar(fy, 1, "Quarter 1", q1_start, [11, 12, 1], is_active=False, closed_weeks=12)
            q2, q2_weeks = _build_quarter_calendar(fy, 2, "Quarter 2", q2_start, [2, 3, 4], is_active=True, closed_weeks=3)
            Quarter.objects.filter(fiscal_year=fy).exclude(pk__in=[q1.pk, q2.pk]).update(is_active=False)

            # 3. Create Addis Ketema Sub-City & Sub-city Administrator
            subcity = SubCity.objects.create(
                tenant=tenant,
                name="Addis Ketema Sub-City",
                name_am="አዲስ ከተማ ክፍለ ከተማ",
                code="AK",
                color="teal",
                sort_order=1,
            )
            ak_admin = User.objects.create_user(
                username="ak_admin",
                email="ak_admin@addisketema.gov.et",
                password="segni1234",
                display_name="Addis Ketema Sub-City Admin",
                initials="AK",
                tenant=tenant,
                subcity=subcity,
            )
            RoleAssignment.objects.create(user=ak_admin, role=sca_role, office=None)

            # 4. Seed all 9 Clusters, 33 Offices, Goals, Actions + Q1 replica & Q2 reports
            now = timezone.now()
            office_count = 0
            action_count = 0
            q1_factors = [
                Decimal("0.94"), Decimal("1.02"), Decimal("0.98"), Decimal("1.05"),
                Decimal("0.96"), Decimal("1.00"), Decimal("1.03"), Decimal("0.97"),
                Decimal("1.01"), Decimal("0.99"), Decimal("1.04"), Decimal("0.95"),
            ]

            for c_idx, c_spec in enumerate(ADDIS_KETEMA_STRUCTURE, start=1):
                c_en, c_am = c_spec["cluster"]
                cluster = Cluster.objects.create(
                    tenant=tenant,
                    subcity=subcity,
                    name=c_en,
                    name_am=c_am,
                    color=CLUSTER_COLORS[(c_idx - 1) % len(CLUSTER_COLORS)],
                    sort_order=c_idx,
                )
                for o_spec in c_spec["offices"]:
                    o_en, o_am, o_code, target_val, unit_code = o_spec["office"]
                    office_count += 1
                    office = Office.objects.create(
                        tenant=tenant,
                        cluster=cluster,
                        name=o_en,
                        name_am=o_am,
                        code=o_code,
                    )
                    unit_obj = units_map[unit_code]

                    for g_idx, (g_am, action_specs) in enumerate(o_spec["goals"], start=1):
                        goal = Goal.objects.create(
                            tenant=tenant,
                            office=office,
                            code=f"G-{o_code}-{g_idx}",
                            title=f"{o_en} Goal {g_idx}",
                            title_am=g_am,
                            status="ACTIVE",
                        )

                        for a_idx, a_spec in enumerate(action_specs, start=1):
                            if isinstance(a_spec, tuple):
                                a_am, a_remark = a_spec
                            else:
                                a_am, a_remark = a_spec, ""

                            action_count += 1
                            a_target = Decimal(str(target_val)) if (g_idx == 1 and a_idx == 1) else Decimal("120")
                            a_unit = unit_obj if (g_idx == 1 and a_idx == 1) else units_map["COUNT"]
                            a_per_week = (a_target / Decimal("12")).quantize(Decimal("0.01"))

                            action = ActionItem.objects.create(
                                goal=goal,
                                code=f"{o_code}-G{g_idx}-A{a_idx}",
                                title=f"{o_en} G{g_idx} Task {a_idx}",
                                title_am=a_am,
                                vision=a_remark or "Target Delivery",
                                vision_am=a_remark or "የዕቅድ አፈጻጸም",
                                unit=a_unit,
                                planned_target=a_target,
                                status="ON_TRACK",
                                sort_order=a_idx,
                            )

                            # Quarter 1 replica (all 12 weeks generated & approved)
                            PeriodAllocation.objects.create(
                                action=action,
                                quarter=q1,
                                planned_target=a_target,
                                sort_order=a_idx,
                            )
                            for w_i, week in enumerate(q1_weeks):
                                factor = q1_factors[(w_i + action_count) % len(q1_factors)]
                                q1_act = (a_per_week * factor).quantize(Decimal("0.01"))
                                wa_q1 = WeeklyActual.objects.create(
                                    action=action,
                                    week=week,
                                    planned_value=a_per_week,
                                    actual_value=q1_act,
                                    variance_remark=a_remark if w_i == 0 else "",
                                    approval_status="APPROVED",
                                    submitted_by=ak_admin,
                                    submitted_at=now,
                                    decided_by=admin,
                                    decided_at=now,
                                )
                                Approval.objects.create(
                                    actual=wa_q1,
                                    status="APPROVED",
                                    submitted_by=ak_admin,
                                    submitted_at=now,
                                    decided_by=admin,
                                    decided_at=now,
                                )

                            # Quarter 2 active plan & sample weekly reports
                            PeriodAllocation.objects.create(
                                action=action,
                                quarter=q2,
                                planned_target=a_target,
                                sort_order=a_idx,
                            )
                            for w_i, week in enumerate(q2_weeks):
                                if w_i < 4:
                                    factor = Decimal("0.95") if w_i % 2 == 0 else Decimal("1.02")
                                    q2_act = (a_per_week * factor).quantize(Decimal("0.01"))
                                else:
                                    q2_act = Decimal("0")
                                status = "APPROVED" if w_i < 3 else ("SUBMITTED" if w_i == 3 else "DRAFT")
                                wa_q2 = WeeklyActual.objects.create(
                                    action=action,
                                    week=week,
                                    planned_value=a_per_week,
                                    actual_value=q2_act,
                                    variance_remark=a_remark if w_i == 0 else "",
                                    approval_status=status,
                                    submitted_by=ak_admin if status in {"APPROVED", "SUBMITTED"} else None,
                                    submitted_at=now if status in {"APPROVED", "SUBMITTED"} else None,
                                    decided_by=admin if status == "APPROVED" else None,
                                    decided_at=now if status == "APPROVED" else None,
                                )
                                if status in {"APPROVED", "SUBMITTED"}:
                                    Approval.objects.create(
                                        actual=wa_q2,
                                        status=status,
                                        submitted_by=ak_admin,
                                        submitted_at=now,
                                        decided_by=admin if status == "APPROVED" else None,
                                        decided_at=now if status == "APPROVED" else None,
                                    )

                    # Approve PlanSubmissions for both Q1 and Q2
                    for q_obj, label in [(q1, "Q1"), (q2, "Q2")]:
                        PlanSubmission.objects.create(
                            office=office,
                            quarter=q_obj,
                            status="APPROVED",
                            submitted_by=ak_admin,
                            submitted_at=now,
                            decided_by=admin,
                            decided_at=now,
                            note=f"Approved {label} plan for Addis Ketema Sub-City.",
                        )

            # 5. Seed fixed Woredas (Woreda 01-14) under all offices + WoredaWeeklyEntry breakdowns on key Actions
            woreda_count = 0
            woreda_entry_count = 0
            all_offices = list(Office.objects.filter(tenant=tenant).order_by("id"))
            office_woredas_map: dict[int, list[Woreda]] = {}
            for off in all_offices:
                w_list: list[Woreda] = []
                for w_idx in range(1, 15):
                    woreda_count += 1
                    w_obj = Woreda.objects.create(
                        tenant=tenant,
                        office=off,
                        code=f"W{w_idx:02d}",
                        name=f"Woreda {w_idx:02d}",
                        name_am=f"ወረዳ {w_idx:02d}",
                        is_active=True,
                    )
                    w_list.append(w_obj)
                office_woredas_map[off.id] = w_list

            full_woreda_office_codes = {"REV", "TRD", "EDU", "HLT", "PSC", "JOB", "SEC"}
            half_woreda_office_codes = {"URB", "CLN", "TRN"}
            for off in all_offices:
                if off.code not in full_woreda_office_codes and off.code not in half_woreda_office_codes:
                    continue
                first_goal = off.goals.order_by("id").first()
                if not first_goal:
                    continue
                main_act = first_goal.actions.order_by("sort_order", "id").first()
                if not main_act:
                    continue
                w_subset = office_woredas_map[off.id] if off.code in full_woreda_office_codes else office_woredas_map[off.id][:7]
                main_act.execution_level = "WOREDA"
                main_act.woreda = None

                # Build per-Woreda weekly planned & actual values for Q1 (all 12 weeks) and Q2 (weeks 1..5 actuals, 1..12 planned)
                q1_entries: list[WoredaWeeklyEntry] = []
                q2_entries: list[WoredaWeeklyEntry] = []
                q1_week_plan_sums: dict[int, Decimal] = {wk.id: Decimal("0") for wk in q1_weeks}
                q1_week_act_sums: dict[int, Decimal] = {wk.id: Decimal("0") for wk in q1_weeks}
                q2_week_plan_sums: dict[int, Decimal] = {wk.id: Decimal("0") for wk in q2_weeks}
                q2_week_act_sums: dict[int, Decimal] = {wk.id: Decimal("0") for wk in q2_weeks}

                for w_i, w_obj in enumerate(w_subset):
                    base_w_plan = Decimal(str(5 + (w_i % 5) * 2))
                    for wk_idx, week in enumerate(q1_weeks):
                        act_factor = Decimal("1") if (w_i + wk_idx) % 3 == 0 else (Decimal("0.9") if (w_i + wk_idx) % 3 == 1 else Decimal("0.8"))
                        w_act_val = Decimal(str(round(float(base_w_plan * act_factor))))
                        q1_entries.append(
                            WoredaWeeklyEntry(
                                action=main_act,
                                woreda=w_obj,
                                week=week,
                                planned_value=base_w_plan,
                                actual_value=w_act_val,
                                updated_by=ak_admin,
                            )
                        )
                        q1_week_plan_sums[week.id] += base_w_plan
                        q1_week_act_sums[week.id] += w_act_val

                    for wk_idx, week in enumerate(q2_weeks):
                        if wk_idx < 5:
                            act_factor = Decimal("1.1") if (w_i + wk_idx) % 4 == 0 else (Decimal("0.9") if (w_i + wk_idx) % 2 == 0 else Decimal("0.7"))
                            w_act_val = Decimal(str(round(float(base_w_plan * act_factor))))
                        else:
                            w_act_val = Decimal("0")
                        q2_entries.append(
                            WoredaWeeklyEntry(
                                action=main_act,
                                woreda=w_obj,
                                week=week,
                                planned_value=base_w_plan,
                                actual_value=w_act_val,
                                updated_by=ak_admin,
                            )
                        )
                        q2_week_plan_sums[week.id] += base_w_plan
                        q2_week_act_sums[week.id] += w_act_val

                WoredaWeeklyEntry.objects.bulk_create(q1_entries + q2_entries)
                woreda_entry_count += len(q1_entries) + len(q2_entries)

                q1_total_target = sum(q1_week_plan_sums.values())
                q2_total_target = sum(q2_week_plan_sums.values())
                main_act.planned_target = q2_total_target
                main_act.save(update_fields=["execution_level", "woreda", "planned_target"])
                PeriodAllocation.objects.filter(action=main_act, quarter=q1).update(planned_target=q1_total_target)
                PeriodAllocation.objects.filter(action=main_act, quarter=q2).update(planned_target=q2_total_target)

                for wk in q1_weeks:
                    WeeklyActual.objects.filter(action=main_act, week=wk).update(
                        planned_value=q1_week_plan_sums[wk.id],
                        actual_value=q1_week_act_sums[wk.id],
                    )
                for wk in q2_weeks:
                    WeeklyActual.objects.filter(action=main_act, week=wk).update(
                        planned_value=q2_week_plan_sums[wk.id],
                        actual_value=q2_week_act_sums[wk.id],
                    )

            # 6. Create sample Central coordinator, Cluster coordinator & Office focal person
            first_cluster = Cluster.objects.filter(subcity=subcity).order_by("sort_order", "id").first()
            first_office = Office.objects.filter(cluster=first_cluster).order_by("id").first() if first_cluster else None

            central_role = Role.objects.filter(tenant=tenant, name="Central coordinator").first()
            if central_role:
                central_user = User.objects.create_user(
                    username="central_coord",
                    email="central_coord@addisketema.gov.et",
                    password="pass",
                    display_name="Central Coordinator",
                    initials="CC",
                    tenant=tenant,
                    subcity=subcity,
                )
                RoleAssignment.objects.create(user=central_user, role=central_role, office=None)

            cluster_role = Role.objects.filter(tenant=tenant, name="Cluster coordinator").first()
            if cluster_role and first_cluster:
                cluster_user = User.objects.create_user(
                    username="cluster_coord",
                    email="cluster_coord@addisketema.gov.et",
                    password="pass",
                    display_name="Cluster Coordinator",
                    initials="CL",
                    tenant=tenant,
                    subcity=subcity,
                )
                cl_assign = RoleAssignment.objects.create(user=cluster_user, role=cluster_role, office=None)
                cl_assign.clusters.add(first_cluster)

            focal_role = Role.objects.filter(tenant=tenant, name="Office focal person").first()
            if focal_role and first_office:
                focal_user = User.objects.create_user(
                    username="focal_person",
                    email="focal_person@addisketema.gov.et",
                    password="pass",
                    display_name="Revenue Office Focal Person",
                    initials="FP",
                    tenant=tenant,
                    subcity=subcity,
                    office=first_office,
                )
                RoleAssignment.objects.create(user=focal_user, role=focal_role, office=first_office)

        self.stdout.write(
            self.style.SUCCESS(
                f"Addis Ketema Sub-City seeded: 9 clusters, {office_count} offices, {woreda_count} woredas, {action_count} actions across Q1 (replica) & Q2 (active)."
            )
        )
        self.stdout.write("  Admin:               admin / pass")
        self.stdout.write("  Sub-City:            ak_admin / segni1234 (Addis Ketema Sub-City)")
        self.stdout.write("  Central coordinator: central_coord / pass")
        self.stdout.write("  Cluster coordinator: cluster_coord / pass")
        self.stdout.write("  Office focal person: focal_person / pass")
