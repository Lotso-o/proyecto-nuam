import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.auth import (
    audit_action,
    create_access_token,
    hash_password,
    record_audit,
    require_roles,
    validate_email,
    verify_password,
)
from backend.database import (
    RolPermiso,
    Usuario,
    get_db,
    initialize_mongodb,
    initialize_postgres,
    SessionLocal,
)
from backend.schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse
from backend.routes_certificados import router as certificados_router


logger = logging.getLogger(__name__)

DEFAULT_ROLES = (
    (
        1,
        "Administrador",
        {
            "usuarios": ["crear", "leer", "actualizar", "eliminar"],
            "certificados": ["leer", "validar"],
            "auditoria": ["leer"],
        },
    ),
    (
        2,
        "Analista",
        {"certificados": ["leer", "validar"], "payloads": ["leer", "actualizar"]},
    ),
    (3, "Corredor", {"certificados": ["crear", "leer"]}),
)
TEST_USERS = (
    ("Corredor de prueba", "corredor@nuam.cl", "Corredor"),
    ("Analista de prueba", "analista@nuam.cl", "Analista"),
    ("Administrador de prueba", "admin@nuam.cl", "Administrador"),
)
TEST_PASSWORD = "Pass1234!"


def seed_default_data() -> None:
    with SessionLocal() as db:
        for role_id, role_name, permissions in DEFAULT_ROLES:
            role = db.get(RolPermiso, role_id)
            if role is None:
                db.add(
                    RolPermiso(
                        rol_id=role_id,
                        nombre_rol=role_name,
                        permisos_rbac=permissions,
                    )
                )
            elif role.nombre_rol != role_name:
                raise RuntimeError(
                    f"El rol con ID {role_id} ya existe con el nombre {role.nombre_rol!r}"
                )
        db.commit()

        roles = {role.nombre_rol: role for role in db.scalars(select(RolPermiso)).all()}
        for name, email, role_name in TEST_USERS:
            user = db.scalar(select(Usuario).where(Usuario.email == email))
            if user is None:
                db.add(
                    Usuario(
                        nombre=name,
                        email=email,
                        password_hash=hash_password(TEST_PASSWORD),
                        rol_id=roles[role_name].rol_id,
                    )
                )
        db.commit()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    initialize_postgres()
    initialize_mongodb()
    seed_default_data()
    yield


app = FastAPI(
    title="Nuam IDP - Ingesta Inteligente",
    description="API base para ingesta documental y gestión de excepciones.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(certificados_router)


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/auth/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)) -> TokenResponse:
    email = payload.email.strip().lower()
    if not validate_email(email):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Email inválido"
        )
    existing_user = db.scalar(select(Usuario).where(Usuario.email == email))
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="El email ya está registrado"
        )

    role = db.scalar(select(RolPermiso).where(RolPermiso.nombre_rol == "Corredor"))
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Los roles predeterminados aún no están inicializados",
        )

    user = Usuario(
        nombre=payload.nombre.strip(),
        email=email,
        password_hash=hash_password(payload.password),
        rol_id=role.rol_id,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    record_audit(db, user.id, "registro", "Usuario registrado")
    return TokenResponse(access_token=create_access_token(user, role), rol=role.nombre_rol)


@app.post("/api/auth/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> TokenResponse:
    email = payload.email.strip().lower()
    user = db.scalar(select(Usuario).where(Usuario.email == email))
    if user is None or not verify_password(payload.password, user.password_hash):
        if user is not None:
            record_audit(db, user.id, "inicio_sesion_fallido")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email o contraseña incorrectos",
            headers={"WWW-Authenticate": "Bearer"},
        )

    role = db.get(RolPermiso, user.rol_id)
    if role is None:
        logger.error("El usuario %s referencia un rol inexistente", user.id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Rol de usuario inválido"
        )
    record_audit(db, user.id, "inicio_sesion")
    return TokenResponse(access_token=create_access_token(user, role), rol=role.nombre_rol)


@app.get("/api/auth/me", response_model=UserResponse)
def current_profile(
    user: Usuario = Depends(audit_action("consulta_perfil")),
    db: Session = Depends(get_db),
) -> UserResponse:
    role = db.get(RolPermiso, user.rol_id)
    if role is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Rol de usuario inválido")
    return UserResponse(
        id=user.id,
        nombre=user.nombre,
        email=user.email,
        rol_id=user.rol_id,
        nombre_rol=role.nombre_rol,
    )


@app.get("/api/admin/access-check")
def admin_access_check(
    user: Usuario = Depends(require_roles("Administrador")),
) -> dict[str, str]:
    return {"status": "ok", "usuario": user.email}
