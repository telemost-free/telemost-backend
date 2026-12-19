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


class UserOut(BaseModel):
    id: int
    display_name: str
    email: str | None = None
    avatar_url: str | None = None


class CallParticipantOut(BaseModel):
    display_name: str
    joined_at: datetime
    left_at: datetime | None = None


class CallHistoryItem(BaseModel):
    room_id: str
    created_at: datetime
    has_password: bool
    status: str
    duration_seconds: int
    participants: list[CallParticipantOut]


class CallHistoryOut(BaseModel):
    calls: list[CallHistoryItem]
