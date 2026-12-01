"""A pure-Python .docx writer for the quarter report matching the Ethiopian 90-day execution template."""

from __future__ import annotations

import re
from datetime import datetime
from io import BytesIO
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile


def _clean_color(color: str, fallback: str = "24462F") -> str:
    """Strip '#' and ensure a 6-character hex color."""
    val = str(color or "").strip().lstrip("#")
    return val.upper() if re.fullmatch(r"[0-9a-fA-F]{6}", val) else fallback


def _contrast_color(bg_hex: str) -> str:
    """Return 'FFFFFF' or '1F2A26' depending on background luminance."""
    bg = _clean_color(bg_hex, "FFFFFF")
    r, g, b = (int(bg[i : i + 2], 16) for i in (0, 2, 4))
    luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    return "FFFFFF" if luminance < 0.6 else "1F2A26"


def _p_xml(text: str, bold: bool = False, size: int = 20, color: str | None = None, align: str = "left", italic: bool = False) -> str:
    """Construct a WordprocessingML paragraph."""
    align_xml = f'<w:jc w:val="{align}"/>' if align != "left" else ""
    bold_xml = "<w:b/>" if bold else ""
    italic_xml = "<w:i/>" if italic else ""
    color_xml = f'<w:color w:val="{_clean_color(color)}"/>' if color else ""
    return (
        f"<w:p><w:pPr>{align_xml}<w:spacing w:after=\"40\" w:line=\"240\" w:lineRule=\"auto\"/></w:pPr>"
        f"<w:r><w:rPr>{bold_xml}{italic_xml}{color_xml}<w:sz w:val=\"{size}\"/><w:rFonts w:ascii=\"Ebrima\" w:hAnsi=\"Ebrima\" w:cs=\"Ebrima\"/></w:rPr>"
        f"<w:t xml:space=\"preserve\">{escape(str(text))}</w:t></w:r></w:p>"
    )


def _cell_xml(
    content_xml: str,
    width_dxa: int | None = None,
    fill_hex: str | None = None,
    borders_xml: str | None = None,
    col_span: int = 1,
    v_merge: str = "",
) -> str:
    """Construct a WordprocessingML table cell."""
    tc_pr = []
    if width_dxa:
        tc_pr.append(f'<w:tcW w:w="{width_dxa}" w:type="dxa"/>')
    else:
        tc_pr.append('<w:tcW w:w="0" w:type="auto"/>')
    if col_span > 1:
        tc_pr.append(f'<w:gridSpan w:val="{col_span}"/>')
    if v_merge == "restart":
        tc_pr.append('<w:vMerge w:val="restart"/>')
    elif v_merge == "continue":
        tc_pr.append('<w:vMerge/>')
    if fill_hex:
        tc_pr.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{_clean_color(fill_hex)}"/>')
    if borders_xml:
        tc_pr.append(f"<w:tcBorders>{borders_xml}</w:tcBorders>")
    tc_pr.append('<w:tcMar><w:top w:w="120"/><w:left w:w="140"/><w:bottom w:w="120"/><w:right w:w="140"/></w:tcMar>')
    tc_pr.append('<w:vAlign w:val="center"/>')

    pr_str = f"<w:tcPr>{''.join(tc_pr)}</w:tcPr>"
    return f"<w:tc>{pr_str}{content_xml}</w:tc>"


def build_docx_report(
    sheet_name: str,
    title: str,
    subtitle: str,
    period_label: str,
    generated_at_label: str,
    months: list[str],
    week_label: str,
    headers: list[str],
    rows: list[dict],
    status_colors: dict[str, str],
    lang: str = "am",
    include_analysis: bool = True,
) -> bytes:
    """Generate a high-quality landscape Word (.docx) report with analysis and 90-day matrix."""
    on_track_col = _clean_color(status_colors.get("on_track", "#14958a"))
    at_risk_col = _clean_color(status_colors.get("at_risk", "#d98b2b"))
    lagging_col = _clean_color(status_colors.get("lagging", "#c9453a"))

    STATUS_COLOR_MAP = {
        "on_track": on_track_col,
        "at_risk": at_risk_col,
        "lagging": lagging_col,
    }

    # Summary statistics
    total_actions = len(rows)
    total_target = sum(r.get("target") or 0.0 for r in rows)
    total_actual = sum(r.get("total") or 0.0 for r in rows)
    overall_completion = round(min(total_actual / total_target, 1.0) * 100, 1) if total_target > 0 else 0.0

    count_on_track = sum(1 for r in rows if r.get("status") == "on_track")
    count_at_risk = sum(1 for r in rows if r.get("status") == "at_risk")
    count_lagging = sum(1 for r in rows if r.get("status") == "lagging")

    # Localized text dictionaries
    if lang == "am":
        kpi_target_lbl = "አጠቃላይ ዕቅድ"
        kpi_actual_lbl = "የተመዘገበ ክንውን"
        kpi_comp_lbl = "አጠቃላይ አፈፃፀም"
        kpi_actions_lbl = "በዕቅድ ውስጥ ያሉ ተግባራት"
        kpi_ontrack_lbl = "በትርፍ ጊዜ (ጥሩ)"
        kpi_atrisk_lbl = "አደጋ ላይ"
        kpi_lagging_lbl = "ወደኋላ የቀሩ"
        analysis_title_lbl = "ዕቅድ አፈፃፀም ትንተና እና ዋና ዋና ግኝቶች"
        top_perf_lbl = "ከፍተኛ አፈፃፀም ያስመዘገቡ ተቋማት / ክላስተሮች"
        low_perf_lbl = "ትኩረት እና ክትትል የሚሹ ክፍሎች"
        summary_intro = (
            f"በተመረጠው የሪፖርት ጊዜ ውስጥ በድምሩ {total_actions} ተግባራት የተካተቱ ሲሆን፣ "
            f"አጠቃላይ የዕቅድ አፈፃፀም {overall_completion}% ደርሷል። "
            f"ከነዚህም መካከል {count_on_track} ተግባራት በጥሩ ሁኔታ (On Track) ላይ ሲሆኑ፣ "
            f"{count_at_risk} ተግባራት አደጋ ላይ እና {count_lagging} ተግባራት ወደኋላ የቀሩ ናቸው።"
        )
    elif lang == "om":
        kpi_target_lbl = "Galma Waliigalaa"
        kpi_actual_lbl = "Raawwii Galmaa'e"
        kpi_comp_lbl = "Raawwii Waliigalaa %"
        kpi_actions_lbl = "Gochaalee Karoorfaman"
        kpi_ontrack_lbl = "Haala Gaarii Irra"
        kpi_atrisk_lbl = "Sodaa Keessa"
        kpi_lagging_lbl = "Boodatti Haffe"
        analysis_title_lbl = "Xiinxala Raawwii Karooraa fi Qabxiilee Ijoo"
        top_perf_lbl = "Waajjiraalee / Kilastaroota Raawwii Olaanaa Qaban"
        low_perf_lbl = "Kutaalee Xiyyeeffannoo fi Deeggarsa Barbaadan"
        summary_intro = (
            f"Yeroo gabaasaa filatame keessatti waliigalaan gochaaleen {total_actions} kan hammataman yoo ta'u, "
            f"raawwiin waliigalaa {overall_completion}% ga'eera. "
            f"Isaan keessaa gochaaleen {count_on_track} haala gaarii irra kan jiran, "
            f"{count_at_risk} sodaa keessa fi {count_lagging} boodatti kan hafaniidha."
        )
    else:
        kpi_target_lbl = "Total Target"
        kpi_actual_lbl = "Recorded Actual"
        kpi_comp_lbl = "Overall Completion"
        kpi_actions_lbl = "Actions in Scope"
        kpi_ontrack_lbl = "On Track"
        kpi_atrisk_lbl = "At Risk"
        kpi_lagging_lbl = "Lagging"
        analysis_title_lbl = "Performance Analysis & Key Insights"
        top_perf_lbl = "Top Performing Offices / Clusters"
        low_perf_lbl = "Areas Needing Attention & Follow-up"
        summary_intro = (
            f"Across the selected reporting scope, {total_actions} actions were tracked with an overall "
            f"target completion of {overall_completion}%. "
            f"{count_on_track} actions are performing on track, {count_at_risk} actions are at risk, and "
            f"{count_lagging} actions require mitigation."
        )

    # Perform cluster & office analysis
    cluster_scores: dict[str, dict] = {}
    office_scores: dict[str, dict] = {}
    for idx, r in enumerate(rows):
        c_name = r.get("cluster") or "Cluster"
        o_name = r.get("office") or "Office"
        target = r.get("target") or 0.0
        actual = r.get("total") or 0.0

        if c_name not in cluster_scores:
            cluster_scores[c_name] = {"target": 0.0, "actual": 0.0, "actions": 0}
        cluster_scores[c_name]["target"] += target
        cluster_scores[c_name]["actual"] += actual
        cluster_scores[c_name]["actions"] += 1

        if o_name not in office_scores:
            office_scores[o_name] = {"target": 0.0, "actual": 0.0, "actions": 0}
        office_scores[o_name]["target"] += target
        office_scores[o_name]["actual"] += actual
        office_scores[o_name]["actions"] += 1

    top_clusters = []
    lag_clusters = []
    for name, data in sorted(cluster_scores.items(), key=lambda x: (x[1]["actual"] / x[1]["target"] if x[1]["target"] else 0), reverse=True):
        pct = round((data["actual"] / data["target"] * 100), 1) if data["target"] else 0.0
        if pct >= 70:
            top_clusters.append(f"{name} ({pct}%)")
        elif pct < 50:
            lag_clusters.append(f"{name} ({pct}%)")

    top_offices = []
    lag_offices = []
    for name, data in sorted(office_scores.items(), key=lambda x: (x[1]["actual"] / x[1]["target"] if x[1]["target"] else 0), reverse=True):
        pct = round((data["actual"] / data["target"] * 100), 1) if data["target"] else 0.0
        if pct >= 70 and len(top_offices) < 4:
            top_offices.append(f"{name} ({pct}%)")
        elif pct < 50 and len(lag_offices) < 4:
            lag_offices.append(f"{name} ({pct}%)")

    body_xml_parts: list[str] = []

    # Title & Metadata
    body_xml_parts.append(_p_xml(title, bold=True, size=32, color="14493F", align="center"))
    body_xml_parts.append(_p_xml(subtitle, size=22, color="4A635D", align="center", italic=True))
    body_xml_parts.append(_p_xml(f"{period_label}  |  {generated_at_label}", size=18, color="6B7D77", align="center"))
    body_xml_parts.append("<w:p><w:pPr><w:spacing w:after=\"180\"/></w:pPr></w:p>")

    # KPI Summary Table (4 columns)
    kpi_tbl = [
        '<w:tbl><w:tblPr><w:tblW w:w="15400" w:type="dxa"/><w:jc w:val="center"/>',
        '<w:tblBorders>',
        '<w:top w:val="single" w:sz="6" w:space="0" w:color="D9E2DE"/>',
        '<w:left w:val="single" w:sz="6" w:space="0" w:color="D9E2DE"/>',
        '<w:bottom w:val="single" w:sz="6" w:space="0" w:color="D9E2DE"/>',
        '<w:right w:val="single" w:sz="6" w:space="0" w:color="D9E2DE"/>',
        '<w:insideH w:val="single" w:sz="6" w:space="0" w:color="D9E2DE"/>',
        '<w:insideV w:val="single" w:sz="6" w:space="0" w:color="D9E2DE"/>',
        '</w:tblBorders></w:tblPr>',
        '<w:tblGrid><w:gridCol w:w="3850"/><w:gridCol w:w="3850"/><w:gridCol w:w="3850"/><w:gridCol w:w="3850"/></w:tblGrid>',
        '<w:tr>',
        _cell_xml(_p_xml(kpi_target_lbl, size=18, color="6B7D77") + _p_xml(f"{total_target:,.1f}".rstrip("0").rstrip("."), bold=True, size=26, color="14493F"), 3850, "F5F8F7"),
        _cell_xml(_p_xml(kpi_actual_lbl, size=18, color="6B7D77") + _p_xml(f"{total_actual:,.1f}".rstrip("0").rstrip("."), bold=True, size=26, color="14493F"), 3850, "F5F8F7"),
        _cell_xml(_p_xml(kpi_comp_lbl, size=18, color="6B7D77") + _p_xml(f"{overall_completion}%", bold=True, size=26, color=on_track_col if overall_completion >= 80 else (at_risk_col if overall_completion >= 50 else lagging_col)), 3850, "F5F8F7"),
        _cell_xml(_p_xml(kpi_actions_lbl, size=18, color="6B7D77") + _p_xml(f"{total_actions}", bold=True, size=26, color="14493F"), 3850, "F5F8F7"),
        '</w:tr>',
        '<w:tr>',
        _cell_xml(_p_xml(f"{kpi_ontrack_lbl}: {count_on_track}", bold=True, size=18, color=on_track_col), 3850, "E8F5F3"),
        _cell_xml(_p_xml(f"{kpi_atrisk_lbl}: {count_at_risk}", bold=True, size=18, color=at_risk_col), 3850, "FEF7EC"),
        _cell_xml(_p_xml(f"{kpi_lagging_lbl}: {count_lagging}", bold=True, size=18, color=lagging_col), 3850, "FDF2F1"),
        _cell_xml(_p_xml(f"{sheet_name}", bold=True, size=18, color="14493F"), 3850, "F5F8F7"),
        '</w:tr>',
        '</w:tbl>',
    ]
    body_xml_parts.append("".join(kpi_tbl))
    body_xml_parts.append("<w:p><w:pPr><w:spacing w:after=\"160\"/></w:pPr></w:p>")

    # Analysis Section (if requested)
    if include_analysis:
        body_xml_parts.append(_p_xml(analysis_title_lbl, bold=True, size=22, color="14493F"))
        body_xml_parts.append(_p_xml(summary_intro, size=19, color="2B3A36"))
        if top_clusters or top_offices:
            top_str = ", ".join(top_clusters or top_offices)
            body_xml_parts.append(_p_xml(f"• {top_perf_lbl}: {top_str}", bold=False, size=18, color="0D655E"))
        if lag_clusters or lag_offices:
            lag_str = ", ".join(lag_clusters or lag_offices)
            body_xml_parts.append(_p_xml(f"• {low_perf_lbl}: {lag_str}", bold=False, size=18, color="A32D24"))
        body_xml_parts.append("<w:p><w:pPr><w:spacing w:after=\"200\"/></w:pPr></w:p>")

    # Check whether we are using the filtered-weeks columns or standard 12-week layout
    sample_row = rows[0] if rows else {}
    has_custom_visible_weeks = "visible_weeks" in sample_row and sample_row["visible_weeks"] and len(sample_row["visible_weeks"]) != 12

    if has_custom_visible_weeks:
        num_week_cols = len(sample_row["visible_weeks"])
        week_headers = [f"W{w['sequence']}" for w in sample_row["visible_weeks"]]
    else:
        num_week_cols = 12
        week_headers = [f"W{i}" for i in range(1, 13)]

    # Detailed 90-Day Matrix Table
    matrix_tbl: list[str] = [
        '<w:tbl><w:tblPr><w:tblW w:w="15400" w:type="dxa"/><w:jc w:val="center"/>',
        '<w:tblBorders>',
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="B8C9C3"/>',
        '<w:left w:val="single" w:sz="4" w:space="0" w:color="B8C9C3"/>',
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="B8C9C3"/>',
        '<w:right w:val="single" w:sz="4" w:space="0" w:color="B8C9C3"/>',
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="DCE5E2"/>',
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="DCE5E2"/>',
        '</w:tblBorders></w:tblPr>',
    ]

    # Column widths calculation
    # Base columns: No(500), Cluster(1300), Office(1300), Goal(1800), Action(2200), Unit(600), Target(800)
    # Week cols: ~450 each
    # End cols: Total(700), %(650), Status(850), Remark(1200)
    base_widths = [500, 1300, 1300, 1800, 2200, 600, 800]
    week_width = max(380, int(5400 / max(num_week_cols, 1)))
    end_widths = [750, 650, 900, 1100]

    matrix_tbl.append("<w:tblGrid>")
    for w in base_widths:
        matrix_tbl.append(f'<w:gridCol w:w="{w}"/>')
    for _ in range(num_week_cols):
        matrix_tbl.append(f'<w:gridCol w:w="{week_width}"/>')
    for w in end_widths:
        matrix_tbl.append(f'<w:gridCol w:w="{w}"/>')
    matrix_tbl.append("</w:tblGrid>")

    # Header Row (with repeat header on each page)
    matrix_tbl.append('<w:tr><w:trPr><w:tblHeader/><w:cantSplit/></w:trPr>')
    # Base headers
    for i, h in enumerate(headers[:7]):
        matrix_tbl.append(_cell_xml(_p_xml(h, bold=True, size=16, color="FFFFFF", align="center"), base_widths[i], "24462F"))
    # Week headers
    for wh in week_headers:
        matrix_tbl.append(_cell_xml(_p_xml(wh, bold=True, size=15, color="FFFFFF", align="center"), week_width, "345D40"))
    # End headers
    for i, h in enumerate(headers[7:] if len(headers) >= 11 else ["ድምር", "%", "ሁኔታ", "ምርመራ"]):
        matrix_tbl.append(_cell_xml(_p_xml(h, bold=True, size=16, color="FFFFFF", align="center"), end_widths[i], "24462F"))
    matrix_tbl.append("</w:tr>")

    # Data Rows
    row_alt = False
    for idx, r in enumerate(rows):
        row_alt = not row_alt
        bg_fill = "F7FAF8" if row_alt else "FFFFFF"
        status_key = r.get("status") or "lagging"
        status_bg = STATUS_COLOR_MAP.get(status_key, "C9453A")
        status_txt_color = _contrast_color(status_bg)

        # Status label
        if status_key == "on_track":
            status_text = "On track" if lang == "en" else ("Haala Gaarii" if lang == "om" else "በትርፍ ጊዜ")
        elif status_key == "at_risk":
            status_text = "At risk" if lang == "en" else ("Sodaa Irra" if lang == "om" else "አደጋ ላይ")
        else:
            status_text = "Lagging" if lang == "en" else ("Boodatti" if lang == "om" else "ወደኋላ")

        matrix_tbl.append('<w:tr><w:trPr><w:cantSplit/></w:trPr>')
        cluster_key = (str(r.get("cluster_no", "")), str(r.get("cluster", "")))
        is_new_cluster = idx == 0 or cluster_key != (
            str(rows[idx - 1].get("cluster_no", "")),
            str(rows[idx - 1].get("cluster", "")),
        )
        if is_new_cluster:
            matrix_tbl.append(_cell_xml(_p_xml(cluster_key[0], size=16, align="center"), base_widths[0], bg_fill, v_merge="restart"))
            matrix_tbl.append(_cell_xml(_p_xml(cluster_key[1], size=16), base_widths[1], bg_fill, v_merge="restart"))
        else:
            matrix_tbl.append(_cell_xml(_p_xml("", size=16, align="center"), base_widths[0], bg_fill, v_merge="continue"))
            matrix_tbl.append(_cell_xml(_p_xml("", size=16), base_widths[1], bg_fill, v_merge="continue"))
        matrix_tbl.append(_cell_xml(_p_xml(str(r.get("office", "")), size=16), base_widths[2], bg_fill))
        matrix_tbl.append(_cell_xml(_p_xml(str(r.get("goal", "")), size=16), base_widths[3], bg_fill))
        matrix_tbl.append(_cell_xml(_p_xml(str(r.get("action", "")), size=16), base_widths[4], bg_fill))
        matrix_tbl.append(_cell_xml(_p_xml(str(r.get("unit", "")), size=16, align="center"), base_widths[5], bg_fill))
        matrix_tbl.append(_cell_xml(_p_xml(f"{r.get('target', 0):,.1f}".rstrip("0").rstrip("."), size=16, align="right"), base_widths[6], bg_fill))

        # Weeks
        if has_custom_visible_weeks:
            week_vals = [w.get("actual", 0.0) for w in r.get("visible_weeks", [])]
        else:
            week_vals = r.get("weeks", [0.0] * 12)

        for wv in week_vals:
            w_str = f"{wv:,.1f}".rstrip("0").rstrip(".") if wv else "-"
            matrix_tbl.append(_cell_xml(_p_xml(w_str, size=15, align="center", color="2B3A36" if wv else "9EAFA9"), week_width, bg_fill))

        # Total, %, Status, Remark
        tot = r.get("total", 0.0)
        tot_str = f"{tot:,.1f}".rstrip("0").rstrip(".")
        matrix_tbl.append(_cell_xml(_p_xml(tot_str, bold=True, size=16, align="right"), end_widths[0], bg_fill))

        comp = r.get("completion", 0.0)
        matrix_tbl.append(_cell_xml(_p_xml(f"{comp}%", bold=True, size=16, align="center"), end_widths[1], bg_fill))

        matrix_tbl.append(_cell_xml(_p_xml(status_text, bold=True, size=15, color=status_txt_color, align="center"), end_widths[2], status_bg))

        matrix_tbl.append(_cell_xml(_p_xml(str(r.get("remark", "")), size=15), end_widths[3], bg_fill))
        matrix_tbl.append("</w:tr>")

    matrix_tbl.append("</w:tbl>")
    body_xml_parts.append("".join(matrix_tbl))

    # Page settings: Landscape A4 (297 x 210 mm = 16838 x 11906 twips)
    body_xml_parts.append(
        '<w:sectPr>'
        '<w:pgSz w:w="16838" w:h="11906" w:orient="landscape"/>'
        '<w:pgMar w:top="720" w:right="720" w:bottom="720" w:left="720" w:header="720" w:footer="720" w:gutter="0"/>'
        '</w:sectPr>'
    )

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">\n'
        f'<w:body>{"".join(body_xml_parts)}</w:body>\n'
        '</w:document>'
    )

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        '  <Default Extension="xml" ContentType="application/xml"/>\n'
        '  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>\n'
        '  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>\n'
        '</Types>'
    )

    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>\n'
        '</Relationships>'
    )

    word_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>\n'
        '</Relationships>'
    )

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">\n'
        '  <w:docDefaults>\n'
        '    <w:rPrDefault>\n'
        '      <w:rPr>\n'
        '        <w:rFonts w:ascii="Ebrima" w:hAnsi="Ebrima" w:cs="Ebrima"/>\n'
        '        <w:sz w:val="20"/>\n'
        '        <w:color w:val="1F2A26"/>\n'
        '      </w:rPr>\n'
        '    </w:rPrDefault>\n'
        '  </w:docDefaults>\n'
        '</w:styles>'
    )

    stream = BytesIO()
    with ZipFile(stream, mode="w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types_xml)
        archive.writestr("_rels/.rels", rels_xml)
        archive.writestr("word/_rels/document.xml.rels", word_rels_xml)
        archive.writestr("word/styles.xml", styles_xml)
        archive.writestr("word/document.xml", document_xml)

    return stream.getvalue()
