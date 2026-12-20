import secrets
from datetime import timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.db import get_session
from app.models import AuthSession, Recording, Room, User, utcnow
from app.schemas import (
    CallHistoryItem,
    CallHistoryOut,
    CallParticipantOut,
    RecordingOut,
    UserOut,
)

router = APIRouter()

SESSION_COOKIE = "telemost_session"
STATE_COOKIE = "telemost_oauth_state"

YANDEX_AUTHORIZE_URL = "https://oauth.yandex.ru/authorize"
YANDEX_TOKEN_URL = "https://oauth.yandex.ru/token"
YANDEX_INFO_URL = "https://login.yandex.ru/info"


def _require_yandex_config() -> None:
    settings = get_settings()
    if not settings.yandex_client_id or not settings.yandex_client_secret:
        raise HTTPException(status_code=503, detail="Вход через Яндекс не настроен")


def _user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        display_name=user.display_name,
        email=user.email,
        avatar_url=user.avatar_url,
    )


async def get_current_user_optional(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> User | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    auth_session = await session.get(AuthSession, token)
    if auth_session is None or auth_session.expires_at <= utcnow():
        return None
    return await session.get(User, auth_session.user_id)


async def get_current_user(
    user: User | None = Depends(get_current_user_optional),
) -> User:
    if user is None:
        raise HTTPException(status_code=401, detail="Требуется вход через Яндекс")
    return user


@router.get("/api/auth/yandex/login", tags=["auth"])
async def yandex_login() -> RedirectResponse:
    _require_yandex_config()
    settings = get_settings()
    state = secrets.token_urlsafe(24)
    query = urlencode(
        {
            "response_type": "code",
            "client_id": settings.yandex_client_id,
            "redirect_uri": settings.yandex_redirect_uri,
            "state": state,
        }
    )
    response = RedirectResponse(f"{YANDEX_AUTHORIZE_URL}?{query}")
    response.set_cookie(
        STATE_COOKIE,
        state,
        max_age=600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


@router.get("/api/auth/yandex/callback", tags=["auth"])
async def yandex_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    settings = get_settings()
    frontend = settings.frontend_url.rstrip("/")
    if error or not code or not state:
        return RedirectResponse(f"{frontend}/account?auth_error=1")
    expected_state = request.cookies.get(STATE_COOKIE)
    if not expected_state or not secrets.compare_digest(expected_state, state):
        raise HTTPException(status_code=400, detail="Некорректный state OAuth")
    _require_yandex_config()

    async with httpx.AsyncClient(timeout=10) as client:
        token_response = await client.post(
            YANDEX_TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": settings.yandex_client_id,
                "client_secret": settings.yandex_client_secret,
            },
        )
        if token_response.status_code != 200:
            raise HTTPException(status_code=502, detail="Яндекс отклонил обмен кода авторизации")
        access_token = token_response.json().get("access_token")
        if not access_token:
            raise HTTPException(status_code=502, detail="Яндекс не вернул access_token")
        info_response = await client.get(
            YANDEX_INFO_URL,
            params={"format": "json"},
            headers={"Authorization": f"OAuth {access_token}"},
        )
    if info_response.status_code != 200:
        raise HTTPException(status_code=502, detail="Не удалось получить профиль Яндекса")
    info = info_response.json()
    yandex_id = str(info.get("id") or "")
    if not yandex_id:
        raise HTTPException(status_code=502, detail="Не удалось получить профиль Яндекса")

    display_name = (
        info.get("display_name")
        or info.get("real_name")
        or info.get("login")
        or "Пользователь"
    )[:255]
    email = info.get("default_email")
    avatar_id = info.get("avatar_id")
    avatar_url = (
        f"https://avatars.yandex.net/get-yapic/{avatar_id}/islands-200"
        if avatar_id and not info.get("is_avatar_empty")
        else None
    )

    user = (
        await session.execute(select(User).where(User.yandex_id == yandex_id))
    ).scalar_one_or_none()
    if user is None:
        user = User(
            yandex_id=yandex_id,
            display_name=display_name,
            email=email,
            avatar_url=avatar_url,
        )
        session.add(user)
    else:
        user.display_name = display_name
        user.email = email
        user.avatar_url = avatar_url
    await session.flush()

    token = secrets.token_urlsafe(32)
    session.add(
        AuthSession(
            token=token,
            user_id=user.id,
            expires_at=utcnow() + timedelta(days=settings.session_ttl_days),
        )
    )
    await session.commit()

    response = RedirectResponse(f"{frontend}/account")
    response.delete_cookie(STATE_COOKIE, path="/")
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_ttl_days * 86400,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


@router.get("/api/auth/me", response_model=UserOut, tags=["auth"])
async def auth_me(user: User = Depends(get_current_user)) -> UserOut:
    return _user_out(user)


@router.post("/api/auth/logout", status_code=204, tags=["auth"])
async def logout(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> Response:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        auth_session = await session.get(AuthSession, token)
        if auth_session is not None:
            await session.delete(auth_session)
            await session.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.status_code = 204
    return response


@router.get("/api/account/calls", response_model=CallHistoryOut, tags=["account"])
async def account_calls(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> CallHistoryOut:
    rooms = (
        (
            await session.execute(
                select(Room)
                .where(Room.owner_id == user.id)
                .options(
                    selectinload(Room.participants),
                    selectinload(Room.recordings),
                )
                .order_by(Room.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    now = utcnow()
    calls: list[CallHistoryItem] = []
    for room in rooms:
        participants = sorted(room.participants, key=lambda p: p.joined_at)
        active = any(p.left_at is None for p in participants)
        if participants:
            start = participants[0].joined_at
            last = max((p.left_at or now) for p in participants)
            duration = max(0, int((last - start).total_seconds()))
        else:
            duration = 0
        calls.append(
            CallHistoryItem(
                room_id=room.id,
                created_at=room.created_at,
                has_password=room.password_hash is not None,
                status="active" if active else "finished",
                duration_seconds=duration,
                recordings=[
                    RecordingOut.model_validate(recording, from_attributes=True)
                    for recording in sorted(
                        room.recordings, key=lambda r: r.created_at
                    )
                ],
                participants=[
                    CallParticipantOut(
                        display_name=p.display_name,
                        joined_at=p.joined_at,
                        left_at=p.left_at,
                    )
                    for p in participants
                ],
            )
        )
    return CallHistoryOut(calls=calls)
