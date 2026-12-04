"""Оформление отчётов радара в палитре присланной карточки препарата."""

import textwrap

from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


TEAL = "01696F"
DARK = "1B474D"
LABEL = "0C4E54"
PALE = "EAF3F3"
WARM = "F7F6F2"
INK = "28251D"
WHITE = "FFFFFF"


def fill(color):
    return PatternFill("solid", fgColor=color)


def font(color=INK, *, bold=False, size=10):
    return Font(name="Calibri", color=color, bold=bold, size=size)


def row_height(*values_and_widths):
    lines = 1
    for value, width in values_and_widths:
        if value is not None:
            lines = max(lines, sum(max(1, len(textwrap.wrap(text, max(10, int(width - 2)))))
                                   for text in str(value).split("\n")))
    return min(408, max(18, 7 + 13.5 * lines))


def band(ws, row, start, end, value, *, color=DARK, text_color=WHITE, size=11):
    ws.merge_cells(start_row=row, start_column=start, end_row=row, end_column=end)
    for col in range(start, end + 1):
        ws.cell(row, col).fill = fill(color)
    cell = ws.cell(row, start, value)
    if cell.data_type == "f":
        cell.data_type = "s"
    cell.font = font(text_color, bold=True, size=size)
    cell.alignment = Alignment(vertical="center", wrap_text=True, indent=1)
    width = sum(ws.column_dimensions[get_column_letter(c)].width for c in range(start, end + 1))
    ws.row_dimensions[row].height = max(size + 9, row_height((value, width)))


def style_table(ws, widths, *, headers=(1,), start=1, freeze=None, filters=False):
    ws.sheet_view.showGridLines = False
    ws.freeze_panes = freeze
    for index, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(index)].width = width
    for row in ws.iter_rows(min_row=start):
        header = row[0].row in headers
        values = []
        for cell, width in zip(row, widths):
            values.append((cell.value, width))
            if cell.data_type == "f":
                cell.data_type = "s"
            if header:
                cell.fill = fill(DARK)
                cell.font = font(WHITE, bold=True)
            else:
                cell.fill = fill(WHITE if cell.row % 2 == 0 else "F3F8F8")
                cell.font = font()
            horizontal = "center" if header else "right" if cell.data_type == "n" else "left"
            cell.alignment = Alignment(horizontal=horizontal, vertical="center", wrap_text=True)
        ws.row_dimensions[row[0].row].height = row_height(*values)
    if filters:
        ws.auto_filter.ref = f"A{start}:{get_column_letter(ws.max_column)}{ws.max_row}"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    if freeze:
        ws.print_title_rows = f"1:{start}"
