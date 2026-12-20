import asyncio
from functools import lru_cache
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import settings


class StorageNotConfiguredError(RuntimeError):
    pass


class StorageError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _require_bucket() -> str:
    if not settings.s3_bucket:
        raise StorageNotConfiguredError("Не задан бакет S3_BUCKET")
    return settings.s3_bucket


@lru_cache
def get_s3_client():
    if not settings.s3_configured:
        raise StorageNotConfiguredError(
            "Объектное хранилище не настроено: задайте S3_ENDPOINT, S3_BUCKET, "
            "S3_ACCESS_KEY и S3_SECRET_KEY в .env"
        )
    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint,
        region_name=settings.s3_region or None,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": settings.s3_addressing_style},
        ),
        verify=settings.s3_verify_tls,
    )


def _to_storage_error(exc: ClientError | BotoCoreError) -> StorageError:
    if isinstance(exc, ClientError):
        error = exc.response.get("Error", {})
        code = error.get("Code") or "Unknown"
        message = error.get("Message") or str(exc)
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return StorageError(f"Ошибка хранилища ({code}): {message}", status_code=status)
    return StorageError(f"Ошибка соединения с хранилищем: {exc}")


def _presigned_url(method: str, params: dict[str, Any], expires_in: int) -> str:
    try:
        return get_s3_client().generate_presigned_url(
            method, Params=params, ExpiresIn=expires_in
        )
    except (ClientError, BotoCoreError) as exc:
        raise _to_storage_error(exc) from exc


def presigned_put_url(
    object_key: str,
    content_type: str | None = None,
    expires_in: int | None = None,
) -> str:
    params: dict[str, Any] = {"Bucket": _require_bucket(), "Key": object_key}
    if content_type:
        params["ContentType"] = content_type
    return _presigned_url(
        "put_object", params, expires_in or settings.s3_presign_put_ttl_seconds
    )


def presigned_get_url(object_key: str, expires_in: int | None = None) -> str:
    return _presigned_url(
        "get_object",
        {"Bucket": _require_bucket(), "Key": object_key},
        expires_in or settings.s3_presign_get_ttl_seconds,
    )


async def head_object(object_key: str) -> dict[str, Any] | None:
    client = get_s3_client()
    try:
        return await asyncio.to_thread(
            client.head_object, Bucket=_require_bucket(), Key=object_key
        )
    except ClientError as exc:
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if status == 404 or code in {"404", "NoSuchKey", "NotFound"}:
            return None
        raise _to_storage_error(exc) from exc
    except BotoCoreError as exc:
        raise _to_storage_error(exc) from exc


async def get_object_bytes(object_key: str) -> bytes:
    client = get_s3_client()

    def _fetch() -> bytes:
        response = client.get_object(Bucket=_require_bucket(), Key=object_key)
        return response["Body"].read()

    try:
        return await asyncio.to_thread(_fetch)
    except (ClientError, BotoCoreError) as exc:
        raise _to_storage_error(exc) from exc


async def put_bytes(
    object_key: str, data: bytes, content_type: str | None = None
) -> None:
    client = get_s3_client()
    params: dict[str, Any] = {"Bucket": _require_bucket(), "Key": object_key, "Body": data}
    if content_type:
        params["ContentType"] = content_type
    try:
        await asyncio.to_thread(client.put_object, **params)
    except (ClientError, BotoCoreError) as exc:
        raise _to_storage_error(exc) from exc


async def delete_object(object_key: str) -> None:
    client = get_s3_client()
    try:
        await asyncio.to_thread(
            client.delete_object, Bucket=_require_bucket(), Key=object_key
        )
    except (ClientError, BotoCoreError) as exc:
        raise _to_storage_error(exc) from exc


async def check_bucket() -> None:
    client = get_s3_client()
    try:
        await asyncio.to_thread(client.head_bucket, Bucket=_require_bucket())
    except (ClientError, BotoCoreError) as exc:
        raise _to_storage_error(exc) from exc
