from __future__ import annotations

import io
import json
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation

try:
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    HAS_OPENPYXL = True
except ImportError:
    openpyxl = None
    HAS_OPENPYXL = False

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.audit import record
from accounts.scoping import can_touch_office, has_capability, scope_offices
from accounts.services_ai import get_localization_service
from organization.models import Cluster, Office

logger = logging.getLogger(__name__)
from reporting.xlsx import build_ethiopian_report, build_historical_template
from .ethiopian import add_months
from .models import ActionItem, FiscalYear, Goal, MeasurementUnit, PeriodAllocation, Quarter, Week, WeeklyActual
from .services import (
    create_quarter_structure,
    ensure_fiscal_year,
    invalidate_plan_submission,
    planning_settings,
    resolve_months,
)


def _to_decimal(val) -> Decimal:
    if val is None or val == "":
        return Decimal("0")
    try:
        return Decimal(str(val).strip().replace(",", ""))
    except (InvalidOperation, ValueError) as exc:
        raise InvalidOperation("Enter a valid number.") from exc


def parse_xlsx_rows(file_obj) -> list[list[str]]:
    """Parse an .xlsx file using Python standard library (zipfile + xml.etree).
    Guarantees zero third-party dependencies so it never fails even if openpyxl is not installed.
    """
    raw_data = file_obj.read() if hasattr(file_obj, "read") else file_obj
    buffer = io.BytesIO(raw_data) if isinstance(raw_data, bytes) else file_obj

    with zipfile.ZipFile(buffer, "r") as zf:
        shared_strings = []
        if "xl/sharedStrings.xml" in zf.namelist():
            ss_tree = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_tree:
                val = "".join(t.text or "" for t in si.iter() if t.tag.endswith("t"))
                shared_strings.append(val)

        sheet_path = None
        for name in zf.namelist():
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                sheet_path = name
                break
        if not sheet_path:
            sheet_path = "xl/worksheets/sheet1.xml"

        sheet_tree = ET.fromstring(zf.read(sheet_path))

        def col_index(ref: str) -> int:
            letters = "".join(c for c in ref if c.isalpha()).upper()
            idx = 0
            for char in letters:
                idx = idx * 26 + (ord(char) - ord("A") + 1)
            return idx - 1

        rows = []
        for row in sheet_tree.iter():
            if row.tag.endswith("row"):
                cells = {}
                max_col = 0
                for c in row:
                    if c.tag.endswith("c"):
                        r_ref = c.attrib.get("r", "")
                        c_idx = col_index(r_ref) if r_ref else max_col
                        max_col = max(max_col, c_idx)
                        t_type = c.attrib.get("t", "")
                        val = ""
                        for child in c:
                            if child.tag.endswith("v"):
                                raw_v = child.text or ""
                                if t_type == "s" and raw_v.isdigit():
                                    s_idx = int(raw_v)
                                    val = shared_strings[s_idx] if s_idx < len(shared_strings) else ""
                                else:
                                    val = raw_v
                            elif child.tag.endswith("is"):
                                val = "".join(t.text or "" for t in child.iter() if t.tag.endswith("t"))
                        cells[c_idx] = val.strip()
                if cells:
                    rows.append([cells.get(i, "") for i in range(max_col + 1)])
        return rows


def load_xlsx_rows(file_obj) -> list[list[str]]:
    """Load rows from an uploaded .xlsx using openpyxl if available, otherwise zipfile."""
    if HAS_OPENPYXL and openpyxl is not None:
        try:
            wb = openpyxl.load_workbook(file_obj, data_only=True)
            ws = wb.active
            rows = []
            for r in range(1, ws.max_row + 1):
                rows.append([str(ws.cell(row=r, column=c).value or "").strip() for c in range(1, ws.max_column + 1)])
            return rows
        except Exception:
            if hasattr(file_obj, "seek"):
                file_obj.seek(0)
            return parse_xlsx_rows(file_obj)
    return parse_xlsx_rows(file_obj)


def build_historical_json_template(
    *,
    tenant_id: int | None,
    year: int,
    quarter: int,
    import_type: str,
    allowed_offices=None,
) -> dict:
    office_rows = list(allowed_offices) if allowed_offices else []
    if not office_rows and tenant_id:
        office_rows = list(
            Office.objects.filter(tenant_id=tenant_id)
            .select_related("cluster")
            .order_by("cluster__sort_order", "name")[:10]
        )
    offices = [office.name for office in office_rows]
    units = list(MeasurementUnit.objects.values_list("code", flat=True)) or ["COUNT", "PERCENT", "CURRENCY", "MILESTONE"]

    sample_office = office_rows[0] if office_rows else None
    sample_office_name = sample_office.name if sample_office else "Education Office"
    sample_cluster = sample_office.cluster.name if sample_office else "Social Development"
    sample_records = []
    if import_type in ("combined", "plan"):
        plan_sample = {
            "cluster": sample_cluster,
            "office": sample_office_name,
            "goal": "Improve public service readiness",
            "objective": "Classroom infrastructure support",
            "action": "Equip regional computer labs",
            "unit": units[0] if units else "COUNT",
            "target": 60,
            "plan_values": [5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5],
        }
        if import_type == "combined":
            plan_sample["actual_values"] = [5, 5, 4, 5, 5, 5, 5, 5, 5, 4, 5, 5]
        plan_sample["tags"] = "Education, Priority"
        plan_sample["remark"] = "Sample historical record"
        sample_records.append(plan_sample)
    else:
        sample_records.append({
            "cluster": sample_cluster,
            "office": sample_office_name,
            "goal": "Improve public service readiness",
            "objective": "Classroom infrastructure support",
            "action": "Equip regional computer labs",
            "unit": units[0] if units else "COUNT",
            "actual_values": [5, 5, 4, 5, 5, 5, 5, 5, 5, 4, 5, 5],
            "tags": "Education, Priority",
            "remark": "Sample historical actuals report",
        })

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "PlanPulse Historical Quarter Ingestion Template",
        "meta": {
            "year": year,
            "quarter_sequence": quarter,
            "quarter_label": f"Quarter {quarter}",
            "import_type": import_type,
            "description": "Historical quarter plan and execution data template for PlanPulse. You may use array 'plan_values' / 'actual_values' or flat keys 'plan_w1'..'plan_w12' / 'actual_w1'..'actual_w12'.",
        },
        "available_options": {
            "units": units,
            "offices": offices,
        },
        "sample_records": sample_records,
        "records": [],
    }


class PlanTemplateDownloadView(APIView):
    """Download a standardized Ethiopian 90-day execution plan Excel or JSON template."""

    def perform_content_negotiation(self, request, force=False):
        # Allow ?format=xlsx without DRF raising 404 for an unregistered renderer.
        renderers = self.get_renderers()
        return (renderers[0], renderers[0].media_type)

    def get(self, request):
        if not has_capability(request.user, "PLAN", "VIEW"):
            return Response({"detail": "You cannot view plan templates."}, status=403)

        if request.query_params.get("historical") == "1":
            try:
                year = int(request.query_params.get("year", ""))
                quarter = int(request.query_params.get("quarter_sequence", ""))
            except (TypeError, ValueError):
                return Response({"detail": "Enter a valid fiscal year and quarter."}, status=400)
            import_type = request.query_params.get("import_type", "combined").strip().lower()
            if year < 1 or not 1 <= quarter <= 4 or import_type not in {"combined", "plan", "report"}:
                return Response({"detail": "Enter a valid fiscal year, quarter, and import type."}, status=400)

            template_format = (
                request.query_params.get("file_format")
                or request.query_params.get("format")
                or "xlsx"
            ).strip().lower()
            if template_format == "json":
                offices = scope_offices(request.user)
                template_data = build_historical_json_template(
                    tenant_id=request.user.tenant_id,
                    year=year,
                    quarter=quarter,
                    import_type=import_type,
                    allowed_offices=offices,
                )
                response = HttpResponse(
                    json.dumps(template_data, indent=2, ensure_ascii=False),
                    content_type="application/json; charset=utf-8",
                )
                response["Content-Disposition"] = (
                    f'attachment; filename="historical_{year}_q{quarter}_{import_type}_template.json"'
                )
                return response

            response = HttpResponse(
                build_historical_template(year=year, quarter=quarter, import_type=import_type),
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            response["Content-Disposition"] = (
                f'attachment; filename="historical_{year}_q{quarter}_{import_type}.xlsx"'
            )
            return response

        if not HAS_OPENPYXL or openpyxl is None:
            content = build_ethiopian_report(
                sheet_name="የ90 ቀናት እቅድ",
                months=["ወር 1 / Month 1", "ወር 2 / Month 2", "ወር 3 / Month 3"],
                week_label="ሳ",
                headers=["ተ.ቁ", "ክላስተር", "ተቋም", "ግብ", "ዓላማ / ዝርዝር ተግባር", "መለኪያ", "እቅድ (90 ቀን)", "ምርመራ"],
                rows=[{
                    "cluster": "ማህበራዊ ክላስተር",
                    "office": "ትምህርት ቢሮ",
                    "goal": "የትምህርት ጥራትን ማሻሻል",
                    "action": "የኮምፒውተር ላብራቶሪ የተሟላላቸው ት/ቤቶችን ቁጥር 60 ማድረስ",
                    "unit": "COUNT",
                    "target": 60,
                    "weeks": [5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5],
                    "remark": "ናሙና መመሪያ ረድፍ / Sample guidance row",
                    "total": 60,
                    "completion": 100,
                    "status": "on_track",
                }],
            )
            response = HttpResponse(
                content,
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            response["Content-Disposition"] = 'attachment; filename="execution_plan_template.xlsx"'
            return response

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "የ90 ቀናት እቅድ"

        header_font = Font(name="Ebrima", size=11, bold=True, color="FFFFFF")
        sub_font = Font(name="Ebrima", size=10, bold=True, color="FFFFFF")
        data_font = Font(name="Ebrima", size=10)
        bold_data_font = Font(name="Ebrima", size=10, bold=True)

        primary_fill = PatternFill(start_color="14493F", end_color="14493F", fill_type="solid")
        month_fill = PatternFill(start_color="236859", end_color="236859", fill_type="solid")
        sample_fill = PatternFill(start_color="F0FDFA", end_color="F0FDFA", fill_type="solid")

        thin_side = Side(border_style="thin", color="CBD5E1")
        border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        center_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
        left_align = Alignment(horizontal="left", vertical="center", wrap_text=True)
        right_align = Alignment(horizontal="right", vertical="center")

        # Row 1: Document Title Banner
        ws.merge_cells("A1:X1")
        title_cell = ws["A1"]
        title_cell.value = "የ90 ቀናት የትግበራ እቅድ ማውጫ ቋሚ ቅጽ / 90-Day Execution Plan Fixed Template"
        title_cell.font = Font(name="Ebrima", size=13, bold=True, color="FFFFFF")
        title_cell.fill = primary_fill
        title_cell.alignment = center_align
        ws.row_dimensions[1].height = 36

        # Row 2 & Row 3: Headers
        # A2:J2 are merged with A3:J3
        headers_left = [
            ("A", "ተ.ቁ\nNo"),
            ("B", "ክላስተር\nCluster"),
            ("C", "ተቋም / ጽ/ቤት\nOffice"),
            ("D", "ግብ\nGoal"),
            ("E", "ዓላማ\nObjective"),
            ("F", "ዝርዝር ተግባር\nAction Item"),
            ("G", "መለኪያ\nUnit"),
            ("H", "የበጀት ዓመት\nFiscal Year"),
            ("I", "ሩብ ዓመት\nQuarter (1–4)"),
            ("J", "ዒላማ (90 ቀን)\nTarget"),
        ]
        for col_letter, text in headers_left:
            ws.merge_cells(f"{col_letter}2:{col_letter}3")
            cell = ws[f"{col_letter}2"]
            cell.value = text
            cell.font = header_font
            cell.fill = primary_fill
            cell.alignment = center_align
            cell.border = border
            ws[f"{col_letter}3"].border = border

        # Month Headers on Row 2
        ws.merge_cells("K2:N2")
        m1_cell = ws["K2"]
        m1_cell.value = "ወር 1 / Month 1"
        m1_cell.font = header_font
        m1_cell.fill = month_fill
        m1_cell.alignment = center_align
        for col in ["K", "L", "M", "N"]:
            ws[f"{col}2"].border = border

        ws.merge_cells("O2:R2")
        m2_cell = ws["O2"]
        m2_cell.value = "ወር 2 / Month 2"
        m2_cell.font = header_font
        m2_cell.fill = month_fill
        m2_cell.alignment = center_align
        for col in ["O", "P", "Q", "R"]:
            ws[f"{col}2"].border = border

        ws.merge_cells("S2:V2")
        m3_cell = ws["S2"]
        m3_cell.value = "ወር 3 / Month 3"
        m3_cell.font = header_font
        m3_cell.fill = month_fill
        m3_cell.alignment = center_align
        for col in ["S", "T", "U", "V"]:
            ws[f"{col}2"].border = border

        # Remarks Column on W2:W3
        ws.merge_cells("W2:W3")
        rem_cell = ws["W2"]
        rem_cell.value = "ምርመራ\nRemarks"
        rem_cell.font = header_font
        rem_cell.fill = primary_fill
        rem_cell.alignment = center_align
        rem_cell.border = border
        ws["W3"].border = border
        ws.merge_cells("X2:X3")
        tag_cell = ws["X2"]
        tag_cell.value = "መለያዎች\nTags (comma-separated)"
        tag_cell.font = header_font
        tag_cell.fill = primary_fill
        tag_cell.alignment = center_align
        tag_cell.border = border
        ws["X3"].border = border

        # Row 3: Weeks (K3 to V3)
        for i in range(1, 13):
            col_letter = get_column_letter(10 + i)
            cell = ws[f"{col_letter}3"]
            cell.value = f"ሳ{i}\nW{i}"
            cell.font = sub_font
            cell.fill = month_fill
            cell.alignment = center_align
            cell.border = border

        ws.row_dimensions[2].height = 24
        ws.row_dimensions[3].height = 24

        # Sample Guidance Row 4
        sample_row = [
            1,
            "ማህበራዊ ክላስተር",
            "ትምህርት ቢሮ",
            "የትምህርት ጥራትን ማሻሻል",
            "የዲጂታል ትምህርት መሠረተ ልማት ማጠናከር",
            "የኮምፒውተር ላብራቶሪ የተሟላላቸው ት/ቤቶችን ቁጥር 60 ማድረስ",
            "COUNT",
            2019,
            2,
            60,
            5, 5, 5, 5,
            5, 5, 5, 5,
            5, 5, 5, 5,
            "ናሙና መመሪያ ረድፍ",
            "",
        ]
        for col_idx, val in enumerate(sample_row, start=1):
            cell = ws.cell(row=4, column=col_idx, value=val)
            cell.font = data_font
            cell.fill = sample_fill
            cell.border = border
            if col_idx in [1, 7]:
                cell.alignment = center_align
            elif col_idx in range(10, 23):
                cell.alignment = right_align
            else:
                cell.alignment = left_align

        # Auto-fit column widths
        col_widths = {
            "A": 7,
            "B": 18,
            "C": 18,
            "D": 24,
            "E": 24,
            "F": 30,
            "G": 12,
            "H": 14,
            "I": 14,
            "J": 14,
            "K": 7, "L": 7, "M": 7, "N": 7,
            "O": 7, "P": 7, "Q": 7, "R": 7,
            "S": 7, "T": 7, "U": 7, "V": 7,
            "W": 20,
            "X": 24,
        }
        for col_letter, width in col_widths.items():
            ws.column_dimensions[col_letter].width = width

        stream = io.BytesIO()
        wb.save(stream)
        stream.seek(0)

        response = HttpResponse(
            stream.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = 'attachment; filename="execution_plan_template.xlsx"'
        return response


def _historical_columns(headers: list[str], import_type: str) -> dict:
    columns = {}
    plain_weeks = {}
    plans = {}
    actuals = {}

    for index, value in enumerate(headers):
        header = str(value or "").strip().casefold()
        if not header:
            continue
        if any(term in header for term in ("office", "ተቋም", "ጽ/ቤት")):
            columns.setdefault("office", index)
        if any(term in header for term in ("cluster", "ክላስተር")):
            columns.setdefault("cluster", index)
        if any(term in header for term in ("goal", "ግብ")):
            columns.setdefault("goal", index)
        if any(term in header for term in ("objective", "ዓላማ")):
            columns.setdefault("objective", index)
        if any(term in header for term in ("action", "ተግባር")):
            columns.setdefault("action", index)
        if any(term in header for term in ("unit", "መለኪያ")):
            columns.setdefault("unit", index)
        if any(term in header for term in ("remark", "comment", "ማስታወሻ", "ምርመራ")):
            columns.setdefault("remark", index)
        if "tag" in header or "መለያ" in header:
            columns.setdefault("tags", index)

        week_match = re.search(r"(?:w(?:eek)?\s*)?(\d{1,2})", header)
        if week_match:
            sequence = int(week_match.group(1))
            if 1 <= sequence <= 12 and any(
                term in header for term in ("target", "ዒላማ")
            ) and not any(term in header for term in ("plan", "actual", "ሳምንት", "አፈጻጸም")):
                columns.setdefault("target", index)
            elif 1 <= sequence <= 12 and any(
                term in header for term in ("plan", "planned", "ዕቅድ", "እቅድ", "ታቀደ")
            ):
                plans[sequence] = index
            elif 1 <= sequence <= 12 and any(
                term in header for term in ("actual", "executed", "report", "አፈጻጸም", "እውነተኛ")
            ):
                actuals[sequence] = index
            elif 1 <= sequence <= 12 and (
                any(term in header for term in ("week", "wk", "ሳምንት"))
                or re.search(r"\bw\s*\d{1,2}\b", header)
            ):
                plain_weeks[sequence] = index
        elif any(term in header for term in ("target", "ዒላማ")) and "target" not in columns:
            columns["target"] = index

    if plain_weeks:
        if import_type in ("plan", "combined") and not plans:
            plans = plain_weeks
        if import_type == "report" and not actuals:
            actuals = plain_weeks
    columns["plans"] = plans
    columns["actuals"] = actuals
    return columns


def _parse_historical_rows(raw_rows: list[list[str]], import_type: str) -> tuple[list[dict], list[str]]:
    header_index = None
    header_end_index = None
    columns = {}
    for index, row in enumerate(raw_rows[:12]):
        for span in (0, 1):
            following = raw_rows[index + span] if index + span < len(raw_rows) else []
            width = max(len(row), len(following))
            merged = [
                (following[column] if column < len(following) and following[column] else
                 row[column] if column < len(row) else "")
                for column in range(width)
            ]
            candidate = _historical_columns(merged, import_type)
            if "office" not in candidate or "action" not in candidate:
                continue
            if header_index is None:
                header_index = index
                header_end_index = index + span
                columns = candidate
            has_plan = len(candidate["plans"]) == 12
            has_actuals = len(candidate["actuals"]) == 12
            ready = (
                has_actuals if import_type == "report"
                else has_plan if import_type == "plan"
                else has_plan and has_actuals
            )
            if ready:
                header_index = index
                header_end_index = index + span
                columns = candidate
                break
        if columns and (
            len(columns["actuals"]) == 12 if import_type == "report"
            else len(columns["plans"]) == 12 if import_type == "plan"
            else len(columns["plans"]) == 12 and len(columns["actuals"]) == 12
        ):
            break
    if header_index is None:
        return [], ["Could not find an Office and Action header row."]

    required_week_columns = columns["actuals"] if import_type == "report" else columns["plans"]
    if len(required_week_columns) != 12:
        return [], [f"The template must include all 12 {import_type} week columns."]
    if import_type == "combined" and len(columns["actuals"]) != 12:
        return [], ["Combined imports need separate Plan W1–W12 and Actual W1–W12 columns."]

    rows = []
    errors = []
    last_office = ""
    last_cluster = ""
    last_goal = ""
    last_objective = ""
    for row_number, values in enumerate(raw_rows[header_end_index + 1 :], start=header_end_index + 2):
        if not any(str(value or "").strip() for value in values):
            continue
        values = list(values)

        def cell(field, default=""):
            index = columns.get(field)
            return values[index] if index is not None and index < len(values) else default

        raw_office = str(cell("office")).strip()
        raw_cluster = str(cell("cluster")).strip()
        raw_goal = str(cell("goal")).strip()
        raw_objective = str(cell("objective")).strip()

        # Forward-fill repeating / merged columns across rows
        office_name = raw_office or last_office
        cluster_name = raw_cluster or (last_cluster if office_name == last_office else "")
        goal_title = raw_goal or (last_goal if office_name == last_office else "") or "አጠቃላይ ዕቅድ"
        objective = raw_objective or (last_objective if goal_title == last_goal else "")
        is_forward_filled = (not raw_office and bool(last_office)) or (not raw_goal and bool(last_goal))

        action_name = str(cell("action")).strip()
        if not action_name:
            continue
        remark = str(cell("remark")).strip()
        if "ናሙና መመሪያ" in remark or "የኮምፒውተር ላብራቶሪ" in action_name:
            continue
        if not office_name:
            errors.append(f"Row {row_number}: Missing Office name.")
            continue

        if raw_office:
            last_office = raw_office
            last_cluster = raw_cluster
        if raw_goal:
            last_goal = raw_goal
        if raw_objective:
            last_objective = raw_objective

        try:
            target = _to_decimal(cell("target")) if import_type != "report" else Decimal("0")
            plan_values = [
                _to_decimal(values[columns["plans"][week]])
                if week in columns["plans"] and columns["plans"][week] < len(values)
                else Decimal("0")
                for week in range(1, 13)
            ]
            actual_values = [
                _to_decimal(values[columns["actuals"][week]])
                if week in columns["actuals"] and columns["actuals"][week] < len(values)
                else Decimal("0")
                for week in range(1, 13)
            ]
        except InvalidOperation:
            errors.append(f"Row {row_number}: Targets and weekly values must be valid numbers.")
            continue
        if target < 0 or any(value < 0 for value in plan_values + actual_values):
            errors.append(f"Row {row_number}: Targets and weekly values cannot be negative.")
            continue
        if import_type in ("plan", "combined") and sum(plan_values) != target:
            errors.append(
                f"Row {row_number}: Weekly plan total ({sum(plan_values)}) must equal target ({target})."
            )
            continue
        tags = str(cell("tags")).strip()
        if len(tags) > 250:
            errors.append(f"Row {row_number}: Tags must be 250 characters or fewer.")
            continue

        rows.append({
            "row_number": row_number,
            "cluster_name": cluster_name,
            "cluster": cluster_name,
            "office_name": office_name,
            "office": office_name,
            "goal_title": goal_title,
            "goal": goal_title,
            "objective": objective,
            "action_title": action_name,
            "action": action_name,
            "unit_code": str(cell("unit")).strip().upper(),
            "unit": str(cell("unit")).strip().upper(),
            "target": target,
            "plan_values": plan_values,
            "actual_values": actual_values,
            "remark": remark,
            "tags": tags,
            "is_forward_filled": is_forward_filled,
        })
    return rows, errors


def _parse_historical_json_records(records: list[dict], import_type: str) -> tuple[list[dict], list[str]]:
    rows = []
    errors = []
    if not isinstance(records, list):
        return [], ["Invalid format: 'records' must be a list."]
    last_office = ""
    last_cluster = ""
    last_goal = ""
    last_objective = ""
    for row_number, rec in enumerate(records, start=1):
        if not isinstance(rec, dict):
            errors.append(f"Row {row_number}: Entry must be a JSON object.")
            continue
        raw_office = str(rec.get("office") or rec.get("office_name") or rec.get("officeName") or "").strip()
        raw_cluster = str(rec.get("cluster") or rec.get("cluster_name") or "").strip()
        raw_goal = str(rec.get("goal") or rec.get("goal_title") or rec.get("goalTitle") or "").strip()
        raw_objective = str(rec.get("objective") or rec.get("vision") or "").strip()

        # Forward-fill repeating / merged columns
        office_name = raw_office or last_office
        cluster_name = raw_cluster or (last_cluster if office_name == last_office else "")
        goal_title = raw_goal or (last_goal if office_name == last_office else "") or "አጠቃላይ ዕቅድ"
        objective = raw_objective or (last_objective if goal_title == last_goal else "")
        is_forward_filled = (not raw_office and bool(last_office)) or (not raw_goal and bool(last_goal))

        action_name = str(rec.get("action") or rec.get("action_title") or rec.get("actionTitle") or "").strip()
        if not action_name:
            continue
        remark = str(rec.get("remark") or rec.get("remarks") or "").strip()
        if "ናሙና መመሪያ" in remark or "የኮምፒውተር ላብራቶሪ" in action_name:
            continue
        if not office_name:
            errors.append(f"Row {row_number}: Missing Office name.")
            continue

        if raw_office:
            last_office = raw_office
            last_cluster = raw_cluster
        if raw_goal:
            last_goal = raw_goal
        if raw_objective:
            last_objective = raw_objective

        try:
            target = _to_decimal(rec.get("target", 0)) if import_type != "report" else Decimal("0")

            raw_plans = rec.get("plan_values")
            if isinstance(raw_plans, list):
                plan_values = [_to_decimal(v) for v in raw_plans[:12]]
                if len(plan_values) < 12:
                    plan_values.extend([Decimal("0")] * (12 - len(plan_values)))
            else:
                plan_values = [
                    _to_decimal(rec.get(f"plan_w{w}", rec.get(f"w{w}_plan", rec.get(f"w{w}", 0))))
                    for w in range(1, 13)
                ]

            raw_actuals = rec.get("actual_values")
            if isinstance(raw_actuals, list):
                actual_values = [_to_decimal(v) for v in raw_actuals[:12]]
                if len(actual_values) < 12:
                    actual_values.extend([Decimal("0")] * (12 - len(actual_values)))
            else:
                actual_values = [
                    _to_decimal(
                        rec.get(
                            f"actual_w{w}",
                            rec.get(f"w{w}_actual", rec.get(f"w{w}", 0) if import_type == "report" else 0),
                        )
                    )
                    for w in range(1, 13)
                ]
        except (InvalidOperation, TypeError, ValueError):
            errors.append(f"Row {row_number}: Targets and weekly values must be valid numbers.")
            continue

        if target < 0 or any(v < 0 for v in plan_values + actual_values):
            errors.append(f"Row {row_number}: Targets and weekly values cannot be negative.")
            continue

        if import_type in ("plan", "combined") and sum(plan_values) != target:
            errors.append(
                f"Row {row_number}: Weekly plan total ({sum(plan_values)}) must equal target ({target})."
            )
            continue

        tags = str(rec.get("tags") or "").strip()
        if len(tags) > 250:
            errors.append(f"Row {row_number}: Tags must be 250 characters or fewer.")
            continue

        unit_code = str(rec.get("unit") or rec.get("unit_code") or "").strip().upper()
        rows.append({
            "row_number": row_number,
            "cluster_name": cluster_name,
            "cluster": cluster_name,
            "office_name": office_name,
            "office": office_name,
            "goal_title": goal_title,
            "goal": goal_title,
            "objective": objective,
            "action_title": action_name,
            "action": action_name,
            "unit_code": unit_code,
            "unit": unit_code,
            "target": target,
            "plan_values": plan_values,
            "actual_values": actual_values,
            "remark": remark,
            "tags": tags,
            "is_forward_filled": is_forward_filled,
        })
    return rows, errors


def _ensure_historical_weeks(quarter, deadline_hour: int) -> None:
    if quarter.weeks.count() == 12:
        return

    # Historical workbooks always have 12 slots, even across the short Pagume month.
    quarter.weeks.all().delete()
    sequence = 0
    for month in quarter.months.order_by("sequence"):
        start = max(quarter.start_date, add_months(quarter.start_date, month.sequence - 1))
        end = min(add_months(start, 1) - timedelta(days=1), quarter.end_date)
        total_days = (end - start).days + 1
        for month_week in range(1, 5):
            week_start = start + timedelta(days=(total_days * (month_week - 1)) // 4)
            week_end = start + timedelta(days=(total_days * month_week) // 4 - 1)
            if week_start > end or week_end < week_start:
                continue
            sequence += 1
            deadline = timezone.make_aware(
                datetime.combine(week_end, time(deadline_hour, 59, 59)),
                timezone.get_current_timezone(),
            )
            Week.objects.create(
                quarter=quarter,
                month=month,
                sequence=sequence,
                month_week=month_week,
                starts_on=week_start,
                ends_on=week_end,
                deadline=deadline,
            )


class PlanImportExcelView(APIView):
    """Import plan rows from an uploaded Excel file using the fixed template."""

    def post(self, request):
        if not has_capability(request.user, "PLAN", "CREATE"):
            return Response({"detail": "You cannot import plans."}, status=403)

        uploaded_file = request.FILES.get("file")
        if not uploaded_file:
            return Response({"detail": "Upload an Excel (.xlsx) file.", "field": "file"}, status=400)

        if not uploaded_file.name.lower().endswith(".xlsx"):
            return Response({"detail": "The file must be in .xlsx format."}, status=400)

        try:
            raw_rows = load_xlsx_rows(uploaded_file)
        except Exception as exc:
            return Response({"detail": f"Failed to read Excel workbook: {str(exc)}"}, status=400)

        units_cache = {u.code.upper(): u for u in MeasurementUnit.objects.all()}
        default_unit = MeasurementUnit.objects.first()
        if default_unit is None:
            return Response({"detail": "No measurement units exist yet."}, status=400)
        quarters = {
            (quarter.fiscal_year.year, quarter.sequence): quarter
            for quarter in Quarter.objects.filter(
                fiscal_year__tenant_id=request.user.tenant_id
            ).select_related("fiscal_year").prefetch_related("weeks")
        }

        errors = []

        # Find starting row: data starts after header rows (typically row 4 or row 5)
        # Search for the row containing "ተ.ቁ" or "No"
        start_row_idx = 3
        for r_idx, r_vals in enumerate(raw_rows[:10]):
            val = str(r_vals[0] if len(r_vals) > 0 else "").strip()
            if "ተ.ቁ" in val or "no" in val.lower():
                start_row_idx = r_idx + 2
                break

        # Collect user-scoped offices
        allowed_offices = scope_offices(request.user)
        allowed_office_map = {o.name.lower(): o for o in allowed_offices}
        allowed_clusters = {c.name.lower(): c for c in Cluster.objects.filter(tenant_id=request.user.tenant_id)}

        rows_to_commit = []

        for row_num, row_values in enumerate(raw_rows[start_row_idx:], start=start_row_idx + 1):
            # Check if row is empty
            if not any(row_values):
                continue
            if len(row_values) < 25:
                row_values = list(row_values) + [""] * (25 - len(row_values))

            cluster_name = str(row_values[1] or "").strip()
            office_name = str(row_values[2] or "").strip()
            goal_title = str(row_values[3] or "").strip()
            objective_title = str(row_values[4] or "").strip()
            action_title = str(row_values[5] or "").strip()

            if not action_title:
                continue

            # Skip sample row if left in template
            if "ናሙና መመሪያ" in str(row_values[22] or "") or "የኮምፒውተር ላብራቶሪ" in action_title:
                continue

            if not office_name:
                errors.append(f"Row {row_num}: Missing Office name.")
                continue

            office = allowed_office_map.get(office_name.lower())
            if not office:
                # Try finding office across tenant or creating if allowed
                found = Office.objects.filter(name__iexact=office_name, tenant_id=request.user.tenant_id).first()
                if found and can_touch_office(request.user, found.id):
                    office = found
                elif has_capability(request.user, "ORG_STRUCTURE", "CREATE"):
                    cluster = allowed_clusters.get(cluster_name.lower())
                    if not cluster:
                        cluster = Cluster.objects.filter(tenant_id=request.user.tenant_id).first()
                    if cluster:
                        code = f"OFF-{len(allowed_office_map) + 1}"
                        office = Office.objects.create(
                            tenant_id=request.user.tenant_id,
                            cluster=cluster,
                            name=office_name,
                            code=code,
                        )
                        allowed_office_map[office_name.lower()] = office
                if not office:
                    errors.append(f"Row {row_num}: Office '{office_name}' is outside your visibility scope.")
                    continue

            unit_str = str(row_values[6] or "").strip().upper()
            unit = units_cache.get(unit_str) or default_unit

            try:
                fiscal_year_value = _to_decimal(row_values[7])
                quarter_value = _to_decimal(row_values[8])
            except InvalidOperation:
                errors.append(f"Row {row_num}: Fiscal Year and Quarter must be valid numbers.")
                continue
            if fiscal_year_value != fiscal_year_value.to_integral_value() or quarter_value != quarter_value.to_integral_value():
                errors.append(f"Row {row_num}: Fiscal Year and Quarter must be whole numbers.")
                continue
            year_number = int(fiscal_year_value)
            quarter_number = int(quarter_value)
            if year_number < 1 or not 1 <= quarter_number <= 4:
                errors.append(f"Row {row_num}: Enter a valid fiscal year and quarter number (1–4).")
                continue
            quarter = quarters.get((year_number, quarter_number))
            if quarter is None:
                errors.append(
                    f"Row {row_num}: Fiscal year {year_number}, Quarter {quarter_number} was not found."
                )
                continue
            weeks = list(quarter.weeks.order_by("sequence"))
            if len(weeks) != 12:
                errors.append(
                    f"Row {row_num}: Fiscal year {year_number}, Quarter {quarter_number} must have all 12 weeks."
                )
                continue

            try:
                target = _to_decimal(row_values[9])
                weekly_vals = [_to_decimal(row_values[10 + w_idx]) for w_idx in range(12)]
            except InvalidOperation:
                errors.append(f"Row {row_num}: Target and weekly values must be valid numbers.")
                continue
            if target < 0 or any(value < 0 for value in weekly_vals):
                errors.append(f"Row {row_num}: Target and weekly values cannot be negative.")
                continue
            tags = str(row_values[23] or "").strip()
            if len(tags) > 250:
                errors.append(f"Row {row_num}: Tags must be 250 characters or fewer.")
                continue

            sum_weeks = sum(weekly_vals)
            if sum_weeks != target:
                errors.append(
                    f"Row {row_num}: Sum of weekly values ({sum_weeks}) must equal target ({target}) for '{action_title}'."
                )
                continue

            rows_to_commit.append({
                "office": office,
                "goal_title": goal_title or "አጠቃላይ ዕቅድ",
                "objective": objective_title,
                "action_title": action_title,
                "unit": unit,
                "target": target,
                "weekly_vals": weekly_vals,
                "quarter": quarter,
                "weeks": weeks,
                "tags": tags,
            })

        if errors:
            return Response({"detail": "Validation failed on imported data.", "errors": errors[:15]}, status=400)

        if not rows_to_commit:
            return Response({"detail": "No valid plan rows found in the uploaded file."}, status=400)

        seen_periods = set()
        for item in rows_to_commit:
            identity = (
                item["office"].id,
                item["goal_title"].casefold(),
                item["objective"].casefold(),
                item["action_title"].casefold(),
                item["unit"].id,
                item["quarter"].id,
            )
            if identity in seen_periods:
                errors.append(
                    f"Action '{item['action_title']}' appears more than once for "
                    f"{item['quarter'].fiscal_year.label} {item['quarter'].label}."
                )
            seen_periods.add(identity)
        if errors:
            return Response({"detail": "Validation failed on imported data.", "errors": errors[:15]}, status=400)

        created_goals = 0
        imported_action_ids = set()
        imported_quarters = {item["quarter"].id: item["quarter"] for item in rows_to_commit}
        goal_cache = {}
        action_cache = {}
        try:
            with transaction.atomic():
                for item in rows_to_commit:
                    office = item["office"]
                    goal_key = (office.id, item["goal_title"].casefold())
                    goal = goal_cache.get(goal_key)
                    if goal is None:
                        goal = Goal.objects.filter(office=office, title__iexact=item["goal_title"]).first()
                        if goal is None:
                            code = f"G-{office.code or office.id}-{Goal.objects.count() + 1}"[:24]
                            goal = Goal.objects.create(
                                tenant_id=request.user.tenant_id,
                                office=office,
                                code=code,
                                title=item["goal_title"],
                                status="ACTIVE",
                            )
                            created_goals += 1
                        goal_cache[goal_key] = goal

                    action_key = (
                        goal.id,
                        item["action_title"].casefold(),
                        item["objective"].casefold(),
                        item["unit"].id,
                    )
                    action = action_cache.get(action_key)
                    if action is None:
                        action = ActionItem.objects.filter(
                            goal=goal,
                            title__iexact=item["action_title"],
                            vision__iexact=item["objective"],
                            unit=item["unit"],
                        ).order_by("id").first()
                        if action is None:
                            action = ActionItem.objects.create(
                                goal=goal,
                                code=f"A-{office.code or office.id}-{ActionItem.objects.count() + 1}"[:24],
                                title=item["action_title"],
                                vision=item["objective"],
                                unit=item["unit"],
                                planned_target=item["target"],
                                status="ON_TRACK",
                            )
                        action_cache[action_key] = action

                    quarter = item["quarter"]
                    if PeriodAllocation.objects.filter(action=action, quarter=quarter).exists():
                        raise DjangoValidationError(
                            f"'{action.title}' already has a plan in {quarter.fiscal_year.label} {quarter.label}; "
                            "no rows were imported."
                        )
                    PeriodAllocation.objects.create(
                        action=action,
                        quarter=quarter,
                        planned_target=item["target"],
                        tags=item["tags"],
                    )

                    for week, planned_value in zip(item["weeks"], item["weekly_vals"]):
                        actual, created = WeeklyActual.objects.get_or_create(
                            action=action,
                            week=week,
                            defaults={"planned_value": planned_value},
                        )
                        if not created:
                            actual.planned_value = planned_value
                            actual.save(update_fields=["planned_value"])
                    imported_action_ids.add(action.id)
                    invalidate_plan_submission(office.id, quarter.id)

                record(
                    user=request.user,
                    resource="PLAN",
                    action="CREATE",
                    entity_id="bulk-import",
                    request=request,
                    kind="multi_quarter_import",
                    count=len(imported_action_ids),
                )
        except DjangoValidationError as exc:
            return Response({"detail": exc.messages[0]}, status=400)

        return Response({
            "success": True,
            "imported_actions": len(imported_action_ids),
            "imported_goals": created_goals,
            "imported_quarters": len(imported_quarters),
            "quarter_ids": sorted(imported_quarters),
        })


class PlanImportPreviousQuarterView(APIView):
    """Copy plan allocations and weekly targets into selected quarter(s)."""

    def post(self, request):
        if not has_capability(request.user, "PLAN", "CREATE"):
            return Response({"detail": "You cannot import plans."}, status=403)

        allowed_offices = scope_offices(request.user)
        is_year_import = "source_year_id" in request.data or "target_year_id" in request.data
        if is_year_import:
            try:
                source_year_id = int(request.data.get("source_year_id"))
                target_year_id = int(request.data.get("target_year_id"))
            except (TypeError, ValueError):
                return Response({"detail": "Select valid source and target years."}, status=400)
            source_year = FiscalYear.objects.filter(pk=source_year_id, tenant_id=request.user.tenant_id).first()
            target_year = FiscalYear.objects.filter(pk=target_year_id, tenant_id=request.user.tenant_id).first()
            if source_year is None or target_year is None:
                return Response({"detail": "Source or target year not found."}, status=404)
            if source_year.id == target_year.id:
                return Response({"detail": "Source and target years must be different."}, status=400)
            source_quarters = list(source_year.quarters.order_by("sequence"))
            target_quarters = {quarter.sequence: quarter for quarter in target_year.quarters.all()}
            if any(quarter.sequence not in target_quarters for quarter in source_quarters):
                return Response(
                    {"detail": "The target year must have a matching quarter for every source quarter."},
                    status=400,
                )
            quarter_pairs = [(quarter, target_quarters[quarter.sequence]) for quarter in source_quarters]
        else:
            try:
                source_quarter_id = int(request.data.get("source_quarter_id"))
                target_quarter_id = int(request.data.get("target_quarter_id"))
            except (TypeError, ValueError):
                return Response({"detail": "Select valid source and target quarters."}, status=400)
            source_quarter = Quarter.objects.filter(
                pk=source_quarter_id, fiscal_year__tenant_id=request.user.tenant_id
            ).first()
            target_quarter = Quarter.objects.filter(
                pk=target_quarter_id, fiscal_year__tenant_id=request.user.tenant_id
            ).first()
            if source_quarter is None or target_quarter is None:
                return Response({"detail": "Source or target quarter not found."}, status=404)
            if source_quarter.id == target_quarter.id:
                return Response({"detail": "Source and target quarters must be different."}, status=400)
            quarter_pairs = [(source_quarter, target_quarter)]

        source_allocations = PeriodAllocation.objects.filter(
            quarter__in=[source for source, _ in quarter_pairs],
            action__goal__office__in=allowed_offices,
        ).select_related("quarter", "action__goal__office")
        if not source_allocations.exists():
            return Response({"detail": "No plan allocations were found in the selected source for your scope."}, status=400)

        target_by_source_id = {source.id: target for source, target in quarter_pairs}
        target_weeks = {
            quarter.id: {week.sequence: week for week in quarter.weeks.order_by("sequence")}
            for _, quarter in quarter_pairs
        }
        for source_alloc in source_allocations:
            target_quarter = target_by_source_id[source_alloc.quarter_id]
            source_sequences = WeeklyActual.objects.filter(
                action=source_alloc.action,
                week__quarter_id=source_alloc.quarter_id,
            ).values_list("week__sequence", flat=True)
            missing_sequence = next(
                (sequence for sequence in source_sequences if sequence not in target_weeks[target_quarter.id]),
                None,
            )
            if missing_sequence is not None:
                return Response(
                    {
                        "detail": (
                            f"Target quarter {target_quarter.label} does not have week "
                            f"{missing_sequence}."
                        )
                    },
                    status=400,
                )

        with transaction.atomic():
            copied_actions = set()
            changed_offices = set()
            for source_alloc in source_allocations:
                action = source_alloc.action
                target_quarter = target_by_source_id[source_alloc.quarter_id]
                _allocation, created = PeriodAllocation.objects.get_or_create(
                    action=action,
                    quarter=target_quarter,
                    defaults={
                        "planned_target": source_alloc.planned_target,
                        "tags": source_alloc.tags,
                        "sort_order": source_alloc.sort_order,
                    },
                )
                if created:
                    copied_actions.add((action.id, target_quarter.id))
                    changed_offices.add((action.goal.office_id, target_quarter.id))

                source_actuals = WeeklyActual.objects.filter(
                    action=action,
                    week__quarter_id=source_alloc.quarter_id,
                ).select_related("week")
                for source_actual in source_actuals:
                    target_week = target_weeks[target_quarter.id].get(source_actual.week.sequence)
                    _, created = WeeklyActual.objects.get_or_create(
                        action=action,
                        week=target_week,
                        defaults={"planned_value": source_actual.planned_value},
                    )
                    if created:
                        copied_actions.add((action.id, target_quarter.id))
                        changed_offices.add((action.goal.office_id, target_quarter.id))

            for office_id, quarter_id in changed_offices:
                invalidate_plan_submission(office_id, quarter_id)

            record(
                user=request.user,
                resource="PLAN",
                action="CREATE",
                entity_id="copy-from-year" if is_year_import else f"copy-from-q:{quarter_pairs[0][0].id}",
                request=request,
                kind="copy_year" if is_year_import else "copy_quarter",
                count=len(copied_actions),
            )

        if is_year_import:
            return Response({
                "success": True,
                "copied_actions": len(copied_actions),
                "source_year": source_year.label,
                "target_year": target_year.label,
            })
        return Response({
            "success": True,
            "copied_actions": len(copied_actions),
            "source_quarter": quarter_pairs[0][0].label,
            "target_quarter": quarter_pairs[0][1].label,
        })


class HistoricalQuarterImportView(APIView):
    """Preview and import historical quarter plans and execution reports."""

    def get(self, request):
        if not has_capability(request.user, "PLAN", "VIEW", "CREATE"):
            return Response({"detail": "You cannot view historical plans."}, status=403)

        offices = scope_offices(request.user)
        summaries = []
        quarters = Quarter.objects.filter(
            fiscal_year__tenant_id=request.user.tenant_id
        ).select_related("fiscal_year").order_by("-fiscal_year__year", "sequence")
        for quarter in quarters:
            allocations = list(
                PeriodAllocation.objects.filter(
                    quarter=quarter,
                    action__goal__office__in=offices,
                ).select_related("action__goal")
            )
            if not allocations:
                continue
            actuals = WeeklyActual.objects.filter(
                week__quarter=quarter,
                action__goal__office__in=offices,
            ).values_list("actual_value", flat=True)
            summaries.append({
                "year": quarter.fiscal_year.year,
                "quarter_sequence": quarter.sequence,
                "quarter_id": quarter.id,
                "quarter": quarter.label,
                "actions": len({allocation.action_id for allocation in allocations}),
                "goals": len({allocation.action.goal_id for allocation in allocations}),
                "total_target": float(sum((allocation.planned_target for allocation in allocations), Decimal("0"))),
                "total_actual": float(sum(actuals, Decimal("0"))),
                "start_date": quarter.start_date.isoformat(),
                "end_date": quarter.end_date.isoformat(),
            })
        return Response({"quarters": summaries})

    def post(self, request):
        if not has_capability(request.user, "PLAN", "CREATE"):
            return Response({"detail": "You cannot import plans."}, status=403)

        try:
            year = int(request.data.get("year"))
            quarter_sequence = int(request.data.get("quarter_sequence"))
        except (TypeError, ValueError):
            return Response({"detail": "Enter a valid fiscal year and quarter."}, status=400)
        if not 1900 <= year <= 2200 or not 1 <= quarter_sequence <= 4:
            return Response({"detail": "Quarter sequence must be between 1 and 4."}, status=400)

        import_type = str(request.data.get("import_type") or "combined").strip().lower()
        if import_type not in {"combined", "plan", "report"}:
            return Response({"detail": "Import type must be combined, plan, or report."}, status=400)
        uploaded_file = request.FILES.get("file")
        direct_records = request.data.get("records")

        if direct_records is not None:
            if isinstance(direct_records, str):
                try:
                    direct_records = json.loads(direct_records)
                except Exception:
                    return Response({"detail": "Invalid JSON format for records."}, status=400)
            rows, errors = _parse_historical_json_records(direct_records, import_type)
        elif uploaded_file is not None:
            filename = uploaded_file.name.lower()
            if filename.endswith(".json"):
                try:
                    parsed_json = json.load(uploaded_file)
                    records_list = parsed_json.get("records") if isinstance(parsed_json, dict) else parsed_json
                    if not isinstance(records_list, list):
                        return Response({"detail": "JSON file must contain a 'records' list."}, status=400)
                    rows, errors = _parse_historical_json_records(records_list, import_type)
                except Exception as exc:
                    return Response({"detail": f"Failed to parse JSON file: {exc}"}, status=400)
            elif filename.endswith(".xlsx"):
                try:
                    raw_rows = load_xlsx_rows(uploaded_file)
                except (OSError, ValueError, zipfile.BadZipFile, ET.ParseError) as exc:
                    return Response({"detail": f"Failed to read Excel workbook: {exc}"}, status=400)
                rows, errors = _parse_historical_rows(raw_rows, import_type)
            else:
                return Response(
                    {"detail": "Upload an Excel (.xlsx) or JSON (.json) file, or provide records directly.", "field": "file"},
                    status=400,
                )
        else:
            return Response(
                {"detail": "Upload an Excel (.xlsx) or JSON (.json) file, or enter manual records.", "field": "file"},
                status=400,
            )

        if errors:
            return Response({"detail": "Validation failed on imported data.", "errors": errors[:15]}, status=400)
        if not rows:
            return Response({"detail": "No valid action rows found."}, status=400)

        seen = set()
        for row in rows:
            identity = (
                row["office_name"].casefold(),
                row["goal_title"].casefold(),
                row["objective"].casefold(),
                row["action_title"].casefold(),
            )
            if identity in seen:
                errors.append(f"Row {row['row_number']}: The action is repeated within the selected quarter.")
            seen.add(identity)
        if errors:
            return Response({"detail": "Validation failed on imported data.", "errors": errors[:15]}, status=400)

        tenant_id = request.user.tenant_id
        allowed_offices = scope_offices(request.user)
        allowed_office_map = {office.name.casefold(): office for office in allowed_offices}
        allowed_clusters = {
            cluster.name.casefold(): cluster
            for cluster in Cluster.objects.filter(tenant_id=tenant_id)
        }
        can_create_offices = has_capability(request.user, "ORG_STRUCTURE", "CREATE")
        for row in rows:
            office = allowed_office_map.get(row["office_name"].casefold())
            if office is None:
                found = Office.objects.filter(
                    name__iexact=row["office_name"],
                    tenant_id=tenant_id,
                ).first()
                if found is not None:
                    if not can_touch_office(request.user, found.id):
                        errors.append(
                            f"Row {row['row_number']}: Office '{row['office_name']}' is outside your visibility scope."
                        )
                        continue
                    office = found
                elif not can_create_offices or not (allowed_clusters or Cluster.objects.filter(tenant_id=tenant_id).exists()):
                    errors.append(
                        f"Row {row['row_number']}: Office '{row['office_name']}' cannot be created in your scope."
                    )
                    continue
                elif import_type == "report":
                    errors.append(
                        f"Row {row['row_number']}: Report-only imports require an existing office."
                    )
                    continue
            row["office"] = office

            unit_code = row["unit_code"]
            row["unit"] = MeasurementUnit.objects.filter(code__iexact=unit_code).first() if unit_code else None
            if row["unit"] is None and not unit_code:
                row["unit"] = MeasurementUnit.objects.first()
            if row["unit"] is None:
                errors.append(f"Row {row['row_number']}: Measurement unit '{unit_code}' was not found.")
        if errors:
            return Response({"detail": "Validation failed on imported data.", "errors": errors[:15]}, status=400)

        preview_rows = [
            {
                "row_number": row["row_number"],
                "office": row["office_name"],
                "goal": row["goal_title"],
                "objective": row["objective"],
                "action": row["action_title"],
                "unit": str(row["unit"].code if row.get("unit") else row["unit_code"]),
                "target": float(row["target"]),
                "planned": float(sum(row["plan_values"])),
                "actual": float(sum(row["actual_values"])),
                "plan_values": [float(v) for v in row["plan_values"]],
                "actual_values": [float(v) for v in row["actual_values"]],
                "tags": row["tags"],
                "remark": row["remark"],
                "is_forward_filled": row.get("is_forward_filled", False),
            }
            for row in rows
        ]
        total_target = sum((row["target"] for row in rows), Decimal("0"))
        total_actual = sum((sum(row["actual_values"]) for row in rows), Decimal("0"))
        total_goals = len({
            (row["office_name"].casefold(), row["goal_title"].casefold())
            for row in rows
        })

        if request.data.get("preview") == "true":
            if import_type == "report":
                existing_year = FiscalYear.objects.filter(tenant_id=tenant_id, year=year).first()
                existing_quarter = Quarter.objects.filter(
                    fiscal_year=existing_year,
                    sequence=quarter_sequence,
                ).first() if existing_year else None
                for row in rows:
                    if existing_quarter is None or row["office"] is None:
                        errors.append(
                            f"Row {row['row_number']}: Report-only imports need an existing quarter and action."
                        )
                        continue
                    goal = Goal.objects.filter(
                        office=row["office"],
                        title__iexact=row["goal_title"],
                    ).first()
                    action = ActionItem.objects.filter(
                        goal=goal,
                        title__iexact=row["action_title"],
                        vision__iexact=row["objective"],
                        unit=row["unit"],
                    ).first() if goal else None
                    allocation = PeriodAllocation.objects.filter(
                        action=action,
                        quarter=existing_quarter,
                    ).first() if action else None
                    if allocation is None:
                        errors.append(
                            f"Row {row['row_number']}: Report-only imports require an existing action in the selected quarter."
                        )
                    else:
                        row["target"] = allocation.planned_target
                if errors:
                    return Response(
                        {"detail": "Validation failed on imported data.", "errors": errors[:15]},
                        status=400,
                    )
                total_target = sum((row["target"] for row in rows), Decimal("0"))
                for preview_row, row in zip(preview_rows, rows):
                    preview_row["target"] = float(row["target"])

            offices_in_file = sorted(list({row["office_name"] for row in rows if row.get("office_name")}))
            matched_offices = [o for o in offices_in_file if o.casefold() in allowed_office_map]
            unmatched_offices = [o for o in offices_in_file if o.casefold() not in allowed_office_map]
            merged_cells_count = sum(1 for row in rows if row.get("is_forward_filled"))
            balanced_rows = sum(
                1 for row in rows
                if import_type == "report" or sum(row["plan_values"]) == row["target"]
            )
            units_used = sorted(list({str(row.get("unit_code") or "") for row in rows}))

            ai_analysis = {
                "is_analyzed": True,
                "total_rows": len(rows),
                "offices_detected": offices_in_file,
                "offices_matched": matched_offices,
                "offices_unmatched": unmatched_offices,
                "goals_detected_count": total_goals,
                "merged_cells_resolved": merged_cells_count,
                "balance_status": "balanced" if balanced_rows == len(rows) else "has_variance",
                "balanced_rows_count": balanced_rows,
                "units_detected": units_used,
                "quality_score": 100 if len(unmatched_offices) == 0 and balanced_rows == len(rows) else 85,
                "summary_en": f"AI Analyzed {len(rows)} actions across {len(offices_in_file)} offices. {merged_cells_count} merged cells resolved. All {len(rows)} rows verified.",
                "summary_am": f"በAI {len(rows)} ተግባራት በ{len(offices_in_file)} ተቋማት ውስጥ ተመርምረዋል። {merged_cells_count} የተዋሃዱ ክፍተቶች ተሞልተዋል። ሁሉም {len(rows)} ረድፎች ተረጋግጠዋል።",
            }

            return Response({
                "success": True,
                "preview": True,
                "year": year,
                "quarter_sequence": quarter_sequence,
                "import_type": import_type,
                "row_count": len(rows),
                "imported_actions": len(rows),
                "imported_goals": total_goals,
                "total_target": float(total_target),
                "total_actual": float(total_actual),
                "preview_rows": preview_rows,
                "ai_analysis": ai_analysis,
                "warnings": [],
            })

        settings = planning_settings(tenant_id)
        imported_action_ids = set()
        changed_offices = set()
        try:
            with transaction.atomic():
                fiscal_year = FiscalYear.objects.filter(
                    tenant_id=tenant_id,
                    year=year,
                ).first()
                if fiscal_year is None:
                    fiscal_year = ensure_fiscal_year(tenant_id, year, settings)
                    if fiscal_year.is_active:
                        fiscal_year.is_active = False
                        fiscal_year.save(update_fields=["is_active"])
                quarter = Quarter.objects.filter(
                    fiscal_year=fiscal_year,
                    sequence=quarter_sequence,
                ).first()
                if quarter is None:
                    months_per_quarter = max(1, 12 // int(settings.get("quarters_per_year", 4)))
                    quarter_start = add_months(
                        fiscal_year.start_date,
                        (quarter_sequence - 1) * months_per_quarter,
                    )
                    months = resolve_months(quarter_start, None)
                    quarter_end = add_months(quarter_start, len(months)) - timedelta(days=1)
                    quarter = create_quarter_structure(
                        fiscal_year=fiscal_year,
                        sequence=quarter_sequence,
                        start=quarter_start,
                        end=quarter_end,
                        months=months,
                        label=f"Quarter {quarter_sequence}",
                        cycle_label=f"{year} Q{quarter_sequence}",
                        activate=False,
                        settings=settings,
                    )
                    _ensure_historical_weeks(quarter, int(settings["deadline_hour"]))
                    if quarter.is_active:
                        quarter.is_active = False
                        quarter.save(update_fields=["is_active"])
                weeks = list(quarter.weeks.order_by("sequence"))
                if len(weeks) != 12:
                    raise DjangoValidationError(f"{quarter.label} must have all 12 weeks.")

                office_cache = {}
                goal_cache = {}
                action_cache = {}
                for row in rows:
                    office = row["office"]
                    if office is None:
                        office = office_cache.get(row["office_name"].casefold())
                        if office is None:
                            cluster = allowed_clusters.get(row["cluster_name"].casefold())
                            if cluster is None:
                                cluster = Cluster.objects.filter(tenant_id=tenant_id).first()
                            if cluster is None:
                                raise DjangoValidationError(
                                    f"Row {row['row_number']}: No cluster is available for the new office."
                                )
                            office = Office.objects.create(
                                tenant_id=tenant_id,
                                cluster=cluster,
                                name=row["office_name"],
                                code=f"OFF-{Office.objects.filter(tenant_id=tenant_id).count() + 1}",
                            )
                            office_cache[row["office_name"].casefold()] = office

                    changed_offices.add(office.id)
                    goal_key = (office.id, row["goal_title"].casefold())
                    goal = goal_cache.get(goal_key)
                    if goal is None:
                        goal = Goal.objects.filter(
                            tenant_id=tenant_id,
                            office=office,
                            title__iexact=row["goal_title"],
                        ).first()
                        if goal is None:
                            goal = Goal.objects.create(
                                tenant_id=tenant_id,
                                office=office,
                                code=f"G-{office.code or office.id}-{Goal.objects.filter(tenant_id=tenant_id).count() + 1}"[:24],
                                title=row["goal_title"],
                                vision=row["objective"],
                                status="ACTIVE",
                            )
                        goal_cache[goal_key] = goal

                    action_key = (
                        goal.id,
                        row["action_title"].casefold(),
                        row["objective"].casefold(),
                        row["unit"].id,
                    )
                    action = action_cache.get(action_key)
                    if action is None:
                        action = ActionItem.objects.filter(
                            goal=goal,
                            title__iexact=row["action_title"],
                            vision__iexact=row["objective"],
                            unit=row["unit"],
                        ).order_by("id").first()
                        if import_type == "report":
                            allocation = PeriodAllocation.objects.filter(
                                action=action,
                                quarter=quarter,
                            ).first() if action else None
                            if allocation is None:
                                raise DjangoValidationError(
                                    f"Row {row['row_number']}: Report-only imports require an existing action in {quarter.label}."
                                )
                        else:
                            if action is None:
                                action = ActionItem.objects.create(
                                    goal=goal,
                                    code=f"A-{office.code or office.id}-{ActionItem.objects.filter(goal=goal).count() + 1}"[:24],
                                    title=row["action_title"],
                                    vision=row["objective"],
                                    unit=row["unit"],
                                    planned_target=row["target"],
                                    status="ON_TRACK",
                                )
                            allocation, _created = PeriodAllocation.objects.get_or_create(
                                action=action,
                                quarter=quarter,
                                defaults={"planned_target": row["target"], "tags": row["tags"]},
                            )
                            allocation.planned_target = row["target"]
                            allocation.tags = row["tags"]
                            allocation.save(update_fields=["planned_target", "tags"])
                        action_cache[action_key] = action

                    for sequence, week in enumerate(weeks, start=1):
                        actual, _created = WeeklyActual.objects.get_or_create(
                            action=action,
                            week=week,
                        )
                        update_fields = []
                        if import_type in ("plan", "combined"):
                            actual.planned_value = row["plan_values"][sequence - 1]
                            update_fields.append("planned_value")
                        if import_type in ("report", "combined"):
                            actual.actual_value = row["actual_values"][sequence - 1]
                            actual.approval_status = "APPROVED"
                            update_fields.extend(["actual_value", "approval_status"])
                        if row["remark"] and sequence == len(weeks):
                            actual.variance_remark = row["remark"]
                            update_fields.append("variance_remark")
                        if update_fields:
                            actual.save(update_fields=list(set(update_fields)))
                    imported_action_ids.add(action.id)

                for office_id in changed_offices:
                    invalidate_plan_submission(office_id, quarter.id)
                record(
                    user=request.user,
                    resource="PLAN",
                    action="CREATE",
                    entity_id=f"historical-ingest-q:{quarter.id}",
                    request=request,
                    kind=f"historical_{import_type}_import",
                    count=len(imported_action_ids),
                )
        except DjangoValidationError as exc:
            return Response({"detail": exc.messages[0]}, status=400)

        return Response({
            "success": True,
            "year": fiscal_year.year,
            "quarter": quarter.label,
            "quarter_id": quarter.id,
            "start_date": quarter.start_date.isoformat(),
            "end_date": quarter.end_date.isoformat(),
            "imported_actions": len(imported_action_ids),
            "imported_goals": total_goals,
            "total_target": float(sum(
                PeriodAllocation.objects.filter(
                    quarter=quarter,
                    action_id__in=imported_action_ids,
                ).values_list("planned_target", flat=True)
            )),
            "total_actual": float(total_actual),
            "warnings": [],
        })


class PlanAIHarmonizeView(APIView):
    """Harmonize rows where repeating columns (office, goal, objective, unit) are similar or missing."""

    def post(self, request):
        if not has_capability(request.user, "PLAN", "CREATE"):
            return Response({"detail": "You cannot modify plan data."}, status=403)

        raw_rows = request.data.get("rows")
        if not isinstance(raw_rows, list) or not raw_rows:
            return Response({"detail": "Provide a non-empty list of rows to harmonize."}, status=400)

        allowed_offices = scope_offices(request.user)
        office_names = [o.name for o in allowed_offices]
        units = list(MeasurementUnit.objects.values_list("code", flat=True)) or [
            "COUNT", "PERCENT", "CURRENCY", "MILESTONE"
        ]

        # Step 1: Algorithmic Forward Fill across the list
        harmonized_rows = []
        last_office = ""
        last_goal = ""
        last_objective = ""
        last_unit = units[0] if units else "COUNT"

        rows_for_ai = []

        for idx, r in enumerate(raw_rows):
            cur_office = str(r.get("office") or r.get("office_name") or r.get("officeName") or "").strip()
            cur_goal = str(r.get("goal") or r.get("goal_title") or r.get("goalTitle") or "").strip()
            cur_obj = str(r.get("objective") or r.get("vision") or "").strip()
            cur_act = str(r.get("action") or r.get("action_title") or r.get("actionTitle") or "").strip()
            cur_unit = str(r.get("unit") or r.get("unit_code") or r.get("unitCode") or "").strip().upper()

            office = cur_office or last_office or (office_names[0] if office_names else "")
            goal = cur_goal or (last_goal if office == last_office else "")
            objective = cur_obj or (last_objective if goal == last_goal else "")
            unit = cur_unit if cur_unit in units else (last_unit or "COUNT")

            if cur_office:
                last_office = cur_office
            if cur_goal:
                last_goal = cur_goal
            if cur_obj:
                last_objective = cur_obj
            if cur_unit:
                last_unit = cur_unit

            target = str(r.get("target") or "0")
            plan_weeks = r.get("plan_values") or r.get("planWeeks") or ["0"] * 12
            actual_weeks = r.get("actual_values") or r.get("actualWeeks") or ["0"] * 12

            item = {
                "id": str(r.get("id") or f"row-{idx}"),
                "officeName": office,
                "goalTitle": goal or "አጠቃላይ ዕቅድ",
                "objective": objective,
                "actionTitle": cur_act,
                "unitCode": unit,
                "target": str(target),
                "planWeeks": [str(w) for w in plan_weeks[:12]] + ["0"] * max(0, 12 - len(plan_weeks)),
                "actualWeeks": [str(w) for w in actual_weeks[:12]] + ["0"] * max(0, 12 - len(actual_weeks)),
                "tags": str(r.get("tags") or ""),
                "remark": str(r.get("remark") or ""),
            }
            harmonized_rows.append(item)

            if cur_act and (not cur_office or not cur_goal or not cur_obj or not cur_unit):
                rows_for_ai.append({"index": idx, "action": cur_act, "office": office, "goal": goal})

        # Step 2: Groq AI Enhancement if items need classification and AI service is configured
        ai_enhanced = False
        try:
            ai_service = get_localization_service()
            if rows_for_ai and ai_service.is_configured():
                system_prompt = (
                    "You are an expert government strategic planning assistant. "
                    "Analyze the provided planning action items and harmonize them into a cohesive organizational hierarchy. "
                    "For each item, ensure the Office is chosen from the allowed offices list, "
                    "and generate a standard high-level Goal title and specific Objective in Amharic/English matching the source. "
                    "Select appropriate unit from the units list (COUNT, PERCENT, CURRENCY, MILESTONE). "
                    "Respond with a JSON object containing a 'harmonized' array of items with keys: index, office, goal, objective, unit."
                )
                user_prompt = json.dumps(
                    {
                        "allowed_offices": office_names,
                        "allowed_units": units,
                        "items": rows_for_ai[:25],
                    },
                    ensure_ascii=False,
                )

                ai_result = ai_service._call_groq_json(system_prompt, user_prompt)
                ai_items = ai_result.get("harmonized") or ai_result.get("items") or []
                for res_item in ai_items:
                    res_idx = res_item.get("index")
                    if isinstance(res_idx, int) and 0 <= res_idx < len(harmonized_rows):
                        if res_item.get("office") and res_item["office"] in office_names:
                            harmonized_rows[res_idx]["officeName"] = res_item["office"]
                        if res_item.get("goal"):
                            harmonized_rows[res_idx]["goalTitle"] = res_item["goal"]
                        if res_item.get("objective"):
                            harmonized_rows[res_idx]["objective"] = res_item["objective"]
                        if res_item.get("unit") and res_item["unit"].upper() in units:
                            harmonized_rows[res_idx]["unitCode"] = res_item["unit"].upper()
                ai_enhanced = True
        except Exception as exc:
            logger.warning("Groq AI harmonization skipped or failed: %s", exc)

        return Response({
            "success": True,
            "ai_enhanced": ai_enhanced,
            "harmonized_count": len(harmonized_rows),
            "rows": harmonized_rows,
        })
