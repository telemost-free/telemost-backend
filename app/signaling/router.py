import json
import secrets
import uuid

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession

# Яндекс OAuth-приложение: поле "Redirect URI" — https://<ваш-домен>/api/auth/yandex/callback
# (для локальной отладки добавьте второй Redirect URI: http://localhost:8000/api/auth/yandex/callback)
# Поле "Suggest Hostname" — домен, где будет размещена кнопка/виджет входа, например telemost.example.ru
from app.auth import get_current_user_optional
from app.config import get_settings
from app.db import SessionLocal, get_session
from app.models import Participant, Room, User, utcnow
from app.schemas import (
    IceServersOut,
    PasswordCheck,
    PasswordCheckResult,
    RoomCreate,
    RoomOut,
)
from app.security import hash_password, verify_password
from app.signaling.manager import Connection, RoomFullError, manager
from app.turn import build_ice_servers

router = APIRouter()

RELAY_TYPES = {"offer", "answer", "ice-candidate"}


def _room_out(room: Room) -> RoomOut:
    return RoomOut(
        id=room.id,
        has_password=room.password_hash is not None,
        max_participants=room.max_participants,
        created_at=room.created_at,
    )


@router.post("/api/rooms", response_model=RoomOut, status_code=201, tags=["rooms"])
async def create_room(
    payload: RoomCreate,
    session: AsyncSession = Depends(get_session),
    current_user: User | None = Depends(get_current_user_optional),
) -> RoomOut:
    room = Room(
        id=secrets.token_urlsafe(24),
        password_hash=hash_password(payload.password) if payload.password else None,
        max_participants=payload.max_participants,
        owner_id=current_user.id if current_user is not None else None,
    )
    session.add(room)
    await session.commit()
    await session.refresh(room)
    return _room_out(room)


@router.get("/api/rooms/{room_id}", response_model=RoomOut, tags=["rooms"])
async def get_room(
    room_id: str,
    session: AsyncSession = Depends(get_session),
) -> RoomOut:
    room = await session.get(Room, room_id)
    if room is None:
        raise HTTPException(status_code=404, detail="Комната не найдена")
    return _room_out(room)


@router.get("/api/ice-servers", response_model=IceServersOut, tags=["rtc"])
async def get_ice_servers() -> IceServersOut:
    return IceServersOut(ice_servers=build_ice_servers(get_settings()))


@router.post(
    "/api/rooms/{room_id}/password-check",
    response_model=PasswordCheckResult,
    tags=["rooms"],
)
async def check_room_password(
    room_id: str,
    payload: PasswordCheck,
    session: AsyncSession = Depends(get_session),
) -> PasswordCheckResult:
    room = await session.get(Room, room_id)
    if room is None:
        raise HTTPException(status_code=404, detail="Комната не найдена")
    if room.password_hash is None:
        return PasswordCheckResult(valid=True)
    return PasswordCheckResult(valid=verify_password(payload.password, room.password_hash))


async def _send(websocket: WebSocket, payload: dict) -> None:
    await websocket.send_text(json.dumps(payload, ensure_ascii=False))


async def _safe_send(websocket: WebSocket, payload: dict) -> None:
    try:
        await _send(websocket, payload)
    except Exception:
        pass


async def _fail(websocket: WebSocket, code: str, message: str, close_code: int) -> None:
    await _safe_send(websocket, {"type": "error", "code": code, "message": message})
    await websocket.close(code=close_code)


def _participant_view(conn: Connection) -> dict:
    return {"participant_id": conn.participant_id, "display_name": conn.display_name}


@router.websocket("/ws/rooms/{room_id}")
async def room_websocket(websocket: WebSocket, room_id: str) -> None:
    await websocket.accept()

    async with SessionLocal() as session:
        room = await session.get(Room, room_id)
        if room is None:
            await _fail(websocket, "room_not_found", "Комната не найдена", 4404)
            return
        room_password_hash = room.password_hash
        max_participants = room.max_participants

    participant_id: str | None = None
    try:
        raw = await websocket.receive_text()
        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            await _fail(websocket, "invalid_message", "Некорректный формат сообщения", 4400)
            return
        if not isinstance(message, dict) or message.get("type") != "join":
            await _fail(websocket, "join_required", "Первым сообщением должен быть join", 4400)
            return

        password = message.get("password")
        if room_password_hash is not None and not (
            isinstance(password, str) and verify_password(password, room_password_hash)
        ):
            await _fail(websocket, "invalid_password", "Неверный пароль комнаты", 4403)
            return

        display_name = str(message.get("display_name") or "Участник")[:100]
        participant_id = str(uuid.uuid4())
        try:
            existing = await manager.join(
                room_id, participant_id, display_name, websocket, max_participants
            )
        except RoomFullError:
            await _fail(
                websocket,
                "room_full",
                "В комнате уже максимальное число участников",
                4402,
            )
            return

        async with SessionLocal() as session:
            session.add(Participant(id=participant_id, room_id=room_id, display_name=display_name))
            await session.commit()

        await _send(
            websocket,
            {
                "type": "joined",
                "room_id": room_id,
                "participant_id": participant_id,
                "participants": [_participant_view(conn) for conn in existing],
            },
        )
        for conn in existing:
            await _safe_send(
                conn.websocket,
                {
                    "type": "participant-joined",
                    "participant": {
                        "participant_id": participant_id,
                        "display_name": display_name,
                    },
                },
            )

        while True:
            raw = await websocket.receive_text()
            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                await _send(
                    websocket,
                    {
                        "type": "error",
                        "code": "invalid_message",
                        "message": "Некорректный формат сообщения",
                    },
                )
                continue
            if not isinstance(message, dict):
                await _send(
                    websocket,
                    {
                        "type": "error",
                        "code": "invalid_message",
                        "message": "Некорректный формат сообщения",
                    },
                )
                continue

            msg_type = message.get("type")
            if msg_type == "leave":
                break
            if msg_type == "chat-message":
                await _send(
                    websocket,
                    {
                        "type": "error",
                        "code": "chat_not_implemented",
                        "message": "Чат в первой версии не поддерживается",
                    },
                )
                continue
            if msg_type in RELAY_TYPES:
                target_id = message.get("to")
                target = await manager.get(room_id, target_id) if isinstance(target_id, str) else None
                if target is None or target_id == participant_id:
                    await _send(
                        websocket,
                        {
                            "type": "error",
                            "code": "participant_not_found",
                            "message": "Получатель не найден",
                        },
                    )
                    continue
                payload = {key: value for key, value in message.items() if key != "to"}
                payload["from"] = participant_id
                await _safe_send(target.websocket, payload)
                continue

            await _send(
                websocket,
                {
                    "type": "error",
                    "code": "unknown_type",
                    "message": "Неизвестный тип сообщения",
                },
            )
    except WebSocketDisconnect:
        pass
    finally:
        if participant_id is not None:
            remaining = await manager.leave(room_id, participant_id)
            async with SessionLocal() as session:
                participant = await session.get(Participant, participant_id)
                if participant is not None and participant.left_at is None:
                    participant.left_at = utcnow()
                    await session.commit()
            for conn in remaining:
                await _safe_send(
                    conn.websocket,
                    {"type": "participant-left", "participant_id": participant_id},
                )
