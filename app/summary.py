"""Автоконспектирование записи встречи: аудио из S3 -> Whisper -> LLM-конспект.

ENV_FILE (добавить):
    MWS_API_KEY=<ключ MWS>
    MWS_BASE_URL=https://api.mws.example/v1
    MWS_WHISPER_MODEL=whisper-1
    MWS_LLM_MODEL=<модель чата MWS>
    MWS_TIMEOUT_SECONDS=300
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app import storage
from app.config import settings
from app.db import SessionLocal
from app.models import Recording

logger = logging.getLogger(__name__)

__all__ = ["process_recording"]

STATUS_NONE = "none"
STATUS_PROCESSING = "processing"
STATUS_DONE = "done"
STATUS_FAILED = "failed"

MAX_TRANSCRIPT_CHARS = 30000

SYSTEM_PROMPT = (
    "Ты — опытный секретарь совещаний. По расшифровке записи встречи составляешь "
    "краткий конспект на русском языке. Пиши по делу, без воды и выдумок: только то, "
    "что действительно прозвучало в разговоре. Расшифровка размечена таймкодами вида "
    "[мм:сс] в начале каждой реплики. Для каждого важного момента, решения или "
    "договорённости указывай таймкод в квадратных скобках, например [02:15], чтобы "
    "можно было перейти к этому месту записи. Используй только таймкоды, которые "
    "действительно есть в расшифровке, и не придумывай новые."
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _base_url() -> str:
    base = (getattr(settings, "mws_base_url", "") or "").strip()
    if not base:
        raise RuntimeError("Не настроен адрес сервиса MWS: не указан MWS_BASE_URL.")
    return base.rstrip("/")


def _api_key() -> str:
    key = (getattr(settings, "mws_api_key", "") or "").strip()
    if not key:
        raise RuntimeError("Не настроен доступ к сервису MWS: не указан MWS_API_KEY.")
    return key


def _sanitize(message: str) -> str:
    key = getattr(settings, "mws_api_key", "") or ""
    text = str(message)
    if key:
        text = text.replace(key, "***")
    return text.strip()[:1000]


def _now_str() -> str:
    return _now().isoformat()


async def _set_status(recording_id: str, status: str, error: str | None = None) -> None:
    async with SessionLocal() as db:
        recording = await db.get(Recording, recording_id)
        if recording is None:
            return
        recording.summary_status = status
        recording.summary_error = error
        recording.summary_updated_at = _now()
        await db.commit()


async def _save_result(recording_id: str, transcript: dict[str, Any], summary: str) -> bool:
    async with SessionLocal() as db:
        recording = await db.get(Recording, recording_id)
        if recording is None:
            return False
        recording.transcript = transcript
        recording.summary = summary
        recording.summary_status = STATUS_DONE
        recording.summary_error = None
        recording.summary_updated_at = _now()
        await db.commit()
        return True


async def _load_recording(recording_id: str) -> dict[str, Any] | None:
    async with SessionLocal() as db:
        recording = await db.get(Recording, recording_id)
        if recording is None:
            return None
        return {"id": recording.id, "object_key": recording.object_key}


async def _download_audio_bytes(object_key: str) -> bytes:
    for name in (
        "get_object_bytes",
        "download_object_bytes",
        "get_bytes",
        "download_bytes",
        "read_object",
        "get_object",
    ):
        fn = getattr(storage, name, None)
        if not callable(fn):
            continue
        result = fn(object_key)
        if inspect.isawaitable(result):
            result = await result
        if isinstance(result, (bytes, bytearray)):
            return bytes(result)
        if hasattr(result, "read"):
            data = result.read()
            if inspect.isawaitable(data):
                data = await data
            if isinstance(data, (bytes, bytearray)):
                return bytes(data)
        if isinstance(result, dict) and "Body" in result:
            body = result["Body"]
            data = body.read() if hasattr(body, "read") else body
            if inspect.isawaitable(data):
                data = await data
            if isinstance(data, (bytes, bytearray)):
                return bytes(data)

    raise RuntimeError("Не удалось получить аудиофайл записи из хранилища: в app.storage нет подходящей функции.")


async def _convert_to_wav(source_path: Path, target_path: Path) -> None:
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(source_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        "-f",
        "wav",
        str(target_path),
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("Не найден ffmpeg: конвертация аудио невозможна.") from exc

    _, stderr = await proc.communicate()
    if proc.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        if detail:
            detail = detail[:500]
            raise RuntimeError(f"Ошибка конвертации аудио (ffmpeg): {detail}")
        raise RuntimeError("Ошибка конвертации аудио: ffmpeg завершился с ненулевым кодом.")


def _raise_for_service(response: httpx.Response, service: str) -> None:
    if response.status_code >= 400:
        body = _sanitize(response.text[:300])
        raise RuntimeError(f"Сервис {service} вернул ошибку {response.status_code}: {body}")


async def _transcribe(wav_path: Path) -> dict[str, Any]:
    url = f"{_base_url()}/audio/transcriptions"
    headers = {"Authorization": f"Bearer {_api_key()}"}
    data = {
        "model": getattr(settings, "mws_whisper_model", ""),
        "response_format": "verbose_json",
        "language": "ru",
    }
    timeout = float(getattr(settings, "mws_timeout_seconds", 300) or 300)

    async with httpx.AsyncClient(timeout=timeout) as client:
        with wav_path.open("rb") as handle:
            files = {"file": (wav_path.name, handle, "audio/wav")}
            response = await client.post(url, headers=headers, data=data, files=files)

    _raise_for_service(response, "распознавания речи (Whisper)")

    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError("Сервис распознавания речи вернул некорректный ответ.") from exc

    segments: list[dict[str, Any]] = []
    for item in payload.get("segments") or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        try:
            start = float(item.get("start") or 0.0)
        except (TypeError, ValueError):
            start = 0.0
        try:
            end = float(item.get("end") or 0.0)
        except (TypeError, ValueError):
            end = start
        segments.append({"start": round(start, 3), "end": round(end, 3), "text": text})

    full_text = str(payload.get("text") or "").strip()
    if not full_text:
        full_text = " ".join(segment["text"] for segment in segments).strip()

    duration = payload.get("duration")
    transcript: dict[str, Any] = {
        "language": payload.get("language") or "ru",
        "duration": float(duration) if isinstance(duration, (int, float)) else None,
        "text": full_text,
        "segments": segments,
    }
    return transcript


def _format_timestamp(seconds: float) -> str:
    total = max(0, int(seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


def _timestamped_text(transcript: dict[str, Any]) -> str:
    segments = transcript.get("segments") or []
    lines = []
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        text = str(segment.get("text") or "").strip()
        if not text:
            continue
        try:
            start = float(segment.get("start") or 0.0)
        except (TypeError, ValueError):
            start = 0.0
        lines.append(f"[{_format_timestamp(start)}] {text}")
    if lines:
        return "\n".join(lines)
    return str(transcript.get("text") or "").strip()


async def _build_summary(transcript: dict[str, Any]) -> str:
    url = f"{_base_url()}/chat/completions"
    text = _timestamped_text(transcript)
    if len(text) > MAX_TRANSCRIPT_CHARS:
        text = text[:MAX_TRANSCRIPT_CHARS] + "\n\n[Расшифровка сокращена из-за ограничения длины]"

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                "Ниже приведена расшифровка записи встречи. Составь краткий конспект диалога "
                "на русском языке: ключевые темы, важные моменты, принятые решения, договорённости "
                "и задачи, если они прозвучали. Используй структурированный список, без вступлений и выводов.\n\n"
                f"Расшифровка:\n{text}"
            ),
        },
    ]

    body = {
        "model": getattr(settings, "mws_llm_model", ""),
        "messages": messages,
        "temperature": 0.2,
    }
    headers = {
        "Authorization": f"Bearer {_api_key()}",
        "Content-Type": "application/json",
    }
    timeout = float(getattr(settings, "mws_timeout_seconds", 300) or 300)

    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(url, headers=headers, json=body)

    _raise_for_service(response, "составления конспекта (LLM)")

    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError("Сервис составления конспекта вернул некорректный ответ.") from exc

    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("Сервис составления конспекта не вернул текст конспекта.") from exc

    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                parts.append(str(part.get("text") or ""))
            else:
                parts.append(str(part))
        content = "".join(parts)

    summary = str(content or "").strip()
    if not summary:
        raise RuntimeError("Сервис составления конспекта вернул пустой ответ.")
    return summary


def _describe_error(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "Превышено время ожидания ответа сервиса MWS."
    if isinstance(exc, httpx.RequestError):
        return f"Не удалось подключиться к сервису MWS: {_sanitize(str(exc))}"
    if isinstance(exc, RuntimeError):
        return _sanitize(str(exc)) or "Не удалось обработать запись."
    return _sanitize(f"Внутренняя ошибка обработки записи: {exc}") or "Внутренняя ошибка обработки записи."


async def process_recording(recording_id: str) -> None:
    if not getattr(settings, "summary_configured", False):
        await _set_status(
            recording_id,
            STATUS_FAILED,
            "Сервис конспектирования не настроен: проверьте параметры MWS в конфигурации.",
        )
        return

    info = await _load_recording(recording_id)
    if info is None:
        logger.warning("Запись %s не найдена, конспектирование пропущено", recording_id)
        return

    object_key = info.get("object_key")
    if not object_key:
        await _set_status(recording_id, STATUS_FAILED, "У записи не указан ключ аудиофайла в хранилище.")
        return

    await _set_status(recording_id, STATUS_PROCESSING, None)

    work_dir = Path(tempfile.mkdtemp(prefix="telemost-summary-"))
    source_path = work_dir / "source_audio"
    wav_path = work_dir / "audio.wav"

    try:
        audio_bytes = await _download_audio_bytes(object_key)
        if not audio_bytes:
            raise RuntimeError("Аудиофайл записи пуст.")

        source_path.write_bytes(audio_bytes)
        await _convert_to_wav(source_path, wav_path)

        transcript = await _transcribe(wav_path)
        if not transcript.get("text"):
            raise RuntimeError("Речь в записи не распознана: расшифровка пуста.")

        summary = await _build_summary(transcript)

        saved = await _save_result(recording_id, transcript, summary)
        if not saved:
            logger.warning("Запись %s исчезла до сохранения конспекта", recording_id)
    except Exception as exc:
        error_text = _describe_error(exc)
        logger.error("Ошибка конспектирования записи %s: %s", recording_id, error_text)
        try:
            await _set_status(recording_id, STATUS_FAILED, error_text)
        except Exception:
            logger.exception("Не удалось сохранить статус ошибки для записи %s", recording_id)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
