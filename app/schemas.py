from datetime import datetime

from pydantic import BaseModel, Field


class RoomCreate(BaseModel):
    password: str | None = Field(default=None, min_length=1, max_length=128)
    max_participants: int = Field(default=2, ge=1, le=50)


class RoomOut(BaseModel):
    id: str
    has_password: bool
    max_participants: int
    created_at: datetime


class PasswordCheck(BaseModel):
    password: str


class PasswordCheckResult(BaseModel):
    valid: bool


class IceServerOut(BaseModel):
    urls: list[str]
    username: str | None = None
    credential: str | None = None


class IceServersOut(BaseModel):
    ice_servers: list[IceServerOut]
