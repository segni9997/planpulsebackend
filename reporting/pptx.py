"""Pure-Python PowerPoint (.pptx) executive report builder with charts, progress bars, and Amharic support."""

from __future__ import annotations

import re
from io import BytesIO
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

EMU_PER_INCH = 914400
SLIDE_W = 12192000  # 13.333 in (16:9)
SLIDE_H = 6858000   # 7.5 in

EMERALD_DARK = "14493F"
EMERALD_MID = "24462F"
TEAL_GREEN = "0F766E"
AMBER_WARN = "D98B2B"
RED_ALERT = "C9453A"
GOLD_1ST = "D97706"
GOLD_BG = "FEF3C7"
RED_BG = "FEE2E2"
GREEN_BG = "DCFCE7"
AMBER_BG = "FEF9C3"
SURFACE_LIGHT = "F5F8F7"
SLATE_TEXT = "1F2A26"
MUTED_TEXT = "52655E"
BORDER_GRAY = "CBD5E1"
TRACK_GRAY = "E2E8F0"
WHITE = "FFFFFF"


def _in(inches: float) -> int:
    return int(round(inches * EMU_PER_INCH))


def _hex(color: str | None, fallback: str = EMERALD_DARK) -> str:
    val = str(color or "").strip().lstrip("#")
    return val.upper() if re.fullmatch(r"[0-9a-fA-F]{6}", val) else fallback


def _fmt_num(val: float | int | None) -> str:
    if val is None:
        return "0"
    v = float(val)
    if abs(v) >= 1_000_000:
        return f"{v / 1_000_000:,.2f}M"
    if abs(v - round(v)) < 0.05:
        return f"{int(round(v)):,}"
    return f"{v:,.1f}"


def _band_color(pct: float, status_colors: dict[str, str]) -> str:
    if pct >= 90:
        return _hex(status_colors.get("on_track"), TEAL_GREEN)
    if pct >= 75:
        return _hex(status_colors.get("at_risk"), AMBER_WARN)
    return _hex(status_colors.get("lagging"), RED_ALERT)


def _band_label(pct: float, lang: str) -> str:
    if lang == "am":
        if pct >= 90:
            return "በትርፍ ጊዜ (አረንጓዴ)"
        if pct >= 75:
            return "አደጋ ላይ (ቢጫ)"
        return "ወደኋላ (ቀይ)"
    if pct >= 90:
        return "On Track (Green)"
    if pct >= 75:
        return "At Risk (Yellow)"
    return "Lagging (Red)"


class _SlideBuilder:
    """Helper to compose DrawingML shapes and tables on a single 16:9 slide."""

    def __init__(self, slide_num: int):
        self.slide_num = slide_num
        self._sp_id = 2
        self._elements: list[str] = []

    def _next_id(self) -> int:
        sid = self._sp_id
        self._sp_id += 1
        return sid

    def rect(
        self,
        x_in: float,
        y_in: float,
        w_in: float,
        h_in: float,
        *,
        fill: str | None = None,
        line: str | None = None,
        line_pt: float = 0.75,
        rounded: bool = False,
        text: str = "",
        font_pt: int = 11,
        bold: bool = False,
        color: str = SLATE_TEXT,
        align: str = "l",
        valign: str = "ctr",
        pad_lr_in: float = 0.08,
        pad_tb_in: float = 0.04,
    ) -> None:
        sid = self._next_id()
        prst = "roundRect" if rounded else "rect"
        adj = '<a:avLst><a:gd name="adj" fmla="val 6000"/></a:avLst>' if rounded else "<a:avLst/>"
        fill_xml = f'<a:solidFill><a:srgbClr val="{_hex(fill)}"/></a:solidFill>' if fill else "<a:noFill/>"
        line_w = int(round(line_pt * 12700))
        line_xml = (
            f'<a:ln w="{line_w}"><a:solidFill><a:srgbClr val="{_hex(line)}"/></a:solidFill></a:ln>'
            if line
            else "<a:ln><a:noFill/></a:ln>"
        )
        pad_lr = _in(pad_lr_in)
        pad_tb = _in(pad_tb_in)
        b_attr = ' b="1"' if bold else ""
        sz = font_pt * 100
        paragraphs = []
        for ln in (text or "").split("\n"):
            paragraphs.append(
                f'<a:p><a:pPr algn="{align}"/>'
                f'<a:r><a:rPr lang="am-ET" sz="{sz}"{b_attr} dirty="0">'
                f'<a:solidFill><a:srgbClr val="{_hex(color)}"/></a:solidFill>'
                f'<a:latin typeface="Ebrima"/><a:ea typeface="Ebrima"/><a:cs typeface="Ebrima"/>'
                f'</a:rPr><a:t>{escape(ln)}</a:t></a:r></a:p>'
            )
        if not paragraphs:
            paragraphs.append("<a:p><a:endParaRPr/></a:p>")

        self._elements.append(
            f'<p:sp>'
            f'<p:nvSpPr><p:cNvPr id="{sid}" name="Shape {sid}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr>'
            f'<a:xfrm><a:off x="{_in(x_in)}" y="{_in(y_in)}"/><a:ext cx="{_in(w_in)}" cy="{_in(h_in)}"/></a:xfrm>'
            f'<a:prstGeom prst="{prst}">{adj}</a:prstGeom>'
            f'{fill_xml}{line_xml}'
            f'</p:spPr>'
            f'<p:txBody><a:bodyPr wrap="square" anchor="{valign}" lIns="{pad_lr}" rIns="{pad_lr}" tIns="{pad_tb}" bIns="{pad_tb}"/>'
            f'<a:lstStyle/>{"".join(paragraphs)}</p:txBody>'
            f'</p:sp>'
        )

    def header_footer(self, title: str, subtitle: str, footer_left: str) -> None:
        self.rect(0, 0, 13.333, 0.85, fill=EMERALD_DARK)
        self.rect(0, 0.85, 13.333, 0.04, fill=AMBER_WARN)
        self.rect(0.45, 0.12, 10.5, 0.40, text=title, font_pt=18, bold=True, color=WHITE, align="l")
        if subtitle:
            self.rect(0.45, 0.50, 10.5, 0.28, text=subtitle, font_pt=10, color="D1FAE5", align="l")
        self.rect(11.3, 0.22, 1.6, 0.36, rounded=True, fill=EMERALD_MID, text=f"#{self.slide_num}", font_pt=10, bold=True, color=WHITE, align="ctr")
        # Footer
        self.rect(0.45, 7.12, 9.5, 0.28, text=footer_left, font_pt=8, color=MUTED_TEXT, align="l")
        self.rect(10.5, 7.12, 2.38, 0.28, text=f"{self.slide_num}", font_pt=8, bold=True, color=MUTED_TEXT, align="r")

    def kpi_card(self, x: float, y: float, w: float, h: float, label: str, value: str, sub: str = "", accent: str = TEAL_GREEN) -> None:
        self.rect(x, y, w, h, rounded=True, fill=SURFACE_LIGHT, line=BORDER_GRAY)
        self.rect(x, y, 0.08, h, fill=accent)
        self.rect(x + 0.16, y + 0.10, w - 0.24, 0.28, text=label, font_pt=9, bold=True, color=MUTED_TEXT, align="l")
        self.rect(x + 0.16, y + 0.36, w - 0.24, 0.46, text=value, font_pt=20, bold=True, color=EMERALD_DARK, align="l")
        if sub:
            self.rect(x + 0.16, y + 0.82, w - 0.24, 0.24, text=sub, font_pt=8, color=accent, bold=True, align="l")

    def progress_bar(self, x: float, y: float, w: float, h: float, pct_val: float, color: str, show_label: bool = True) -> None:
        bar_w = w - 0.62 if show_label else w
        clamped = max(0.0, min(float(pct_val), 100.0))
        fill_w = max(0.04, bar_w * (clamped / 100.0)) if clamped > 0 else 0.0
        self.rect(x, y, bar_w, h, rounded=True, fill=TRACK_GRAY)
        if fill_w > 0:
            self.rect(x, y, fill_w, h, rounded=True, fill=color)
        if show_label:
            self.rect(x + bar_w + 0.06, y - 0.04, 0.56, h + 0.08, text=f"{pct_val:.1f}%", font_pt=9, bold=True, color=color, align="r")

    def horizontal_bar_chart(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        title: str,
        items: list[dict],
        status_colors: dict[str, str],
    ) -> None:
        """Draw a clean 0-100% horizontal bar chart with 75%/90% threshold lines."""
        self.rect(x, y, w, h, rounded=True, fill=WHITE, line=BORDER_GRAY)
        self.rect(x + 0.16, y + 0.10, w - 0.32, 0.32, text=title, font_pt=11, bold=True, color=EMERALD_DARK)

        subset = items[:10]
        if not subset:
            return

        label_w = 2.05
        pct_w = 0.65
        plot_x = x + 0.18 + label_w
        plot_w = w - 0.36 - label_w - pct_w
        plot_y = y + 0.52
        plot_h = h - 0.92

        # Gridlines at 0%, 50%, 75%, 90%, 100%
        for tick in (0, 50, 75, 90, 100):
            gx = plot_x + (tick / 100.0) * plot_w
            line_col = AMBER_WARN if tick == 75 else (TEAL_GREEN if tick == 90 else "E2E8F0")
            self.rect(gx, plot_y, 0.015, plot_h, fill=line_col)
            self.rect(gx - 0.22, plot_y + plot_h + 0.03, 0.44, 0.22, text=f"{tick}%", font_pt=7, bold=(tick in (75, 90)), color=MUTED_TEXT, align="ctr", pad_lr_in=0.01)

        row_h = plot_h / len(subset)
        bar_h = min(0.24, row_h * 0.56)
        for idx, it in enumerate(subset):
            ry = plot_y + idx * row_h
            lbl = str(it.get("label") or "")[:24]
            pct_v = float(it.get("achievement_pct") or 0.0)
            clamped = max(0.0, min(pct_v, 100.0))
            col = _band_color(pct_v, status_colors)
            self.rect(x + 0.14, ry, label_w, row_h, text=lbl, font_pt=8, bold=True, color=SLATE_TEXT, align="r", pad_lr_in=0.04)
            by = ry + (row_h - bar_h) / 2.0
            self.rect(plot_x, by, plot_w, bar_h, rounded=True, fill=TRACK_GRAY)
            if clamped > 0:
                self.rect(plot_x, by, max(0.06, plot_w * (clamped / 100.0)), bar_h, rounded=True, fill=col)
            self.rect(plot_x + plot_w + 0.04, ry, pct_w, row_h, text=f"{pct_v:.1f}%", font_pt=8, bold=True, color=col, align="r", pad_lr_in=0.02)

    def bar_chart(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        title: str,
        items: list[dict],
        *,
        planned_label: str,
        actual_label: str,
    ) -> None:
        self.rect(x, y, w, h, rounded=True, fill=WHITE, line=BORDER_GRAY)
        self.rect(x + 0.16, y + 0.10, w - 2.6, 0.30, text=title, font_pt=11, bold=True, color=EMERALD_DARK)
        # Legend
        self.rect(x + w - 2.3, y + 0.16, 0.16, 0.16, fill="94A3B8")
        self.rect(x + w - 2.1, y + 0.12, 0.90, 0.24, text=planned_label, font_pt=8, color=MUTED_TEXT)
        self.rect(x + w - 1.15, y + 0.16, 0.16, 0.16, fill=TEAL_GREEN)
        self.rect(x + w - 0.95, y + 0.12, 0.85, 0.24, text=actual_label, font_pt=8, color=TEAL_GREEN, bold=True)

        subset = items[:12]
        if not subset:
            return
        max_v = max([max(float(i.get("planned", 0)), float(i.get("actual", 0))) for i in subset] + [1.0])
        y_axis_w = 0.62
        plot_x = x + 0.16 + y_axis_w
        plot_y = y + 0.58
        plot_w = w - 0.34 - y_axis_w
        plot_h = h - 1.25

        # Horizontal gridlines & Y-axis ticks (0, 50%, 100%)
        for frac in (0.0, 0.5, 1.0):
            gy = plot_y + plot_h * (1.0 - frac)
            self.rect(plot_x, gy, plot_w, 0.015, fill=BORDER_GRAY if frac == 0.0 else "E2E8F0")
            self.rect(x + 0.10, gy - 0.12, y_axis_w, 0.24, text=_fmt_num(max_v * frac), font_pt=7, color=MUTED_TEXT, align="r", pad_lr_in=0.03)

        grp_w = plot_w / len(subset)
        bw = min(0.18, grp_w * 0.34)
        for idx, it in enumerate(subset):
            cx = plot_x + idx * grp_w + grp_w / 2.0
            p_val = float(it.get("planned", 0))
            a_val = float(it.get("actual", 0))
            ph = max(0.04, (p_val / max_v) * plot_h) if p_val > 0 else 0.0
            ah = max(0.04, (a_val / max_v) * plot_h) if a_val > 0 else 0.0
            if ph > 0:
                self.rect(cx - bw - 0.015, plot_y + plot_h - ph, bw, ph, fill="94A3B8")
            if ah > 0:
                self.rect(cx + 0.015, plot_y + plot_h - ah, bw, ah, fill=TEAL_GREEN)
            lbl = str(it.get("label") or it.get("name_am") or it.get("name") or "")[:8]
            self.rect(cx - grp_w / 2.0, plot_y + plot_h + 0.04, grp_w, 0.24, text=lbl, font_pt=7, color=SLATE_TEXT, align="ctr", pad_lr_in=0.01)
            pct_v = float(it.get("achievement_pct", 0))
            self.rect(cx - grp_w / 2.0, plot_y + plot_h + 0.28, grp_w, 0.22, text=f"{pct_v:.0f}%", font_pt=7, bold=True, color=TEAL_GREEN, align="ctr", pad_lr_in=0.01)

    def table(
        self,
        x: float,
        y: float,
        w: float,
        col_ratios: list[float],
        headers: list[str],
        rows_data: list[list[dict]],
        *,
        row_h_in: float = 0.34,
        font_pt: int = 9,
    ) -> None:
        sid = self._next_id()
        total_r = sum(col_ratios) or 1.0
        col_widths = [int(round(_in(w) * (r / total_r))) for r in col_ratios]
        grid_xml = "".join(f'<a:gridCol w="{cw}"/>' for cw in col_widths)
        total_h_in = row_h_in * (len(rows_data) + 1)

        def make_cell(text: str, fill: str, color: str, bold: bool, align: str) -> str:
            b_attr = ' b="1"' if bold else ""
            sz = font_pt * 100
            border = (
                f'<a:lnL w="6350"><a:solidFill><a:srgbClr val="{BORDER_GRAY}"/></a:solidFill></a:lnL>'
                f'<a:lnR w="6350"><a:solidFill><a:srgbClr val="{BORDER_GRAY}"/></a:solidFill></a:lnR>'
                f'<a:lnT w="6350"><a:solidFill><a:srgbClr val="{BORDER_GRAY}"/></a:solidFill></a:lnT>'
                f'<a:lnB w="6350"><a:solidFill><a:srgbClr val="{BORDER_GRAY}"/></a:solidFill></a:lnB>'
            )
            return (
                f'<a:tc>'
                f'<a:txBody><a:bodyPr wrap="square" anchor="ctr"/><a:lstStyle/>'
                f'<a:p><a:pPr algn="{align}"/>'
                f'<a:r><a:rPr lang="am-ET" sz="{sz}"{b_attr} dirty="0">'
                f'<a:solidFill><a:srgbClr val="{_hex(color)}"/></a:solidFill>'
                f'<a:latin typeface="Ebrima"/><a:ea typeface="Ebrima"/><a:cs typeface="Ebrima"/>'
                f'</a:rPr><a:t>{escape(str(text))}</a:t></a:r></a:p></a:txBody>'
                f'<a:tcPr anchor="ctr" marL="76200" marR="76200" marT="36000" marB="36000">'
                f'{border}<a:solidFill><a:srgbClr val="{_hex(fill)}"/></a:solidFill>'
                f'</a:tcPr>'
                f'</a:tc>'
            )

        trs = []
        hdr_cells = "".join(make_cell(h, EMERALD_DARK, WHITE, True, "ctr") for h in headers)
        trs.append(f'<a:tr h="{_in(row_h_in)}">{hdr_cells}</a:tr>')

        for r_idx, row in enumerate(rows_data):
            default_bg = WHITE if r_idx % 2 == 0 else "F8FAFC"
            cells = []
            for cell in row:
                cells.append(
                    make_cell(
                        cell.get("text", ""),
                        cell.get("fill") or default_bg,
                        cell.get("color") or SLATE_TEXT,
                        bool(cell.get("bold", False)),
                        cell.get("align", "l"),
                    )
                )
            trs.append(f'<a:tr h="{_in(row_h_in)}">{"".join(cells)}</a:tr>')

        self._elements.append(
            f'<p:graphicFrame>'
            f'<p:nvGraphicFramePr><p:cNvPr id="{sid}" name="Table {sid}"/><p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
            f'<p:xfrm><a:off x="{_in(x)}" y="{_in(y)}"/><a:ext cx="{_in(w)}" cy="{_in(total_h_in)}"/></p:xfrm>'
            f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
            f'<a:tbl><a:tblPr firstRow="1" bandRow="1"/><a:tblGrid>{grid_xml}</a:tblGrid>{"".join(trs)}</a:tbl>'
            f'</a:graphicData></a:graphic>'
            f'</p:graphicFrame>'
        )

    def to_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            '<p:cSld><p:spTree>'
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            f'{"".join(self._elements)}'
            '</p:spTree></p:cSld>'
            '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
            '</p:sld>'
        )


def build_executive_pptx_report(
    *,
    analytics: dict,
    doc_title: str,
    doc_subtitle: str,
    period_str: str,
    gen_str: str,
    status_colors: dict[str, str],
    lang: str = "am",
    subcity_name: str = "",
) -> bytes:
    """Build a multi-slide 16:9 PowerPoint (.pptx) executive performance presentation."""
    is_am = lang == "am"
    summary = analytics.get("summary") or {}
    clusters = analytics.get("clusters") or []
    offices = analytics.get("offices") or []
    woredas = analytics.get("woredas") or []
    trend = analytics.get("trend") or []
    ai = analytics.get("ai_insights") or {}
    quarter = analytics.get("quarter") or {}

    overall_pct = float(summary.get("achievement_pct") or 0.0)
    total_planned = float(summary.get("total_planned") or 0.0)
    total_actual = float(summary.get("total_actual") or 0.0)
    total_actions = int(summary.get("total_activities") or 0)
    status_counts = summary.get("status_counts") or {}
    footer_lbl = f"{subcity_name or doc_title}  |  {period_str}"

    slides: list[_SlideBuilder] = []

    def new_slide() -> _SlideBuilder:
        s = _SlideBuilder(len(slides) + 1)
        slides.append(s)
        return s

    # 1. Cover Slide
    s1 = new_slide()
    s1.rect(0, 0, 13.333, 7.5, fill=EMERALD_DARK)
    s1.rect(0, 0, 0.35, 7.5, fill=AMBER_WARN)
    s1.rect(0.95, 1.15, 11.4, 0.5, text=subcity_name or ("አዲስ ከተማ ክፍለ ከተማ አስተዳደር" if is_am else "Sub-City Administration"), font_pt=18, bold=True, color="A7F3D0")
    s1.rect(0.95, 1.85, 11.4, 1.5, text=doc_title, font_pt=32, bold=True, color=WHITE)
    s1.rect(0.95, 3.45, 11.4, 0.75, text=doc_subtitle, font_pt=18, color="E2E8F0")
    s1.rect(0.95, 4.55, 5.2, 0.55, rounded=True, fill=EMERALD_MID, line=AMBER_WARN, text=period_str, font_pt=13, bold=True, color=WHITE, align="ctr")
    s1.rect(6.40, 4.55, 3.4, 0.55, rounded=True, fill=TEAL_GREEN, text=f"{'አጠቃላይ አፈጻጸም፡' if is_am else 'Overall:'} {overall_pct:.1f}%", font_pt=14, bold=True, color=WHITE, align="ctr")
    s1.rect(0.95, 6.45, 11.4, 0.45, text=f"{gen_str}   |   {'አዲስ አበባ' if is_am else 'Addis Ababa'}", font_pt=11, color="CBD5E1")

    # 2. Table of Contents & Executive Introduction
    s2 = new_slide()
    s2.header_footer(
        "ይዘት እና መግቢያ" if is_am else "Table of Contents & Executive Framing",
        period_str,
        footer_lbl,
    )
    toc_items = (
        [
            "1. የአፈጻጸም ማጠቃለያ እና የምዘና መስፈርቶች (KPIs & Grading Rules)",
            "2. የክላስተር ንጽጽር፣ ግራፎች እና የሳምንታዊ አዝማሚያ ትንተና",
            "3. የክላስተሮች እና የጽ/ቤቶች ዝርዝር አፈጻጸም (Top-Down Governance)",
            "4. የወረዳዎች አፈጻጸም ማትሪክስ እና ደረጃ (Woreda-by-Woreda Matrix)",
            "5. ዋና ዋና ግኝቶች፣ ክፍተቶች እና የማስተካከያ እርምጃዎች",
        ]
        if is_am
        else [
            "1. Executive KPI Dashboard & Grading Rules",
            "2. Cluster Comparison, Charts & Weekly Execution Pace",
            "3. Cluster & Sub-Sector / Office Deep-Dives",
            "4. Woreda-by-Woreda Scorecard & Ranking Matrix",
            "5. AI Insights, Bottlenecks & Corrective Actions",
        ]
    )
    s2.rect(0.50, 1.15, 5.9, 5.65, rounded=True, fill=SURFACE_LIGHT, line=BORDER_GRAY)
    s2.rect(0.75, 1.32, 5.4, 0.40, text="ይዘት (Table of Contents)" if is_am else "Table of Contents", font_pt=15, bold=True, color=EMERALD_DARK)
    for idx, item in enumerate(toc_items):
        s2.rect(0.75, 1.88 + idx * 0.85, 5.4, 0.68, rounded=True, fill=WHITE, line=BORDER_GRAY, text=item, font_pt=11, bold=True, color=SLATE_TEXT)

    intro_text = (
        "ይህ ሪፖርት የ90 ቀናት ዕቅድ አፈጻጸምን ከክፍለ ከተማ እስከ ወረዳ ድረስ በ7/24 የስራ ባህል፣ በህብረተሰብ ተሳትፎ እና በሀብት ቁጠባ መርህ የተመዘገበውን ውጤት በቁጥርና በደረጃ ያቀርባል።\n\n"
        f"• የሪፖርት ዑደት፡ {quarter.get('label', '')} ({quarter.get('reported_weeks', 0)}/{quarter.get('total_weeks', 12)} ሳምንታት)\n"
        f"• የተካተቱ ክላስተሮች፡ {len(clusters)} | ጽ/ቤቶች፡ {len(offices)} | ወረዳዎች፡ {len(woredas)}\n"
        f"• ጠቅላላ ተግባራት፡ {total_actions} (አፈጻጸም፡ {overall_pct:.1f}%)"
        if is_am
        else f"Top-down 90-day governance report tracking Sub-City, Cluster, Office, and Woreda execution.\n\n"
        f"• Cycle: {quarter.get('label', '')} ({quarter.get('reported_weeks', 0)}/{quarter.get('total_weeks', 12)} weeks)\n"
        f"• Scope: {len(clusters)} Clusters | {len(offices)} Offices | {len(woredas)} Woredas\n"
        f"• Total Activities: {total_actions} (Overall: {overall_pct:.1f}%)"
    )
    s2.rect(6.65, 1.15, 6.18, 5.65, rounded=True, fill=WHITE, line=TEAL_GREEN, line_pt=1.2)
    s2.rect(6.90, 1.32, 5.7, 0.40, text="መግቢያ (Executive Framing)" if is_am else "Executive Framing", font_pt=15, bold=True, color=EMERALD_DARK)
    s2.rect(6.90, 1.88, 5.7, 4.60, text=intro_text, font_pt=12, color=SLATE_TEXT, valign="t")

    # 3. Executive KPI Dashboard & Evaluation Rules
    s3 = new_slide()
    s3.header_footer(
        "አጠቃላይ የአፈጻጸም ዳሽቦርድ እና የምዘና ህጎች" if is_am else "Sub-City KPI Dashboard & Evaluation Rules",
        period_str,
        footer_lbl,
    )
    s3.kpi_card(0.50, 1.15, 2.95, 1.25, "ጠቅላላ ዕቅድ" if is_am else "Total Planned", _fmt_num(total_planned), f"{total_actions} {'ተግባራት' if is_am else 'actions'}", EMERALD_DARK)
    s3.kpi_card(3.62, 1.15, 2.95, 1.25, "የተመዘገበ ክንውን" if is_am else "Recorded Actual", _fmt_num(total_actual), f"{'ክፍተት' if is_am else 'Gap'}: {_fmt_num(summary.get('gap', 0))}", TEAL_GREEN)
    s3.kpi_card(6.74, 1.15, 2.95, 1.25, "አጠቃላይ አፈጻጸም" if is_am else "Achievement %", f"{overall_pct:.1f}%", _band_label(overall_pct, lang), _band_color(overall_pct, status_colors))
    s3.kpi_card(9.86, 1.15, 2.97, 1.25, "የተግባራት ሁኔታ" if is_am else "Status Breakdown", f"{status_counts.get('on_track', 0)} / {status_counts.get('at_risk', 0)} / {status_counts.get('lagging', 0)}", "አረንጓዴ / ቢጫ / ቀይ" if is_am else "Green / Yellow / Red", AMBER_WARN)

    # Progress bar for overall achievement
    s3.rect(0.50, 2.65, 12.33, 0.90, rounded=True, fill=WHITE, line=BORDER_GRAY)
    s3.rect(0.75, 2.75, 4.5, 0.30, text="አጠቃላይ የ90-ቀን የግብ ስኬት" if is_am else "Overall 90-Day Goal Progress", font_pt=11, bold=True, color=EMERALD_DARK)
    s3.progress_bar(0.75, 3.12, 11.8, 0.24, overall_pct, _band_color(overall_pct, status_colors))

    # Evaluation Rules Box
    s3.rect(0.50, 3.80, 12.33, 3.05, rounded=True, fill=SURFACE_LIGHT, line=BORDER_GRAY)
    s3.rect(0.75, 3.95, 11.8, 0.36, text="የአፈጻጸም ምዘና ደንቦች (Evaluation & Grading Rules)" if is_am else "Evaluation & Grading Rules", font_pt=13, bold=True, color=EMERALD_DARK)
    s3.rect(0.75, 4.45, 3.75, 1.05, rounded=True, fill=GREEN_BG, line=TEAL_GREEN, text="አረንጓዴ (Green ≥ 90%)\nበላቀ ደረጃ የተፈጸመ" if is_am else "Green (≥ 90%)\nOn Track / High Performance", font_pt=11, bold=True, color=TEAL_GREEN, align="ctr")
    s3.rect(4.78, 4.45, 3.75, 1.05, rounded=True, fill=AMBER_BG, line=AMBER_WARN, text="ቢጫ (Yellow 75–89.9%)\nሁለት ተከታታይ ቢጫ = ቀይ" if is_am else "Yellow (75–89.9%)\n2 Consecutive Yellows = Red", font_pt=11, bold=True, color="92400E", align="ctr")
    s3.rect(8.81, 4.45, 3.75, 1.05, rounded=True, fill=RED_BG, line=RED_ALERT, text="ቀይ (Red < 75%)\nአስቸኳይ የማስተካከያ እርምጃ" if is_am else "Red (< 75%)\nUrgent Corrective Action", font_pt=11, bold=True, color=RED_ALERT, align="ctr")
    off_lvl = summary.get("office_level") or {}
    wor_lvl = summary.get("woreda_level") or {}
    scope_line = (
        f"በጽ/ቤት ደረጃ፡ {off_lvl.get('actions', 0)} ተግባራት ({off_lvl.get('achievement_pct', 0)}%)   |   "
        f"ወረዳን የሚያካትቱ፡ {wor_lvl.get('actions', 0)} ተግባራት ({wor_lvl.get('achievement_pct', 0)}%)"
        if is_am
        else f"Office-Level: {off_lvl.get('actions', 0)} actions ({off_lvl.get('achievement_pct', 0)}%)   |   "
        f"Woreda-Distributed: {wor_lvl.get('actions', 0)} actions ({wor_lvl.get('achievement_pct', 0)}%)"
    )
    s3.rect(0.75, 5.70, 11.8, 0.95, text=f"{scope_line}\n" + ("የምዘና መርሆዎች፡ መነሻ (Baseline) መያዝ፣ ባለቤትና ጊዜ መወሰን፣ የውጤት ማረጋገጫ፣ የምክንያት ትንተና (Root-cause) እና የመረጃ ትክክለኛነት።" if is_am else "Measurement Principles: Baseline verification, clear owner/timeline, outcome validation, root-cause analysis, and data accuracy."), font_pt=10, color=SLATE_TEXT)

    # 4. Performance Charts & Weekly Pace
    s4 = new_slide()
    s4.header_footer(
        "የክላስተሮች እና የሳምንታዊ አፈጻጸም ግራፎች" if is_am else "Cluster & Weekly Performance Charts",
        period_str,
        footer_lbl,
    )
    cluster_chart_items = [
        {
            "label": (c.get("name_am") or c.get("name") or "") if is_am else (c.get("name") or ""),
            "planned": c.get("planned", 0),
            "actual": c.get("actual", 0),
            "achievement_pct": c.get("achievement_pct", 0),
        }
        for c in clusters
    ]
    s4.horizontal_bar_chart(
        0.45,
        1.10,
        6.10,
        5.80,
        "የክላስተር አፈጻጸም (%) ግራፍ" if is_am else "Cluster Achievement (%) Chart",
        cluster_chart_items,
        status_colors,
    )
    s4.bar_chart(
        6.78,
        1.10,
        6.10,
        5.80,
        "ሳምንታዊ የአፈጻጸም ሂደት" if is_am else "Weekly Execution Pace",
        trend,
        planned_label="ዕቅድ" if is_am else "Plan",
        actual_label="ክንውን" if is_am else "Actual",
    )

    # 5. Cluster Comparison & Progress Bars Slide
    if clusters:
        s5 = new_slide()
        s5.header_footer(
            "የክላስተሮች አፈጻጸም እና ደረጃ" if is_am else "Cluster Performance & Ranking",
            period_str,
            footer_lbl,
        )
        # Left: table
        c_headers = ["ደረጃ", "ክላስተር", "ዕቅድ", "ክንውን", "%"] if is_am else ["Rank", "Cluster", "Planned", "Actual", "%"]
        c_rows = []
        for c in clusters[:12]:
            pct_v = float(c.get("achievement_pct") or 0)
            is_first = c.get("rank") == 1
            bg = GOLD_BG if is_first else (RED_BG if pct_v < 75 else None)
            c_rows.append([
                {"text": f"#{c.get('rank', '')}", "bold": True, "align": "ctr", "fill": bg, "color": GOLD_1ST if is_first else SLATE_TEXT},
                {"text": (c.get("name_am") or c.get("name") or "") if is_am else (c.get("name") or ""), "bold": True, "fill": bg},
                {"text": _fmt_num(c.get("planned")), "align": "r", "fill": bg},
                {"text": _fmt_num(c.get("actual")), "align": "r", "fill": bg},
                {"text": f"{pct_v:.1f}%", "bold": True, "align": "r", "fill": bg, "color": _band_color(pct_v, status_colors)},
            ])
        s5.table(0.45, 1.15, 6.45, [0.7, 3.0, 1.1, 1.1, 0.9], c_headers, c_rows, row_h_in=0.40, font_pt=9)

        # Right: progress bars card
        s5.rect(7.10, 1.15, 5.78, 5.70, rounded=True, fill=SURFACE_LIGHT, line=BORDER_GRAY)
        s5.rect(7.30, 1.30, 5.38, 0.34, text="የክላስተሮች የአፈጻጸም አሞሌ (Progress Bars)" if is_am else "Cluster Progress Bars", font_pt=12, bold=True, color=EMERALD_DARK)
        for idx, c in enumerate(clusters[:10]):
            y_pos = 1.75 + idx * 0.50
            cname = ((c.get("name_am") or c.get("name") or "") if is_am else (c.get("name") or ""))[:34]
            pct_v = float(c.get("achievement_pct") or 0)
            s5.rect(7.30, y_pos, 5.38, 0.22, text=f"{c.get('rank')}. {cname}", font_pt=9, bold=True, color=SLATE_TEXT)
            s5.progress_bar(7.30, y_pos + 0.23, 5.38, 0.16, pct_v, _band_color(pct_v, status_colors))

    # 6. Per-Cluster Deep-Dive Slides (up to 10 clusters)
    for c in clusters[:10]:
        cid = c.get("id")
        c_offices = [o for o in offices if o.get("cluster_id") == cid]
        if not c_offices:
            continue
        sc = new_slide()
        cname = (c.get("name_am") or c.get("name") or "") if is_am else (c.get("name") or "")
        cpct = float(c.get("achievement_pct") or 0)
        sc.header_footer(
            f"{'ክላስተር' if is_am else 'Cluster'} #{c.get('rank')}: {cname}",
            f"{'አፈጻጸም' if is_am else 'Achievement'}: {cpct:.1f}%  |  {period_str}",
            footer_lbl,
        )
        sc.kpi_card(0.45, 1.10, 2.95, 1.15, "የክላስተር ዕቅድ" if is_am else "Cluster Plan", _fmt_num(c.get("planned")), "", EMERALD_DARK)
        sc.kpi_card(3.58, 1.10, 2.95, 1.15, "የክላስተር ክንውን" if is_am else "Cluster Actual", _fmt_num(c.get("actual")), f"{'ክፍተት' if is_am else 'Variance'}: {_fmt_num(c.get('gap'))}", TEAL_GREEN)
        sc.kpi_card(6.71, 1.10, 2.95, 1.15, "ውጤት (%)" if is_am else "Score (%)", f"{cpct:.1f}%", _band_label(cpct, lang), _band_color(cpct, status_colors))
        sc.kpi_card(9.84, 1.10, 3.04, 1.15, "ተቋማት / ተግባራት" if is_am else "Offices / Actions", f"{len(c_offices)} / {c.get('actions', 0)}", f"{'ደረጃ' if is_am else 'Rank'} #{c.get('rank')}", AMBER_WARN)

        o_headers = ["በክላስተር", "ጠቅላላ #", "ጽ/ቤት / ዘርፍ", "ዕቅድ", "ክንውን", "ልዩነት", "%"] if is_am else ["Cluster #", "All #", "Office / Sub-Sector", "Plan", "Actual", "Gap", "%"]
        o_rows = []
        for idx, o in enumerate(c_offices[:10], start=1):
            opct = float(o.get("achievement_pct") or 0)
            c_rk = o.get("cluster_rank") or idx
            bg = GOLD_BG if c_rk == 1 else (RED_BG if opct < 75 else None)
            o_rows.append([
                {"text": f"#{c_rk}", "bold": True, "align": "ctr", "fill": bg, "color": GOLD_1ST if c_rk == 1 else SLATE_TEXT},
                {"text": f"#{o.get('rank', '-')}", "bold": True, "align": "ctr", "fill": bg},
                {"text": (o.get("name_am") or o.get("name") or "") if is_am else (o.get("name") or ""), "bold": True, "fill": bg},
                {"text": _fmt_num(o.get("planned")), "align": "r", "fill": bg},
                {"text": _fmt_num(o.get("actual")), "align": "r", "fill": bg},
                {"text": _fmt_num(o.get("gap")), "align": "r", "fill": bg},
                {"text": f"{opct:.1f}%", "bold": True, "align": "r", "fill": bg, "color": _band_color(opct, status_colors)},
            ])
        sc.table(0.45, 2.45, 7.65, [0.75, 0.75, 2.55, 0.95, 0.95, 0.85, 0.85], o_headers, o_rows, row_h_in=0.38, font_pt=9)

        # Progress bars panel on right
        sc.rect(8.30, 2.45, 4.58, 4.45, rounded=True, fill=SURFACE_LIGHT, line=BORDER_GRAY)
        sc.rect(8.48, 2.58, 4.22, 0.30, text="የጽ/ቤቶች አፈጻጸም" if is_am else "Office Progress", font_pt=11, bold=True, color=EMERALD_DARK)
        for idx, o in enumerate(c_offices[:8]):
            yp = 2.98 + idx * 0.48
            oname = ((o.get("name_am") or o.get("name") or "") if is_am else (o.get("name") or ""))[:26]
            opct = float(o.get("achievement_pct") or 0)
            sc.rect(8.48, yp, 4.22, 0.20, text=oname, font_pt=8, bold=True, color=SLATE_TEXT)
            sc.progress_bar(8.48, yp + 0.21, 4.22, 0.14, opct, _band_color(opct, status_colors))

    # 7. Woreda-by-Woreda Master Scorecard & Ranking (paginated 12 per slide)
    if woredas:
        page_size = 12
        for start_i in range(0, len(woredas), page_size):
            chunk = woredas[start_i : start_i + page_size]
            sw = new_slide()
            page_lbl = f"({start_i + 1}–{start_i + len(chunk)} / {len(woredas)})"
            sw.header_footer(
                f"{'የወረዳዎች አፈጻጸም ማትሪክስ እና ደረጃ' if is_am else 'Woreda-by-Woreda Scorecard & Ranking'} {page_lbl}",
                period_str,
                footer_lbl,
            )
            w_headers = ["ጠቅላላ #", "በጽ/ቤት / ክላስተር", "ወረዳ", "ጽ/ቤት", "ዕቅድ", "ክንውን", "%", "ሁኔታ"] if is_am else ["All #", "Off. / Cl. #", "Woreda", "Office", "Plan", "Actual", "%", "Status"]
            w_rows = []
            for w in chunk:
                wpct = float(w.get("achievement_pct") or 0)
                is_first = w.get("rank") == 1
                bg = GOLD_BG if is_first else (RED_BG if wpct < 75 else None)
                w_rows.append([
                    {"text": f"#{w.get('rank')}", "bold": True, "align": "ctr", "fill": bg, "color": GOLD_1ST if is_first else SLATE_TEXT},
                    {"text": f"O#{w.get('office_rank', '-')} / C#{w.get('cluster_rank', '-')}", "bold": True, "align": "ctr", "fill": bg},
                    {"text": (w.get("name_am") or w.get("name") or "") if is_am else (w.get("name") or ""), "bold": True, "fill": bg},
                    {"text": w.get("office", "")[:22], "fill": bg},
                    {"text": _fmt_num(w.get("planned")), "align": "r", "fill": bg},
                    {"text": _fmt_num(w.get("actual")), "align": "r", "fill": bg},
                    {"text": f"{wpct:.1f}%", "bold": True, "align": "r", "fill": bg, "color": _band_color(wpct, status_colors)},
                    {"text": _band_label(wpct, lang), "align": "ctr", "fill": bg, "color": _band_color(wpct, status_colors), "bold": True},
                ])
            sw.table(0.45, 1.15, 12.43, [0.75, 1.35, 1.9, 2.4, 1.1, 1.1, 0.9, 2.93], w_headers, w_rows, row_h_in=0.42, font_pt=9)

    # 7b. Goals & Key Actions Analysis Slide
    goals_list = analytics.get("goals") or []
    if goals_list:
        sg = new_slide()
        sg.header_footer(
            "የግቦች እና ቁልፍ ተግባራት ትንተና" if is_am else "Goals & Key Actions Performance",
            period_str,
            footer_lbl,
        )
        g_headers = ["ደረጃ", "ግብ (Goal)", "ጽ/ቤት", "ዕቅድ", "ክንውን", "%"] if is_am else ["Rank", "Goal", "Office", "Plan", "Actual", "%"]
        g_rows = []
        for g in goals_list[:10]:
            gpct = float(g.get("achievement_pct") or 0)
            is_first = g.get("rank") == 1
            bg = GOLD_BG if is_first else (RED_BG if gpct < 75 else None)
            g_rows.append([
                {"text": f"#{g.get('rank')}", "bold": True, "align": "ctr", "fill": bg, "color": GOLD_1ST if is_first else SLATE_TEXT},
                {"text": ((g.get("name_am") or g.get("name") or "") if is_am else (g.get("name") or ""))[:42], "bold": True, "fill": bg},
                {"text": ((g.get("office_am") or g.get("office") or "") if is_am else (g.get("office") or ""))[:22], "fill": bg},
                {"text": _fmt_num(g.get("planned")), "align": "r", "fill": bg},
                {"text": _fmt_num(g.get("actual")), "align": "r", "fill": bg},
                {"text": f"{gpct:.1f}%", "bold": True, "align": "r", "fill": bg, "color": _band_color(gpct, status_colors)},
            ])
        sg.table(0.45, 1.15, 12.43, [0.7, 4.7, 2.8, 1.4, 1.4, 1.43], g_headers, g_rows, row_h_in=0.45, font_pt=9)

    # 8. AI Insights, Bottlenecks & Corrective Actions
    s_ai = new_slide()
    s_ai.header_footer(
        "ዋና ዋና ግኝቶች፣ ተግዳሮቶች እና የማስተካከያ እርምጃዎች" if is_am else "Key Findings, Bottlenecks & Corrective Actions",
        period_str,
        footer_lbl,
    )
    strengths = ai.get("strengths") or [
        f"• {c.get('name_am') or c.get('name')}: {c.get('achievement_pct')}%" for c in clusters[:3]
    ]
    gaps = ai.get("gaps") or ai.get("weaknesses") or [
        f"• {u.get('action_am') or u.get('action')}: {u.get('achievement_pct')}%" for u in (analytics.get("underperforming") or [])[:3]
    ]
    recs = ai.get("recommendations") or (
        [
            "• ቀይ (<75%) እና ተከታታይ ቢጫ ውጤት ያላቸው ወረዳዎችና ጽ/ቤቶች ሳምንታዊ ክትትል እንዲጠናከር ማድረግ።",
            "• ከፍተኛ አፈጻጸም ያስመዘገቡ ክላስተሮች ልምድ ለሌሎች እንዲሰፋ ማድረግ።",
            "• የወረዳ መረጃዎች በወቅቱ እና በትክክለኛ መለኪያ እንዲሞሉ ማረጋገጥ።",
        ]
        if is_am
        else [
            "• Prioritize weekly coaching for Red (<75%) and consecutive Yellow units.",
            "• Scale best practices from top-ranked Clusters and Woredas.",
            "• Enforce timely Woreda actuals and verified baseline data.",
        ]
    )

    s_ai.rect(0.45, 1.15, 6.05, 2.75, rounded=True, fill=GREEN_BG, line=TEAL_GREEN)
    s_ai.rect(0.65, 1.28, 5.65, 0.34, text="ጠንካራ ጎኖች (Strengths)" if is_am else "Key Strengths", font_pt=12, bold=True, color=TEAL_GREEN)
    s_ai.rect(0.65, 1.68, 5.65, 2.05, text="\n".join(str(x) for x in strengths[:4]) or "—", font_pt=10, color=SLATE_TEXT, valign="t")

    s_ai.rect(6.83, 1.15, 6.05, 2.75, rounded=True, fill=RED_BG, line=RED_ALERT)
    s_ai.rect(7.03, 1.28, 5.65, 0.34, text="ተግዳሮቶችና ክፍተቶች (Bottlenecks)" if is_am else "Bottlenecks & Gaps", font_pt=12, bold=True, color=RED_ALERT)
    s_ai.rect(7.03, 1.68, 5.65, 2.05, text="\n".join(str(x) for x in gaps[:4]) or "—", font_pt=10, color=SLATE_TEXT, valign="t")

    s_ai.rect(0.45, 4.10, 12.43, 2.75, rounded=True, fill=SURFACE_LIGHT, line=EMERALD_DARK)
    s_ai.rect(0.65, 4.22, 12.0, 0.34, text="የማስተካከያ እርምጃዎች እና ምክረ ሃሳቦች (Corrective Actions)" if is_am else "Corrective Actions & Recommendations", font_pt=12, bold=True, color=EMERALD_DARK)
    s_ai.rect(0.65, 4.62, 12.0, 2.05, text="\n".join(str(x) for x in recs[:5]), font_pt=11, color=SLATE_TEXT, valign="t")

    # 9. Closing Slide
    s_end = new_slide()
    s_end.rect(0, 0, 13.333, 7.5, fill=EMERALD_DARK)
    s_end.rect(0, 0, 0.35, 7.5, fill=AMBER_WARN)
    s_end.rect(1.0, 2.25, 11.33, 0.90, text="እናመሰግናለን!" if is_am else "Thank You", font_pt=36, bold=True, color=WHITE, align="ctr")
    s_end.rect(1.0, 3.35, 11.33, 0.70, text="«በታደሰ ገጽታ አዲስን ወደ ላቀ ከፍታ»", font_pt=22, bold=True, color="FDE68A", align="ctr")
    s_end.rect(1.0, 4.45, 11.33, 0.50, text=f"{subcity_name or doc_title}  •  {period_str}", font_pt=13, color="CBD5E1", align="ctr")

    # Assemble .pptx ZIP archive
    buf = BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as zf:
        slide_overrides = "".join(
            f'<Override PartName="/ppt/slides/slide{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            for i in range(1, len(slides) + 1)
        )
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
            '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
            '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
            '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
            f"{slide_overrides}"
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
            "</Relationships>",
        )
        sld_ids = "".join(f'<p:sldId id="{255 + i}" r:id="rId{i + 1}"/>' for i in range(1, len(slides) + 1))
        zf.writestr(
            "ppt/presentation.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" saveSubsetFonts="1">'
            '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
            f"<p:sldIdLst>{sld_ids}</p:sldIdLst>"
            f'<p:sldSz cx="{SLIDE_W}" cy="{SLIDE_H}"/>'
            '<p:notesSz cx="6858000" cy="9144000"/>'
            "</p:presentation>",
        )
        pres_rels = [
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>',
            f'<Relationship Id="rId{len(slides) + 2}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/>',
        ]
        for i in range(1, len(slides) + 1):
            pres_rels.append(
                f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide{i}.xml"/>'
            )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'{"".join(pres_rels)}</Relationships>',
        )
        zf.writestr(
            "ppt/theme/theme1.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="Hadaf Executive">'
            '<a:themeElements><a:clrScheme name="Hadaf">'
            '<a:dk1><a:srgbClr val="1F2A26"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
            '<a:dk2><a:srgbClr val="14493F"/></a:dk2><a:lt2><a:srgbClr val="F5F8F7"/></a:lt2>'
            '<a:accent1><a:srgbClr val="0F766E"/></a:accent1><a:accent2><a:srgbClr val="D98B2B"/></a:accent2>'
            '<a:accent3><a:srgbClr val="C9453A"/></a:accent3><a:accent4><a:srgbClr val="24462F"/></a:accent4>'
            '<a:accent5><a:srgbClr val="D97706"/></a:accent5><a:accent6><a:srgbClr val="475569"/></a:accent6>'
            '<a:hlink><a:srgbClr val="0F766E"/></a:hlink><a:folHlink><a:srgbClr val="14493F"/></a:folHlink>'
            '</a:clrScheme>'
            '<a:fontScheme name="Hadaf"><a:majorFont><a:latin typeface="Ebrima"/><a:ea typeface="Ebrima"/><a:cs typeface="Ebrima"/></a:majorFont>'
            '<a:minorFont><a:latin typeface="Ebrima"/><a:ea typeface="Ebrima"/><a:cs typeface="Ebrima"/></a:minorFont></a:fontScheme>'
            '<a:fmtScheme name="Hadaf"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
            '<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
            '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
            '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst></a:fmtScheme>'
            '</a:themeElements></a:theme>',
        )
        zf.writestr(
            "ppt/slideMasters/slideMaster1.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            '<p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/></p:spTree></p:cSld>'
            '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
            '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
            '</p:sldMaster>',
        )
        zf.writestr(
            "ppt/slideMasters/_rels/slideMaster1.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
            '</Relationships>',
        )
        zf.writestr(
            "ppt/slideLayouts/slideLayout1.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" type="blank">'
            '<p:cSld name="Blank"><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/></p:spTree></p:cSld>'
            '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
            '</p:sldLayout>',
        )
        zf.writestr(
            "ppt/slideLayouts/_rels/slideLayout1.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
            '</Relationships>',
        )
        slide_rel_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
            '</Relationships>'
        )
        for slide in slides:
            zf.writestr(f"ppt/slides/slide{slide.slide_num}.xml", slide.to_xml())
            zf.writestr(f"ppt/slides/_rels/slide{slide.slide_num}.xml.rels", slide_rel_xml)

    return buf.getvalue()
