import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pymongo.errors import PyMongoError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.auth import get_current_user, record_audit, require_roles
from backend.database import (
    Usuario,
    certificados_pdf,
    get_db,
    payloads_json,
)
from backend.ocr_service import OCRProcessingError, process_pdf


logger = logging.getLogger(__name__)
router = APIRouter(tags=["certificados"])
UPLOADS_DIR = Path(__file__).resolve().parent / "uploads"
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
AUTO_APPROVAL_SCORE = 90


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
        logger.exception("No se pudo eliminar el PDF incompleto: %s", path)


@router.post("/api/certificados/upload", status_code=status.HTTP_201_CREATED)
def upload_certificate(
    file: UploadFile = File(...),
    user: Usuario = Depends(require_roles("Corredor", "Administrador")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    filename = file.filename or ""
    if Path(filename).suffix.lower() != ".pdf":
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="El archivo debe tener extensión .pdf.")
    if (file.content_type or "").split(";", 1)[0].strip().lower() != "application/pdf":
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="El tipo MIME del archivo debe ser application/pdf.",
        )

    try:
        content = file.file.read(MAX_UPLOAD_BYTES + 1)
    finally:
        file.file.close()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"El PDF supera el límite de {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
        )
    if not content or b"%PDF-" not in content[:1024]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El contenido no es un PDF válido.")

    certificate_id = str(uuid.uuid4())
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    file_path = UPLOADS_DIR / f"{certificate_id}.pdf"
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
        extraction = process_pdf(file_path)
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
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="El archivo PDF no está disponible.")
    return FileResponse(
        path=file_path,
        media_type="application/pdf",
        filename=f"{id_certificado}.pdf",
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
