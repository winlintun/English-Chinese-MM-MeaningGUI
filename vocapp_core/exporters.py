"""Export vocabulary rows to CSV, Markdown, Excel, and PDF."""
import csv
import datetime
import html

from PySide6.QtCore import QMarginsF, QSizeF
from PySide6.QtGui import QFont, QPageLayout, QPageSize, QPdfWriter, QTextDocument

from vocapp_core.theme import resolve_myanmar_font_family

EXPORT_HEADERS = ("ID", "English", "Chinese", "Category", "Myanmar")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _safe_spreadsheet_cell(value):
    """Neutralize CSV/Excel formula injection on string cells."""
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    text = str(value)
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def export_csv(path, rows):
    """Export rows as UTF-8 CSV; the BOM lets Excel open Myanmar/Chinese correctly."""
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(EXPORT_HEADERS)
        for row in rows:
            writer.writerow([_safe_spreadsheet_cell(v) for v in row])


def export_markdown(path, rows):
    """Export rows as a Markdown table."""
    def md_cell(value):
        return str(value or "").replace("|", "\\|").replace("\n", " ")

    lines = [
        "# VocApp Vocabulary Export",
        "",
        "| " + " | ".join(EXPORT_HEADERS) + " |",
        "| " + " | ".join(["---"] * len(EXPORT_HEADERS)) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(md_cell(v) for v in row) + " |")
    lines.append("")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))


def export_excel(path, rows):
    """Export rows as a formatted Excel workbook (requires openpyxl)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Vocabulary"
    sheet.append(EXPORT_HEADERS)
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(fill_type="solid", start_color="13293D", end_color="13293D")
    thin_side = Side(style="thin", color="D7E0E8")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    for column, header in enumerate(EXPORT_HEADERS, start=1):
        cell = sheet.cell(row=1, column=column)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = cell_border
        cell.alignment = Alignment(vertical="center")
    for row in rows:
        sheet.append(tuple(str(_safe_spreadsheet_cell(value)) for value in row))
    for number, header in enumerate(EXPORT_HEADERS, start=1):
        width = max(len(header) + 4, 12)
        if header == "Myanmar" or header == "English":
            width = 40
        elif header == "Chinese":
            width = 30
        column_letter = sheet.cell(row=1, column=number).column_letter
        sheet.column_dimensions[column_letter].width = width
        for cell in sheet[chr(ord("A") + number - 1)][1:]:
            cell.border = cell_border
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    sheet.freeze_panes = "A2"
    workbook.save(path)


def export_pdf(path, rows):
    """Export rows as a paginated PDF table using Qt's own PDF engine."""
    font_family = resolve_myanmar_font_family()
    head_cells = "".join("<th>%s</th>" % html.escape(h) for h in EXPORT_HEADERS)
    body_cells = "".join(
        "<tr>%s</tr>"
        % "".join(
            "<td>%s</td>"
            % (
                "<br />".join(
                    html.escape(line) for line in str(v or "").splitlines()
                )
                or "&nbsp;"
            )
            for v in row
        )
        for row in rows
    )
    style = (
        "body{font-family:'%s';}" % font_family.replace("'", "")
        + "table{width:100%;border-collapse:collapse;font-size:9pt;}"
        "th:first-child,td:first-child{width:6%;white-space:nowrap;}"
        "th{background:#13293d;color:#ffffff;padding:5px 6px;border:1px solid #13293d;}"
        "td{border:1px solid #b9c9d8;padding:4px 6px;vertical-align:top;}"
    )
    captions = (
        "<style>%s</style><h2>VocApp Vocabulary</h2><p>%d words &mdash; exported %s</p>"
        % (style, len(rows), html.escape(datetime.date.today().isoformat()))
    )
    doc_html = captions + "<table><thead><tr>%s</tr></thead><tbody>%s</tbody></table>" % (
        head_cells,
        body_cells,
    )
    writer = QPdfWriter(path)
    writer.setResolution(150)
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setPageMargins(QMarginsF(15, 15, 15, 15), QPageLayout.Unit.Millimeter)
    document = QTextDocument()
    document.setDefaultFont(QFont(font_family, 10))
    document.setDocumentMargin(0)
    document.setHtml(doc_html)
    document.setPageSize(QSizeF(writer.width(), writer.height()))
    document.print_(writer)


EXPORT_FORMATS = {
    ".csv": (export_csv, "CSV files (*.csv)"),
    ".xlsx": (export_excel, "Excel workbooks (*.xlsx)"),
    ".md": (export_markdown, "Markdown files (*.md)"),
    ".pdf": (export_pdf, "PDF files (*.pdf)"),
}
EXPORT_FILTER = ";;".join(
    filter_label for _fn, filter_label in EXPORT_FORMATS.values()
)
