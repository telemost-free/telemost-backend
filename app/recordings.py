import secrets

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import get_settings
from app.db import get_session
from app.models import Recording, Room, User, utcnow
from app.schemas import (
    RecordingCreate,
    RecordingCreatedOut,
    RecordingDownloadOut,
    RecordingOut,
    RecordingsOut,
)
from app.storage import (
    StorageError,
    StorageNotConfiguredError,
    delete_object,
    head_object,
    presigned_get_url,
    presigned_put_url,
)

router = APIRouter(prefix="/api/recordings", tags=["recordings"])


def _recording_out(recording: Recording) -> RecordingOut:
    return RecordingOut(
        id=recording.id,
        room_id=recording.room_id,
        status=recording.status,
        content_type=recording.content_type,
        size_bytes=recording.size_bytes,
        created_at=recording.created_at,
        uploaded_at=recording.uploaded_at,
        summary_status=recording.summary_status,
        summary=recording.summary,
        summary_error=recording.summary_error,
        summary_updated_at=recording.summary_updated_at,
        transcript=recording.transcript,
    )


def _storage_http_error(exc: StorageNotConfiguredError | StorageError) -> HTTPException:
    if isinstance(exc, StorageNotConfiguredError):
        return HTTPException(status_code=503, detail="Хранилище записей не настроено")
    return HTTPException(status_code=502, detail="Ошибка объектного хранилища")


async def _get_owned_recording(
    recording_id: str, user: User, session: AsyncSession
) -> Recording:
    recording = await session.get(Recording, recording_id)
    if recording is None:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    if recording.owner_id != user.id:
        raise HTTPException(status_code=403, detail="Нет доступа к записи")
    return recording


@router.post("", response_model=RecordingCreatedOut, status_code=201)
async def create_recording(
    payload: RecordingCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> RecordingCreatedOut:
    room = await session.get(Room, payload.room_id)
    if room is None:
        raise HTTPException(status_code=404, detail="Комната не найдена")
    if room.owner_id != user.id:
        raise HTTPException(
            status_code=403, detail="Записывать встречу может только её организатор"
        )

    settings = get_settings()
    recording_id = secrets.token_urlsafe(24)
    object_key = f"recordings/{user.id}/{recording_id}"
    try:
        upload_url = presigned_put_url(object_key, content_type=payload.content_type)
    except (StorageNotConfiguredError, StorageError) as exc:
        raise _storage_http_error(exc) from exc

    recording = Recording(
        id=recording_id,
        room_id=room.id,
        owner_id=user.id,
        object_key=object_key,
        content_type=payload.content_type,
        status="pending",
    )
    session.add(recording)
    await session.commit()
    await session.refresh(recording)
    return RecordingCreatedOut(
        **_recording_out(recording).model_dump(),
        upload_url=upload_url,
        upload_expires_in_seconds=settings.s3_presign_put_ttl_seconds,
    )


@router.get("", response_model=RecordingsOut)
async def list_recordings(
    room_id: str | None = Query(default=None, max_length=64),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> RecordingsOut:
    stmt = (
        select(Recording)
        .where(Recording.owner_id == user.id)
        .order_by(Recording.created_at.desc())
    )
    if room_id:
        stmt = stmt.where(Recording.room_id == room_id)
    recordings = (await session.execute(stmt)).scalars().all()
    return RecordingsOut(recordings=[_recording_out(r) for r in recordings])


@router.post("/{recording_id}/complete", response_model=RecordingOut)
async def complete_recording(
    recording_id: str,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> RecordingOut:
    recording = await _get_owned_recording(recording_id, user, session)
    try:
        head = await head_object(recording.object_key)
    except (StorageNotConfiguredError, StorageError) as exc:
        raise _storage_http_error(exc) from exc
    if head is None:
        raise HTTPException(
            status_code=409, detail="Файл записи ещё не загружен в хранилище"
        )
    recording.size_bytes = int(head.get("ContentLength") or 0)
    if not recording.content_type:
        recording.content_type = head.get("ContentType")
    recording.uploaded_at = utcnow()
    recording.status = "uploaded"
    trigger_summary = getattr(recording, "summary_status", "none") == "none"
    if trigger_summary:
        recording.summary_status = "processing"
    await session.commit()
    await session.refresh(recording)
    if trigger_summary:
        from app.summary import process_recording

        background_tasks.add_task(process_recording, recording.id)
    return _recording_out(recording)


@router.get("/{recording_id}/download", response_model=RecordingDownloadOut)
async def download_recording(
    recording_id: str,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> RecordingDownloadOut:
    recording = await _get_owned_recording(recording_id, user, session)
    if recording.status != "uploaded":
        raise HTTPException(status_code=409, detail="Запись ещё не загружена")
    settings = get_settings()
    try:
        url = presigned_get_url(recording.object_key)
    except (StorageNotConfiguredError, StorageError) as exc:
        raise _storage_http_error(exc) from exc
    return RecordingDownloadOut(
        url=url, expires_in_seconds=settings.s3_presign_get_ttl_seconds
    )


@router.delete("/{recording_id}", status_code=204)
async def delete_recording(
    recording_id: str,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> None:
    recording = await _get_owned_recording(recording_id, user, session)
    try:
        await delete_object(recording.object_key)
    except (StorageNotConfiguredError, StorageError) as exc:
        raise _storage_http_error(exc) from exc
    await session.delete(recording)
    await session.commit()
