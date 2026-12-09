from pydantic import BaseModel, Field, model_validator


FACTOR_INDICES = range(8, 20)


def _validate_factor_sum(factors: list[float]) -> None:
    if sum(factors) > 1.000001:
        raise ValueError("La suma de los factores del 8 al 19 no puede ser mayor a 1.0")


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


class CalificacionTributaria(BaseModel):
    emisor: str
    folio: str
    es_no_inscrita: bool = False
    monto_total: float = Field(gt=0)
    factor_8: float = Field(default=0.0, ge=0)
    factor_9: float = Field(default=0.0, ge=0)
    factor_10: float = Field(default=0.0, ge=0)
    factor_11: float = Field(default=0.0, ge=0)
    factor_12: float = Field(default=0.0, ge=0)
    factor_13: float = Field(default=0.0, ge=0)
    factor_14: float = Field(default=0.0, ge=0)
    factor_15: float = Field(default=0.0, ge=0)
    factor_16: float = Field(default=0.0, ge=0)
    factor_17: float = Field(default=0.0, ge=0)
    factor_18: float = Field(default=0.0, ge=0)
    factor_19: float = Field(default=0.0, ge=0)

    @model_validator(mode="after")
    def validate_factor_sum(self) -> "CalificacionTributaria":
        _validate_factor_sum([getattr(self, f"factor_{index}") for index in FACTOR_INDICES])
        return self


class CalificacionTributariaPorMontos(CalificacionTributaria):
    monto_8: float = Field(default=0.0, ge=0)
    monto_9: float = Field(default=0.0, ge=0)
    monto_10: float = Field(default=0.0, ge=0)
    monto_11: float = Field(default=0.0, ge=0)
    monto_12: float = Field(default=0.0, ge=0)
    monto_13: float = Field(default=0.0, ge=0)
    monto_14: float = Field(default=0.0, ge=0)
    monto_15: float = Field(default=0.0, ge=0)
    monto_16: float = Field(default=0.0, ge=0)
    monto_17: float = Field(default=0.0, ge=0)
    monto_18: float = Field(default=0.0, ge=0)
    monto_19: float = Field(default=0.0, ge=0)

    @model_validator(mode="after")
    def calculate_factors(self) -> "CalificacionTributariaPorMontos":
        factors = []
        for index in FACTOR_INDICES:
            factor = round(getattr(self, f"monto_{index}") / self.monto_total, 8)
            setattr(self, f"factor_{index}", factor)
            factors.append(factor)
        _validate_factor_sum(factors)
        return self
