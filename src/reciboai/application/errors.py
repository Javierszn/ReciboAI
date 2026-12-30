from uuid import UUID


class ReceiptError(Exception):
    code = "receipt-error"
    title = "No se pudo procesar el comprobante"
    status = 400


class FileTooLarge(ReceiptError):
    code = "file-too-large"
    title = "Archivo demasiado grande"
    status = 413


class UnsupportedFile(ReceiptError):
    code = "unsupported-file"
    title = "Formato de archivo no admitido"
    status = 415


class ReceiptNotFound(ReceiptError):
    code = "receipt-not-found"
    title = "Comprobante no encontrado"
    status = 404


class MissingFile(ReceiptError):
    code = "missing-file"
    title = "Original no disponible"
    status = 404


class DuplicateReceipt(ReceiptError):
    code = "duplicate-receipt"
    title = "Comprobante duplicado"
    status = 409

    def __init__(self, existing_receipt_id: UUID, duplicate_by: str) -> None:
        self.existing_receipt_id = existing_receipt_id
        self.duplicate_by = duplicate_by
        match = "archivo" if duplicate_by == "sha256" else "folio SPEI"
        super().__init__(f"Este {match} ya se registró.")


class InvalidTransition(ReceiptError):
    code = "invalid-transition"
    title = "El estado no permite este cambio"
    status = 409


class IncompleteReceipt(ReceiptError):
    code = "incomplete-receipt"
    title = "Faltan datos para confirmar"
    status = 422


class ExtractionUnavailable(ReceiptError):
    code = "extractor-unavailable"
    title = "Gemini no está disponible"
    status = 503


class InvalidExtraction(ReceiptError):
    code = "invalid-extraction"
    title = "Gemini devolvió datos inválidos"
    status = 502


class InvalidCFDI(ReceiptError):
    code = "invalid-cfdi"
    title = "El XML no es un CFDI 4.0 válido"
    status = 422


class InvalidDateRange(ReceiptError):
    code = "invalid-date-range"
    title = "Rango de fechas inválido"
    status = 422


class PreviewUnavailable(ReceiptError):
    code = "preview-unavailable"
    title = "Vista previa no disponible"
    status = 422


class GeminiUnsupported(ExtractionUnavailable):
    """The configured model or supported local media was rejected upstream."""
