import csv
import io
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from pymongo.errors import DuplicateKeyError, PyMongoError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.auth import get_current_user, record_audit, require_roles
from backend.database import (
    Usuario,
    calificaciones_tributarias,
    certificados_pdf,
    get_db,
    payloads_json,
)
from backend.ocr_service import OCRProcessingError, process_pdf
from backend.schemas import CalificacionTributaria, CalificacionTributariaPorMontos


logger = logging.getLogger(__name__)
router = APIRouter(tags=["certificados"])
UPLOADS_DIR = Path(__file__).resolve().parent / "uploads"
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
AUTO_APPROVAL_SCORE = 90
FACTOR_INDICES = range(8, 20)
AMOUNT_FIELDS = tuple(f"monto_{index}" for index in FACTOR_INDICES)
FACTOR_SUM_ERROR = "La suma de los factores del 8 al 19 no puede ser mayor a 1.0"
QUALIFICATIONS_PATH = "/api/calificaciones-tributarias"


class CorreccionesCertificado(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pais: str | None = Field(default=None, min_length=1, max_length=80)
    emisor: str | None = Field(default=None, min_length=1, max_length=180)
    identificador_tributario: str | None = Field(default=None, min_length=1, max_length=40)
    periodo_tributario: int | None = Field(default=None, ge=1900, le=2200)
    monto_total: float | None = Field(default=None, ge=0)
    tipo_certificado: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def require_correction(self) -> "CorreccionesCertificado":
        if not any(getattr(self, field) is not None for field in self.model_fields_set):
            raise ValueError("Debe enviar al menos un campo corregido.")
        return self


def _remove_saved_upload(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.exception("No se pudo eliminar el archivo incompleto: %s", path)


def _validate_qualification(
    data: dict[str, Any],
    mode: Literal["factor", "monto"],
) -> dict[str, Any]:
    model = CalificacionTributariaPorMontos if mode == "monto" else CalificacionTributaria
    try:
        qualification = model.model_validate(data)
    except ValidationError as exc:
        raise ValueError(str(exc)) from exc

    values = qualification.model_dump()
    if sum(values[f"factor_{index}"] for index in FACTOR_INDICES) > 1.0:
        raise ValueError(FACTOR_SUM_ERROR)
    return values


def _qualification_document(
    values: dict[str, Any],
    user: Usuario,
    mode: Literal["factor", "monto"],
) -> dict[str, Any]:
    return {
        **values,
        "corredor_id": user.id,
        "tipo_ingreso": mode,
        "fecha_actualizacion": datetime.now(timezone.utc),
    }


def _serialize_qualification(document: dict[str, Any]) -> dict[str, Any]:
    result = dict(document)
    result.pop("_id", None)
    return result


def _create_qualification(
    data: dict[str, Any],
    mode: Literal["factor", "monto"],
    user: Usuario,
) -> dict[str, Any]:
    try:
        values = _validate_qualification(data, mode)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    query = {
        "corredor_id": user.id,
        "folio": values["folio"],
        "emisor": values["emisor"],
    }
    try:
        if calificaciones_tributarias.find_one(query):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Ya existe una calificación con ese folio y emisor.",
            )
        document = {
            **_qualification_document(values, user, mode),
            "id_calificacion": str(uuid.uuid4()),
            "fecha_creacion": datetime.now(timezone.utc),
        }
        calificaciones_tributarias.insert_one(document)
        return _serialize_qualification(document)
    except HTTPException:
        raise
    except DuplicateKeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ya existe una calificación con ese folio y emisor.",
        ) from exc
    except PyMongoError as exc:
        logger.exception("Error creando la calificación tributaria.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No se pudo guardar la calificación tributaria.",
        ) from exc


def _update_qualification(
    id_calificacion: str,
    data: dict[str, Any],
    mode: Literal["factor", "monto"],
    user: Usuario,
) -> dict[str, Any]:
    try:
        values = _validate_qualification(data, mode)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    query = {"id_calificacion": id_calificacion, "corredor_id": user.id}
    update: dict[str, Any] = {
        "$set": _qualification_document(values, user, mode),
    }
    if mode == "factor":
        update["$unset"] = {field: "" for field in AMOUNT_FIELDS}
    try:
        result = calificaciones_tributarias.update_one(query, update)
        if result.matched_count == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Calificación tributaria no encontrada.",
            )
        document = calificaciones_tributarias.find_one(query)
        if document is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Calificación tributaria no encontrada.",
            )
        return _serialize_qualification(document)
    except HTTPException:
        raise
    except DuplicateKeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ya existe una calificación con ese folio y emisor.",
        ) from exc
    except PyMongoError as exc:
        logger.exception("Error actualizando la calificación %s.", id_calificacion)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No se pudo actualizar la calificación tributaria.",
        ) from exc


def _patch_qualification(
    id_calificacion: str,
    changes: dict[str, Any],
    user: Usuario,
) -> dict[str, Any]:
    query = {"id_calificacion": id_calificacion, "corredor_id": user.id}
    try:
        current = calificaciones_tributarias.find_one(query)
    except PyMongoError as exc:
        logger.exception("Error consultando la calificación %s.", id_calificacion)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No se pudo consultar la calificación tributaria.",
        ) from exc
    if current is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Calificación tributaria no encontrada.",
        )

    allowed_fields = {
        "emisor",
        "folio",
        "es_no_inscrita",
        "monto_total",
        *(f"factor_{index}" for index in FACTOR_INDICES),
        *AMOUNT_FIELDS,
    }
    unexpected_fields = set(changes) - allowed_fields
    if unexpected_fields:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Campos no permitidos: {', '.join(sorted(unexpected_fields))}.",
        )

    has_factor_changes = any(f"factor_{index}" in changes for index in FACTOR_INDICES)
    has_amount_changes = any(field in changes for field in AMOUNT_FIELDS)
    if has_factor_changes and has_amount_changes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Actualice factores o montos, no ambos en la misma operación.",
        )
    if has_amount_changes:
        mode: Literal["factor", "monto"] = "monto"
    elif has_factor_changes:
        mode = "factor"
    else:
        mode = "monto" if current.get("tipo_ingreso") == "monto" else "factor"

    values: dict[str, Any] = {
        "emisor": current["emisor"],
        "folio": current["folio"],
        "es_no_inscrita": current.get("es_no_inscrita", False),
        "monto_total": current["monto_total"],
    }
    if mode == "factor":
        values.update(
            {
                f"factor_{index}": current.get(f"factor_{index}", 0.0)
                for index in FACTOR_INDICES
            }
        )
    else:
        total = current["monto_total"]
        values.update(
            {
                field: current.get(
                    field,
                    round(current.get(f"factor_{index}", 0.0) * total, 8),
                )
                for index, field in zip(FACTOR_INDICES, AMOUNT_FIELDS)
            }
        )
    values.update(changes)
    return _update_qualification(id_calificacion, values, mode, user)


def _bulk_mode(
    row: dict[str, Any],
    requested_mode: Literal["factor", "monto"] | None,
) -> Literal["factor", "monto"]:
    if requested_mode:
        return requested_mode
    row_mode = row.get("modo", row.get("tipo_ingreso"))
    if isinstance(row_mode, str) and row_mode in {"monto", "montos"}:
        return "monto"
    if isinstance(row_mode, str) and row_mode in {"factor", "factores"}:
        return "factor"
    return "monto" if any(field in row for field in AMOUNT_FIELDS) else "factor"


async def _bulk_rows(request: Request) -> tuple[list[Any], Literal["factor", "monto"] | None]:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type == "application/json":
        body = await request.body()
        if len(body) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="El archivo supera el límite permitido.",
            )
        try:
            payload = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="El cuerpo JSON no es válido.",
            ) from exc
        if isinstance(payload, list):
            return payload, None
        if isinstance(payload, dict) and isinstance(payload.get("registros"), list):
            mode = payload.get("modo")
            return payload["registros"], mode if isinstance(mode, str) and mode in {"factor", "monto"} else None
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Envíe una lista JSON o un objeto con la propiedad 'registros'.",
        )

    if content_type == "text/csv":
        body = await request.body()
    elif content_type == "multipart/form-data":
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Debe adjuntar un archivo CSV en el campo 'file'.",
            )
        body = await upload.read(MAX_UPLOAD_BYTES + 1)
    else:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="La carga masiva debe ser JSON o CSV.",
        )

    if len(body) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="El archivo supera el límite permitido.",
        )
    try:
        reader = csv.DictReader(io.StringIO(body.decode("utf-8-sig")))
        if not reader.fieldnames:
            raise ValueError("El CSV no contiene encabezados.")
        rows = [
            {key: value for key, value in row.items() if key and value not in (None, "")}
            for row in reader
        ]
    except (UnicodeDecodeError, csv.Error, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"No se pudo leer el CSV: {exc}",
        ) from exc
    return rows, None


@router.get(QUALIFICATIONS_PATH)
def list_tax_qualifications(
    es_no_inscrita: bool | None = Query(default=None),
    user: Usuario = Depends(require_roles("Corredor")),
) -> list[dict[str, Any]]:
    query: dict[str, Any] = {"corredor_id": user.id}
    if es_no_inscrita is not None:
        query["es_no_inscrita"] = es_no_inscrita
    try:
        records = calificaciones_tributarias.find(query).sort("emisor", 1)
        return [_serialize_qualification(record) for record in records]
    except PyMongoError as exc:
        logger.exception("Error consultando las calificaciones tributarias del corredor %s.", user.id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No se pudieron consultar las calificaciones tributarias.",
        ) from exc


@router.get(f"{QUALIFICATIONS_PATH}/{{id_calificacion}}")
def get_tax_qualification(
    id_calificacion: str,
    user: Usuario = Depends(require_roles("Corredor")),
) -> dict[str, Any]:
    try:
        record = calificaciones_tributarias.find_one(
            {"id_calificacion": id_calificacion, "corredor_id": user.id}
        )
    except PyMongoError as exc:
        logger.exception("Error consultando la calificación %s.", id_calificacion)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No se pudo consultar la calificación tributaria.",
        ) from exc
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Calificación tributaria no encontrada.",
        )
    return _serialize_qualification(record)


@router.post(f"{QUALIFICATIONS_PATH}/factores", status_code=status.HTTP_201_CREATED)
def create_tax_qualification_by_factors(
    qualification: CalificacionTributaria,
    user: Usuario = Depends(require_roles("Corredor")),
) -> dict[str, Any]:
    return _create_qualification(qualification.model_dump(), "factor", user)


@router.post(f"{QUALIFICATIONS_PATH}/montos", status_code=status.HTTP_201_CREATED)
def create_tax_qualification_by_amounts(
    qualification: CalificacionTributariaPorMontos,
    user: Usuario = Depends(require_roles("Corredor")),
) -> dict[str, Any]:
    return _create_qualification(qualification.model_dump(), "monto", user)


@router.put(f"{QUALIFICATIONS_PATH}/{{id_calificacion}}/factores")
def update_tax_qualification_by_factors(
    id_calificacion: str,
    qualification: CalificacionTributaria,
    user: Usuario = Depends(require_roles("Corredor")),
) -> dict[str, Any]:
    return _update_qualification(id_calificacion, qualification.model_dump(), "factor", user)


@router.put(f"{QUALIFICATIONS_PATH}/{{id_calificacion}}/montos")
def update_tax_qualification_by_amounts(
    id_calificacion: str,
    qualification: CalificacionTributariaPorMontos,
    user: Usuario = Depends(require_roles("Corredor")),
) -> dict[str, Any]:
    return _update_qualification(id_calificacion, qualification.model_dump(), "monto", user)


@router.patch(f"{QUALIFICATIONS_PATH}/{{id_calificacion}}")
def patch_tax_qualification(
    id_calificacion: str,
    changes: dict[str, Any],
    user: Usuario = Depends(require_roles("Corredor")),
) -> dict[str, Any]:
    if not changes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Debe enviar al menos un campo para actualizar.",
        )
    return _patch_qualification(id_calificacion, changes, user)


@router.delete(
    f"{QUALIFICATIONS_PATH}/{{id_calificacion}}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_tax_qualification(
    id_calificacion: str,
    user: Usuario = Depends(require_roles("Corredor")),
) -> None:
    try:
        result = calificaciones_tributarias.delete_one(
            {"id_calificacion": id_calificacion, "corredor_id": user.id}
        )
    except PyMongoError as exc:
        logger.exception("Error eliminando la calificación %s.", id_calificacion)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No se pudo eliminar la calificación tributaria.",
        ) from exc
    if result.deleted_count == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Calificación tributaria no encontrada.",
        )


@router.post(f"{QUALIFICATIONS_PATH}/carga-masiva")
async def bulk_upsert_tax_qualifications(
    request: Request,
    modo: Literal["factor", "monto"] | None = Query(default=None),
    user: Usuario = Depends(require_roles("Corredor")),
) -> dict[str, Any]:
    rows, body_mode = await _bulk_rows(request)
    selected_mode = modo or body_mode
    created = updated = rejected = 0
    errors: list[dict[str, Any]] = []

    for row_number, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            rejected += 1
            errors.append({"fila": row_number, "error": "Cada fila debe ser un objeto JSON."})
            continue
        row_mode = _bulk_mode(row, selected_mode)
        try:
            values = _validate_qualification(row, row_mode)
        except ValueError as exc:
            rejected += 1
            errors.append({"fila": row_number, "error": str(exc)})
            continue

        query = {
            "corredor_id": user.id,
            "folio": values["folio"],
            "emisor": values["emisor"],
        }
        now = datetime.now(timezone.utc)
        update: dict[str, Any] = {
            "$set": _qualification_document(values, user, row_mode),
            "$setOnInsert": {
                "id_calificacion": str(uuid.uuid4()),
                "fecha_creacion": now,
            },
        }
        if row_mode == "factor":
            update["$unset"] = {field: "" for field in AMOUNT_FIELDS}
        try:
            try:
                result = calificaciones_tributarias.update_one(query, update, upsert=True)
            except DuplicateKeyError:
                result = calificaciones_tributarias.update_one(query, update, upsert=False)
            if result.upserted_id is not None:
                created += 1
            else:
                updated += 1
        except PyMongoError as exc:
            logger.exception(
                "Error procesando carga masiva de calificaciones para el corredor %s.",
                user.id,
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="No se pudo completar la carga masiva.",
            ) from exc

    if rejected and not created and not updated:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "creados": created,
                "actualizados": updated,
                "rechazados": rejected,
                "errores": errors,
            },
        )

    return {
        "creados": created,
        "actualizados": updated,
        "rechazados": rejected,
        "errores": errors,
    }


@router.post("/api/certificados/upload", status_code=status.HTTP_201_CREATED)
def upload_certificate(
    file: UploadFile = File(...),
    user: Usuario = Depends(require_roles("Corredor", "Administrador")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    filename = file.filename or ""
    extension = Path(filename).suffix.lower()
    supported_types = {
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }
    if extension not in supported_types:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="El archivo debe ser PDF o una imagen PNG, JPG, JPEG o WEBP.",
        )
    content_type = (file.content_type or "").split(";", 1)[0].strip().lower()
    if content_type != supported_types[extension]:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="El tipo MIME del archivo no coincide con su extensión.",
        )

    try:
        content = file.file.read(MAX_UPLOAD_BYTES + 1)
    finally:
        file.file.close()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"El archivo supera el límite de {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
        )
    if extension == ".pdf" and (not content or b"%PDF-" not in content[:1024]):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El contenido no es un PDF válido.")

    certificate_id = str(uuid.uuid4())
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    file_path = UPLOADS_DIR / f"{certificate_id}{extension}"
    try:
        file_path.write_bytes(content)
    except OSError as exc:
        _remove_saved_upload(file_path)
        logger.exception("No se pudo guardar el archivo cargado.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="No se pudo guardar el archivo.",
        ) from exc

    started_at = time.perf_counter()
    completed = False
    try:
        extraction = process_pdf(file_path, content_type=content_type)
        processing_seconds = round(time.perf_counter() - started_at, 6)
        score = extraction["score_confianza"]
        state = (
            "APROBADO_AUTOMATICO"
            if score >= AUTO_APPROVAL_SCORE
            else "PENDIENTE_EXCEPCION"
        )
        timestamp = datetime.now(timezone.utc)
        certificate = {
            "id_certificado": certificate_id,
            "emisor": extraction["datos_extraidos"]["emisor"],
            "pais": extraction["datos_extraidos"]["pais"],
            "ruta_archivo": str(file_path),
            "estado": state,
            "fecha_subida": timestamp,
            "tiempo_procesamiento_seg": processing_seconds,
        }
        payload = {
            "id_certificado": certificate_id,
            "datos_extraidos_ia": extraction["datos_extraidos"],
            "score_confianza": score,
            "validado_por": None,
        }

        certificados_pdf.insert_one(certificate)
        payloads_json.insert_one(payload)
        record_audit(
            db,
            user.id,
            "ingesta_certificado",
            f"id={certificate_id}; estado={state}; score={score}",
        )
        completed = True
    except OCRProcessingError as exc:
        error_status = (
            status.HTTP_503_SERVICE_UNAVAILABLE
            if exc.configuration_error
            else status.HTTP_422_UNPROCESSABLE_ENTITY
        )
        raise HTTPException(status_code=error_status, detail=str(exc)) from exc
    except (PyMongoError, SQLAlchemyError) as exc:
        logger.exception("Error guardando el certificado %s.", certificate_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No se pudo guardar el certificado en las bases de datos.",
        ) from exc
    except OSError as exc:
        logger.exception("Error guardando el archivo del certificado %s.", certificate_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="No se pudo guardar el archivo del certificado.",
        ) from exc
    finally:
        if not completed:
            for collection in (payloads_json, certificados_pdf):
                try:
                    collection.delete_one({"id_certificado": certificate_id})
                except PyMongoError:
                    logger.exception(
                        "No se pudo revertir la persistencia del certificado %s.",
                        certificate_id,
                    )
            _remove_saved_upload(file_path)

    return {
        "id_certificado": certificate_id,
        "estado": state,
        "score_confianza": score,
        "tiempo_procesamiento_seg": processing_seconds,
        "datos_extraidos": extraction["datos_extraidos"],
    }


@router.get("/api/certificados/")
def list_certificates(
    estado: Literal["APROBADO_AUTOMATICO", "PENDIENTE_EXCEPCION", "APROBADO_MANUAL"] | None = Query(
        default=None
    ),
    _: Usuario = Depends(get_current_user),
) -> list[dict[str, Any]]:
    query = {"estado": estado} if estado else {}
    try:
        certificates = certificados_pdf.find(query).sort("fecha_subida", -1)
        results = []
        for certificate in certificates:
            certificate.pop("_id", None)
            payload = payloads_json.find_one(
                {"id_certificado": certificate["id_certificado"]},
                {"_id": 0},
            )
            certificate["payload"] = payload
            results.append(certificate)
        return results
    except PyMongoError as exc:
        logger.exception("Error consultando certificados en MongoDB.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No se pudieron consultar los certificados.",
        ) from exc


@router.get("/api/certificados/{id_certificado}/archivo")
def get_certificate_file(
    id_certificado: str,
    _: Usuario = Depends(get_current_user),
) -> FileResponse:
    try:
        certificate = certificados_pdf.find_one(
            {"id_certificado": id_certificado},
            {"_id": 0, "ruta_archivo": 1},
        )
    except PyMongoError as exc:
        logger.exception("Error buscando el certificado %s.", id_certificado)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No se pudo consultar el certificado.",
        ) from exc
    if certificate is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Certificado no encontrado.")

    stored_name = Path(certificate["ruta_archivo"]).name
    file_path = UPLOADS_DIR / stored_name
    if file_path.parent.resolve() != UPLOADS_DIR.resolve() or not file_path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="El archivo no está disponible.")
    extension = file_path.suffix.lower()
    media_type = {
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }.get(extension)
    if media_type is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="El archivo no está disponible.")
    return FileResponse(
        path=file_path,
        media_type=media_type,
        filename=f"{id_certificado}{extension}",
    )


@router.put("/api/certificados/{id_certificado}/aprobar")
def approve_certificate(
    id_certificado: str,
    corrections: CorreccionesCertificado,
    user: Usuario = Depends(require_roles("Analista", "Administrador")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    payload_updated = False
    certificate_updated = False
    try:
        certificate = certificados_pdf.find_one({"id_certificado": id_certificado})
        payload = payloads_json.find_one({"id_certificado": id_certificado})
        if certificate is None or payload is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Certificado o payload no encontrado.",
            )

        corrected_fields = corrections.model_dump(exclude_unset=True, exclude_none=True)
        updated_data = dict(payload.get("datos_extraidos_ia") or {})
        updated_data.update(corrected_fields)
        payloads_json.update_one(
            {"id_certificado": id_certificado},
            {
                "$set": {
                    "datos_extraidos_ia": updated_data,
                    "validado_por": user.email,
                }
            },
        )
        payload_updated = True
        certificados_pdf.update_one(
            {"id_certificado": id_certificado},
            {"$set": {"estado": "APROBADO_MANUAL"}},
        )
        certificate_updated = True
        record_audit(
            db,
            user.id,
            "aprobacion_manual_certificado",
            f"id={id_certificado}; campos={','.join(sorted(corrected_fields))}",
        )
    except HTTPException:
        raise
    except (PyMongoError, SQLAlchemyError) as exc:
        rollback_failed = False
        try:
            if payload_updated:
                payloads_json.update_one(
                    {"id_certificado": id_certificado},
                    {
                        "$set": {
                            "datos_extraidos_ia": payload.get("datos_extraidos_ia", {}),
                            "validado_por": payload.get("validado_por"),
                        }
                    },
                )
            if certificate_updated:
                certificados_pdf.update_one(
                    {"id_certificado": id_certificado},
                    {"$set": {"estado": certificate.get("estado")}},
                )
        except PyMongoError:
            rollback_failed = True
            logger.exception("No se pudo revertir la aprobación %s.", id_certificado)
        logger.exception("Error actualizando el certificado %s.", id_certificado)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "No se pudo actualizar el certificado; la restauración automática falló."
                if rollback_failed
                else "No se pudo actualizar el certificado y se restauraron los cambios."
            ),
        ) from exc

    return {
        "id_certificado": id_certificado,
        "estado": "APROBADO_MANUAL",
        "datos_extraidos": updated_data,
        "validado_por": user.email,
    }


@router.get("/api/dashboard/metricas")
def dashboard_metrics(
    _: Usuario = Depends(get_current_user),
) -> dict[str, int | float]:
    try:
        total = certificados_pdf.count_documents({})
        automatic = certificados_pdf.count_documents({"estado": "APROBADO_AUTOMATICO"})
        exceptions = certificados_pdf.count_documents({"estado": "PENDIENTE_EXCEPCION"})
        score_results = list(
            payloads_json.aggregate(
                [
                    {
                        "$group": {
                            "_id": None,
                            "precision_promedio": {"$avg": "$score_confianza"},
                        }
                    }
                ]
            )
        )
        time_results = list(
            certificados_pdf.aggregate(
                [
                    {
                        "$group": {
                            "_id": None,
                            "tiempo_promedio": {"$avg": "$tiempo_procesamiento_seg"},
                        }
                    }
                ]
            )
        )
    except PyMongoError as exc:
        logger.exception("Error calculando métricas en MongoDB.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No se pudieron calcular las métricas.",
        ) from exc

    precision = score_results[0].get("precision_promedio") if score_results else 0
    average_time = time_results[0].get("tiempo_promedio") if time_results else 0
    return {
        "total_procesados": total,
        "porcentaje_aprobacion_automatica": round(automatic / total * 100, 2) if total else 0,
        "porcentaje_en_excepciones": round(exceptions / total * 100, 2) if total else 0,
        "precision_promedio": round(precision or 0, 2),
        "tiempo_promedio_procesamiento_seg": round(average_time or 0, 6),
    }
