"""A small .xlsx writer for the quarter report matching the Ethiopian 90-day execution template."""

from __future__ import annotations

import re
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile
from xml.sax.saxutils import escape

# Cell style indexes, matching the <cellXfs> order in STYLES_TEMPLATE below.
STYLE_TEXT_DEFAULT = 0
STYLE_TITLE = 1
STYLE_META = 2
STYLE_HEADER = 3
STYLE_NUMBER = 4
STYLE_PERCENT = 5
STYLE_ON_TRACK = 6
STYLE_AT_RISK = 7
STYLE_LAGGING = 8
STYLE_SUBHEADER = 9
STYLE_TEXT = 10
# Ethiopian template styles
STYLE_ETH_HEADER_DARK = 11
STYLE_ETH_HEADER_MED = 12
STYLE_ETH_SUBHEADER = 13
STYLE_ETH_DATA_CENTER = 14
STYLE_ETH_DATA_LEFT = 15
STYLE_ETH_DATA_NUM = 16
STYLE_ETH_DATA_CLUSTER = 17

STATUS_STYLE = {
    "on_track": STYLE_ON_TRACK,
    "at_risk": STYLE_AT_RISK,
    "lagging": STYLE_LAGGING,
}

STATUS_LABEL = {"on_track": "On track", "at_risk": "At risk", "lagging": "Lagging"}

DEFAULT_STATUS_COLORS = {
    "on_track": "#14958a",
    "at_risk": "#d98b2b",
    "lagging": "#c9453a",
}


def _argb(color: str) -> str:
    """`#14958a` -> `FF14958A`, the alpha-prefixed form OOXML expects."""
    value = str(color or "").strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
        value = "808080"
    return f"FF{value.upper()}"


def _readable_text(color: str) -> str:
    """White on a dark fill, near-black on a light one."""
    value = str(color or "").strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
        return "FF1F2A26"
    red, green, blue = (int(value[offset : offset + 2], 16) for offset in (0, 2, 4))
    return "FFFFFFFF" if (0.299 * red + 0.587 * green + 0.114 * blue) / 255 < 0.6 else "FF1F2A26"


class Cell:
    __slots__ = ("value", "style")

    def __init__(self, value, style: int = STYLE_TEXT):
        self.value = value
        self.style = style


def number(value) -> Cell:
    return Cell(float(value or 0), STYLE_NUMBER)


def percent(percent_value) -> Cell:
    return Cell(float(percent_value or 0) / 100.0, STYLE_PERCENT)


def status(value: str) -> Cell:
    key = (value or "").lower()
    return Cell(STATUS_LABEL.get(key, str(value or "")), STATUS_STYLE.get(key, STYLE_TEXT))


def _column(index: int) -> str:
    """1 -> A, 27 -> AA."""
    letters = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _clean_sheet_name(name: str) -> str:
    cleaned = re.sub(r"[\[\]:*?/\\]", " ", name or "Report").strip() or "Report"
    return cleaned[:31]


def _cell_xml(reference: str, cell: Cell) -> str:
    if cell.value is None or cell.value == "":
        return f'<c r="{reference}" s="{cell.style}"/>'
    if isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool):
        return f'<c r="{reference}" s="{cell.style}"><v>{cell.value}</v></c>'
    text = escape(str(cell.value))
    return (
        f'<c r="{reference}" s="{cell.style}" t="inlineStr">'
        f'<is><t xml:space="preserve">{text}</t></is></c>'
    )


def _row_xml(index: int, cells: list[Cell], height: float | None = None) -> str:
    attributes = f' r="{index}"'
    if height:
        attributes += f' ht="{height}" customHeight="1"'
    body = "".join(_cell_xml(f"{_column(position)}{index}", cell) for position, cell in enumerate(cells, start=1))
    return f"<row{attributes}>{body}</row>"


def _as_cell(value) -> Cell:
    if isinstance(value, Cell):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return Cell(float(value), STYLE_NUMBER)
    return Cell(value, STYLE_TEXT)


STYLES_TEMPLATE = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">\
<numFmts count="2">\
<numFmt numFmtId="164" formatCode="#,##0.##"/>\
<numFmt numFmtId="165" formatCode="0.0%"/>\
</numFmts>\
<fonts count="10">\
<font><sz val="11"/><name val="Ebrima"/></font>\
<font><b/><sz val="11"/><name val="Ebrima"/></font>\
<font><b/><sz val="15"/><color rgb="FF0B4A45"/><name val="Ebrima"/></font>\
<font><i/><sz val="10"/><color rgb="FF64748B"/><name val="Ebrima"/></font>\
<font><b/><sz val="13"/><color rgb="FFFFFFFF"/><name val="Ebrima"/></font>\
<font><b/><sz val="11"/><color rgb="__ON_TRACK_TEXT__"/><name val="Ebrima"/></font>\
<font><b/><sz val="11"/><color rgb="__AT_RISK_TEXT__"/><name val="Ebrima"/></font>\
<font><b/><sz val="11"/><color rgb="__LAGGING_TEXT__"/><name val="Ebrima"/></font>\
<font><b/><sz val="13"/><name val="Ebrima"/></font>\
<font><b/><sz val="11"/><name val="Ebrima"/></font>\
</fonts>\
<fills count="8">\
<fill><patternFill patternType="none"/></fill>\
<fill><patternFill patternType="gray125"/></fill>\
<fill><patternFill patternType="solid"><fgColor rgb="FF24462F"/><bgColor indexed="64"/></patternFill></fill>\
<fill><patternFill patternType="solid"><fgColor rgb="FF3E6B45"/><bgColor indexed="64"/></patternFill></fill>\
<fill><patternFill patternType="solid"><fgColor rgb="__ON_TRACK_FILL__"/><bgColor indexed="64"/></patternFill></fill>\
<fill><patternFill patternType="solid"><fgColor rgb="__AT_RISK_FILL__"/><bgColor indexed="64"/></patternFill></fill>\
<fill><patternFill patternType="solid"><fgColor rgb="__LAGGING_FILL__"/><bgColor indexed="64"/></patternFill></fill>\
<fill><patternFill patternType="solid"><fgColor rgb="FFF1F5F3"/><bgColor indexed="64"/></patternFill></fill>\
</fills>\
<borders count="3">\
<border><left/><right/><top/><bottom/><diagonal/></border>\
<border><left/><right/><top/><bottom style="thin"><color rgb="FFD9E2DE"/></bottom><diagonal/></border>\
<border>\
<left style="thin"><color rgb="FF000000"/></left>\
<right style="thin"><color rgb="FF000000"/></right>\
<top style="thin"><color rgb="FF000000"/></top>\
<bottom style="thin"><color rgb="FF000000"/></bottom>\
<diagonal/>\
</border>\
</borders>\
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>\
<cellXfs count="18">\
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>\
<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>\
<xf numFmtId="0" fontId="3" fillId="0" borderId="0" xfId="0" applyFont="1"/>\
<xf numFmtId="0" fontId="4" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="center" vertical="center" wrapText="1"/></xf>\
<xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="right" vertical="center"/></xf>\
<xf numFmtId="165" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="right" vertical="center"/></xf>\
<xf numFmtId="0" fontId="5" fillId="4" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="center" vertical="center"/></xf>\
<xf numFmtId="0" fontId="6" fillId="5" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="center" vertical="center"/></xf>\
<xf numFmtId="0" fontId="7" fillId="6" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="center" vertical="center"/></xf>\
<xf numFmtId="0" fontId="3" fillId="7" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="center" vertical="center"/></xf>\
<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1">\
<alignment vertical="center" wrapText="1"/></xf>\
<xf numFmtId="0" fontId="4" fillId="2" borderId="2" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="center" vertical="center" wrapText="1"/></xf>\
<xf numFmtId="0" fontId="4" fillId="3" borderId="2" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="center" vertical="center" wrapText="1"/></xf>\
<xf numFmtId="0" fontId="0" fillId="0" borderId="2" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="center" vertical="center" wrapText="1"/></xf>\
<xf numFmtId="0" fontId="0" fillId="0" borderId="2" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="center" vertical="center"/></xf>\
<xf numFmtId="0" fontId="0" fillId="0" borderId="2" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="left" vertical="top" wrapText="1"/></xf>\
<xf numFmtId="164" fontId="0" fillId="0" borderId="2" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="right" vertical="center"/></xf>\
<xf numFmtId="0" fontId="8" fillId="0" borderId="2" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="center" vertical="center" wrapText="1"/></xf>\
</cellXfs>\
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>\
</styleSheet>"""


def styles_xml(status_colors: dict | None = None) -> str:
    """The style sheet with the workspace's status colours baked in."""
    colors = {**DEFAULT_STATUS_COLORS, **(status_colors or {})}
    filled = STYLES_TEMPLATE
    for key in DEFAULT_STATUS_COLORS:
        token = key.upper()
        filled = filled.replace(f"__{token}_FILL__", _argb(colors[key]))
        filled = filled.replace(f"__{token}_TEXT__", _readable_text(colors[key]))
    return filled


def build_ethiopian_report(
    *,
    sheet_name: str,
    months: list[str],
    week_label: str = "ሳምንት",
    headers: list[str] | None = None,
    rows: list[dict],
    status_colors: dict | None = None,
) -> bytes:
    """Return the bytes of the exact 20-column Ethiopian 90-day execution template."""
    col_widths = [11, 26, 29, 31, 25, 13, 20, 11.5, 10.5, 10, 9, 13, 10.5, 12, 11, 13, 9.5, 9, 9.5, 15]

    if not headers or len(headers) < 8:
        headers = ["ተ.ቁ", "ክላስተር", "ተቋም", "ግብ", "ዝርዝር ተግባር", "መለኪያ", "እቅድ (90 ቀን)", "ምርመራ"]

    m1_title = months[0] if len(months) > 0 else "ኢላማ ጥቅምት (ወር)"
    m2_title = months[1] if len(months) > 1 else "ኢላማ  ህዳር"
    m3_title = months[2] if len(months) > 2 else "ኢላማ ታህሳስ "

    sheet_rows: list[str] = []
    merges = [
        "A1:A2", "B1:B2", "C1:C2", "D1:D2", "E1:E2", "F1:F2", "G1:G2",
        "H1:K1", "L1:O1", "P1:S1", "T1:T2"
    ]

    # Row 1: Primary header
    r1_cells = [
        Cell(headers[0], STYLE_ETH_HEADER_DARK),
        Cell(headers[1], STYLE_ETH_HEADER_DARK),
        Cell(headers[2], STYLE_ETH_HEADER_DARK),
        Cell(headers[3], STYLE_ETH_HEADER_DARK),
        Cell(headers[4], STYLE_ETH_HEADER_DARK),
        Cell(headers[5], STYLE_ETH_HEADER_DARK),
        Cell(headers[6], STYLE_ETH_HEADER_DARK),
        Cell(m1_title, STYLE_ETH_HEADER_MED),
        Cell("", STYLE_ETH_HEADER_MED),
        Cell("", STYLE_ETH_HEADER_MED),
        Cell("", STYLE_ETH_HEADER_MED),
        Cell(m2_title, STYLE_ETH_HEADER_MED),
        Cell("", STYLE_ETH_HEADER_MED),
        Cell("", STYLE_ETH_HEADER_MED),
        Cell("", STYLE_ETH_HEADER_MED),
        Cell(m3_title, STYLE_ETH_HEADER_MED),
        Cell("", STYLE_ETH_HEADER_MED),
        Cell("", STYLE_ETH_HEADER_MED),
        Cell("", STYLE_ETH_HEADER_MED),
        Cell(headers[7], STYLE_ETH_HEADER_DARK),
    ]
    sheet_rows.append(_row_xml(1, r1_cells, height=57))

    # Row 2: Subheader (weekly columns)
    r2_cells = [
        Cell("", STYLE_ETH_HEADER_DARK),
        Cell("", STYLE_ETH_HEADER_DARK),
        Cell("", STYLE_ETH_HEADER_DARK),
        Cell("", STYLE_ETH_HEADER_DARK),
        Cell("", STYLE_ETH_HEADER_DARK),
        Cell("", STYLE_ETH_HEADER_DARK),
        Cell("", STYLE_ETH_HEADER_DARK),
        Cell(f"{week_label} 1", STYLE_ETH_SUBHEADER),
        Cell(f"{week_label} 2", STYLE_ETH_SUBHEADER),
        Cell(f"{week_label} 3", STYLE_ETH_SUBHEADER),
        Cell(f"{week_label} 4", STYLE_ETH_SUBHEADER),
        Cell(f"{week_label} 1", STYLE_ETH_SUBHEADER),
        Cell(f"{week_label} 2", STYLE_ETH_SUBHEADER),
        Cell(f"{week_label} 3", STYLE_ETH_SUBHEADER),
        Cell(f"{week_label} 4", STYLE_ETH_SUBHEADER),
        Cell(f"{week_label} 1", STYLE_ETH_SUBHEADER),
        Cell(f"{week_label} 2", STYLE_ETH_SUBHEADER),
        Cell(f"{week_label} 3", STYLE_ETH_SUBHEADER),
        Cell(f"{week_label} 4", STYLE_ETH_SUBHEADER),
        Cell("", STYLE_ETH_HEADER_DARK),
    ]
    sheet_rows.append(_row_xml(2, r2_cells, height=20))

    # Compute data merges starting at row 3
    start_row = 3
    n = len(rows)

    # Pre-calculate merge ranges
    cluster_merges: set[int] = set()
    office_merges: set[int] = set()
    goal_merges: set[int] = set()

    # Cluster merges (A & B)
    c_start = 0
    for i in range(1, n + 1):
        if i == n or rows[i].get("cluster_id") != rows[c_start].get("cluster_id"):
            if i - 1 > c_start:
                merges.append(f"A{start_row + c_start}:A{start_row + i - 1}")
                merges.append(f"B{start_row + c_start}:B{start_row + i - 1}")
                for blank_r in range(c_start + 1, i):
                    cluster_merges.add(blank_r)
            c_start = i

    # Office merges (C)
    o_start = 0
    for i in range(1, n + 1):
        if i == n or rows[i].get("cluster_id") != rows[o_start].get("cluster_id") or rows[i].get("office_id") != rows[o_start].get("office_id"):
            if i - 1 > o_start:
                merges.append(f"C{start_row + o_start}:C{start_row + i - 1}")
                for blank_r in range(o_start + 1, i):
                    office_merges.add(blank_r)
            o_start = i

    # Goal merges (D)
    g_start = 0
    for i in range(1, n + 1):
        if i == n or rows[i].get("office_id") != rows[g_start].get("office_id") or rows[i].get("goal_id") != rows[g_start].get("goal_id"):
            if i - 1 > g_start:
                merges.append(f"D{start_row + g_start}:D{start_row + i - 1}")
                for blank_r in range(g_start + 1, i):
                    goal_merges.add(blank_r)
            g_start = i

    # Data rows
    for offset, item in enumerate(rows):
        r_num = start_row + offset
        c_no_val = "" if offset in cluster_merges else item.get("cluster_no", "")
        c_name_val = "" if offset in cluster_merges else item.get("cluster", "")
        off_val = "" if offset in office_merges else item.get("office", "")
        goal_val = "" if offset in goal_merges else item.get("goal", "")

        target_val = item.get("target")
        target_cell = Cell(target_val if target_val is not None else "", STYLE_ETH_DATA_NUM)

        week_values = item.get("weeks", [])
        week_cells = []
        for w_idx in range(12):
            w_val = week_values[w_idx] if w_idx < len(week_values) else None
            if w_val is not None and w_val != "":
                week_cells.append(Cell(float(w_val), STYLE_ETH_DATA_NUM))
            else:
                week_cells.append(Cell("", STYLE_ETH_DATA_NUM))

        row_cells = [
            Cell(c_no_val, STYLE_ETH_DATA_CENTER),
            Cell(c_name_val, STYLE_ETH_DATA_CLUSTER),
            Cell(off_val, STYLE_ETH_DATA_LEFT),
            Cell(goal_val, STYLE_ETH_DATA_LEFT),
            Cell(item.get("action", ""), STYLE_ETH_DATA_LEFT),
            Cell(item.get("unit", ""), STYLE_ETH_DATA_CENTER),
            target_cell,
            *week_cells,
            Cell(item.get("remark", ""), STYLE_ETH_DATA_LEFT),
        ]
        sheet_rows.append(_row_xml(r_num, row_cells, height=24))

    last_row = max(start_row + len(rows) - 1, 2)
    widths = "".join(
        f'<col min="{index}" max="{index}" width="{width}" customWidth="1"/>'
        for index, width in enumerate(col_widths, start=1)
    )

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="A1:T{last_row}"/>'
        '<sheetViews><sheetView tabSelected="1" workbookViewId="0">'
        '<pane ySplit="2" topLeftCell="A3" activePane="bottomLeft" state="frozen"/>'
        '<selection pane="bottomLeft" activeCell="A3" sqref="A3"/>'
        '</sheetView></sheetViews>'
        '<sheetFormatPr defaultRowHeight="18"/>'
        f'<cols>{widths}</cols>'
        f'<sheetData>{"".join(sheet_rows)}</sheetData>'
        f'<autoFilter ref="A2:T{last_row}"/>'
        f'<mergeCells count="{len(merges)}">'
        + "".join(f'<mergeCell ref="{ref}"/>' for ref in merges)
        + "</mergeCells>"
        '<pageMargins left="0.4" right="0.4" top="0.5" bottom="0.5" header="0.3" footer="0.3"/>'
        "</worksheet>"
    )

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{escape(_clean_sheet_name(sheet_name))}" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )

    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )

    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook_xml)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/styles.xml", styles_xml(status_colors))
        archive.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buffer.getvalue()


def build_report(
    *,
    sheet_name: str,
    title: str,
    meta: list[str],
    header: list[str],
    columns: list[float],
    rows: list[list],
    subheader: list[str] | None = None,
    status_colors: dict | None = None,
) -> bytes:
    """Return the bytes of a one-sheet workbook."""
    column_count = len(header)
    last_column = _column(column_count)

    title_row = 1
    meta_rows = len(meta)
    spacer_row = title_row + meta_rows + 1
    header_row = spacer_row + 1
    subheader_row = header_row + 1 if subheader else None
    first_data_row = (subheader_row or header_row) + 1
    freeze_rows = (subheader_row or header_row)

    sheet_rows: list[str] = []
    if column_count:
        title_cells = [Cell(title, STYLE_TITLE)] + [Cell("", STYLE_TITLE)] * (column_count - 1)
        sheet_rows.append(_row_xml(title_row, title_cells, height=26))
        for offset, line in enumerate(meta):
            index = title_row + 1 + offset
            cells = [Cell(line, STYLE_META)] + [Cell("", STYLE_META)] * (column_count - 1)
            sheet_rows.append(_row_xml(index, cells, height=16))
        sheet_rows.append(_row_xml(spacer_row, [Cell("")] * column_count, height=8))
        sheet_rows.append(_row_xml(header_row, [Cell(label, STYLE_HEADER) for label in header], height=30))
        if subheader and subheader_row:
            sheet_rows.append(
                _row_xml(subheader_row, [Cell(label, STYLE_SUBHEADER) for label in subheader], height=20)
            )
        for offset, values in enumerate(rows):
            cells = [_as_cell(value) for value in values]
            cells += [Cell("")] * (column_count - len(cells))
            sheet_rows.append(_row_xml(first_data_row + offset, cells, height=19))

    last_row = max(first_data_row + len(rows) - 1, header_row)
    merges = [f"A{title_row}:{last_column}{title_row}"]
    merges += [f"A{title_row + 1 + offset}:{last_column}{title_row + 1 + offset}" for offset in range(meta_rows)]

    widths = "".join(
        f'<col min="{index}" max="{index}" width="{width}" customWidth="1"/>'
        for index, width in enumerate(columns, start=1)
    )

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="A1:{last_column}{last_row}"/>'
        '<sheetViews><sheetView tabSelected="1" workbookViewId="0">'
        f'<pane ySplit="{freeze_rows}" topLeftCell="A{first_data_row}" activePane="bottomLeft" state="frozen"/>'
        f'<selection pane="bottomLeft" activeCell="A{first_data_row}" sqref="A{first_data_row}"/>'
        "</sheetView></sheetViews>"
        '<sheetFormatPr defaultRowHeight="18"/>'
        f"<cols>{widths}</cols>"
        f"<sheetData>{''.join(sheet_rows)}</sheetData>"
        f'<autoFilter ref="A{header_row}:{last_column}{last_row}"/>'
        f'<mergeCells count="{len(merges)}">'
        + "".join(f'<mergeCell ref="{ref}"/>' for ref in merges)
        + "</mergeCells>"
        '<pageMargins left="0.4" right="0.4" top="0.5" bottom="0.5" header="0.3" footer="0.3"/>'
        "</worksheet>"
    )

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{escape(_clean_sheet_name(sheet_name))}" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )

    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )

    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook_xml)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/styles.xml", styles_xml(status_colors))
        archive.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buffer.getvalue()


def build_historical_template(*, year: int, quarter: int, import_type: str) -> bytes:
    """Build a formatted historical-import workbook without third-party packages."""

    identity = [
        "No / ተ.ቁ",
        "Cluster / ክላስተር",
        "Office / ተቋም",
        "Goal / ግብ",
        "Objective / ዓላማ",
        "Action / ተግባር",
        "Unit / መለኪያ",
    ]
    headers = list(identity)
    if import_type in ("plan", "combined"):
        headers.extend(["Plan Target / ዒላማ"])
        headers.extend(f"Plan W{week} / የታቀደ ሳምንት {week}" for week in range(1, 13))
    if import_type in ("report", "combined"):
        headers.extend(f"Actual W{week} / አፈጻጸም {week}" for week in range(1, 13))
    headers.extend(["Remarks / ማስታወሻ", "Tags / መለያዎች"])
    columns = [7, 22, 24, 28, 28, 32, 12]
    if import_type in ("plan", "combined"):
        columns.extend([14] + [12] * 12)
    if import_type in ("report", "combined"):
        columns.extend([12] * 12)
    columns.extend([24, 22])
    return build_report(
        sheet_name=f"{year}-Q{quarter}-{import_type}",
        title=f"Historical Quarter Import · {year} Q{quarter} · {import_type.title()}",
        meta=[
            "Enter one action per row. Leave irrelevant fields blank for the selected import type.",
            "Weekly plan values must sum to Plan Target. Actuals are imported as approved historical records.",
        ],
        header=headers,
        columns=columns,
        rows=[[""] * len(headers)],
    )
