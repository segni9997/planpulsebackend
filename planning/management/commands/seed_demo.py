"""Create a realistic demo workspace: tenant, org tree, roles and two weeks of data.

Usage:
    python manage.py seed_demo --reset

The command is idempotent; `--reset` deletes the demo tenant first.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.i18n import save_translation
from accounts.models import AuditLog, Language, PermissionRule, Role, RoleAssignment, User
from organization.models import Cluster, Office, SubCity, Tenant
from planning.ethiopian import MONTHS, add_months, from_ethiopian, quarter_months
from planning.models import (
    ActionItem,
    Approval,
    FiscalYear,
    Goal,
    MeasurementUnit,
    Month,
    PeriodAllocation,
    PlanningSettings,
    Quarter,
    Week,
    WeeklyActual,
)

TENANT_SLUG = "regional-planning-bureau"
DEMO_PASSWORD = "hadaf-demo"

# The demo tenant runs one container with data (Bole). The other two exist so
# the super administrator can open them and see the SaaS boundary work: a user
# pinned to Bole keeps seeing Bole, even though Yeka and Arada are in the same
# install.
SUBCITIES = [
    ("BOLE", "Bole Sub-City", "ቦሌ ክፍለ ከተማ", "Galcha Bole", "blue", 1),
    ("YEKA", "Yeka Sub-City", "የካ ክፍለ ከተማ", "Galcha Yeka", "teal", 2),
    ("ARADA", "Arada Sub-City", "አረዳ ክፍለ ከተማ", "Galcha Arada", "amber", 3),
]
DEFAULT_SUBCITY = "BOLE"
# Tikimt 1: a quarter opens on the first day of a month, so its weeks are the
# month blocks 1-7, 8-14, 15-21, 22-30. Past weeks are closed, this week is open,
# the weeks after it stay locked until they start.
QUARTER_START = from_ethiopian(2019, 2, 1)

CLUSTERS = [
    ("Revenue & Finance", "ገቢ እና ፋይናንስ", "teal", 1),
    ("Social Development", "ማህበራዊ ልማት", "blue", 2),
    ("Infrastructure", "መሠረተ ልማት", "amber", 3),
    ("Good Governance", "መልካም አስተዳደር", "violet", 4),
]

OFFICES = [
    ("REV", "Revenue Office", "የገቢ ጽ/ቤት", "Revenue & Finance"),
    ("FIN", "Finance Office", "የፋይናንስ ጽ/ቤት", "Revenue & Finance"),
    ("EDU", "Education Office", "የትምህርት ጽ/ቤት", "Social Development"),
    ("HLT", "Health Office", "የጤና ጽ/ቤት", "Social Development"),
    ("WRK", "Works Office", "የመሠረተ ልማት ጽ/ቤት", "Infrastructure"),
    ("JUS", "Justice Office", "የፍትሕ ጽ/ቤት", "Good Governance"),
]

UNITS = [
    ("COUNT", "Count", "count", "SUM"),
    ("PERCENT", "Percent", "%", "LATEST"),
    ("CURRENCY", "Currency", "ETB", "SUM"),
    ("MILESTONE", "Milestone", "status", "LATEST"),
]

GOALS = [
    ("G-REV", "Revenue Office", "Increase local revenue collection", "የአካባቢ ገቢ ማሰባሰብን ማሳደግ"),
    ("G-FIN", "Finance Office", "Improve financial reporting", "የፋይናንስ ሪፖርትን ማሻሻል"),
    ("G-EDU", "Education Office", "Improve public service readiness", "የህዝብ አገልግሎት ዝግጁነትን ማሻሻል"),
    ("G-HLT", "Health Office", "Expand primary health coverage", "የመጀመሪያ ደረጃ ጤና ሽፋንን ማስፋፋት"),
    ("G-WRK", "Works Office", "Deliver priority road maintenance", "ቅድሚያ የተሰጣቸውን መንገዶች ጥገና ማከናወን"),
    ("G-JUS", "Justice Office", "Speed up case resolution", "የፍርድ ሂደትን ማፋጠን"),
]

ACTIONS = [
    ("G-REV", "A-REV-1", "Digitize taxpayer registration", "የግብር ከፋይ ምዝገባን ዲጂታል ማድረግ", "COUNT", 120, "ON_TRACK"),
    ("G-REV", "A-REV-2", "Community awareness sessions", "የማህበረሰብ ግንዛቤ ማስጨበጫ ማካሄድ", "COUNT", 40, "ON_TRACK"),
    ("G-FIN", "A-FIN-1", "Improve on-time filing rate", "በጊዜ የማስታወቅ መጠንን ማሻሻል", "PERCENT", 90, "AT_RISK"),
    ("G-FIN", "A-FIN-2", "Close outstanding audit findings", "የቀሩ የኦዲት ግኝቶችን መዝጋት", "COUNT", 25, "ON_TRACK"),
    ("G-EDU", "A-EDU-1", "Train frontline service staff", "የአገልግሎት ሰራተኞችን ማሰልጠን", "COUNT", 75, "LAGGING"),
    ("G-EDU", "A-EDU-2", "Rehabilitate six classrooms", "ስድስት የመማሪያ ክፍሎችን ማደስ", "COUNT", 6, "ON_TRACK"),
    ("G-HLT", "A-HLT-1", "Equip eight health posts", "ስምንት የጤና ጣቢያዎችን ማሟላት", "COUNT", 8, "ON_TRACK"),
    ("G-HLT", "A-HLT-2", "Run maternal outreach campaigns", "የእናቶች ጤና የግንዛቤ ዘመቻ ማካሄድ", "COUNT", 36, "AT_RISK"),
    ("G-WRK", "A-WRK-1", "Maintain 24 km of feeder roads", "24 ኪሎ ሜትር መንገድ ጥገና", "COUNT", 24, "LAGGING"),
    ("G-WRK", "A-WRK-2", "Inspect bridge safety standards", "የድልድይ ደህንነት ሁኔታን መመርመር", "COUNT", 12, "ON_TRACK"),
    ("G-JUS", "A-JUS-1", "Reduce court case backlog", "የፍርድ ቤት የቀሩ ጉዳዮችን መቀነስ", "COUNT", 150, "AT_RISK"),
    ("G-JUS", "A-JUS-2", "Train court clerks on records", "የፍርድ ቤት ጸሐፊዎችን በመዝገብ አያያዝ ማሰልጠን", "COUNT", 30, "ON_TRACK"),
]

ROLE_RULES = {
    "Central coordinator": ("CC", [
        ("PLAN", "VIEW", "ALL_CLUSTERS"),
        ("PLAN", "CREATE", "ALL_CLUSTERS"),
        ("PLAN", "UPDATE", "ALL_CLUSTERS"),
        ("PLAN", "LOCK", "ALL_CLUSTERS"),
        ("WEEKLY_ACTUAL", "VIEW", "ALL_CLUSTERS"),
        ("APPROVAL", "VIEW_QUEUE", "ALL_CLUSTERS"),
        ("APPROVAL", "APPROVE", "ALL_CLUSTERS"),
        ("APPROVAL", "REJECT", "ALL_CLUSTERS"),
        ("SUMMARY_REPORT", "VIEW", "ALL_CLUSTERS"),
        ("SUMMARY_REPORT", "EXPORT", "ALL_CLUSTERS"),
        ("DETAILED_RECORD", "VIEW", "ALL_CLUSTERS"),
        ("DETAILED_RECORD", "EXPORT", "ALL_CLUSTERS"),
        ("ROLE_PERMISSION", "VIEW", "ALL_CLUSTERS"),
        ("ROLE_PERMISSION", "UPDATE", "ALL_CLUSTERS"),
        # A locked-out planner is let back in by the central team, not by the
        # wait alone; the action is separate from UPDATE so a role can manage
        # people without being able to clear a lock.
        ("ROLE_PERMISSION", "UNLOCK", "ALL_CLUSTERS"),
        ("ORG_STRUCTURE", "VIEW", "ALL_CLUSTERS"),
        ("ORG_STRUCTURE", "CREATE", "ALL_CLUSTERS"),
        ("ORG_STRUCTURE", "UPDATE", "ALL_CLUSTERS"),
        # The calendar belongs to the central team: it adds the next quarter and
        # decides when the workspace switches to it.
        ("PLANNING_CALENDAR", "VIEW", "ALL_CLUSTERS"),
        ("PLANNING_CALENDAR", "CREATE", "ALL_CLUSTERS"),
        ("PLANNING_CALENDAR", "UPDATE", "ALL_CLUSTERS"),
        ("PLANNING_CALENDAR", "ACTIVATE", "ALL_CLUSTERS"),
    ]),
    "Cluster coordinator": ("CL", [
        ("PLAN", "VIEW", "OWN_CLUSTER"),
        ("WEEKLY_ACTUAL", "VIEW", "OWN_CLUSTER"),
        ("APPROVAL", "VIEW_QUEUE", "OWN_CLUSTER"),
        ("APPROVAL", "APPROVE", "OWN_CLUSTER"),
        ("APPROVAL", "REJECT", "OWN_CLUSTER"),
        ("SUMMARY_REPORT", "VIEW", "OWN_CLUSTER"),
        ("SUMMARY_REPORT", "EXPORT", "OWN_CLUSTER"),
        ("DETAILED_RECORD", "VIEW", "OWN_CLUSTER"),
        ("ORG_STRUCTURE", "VIEW", "OWN_CLUSTER"),
        # Read-only: a cluster sees where the calendar stands, it does not move it.
        ("PLANNING_CALENDAR", "VIEW", "OWN_CLUSTER"),
    ]),
    "Office focal person": ("OF", [
        ("PLAN", "VIEW", "OWN_OFFICE"),
        ("PLAN", "CREATE", "OWN_OFFICE"),
        ("PLAN", "UPDATE", "OWN_OFFICE"),
        ("WEEKLY_ACTUAL", "VIEW", "OWN_OFFICE"),
        ("WEEKLY_ACTUAL", "CREATE", "OWN_OFFICE"),
        ("WEEKLY_ACTUAL", "UPDATE", "OWN_OFFICE"),
        ("WEEKLY_ACTUAL", "SUBMIT", "OWN_OFFICE"),
        ("SUMMARY_REPORT", "VIEW", "OWN_OFFICE"),
        ("DETAILED_RECORD", "VIEW", "OWN_OFFICE"),
        ("PLANNING_CALENDAR", "VIEW", "OWN_OFFICE"),
    ]),
}

# The super administrator is a role like any other, so it shows up in the access
# screen and can be re-scoped without touching code. The `admin` account is also a
# Django superuser, which is what unlocks the user management endpoints.
ROLE_RULES["Sub-city administrator"] = (
    "SCA",
    [
        (resource, action, "ALL_CLUSTERS")
        for resource, _label in PermissionRule.RESOURCES
        for action, _action_label in PermissionRule.ACTIONS
        if not (resource == "SUBCITY" and action == "MANAGE_ALL")
    ],
)

ROLE_RULES["Super administrator"] = (
    "SA",
    [
        (resource, action, "ALL_CLUSTERS")
        for resource, _label in PermissionRule.RESOURCES
        for action, _action_label in PermissionRule.ACTIONS
    ],
)

USERS = [
    ("hana", "Hana Mengistu", "HM", None, "Central coordinator", [], "central coordinator"),
    ("abebe", "Abebe Kebede", "AK", "Revenue Office", "Office focal person", ["Revenue & Finance"], "revenue"),
    ("mekdes", "Mekdes Tadesse", "MT", "Education Office", "Office focal person", ["Social Development"], "education"),
    ("dawit", "Dawit Getachew", "DG", None, "Cluster coordinator", ["Social Development"], "cluster"),
]

SUBMIT_OFFICES = {"Revenue Office", "Education Office"}

# Languages offered by the switcher. A new row here is a new option everywhere;
# the interface falls back to English string by string until it is translated.
LANGUAGES = [
    ("en", "English", "English", True, 1),
    ("am", "Amharic", "አማርኛ", False, 2),
    ("om", "Afaan Oromoo", "Afaan Oromoo", False, 3),
]

# Amharic copy for the rows whose model has no `name_am` column to read from.
# Clusters, offices, goals and actions carry their own column; roles, metrics and
# months do not, so their Amharic lives here and is written to `Translation`.
AM_DATA = {
    "role": {
        "Central coordinator": "ማዕከላዊ አስተባባሪ",
        "Sub-city administrator": "የክፍለ ከተማ አስተዳዳሪ",
        "Cluster coordinator": "የክላስተር አስተባባሪ",
        "Office focal person": "የጽ/ቤት አስተባባሪ",
        "Super administrator": "ዋና አስተዳዳሪ",
    },
    "unit": {
        "Count": "ቁጥር",
        "Percent": "በመቶኛ",
        "Currency": "ገንዘብ",
        "Milestone": "ምዕራፍ",
    },
}

# Afaan Oromoo copy for the demo rows, keyed by the English text. The Amharic
# rows are backfilled from the `_am` columns the models already carry.
OM_DATA = {
    "cluster": {
        "Revenue & Finance": "Galii fi Faayinaansii",
        "Social Development": "Misooma Hawaasaa",
        "Infrastructure": "Bu'uura",
        "Good Governance": "Bulchiinsa Gaarii",
    },
    "office": {
        "Revenue Office": "Waajjira Galii",
        "Finance Office": "Waajjira Faayinaansii",
        "Education Office": "Waajjira Barnootaa",
        "Health Office": "Waajjira Fayyaa",
        "Works Office": "Waajjira Ijaarsaa",
        "Justice Office": "Waajjira Seeraa",
    },
    "unit": {
        "Count": "Baay'ina",
        "Percent": "Parsantii",
        "Currency": "Maallaqa",
        "Milestone": "Sadarkaa",
    },
    "role": {
        "Central coordinator": "Qindeessaa Gidduu",
        "Cluster coordinator": "Qindeessaa Kilastaraa",
        "Office focal person": "Nama Xiyyeeffannoo Waajjiraa",
        "Super administrator": "Bulchaa Ol'aanaa",
    },
    "goal": {
        "Increase local revenue collection": "Walitti qabuu galii naannoo dabaluu",
        "Improve financial reporting": "Gabaasa faayinaansii fooyyessuu",
        "Improve public service readiness": "Qophii tajaajila uummataa fooyyessuu",
        "Expand primary health coverage": "Haguuggii fayyaa sadarkaa jalqabaa babal'isuu",
        "Deliver priority road maintenance": "Suphaa daandii dursaa raawwachuu",
        "Speed up case resolution": "Murtii himannaa saffisiisuu",
    },
    "action": {
        "Digitize taxpayer registration": "Galmee kaffaltii gibiraa dijitaalaan raawwachuu",
        "Community awareness sessions": "Sagantaalee hubannoo hawaasaa",
        "Improve on-time filing rate": "Sadarkaa galmee yeroo irratti fooyyessuu",
        "Close outstanding audit findings": "Argannoo ooditii hafe cufuu",
        "Train frontline service staff": "Hojjettoota tajaajila fuuldura leenjisuu",
        "Rehabilitate six classrooms": "Kutaa barnootaa ja'a deebisanii ijaaruu",
        "Equip eight health posts": "Waajjira fayyaa saddeet meeshaan guutuu",
        "Run maternal outreach campaigns": "Sagantaa hubannoo haadhaa fi daa'imaa geggeessuu",
        "Maintain 24 km of feeder roads": "Daandii fidaa km 24 suphuu",
        "Inspect bridge safety standards": "Sadarkaa nageenya riqaa sakatta'uu",
        "Reduce court case backlog": "Himannaa mana murtii hafe hir'isuu",
        "Train court clerks on records": "Barreessitoota mana murtii galmee irratti leenjisuu",
    },
}

# Month names are the same words in all three languages; Afaan Oromoo only
# changes the spelling, so the copy comes from the shared calendar table.
OM_DATA["subcity"] = {name: om for _code, name, _am, om, _color, _order in SUBCITIES}
OM_DATA["month"] = {name: om for name, _am, om in MONTHS}


class Command(BaseCommand):
    help = "Seed the demo planning workspace with roles, a 12-week cycle and weekly actuals."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete the demo tenant before seeding.")

    def _reset(self):
        """Delete the demo tenant deepest-first.

        Several foreign keys are PROTECT, so a plain tenant.delete() fails once a
        cycle exists. Deleting children in dependency order keeps `--reset`
        repeatable without touching other tenants.
        """

        tenant = Tenant.objects.filter(slug=TENANT_SLUG).first()
        if tenant is None:
            return
        User.objects.filter(tenant=tenant).delete()
        Week.objects.filter(quarter__fiscal_year__tenant=tenant).delete()
        Quarter.objects.filter(fiscal_year__tenant=tenant).delete()
        FiscalYear.objects.filter(tenant=tenant).delete()
        ActionItem.objects.filter(goal__tenant=tenant).delete()
        Goal.objects.filter(tenant=tenant).delete()
        Office.objects.filter(tenant=tenant).delete()
        Cluster.objects.filter(tenant=tenant).delete()
        SubCity.objects.filter(tenant=tenant).delete()
        tenant.delete()

    def _seed_i18n(self, tenant, subcities, clusters, offices, units, roles, goals, actions, months):
        """Register the languages and fill the translation table.

        Amharic comes from `AM_DATA` where a model has no `_am` column and from
        that column where it does; Afaan Oromoo comes from `OM_DATA`. A row
        without copy simply falls back to English, so a half-translated
        language is still usable.
        """

        for code, name, native, is_default, order in LANGUAGES:
            Language.objects.update_or_create(
                code=code,
                defaults={
                    "name": name,
                    "native_name": native,
                    "is_default": is_default,
                    "is_active": True,
                    "sort_order": order,
                },
            )

        groups = [
            ("subcity", "name", list(subcities.values())),
            ("cluster", "name", list(clusters.values())),
            ("office", "name", list(offices.values())),
            ("unit", "label", list(units.values())),
            ("role", "name", list(roles.values())),
            ("goal", "title", list(goals.values())),
            ("action", "title", actions),
            ("month", "name", months),
        ]
        for entity, field, objects in groups:
            copy = OM_DATA.get(entity, {})
            for obj in objects:
                english = getattr(obj, field, "")
                amharic = AM_DATA.get(entity, {}).get(english) or getattr(obj, f"{field}_am", "")
                if amharic:
                    save_translation(tenant.id, entity, obj.id, field, "am", amharic)
                if english in copy:
                    save_translation(tenant.id, entity, obj.id, field, "om", copy[english])

    @transaction.atomic
    def handle(self, *args, **options):
        if options["reset"]:
            self._reset()

        tenant, _ = Tenant.objects.update_or_create(
            slug=TENANT_SLUG,
            defaults={"name": "Regional Planning Bureau", "locale": "en", "timezone": "Africa/Addis_Ababa"},
        )

        subcities = {
            code: SubCity.objects.update_or_create(
                tenant=tenant,
                code=code,
                defaults={"name": name, "name_am": name_am, "color": color, "sort_order": order, "is_active": True},
            )[0]
            for code, name, name_am, _om, color, order in SUBCITIES
        }
        home = subcities[DEFAULT_SUBCITY]

        clusters = {
            name: Cluster.objects.update_or_create(
                subcity=home,
                name=name,
                defaults={"tenant": tenant, "name_am": name_am, "color": color, "sort_order": order},
            )[0]
            for name, name_am, color, order in CLUSTERS
        }

        offices = {
            name: Office.objects.update_or_create(
                tenant=tenant,
                code=code,
                defaults={"name": name, "name_am": name_am, "cluster": clusters[cluster_name]},
            )[0]
            for code, name, name_am, cluster_name in OFFICES
        }

        units = {
            code: MeasurementUnit.objects.update_or_create(
                code=code, defaults={"label": label, "symbol": symbol, "aggregation": aggregation}
            )[0]
            for code, label, symbol, aggregation in UNITS
        }

        # The demo year opens on Hamle 1, where the Ethiopian budget year
        # opens, so the rules on the calendar screen describe the year below.
        PlanningSettings.objects.update_or_create(
            tenant=tenant,
            defaults={"year_start_month": 11, "year_start_day": 1},
        )

        fiscal_year, _ = FiscalYear.objects.update_or_create(
            tenant=tenant,
            year=2019,
            defaults={
                "label": "Fiscal year 2019",
                # Hamle 1, 2018 to Sene 30, 2019. The budget year is named after
                # the Ethiopian year that opens inside it, the way 2019 is the
                # year people call this one, not the 2018 it starts in.
                "start_date": date(2026, 7, 8),
                "end_date": date(2027, 7, 7),
                "is_active": True,
            },
        )
        quarter, _ = Quarter.objects.update_or_create(
            fiscal_year=fiscal_year,
            sequence=2,
            defaults={
                "label": "Quarter 2",
                "cycle_label": "2nd 90-day cycle",
                "start_date": QUARTER_START,
                "end_date": add_months(QUARTER_START, 3) - timedelta(days=1),
                "is_active": True,
            },
        )

        # Months are read off the quarter's own dates: a cycle that opens on
        # Hidar 1 covers Hidar, Tahsas and Tir, not whichever names were pasted in
        # when the demo was written.
        month_entries = quarter_months(QUARTER_START)
        months = [
            Month.objects.update_or_create(
                quarter=quarter, sequence=index + 1, defaults={"name": name, "name_am": name_am}
            )[0]
            for index, (name, name_am, _om) in enumerate(month_entries)
        ]

        # Four weeks a month, each opening on the month's first day: what the
        # quarter writer does, written by hand so week 1 can start out closed.
        weeks: list[Week] = []
        for index, month in enumerate(months):
            first = add_months(QUARTER_START, index)
            last = add_months(QUARTER_START, index + 1) - timedelta(days=1)
            for block in range(4):
                start = first + timedelta(days=block * 7)
                end = last if block == 3 else start + timedelta(days=6)
                sequence = index * 4 + block + 1
                naive = datetime.combine(end, time(23, 59, 59))
                deadline = timezone.make_aware(naive, timezone.get_current_timezone())
                week, _ = Week.objects.update_or_create(
                    quarter=quarter,
                    sequence=sequence,
                    defaults={
                        "month": month,
                        "month_week": block + 1,
                        "starts_on": start,
                        "ends_on": end,
                        "deadline": deadline,
                        "is_closed": sequence == 1,
                        "is_locked": sequence == 1,
                    },
                )
                weeks.append(week)

        goals = {
            code: Goal.objects.update_or_create(
                tenant=tenant,
                code=code,
                defaults={"office": offices[office_name], "title": title, "title_am": title_am, "status": "ACTIVE"},
            )[0]
            for code, office_name, title, title_am in GOALS
        }

        users: dict[str, User] = {}
        for username, display_name, initials, office_name, _role, _clusters, _key in USERS:
            user, _ = User.objects.update_or_create(
                username=username,
                defaults={
                    "tenant": tenant,
                    "subcity": home,
                    "office": offices.get(office_name) if office_name else None,
                    "display_name": display_name,
                    "initials": initials,
                    "email": f"{username}@hadaf.example",
                    "language": "en",
                },
            )
            user.set_password(DEMO_PASSWORD)
            user.save()
            users[username] = user

        admin, _ = User.objects.update_or_create(
            username="admin",
            defaults={
                "tenant": tenant,
                "display_name": "System administrator",
                "initials": "SA",
                "is_staff": True,
                "is_superuser": True,
            },
        )
        admin.set_password(DEMO_PASSWORD)
        admin.save()

        roles: dict[str, Role] = {}
        for role_name, (initials, rules) in ROLE_RULES.items():
            role, _ = Role.objects.update_or_create(
                tenant=tenant,
                name=role_name,
                defaults={
                    "name_am": AM_DATA["role"].get(role_name, ""),
                    "initials": initials,
                    "is_system": True,
                    # The top role stays off every other screen, so it carries the
                    # flag the serializers filter on.
                    "is_superuser_role": role_name == "Super administrator",
                },
            )
            role.rules.all().delete()
            PermissionRule.objects.bulk_create(
                [
                    PermissionRule(role=role, resource=resource, action=action, scope=scope)
                    for resource, action, scope in rules
                ]
            )
            roles[role_name] = role

        for username, _display, _initials, _office, role_name, cluster_names, _key in USERS:
            assignment, _ = RoleAssignment.objects.get_or_create(
                user=users[username], role=roles[role_name], office=users[username].office
            )
            assignment.clusters.set([clusters[name] for name in cluster_names])

        RoleAssignment.objects.get_or_create(
            user=admin, role=roles["Super administrator"], office=None
        )

        actions: list[ActionItem] = []
        for sort_order, (goal_code, code, title, title_am, unit_code, target, status) in enumerate(ACTIONS):
            action, _ = ActionItem.objects.update_or_create(
                goal=goals[goal_code],
                code=code,
                defaults={
                    "title": title,
                    "title_am": title_am,
                    "unit": units[unit_code],
                    "planned_target": Decimal(target),
                    "status": status,
                    "sort_order": sort_order,
                },
            )
            PeriodAllocation.objects.update_or_create(
                action=action,
                quarter=quarter,
                defaults={"planned_target": Decimal(target), "sort_order": sort_order},
            )
            actions.append(action)

        WeeklyActual.objects.filter(action__in=actions, week__quarter=quarter).delete()
        Approval.objects.filter(actual__action__in=actions).delete()

        # The demo shows the week it was seeded in: weeks that have started have
        # numbers, the week holding today is still being reported (drafts), and
        # the week before it is what the coordinator is looking at — submitted
        # for the two pilot offices, approved for the rest.
        today = timezone.localdate()
        started = [week for week in weeks if week.starts_on <= today]
        current = started[-1] if started else None
        closed = [week for week in weeks if week.ends_on < today]
        previous = closed[-1] if closed else None

        approved, submitted, drafts = 0, 0, 0
        for index, action in enumerate(actions):
            office_name = action.goal.office.name
            base = float(action.planned_target) / 12
            pattern = [0.95, 1.08, 0.72]
            for week_index, week in enumerate(started):
                value = round(base * pattern[week_index % len(pattern)] * (0.85 + (index % 5) * 0.06), 2)
                if week == current:
                    status = "DRAFT"
                    drafts += 1
                elif week == previous and office_name in SUBMIT_OFFICES:
                    status = "SUBMITTED"
                    submitted += 1
                else:
                    status = "APPROVED"
                    approved += 1

                remark = ""
                if action.status != "ON_TRACK" and week == current:
                    remark = "Field work moved by one week; catching up in the current cycle."

                actual = WeeklyActual.objects.create(
                    action=action,
                    week=week,
                    actual_value=Decimal(str(value)),
                    variance_remark=remark,
                    approval_status=status,
                    submitted_by=users["abebe"] if status != "DRAFT" else None,
                    submitted_at=timezone.now() if status != "DRAFT" else None,
                )
                if status == "SUBMITTED":
                    Approval.objects.create(
                        actual=actual,
                        status="PENDING",
                        submitted_by=users["abebe"],
                        submitted_at=timezone.now(),
                    )

        AuditLog.objects.create(
            tenant=tenant,
            actor=users["abebe"],
            resource="WEEKLY_ACTUAL",
            action="SUBMIT",
            entity_id="demo",
            payload={"approved": approved, "submitted": submitted, "drafts": drafts},
        )

        self._seed_i18n(tenant, subcities, clusters, offices, units, roles, goals, actions, months)

        self.stdout.write(self.style.SUCCESS("Demo workspace ready."))
        self.stdout.write(f"  tenant:    {tenant.name}")
        self.stdout.write(f"  subcities: {', '.join(subcity.name for subcity in subcities.values())}")
        self.stdout.write(f"  quarter:   {quarter.label} · {len(weeks)} weeks")
        self.stdout.write(f"  actions:   {len(actions)}")
        self.stdout.write(f"  actuals:   {approved} approved, {submitted} submitted, {drafts} drafts")
        self.stdout.write(f"  users:     hana, abebe, mekdes, dawit, admin (password: {DEMO_PASSWORD})")
