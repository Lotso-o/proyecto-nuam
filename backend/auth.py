import os
import re
from datetime import datetime, timedelta, timezone
from typing import Callable

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import Auditoria, RolPermiso, Usuario, get_db


SECRET_KEY = os.getenv("SECRET_KEY", "local-development-secret-change-before-deploy")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60"))

password_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
bearer_scheme = HTTPBearer(auto_error=False)
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def hash_password(password: str) -> str:
    return password_context.hash(password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    return password_context.verify(plain_password, password_hash)


def create_access_token(user: Usuario, role: RolPermiso) -> str:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(user.id),
        "role": role.nombre_rol,
        "iat": now,
        "exp": now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
    }
    return jwt.encode(claims, SECRET_KEY, algorithm=ALGORITHM)


def validate_email(email: str) -> bool:
    return bool(EMAIL_PATTERN.fullmatch(email))


def record_audit(db: Session, user_id: int, action: str, detail: str = "") -> None:
    db.add(
        Auditoria(
            user_id=user_id,
            accion=action,
            detalle=detail,
            timestamp=datetime.now(timezone.utc),
        )
    )
    db.commit()


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> Usuario:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Credenciales de autenticación inválidas",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None:
        raise unauthorized
    try:
        claims = jwt.decode(credentials.credentials, SECRET_KEY, algorithms=[ALGORITHM])
        subject = claims.get("sub")
        role_name = claims.get("role")
        if not subject or not role_name:
            raise unauthorized
        user = db.get(Usuario, int(subject))
        if user is None:
            raise unauthorized
        role = db.get(RolPermiso, user.rol_id)
        if role is None or role.nombre_rol != role_name:
            raise unauthorized
    except (JWTError, ValueError):
        raise unauthorized
    return user


def require_roles(*allowed_roles: str) -> Callable:
    def role_dependency(
        user: Usuario = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> Usuario:
        role = db.get(RolPermiso, user.rol_id)
        if role is None or role.nombre_rol not in allowed_roles:
            record_audit(db, user.id, "acceso_denegado", f"Roles requeridos: {allowed_roles}")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No tienes permisos para realizar esta acción",
            )
        return user

    return role_dependency


def audit_action(action: str) -> Callable:
    def audit_dependency(
        user: Usuario = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> Usuario:
        record_audit(db, user.id, action)
        return user

    return audit_dependency
