from datetime import datetime, timedelta, timezone
import secrets

import jwt
from jwt import InvalidTokenError
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_password_hasher = PasswordHash.recommended()
_ephemeral_secret: str | None = None
_ephemeral_warned = False


def get_jwt_secret() -> str:
    """获取 JWT 签名密钥；生产环境强制显式配置，开发环境按进程兜底随机密钥。"""
    global _ephemeral_secret, _ephemeral_warned

    configured = (settings.auth.jwt_secret_key or "").strip()
    if configured:
        return configured

    if not settings.app.debug:
        raise RuntimeError("非调试模式下必须配置 JWT_SECRET_KEY")

    if _ephemeral_secret is None:
        _ephemeral_secret = secrets.token_urlsafe(32)
    if not _ephemeral_warned:
        logger.warning(
            "未配置 JWT_SECRET_KEY，当前使用进程临时密钥，服务重启后既有登录态将失效"
        )
        _ephemeral_warned = True
    return _ephemeral_secret


def hash_password(plain_password: str) -> str:
    """使用 Argon2 对用户密码加盐哈希。"""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """校验明文密码与哈希；遇到非标准占位哈希时安全返回 False。"""
    if not plain_password or not password_hash:
        return False
    try:
        return _password_hasher.verify(plain_password, password_hash)
    except (UnknownHashError, ValueError, TypeError):
        return False


def create_access_token(
    user_id: int,
    *,
    token_version: int = 1,
    expires_minutes: int | None = None,
) -> tuple[str, int]:
    """签发访问令牌，返回 (JWT 字符串, 有效期秒数)。"""
    ttl_minutes = expires_minutes or settings.auth.jwt_expire_minutes
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=ttl_minutes)
    payload = {
        "sub": str(user_id),
        "type": "access",
        "ver": int(token_version),
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(
        payload,
        get_jwt_secret(),
        algorithm=settings.auth.jwt_algorithm,
    )
    return token, ttl_minutes * 60


def decode_access_token_claims(token: str) -> tuple[int, int]:
    """解析并校验访问令牌，返回 (user_id, token_version)；失败抛出 InvalidTokenError。"""
    payload = jwt.decode(
        token,
        get_jwt_secret(),
        algorithms=[settings.auth.jwt_algorithm],
        options={"require": ["sub", "exp", "iat", "type"]},
    )
    if payload.get("type") != "access":
        raise InvalidTokenError("令牌类型无效")

    subject = payload.get("sub")
    try:
        user_id = int(subject)
    except (TypeError, ValueError) as exc:
        raise InvalidTokenError("令牌主体格式无效") from exc

    if user_id <= 0:
        raise InvalidTokenError("令牌主体标识无效")

    raw_ver = payload.get("ver", 1)
    try:
        token_version = int(raw_ver)
    except (TypeError, ValueError) as exc:
        raise InvalidTokenError("令牌版本格式无效") from exc
    if token_version <= 0:
        raise InvalidTokenError("令牌版本无效")
    return user_id, token_version
