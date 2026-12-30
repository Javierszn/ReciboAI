import logging
from codecs import BOM_UTF8, BOM_UTF16_BE, BOM_UTF16_LE
from pathlib import Path, PurePosixPath
from uuid import UUID

from reciboai.application.errors import FileTooLarge, MissingFile, UnsupportedFile
from reciboai.application.ports import Upload

MAX_FILE_BYTES = 8 * 1024 * 1024
FILE_SIGNATURES = {
    b"\xff\xd8\xff": "image/jpeg",
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"%PDF-": "application/pdf",
}
EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "application/pdf": ".pdf",
    "application/xml": ".xml",
}
logger = logging.getLogger(__name__)


class LocalFileStorage:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    def validate(self, name: str, content: bytes) -> Upload:
        if len(content) > MAX_FILE_BYTES:
            raise FileTooLarge("El archivo debe pesar como máximo 8 MB.")
        file_name = name.replace("\\", "/").rsplit("/", 1)[-1]
        file_name = "".join(char for char in file_name if char.isprintable()).strip(" .")
        file_path = PurePosixPath(file_name or "comprobante")
        suffix = file_path.suffix.lower()
        media_type = next(
            (
                mime
                for signature, mime in FILE_SIGNATURES.items()
                if content.startswith(signature) and len(content) > len(signature)
            ),
            None,
        )
        prefix = content.removeprefix(BOM_UTF8).lstrip()
        if media_type is None and (
            suffix == ".xml" or prefix.startswith((b"<?xml", b"<cfdi:", BOM_UTF16_LE, BOM_UTF16_BE))
        ):
            media_type = "application/xml"
        if media_type is None:
            raise UnsupportedFile("Selecciona un archivo JPG, PNG, PDF o XML CFDI válido.")
        extension = (
            ".jpeg" if media_type == "image/jpeg" and suffix == ".jpeg" else EXTENSIONS[media_type]
        )
        return Upload(f"{file_path.stem[:175]}{extension}", media_type, content)

    def save(self, receipt_id: UUID, upload: Upload) -> None:
        path = self._path(receipt_id, upload.media_type)
        # The database row is committed only after the original is in place.
        temporary = path.with_suffix(".tmp")
        try:
            with temporary.open("xb") as output:
                output.write(upload.content)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def delete(self, receipt_id: UUID, media_type: str) -> None:
        try:
            self._path(receipt_id, media_type).unlink(missing_ok=True)
        except OSError:
            logger.exception("original_cleanup_failed", extra={"receipt_id": str(receipt_id)})

    def _path(self, receipt_id: UUID, media_type: str) -> Path:
        return self.directory / f"{receipt_id}{EXTENSIONS[media_type]}"

    def path_for(self, receipt_id: UUID, media_type: str) -> Path:
        path = self._path(receipt_id, media_type)
        if not path.is_file():
            raise MissingFile("El original ya no está disponible en el almacenamiento.")
        return path
