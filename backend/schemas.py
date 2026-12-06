from pydantic import BaseModel, Field


class RegisterRequest(BaseModel):
    nombre: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    rol: str


class UserResponse(BaseModel):
    id: int
    nombre: str
    email: str
    rol_id: int
    nombre_rol: str
