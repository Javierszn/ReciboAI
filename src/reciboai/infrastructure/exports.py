import csv
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from io import BytesIO, StringIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from reciboai.domain.receipts import Category, Receipt

HEADERS = (
    "ID",
    "Tipo",
    "Comercio o banco",
    "Fecha",
    "Importe",
    "Moneda",
    "RFC",
    "Folio",
    "Categoría",
    "Confianza",
    "Notas",
    "Extracción",
    "Origen",
)
WIDTHS = (39, 21, 30, 15, 18, 12, 18, 27, 18, 13, 55, 16, 13)
MXN_FORMAT = '"$"#,##0.00####" MXN"'
NUMBER_FORMAT = "#,##0.00####"


def _values(receipt: Receipt) -> tuple[str | Decimal | date | float | None, ...]:
    data = receipt.data
    return (
        str(receipt.id),
        data.document_kind.value,
        data.merchant_or_bank,
        data.receipt_date,
        data.total_amount,
        data.currency,
        data.tax_id_or_rfc,
        data.reference_or_folio,
        data.category.label,
        data.confidence,
        data.notes,
        receipt.mode.value,
        receipt.source.value,
    )


def _csv_cell(value: str | Decimal | date | float | None) -> str | Decimal | date | float | None:
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))
    ):
        return "'" + value
    return value


def _heading(sheet: Worksheet, headers: Sequence[str], widths: Sequence[int]) -> None:
    sheet.append(list(headers))
    sheet.freeze_panes = "A2"
    sheet.row_dimensions[1].height = 26
    for index, width in enumerate(widths, 1):
        cell = sheet.cell(1, index)
        cell.fill = PatternFill("solid", fgColor="1B4135")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(vertical="center")
        sheet.column_dimensions[get_column_letter(index)].width = width


class SpreadsheetExporter:
    def xlsx(self, receipts: Sequence[Receipt]) -> bytes:
        book = Workbook()
        summary = book.create_sheet("Resumen", 0)
        detail = book.create_sheet("Detalle", 1)
        del book["Sheet"]
        book.active = 0
        detail.sheet_view.showGridLines = False
        summary.sheet_view.showGridLines = False
        _heading(detail, HEADERS, WIDTHS)
        for row_index, receipt in enumerate(receipts, 2):
            for column, value in enumerate(_values(receipt), 1):
                if isinstance(value, str):
                    cell = detail.cell(row_index, column, ILLEGAL_CHARACTERS_RE.sub("", value))
                    cell.data_type = "s"
                else:
                    cell = detail.cell(row_index, column, value)
                if row_index % 2 == 0:
                    cell.fill = PatternFill("solid", fgColor="F1F6EF")
            detail.cell(row_index, 4).number_format = "yyyy-mm-dd"
            detail.cell(row_index, 5).number_format = (
                MXN_FORMAT if receipt.data.currency == "MXN" else NUMBER_FORMAT
            )
            detail.cell(row_index, 10).number_format = "0%"
        detail.auto_filter.ref = detail.dimensions

        currencies = sorted(
            {receipt.data.currency for receipt in receipts if receipt.data.currency}
        ) or ["MXN"]
        _heading(summary, ("Categoría", *currencies), (23, *(19 for _ in currencies)))
        last_row = max(2, len(receipts) + 1)
        total_row = len(Category) + 2
        for row_index, category in enumerate(Category, 2):
            summary.cell(row_index, 1, category.label)
            for column in range(2, len(currencies) + 2):
                letter = get_column_letter(column)
                summary.cell(
                    row_index,
                    column,
                    (
                        f"=SUMIFS(Detalle!$E$2:$E${last_row},Detalle!$I$2:$I${last_row},$A{row_index},"
                        f"Detalle!$F$2:$F${last_row},{letter}$1)"
                    ),
                )
        summary.cell(total_row, 1, "Total")
        for column, currency in enumerate(currencies, 2):
            letter = get_column_letter(column)
            summary.cell(total_row, column, f"=SUM({letter}2:{letter}{total_row - 1})")
            for row_index in range(2, total_row + 1):
                summary.cell(row_index, column).number_format = (
                    MXN_FORMAT if currency == "MXN" else NUMBER_FORMAT
                )
        for cell in summary[total_row]:
            cell.fill = PatternFill("solid", fgColor="E2EDD7")
            cell.font = Font(bold=True)
        output = BytesIO()
        book.save(output)
        book.close()
        return output.getvalue()

    def csv(self, receipts: Sequence[Receipt]) -> bytes:
        output = StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(HEADERS)
        for receipt in receipts:
            writer.writerow([_csv_cell(value) for value in _values(receipt)])
        return output.getvalue().encode("utf-8-sig")
