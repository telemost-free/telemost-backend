import base64
import hashlib
import hmac
import secrets
import time

from app.config import Settings


def generate_turn_credentials(
    secret: str,
    ttl_seconds: int,
    user_id: str | None = None,
) -> tuple[str, str]:
    expiry = int(time.time()) + ttl_seconds
    username = f"{expiry}:{user_id or secrets.token_hex(8)}"
    digest = hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()
    credential = base64.b64encode(digest).decode()
    return username, credential


def build_ice_servers(settings: Settings) -> list[dict[str, object]]:
    servers: list[dict[str, object]] = []
    if settings.stun_url_list:
        servers.append({"urls": settings.stun_url_list})
    if settings.turn_url_list and settings.turn_secret:
        username, credential = generate_turn_credentials(
            settings.turn_secret, settings.turn_ttl_seconds
        )
        servers.append(
            {
                "urls": settings.turn_url_list,
                "username": username,
                "credential": credential,
            }
        )
    return servers
