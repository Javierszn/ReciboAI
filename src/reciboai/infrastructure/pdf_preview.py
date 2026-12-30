from contextlib import closing
from io import BytesIO
from math import isfinite
from pathlib import Path
from threading import Lock

import pypdfium2 as pdfium

from reciboai.application.errors import PreviewUnavailable

_pdfium_lock = Lock()
MAX_PREVIEW_EDGE = 1600


def pdf_page_count(path: Path) -> int:
    try:
        with _pdfium_lock, closing(pdfium.PdfDocument(path)) as document:
            count = len(document)
    except (OSError, pdfium.PdfiumError) as exc:
        raise PreviewUnavailable(
            "No se pudo abrir el PDF. Puede estar dañado o protegido."
        ) from exc
    if count < 1:
        raise PreviewUnavailable("El PDF no contiene páginas para mostrar.")
    return count


def render_pdf_page(path: Path, number: int) -> bytes:
    try:
        with _pdfium_lock, closing(pdfium.PdfDocument(path)) as document:
            if not 1 <= number <= len(document):
                raise PreviewUnavailable("El PDF no tiene esta página.")
            with closing(document[number - 1]) as page:
                width, height = page.get_size()
                if not all(isfinite(edge) and edge > 0 for edge in (width, height)):
                    raise PreviewUnavailable("La página del PDF no tiene dimensiones válidas.")
                scale = min(2.5, MAX_PREVIEW_EDGE / max(width, height))
                with closing(page.render(scale=scale, draw_annots=False)) as bitmap:
                    output = BytesIO()
                    bitmap.to_pil().save(output, format="PNG")
                    return output.getvalue()
    except (OSError, ValueError, pdfium.PdfiumError) as exc:
        raise PreviewUnavailable("No se pudo renderizar esta página del PDF.") from exc
