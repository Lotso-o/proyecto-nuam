import os
from collections.abc import Generator
from datetime import datetime

import mongomock as pymongo
from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://nuam:nuam_dev_password@localhost:5432/nuam_idp",
)
MONGODB_URL = os.getenv("MONGODB_URL", "mongodb://localhost:27017")
MONGODB_DATABASE = os.getenv("MONGODB_DATABASE", "nuam_idp")

DATABASE_URL = "sqlite:///./nuam_local.db"; engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class RolPermiso(Base):
    __tablename__ = "roles_permisos"

    rol_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nombre_rol: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    permisos_rbac: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)


class Usuario(Base):
    __tablename__ = "usuarios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    nombre: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    rol_id: Mapped[int] = mapped_column(
        ForeignKey("roles_permisos.rol_id"), nullable=False, index=True
    )


class Auditoria(Base):
    __tablename__ = "auditoria"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"), nullable=False, index=True)
    accion: Mapped[str] = mapped_column(String(120), nullable=False)
    detalle: Mapped[str] = mapped_column(Text, nullable=False, default="")
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


mongo_client = pymongo.MongoClient()
mongo_database = mongo_client[MONGODB_DATABASE]
certificados_pdf = mongo_database["Certificados_PDF"]
payloads_json = mongo_database["Payloads_JSON"]
calificaciones_tributarias = mongo_database["Calificaciones_Tributarias"]


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def initialize_postgres() -> None:
    Base.metadata.create_all(bind=engine)


def initialize_mongodb() -> None:
    mongo_client.admin.command("ping")
    certificados_pdf.create_index("id_certificado", unique=True)
    certificados_pdf.create_index([("estado", 1), ("fecha_subida", -1)])
    payloads_json.create_index("id_certificado", unique=True)
    calificaciones_tributarias.create_index(
        [("corredor_id", 1), ("folio", 1), ("emisor", 1)],
        unique=True,
    )
    calificaciones_tributarias.create_index(
        [("corredor_id", 1), ("fecha_actualizacion", -1)]
    )

