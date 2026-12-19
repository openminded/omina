import hmac
from typing import Optional

from fastapi import HTTPException, Request, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.config import get_settings

SESSION_COOKIE_NAME = "hioso_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 7  # 7 days


def _get_serializer() -> URLSafeTimedSerializer:
    settings = get_settings()
    return URLSafeTimedSerializer(settings.APP_SECRET_KEY, salt="hioso-auth")


def verify_credentials(username: str, password: str) -> bool:
    settings = get_settings()
    u_ok = hmac.compare_digest(username.strip(), settings.ADMIN_USERNAME)
    p_ok = hmac.compare_digest(password, settings.ADMIN_PASSWORD)
    return u_ok and p_ok


def create_session_token(username: str) -> str:
    return _get_serializer().dumps({"u": username})


def get_current_user(request: Request) -> Optional[str]:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    try:
        data = _get_serializer().loads(token, max_age=SESSION_MAX_AGE)
        return data.get("u")
    except (BadSignature, SignatureExpired):
        return None


def require_user(request: Request) -> str:
    user = get_current_user(request)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    return user
