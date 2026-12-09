import logging
import os
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pymupdf as fitz
import pytesseract
from PIL import Image
from pytesseract import TesseractError, TesseractNotFoundError


logger = logging.getLogger(__name__)
MIN_NATIVE_TEXT_LENGTH = 30
MAX_PDF_PAGES = 100
MAX_OCR_PIXELS_PER_PAGE = 25_000_000
OCR_LANGUAGES = "spa+eng"

if os.getenv("TESSERACT_CMD"):
    pytesseract.pytesseract.tesseract_cmd = os.environ["TESSERACT_CMD"]


class OCRProcessingError(RuntimeError):
    def __init__(self, message: str, *, configuration_error: bool = False) -> None:
        super().__init__(message)
        self.configuration_error = configuration_error


def _normalize(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).lower()


def _clean_value(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip(" \t:;,|_-")


def _find_tax_identifier(text: str) -> tuple[str | None, str | None]:
    lines = text.splitlines()
    tax_labels = re.compile(
        r"(?<!\w)(?:rut|r\.u\.t\.|nit|n\.i\.t\.|ruc|r\.u\.c\.|"
        r"identificacion\s+tributaria|identificaci[oó]n\s+tributaria)(?!\w)",
        re.IGNORECASE,
    )
    chilean_rut = re.compile(r"(?<!\d)(?:\d{1,2}\.?\d{3}\.?\d{3}|\d{7,8})-?[\dkK](?!\w)")
    colombian_nit = re.compile(r"(?<!\d)\d{3,4}(?:\.?\d{3}){2}-?[\d](?!\d)")
    peruvian_ruc = re.compile(r"(?<!\d)(?:10|15|17|20)\d{9}(?!\d)")

    for line in lines:
        normalized = _normalize(line)
        label_match = tax_labels.search(normalized)
        if not label_match:
            continue
        label = normalized[label_match.start() : label_match.end()].replace(".", "")
        if label == "rut":
            candidates = ((chilean_rut.search(line), "Chile"),)
        elif label == "nit":
            candidates = ((colombian_nit.search(line), "Colombia"),)
        elif label == "ruc":
            candidates = ((peruvian_ruc.search(line), "Perú"),)
        else:
            candidates = (
                (peruvian_ruc.search(line), "Perú"),
                (colombian_nit.search(line), "Colombia"),
                (chilean_rut.search(line), "Chile"),
            )
        for match, country in candidates:
            if match:
                return re.sub(r"\s+", "", match.group()), country

        line_label = tax_labels.search(line)
        if line_label:
            candidate = line[line_label.end() :].strip(" \t:;#.-")
            identifier = re.search(r"[0-9][0-9.\-\s]{5,15}[0-9kK]", candidate)
            if identifier:
                value = re.sub(r"\s+", "", identifier.group())
                digits = re.sub(r"\D", "", value)
                if label == "ruc" and len(digits) == 11:
                    return value, "Perú"
                if label == "rut" and 8 <= len(digits) <= 9:
                    return value, "Chile"
                if label == "nit" and 9 <= len(digits) <= 10:
                    return value, "Colombia"
                if label not in {"rut", "nit", "ruc"}:
                    if len(digits) == 11:
                        return value, "Perú"
                    if 9 <= len(digits) <= 10:
                        return value, "Colombia"
                    if 8 <= len(digits) <= 9:
                        return value, "Chile"

    return None, None


def _extract_country(text: str, inferred_country: str | None) -> str | None:
    normalized = _normalize(text)
    for country, pattern in (
        ("Chile", r"\bchile\b"),
        ("Colombia", r"\bcolombia\b"),
        ("Perú", r"\bperu\b"),
    ):
        if re.search(pattern, normalized):
            return country
    return inferred_country


def _extract_emitter(text: str) -> str | None:
    labels = re.compile(
        r"(?:^|\b)(?:emisor|entidad(?:\s+emisora)?|corredora|raz[oó]n\s+social|"
        r"sociedad\s+emisora)\s*[:\-]\s*(.+)",
        re.IGNORECASE,
    )
    for line in text.splitlines():
        match = labels.search(line)
        if match:
            value = _clean_value(match.group(1))
            if 2 <= len(value) <= 180:
                return value

    ignored = re.compile(
        r"\b(?:certificado|tributario|impuestos|retenciones|dividendos|"
        r"retenci[oó]n|constancia|comprobante|sunat|periodo|per[ií]odo|"
        r"rut|nit|ruc|fecha|a[nñ]o|ejercicio|"
        r"identificacion|identificaci[oó]n)\b",
        re.IGNORECASE,
    )
    for line in text.splitlines():
        value = _clean_value(line)
        if (
            3 <= len(value) <= 120
            and sum(char.isalpha() for char in value) >= 3
            and not ignored.search(value)
            and not re.fullmatch(r"[\W\d_]+", value)
        ):
            return value
    return None


def _extract_folio(text: str) -> str | None:
    match = re.search(
        r"(?im)^\s*(?:n[uú]mero\s+de\s+)?folio\s*[:#\-]?\s*([A-Z0-9][A-Z0-9\-/.]{0,39})",
        text,
    )
    return match.group(1).strip() if match else None


def _extract_unregistered_status(text: str) -> bool:
    normalized = _normalize(text)
    return bool(re.search(r"\bno\s+(?:se\s+encuentra\s+|esta\s+)?inscrit[ao]\b", normalized))


def _extract_period(text: str) -> int | None:
    normalized = _normalize(text)
    period_labels = re.compile(
        r"\b(?:periodo|per[ií]odo|ano\s+(?:fiscal|gravable)|ejercicio)\b"
    )
    for line in text.splitlines():
        if period_labels.search(_normalize(line)):
            year = re.search(r"\b(?:19|20)\d{2}\b", line)
            if year:
                return int(year.group())
    years = re.findall(r"\b(?:19|20)\d{2}\b", normalized)
    return int(years[0]) if years else None


def _parse_amount(raw_value: str) -> float | None:
    value = re.sub(r"[^\d,.\-]", "", raw_value)
    if not value or not re.search(r"\d", value):
        return None
    if "," in value and "." in value:
        decimal_separator = "," if value.rfind(",") > value.rfind(".") else "."
        thousands_separator = "." if decimal_separator == "," else ","
        value = value.replace(thousands_separator, "").replace(decimal_separator, ".")
    elif "," in value or "." in value:
        separator = "," if "," in value else "."
        integer_part, _, decimal_part = value.rpartition(separator)
        if len(decimal_part) == 3:
            value = value.replace(separator, "")
        else:
            value = integer_part.replace(separator, "") + "." + decimal_part
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return None
    return float(amount) if amount.is_finite() else None


def _extract_amount(text: str) -> float | None:
    amount_pattern = re.compile(
        r"(?:CLP|COP|PEN|USD|S/?\.|US\$|\$)?\s*"
        r"(-?\d{1,3}(?:[., ]\d{3})+(?:[.,]\d{1,2})?|-?\d+(?:[.,]\d{1,2})?)",
        re.IGNORECASE,
    )
    total_priority = re.compile(
        r"\b(?:monto\s+total|total\s+a\s+pagar|total\s+certificado|"
        r"total\s+dividendos|valor\s+total)\b",
        re.IGNORECASE,
    )
    lines = text.splitlines()
    for index, line in enumerate(lines):
        priority_match = total_priority.search(_normalize(line))
        if priority_match:
            nearby_text = " ".join(lines[index : index + 3])
            match = amount_pattern.search(nearby_text[priority_match.end() :])
            if match:
                amount = _parse_amount(match.group())
                if amount is not None:
                    return amount
    priority = re.compile(r"\b(?:monto|importe|total)\b", re.IGNORECASE)
    for index, line in enumerate(lines):
        priority_match = priority.search(_normalize(line))
        if priority_match:
            nearby_text = " ".join(lines[index : index + 3])
            match = amount_pattern.search(nearby_text[priority_match.end() :])
            if match:
                amount = _parse_amount(match.group())
                if amount is not None:
                    return amount
    for line in text.splitlines():
        match = amount_pattern.search(line)
        if match and re.search(r"(?:CLP|COP|PEN|USD|S/?\.|US\$|\$)", line, re.IGNORECASE):
            amount = _parse_amount(match.group())
            if amount is not None:
                return amount
    return None


def _extract_certificate_type(text: str) -> str | None:
    normalized = _normalize(text)
    for keyword, certificate_type in (
        (r"\bdividendos?\b", "Dividendos"),
        (r"\bretenciones?\b", "Retenciones"),
        (r"\benajenaci[oó]n\b", "Enajenación"),
        (r"\brenta\b", "Renta"),
    ):
        if re.search(keyword, normalized):
            return certificate_type
    return None


def _text_quality(text: str) -> float:
    if not text:
        return 0.0
    printable_ratio = sum(char.isprintable() for char in text) / len(text)
    alphanumeric_ratio = sum(char.isalnum() for char in text) / len(text)
    length_factor = min(len(text) / 300, 1.0)
    return max(0.0, min(1.0, (printable_ratio * 0.45 + alphanumeric_ratio * 0.35 + length_factor * 0.20)))


def _extract_text(pdf_path: Path, content_type: str | None = None) -> str:
    suffix_formats = {
        ".pdf": "pdf",
        ".png": "image",
        ".jpg": "image",
        ".jpeg": "image",
        ".webp": "image",
    }
    mime_formats = {
        "application/pdf": "pdf",
        "image/png": "image",
        "image/jpeg": "image",
        "image/webp": "image",
    }
    suffix_format = suffix_formats.get(pdf_path.suffix.lower())
    mime_format = mime_formats.get((content_type or "").split(";", 1)[0].strip().lower())
    if suffix_format and mime_format and suffix_format != mime_format:
        raise OCRProcessingError("La extensión y el tipo MIME del archivo no coinciden.")
    document_format = suffix_format or mime_format
    if document_format is None:
        raise OCRProcessingError("El formato del archivo no está soportado.")

    try:
        if document_format == "image":
            with Image.open(pdf_path) as image:
                if image.width * image.height > MAX_OCR_PIXELS_PER_PAGE:
                    raise OCRProcessingError(
                        "La imagen supera la resolución máxima permitida para OCR."
                    )
                image.load()
                return pytesseract.image_to_string(
                    image.convert("RGB"),
                    lang=OCR_LANGUAGES,
                    timeout=60,
                )

        with fitz.open(pdf_path) as document:
            if document.is_encrypted:
                raise OCRProcessingError("El PDF está protegido con contraseña.")
            if len(document) == 0:
                raise OCRProcessingError("El PDF no contiene páginas.")
            if len(document) > MAX_PDF_PAGES:
                raise OCRProcessingError(
                    f"El PDF supera el máximo permitido de {MAX_PDF_PAGES} páginas."
                )

            native_text = "\n".join(page.get_text("text") for page in document)
            if len(native_text.strip()) >= MIN_NATIVE_TEXT_LENGTH:
                return native_text

            pages = [page for page in document]
            ocr_text: list[str] = []
            for page in pages:
                if page.rect.width * 2 * page.rect.height * 2 > MAX_OCR_PIXELS_PER_PAGE:
                    raise OCRProcessingError(
                        "Una página del PDF supera la resolución máxima permitida para OCR."
                    )
                pixmap = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
                ocr_text.append(
                    pytesseract.image_to_string(image, lang=OCR_LANGUAGES, timeout=60)
                )
            return "\n".join(ocr_text)
    except OCRProcessingError:
        raise
    except TesseractNotFoundError as exc:
        raise OCRProcessingError(
            "No se encontró Tesseract OCR. Instálalo y configura TESSERACT_CMD.",
            configuration_error=True,
        ) from exc
    except TesseractError as exc:
        raise OCRProcessingError(
            "Tesseract no pudo procesar el documento. Verifica que estén instalados "
            "los datos de idioma español e inglés.",
            configuration_error=True,
        ) from exc
    except Image.DecompressionBombError as exc:
        raise OCRProcessingError("La imagen supera la resolución máxima permitida para OCR.") from exc
    except (fitz.FileDataError, fitz.EmptyFileError, OSError) as exc:
        raise OCRProcessingError("No se pudo leer el archivo.") from exc


def process_pdf(pdf_path: str | Path, content_type: str | None = None) -> dict[str, Any]:
    """Extract tax certificate fields and estimate extraction confidence."""
    path = Path(pdf_path)
    if not path.is_file():
        raise OCRProcessingError("No se encontró el archivo.")

    text = _extract_text(path, content_type)
    tax_identifier, inferred_country = _find_tax_identifier(text)
    extracted = {
        "pais": _extract_country(text, inferred_country),
        "emisor": _extract_emitter(text),
        "folio": _extract_folio(text),
        "es_no_inscrita": _extract_unregistered_status(text),
        "identificador_tributario": tax_identifier,
        "periodo_tributario": _extract_period(text),
        "monto_total": _extract_amount(text),
        "tipo_certificado": _extract_certificate_type(text),
    }
    extracted.update({f"factor_{index}": 0.0 for index in range(8, 20)})
    extracted_count = sum(
        extracted[field] is not None
        for field in (
            "pais",
            "emisor",
            "identificador_tributario",
            "periodo_tributario",
            "monto_total",
            "tipo_certificado",
        )
    )
    quality = _text_quality(text)
    confidence = round(((extracted_count / 6) * 0.8 + quality * 0.2) * 100)

    logger.info(
        "Documento procesado: %s campos extraídos; calidad de texto %.2f; confianza %s",
        extracted_count,
        quality,
        confidence,
    )
    return {
        "datos_extraidos": extracted,
        "score_confianza": max(0, min(100, confidence)),
        "calidad_texto": round(quality * 100, 2),
    }
