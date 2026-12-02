"""Aggregated reporting, export and the colour cut-offs behind them."""

import csv
import re
from datetime import date

from django.http import HttpResponse
from django.utils import timezone
from django.utils.html import escape
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.audit import record
from accounts.i18n import request_language
from accounts.scoping import has_capability
from planning.services import (
    COLOR_FIELDS,
    action_rows,
    current_quarter,
    overview,
    quarter_weeks,
    status_for,
    status_thresholds,
)
from planning.views import resolve_quarter

from .analytics import build_analytics_payload
from .configurable_reports import (
    REPORT_SECTIONS,
    build_configurable_docx_report,
    build_configurable_html_report,
    build_multi_sheet_xlsx,
    normalize_sections,
)
from .docx import build_docx_report
from .pptx import build_executive_pptx_report
from .xlsx import build_ethiopian_report, build_report, number, percent, status as status_cell

STATUS_LABEL = {"on_track": "On track", "at_risk": "At risk", "lagging": "Lagging"}


def localize_metric_unit(unit_str: str | None, lang: str = "am") -> str:
    """Translate measurement units (e.g. COUNT -> ቁጥር, ETB -> ብር, % -> %) for reports."""
    if not unit_str:
        return ""
    u = str(unit_str).strip()
    lower = u.lower()
    if lang == "am":
        if lower in ("count", "number"):
            return "ቁጥር"
        if lower in ("currency", "etb", "birr"):
            return "ብር"
        if lower in ("percent", "%"):
            return "%"
        if lower in ("status", "milestone"):
            return "ደረጃ / ሁኔታ"
        if lower in ("ratio", "rate"):
            return "ምጥጥን"
        if lower in ("km", "kilometer", "kilometre"):
            return "ኪ.ሜ"
        if lower in ("m", "meter", "metre"):
            return "ሜትር"
        if lower in ("person", "people"):
            return "ሰው"
        if lower in ("household", "households"):
            return "ቤተሰብ"
        if lower in ("school", "schools"):
            return "ት/ቤት"
        if lower in ("hospital", "hospitals"):
            return "ሆስፒታል"
        if lower in ("hectare", "hectares"):
            return "ሄክታር"
        if lower in ("quintal", "quintals"):
            return "ኩንታል"
        if lower in ("liter", "litres", "liters", "litre"):
            return "ሊትር"
        if lower in ("ton", "tons", "tonne"):
            return "ቶን"
        if lower in ("day", "days"):
            return "ቀን"
        if lower in ("hour", "hours"):
            return "ሰዓት"
    elif lang == "om":
        if lower in ("count", "number"):
            return "lakkoofsa"
        if lower in ("currency", "etb", "birr"):
            return "Qarshii"
        if lower in ("status", "milestone"):
            return "sadarkaa"
        if lower in ("percent", "%"):
            return "%"
        if lower in ("ratio", "rate"):
            return "reesshiyoo"
        if lower in ("km",):
            return "km"
    elif lang == "ti":
        if lower in ("count", "number"):
            return "ቁጽሪ"
        if lower in ("currency", "etb", "birr"):
            return "ቅርሺ"
        if lower in ("status", "milestone"):
            return "ደረጃ"
        if lower in ("percent", "%"):
            return "%"
        if lower in ("ratio", "rate"):
            return "ምጥጥን"
        if lower in ("km",):
            return "ኪ.ሜ"
    return u


def parse_date(text):
    """`None` when absent, the date when valid, and a 400 upstream when not."""

    if not text:
        return None
    try:
        return date.fromisoformat(str(text).strip())
    except ValueError:
        raise ValueError(f"“{text}” is not a YYYY-MM-DD date.")


class OverviewView(APIView):
    def get(self, request):
        quarter = resolve_quarter(request)
        if quarter is None:
            return Response({"detail": "No active quarter."}, status=404)
        payload = overview(request.user, quarter)
        # The same cut-offs the reports screen edits, so a cluster's colour here
        # and in the export always come from one rule.
        thresholds = status_thresholds(request.user.tenant_id)
        payload["thresholds"] = thresholds
        payload["cluster_progress"] = [
            {**cluster, "status": status_for(cluster["completion"], thresholds)}
            for cluster in payload["cluster_progress"]
        ]
        payload["filters"] = {
            "office": request.query_params.get("office") or None,
            "cluster": request.query_params.get("cluster") or None,
        }
        return Response(payload)


class ThresholdView(APIView):
    """Read and write the cut-offs and colours that paint every report."""

    def get(self, request):
        return Response(status_thresholds(request.user.tenant_id))

    def put(self, request):
        # Colours are read by everybody but tuned by the roles that own the
        # report: they must be allowed to export it and to change the plan.
        if not (
            has_capability(request.user, "SUMMARY_REPORT", "EXPORT")
            and has_capability(request.user, "PLAN", "UPDATE")
        ):
            return Response({"detail": "You cannot change the report thresholds."}, status=403)
        try:
            green = int(request.data.get("green_min"))
            amber = int(request.data.get("amber_min"))
        except (TypeError, ValueError):
            return Response({"detail": "Both cut-offs must be whole numbers."}, status=400)
        if not 0 <= amber < green <= 100:
            return Response(
                {"detail": "Keep 100 ≥ on-track > at-risk ≥ 0, for example 80 and 50."},
                status=400,
            )

        # Colours are optional: an older client that only sends the numbers keeps
        # whatever palette the workspace already chose.
        colors = {}
        for field in COLOR_FIELDS:
            value = str(request.data.get(field) or "").strip()
            if not value:
                continue
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                return Response(
                    {"detail": "“" + value + "” is not a #RRGGBB colour."},
                    status=400,
                )
            colors[field] = value.lower()

        from planning.models import StatusThreshold

        current = StatusThreshold.objects.filter(tenant_id=request.user.tenant_id).first()
        before = (
            {
                "green_min": current.green_min,
                "amber_min": current.amber_min,
                "on_track_color": current.on_track_color,
                "at_risk_color": current.at_risk_color,
                "lagging_color": current.lagging_color,
            }
            if current
            else {}
        )
        threshold, _created = StatusThreshold.objects.update_or_create(
            tenant_id=request.user.tenant_id,
            defaults={"green_min": green, "amber_min": amber, **colors},
        )
        record(
            user=request.user,
            resource="SUMMARY_REPORT",
            action="UPDATE",
            entity_id=threshold.id,
            request=request,
            kind="thresholds",
            before=before,
            after={
                "green_min": threshold.green_min,
                "amber_min": threshold.amber_min,
                "on_track_color": threshold.on_track_color,
                "at_risk_color": threshold.at_risk_color,
                "lagging_color": threshold.lagging_color,
            },
        )
        return Response(status_thresholds(request.user.tenant_id))


class ReportAnalyticsView(APIView):
    """Multi-level analytics (Overall, Cluster, Office, Woreda), trends & pace forecasts."""

    def get(self, request):
        if not has_capability(request.user, "SUMMARY_REPORT", "VIEW"):
            return Response({"detail": "You cannot view analytics reports."}, status=403)
        quarter = resolve_quarter(request) or current_quarter(request.user.tenant_id)
        if quarter is None:
            return Response({"detail": "No active quarter."}, status=404)
        try:
            start = parse_date(request.query_params.get("start"))
            end = parse_date(request.query_params.get("end"))
        except ValueError as error:
            return Response({"detail": str(error)}, status=400)
        level = (request.query_params.get("level") or "overall").strip().lower()
        if level not in {"overall", "cluster", "office"}:
            level = "overall"
        cid = request.query_params.get("cluster")
        oid = request.query_params.get("office")
        wid = request.query_params.get("woreda")
        include_ai = str(request.query_params.get("include_ai") or "").lower() in {"1", "true", "yes"}
        payload = build_analytics_payload(
            request.user,
            quarter,
            level=level,
            cluster_id=int(cid) if cid and str(cid).isdigit() else None,
            office_id=int(oid) if oid and str(oid).isdigit() else None,
            woreda_id=int(wid) if wid and str(wid).isdigit() else None,
            start=start,
            end=end,
            lang=request_language(request),
            include_ai=include_ai,
        )
        payload["available_sections"] = [
            {"id": sid, "label": en, "label_am": am} for sid, en, am in REPORT_SECTIONS
        ]
        return Response(payload)


class ReportAiInsightsView(APIView):
    """On-demand AI-generated insights and recommendations (read-only)."""

    def post(self, request):
        if not has_capability(request.user, "SUMMARY_REPORT", "VIEW"):
            return Response({"detail": "You cannot generate AI insights."}, status=403)
        quarter = resolve_quarter(request) or current_quarter(request.user.tenant_id)
        if quarter is None:
            return Response({"detail": "No active quarter."}, status=404)
        level = (request.data.get("level") or "overall").strip().lower()
        cid = request.data.get("cluster")
        oid = request.data.get("office")
        wid = request.data.get("woreda")
        payload = build_analytics_payload(
            request.user,
            quarter,
            level=level if level in {"overall", "cluster", "office"} else "overall",
            cluster_id=int(cid) if cid and str(cid).isdigit() else None,
            office_id=int(oid) if oid and str(oid).isdigit() else None,
            woreda_id=int(wid) if wid and str(wid).isdigit() else None,
            lang=request_language(request),
            include_ai=True,
        )
        return Response(
            {
                "ai_insights": payload["ai_insights"],
                "forecast": payload["forecast"],
                "underperforming": payload["underperforming"],
            }
        )


class ExportView(APIView):
    """Quarter report as Excel or CSV, matching the filters and language.

    Weeks outside the requested date range are dropped from the sheet, so a
    report for two weeks of the quarter reads like a two-week report instead of
    a twelve-column grid full of zeros.
    """

    def get(self, request):
        quarter = resolve_quarter(request) or current_quarter(request.user.tenant_id)
        if quarter is None:
            return Response({"detail": "No active quarter."}, status=404)

        try:
            start = parse_date(request.query_params.get("start"))
            end = parse_date(request.query_params.get("end"))
        except ValueError as error:
            return Response({"detail": str(error)}, status=400)
        if start and end and end < start:
            return Response({"detail": "“end” cannot precede “start”."}, status=400)

        lang = request_language(request)
        thresholds = status_thresholds(request.user.tenant_id)
        wanted_status = (request.query_params.get("status") or "").strip().lower()
        # Not `format`: DRF reads that parameter for content negotiation.
        wanted_type = (request.query_params.get("type") or "csv").strip().lower()

        rows = action_rows(
            request.user,
            quarter,
            office_id=request.query_params.get("office") or None,
            cluster_id=request.query_params.get("cluster") or None,
            subcity_id=request.query_params.get("subcity") or None,
            search=request.query_params.get("search") or None,
        )

        visible_weeks = [
            week
            for week in quarter_weeks(quarter)
            if (not start or week.ends_on >= start) and (not end or week.starts_on <= end)
        ]
        visible_sequences = {week.sequence for week in visible_weeks}

        def pick(row: dict, group: str, field: str, fallback: str) -> str:
            """Stored translation for this language, else the localized/fallback string."""
            trans = row.get("translations", {}).get(group, {}).get(lang, {}).get(field)
            if trans and trans.strip():
                return trans
            if lang == "am":
                am_val = row.get(f"{group}_am") if group != "action" else row.get("action_am")
                if am_val and am_val.strip():
                    return am_val
            return fallback

        # Resolve Quarter months for Ethiopian 3-month cycle
        months_list = list(quarter.months.order_by("sequence"))
        m1 = months_list[0] if len(months_list) > 0 else None
        m2 = months_list[1] if len(months_list) > 1 else None
        m3 = months_list[2] if len(months_list) > 2 else None

        if lang == "am":
            m1_name = m1.name_am if m1 and m1.name_am else (m1.name if m1 else "ጥቅምት")
            m2_name = m2.name_am if m2 and m2.name_am else (m2.name if m2 else "ህዳር")
            m3_name = m3.name_am if m3 and m3.name_am else (m3.name if m3 else "ታህሳስ")
            month_headers = [f"ኢላማ {m1_name} (ወር)", f"ኢላማ  {m2_name}", f"ኢላማ {m3_name} "]
            eth_headers = ["ተ.ቁ", "ክላስተር", "ተቋም", "ግብ", "ዝርዝር ተግባር", "መለኪያ", "እቅድ (90 ቀን)", "ምርመራ"]
            week_label = "ሳምንት"
            sheet_name = f"ክላስተር {quarter.sequence}"
        elif lang == "om":
            m1_name = m1.name if m1 else "Ji'a 1"
            m2_name = m2.name if m2 else "Ji'a 2"
            m3_name = m3.name if m3 else "Ji'a 3"
            month_headers = [f"Galma {m1_name} (Ji'a)", f"Galma {m2_name}", f"Galma {m3_name}"]
            eth_headers = ["Lak.", "Kilastara", "Waajjira", "Kaayyoo", "Gocha", "Safartuu", "Karoora (Guyyaa 90)", "Yaada"]
            week_label = "Torban"
            sheet_name = f"Kilastara {quarter.sequence}"
        else:
            m1_name = m1.name if m1 else "Month 1"
            m2_name = m2.name if m2 else "Month 2"
            m3_name = m3.name if m3 else "Month 3"
            month_headers = [f"Target {m1_name} (Month)", f"Target {m2_name}", f"Target {m3_name}"]
            eth_headers = ["No", "Cluster", "Office", "Goal", "Detailed Action", "Unit", "Plan (90 Days)", "Remarks"]
            week_label = "Week"
            sheet_name = f"Cluster {quarter.sequence}"

        sorted_rows = sorted(
            rows,
            key=lambda r: (
                r.get("cluster_id") or 0,
                r.get("office_id") or 0,
                r.get("goal_id") or 0,
                r.get("id") or 0,
            ),
        )

        cluster_no_map = {}
        eth_rows = []
        for r in sorted_rows:
            weeks = [week for week in r["weeks"] if week["sequence"] in visible_sequences]
            total = sum(week["actual"] for week in weeks)
            completion = round((total / r["target"]) * 100, 1) if r["target"] else 0.0
            state = status_for(completion, thresholds)
            if wanted_status not in ("", "all") and wanted_status != state:
                continue

            c_id = r.get("cluster_id")
            if c_id not in cluster_no_map:
                cluster_no_map[c_id] = len(cluster_no_map) + 1

            week_dict = {w["sequence"]: w["actual"] for w in r["weeks"]}
            week_vals = [week_dict.get(seq, 0.0) for seq in range(1, 13)]
            latest_remark = next((w["remark"] for w in reversed(r["weeks"]) if w.get("remark")), "")

            c_name = pick(r, "cluster", "name", r.get("cluster_am") if lang == "am" else r["cluster"])
            o_name = pick(r, "office", "name", r.get("office_am") if lang == "am" else r["office"])
            g_name = pick(r, "goal", "title", r.get("goal_am") if lang == "am" else r["goal"])
            a_name = pick(r, "action", "title", r.get("action_am") if lang == "am" else r["action"])

            eth_rows.append(
                {
                    "cluster_id": c_id,
                    "cluster_no": cluster_no_map[c_id],
                    "cluster": c_name,
                    "office_id": r.get("office_id"),
                    "office": o_name,
                    "goal_id": r.get("goal_id"),
                    "goal": g_name,
                    "action": a_name,
                    "target": r["target"],
                    "unit": localize_metric_unit(r.get("unit_code") or r.get("unit"), lang),
                    "weeks": week_vals,
                    "visible_weeks": weeks,
                    "total": total,
                    "completion": completion,
                    "status": state,
                    "remark": latest_remark,
                }
            )

        filename = f"hadaf-{quarter.fiscal_year.year}-q{quarter.sequence}-report"

        if lang == "am":
            doc_title = "የሩብ ዓመት ዕቅድ አፈፃፀም ሪፖርት"
            doc_subtitle = f"የ{quarter.fiscal_year.year} ሩብ ዓመት {quarter.sequence} የ90 ቀናት ትግበራ ሪፖርት"
            period_str = f"የሪፖርት ጊዜ፡ {start or quarter.start_date} እስከ {end or quarter.end_date}"
            gen_str = f"የተዘጋጀበት ቀን፡ {timezone.now():%Y-%m-%d %H:%M}"
        elif lang == "om":
            doc_title = "Gabaasa Raawwii Karoora Kurmaanaa"
            doc_subtitle = f"Bara Baajataa {quarter.fiscal_year.year} Kurmaana {quarter.sequence} Guyyoota 90"
            period_str = f"Yeroo Gabaasaa: {start or quarter.start_date} hanga {end or quarter.end_date}"
            gen_str = f"Guyyaa: {timezone.now():%Y-%m-%d %H:%M}"
        else:
            doc_title = "Quarterly Performance & Execution Report"
            doc_subtitle = f"Fiscal Year {quarter.fiscal_year.year} Quarter {quarter.sequence} (90-Day Cycle)"
            period_str = f"Period: {start or quarter.start_date} to {end or quarter.end_date}"
            gen_str = f"Generated: {timezone.now():%Y-%m-%d %H:%M}"

        wanted_sections = request.query_params.get("sections")
        wanted_level = (request.query_params.get("level") or "overall").strip().lower()
        if wanted_level not in {"overall", "cluster", "office"}:
            wanted_level = "overall"
        raw_ai = request.query_params.get("include_ai")
        include_ai_flag = (
            str(raw_ai).lower() not in {"0", "false", "no"}
            if raw_ai is not None
            else wanted_type in ("docx", "word")
        )
        cid_param = request.query_params.get("cluster")
        oid_param = request.query_params.get("office")
        wid_param = request.query_params.get("woreda")

        if wanted_sections or wanted_type in ("docx", "word", "pdf", "html", "xlsx", "pptx", "ppt"):
            analytics_data = build_analytics_payload(
                request.user,
                quarter,
                level=wanted_level,
                cluster_id=int(cid_param) if cid_param and str(cid_param).isdigit() else None,
                office_id=int(oid_param) if oid_param and str(oid_param).isdigit() else None,
                woreda_id=int(wid_param) if wid_param and str(wid_param).isdigit() else None,
                start=start,
                end=end,
                lang=lang,
                include_ai=include_ai_flag,
            )
        else:
            analytics_data = None

        if wanted_type in ("pptx", "ppt"):
            status_colors = {
                "on_track": thresholds["on_track_color"],
                "at_risk": thresholds["at_risk_color"],
                "lagging": thresholds["lagging_color"],
            }
            subcity_obj = getattr(getattr(request.user, "tenant", None), "name", "") or ""
            body = build_executive_pptx_report(
                analytics=analytics_data or {},
                doc_title=doc_title,
                doc_subtitle=doc_subtitle,
                period_str=period_str,
                gen_str=gen_str,
                status_colors=status_colors,
                lang=lang,
                subcity_name=subcity_obj,
            )
            response = HttpResponse(
                body,
                content_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            )
            response["Content-Disposition"] = f'attachment; filename="{filename}.pptx"'
            return response

        if wanted_type in ("docx", "word"):
            status_colors = {
                "on_track": thresholds["on_track_color"],
                "at_risk": thresholds["at_risk_color"],
                "lagging": thresholds["lagging_color"],
            }
            docx_sections = (
                normalize_sections(wanted_sections)
                if wanted_sections
                else [sid for sid, _en, _am in REPORT_SECTIONS if sid != "detailed_tables"]
            )
            body = build_configurable_docx_report(
                analytics=analytics_data,
                eth_rows=eth_rows,
                eth_headers=eth_headers,
                months=month_headers,
                week_label=week_label,
                status_colors=status_colors,
                sections=docx_sections,
                doc_title=doc_title,
                doc_subtitle=doc_subtitle,
                period_str=period_str,
                gen_str=gen_str,
                lang=lang,
            )
            response = HttpResponse(
                body,
                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
            response["Content-Disposition"] = f'attachment; filename="{filename}.docx"'
            return response

        if wanted_type in ("pdf", "html"):
            status_colors = {
                "on_track": thresholds["on_track_color"],
                "at_risk": thresholds["at_risk_color"],
                "lagging": thresholds["lagging_color"],
            }
            sample_row = eth_rows[0] if eth_rows else {}
            has_custom_visible_weeks = "visible_weeks" in sample_row and sample_row["visible_weeks"] and len(sample_row["visible_weeks"]) != 12
            if has_custom_visible_weeks:
                week_headers = [f"W{w['sequence']}" for w in sample_row["visible_weeks"]]
            else:
                week_headers = [f"W{i}" for i in range(1, 13)]

            if wanted_sections:
                html_out = build_configurable_html_report(
                    analytics=analytics_data,
                    eth_rows=eth_rows,
                    eth_headers=eth_headers,
                    week_headers=week_headers,
                    status_colors=status_colors,
                    sections=normalize_sections(wanted_sections),
                    doc_title=doc_title,
                    doc_subtitle=doc_subtitle,
                    period_str=period_str,
                    gen_str=gen_str,
                    lang=lang,
                )
                response = HttpResponse(html_out, content_type="text/html; charset=utf-8")
                if wanted_type == "pdf":
                    response["Content-Disposition"] = f'inline; filename="{filename}.html"'
                return response

            total_target = sum(r.get("target") or 0.0 for r in eth_rows)
            total_actual = sum(r.get("total") or 0.0 for r in eth_rows)
            overall_pct = round((total_actual / total_target) * 100, 1) if total_target > 0 else 0.0

            # Generate print-ready HTML
            html_parts = [
                '<!DOCTYPE html>',
                f'<html lang="{lang}"><head><meta charset="utf-8"/>',
                f'<title>{doc_title}</title>',
                '<style>',
                '@page { size: A4 landscape; margin: 10mm; }',
                'body { font-family: "Ebrima", "Nyala", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; color: #1f2a26; margin: 0; padding: 15px; font-size: 11px; }',
                '.doc-header { text-align: center; margin-bottom: 16px; border-bottom: 2px solid #24462F; padding-bottom: 10px; }',
                '.doc-header h1 { margin: 0 0 4px; font-size: 20px; color: #14493F; }',
                '.doc-header h2 { margin: 0 0 6px; font-size: 13px; font-weight: normal; color: #4a635d; }',
                '.doc-meta { font-size: 10px; color: #6b7d77; }',
                '.kpis { display: flex; gap: 12px; margin-bottom: 14px; }',
                '.kpi-card { flex: 1; background: #f5f8f7; border: 1px solid #d9e2de; border-radius: 6px; padding: 8px 10px; text-align: center; }',
                '.kpi-card span { display: block; font-size: 10px; color: #6b7d77; margin-bottom: 2px; }',
                '.kpi-card strong { font-size: 16px; color: #14493F; }',
                '.report-table { width: 100%; border-collapse: collapse; font-size: 9.5px; page-break-inside: auto; }',
                '.report-table thead { display: table-header-group; background: #24462F; color: #fff; }',
                '.report-table th, .report-table td { border: 1px solid #c9d6d0; padding: 4px 6px; }',
                '.report-table th { text-align: center; font-weight: 600; font-size: 9.5px; }',
                '.report-table tr { page-break-inside: avoid; page-break-after: auto; }',
                '.report-table tbody tr:nth-child(even) { background: #f7faf8; }',
                '.num { text-align: right; }',
                '.center { text-align: center; }',
                '.badge { display: inline-block; padding: 2px 6px; border-radius: 4px; font-weight: 600; font-size: 9px; color: #fff; }',
                '@media print { .no-print { display: none !important; } }',
                '</style>',
                '</head><body>',
                '<div class="no-print" style="margin-bottom:12px;display:flex;justify-content:flex-end;gap:8px;">',
                '<button onclick="window.print()" style="background:#24462F;color:#fff;border:0;padding:8px 16px;border-radius:6px;cursor:pointer;font-weight:600;">Print / Save as PDF</button>',
                '</div>',
                '<div class="doc-header">',
                f'<h1>{doc_title}</h1>',
                f'<h2>{doc_subtitle}</h2>',
                f'<div class="doc-meta">{period_str} &nbsp;|&nbsp; {gen_str}</div>',
                '</div>',
                '<div class="kpis">',
                f'<div class="kpi-card"><span>{"አጠቃላይ ዕቅድ" if lang=="am" else "Total Target"}</span><strong>{total_target:,.1f}</strong></div>',
                f'<div class="kpi-card"><span>{"የተመዘገበ ክንውን" if lang=="am" else "Recorded Actual"}</span><strong>{total_actual:,.1f}</strong></div>',
                f'<div class="kpi-card"><span>{"አጠቃላይ አፈፃፀም" if lang=="am" else "Completion"}</span><strong>{overall_pct}%</strong></div>',
                f'<div class="kpi-card"><span>{"ተግባራት" if lang=="am" else "Actions"}</span><strong>{len(eth_rows)}</strong></div>',
                '</div>',
                '<table class="report-table">',
                '<thead><tr>',
            ]
            for h in eth_headers[:7]:
                html_parts.append(f'<th>{escape(h)}</th>')
            for wh in week_headers:
                html_parts.append(f'<th>{wh}</th>')
            for h in (eth_headers[7:] if len(eth_headers) >= 11 else ["ድምር", "%", "ሁኔታ", "ምርመራ"]):
                html_parts.append(f'<th>{escape(h)}</th>')
            html_parts.append('</tr></thead><tbody>')

            # Compute cluster rowspan for consecutive rows in the same cluster
            cluster_spans = []
            i = 0
            while i < len(eth_rows):
                key = (str(eth_rows[i].get("cluster_no", "")), str(eth_rows[i].get("cluster", "")))
                j = i + 1
                while j < len(eth_rows) and (str(eth_rows[j].get("cluster_no", "")), str(eth_rows[j].get("cluster", ""))) == key:
                    j += 1
                span = j - i
                cluster_spans.append(span)
                for _ in range(i + 1, j):
                    cluster_spans.append(0)
                i = j

            for row_idx, r in enumerate(eth_rows):
                st = r.get("status") or "lagging"
                st_color = status_colors.get(st, "#c9453a")
                st_lbl = "On track" if st == "on_track" else ("At risk" if st == "at_risk" else "Lagging")
                if lang == "am":
                    st_lbl = "በትርፍ ጊዜ" if st == "on_track" else ("አደጋ ላይ" if st == "at_risk" else "ወደኋላ")

                html_parts.append('<tr>')
                c_span = cluster_spans[row_idx]
                if c_span > 0:
                    span_attr = f' rowspan="{c_span}"' if c_span > 1 else ''
                    html_parts.append(f'<td class="center"{span_attr}>{r.get("cluster_no", "")}</td>')
                    html_parts.append(f'<td{span_attr}>{escape(str(r.get("cluster", "")))}</td>')
                html_parts.append(f'<td>{escape(str(r.get("office", "")))}</td>')
                html_parts.append(f'<td>{escape(str(r.get("goal", "")))}</td>')
                html_parts.append(f'<td>{escape(str(r.get("action", "")))}</td>')
                html_parts.append(f'<td class="center">{escape(str(r.get("unit", "")))}</td>')
                html_parts.append(f'<td class="num">{r.get("target", 0):,.1f}</td>')

                if has_custom_visible_weeks:
                    week_vals = [w.get("actual", 0.0) for w in r.get("visible_weeks", [])]
                else:
                    week_vals = r.get("weeks", [0.0] * 12)

                for wv in week_vals:
                    html_parts.append(f'<td class="center">{f"{wv:,.1f}" if wv else "-"}</td>')

                html_parts.append(f'<td class="num"><strong>{r.get("total", 0):,.1f}</strong></td>')
                html_parts.append(f'<td class="center">{r.get("completion", 0)}%</td>')
                html_parts.append(f'<td class="center"><span class="badge" style="background:{st_color}">{st_lbl}</span></td>')
                html_parts.append(f'<td>{escape(str(r.get("remark", "")))}</td>')
                html_parts.append('</tr>')

            html_parts.append('</tbody></table>')
            if wanted_type == "pdf":
                html_parts.append('<script>window.onload = function() { window.print(); };</script>')
            html_parts.append('</body></html>')

            response = HttpResponse("".join(html_parts), content_type="text/html; charset=utf-8")
            if wanted_type == "pdf":
                response["Content-Disposition"] = f'inline; filename="{filename}.html"'
            return response

        if wanted_type == "xlsx":
            status_colors = {
                "on_track": thresholds["on_track_color"],
                "at_risk": thresholds["at_risk_color"],
                "lagging": thresholds["lagging_color"],
            }
            if str(request.query_params.get("workbook") or "").lower() in {"1", "true", "multi"} and analytics_data:
                body = build_multi_sheet_xlsx(
                    analytics=analytics_data,
                    eth_rows=eth_rows,
                    status_colors=status_colors,
                )
            else:
                body = build_ethiopian_report(
                    sheet_name=sheet_name,
                    months=month_headers,
                    week_label=week_label,
                    headers=eth_headers,
                    rows=eth_rows,
                    status_colors=status_colors,
                )
            response = HttpResponse(
                body,
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
            return response

        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}.csv"'
        response.write("\ufeff")
        writer = csv.writer(response)

        if start or end:
            # When date range is filtered, output filtered weekly columns
            writer.writerow(
                ["Cluster", "Office", "Goal", "Action", "Target", "Unit"]
                + [f"W{week.sequence} ({week.starts_on:%d %b}–{week.ends_on:%d %b})" for week in visible_weeks]
                + ["Total", "Completion %", "Status"]
            )
            for item in eth_rows:
                writer.writerow(
                    [
                        item["cluster"],
                        item["office"],
                        item["goal"],
                        item["action"],
                        item["target"],
                        item["unit"],
                        *[week["actual"] for week in item["visible_weeks"]],
                        item["total"],
                        item["completion"],
                        STATUS_LABEL[item["status"]],
                    ]
                )
        elif lang == "am":
            # Exact 20-column Ethiopian CSV layout
            csv_week_cols = [f"{month_headers[(seq - 1) // 4]} {week_label} {((seq - 1) % 4) + 1}" for seq in range(1, 13)]
            writer.writerow(eth_headers[:7] + csv_week_cols + [eth_headers[7]])
            for item in eth_rows:
                writer.writerow(
                    [
                        item["cluster_no"],
                        item["cluster"],
                        item["office"],
                        item["goal"],
                        item["action"],
                        item["unit"],
                        item["target"],
                        *item["weeks"],
                        item["remark"],
                    ]
                )
        else:
            # 20-column standard layout with W1-W12 headers
            writer.writerow(
                ["Cluster", "Office", "Goal", "Action", "Target", "Unit"]
                + [f"W{seq}" for seq in range(1, 13)]
                + ["Total", "Completion %", "Status"]
            )
            for item in eth_rows:
                writer.writerow(
                    [
                        item["cluster"],
                        item["office"],
                        item["goal"],
                        item["action"],
                        item["target"],
                        item["unit"],
                        *item["weeks"],
                        item["total"],
                        item["completion"],
                        STATUS_LABEL[item["status"]],
                    ]
                )
        return response
