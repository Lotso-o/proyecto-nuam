import copy
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.main as main_module
import backend.routes_certificados as certificate_routes
from backend.auth import hash_password
from backend.database import Auditoria, Base, RolPermiso, Usuario, get_db
from backend.generar_pdfs_prueba import DEMO_PDF_DIR, generate_pdfs
from backend.ocr_service import process_pdf
from backend.schemas import CalificacionTributaria, CalificacionTributariaPorMontos


class MemoryCursor(list[dict[str, Any]]):
    def sort(self, key: str, direction: int) -> "MemoryCursor":
        super().sort(key=lambda document: document.get(key), reverse=direction < 0)
        return self


class MemoryCollection:
    def __init__(self) -> None:
        self.documents: list[dict[str, Any]] = []

    def clear(self) -> None:
        self.documents.clear()

    def insert_one(self, document: dict[str, Any]) -> None:
        self.documents.append(copy.deepcopy(document))

    def find_one(
        self,
        query: dict[str, Any],
        projection: dict[str, int] | None = None,
    ) -> dict[str, Any] | None:
        document = next(
            (
                item
                for item in self.documents
                if all(item.get(key) == value for key, value in query.items())
            ),
            None,
        )
        if document is None:
            return None

        result = copy.deepcopy(document)
        if projection:
            included_fields = {
                key for key, include in projection.items() if include and key != "_id"
            }
            if included_fields:
                result = {key: value for key, value in result.items() if key in included_fields}
            if projection.get("_id") == 0:
                result.pop("_id", None)
        return result

    def find(self, query: dict[str, Any]) -> MemoryCursor:
        return MemoryCursor(
            copy.deepcopy(document)
            for document in self.documents
            if all(document.get(key) == value for key, value in query.items())
        )

    def update_one(
        self,
        query: dict[str, Any],
        update: dict[str, Any],
        upsert: bool = False,
    ) -> SimpleNamespace:
        document = next(
            (
                item
                for item in self.documents
                if all(item.get(key) == value for key, value in query.items())
            ),
            None,
        )
        if document is None and upsert:
            document = copy.deepcopy(query)
            document.update(copy.deepcopy(update.get("$setOnInsert", {})))
            document.update(copy.deepcopy(update.get("$set", {})))
            self.documents.append(document)
            return SimpleNamespace(matched_count=0, upserted_id="inserted")
        if document is None:
            return SimpleNamespace(matched_count=0, upserted_id=None)
        document.update(copy.deepcopy(update.get("$set", {})))
        for key in update.get("$unset", {}):
            document.pop(key, None)
        return SimpleNamespace(matched_count=1, upserted_id=None)

    def delete_one(self, query: dict[str, Any]) -> SimpleNamespace:
        original_count = len(self.documents)
        self.documents[:] = [
            document
            for document in self.documents
            if not all(document.get(key) == value for key, value in query.items())
        ]
        return SimpleNamespace(deleted_count=original_count - len(self.documents))

    def count_documents(self, query: dict[str, Any]) -> int:
        return sum(
            all(document.get(key) == value for key, value in query.items())
            for document in self.documents
        )

    def aggregate(self, pipeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
        group = pipeline[0]["$group"]
        result_name, aggregate = next(
            (key, value) for key, value in group.items() if key != "_id"
        )
        field_name = aggregate["$avg"].removeprefix("$")
        values = [
            document[field_name]
            for document in self.documents
            if isinstance(document.get(field_name), (int, float))
        ]
        if not values:
            return []
        return [{result_name: sum(values) / len(values)}]


class TestSistemaQA(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not all((DEMO_PDF_DIR / filename).is_file() for filename in (
            "01_certificado_chile_ok.pdf",
            "02_certificado_colombia_ok.pdf",
            "03_certificado_peru_excepcion.pdf",
            "04_chile_formato_tabla_sii.pdf",
            "05_colombia_formato_carta_dian.pdf",
            "06_peru_boleta_incompleta_excepcion.pdf",
        )):
            generate_pdfs()

        cls.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        cls.SessionFactory = sessionmaker(
            bind=cls.engine,
            autoflush=False,
            expire_on_commit=False,
        )
        cls.certificates = MemoryCollection()
        cls.payloads = MemoryCollection()
        cls.qualifications = MemoryCollection()
        cls.originals = {
            "initialize_postgres": main_module.initialize_postgres,
            "initialize_mongodb": main_module.initialize_mongodb,
            "seed_default_data": main_module.seed_default_data,
            "certificados_pdf": certificate_routes.certificados_pdf,
            "payloads_json": certificate_routes.payloads_json,
            "calificaciones_tributarias": certificate_routes.calificaciones_tributarias,
            "uploads_dir": certificate_routes.UPLOADS_DIR,
            "dependency_overrides": dict(main_module.app.dependency_overrides),
        }
        main_module.initialize_postgres = lambda: None
        main_module.initialize_mongodb = lambda: None
        main_module.seed_default_data = lambda: None
        certificate_routes.certificados_pdf = cls.certificates
        certificate_routes.payloads_json = cls.payloads
        certificate_routes.calificaciones_tributarias = cls.qualifications

        def override_get_db():
            with cls.SessionFactory() as db:
                yield db

        main_module.app.dependency_overrides[get_db] = override_get_db
        cls.password_hash = hash_password("Pass1234!")

    @classmethod
    def tearDownClass(cls) -> None:
        main_module.initialize_postgres = cls.originals["initialize_postgres"]
        main_module.initialize_mongodb = cls.originals["initialize_mongodb"]
        main_module.seed_default_data = cls.originals["seed_default_data"]
        certificate_routes.certificados_pdf = cls.originals["certificados_pdf"]
        certificate_routes.payloads_json = cls.originals["payloads_json"]
        certificate_routes.calificaciones_tributarias = cls.originals["calificaciones_tributarias"]
        certificate_routes.UPLOADS_DIR = cls.originals["uploads_dir"]
        main_module.app.dependency_overrides.clear()
        main_module.app.dependency_overrides.update(cls.originals["dependency_overrides"])
        cls.engine.dispose()

    def setUp(self) -> None:
        Base.metadata.drop_all(bind=self.engine)
        Base.metadata.create_all(bind=self.engine)
        self.certificates.clear()
        self.payloads.clear()
        self.qualifications.clear()
        self.upload_directory = tempfile.TemporaryDirectory(prefix="nuam-qa-uploads-")
        certificate_routes.UPLOADS_DIR = Path(self.upload_directory.name)

        with self.SessionFactory() as db:
            db.add_all(
                [
                    RolPermiso(rol_id=1, nombre_rol="Administrador", permisos_rbac={}),
                    RolPermiso(rol_id=2, nombre_rol="Analista", permisos_rbac={}),
                    RolPermiso(rol_id=3, nombre_rol="Corredor", permisos_rbac={}),
                ]
            )
            db.flush()
            db.add_all(
                [
                    Usuario(
                        nombre="Administrador QA",
                        email="admin@nuam.cl",
                        password_hash=self.password_hash,
                        rol_id=1,
                    ),
                    Usuario(
                        nombre="Analista QA",
                        email="analista@nuam.cl",
                        password_hash=self.password_hash,
                        rol_id=2,
                    ),
                    Usuario(
                        nombre="Corredor QA",
                        email="corredor@nuam.cl",
                        password_hash=self.password_hash,
                        rol_id=3,
                    ),
                    Usuario(
                        nombre="Segundo Corredor QA",
                        email="corredor2@nuam.cl",
                        password_hash=self.password_hash,
                        rol_id=3,
                    ),
                ]
            )
            db.commit()

        self.client = TestClient(main_module.app)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        certificate_routes.UPLOADS_DIR = self.originals["uploads_dir"]
        self.upload_directory.cleanup()

    def login(self, email: str) -> dict[str, str]:
        response = self.client.post(
            "/api/auth/login",
            json={"email": email, "password": "Pass1234!"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    def upload_demo_pdf(self, filename: str, role_email: str) -> dict[str, Any]:
        pdf_path = DEMO_PDF_DIR / filename
        response = self.client.post(
            "/api/certificados/upload",
            headers=self.login(role_email),
            files={"file": (pdf_path.name, pdf_path.read_bytes(), "application/pdf")},
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_chile_certificate_extracts_required_fields_and_auto_approves(self) -> None:
        pdf_path = DEMO_PDF_DIR / "01_certificado_chile_ok.pdf"
        result = process_pdf(pdf_path)
        data = result["datos_extraidos"]
        self.assertEqual(data["pais"], "Chile")
        self.assertEqual(data["emisor"], "Bolsa Comercio Santiago / Corredora Andes")
        self.assertEqual(data["identificador_tributario"], "76.543.210-K")
        self.assertEqual(data["periodo_tributario"], 2026)
        self.assertEqual(data["monto_total"], 14850000)
        self.assertEqual(data["tipo_certificado"], "Dividendos")
        self.assertGreaterEqual(result["score_confianza"], 90)

        uploaded = self.upload_demo_pdf(pdf_path.name, "corredor@nuam.cl")
        self.assertEqual(uploaded["estado"], "APROBADO_AUTOMATICO")
        self.assertEqual(data["factor_8"], 0.0)
        self.assertEqual(data["factor_19"], 0.0)

    def test_colombia_certificate_maps_heterogeneous_tax_fields(self) -> None:
        pdf_path = DEMO_PDF_DIR / "02_certificado_colombia_ok.pdf"
        result = process_pdf(pdf_path)
        data = result["datos_extraidos"]
        self.assertEqual(data["pais"], "Colombia")
        self.assertEqual(data["emisor"], "Bolsa de Valores de Colombia / Corredora Bogotá")
        self.assertEqual(data["identificador_tributario"], "900.123.456-7")
        self.assertEqual(data["periodo_tributario"], 2026)
        self.assertEqual(data["monto_total"], 42300000)
        self.assertEqual(data["tipo_certificado"], "Enajenación")
        self.assertGreaterEqual(result["score_confianza"], 90)

        uploaded = self.upload_demo_pdf(pdf_path.name, "admin@nuam.cl")
        self.assertEqual(uploaded["estado"], "APROBADO_AUTOMATICO")

    def test_peru_exception_can_be_approved_manually(self) -> None:
        pdf_path = DEMO_PDF_DIR / "03_certificado_peru_excepcion.pdf"
        result = process_pdf(pdf_path)
        self.assertLess(result["score_confianza"], 90)
        self.assertIsNone(result["datos_extraidos"]["identificador_tributario"])
        self.assertIsNone(result["datos_extraidos"]["monto_total"])

        uploaded = self.upload_demo_pdf(pdf_path.name, "corredor@nuam.cl")
        self.assertEqual(uploaded["estado"], "PENDIENTE_EXCEPCION")
        certificate_id = uploaded["id_certificado"]

        approval = self.client.put(
            f"/api/certificados/{certificate_id}/aprobar",
            headers=self.login("analista@nuam.cl"),
            json={
                "identificador_tributario": "20123456789",
                "monto_total": 4230000,
            },
        )
        self.assertEqual(approval.status_code, 200, approval.text)
        self.assertEqual(approval.json()["estado"], "APROBADO_MANUAL")
        self.assertEqual(approval.json()["validado_por"], "analista@nuam.cl")

        approved = self.client.get(
            "/api/certificados/?estado=APROBADO_MANUAL",
            headers=self.login("analista@nuam.cl"),
        )
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(len(approved.json()), 1)
        self.assertEqual(
            approved.json()[0]["payload"]["datos_extraidos_ia"]["identificador_tributario"],
            "20123456789",
        )
        with self.SessionFactory() as db:
            audit = db.scalar(
                select(Auditoria).where(
                    Auditoria.accion == "aprobacion_manual_certificado"
                )
            )
            self.assertIsNotNone(audit)

    def test_sii_table_and_dian_letter_extract_and_auto_approve(self) -> None:
        cases = (
            (
                "04_chile_formato_tabla_sii.pdf",
                "Chile",
                "LarrainVial Corredores de Bolsa S.A.",
                "96.789.450-3",
                "Dividendos",
                4850000,
            ),
            (
                "05_colombia_formato_carta_dian.pdf",
                "Colombia",
                "Valores Bancolombia S.A.",
                "890.903.938-8",
                "Retenciones",
                124500000,
            ),
        )
        for filename, country, emitter, identifier, certificate_type, amount in cases:
            with self.subTest(filename=filename):
                result = process_pdf(DEMO_PDF_DIR / filename)
                data = result["datos_extraidos"]
                self.assertEqual(data["pais"], country)
                self.assertEqual(data["emisor"], emitter)
                self.assertEqual(data["identificador_tributario"], identifier)
                self.assertEqual(data["periodo_tributario"], 2026)
                self.assertEqual(data["tipo_certificado"], certificate_type)
                self.assertEqual(data["monto_total"], amount)
                self.assertGreater(result["score_confianza"], 90)

                uploaded = self.upload_demo_pdf(filename, "corredor@nuam.cl")
                self.assertEqual(uploaded["estado"], "APROBADO_AUTOMATICO")

    def test_sunat_incomplete_receipt_remains_pending_exception(self) -> None:
        filename = "06_peru_boleta_incompleta_excepcion.pdf"
        result = process_pdf(DEMO_PDF_DIR / filename)
        data = result["datos_extraidos"]
        self.assertEqual(data["pais"], "Perú")
        self.assertEqual(data["identificador_tributario"], "20100130204")
        self.assertEqual(data["periodo_tributario"], 2026)
        self.assertEqual(data["tipo_certificado"], "Dividendos")
        self.assertIsNone(data["monto_total"])
        self.assertLess(result["score_confianza"], 90)

        uploaded = self.upload_demo_pdf(filename, "corredor@nuam.cl")
        self.assertEqual(uploaded["estado"], "PENDIENTE_EXCEPCION")

    def test_pdf_generator_does_not_overwrite_existing_originals(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nuam-demo-pdfs-") as directory:
            output_dir = Path(directory)
            originals = (
                "01_certificado_chile_ok.pdf",
                "02_certificado_colombia_ok.pdf",
                "03_certificado_peru_excepcion.pdf",
            )
            original_bytes = {}
            for filename in originals:
                content = f"original:{filename}".encode()
                (output_dir / filename).write_bytes(content)
                original_bytes[filename] = content

            generated = generate_pdfs(output_dir)

            for filename, content in original_bytes.items():
                self.assertEqual((output_dir / filename).read_bytes(), content)
            self.assertTrue(all(path.is_file() for path in generated))
            self.assertEqual(len(generated), 6)

    def test_rbac_and_pdf_upload_validation(self) -> None:
        corridor_headers = self.login("corredor@nuam.cl")
        approval = self.client.put(
            "/api/certificados/not-a-real-id/aprobar",
            headers=corridor_headers,
            json={"monto_total": 1000},
        )
        self.assertEqual(approval.status_code, 403)

        executable = self.client.post(
            "/api/certificados/upload",
            headers=corridor_headers,
            files={"file": ("malicioso.exe", b"MZ executable", "application/pdf")},
        )
        self.assertEqual(executable.status_code, 415)

        renamed_text = self.client.post(
            "/api/certificados/upload",
            headers=corridor_headers,
            files={"file": ("certificado.pdf", b"texto plano", "text/plain")},
        )
        self.assertEqual(renamed_text.status_code, 415)

        disguised_executable = self.client.post(
            "/api/certificados/upload",
            headers=corridor_headers,
            files={"file": ("documento.pdf", b"MZ executable", "application/pdf")},
        )
        self.assertEqual(disguised_executable.status_code, 400)

    def test_image_upload_uses_ocr_and_returns_tax_factor_fields(self) -> None:
        image_buffer = io.BytesIO()
        Image.new("RGB", (20, 20), color="white").save(image_buffer, format="PNG")

        with patch(
            "backend.ocr_service.pytesseract.image_to_string",
            return_value="Emisor: Corredora de Prueba\nFolio: ABC-123\nMonto total: 1000",
        ):
            response = self.client.post(
                "/api/certificados/upload",
                headers=self.login("corredor@nuam.cl"),
                files={"file": ("calificacion.png", image_buffer.getvalue(), "image/png")},
            )

        self.assertEqual(response.status_code, 201, response.text)
        extracted = response.json()["datos_extraidos"]
        self.assertEqual(extracted["emisor"], "Corredora de Prueba")
        self.assertEqual(extracted["folio"], "ABC-123")
        self.assertEqual(extracted["monto_total"], 1000)
        self.assertTrue(all(extracted[f"factor_{index}"] == 0.0 for index in range(8, 20)))

    def test_tax_qualification_factor_validation_and_amount_calculation(self) -> None:
        qualification = CalificacionTributaria(
            emisor="Emisor",
            folio="123",
            monto_total=100,
            factor_8=0.6,
            factor_9=0.4,
        )
        self.assertFalse(qualification.es_no_inscrita)

        with self.assertRaisesRegex(
            ValidationError,
            "La suma de los factores del 8 al 19 no puede ser mayor a 1.0",
        ):
            CalificacionTributaria(
                emisor="Emisor",
                folio="123",
                monto_total=100,
                factor_8=0.7,
                factor_9=0.31,
            )

        by_amount = CalificacionTributariaPorMontos(
            emisor="Emisor",
            folio="123",
            monto_total=100,
            monto_8=12.3456789,
            monto_9=20,
        )
        self.assertEqual(by_amount.factor_8, 0.12345679)
        self.assertEqual(by_amount.factor_9, 0.2)

    def test_tax_qualification_records_are_isolated_by_corridor(self) -> None:
        master_certificate = {
            "id_certificado": "registro-maestro",
            "folio": "F-MAESTRO",
            "emisor": "Emisor maestro",
            "estado": "APROBADO_MANUAL",
        }
        self.certificates.insert_one(master_certificate)
        master_snapshot = copy.deepcopy(self.certificates.documents)
        self.payloads.insert_one(
            {
                "id_certificado": "registro-maestro",
                "datos_extraidos_ia": {"folio": "F-MAESTRO"},
            }
        )
        master_payload_snapshot = copy.deepcopy(self.payloads.documents)
        qualification = {
            "emisor": "Emisor A",
            "folio": "F-100",
            "monto_total": 1000,
            "factor_8": 0.5,
            "es_no_inscrita": True,
        }
        created = self.client.post(
            "/api/calificaciones-tributarias/factores",
            headers=self.login("corredor@nuam.cl"),
            json=qualification,
        )
        self.assertEqual(created.status_code, 201, created.text)
        qualification_id = created.json()["id_calificacion"]
        self.assertTrue(created.json()["es_no_inscrita"])
        self.assertIn("corredor_id", created.json())

        other_created = self.client.post(
            "/api/calificaciones-tributarias/factores",
            headers=self.login("corredor2@nuam.cl"),
            json=qualification,
        )
        self.assertEqual(other_created.status_code, 201, other_created.text)

        own_list = self.client.get(
            "/api/calificaciones-tributarias?es_no_inscrita=true",
            headers=self.login("corredor@nuam.cl"),
        )
        other_list = self.client.get(
            "/api/calificaciones-tributarias",
            headers=self.login("corredor2@nuam.cl"),
        )
        self.assertEqual(len(own_list.json()), 1)
        self.assertEqual(len(other_list.json()), 1)
        for records in (own_list.json(), other_list.json()):
            self.assertEqual(records[0]["emisor"], "Emisor A")
            self.assertEqual(records[0]["folio"], "F-100")
            self.assertEqual(records[0]["factor_8"], 0.5)
            self.assertTrue(records[0]["es_no_inscrita"])
        self.assertNotEqual(
            own_list.json()[0]["corredor_id"],
            other_list.json()[0]["corredor_id"],
        )

        owner_update = self.client.put(
            f"/api/calificaciones-tributarias/{qualification_id}/factores",
            headers=self.login("corredor@nuam.cl"),
            json={**qualification, "factor_8": 0.75},
        )
        self.assertEqual(owner_update.status_code, 200, owner_update.text)

        bulk_update = self.client.post(
            "/api/calificaciones-tributarias/carga-masiva",
            headers=self.login("corredor@nuam.cl"),
            json=[
                {
                    **qualification,
                    "factor_8": 0.8,
                }
            ],
        )
        self.assertEqual(bulk_update.status_code, 200, bulk_update.text)
        self.assertEqual(bulk_update.json()["actualizados"], 1)

        other_after_update = self.client.get(
            "/api/calificaciones-tributarias",
            headers=self.login("corredor2@nuam.cl"),
        ).json()
        self.assertEqual(len(other_after_update), 1)
        self.assertEqual(other_after_update[0]["emisor"], "Emisor A")
        self.assertEqual(other_after_update[0]["folio"], "F-100")
        self.assertEqual(other_after_update[0]["factor_8"], 0.5)
        self.assertEqual(self.certificates.documents, master_snapshot)
        self.assertEqual(self.payloads.documents, master_payload_snapshot)

        cross_tenant_update = self.client.put(
            f"/api/calificaciones-tributarias/{qualification_id}/factores",
            headers=self.login("corredor2@nuam.cl"),
            json={**qualification, "factor_8": 0.25},
        )
        self.assertEqual(cross_tenant_update.status_code, 404)

    def test_impact_factor_create_update_and_sum_limits(self) -> None:
        headers = self.login("corredor@nuam.cl")
        base = {
            "emisor": "Emisor Factor",
            "folio": "F-FACTOR-1",
            "monto_total": 1000,
            "factor_8": 0.95,
        }

        invalid_create = self.client.post(
            "/api/calificaciones-tributarias/factores",
            headers=headers,
            json={**base, "folio": "F-FACTOR-INVALIDO", "factor_8": 1.15},
        )
        self.assertEqual(invalid_create.status_code, 422, invalid_create.text)

        created = self.client.post(
            "/api/calificaciones-tributarias/factores",
            headers=headers,
            json=base,
        )
        self.assertEqual(created.status_code, 201, created.text)
        qualification_id = created.json()["id_calificacion"]
        self.assertEqual(created.json()["factor_8"], 0.95)

        invalid_update = self.client.put(
            f"/api/calificaciones-tributarias/{qualification_id}/factores",
            headers=headers,
            json={**base, "factor_8": 0.8, "factor_9": 0.35},
        )
        self.assertEqual(invalid_update.status_code, 422, invalid_update.text)

        valid_update = self.client.put(
            f"/api/calificaciones-tributarias/{qualification_id}/factores",
            headers=headers,
            json={**base, "factor_8": 0.6, "factor_9": 0.4},
        )
        self.assertEqual(valid_update.status_code, 200, valid_update.text)
        self.assertEqual(valid_update.json()["factor_8"], 0.6)
        self.assertEqual(valid_update.json()["factor_9"], 0.4)

        listed = self.client.get(
            "/api/calificaciones-tributarias",
            headers=headers,
        ).json()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["emisor"], "Emisor Factor")
        self.assertEqual(listed[0]["folio"], "F-FACTOR-1")
        self.assertEqual(listed[0]["factor_8"], 0.6)
        self.assertEqual(listed[0]["factor_9"], 0.4)
        self.assertEqual(sum(listed[0][f"factor_{index}"] for index in range(8, 20)), 1.0)

        invalid_bulk = self.client.post(
            "/api/calificaciones-tributarias/carga-masiva",
            headers=headers,
            json=[
                {
                    **base,
                    "folio": "F-BULK-INVALIDO",
                    "factor_8": 1.15,
                }
            ],
        )
        self.assertEqual(invalid_bulk.status_code, 422, invalid_bulk.text)

        invalid_amount_bulk = self.client.post(
            "/api/calificaciones-tributarias/carga-masiva?modo=monto",
            headers=headers,
            json=[
                {
                    "emisor": "Emisor lote monto invalido",
                    "folio": "F-BULK-MONTO-INVALIDO",
                    "monto_total": 1000,
                    "monto_8": 1150,
                }
            ],
        )
        self.assertEqual(invalid_amount_bulk.status_code, 422, invalid_amount_bulk.text)

    def test_impact_amount_create_update_and_list(self) -> None:
        headers = self.login("corredor@nuam.cl")
        invalid = self.client.post(
            "/api/calificaciones-tributarias/montos",
            headers=headers,
            json={
                "emisor": "Emisor Monto",
                "folio": "F-MONTO-INVALIDO",
                "monto_total": 1000,
                "monto_8": 1150,
            },
        )
        self.assertEqual(invalid.status_code, 422, invalid.text)

        created = self.client.post(
            "/api/calificaciones-tributarias/montos",
            headers=headers,
            json={
                "emisor": "Emisor Monto",
                "folio": "F-MONTO-1",
                "monto_total": 1000,
                "monto_8": 200,
                "monto_9": 300,
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        qualification_id = created.json()["id_calificacion"]
        self.assertEqual(created.json()["factor_8"], 0.2)
        self.assertEqual(created.json()["factor_9"], 0.3)

        updated = self.client.put(
            f"/api/calificaciones-tributarias/{qualification_id}/montos",
            headers=headers,
            json={
                "emisor": "Emisor Monto",
                "folio": "F-MONTO-1",
                "monto_total": 1000,
                "monto_8": 400,
                "monto_9": 100,
            },
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["factor_8"], 0.4)
        self.assertEqual(updated.json()["factor_9"], 0.1)

        invalid_update = self.client.put(
            f"/api/calificaciones-tributarias/{created.json()['id_calificacion']}/montos",
            headers=headers,
            json={
                "emisor": "Emisor Monto",
                "folio": "F-MONTO-1",
                "monto_total": 1000,
                "monto_8": 750,
                "monto_9": 400,
            },
        )
        self.assertEqual(invalid_update.status_code, 422, invalid_update.text)

        listed = self.client.get(
            "/api/calificaciones-tributarias",
            headers=headers,
        ).json()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["emisor"], "Emisor Monto")
        self.assertEqual(listed[0]["folio"], "F-MONTO-1")
        self.assertEqual(listed[0]["monto_8"], 400)
        self.assertEqual(listed[0]["monto_9"], 100)
        self.assertEqual(listed[0]["factor_8"], 0.4)
        self.assertEqual(listed[0]["factor_9"], 0.1)

    def test_impact_unregistered_qualification_is_saved_edited_and_listed(self) -> None:
        headers = self.login("corredor@nuam.cl")
        created = self.client.post(
            "/api/calificaciones-tributarias/factores",
            headers=headers,
            json={
                "emisor": "Emisor No Inscrito",
                "folio": "F-NI-1",
                "es_no_inscrita": True,
                "monto_total": 1000,
                "factor_8": 0.25,
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertTrue(created.json()["es_no_inscrita"])

        updated = self.client.patch(
            f"/api/calificaciones-tributarias/{created.json()['id_calificacion']}",
            headers=headers,
            json={"factor_8": 0.5, "es_no_inscrita": True},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["factor_8"], 0.5)
        self.assertTrue(updated.json()["es_no_inscrita"])

        listed = self.client.get(
            "/api/calificaciones-tributarias?es_no_inscrita=true",
            headers=headers,
        ).json()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["emisor"], "Emisor No Inscrito")
        self.assertEqual(listed[0]["folio"], "F-NI-1")
        self.assertEqual(listed[0]["id_calificacion"], created.json()["id_calificacion"])
        self.assertEqual(listed[0]["factor_8"], 0.5)
        self.assertTrue(listed[0]["es_no_inscrita"])

    def test_bulk_tax_qualification_upsert_creates_updates_and_rejects(self) -> None:
        response = self.client.post(
            "/api/calificaciones-tributarias/carga-masiva",
            headers=self.login("corredor@nuam.cl"),
            json={
                "modo": "factor",
                "registros": [
                    {
                        "emisor": "Emisor B",
                        "folio": "F-200",
                        "monto_total": 2000,
                        "factor_8": 0.25,
                    },
                    {
                        "emisor": "Emisor B",
                        "folio": "F-200",
                        "monto_total": 2000,
                        "factor_8": 0.5,
                    },
                    {
                        "emisor": "Emisor C",
                        "folio": "F-300",
                        "monto_total": 1000,
                        "factor_8": 0.8,
                        "factor_9": 0.3,
                    },
                ],
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["creados"], 1)
        self.assertEqual(response.json()["actualizados"], 1)
        self.assertEqual(response.json()["rechazados"], 1)
        records = self.client.get(
            "/api/calificaciones-tributarias",
            headers=self.login("corredor@nuam.cl"),
        ).json()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["emisor"], "Emisor B")
        self.assertEqual(records[0]["folio"], "F-200")
        self.assertEqual(records[0]["factor_8"], 0.5)

    def test_impact_bulk_upsert_for_factors_and_amounts(self) -> None:
        headers = self.login("corredor@nuam.cl")
        existing_factor = self.client.post(
            "/api/calificaciones-tributarias/factores",
            headers=headers,
            json={
                "emisor": "Emisor lote factores",
                "folio": "F-BF-EXISTE",
                "monto_total": 1000,
                "factor_8": 0.1,
            },
        )
        self.assertEqual(existing_factor.status_code, 201, existing_factor.text)
        factor_batch = self.client.post(
            "/api/calificaciones-tributarias/carga-masiva?modo=factor",
            headers=headers,
            json=[
                {
                    "emisor": "Emisor lote factores",
                    "folio": "F-BF-EXISTE",
                    "monto_total": 1000,
                    "factor_8": 0.35,
                },
                {
                    "emisor": "Emisor lote factores",
                    "folio": "F-BF-NUEVO",
                    "monto_total": 1000,
                    "factor_8": 0.45,
                },
            ],
        )
        self.assertEqual(factor_batch.status_code, 200, factor_batch.text)
        self.assertEqual(factor_batch.json()["actualizados"], 1)
        self.assertEqual(factor_batch.json()["creados"], 1)

        existing_amount = self.client.post(
            "/api/calificaciones-tributarias/montos",
            headers=headers,
            json={
                "emisor": "Emisor lote montos",
                "folio": "F-BM-EXISTE",
                "monto_total": 1000,
                "monto_8": 100,
            },
        )
        self.assertEqual(existing_amount.status_code, 201, existing_amount.text)
        amount_batch = self.client.post(
            "/api/calificaciones-tributarias/carga-masiva?modo=monto",
            headers=headers,
            json=[
                {
                    "emisor": "Emisor lote montos",
                    "folio": "F-BM-EXISTE",
                    "monto_total": 1000,
                    "monto_8": 250,
                },
                {
                    "emisor": "Emisor lote montos",
                    "folio": "F-BM-NUEVO",
                    "monto_total": 1000,
                    "monto_8": 400,
                },
            ],
        )
        self.assertEqual(amount_batch.status_code, 200, amount_batch.text)
        self.assertEqual(amount_batch.json()["actualizados"], 1)
        self.assertEqual(amount_batch.json()["creados"], 1)

        records = self.client.get(
            "/api/calificaciones-tributarias",
            headers=headers,
        ).json()
        self.assertEqual(len(records), 4)
        by_folio = {record["folio"]: record for record in records}
        self.assertEqual(by_folio["F-BF-EXISTE"]["emisor"], "Emisor lote factores")
        self.assertEqual(by_folio["F-BF-NUEVO"]["emisor"], "Emisor lote factores")
        self.assertEqual(by_folio["F-BM-EXISTE"]["emisor"], "Emisor lote montos")
        self.assertEqual(by_folio["F-BM-NUEVO"]["emisor"], "Emisor lote montos")
        self.assertEqual(by_folio["F-BF-EXISTE"]["factor_8"], 0.35)
        self.assertEqual(by_folio["F-BF-NUEVO"]["factor_8"], 0.45)
        self.assertEqual(by_folio["F-BM-EXISTE"]["factor_8"], 0.25)
        self.assertEqual(by_folio["F-BM-NUEVO"]["factor_8"], 0.4)

    def test_amount_entry_patch_and_csv_bulk_upload(self) -> None:
        headers = self.login("corredor@nuam.cl")
        created = self.client.post(
            "/api/calificaciones-tributarias/montos",
            headers=headers,
            json={
                "emisor": "Emisor por Monto",
                "folio": "F-400",
                "es_no_inscrita": True,
                "monto_total": 1000,
                "monto_8": 250,
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["factor_8"], 0.25)

        updated = self.client.patch(
            f"/api/calificaciones-tributarias/{created.json()['id_calificacion']}",
            headers=headers,
            json={"monto_8": 500},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["factor_8"], 0.5)
        self.assertTrue(updated.json()["es_no_inscrita"])

        csv_content = (
            "emisor,folio,monto_total,factor_8,factor_9\n"
            "Emisor CSV,F-500,2000,0.2,0.3\n"
        )
        bulk = self.client.post(
            "/api/calificaciones-tributarias/carga-masiva",
            headers=headers,
            files={"file": ("calificaciones.csv", csv_content, "text/csv")},
        )
        self.assertEqual(bulk.status_code, 200, bulk.text)
        self.assertEqual(bulk.json()["creados"], 1)
        self.assertEqual(bulk.json()["rechazados"], 0)

    def test_pdf_processing_time_is_under_five_seconds(self) -> None:
        uploaded = self.upload_demo_pdf(
            "01_certificado_chile_ok.pdf",
            "corredor@nuam.cl",
        )
        self.assertLess(uploaded["tiempo_procesamiento_seg"], 5.0)


if __name__ == "__main__":
    unittest.main()
