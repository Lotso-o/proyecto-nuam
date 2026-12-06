import copy
import tempfile
import unittest
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.main as main_module
import backend.routes_certificados as certificate_routes
from backend.auth import hash_password
from backend.database import Auditoria, Base, RolPermiso, Usuario, get_db
from backend.generar_pdfs_prueba import DEMO_PDF_DIR, generate_pdfs
from backend.ocr_service import process_pdf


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

    def update_one(self, query: dict[str, Any], update: dict[str, Any]) -> None:
        document = next(
            item
            for item in self.documents
            if all(item.get(key) == value for key, value in query.items())
        )
        document.update(copy.deepcopy(update.get("$set", {})))
        for key in update.get("$unset", {}):
            document.pop(key, None)

    def delete_one(self, query: dict[str, Any]) -> None:
        self.documents[:] = [
            document
            for document in self.documents
            if not all(document.get(key) == value for key, value in query.items())
        ]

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
        cls.originals = {
            "initialize_postgres": main_module.initialize_postgres,
            "initialize_mongodb": main_module.initialize_mongodb,
            "seed_default_data": main_module.seed_default_data,
            "certificados_pdf": certificate_routes.certificados_pdf,
            "payloads_json": certificate_routes.payloads_json,
            "uploads_dir": certificate_routes.UPLOADS_DIR,
            "dependency_overrides": dict(main_module.app.dependency_overrides),
        }
        main_module.initialize_postgres = lambda: None
        main_module.initialize_mongodb = lambda: None
        main_module.seed_default_data = lambda: None
        certificate_routes.certificados_pdf = cls.certificates
        certificate_routes.payloads_json = cls.payloads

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
        certificate_routes.UPLOADS_DIR = cls.originals["uploads_dir"]
        main_module.app.dependency_overrides.clear()
        main_module.app.dependency_overrides.update(cls.originals["dependency_overrides"])
        cls.engine.dispose()

    def setUp(self) -> None:
        Base.metadata.drop_all(bind=self.engine)
        Base.metadata.create_all(bind=self.engine)
        self.certificates.clear()
        self.payloads.clear()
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

    def test_pdf_processing_time_is_under_five_seconds(self) -> None:
        uploaded = self.upload_demo_pdf(
            "01_certificado_chile_ok.pdf",
            "corredor@nuam.cl",
        )
        self.assertLess(uploaded["tiempo_procesamiento_seg"], 5.0)


if __name__ == "__main__":
    unittest.main()
