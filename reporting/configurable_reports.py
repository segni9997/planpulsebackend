"""Configurable 18-section Word (.docx), PDF/HTML, and multi-sheet Excel (.xlsx) builders."""

from __future__ import annotations

from html import escape
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from .docx import _cell_xml, _clean_color, _p_xml, build_docx_report
from .xlsx import (
    Cell,
    STYLE_ETH_HEADER_DARK,
    STYLE_HEADER,
    STYLE_META,
    STYLE_NUMBER,
    STYLE_PERCENT,
    STYLE_SUBHEADER,
    STYLE_TEXT,
    STYLE_TITLE,
    _row_xml,
    styles_xml,
)
STYLE_HEADER_CENTER = STYLE_ETH_HEADER_DARK
STYLE_HEADER_RIGHT = STYLE_HEADER
STYLE_TEXT_ALT = STYLE_SUBHEADER


def _sheet_xml(col_widths: list[int], rows_xml: list[str], merges: list[str] | None = None, auto_filter: str | None = None) -> str:
    cols = "".join(
        f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in enumerate(col_widths, start=1)
    )
    merge_xml = (
        f'<mergeCells count="{len(merges)}">' + "".join(f'<mergeCell ref="{m}"/>' for m in merges) + "</mergeCells>"
        if merges
        else ""
    )
    filter_xml = f'<autoFilter ref="{auto_filter}"/>' if auto_filter else ""
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<cols>{cols}</cols>"
        f"<sheetData>{''.join(rows_xml)}</sheetData>"
        f"{filter_xml}{merge_xml}</worksheet>"
    )

REPORT_SECTIONS = [
    ("cover_page", "Cover Page", "የሽፋን ገጽ"),
    ("executive_summary", "Executive Summary", "ማጠቃለያ መግለጫ"),
    ("table_of_contents", "Table of Contents", "ማውጫ"),
    ("organizational_overview", "Organizational Overview", "የተቋማዊ መዋቅር አጠቃላይ እይታ"),
    ("overall_summary", "Overall Performance Summary", "አጠቃላይ የአፈጻጸም ማጠቃለያ"),
    ("cluster_analysis", "Cluster Performance Analysis", "የክላስተር አፈጻጸም ትንተና"),
    ("office_analysis", "Office Performance Analysis", "የጽ/ቤት አፈጻጸም ትንተና"),
    ("woreda_analysis", "Woreda Performance Analysis", "የወረዳ አፈጻጸም ትንተና"),
    ("planned_vs_actual", "Planned vs. Actual Execution", "የዕቅድ እና የክንውን ንጽጽር"),
    ("achievement_analysis", "Achievement Percentage Analysis", "የአፈጻጸም መቶኛ ትንተና"),
    ("charts", "Charts and Graphs", "ግራፎች እና ቻርቶች"),
    ("trends", "Performance Trends", "የአፈጻጸም አዝማሚያዎች"),
    ("forecasting", "Forecasting and Predictions", "ትንበያ እና ግምት"),
    ("challenges_gaps", "Challenges and Performance Gaps", "ተግዳሮቶች እና የአፈጻጸም ክፍተቶች"),
    ("ai_insights", "AI-Generated Insights", "በAI የተፈጠሩ ግንዛቤዎች"),
    ("recommendations", "Recommendations", "ምክረ ሃሳቦች"),
    ("detailed_tables", "Detailed Execution Tables", "ዝርዝር የአፈጻጸም ሰንጠረዦች"),
    ("conclusion", "Conclusion", "መደምደሚያ"),
]

DEFAULT_SECTIONS = [s[0] for s in REPORT_SECTIONS]


def normalize_sections(raw_sections) -> list[str]:
    if not raw_sections:
        return list(DEFAULT_SECTIONS)
    if isinstance(raw_sections, str):
        wanted = {s.strip() for s in raw_sections.split(",") if s.strip()}
    else:
        wanted = {str(s).strip() for s in raw_sections if str(s).strip()}
    valid = [sid for sid, _en, _am in REPORT_SECTIONS if sid in wanted]
    return valid or list(DEFAULT_SECTIONS)


def _sec_title(sid: str, lang: str) -> str:
    for code, en, am in REPORT_SECTIONS:
        if code == sid:
            return am if lang == "am" else en
    return sid


def _svg_bar_chart(items: list[dict], title: str) -> str:
    if not items:
        return ""
    top = items[:10]
    w, h = 680, 220
    pad_l, pad_r, pad_t, pad_b = 44, 16, 28, 56
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b
    max_val = max([max(float(i.get("planned", 0)), float(i.get("actual", 0))) for i in top] + [1.0])
    group_w = plot_w / max(len(top), 1)
    bar_w = max(8.0, min(22.0, group_w * 0.34))

    parts = [
        f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" style="max-width:100%;border:1px solid #d9e2de;border-radius:6px;background:#fff;">',
        f'<text x="{pad_l}" y="18" font-size="11" font-weight="700" fill="#14493F">{escape(title)}</text>',
        f'<line x1="{pad_l}" y1="{pad_t + plot_h}" x2="{w - pad_r}" y2="{pad_t + plot_h}" stroke="#9eb3ac"/>',
    ]
    for idx, item in enumerate(top):
        cx = pad_l + idx * group_w + group_w / 2
        p_h = (float(item.get("planned", 0)) / max_val) * plot_h
        a_h = (float(item.get("actual", 0)) / max_val) * plot_h
        parts.append(
            f'<rect x="{cx - bar_w - 1:.1f}" y="{pad_t + plot_h - p_h:.1f}" width="{bar_w:.1f}" height="{p_h:.1f}" fill="#94a3b8" rx="2"/>'
        )
        parts.append(
            f'<rect x="{cx + 1:.1f}" y="{pad_t + plot_h - a_h:.1f}" width="{bar_w:.1f}" height="{a_h:.1f}" fill="#0f766e" rx="2"/>'
        )
        lbl = str(item.get("name") or "")[:12]
        parts.append(
            f'<text x="{cx:.1f}" y="{pad_t + plot_h + 14}" font-size="8.5" text-anchor="middle" fill="#334155">{escape(lbl)}</text>'
        )
        parts.append(
            f'<text x="{cx:.1f}" y="{pad_t + plot_h + 26}" font-size="8" font-weight="700" text-anchor="middle" fill="#0f766e">{item.get("achievement_pct", 0)}%</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def build_configurable_html_report(
    *,
    analytics: dict,
    eth_rows: list[dict],
    eth_headers: list[str],
    week_headers: list[str],
    status_colors: dict[str, str],
    sections: list[str],
    doc_title: str,
    doc_subtitle: str,
    period_str: str,
    gen_str: str,
    lang: str = "am",
) -> str:
    sec_set = set(sections)
    summary = analytics["summary"]
    ai = analytics["ai_insights"]
    forecast = analytics["forecast"]
    clusters = analytics["clusters"]
    offices = analytics["offices"]
    woredas = analytics["woredas"]
    trend = analytics["trend"]
    underperforming = analytics["underperforming"]

    content_sections = [s for s in sections if s not in {"cover_page", "table_of_contents"}]
    sec_num = {sid: idx + 1 for idx, sid in enumerate(content_sections)}

    html = [
        "<!DOCTYPE html>",
        f'<html lang="{lang}"><head><meta charset="utf-8"/><title>{escape(doc_title)}</title>',
        "<style>",
        "@page { size: A4 landscape; margin: 12mm 10mm 14mm 10mm; "
        "@top-right { content: '" + escape(doc_title) + "'; font-size: 8.5px; color: #64748b; } "
        "@bottom-center { content: 'Page ' counter(page) ' of ' counter(pages); font-size: 8.5px; color: #64748b; } }",
        'body { font-family: "Ebrima", "Nyala", "Segoe UI", sans-serif; color: #1f2a26; margin: 0; padding: 16px; font-size: 11px; }',
        ".cover { padding: 48px 32px; border: 2px solid #0f766e; border-radius: 10px; background: linear-gradient(135deg,#f0fdfa,#ffffff); margin-bottom: 24px; page-break-after: always; }",
        ".cover h1 { font-size: 26px; color: #0f766e; margin: 0 0 8px; }",
        ".cover h2 { font-size: 15px; color: #334155; font-weight: 500; margin: 0 0 18px; }",
        ".toc { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; padding: 16px 20px; margin-bottom: 20px; page-break-after: always; }",
        ".toc h2 { margin: 0 0 10px; color: #0f766e; font-size: 15px; }",
        ".toc ol { margin: 0; padding-left: 20px; columns: 2; gap: 24px; }",
        ".toc li { margin-bottom: 6px; font-weight: 600; }",
        ".sec { margin-bottom: 20px; page-break-inside: avoid; }",
        ".sec h2 { font-size: 15px; color: #0f766e; border-bottom: 2px solid #0f766e; padding-bottom: 4px; margin: 0 0 10px; }",
        ".kpis { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 12px; }",
        ".kpi { background: #f5f8f7; border: 1px solid #d9e2de; border-radius: 6px; padding: 10px; text-align: center; }",
        ".kpi span { display: block; font-size: 10px; color: #64748b; } .kpi strong { font-size: 16px; color: #0f766e; }",
        ".report-table { width: 100%; border-collapse: collapse; font-size: 9.5px; margin-top: 6px; }",
        ".report-table thead { background: #24462F; color: #fff; display: table-header-group; }",
        ".report-table th, .report-table td { border: 1px solid #c9d6d0; padding: 4px 6px; }",
        ".report-table tbody tr:nth-child(even) { background: #f7faf8; }",
        ".num { text-align: right; } .center { text-align: center; }",
        ".badge { display: inline-block; padding: 2px 6px; border-radius: 4px; font-weight: 600; font-size: 9px; color: #fff; }",
        "@media print { .no-print { display: none !important; } }",
        "</style></head><body>",
        '<div class="no-print" style="margin-bottom:12px;display:flex;justify-content:flex-end;">'
        '<button onclick="window.print()" style="background:#0f766e;color:#fff;border:0;padding:8px 16px;border-radius:6px;cursor:pointer;font-weight:600;">Print / Save as PDF</button>'
        "</div>",
    ]

    if "cover_page" in sec_set:
        html.append(
            '<div class="cover">'
            f"<h1>{escape(doc_title)}</h1>"
            f"<h2>{escape(doc_subtitle)}</h2>"
            f"<p><strong>{'ደረጃ' if lang=='am' else 'Level'}:</strong> {escape(analytics['level'].title())}</p>"
            f"<p><strong>{'ወቅት' if lang=='am' else 'Period'}:</strong> {escape(period_str)}</p>"
            f"<p><strong>{'የተዘጋጀበት ቀን' if lang=='am' else 'Generated'}:</strong> {escape(gen_str)}</p>"
            "</div>"
        )

    if "table_of_contents" in sec_set:
        html.append(f'<div class="toc"><h2>{_sec_title("table_of_contents", lang)}</h2><ol>')
        for sid in content_sections:
            html.append(f'<li><a href="#sec-{sid}" style="color:inherit;text-decoration:none;">{_sec_title(sid, lang)}</a></li>')
        html.append("</ol></div>")

    def heading(sid: str) -> str:
        return f'<h2 id="sec-{sid}">{sec_num[sid]}. {escape(_sec_title(sid, lang))}</h2>'

    if "executive_summary" in sec_set:
        html.append(f'<div class="sec">{heading("executive_summary")}<p>{escape(ai["executive_summary"])}</p></div>')

    if "organizational_overview" in sec_set:
        off_lvl = summary["office_level"]
        wor_lvl = summary["woreda_level"]
        html.append(
            f'<div class="sec">{heading("organizational_overview")}'
            '<table class="report-table"><thead><tr><th>Level</th><th>Activities</th><th>Planned</th><th>Actual</th><th>Achievement %</th></tr></thead><tbody>'
            f'<tr><td>Office-Level</td><td class="center">{off_lvl["actions"]}</td><td class="num">{off_lvl["planned"]:,.1f}</td><td class="num">{off_lvl["actual"]:,.1f}</td><td class="center"><strong>{off_lvl["achievement_pct"]}%</strong></td></tr>'
            f'<tr><td>Woreda-Level</td><td class="center">{wor_lvl["actions"]}</td><td class="num">{wor_lvl["planned"]:,.1f}</td><td class="num">{wor_lvl["actual"]:,.1f}</td><td class="center"><strong>{wor_lvl["achievement_pct"]}%</strong></td></tr>'
            "</tbody></table></div>"
        )

    if "overall_summary" in sec_set:
        html.append(
            f'<div class="sec">{heading("overall_summary")}<div class="kpis">'
            f'<div class="kpi"><span>Planned</span><strong>{summary["total_planned"]:,.1f}</strong></div>'
            f'<div class="kpi"><span>Actual</span><strong>{summary["total_actual"]:,.1f}</strong></div>'
            f'<div class="kpi"><span>Achievement</span><strong>{summary["achievement_pct"]}%</strong></div>'
            f'<div class="kpi"><span>Activities</span><strong>{summary["total_activities"]}</strong></div>'
            "</div></div>"
        )

    def _breakdown_section(sid: str, items: list[dict], entity_label: str) -> None:
        if sid not in sec_set:
            return
        html.append(f'<div class="sec">{heading(sid)}')
        if not items:
            html.append("<p>No records in this scope.</p></div>")
            return
        html.append(
            f'<table class="report-table"><thead><tr><th>Rank</th><th>{entity_label}</th><th>Activities</th><th>Planned</th><th>Actual</th><th>Achievement %</th><th>Gap</th><th>Status</th></tr></thead><tbody>'
        )
        for idx_i, item in enumerate(items, start=1):
            st = item["status"]
            st_col = status_colors.get(st, "#c9453a")
            name = item.get("name_am") if lang == "am" and item.get("name_am") else item["name"]
            rank_val = item.get("rank", idx_i)
            html.append(
                f'<tr><td class="center"><strong>#{rank_val}</strong></td><td>{escape(str(name))}</td><td class="center">{item["actions"]}</td>'
                f'<td class="num">{item["planned"]:,.1f}</td><td class="num">{item["actual"]:,.1f}</td>'
                f'<td class="center"><strong>{item["achievement_pct"]}%</strong></td>'
                f'<td class="num">{item["gap"]:,.1f}</td>'
                f'<td class="center"><span class="badge" style="background:{st_col}">{st.replace("_"," ").title()}</span></td></tr>'
            )
        html.append("</tbody></table></div>")

    _breakdown_section("cluster_analysis", clusters, "Cluster")
    _breakdown_section("office_analysis", offices, "Office")
    _breakdown_section("woreda_analysis", woredas, "Woreda")

    if "planned_vs_actual" in sec_set:
        html.append(
            f'<div class="sec">{heading("planned_vs_actual")}'
            f"<p>Total Planned: <strong>{summary['total_planned']:,.1f}</strong> | "
            f"Total Executed: <strong>{summary['total_actual']:,.1f}</strong> | "
            f"Remaining Gap: <strong>{summary['gap']:,.1f}</strong></p></div>"
        )

    if "achievement_analysis" in sec_set:
        sc = summary["status_counts"]
        html.append(
            f'<div class="sec">{heading("achievement_analysis")}'
            f"<p>Weighted Achievement: <strong>{summary['achievement_pct']}%</strong> &nbsp;|&nbsp; "
            f"On Track: <strong>{sc['on_track']}</strong> &nbsp;|&nbsp; "
            f"At Risk: <strong>{sc['at_risk']}</strong> &nbsp;|&nbsp; "
            f"Lagging: <strong>{sc['lagging']}</strong></p></div>"
        )

    if "charts" in sec_set:
        chart_items = offices if analytics["level"] != "overall" else clusters
        html.append(f'<div class="sec">{heading("charts")}{_svg_bar_chart(chart_items, "Planned vs. Actual Comparison")}</div>')

    if "trends" in sec_set:
        html.append(
            f'<div class="sec">{heading("trends")}'
            '<table class="report-table"><thead><tr><th>Week</th><th>Weekly Planned</th><th>Weekly Actual</th><th>Cumulative Planned</th><th>Cumulative Actual</th><th>Cumulative %</th></tr></thead><tbody>'
        )
        for t in trend:
            html.append(
                f'<tr><td class="center">{t["label"]}</td><td class="num">{t["planned"]:,.1f}</td><td class="num">{t["actual"]:,.1f}</td>'
                f'<td class="num">{t["cumulative_planned"]:,.1f}</td><td class="num">{t["cumulative_actual"]:,.1f}</td><td class="center">{t["achievement_pct"]}%</td></tr>'
            )
        html.append("</tbody></table></div>")

    if "forecasting" in sec_set:
        html.append(f'<div class="sec">{heading("forecasting")}')
        if not forecast["available"]:
            html.append(f'<p><em>{escape(forecast["message"] or "Insufficient historical data for forecasting.")}</em></p></div>')
        else:
            html.append(
                f'<p>Based on <strong>{forecast["reported_weeks"]}</strong> reported week(s), projected end-of-quarter execution is '
                f'<strong>{forecast["projected_total"]:,.1f}</strong> (<strong>{forecast["projected_achievement_pct"]}%</strong>).</p></div>'
            )

    if "challenges_gaps" in sec_set:
        html.append(f'<div class="sec">{heading("challenges_gaps")}<ul>')
        for g in ai["gaps"] + ai["weaknesses"]:
            html.append(f"<li>{escape(g)}</li>")
        if underperforming:
            html.append("</ul><p><strong>Underperforming Activities:</strong></p><ul>")
            for u in underperforming[:6]:
                html.append(f'<li>{escape(u["action"])} ({escape(u["office"])}) — {u["achievement_pct"]}%</li>')
        html.append("</ul></div>")

    if "ai_insights" in sec_set:
        html.append(f'<div class="sec">{heading("ai_insights")}<p><em>Source: {escape(ai["provider"])}</em></p><ul>')
        for s in ai["strengths"]:
            html.append(f"<li><strong>Strength:</strong> {escape(s)}</li>")
        for w in ai["weaknesses"]:
            html.append(f"<li><strong>Weakness:</strong> {escape(w)}</li>")
        html.append("</ul></div>")

    if "recommendations" in sec_set:
        html.append(f'<div class="sec">{heading("recommendations")}<ul>')
        for rec in ai["recommendations"]:
            html.append(f"<li>{escape(rec)}</li>")
        html.append("</ul></div>")

    if "detailed_tables" in sec_set:
        html.append(f'<div class="sec">{heading("detailed_tables")}<table class="report-table"><thead><tr>')
        for h in eth_headers[:7]:
            html.append(f"<th>{escape(h)}</th>")
        for wh in week_headers:
            html.append(f"<th>{escape(wh)}</th>")
        for h in (eth_headers[7:] if len(eth_headers) >= 11 else ["Total", "%", "Status", "Remark"]):
            html.append(f"<th>{escape(h)}</th>")
        html.append("</tr></thead><tbody>")

        cluster_spans = []
        i = 0
        while i < len(eth_rows):
            key = (str(eth_rows[i].get("cluster_no", "")), str(eth_rows[i].get("cluster", "")))
            j = i + 1
            while j < len(eth_rows) and (str(eth_rows[j].get("cluster_no", "")), str(eth_rows[j].get("cluster", ""))) == key:
                j += 1
            cluster_spans.append(j - i)
            for _ in range(i + 1, j):
                cluster_spans.append(0)
            i = j

        for idx, r in enumerate(eth_rows):
            st = r.get("status") or "lagging"
            st_col = status_colors.get(st, "#c9453a")
            html.append("<tr>")
            if cluster_spans[idx] > 0:
                sp = f' rowspan="{cluster_spans[idx]}"' if cluster_spans[idx] > 1 else ""
                html.append(f'<td class="center"{sp}>{r.get("cluster_no","")}</td>')
                html.append(f'<td{sp}>{escape(str(r.get("cluster","")))}</td>')
            html.append(
                f'<td>{escape(str(r.get("office","")))}</td><td>{escape(str(r.get("goal","")))}</td>'
                f'<td>{escape(str(r.get("action","")))}</td><td class="center">{escape(str(r.get("unit","")))}</td>'
                f'<td class="num">{r.get("target",0):,.1f}</td>'
            )
            wvals = [w.get("actual", 0.0) for w in r.get("visible_weeks", [])] if r.get("visible_weeks") else r.get("weeks", [0.0] * 12)
            for wv in wvals:
                html.append(f'<td class="center">{f"{wv:,.1f}" if wv else "-"}</td>')
            html.append(
                f'<td class="num"><strong>{r.get("total",0):,.1f}</strong></td>'
                f'<td class="center">{r.get("completion",0)}%</td>'
                f'<td class="center"><span class="badge" style="background:{st_col}">{st.replace("_"," ").title()}</span></td>'
                f'<td>{escape(str(r.get("remark","")))}</td></tr>'
            )
        html.append("</tbody></table></div>")

    if "conclusion" in sec_set:
        html.append(
            f'<div class="sec">{heading("conclusion")}'
            f"<p>This report consolidates {summary['total_activities']} planned activities across Office and Woreda levels "
            f"with an overall achievement of <strong>{summary['achievement_pct']}%</strong>.</p></div>"
        )

    html.append("</body></html>")
    return "".join(html)


def build_configurable_docx_report(
    *,
    analytics: dict,
    eth_rows: list[dict],
    eth_headers: list[str],
    months: list[str],
    week_label: str,
    status_colors: dict[str, str],
    sections: list[str],
    doc_title: str,
    doc_subtitle: str,
    period_str: str,
    gen_str: str,
    lang: str = "am",
) -> bytes:
    """Build a clean, well-formatted executive Word (.docx) report with dynamic TOC, AI analysis & comparisons."""
    sec_set = set(sections)
    summary = analytics["summary"]
    ai = analytics["ai_insights"]
    forecast = analytics["forecast"]
    content_sections = [s for s in sections if s not in {"cover_page", "table_of_contents"}]
    sec_num = {sid: idx + 1 for idx, sid in enumerate(content_sections)}

    tbl_borders = (
        '<w:tblBorders>'
        '<w:top w:val="single" w:sz="6" w:color="CBD5E1"/>'
        '<w:bottom w:val="single" w:sz="8" w:color="0F766E"/>'
        '<w:left w:val="single" w:sz="4" w:color="E2E8F0"/>'
        '<w:right w:val="single" w:sz="4" w:color="E2E8F0"/>'
        '<w:insideH w:val="single" w:sz="4" w:color="E2E8F0"/>'
        '<w:insideV w:val="single" w:sz="4" w:color="E2E8F0"/>'
        '</w:tblBorders>'
    )

    body: list[str] = []
    if "cover_page" in sec_set:
        body.append(_p_xml("", size=24))
        body.append(_p_xml(doc_title, bold=True, size=44, color="0F766E", align="center"))
        body.append(_p_xml(doc_subtitle, size=24, color="334155", align="center"))
        body.append(_p_xml(f"{period_str}  |  {gen_str}", size=18, color="64748B", align="center"))
        body.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')

    if "table_of_contents" in sec_set:
        body.append(_p_xml(_sec_title("table_of_contents", lang), bold=True, size=28, color="0F766E"))
        body.append(f'<w:tbl><w:tblPr><w:tblW w:w="14800" w:type="dxa"/>{tbl_borders}</w:tblPr>')
        for idx_s, sid in enumerate(content_sections):
            bg = "F8FAFC" if idx_s % 2 == 0 else "FFFFFF"
            body.append(
                "<w:tr>"
                + _cell_xml(_p_xml(f"{sec_num[sid]}.", bold=True, size=18, color="0F766E", align="center"), 1200, bg)
                + _cell_xml(_p_xml(_sec_title(sid, lang), size=18, color="1E293B"), 13600, bg)
                + "</w:tr>"
            )
        body.append("</w:tbl>")
        body.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')

    def add_h(sid: str):
        body.append(_p_xml("", size=10))
        body.append(_p_xml(f"{sec_num[sid]}. {_sec_title(sid, lang)}", bold=True, size=26, color="0F766E"))

    if "executive_summary" in sec_set:
        add_h("executive_summary")
        body.append(_p_xml(ai["executive_summary"], size=20, color="1E293B"))

    if "organizational_overview" in sec_set:
        add_h("organizational_overview")
        off_l, wor_l = summary["office_level"], summary["woreda_level"]
        body.append(f'<w:tbl><w:tblPr><w:tblW w:w="14800" w:type="dxa"/>{tbl_borders}</w:tblPr>')
        body.append(
            "<w:tr>"
            + _cell_xml(_p_xml("Level" if lang != "am" else "ደረጃ", bold=True, size=18, color="FFFFFF"), 4800, "24462F")
            + _cell_xml(_p_xml("Activities" if lang != "am" else "ተግባራት", bold=True, size=18, color="FFFFFF", align="center"), 2500, "24462F")
            + _cell_xml(_p_xml("Planned" if lang != "am" else "ዕቅድ", bold=True, size=18, color="FFFFFF", align="right"), 2500, "24462F")
            + _cell_xml(_p_xml("Actual" if lang != "am" else "ክንውን", bold=True, size=18, color="FFFFFF", align="right"), 2500, "24462F")
            + _cell_xml(_p_xml("Achievement %" if lang != "am" else "አፈጻጸም %", bold=True, size=18, color="FFFFFF", align="center"), 2500, "24462F")
            + "</w:tr>"
        )
        for idx_l, (lbl_l, st_l) in enumerate([("Office-Level" if lang != "am" else "የጽ/ቤት ደረጃ", off_l), ("Woreda-Level" if lang != "am" else "የወረዳ ደረጃ", wor_l)]):
            bg = "F7FAF8" if idx_l % 2 == 0 else "FFFFFF"
            body.append(
                "<w:tr>"
                + _cell_xml(_p_xml(lbl_l, bold=True, size=18), 4800, bg)
                + _cell_xml(_p_xml(str(st_l["actions"]), size=18, align="center"), 2500, bg)
                + _cell_xml(_p_xml(f"{st_l['planned']:,.1f}", size=18, align="right"), 2500, bg)
                + _cell_xml(_p_xml(f"{st_l['actual']:,.1f}", size=18, align="right"), 2500, bg)
                + _cell_xml(_p_xml(f"{st_l['achievement_pct']}%", bold=True, size=18, color="0F766E", align="center"), 2500, bg)
                + "</w:tr>"
            )
        body.append("</w:tbl>")

    if "overall_summary" in sec_set:
        add_h("overall_summary")
        kpis = [
            ("Planned" if lang != "am" else "አጠቃላይ ዕቅድ", f"{summary['total_planned']:,.1f}"),
            ("Executed" if lang != "am" else "አጠቃላይ ክንውን", f"{summary['total_actual']:,.1f}"),
            ("Achievement" if lang != "am" else "አፈጻጸም %", f"{summary['achievement_pct']}%"),
            ("Activities" if lang != "am" else "ተግባራት", str(summary["total_activities"])),
        ]
        body.append(f'<w:tbl><w:tblPr><w:tblW w:w="14800" w:type="dxa"/>{tbl_borders}</w:tblPr><w:tr>')
        for k_lbl, k_val in kpis:
            body.append(
                _cell_xml(
                    _p_xml(k_lbl, size=16, color="64748B", align="center")
                    + _p_xml(k_val, bold=True, size=24, color="0F766E", align="center"),
                    3700,
                    "F0FDFA",
                )
            )
        body.append("</w:tr></w:tbl>")

        # Evaluation & Grading Rules strip
        rules = [
            ("አረንጓዴ (≥ 90%)" if lang == "am" else "Green (≥ 90%)", "በላቀ ደረጃ የተፈጸመ" if lang == "am" else "On Track", "DCFCE7", "0F766E"),
            ("ቢጫ (75–89.9%)" if lang == "am" else "Yellow (75–89.9%)", "ሁለት ተከታታይ ቢጫ = ቀይ" if lang == "am" else "2 Consecutive Yellows = Red", "FEF9C3", "92400E"),
            ("ቀይ (< 75%)" if lang == "am" else "Red (< 75%)", "አስቸኳይ የማስተካከያ እርምጃ" if lang == "am" else "Urgent Corrective Action", "FEE2E2", "B91C1C"),
        ]
        body.append(_p_xml("የምዘና ደንቦች (Grading Rules)" if lang == "am" else "Evaluation & Grading Rules", bold=True, size=18, color="14493F"))
        body.append(f'<w:tbl><w:tblPr><w:tblW w:w="14800" w:type="dxa"/>{tbl_borders}</w:tblPr><w:tr>')
        for r_title, r_desc, r_bg, r_col in rules:
            body.append(_cell_xml(_p_xml(r_title, bold=True, size=16, color=r_col, align="center") + _p_xml(r_desc, size=14, color="1F2A26", align="center"), 4933, r_bg))
        body.append("</w:tr></w:tbl>")

        off_lvl = summary.get("office_level") or {}
        wor_lvl = summary.get("woreda_level") or {}
        if off_lvl or wor_lvl:
            body.append(
                _p_xml(
                    (
                        f"የተግባራት ደረጃ ክፍፍል፡ በጽ/ቤት ደረጃ {off_lvl.get('actions', 0)} ተግባራት ({off_lvl.get('achievement_pct', 0)}%)  |  "
                        f"ወረዳን የሚያካትቱ {wor_lvl.get('actions', 0)} ተግባራት ({wor_lvl.get('achievement_pct', 0)}%)"
                        if lang == "am"
                        else f"Execution Scope Split: Office-Level {off_lvl.get('actions', 0)} actions ({off_lvl.get('achievement_pct', 0)}%)  |  "
                        f"Woreda-Distributed {wor_lvl.get('actions', 0)} actions ({wor_lvl.get('achievement_pct', 0)}%)"
                    ),
                    bold=True,
                    size=16,
                    color="14493F",
                )
            )

    def _word_bar(pct_val: float) -> str:
        blocks = max(0, min(10, round(float(pct_val) / 10.0)))
        return ("█" * blocks) + ("░" * (10 - blocks)) + f" {pct_val:.1f}%"

    for sid, key, lbl in [
        ("cluster_analysis", "clusters", "Cluster" if lang != "am" else "ክላስተር"),
        ("office_analysis", "offices", "Office" if lang != "am" else "ጽ/ቤት"),
        ("woreda_analysis", "woredas", "Woreda" if lang != "am" else "ወረዳ"),
    ]:
        if sid in sec_set:
            add_h(sid)
            items = analytics[key]
            if not items:
                body.append(_p_xml("No records in scope." if lang != "am" else "በዚህ ወሰን ውስጥ መረጃ የለም።", size=18, color="64748B"))
            else:
                body.append(f'<w:tbl><w:tblPr><w:tblW w:w="14800" w:type="dxa"/>{tbl_borders}</w:tblPr>')
                if key == "clusters":
                    body.append(
                        "<w:tr>"
                        + _cell_xml(_p_xml("#" if lang != "am" else "ደረጃ", bold=True, size=16, color="FFFFFF", align="center"), 1000, "24462F")
                        + _cell_xml(_p_xml(lbl, bold=True, size=16, color="FFFFFF"), 4600, "24462F")
                        + _cell_xml(_p_xml("Actions" if lang != "am" else "ተግባራት", bold=True, size=16, color="FFFFFF", align="center"), 1300, "24462F")
                        + _cell_xml(_p_xml("Planned" if lang != "am" else "ዕቅድ", bold=True, size=16, color="FFFFFF", align="right"), 2100, "24462F")
                        + _cell_xml(_p_xml("Actual" if lang != "am" else "ክንውን", bold=True, size=16, color="FFFFFF", align="right"), 2100, "24462F")
                        + _cell_xml(_p_xml("Progress" if lang != "am" else "አፈጻጸም (%)", bold=True, size=16, color="FFFFFF", align="center"), 3700, "24462F")
                        + "</w:tr>"
                    )
                elif key == "offices":
                    body.append(
                        "<w:tr>"
                        + _cell_xml(_p_xml("All #" if lang != "am" else "ጠቅላላ ደረጃ", bold=True, size=15, color="FFFFFF", align="center"), 1100, "24462F")
                        + _cell_xml(_p_xml("Cluster #" if lang != "am" else "በክላስተር", bold=True, size=15, color="FFFFFF", align="center"), 1100, "24462F")
                        + _cell_xml(_p_xml(lbl, bold=True, size=15, color="FFFFFF"), 3300, "24462F")
                        + _cell_xml(_p_xml("Cluster" if lang != "am" else "ክላስተር", bold=True, size=15, color="FFFFFF"), 2400, "24462F")
                        + _cell_xml(_p_xml("Planned" if lang != "am" else "ዕቅድ", bold=True, size=15, color="FFFFFF", align="right"), 1700, "24462F")
                        + _cell_xml(_p_xml("Actual" if lang != "am" else "ክንውን", bold=True, size=15, color="FFFFFF", align="right"), 1700, "24462F")
                        + _cell_xml(_p_xml("Progress" if lang != "am" else "አፈጻጸም (%)", bold=True, size=15, color="FFFFFF", align="center"), 3500, "24462F")
                        + "</w:tr>"
                    )
                else:
                    body.append(
                        "<w:tr>"
                        + _cell_xml(_p_xml("All #" if lang != "am" else "ጠቅላላ ደረጃ", bold=True, size=15, color="FFFFFF", align="center"), 1100, "24462F")
                        + _cell_xml(_p_xml("Office / Cl." if lang != "am" else "በጽ/ቤት / ክላስተር", bold=True, size=15, color="FFFFFF", align="center"), 1500, "24462F")
                        + _cell_xml(_p_xml(lbl, bold=True, size=15, color="FFFFFF"), 2800, "24462F")
                        + _cell_xml(_p_xml("Office" if lang != "am" else "ጽ/ቤት", bold=True, size=15, color="FFFFFF"), 2500, "24462F")
                        + _cell_xml(_p_xml("Planned" if lang != "am" else "ዕቅድ", bold=True, size=15, color="FFFFFF", align="right"), 1700, "24462F")
                        + _cell_xml(_p_xml("Actual" if lang != "am" else "ክንውን", bold=True, size=15, color="FFFFFF", align="right"), 1700, "24462F")
                        + _cell_xml(_p_xml("Progress" if lang != "am" else "አፈጻጸም (%)", bold=True, size=15, color="FFFFFF", align="center"), 3500, "24462F")
                        + "</w:tr>"
                    )

                for idx_i, it in enumerate(items):
                    pct_v = float(it.get("achievement_pct") or 0)
                    rank_val = it.get("rank", idx_i + 1)
                    if rank_val == 1:
                        bg = "FEF3C7"
                    elif pct_v < 75:
                        bg = "FEE2E2"
                    else:
                        bg = "F7FAF8" if idx_i % 2 == 0 else "FFFFFF"
                    nm = it.get("name_am") if lang == "am" and it.get("name_am") else it["name"]
                    pct_col = _clean_color(status_colors.get(it["status"], "#0F766E"))
                    bar_str = _word_bar(pct_v)
                    if key == "clusters":
                        body.append(
                            "<w:tr>"
                            + _cell_xml(_p_xml(f"#{rank_val}", bold=True, size=15, color="B45309" if rank_val == 1 else "0F766E", align="center"), 1000, bg)
                            + _cell_xml(_p_xml(nm, bold=True, size=15), 4600, bg)
                            + _cell_xml(_p_xml(str(it["actions"]), size=15, align="center"), 1300, bg)
                            + _cell_xml(_p_xml(f"{it['planned']:,.1f}", size=15, align="right"), 2100, bg)
                            + _cell_xml(_p_xml(f"{it['actual']:,.1f}", size=15, align="right"), 2100, bg)
                            + _cell_xml(_p_xml(bar_str, bold=True, size=14, color=pct_col, align="left"), 3700, bg)
                            + "</w:tr>"
                        )
                    elif key == "offices":
                        c_nm = it.get("cluster_am") if lang == "am" and it.get("cluster_am") else it.get("cluster", "")
                        c_rk = it.get("cluster_rank", "-")
                        body.append(
                            "<w:tr>"
                            + _cell_xml(_p_xml(f"#{rank_val}", bold=True, size=15, color="B45309" if rank_val == 1 else "0F766E", align="center"), 1100, bg)
                            + _cell_xml(_p_xml(f"#{c_rk}", bold=True, size=15, color="14493F", align="center"), 1100, bg)
                            + _cell_xml(_p_xml(nm, bold=True, size=15), 3300, bg)
                            + _cell_xml(_p_xml(str(c_nm), size=14, color="475569"), 2400, bg)
                            + _cell_xml(_p_xml(f"{it['planned']:,.1f}", size=15, align="right"), 1700, bg)
                            + _cell_xml(_p_xml(f"{it['actual']:,.1f}", size=15, align="right"), 1700, bg)
                            + _cell_xml(_p_xml(bar_str, bold=True, size=14, color=pct_col, align="left"), 3500, bg)
                            + "</w:tr>"
                        )
                    else:
                        o_nm = it.get("office_am") if lang == "am" and it.get("office_am") else it.get("office", "")
                        o_rk = it.get("office_rank", "-")
                        c_rk = it.get("cluster_rank", "-")
                        body.append(
                            "<w:tr>"
                            + _cell_xml(_p_xml(f"#{rank_val}", bold=True, size=15, color="B45309" if rank_val == 1 else "0F766E", align="center"), 1100, bg)
                            + _cell_xml(_p_xml(f"O#{o_rk} / C#{c_rk}", bold=True, size=14, color="14493F", align="center"), 1500, bg)
                            + _cell_xml(_p_xml(nm, bold=True, size=15), 2800, bg)
                            + _cell_xml(_p_xml(str(o_nm), size=14, color="475569"), 2500, bg)
                            + _cell_xml(_p_xml(f"{it['planned']:,.1f}", size=15, align="right"), 1700, bg)
                            + _cell_xml(_p_xml(f"{it['actual']:,.1f}", size=15, align="right"), 1700, bg)
                            + _cell_xml(_p_xml(bar_str, bold=True, size=14, color=pct_col, align="left"), 3500, bg)
                            + "</w:tr>"
                        )
                body.append("</w:tbl>")

    if "planned_vs_actual" in sec_set:
        add_h("planned_vs_actual")
        body.append(_p_xml(f"Planned: {summary['total_planned']:,.1f} | Actual: {summary['total_actual']:,.1f} | Gap: {summary['gap']:,.1f}", size=18))

    if "achievement_analysis" in sec_set:
        add_h("achievement_analysis")
        sc = summary["status_counts"]
        body.append(_p_xml(f"Weighted Achievement: {summary['achievement_pct']}% | On Track: {sc['on_track']} | At Risk: {sc['at_risk']} | Lagging: {sc['lagging']}", size=18))

    if "charts" in sec_set:
        add_h("charts")
        chart_items = analytics.get("clusters", [])[:10]
        if chart_items:
            body.append(f'<w:tbl><w:tblPr><w:tblW w:w="14800" w:type="dxa"/>{tbl_borders}</w:tblPr>')
            body.append(
                "<w:tr>"
                + _cell_xml(_p_xml("ክላስተር" if lang == "am" else "Cluster", bold=True, size=16, color="FFFFFF"), 4600, "24462F")
                + _cell_xml(_p_xml("ዕቅድ / ክንውን" if lang == "am" else "Planned / Actual", bold=True, size=16, color="FFFFFF", align="right"), 3600, "24462F")
                + _cell_xml(_p_xml("የአፈጻጸም ግራፍ" if lang == "am" else "Visual Progress Chart", bold=True, size=16, color="FFFFFF"), 6600, "24462F")
                + "</w:tr>"
            )
            for idx_c, c in enumerate(chart_items):
                bg = "F7FAF8" if idx_c % 2 == 0 else "FFFFFF"
                cnm = c.get("name_am") if lang == "am" and c.get("name_am") else c["name"]
                pct_v = float(c.get("achievement_pct") or 0)
                pct_col = _clean_color(status_colors.get(c["status"], "#0F766E"))
                blocks = max(1, min(20, round(pct_v / 5.0))) if pct_v > 0 else 0
                bar_viz = ("█" * blocks) + ("░" * (20 - blocks)) + f"  {pct_v:.1f}%"
                body.append(
                    "<w:tr>"
                    + _cell_xml(_p_xml(cnm, bold=True, size=15), 4600, bg)
                    + _cell_xml(_p_xml(f"{c['planned']:,.0f} / {c['actual']:,.0f}", size=14, align="right"), 3600, bg)
                    + _cell_xml(_p_xml(bar_viz, bold=True, size=15, color=pct_col), 6600, bg)
                    + "</w:tr>"
                )
            body.append("</w:tbl>")

    if "trends" in sec_set:
        add_h("trends")
        for t in analytics["trend"]:
            body.append(_p_xml(f"{t['label']}: Planned {t['planned']:,.1f} | Actual {t['actual']:,.1f} | Cumulative {t['achievement_pct']}%", size=16))

    if "forecasting" in sec_set:
        add_h("forecasting")
        if forecast["available"]:
            body.append(_p_xml(f"Projected quarter total: {forecast['projected_total']:,.1f} ({forecast['projected_achievement_pct']}%) from {forecast['reported_weeks']} reported week(s).", size=18))
        else:
            body.append(_p_xml(forecast["message"] or "Insufficient historical data for forecasting.", size=18))

    goals_list = analytics.get("goals") or []
    if goals_list and ("ai_insights" in sec_set or "achievement_analysis" in sec_set or "executive_summary" in sec_set):
        body.append(_p_xml("የግቦች እና ተግባራት ትንተና (Goals & Key Actions)" if lang == "am" else "Goals & Key Actions Analysis", bold=True, size=20, color="14493F"))
        body.append(f'<w:tbl><w:tblPr><w:tblW w:w="14800" w:type="dxa"/>{tbl_borders}</w:tblPr>')
        body.append(
            "<w:tr>"
            + _cell_xml(_p_xml("#" if lang != "am" else "ደረጃ", bold=True, size=15, color="FFFFFF", align="center"), 900, "24462F")
            + _cell_xml(_p_xml("Goal" if lang != "am" else "ግብ", bold=True, size=15, color="FFFFFF"), 4800, "24462F")
            + _cell_xml(_p_xml("Office" if lang != "am" else "ጽ/ቤት", bold=True, size=15, color="FFFFFF"), 2800, "24462F")
            + _cell_xml(_p_xml("Planned" if lang != "am" else "ዕቅድ", bold=True, size=15, color="FFFFFF", align="right"), 1500, "24462F")
            + _cell_xml(_p_xml("Actual" if lang != "am" else "ክንውን", bold=True, size=15, color="FFFFFF", align="right"), 1500, "24462F")
            + _cell_xml(_p_xml("Progress" if lang != "am" else "አፈጻጸም (%)", bold=True, size=15, color="FFFFFF", align="center"), 3300, "24462F")
            + "</w:tr>"
        )
        for idx_g, g in enumerate(goals_list[:12]):
            gpct = float(g.get("achievement_pct") or 0)
            g_bg = "FEF3C7" if g.get("rank") == 1 else ("FEE2E2" if gpct < 75 else ("F7FAF8" if idx_g % 2 == 0 else "FFFFFF"))
            gnm = g.get("name_am") if lang == "am" and g.get("name_am") else g.get("name", "")
            gonm = g.get("office_am") if lang == "am" and g.get("office_am") else g.get("office", "")
            gpct_col = _clean_color(status_colors.get(g.get("status", "on_track"), "#0F766E"))
            body.append(
                "<w:tr>"
                + _cell_xml(_p_xml(f"#{g.get('rank', idx_g + 1)}", bold=True, size=14, color="0F766E", align="center"), 900, g_bg)
                + _cell_xml(_p_xml(str(gnm), bold=True, size=14), 4800, g_bg)
                + _cell_xml(_p_xml(str(gonm), size=14, color="475569"), 2800, g_bg)
                + _cell_xml(_p_xml(f"{g.get('planned', 0):,.1f}", size=14, align="right"), 1500, g_bg)
                + _cell_xml(_p_xml(f"{g.get('actual', 0):,.1f}", size=14, align="right"), 1500, g_bg)
                + _cell_xml(_p_xml(_word_bar(gpct), bold=True, size=14, color=gpct_col), 3300, g_bg)
                + "</w:tr>"
            )
        body.append("</w:tbl>")

    if "challenges_gaps" in sec_set:
        add_h("challenges_gaps")
        for g in ai["gaps"] + ai["weaknesses"]:
            body.append(_p_xml(f"• {g}", size=18))

    if "ai_insights" in sec_set:
        add_h("ai_insights")
        for s in ai["strengths"]:
            body.append(_p_xml(f"• Strength: {s}", size=18))

    if "recommendations" in sec_set:
        add_h("recommendations")
        for rec in ai["recommendations"]:
            body.append(_p_xml(f"• {rec}", size=18))

    if "detailed_tables" in sec_set:
        add_h("detailed_tables")
        body.append('<w:tbl><w:tblPr><w:tblW w:w="14800" w:type="dxa"/><w:tblBorders><w:top w:val="single" w:sz="4" w:color="CBD5E1"/><w:bottom w:val="single" w:sz="4" w:color="CBD5E1"/><w:insideH w:val="single" w:sz="4" w:color="E2E8F0"/></w:tblBorders></w:tblPr>')
        body.append("<w:tr>" + _cell_xml(_p_xml("No", bold=True, size=16, color="FFFFFF", align="center"), 700, "24462F") + _cell_xml(_p_xml("Cluster", bold=True, size=16, color="FFFFFF"), 2400, "24462F") + _cell_xml(_p_xml("Office", bold=True, size=16, color="FFFFFF"), 2400, "24462F") + _cell_xml(_p_xml("Action", bold=True, size=16, color="FFFFFF"), 4300, "24462F") + _cell_xml(_p_xml("Planned", bold=True, size=16, color="FFFFFF", align="right"), 1600, "24462F") + _cell_xml(_p_xml("Actual", bold=True, size=16, color="FFFFFF", align="right"), 1600, "24462F") + _cell_xml(_p_xml("%", bold=True, size=16, color="FFFFFF", align="center"), 1800, "24462F") + "</w:tr>")
        for idx, r in enumerate(eth_rows):
            ckey = (str(r.get("cluster_no", "")), str(r.get("cluster", "")))
            is_new = idx == 0 or ckey != (str(eth_rows[idx - 1].get("cluster_no", "")), str(eth_rows[idx - 1].get("cluster", "")))
            body.append(
                "<w:tr>"
                + _cell_xml(_p_xml(ckey[0] if is_new else "", size=16, align="center"), 700, v_merge="restart" if is_new else "continue")
                + _cell_xml(_p_xml(ckey[1] if is_new else "", size=16), 2400, v_merge="restart" if is_new else "continue")
                + _cell_xml(_p_xml(str(r.get("office", "")), size=16), 2400)
                + _cell_xml(_p_xml(str(r.get("action", "")), size=16), 4300)
                + _cell_xml(_p_xml(f"{r.get('target',0):,.1f}", size=16, align="right"), 1600)
                + _cell_xml(_p_xml(f"{r.get('total',0):,.1f}", size=16, align="right"), 1600)
                + _cell_xml(_p_xml(f"{r.get('completion',0)}%", bold=True, size=16, align="center"), 1800)
                + "</w:tr>"
            )
        body.append("</w:tbl>")

    if "conclusion" in sec_set:
        add_h("conclusion")
        conc_msg = (
            f"በጠቅላላው {summary['total_activities']} ተግባራት {summary['achievement_pct']}% አፈጻጸም ተመዝግቧል። «በታደሰ ገጽታ አዲስን ወደ ላቀ ከፍታ»"
            if lang == "am"
            else f"Consolidated achievement across {summary['total_activities']} activities is {summary['achievement_pct']}%. «በታደሰ ገጽታ አዲስን ወደ ላቀ ከፍታ»"
        )
        body.append(_p_xml(conc_msg, bold=True, size=18, color="14493F"))

    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body)}"
        '<w:sectPr><w:headerReference w:type="default" r:id="rIdH1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/>'
        '<w:footerReference w:type="default" r:id="rIdF1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/>'
        '<w:pgSz w:w="15840" w:h="12240" w:orient="landscape"/>'
        '<w:pgMar w:top="720" w:right="720" w:bottom="720" w:left="720"/></w:sectPr></w:body></w:document>'
    )
    header_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        + _p_xml(f"{doc_title} · {period_str}", size=16, color="64748B", align="right")
        + "</w:hdr>"
    )
    footer_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:p><w:pPr><w:jc w:val="center"/></w:pPr>'
        '<w:r><w:rPr><w:sz w:val="16"/><w:rFonts w:ascii="Ebrima" w:hAnsi="Ebrima" w:cs="Ebrima"/></w:rPr><w:t xml:space="preserve">Page </w:t></w:r>'
        '<w:fldSimple w:instr="PAGE"/><w:r><w:rPr><w:sz w:val="16"/><w:rFonts w:ascii="Ebrima" w:hAnsi="Ebrima" w:cs="Ebrima"/></w:rPr><w:t xml:space="preserve"> of </w:t></w:r>'
        '<w:fldSimple w:instr="NUMPAGES"/></w:p></w:ftr>'
    )
    styles_xml_doc = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Ebrima" w:hAnsi="Ebrima" w:cs="Ebrima"/><w:sz w:val="20"/></w:rPr></w:rPrDefault></w:docDefaults>'
        "</w:styles>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '<Relationship Id="rIdH1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>'
        '<Relationship Id="rIdF1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>'
        "</Relationships>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    ct = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '<Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>'
        '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
        "</Types>"
    )
    buf = BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("word/document.xml", doc_xml)
        z.writestr("word/styles.xml", styles_xml_doc)
        z.writestr("word/header1.xml", header_xml)
        z.writestr("word/footer1.xml", footer_xml)
        z.writestr("word/_rels/document.xml.rels", rels)
    return buf.getvalue()


def build_multi_sheet_xlsx(*, analytics: dict, eth_rows: list[dict], status_colors: dict[str, str]) -> bytes:
    """Build a multi-sheet Excel workbook with Summary, Cluster/Office, Woreda, and Detailed Execution (with formulas)."""
    summary = analytics["summary"]
    s1_rows = [
        _row_xml(1, [Cell("PlanPulse Analytics Summary", STYLE_TITLE)], height=28),
        _row_xml(2, [Cell(f"Quarter: {analytics['quarter']['label']} | Level: {analytics['level'].title()}", STYLE_META)]),
        _row_xml(4, [Cell("Metric", STYLE_HEADER), Cell("Value", STYLE_HEADER_RIGHT)]),
        _row_xml(5, [Cell("Total Activities", STYLE_TEXT), Cell(summary["total_activities"], STYLE_NUMBER)]),
        _row_xml(6, [Cell("Total Planned", STYLE_TEXT_ALT), Cell(summary["total_planned"], STYLE_NUMBER)]),
        _row_xml(7, [Cell("Total Actual", STYLE_TEXT), Cell(summary["total_actual"], STYLE_NUMBER)]),
        _row_xml(8, [Cell("Achievement % (Actual / Planned)", STYLE_TEXT_ALT), Cell(summary["achievement_pct"] / 100.0, STYLE_PERCENT)]),
        _row_xml(9, [Cell("Office-Level Activities", STYLE_TEXT), Cell(summary["office_level"]["actions"], STYLE_NUMBER)]),
        _row_xml(10, [Cell("Woreda-Level Activities", STYLE_TEXT_ALT), Cell(summary["woreda_level"]["actions"], STYLE_NUMBER)]),
    ]
    sheet1 = _sheet_xml([36, 20], s1_rows, merges=["A1:B1", "A2:B2"])

    s2_rows = [
        _row_xml(1, [Cell("Type", STYLE_HEADER), Cell("Name", STYLE_HEADER), Cell("Activities", STYLE_HEADER_RIGHT), Cell("Planned", STYLE_HEADER_RIGHT), Cell("Actual", STYLE_HEADER_RIGHT), Cell("Achievement %", STYLE_HEADER_RIGHT)]),
    ]
    r_num = 2
    for grp, items in [("Cluster", analytics["clusters"]), ("Office", analytics["offices"])]:
        for item in items:
            s2_rows.append(_row_xml(r_num, [
                Cell(grp, STYLE_TEXT),
                Cell(item["name"], STYLE_TEXT),
                Cell(item["actions"], STYLE_NUMBER),
                Cell(item["planned"], STYLE_NUMBER),
                Cell(item["actual"], STYLE_NUMBER),
                Cell(f"IF(D{r_num}>0,E{r_num}/D{r_num},0)", STYLE_PERCENT, formula=True),
            ]))
            r_num += 1
    sheet2 = _sheet_xml([12, 34, 14, 16, 16, 16], s2_rows)

    s3_rows = [
        _row_xml(1, [Cell("Woreda", STYLE_HEADER), Cell("Office", STYLE_HEADER), Cell("Activities", STYLE_HEADER_RIGHT), Cell("Planned", STYLE_HEADER_RIGHT), Cell("Actual", STYLE_HEADER_RIGHT), Cell("Achievement %", STYLE_HEADER_RIGHT)]),
    ]
    for idx, w in enumerate(analytics["woredas"], start=2):
        s3_rows.append(_row_xml(idx, [
            Cell(w["name"], STYLE_TEXT),
            Cell(w["office"], STYLE_TEXT),
            Cell(w["actions"], STYLE_NUMBER),
            Cell(w["planned"], STYLE_NUMBER),
            Cell(w["actual"], STYLE_NUMBER),
            Cell(f"IF(D{idx}>0,E{idx}/D{idx},0)", STYLE_PERCENT, formula=True),
        ]))
    sheet3 = _sheet_xml([28, 28, 14, 16, 16, 16], s3_rows)

    s4_headers = ["No", "Cluster", "Office", "Goal", "Action", "Unit", "Planned"] + [f"W{i}" for i in range(1, 13)] + ["Total Actual", "Achievement %", "Remark"]
    s4_rows = [_row_xml(1, [Cell(h, STYLE_HEADER_CENTER if i >= 7 else STYLE_HEADER) for i, h in enumerate(s4_headers)])]
    for idx, r in enumerate(eth_rows, start=2):
        wvals = r.get("weeks", [0.0] * 12)
        s4_rows.append(_row_xml(idx, [
            Cell(r.get("cluster_no", ""), STYLE_NUMBER),
            Cell(r.get("cluster", ""), STYLE_TEXT),
            Cell(r.get("office", ""), STYLE_TEXT),
            Cell(r.get("goal", ""), STYLE_TEXT),
            Cell(r.get("action", ""), STYLE_TEXT),
            Cell(r.get("unit", ""), STYLE_TEXT),
            Cell(r.get("target", 0.0), STYLE_NUMBER),
            *[Cell(v, STYLE_NUMBER) for v in wvals],
            Cell(f"SUM(H{idx}:S{idx})", STYLE_NUMBER, formula=True),
            Cell(f"IF(G{idx}>0,T{idx}/G{idx},0)", STYLE_PERCENT, formula=True),
            Cell(r.get("remark", ""), STYLE_TEXT),
        ]))
    s4_cols = [6, 24, 24, 24, 30, 10, 14] + [10] * 12 + [14, 14, 22]
    sheet4 = _sheet_xml(s4_cols, s4_rows)

    sheets = [("Summary", sheet1), ("Cluster & Office", sheet2), ("Woreda Breakdown", sheet3), ("Detailed Execution", sheet4)]
    wb_sheets = "".join(f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>' for i, (name, _) in enumerate(sheets, start=1))
    wb_xml = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>{wb_sheets}</sheets></workbook>'
    wb_rels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets) + 1)) + f'<Relationship Id="rId{len(sheets)+1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>'
    root_rels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    ct_overrides = "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1, len(sheets) + 1))
    ct = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>{ct_overrides}<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>'

    buf = BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("xl/workbook.xml", wb_xml)
        z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        z.writestr("xl/styles.xml", styles_xml(status_colors))
        for i, (_, sxml) in enumerate(sheets, start=1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", sxml)
    return buf.getvalue()
