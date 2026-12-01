"""Add a reporting quarter together with its months and twelve weeks.

A quarter is never just one row: the calendar needs three months and twelve
weekly rows, each with the right opening date, closing date and deadline. Doing
that by hand in the admin is twelve chances to mistype a date, so this command
writes the whole structure in one transaction.

    # the next quarter after the newest one, months derived from its start date
    python manage.py create_quarter --dry-run
    python manage.py create_quarter --activate

    # a specific quarter for a specific fiscal year
    python manage.py create_quarter --year 2019 --sequence 3 --start 2027-01-25 --activate

    # what already exists, per fiscal year
    python manage.py create_quarter --list

The dashboard follows the dates: the quarter that covers today is the one the
whole workspace reports against, and it rolls over on its own the day the next
quarter starts. `--activate` is only for starting early — it pins the new
quarter for reporting before its first week opens, and the pin releases when
that quarter ends. A fiscal year that does not exist yet is created by the same
call: pass `--year 2019` once and the year, its dates and its first quarter are
written together.
"""

from datetime import date, timedelta

from django.core.management.base import BaseCommand, CommandError

from organization.models import Tenant
from planning.ethiopian import add_months
from planning.models import FiscalYear, Quarter
from planning.services import (
    create_quarter_structure,
    current_quarter,
    fiscal_year_dates,
    next_quarter_start,
    planning_settings,
    resolve_months,
    week_of_quarter,
)


def ordinal(number: int) -> str:
    if 10 <= number % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


class Command(BaseCommand):
    help = "Create a reporting quarter with its months and twelve weeks."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", help="Tenant slug. Defaults to the only tenant.")
        parser.add_argument("--year", type=int, help="Fiscal year number. Defaults to the newest one.")
        parser.add_argument("--sequence", type=int, help="Quarter number inside the fiscal year.")
        parser.add_argument("--start", help="First day of the quarter, YYYY-MM-DD.")
        parser.add_argument(
            "--end",
            help="Last day of the quarter, YYYY-MM-DD. Defaults to the last day of its last month.",
        )
        parser.add_argument("--label", help="Quarter label, e.g. “Quarter 3”.")
        parser.add_argument("--cycle-label", help="Cycle label, e.g. “3rd 90-day cycle”.")
        parser.add_argument("--months", help="Comma separated month names, three of them.")
        parser.add_argument(
            "--activate",
            action="store_true",
            help="Make this the quarter the dashboard reads; deactivates the others.",
        )
        parser.add_argument("--dry-run", action="store_true", help="Print the plan and change nothing.")
        parser.add_argument(
            "--list",
            action="store_true",
            help="List the fiscal years and quarters that exist, then exit.",
        )

    def handle(self, *args, **options):
        dry_run = bool(options.get("dry_run"))
        tenant = self.resolve_tenant(options.get("tenant"))
        if options.get("list"):
            self.print_calendar(tenant)
            return
        fiscal_year = self.resolve_fiscal_year(
            tenant, options.get("year"), options.get("start"), create=not dry_run
        )
        sequence = options.get("sequence") or self.next_sequence(fiscal_year)
        start = self.parse_date(options.get("start")) or self.next_start(tenant)
        months = self.months_for(options.get("months"), start)
        # The quarter runs to the last day of its last month: the weeks follow the
        # months, so the months decide where a quarter opens and closes.
        end = self.parse_date(options.get("end")) or add_months(start, len(months)) - timedelta(days=1)

        if end <= start:
            raise CommandError("The closing date must come after the opening date.")
        if not dry_run and Quarter.objects.filter(fiscal_year=fiscal_year, sequence=sequence).exists():
            raise CommandError(
                f"{fiscal_year} already has quarter {sequence}. Pass --sequence with the next number."
            )

        label = options.get("label") or f"Quarter {sequence}"
        cycle_label = options.get("cycle_label") or f"{ordinal(sequence)} 90-day cycle"

        self.stdout.write(f"Tenant       {tenant.slug}")
        self.stdout.write(f"Fiscal year  {fiscal_year.label} ({fiscal_year.year})")
        self.stdout.write(f"Quarter      {label} · {cycle_label}")
        self.stdout.write(f"Dates        {start} → {end}")
        self.stdout.write(f"Months       {', '.join(name for name, _am, _om in months)}")
        self.stdout.write("Weeks        four a month, week 1 on each month's first day")
        if options.get("activate"):
            self.stdout.write("Activation   pinned for reporting, even before its first week opens")

        if options.get("dry_run"):
            self.stdout.write(self.style.WARNING("Dry run: nothing was written."))
            return
        quarter = self.create_quarter(fiscal_year, sequence, label, cycle_label, start, end, months, options["activate"])
        self.stdout.write(
            self.style.SUCCESS(
                f"Created {quarter.label} with {quarter.weeks.count()} weeks in {quarter.months.count()} months."
            )
        )
        self.stdout.write("Open Quarters & years in the dashboard to review or adjust the dates.")

    # ---- helpers -----------------------------------------------------------

    def print_calendar(self, tenant: Tenant) -> None:
        """One line per year, one line per quarter, with the current one marked."""

        years = FiscalYear.objects.filter(tenant=tenant).order_by("-year")
        if not years:
            self.stdout.write("No fiscal year yet. Create one with --year, for example --year 2019.")
            return
        current = current_quarter(tenant.id)
        for fiscal_year in years:
            holding = current is not None and current.fiscal_year_id == fiscal_year.pk
            mark = "  ← current year" if holding else ""
            self.stdout.write(
                f"{fiscal_year.year}  {fiscal_year.label}  ({fiscal_year.start_date} → {fiscal_year.end_date}){mark}"
            )
            for quarter in fiscal_year.quarters.order_by("sequence"):
                if current is not None and current.pk == quarter.pk:
                    mark = f"  ← current, week {week_of_quarter(quarter)}"
                elif quarter.is_active:
                    mark = "  ← pinned"
                else:
                    mark = ""
                self.stdout.write(
                    f"    Q{quarter.sequence}  {quarter.label}  "
                    f"{quarter.start_date} → {quarter.end_date}  "
                    f"{quarter.weeks.count()} weeks{mark}"
                )

    def resolve_tenant(self, slug: str | None) -> Tenant:
        if slug:
            tenant = Tenant.objects.filter(slug=slug).first()
            if tenant is None:
                raise CommandError(f"No tenant with slug “{slug}”.")
            return tenant
        tenants = list(Tenant.objects.all()[:2])
        if not tenants:
            raise CommandError("No tenant exists yet. Run `manage.py seed_demo` first.")
        if len(tenants) > 1:
            raise CommandError("Several tenants exist; pass --tenant with the slug.")
        return tenants[0]

    def resolve_fiscal_year(self, tenant: Tenant, year: int | None, start_text: str | None, *, create: bool) -> FiscalYear:
        if year is None:
            latest = FiscalYear.objects.filter(tenant=tenant).order_by("-year").first()
            if latest is None:
                raise CommandError("This tenant has no fiscal year yet; pass --year to create one.")
            return latest
        fiscal_year = FiscalYear.objects.filter(tenant=tenant, year=year).first()
        if fiscal_year is not None:
            return fiscal_year
        # A fiscal year is one Ethiopian year, but where it opens is a setting:
        # the same call that shapes the weeks shapes the year around them.
        first, last = fiscal_year_dates(year, planning_settings(tenant.id))
        values = {
            "tenant": tenant,
            "year": year,
            "label": f"Fiscal year {year}",
            "start_date": first,
            "end_date": last,
        }
        if not create:
            return FiscalYear(**values)
        return FiscalYear.objects.create(
            **values,
            is_active=not FiscalYear.objects.filter(tenant=tenant, is_active=True).exists(),
        )

    def next_sequence(self, fiscal_year: FiscalYear) -> int:
        if not fiscal_year.pk:
            return 1
        latest = fiscal_year.quarters.order_by("-sequence").first()
        return (latest.sequence + 1) if latest else 1

    def next_start(self, tenant: Tenant) -> date:
        return next_quarter_start(tenant.id)

    def months_for(self, text: str | None, start: date) -> list[tuple[str, str, str]]:
        names = [part.strip() for part in (text or "").split(",") if part.strip()] or None
        try:
            return resolve_months(start, names)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

    def parse_date(self, text: str | None) -> date | None:
        if not text:
            return None
        try:
            return date.fromisoformat(text.strip())
        except ValueError as exc:
            raise CommandError(f"“{text}” is not a YYYY-MM-DD date.") from exc

    def create_quarter(self, fiscal_year, sequence, label, cycle_label, start, end, months, activate):
        """The same writer the API and the settings use, so they cannot drift."""

        return create_quarter_structure(
            fiscal_year=fiscal_year,
            sequence=sequence,
            start=start,
            end=end,
            months=months,
            label=label,
            cycle_label=cycle_label,
            activate=activate,
        )
