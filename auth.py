"""
Auth helpers — tokens seguros sin dependencia de PyJWT
Funciona con cualquier versión de Python 3.8+
"""
import hmac, hashlib, base64, json, os, time
from functools import wraps
from flask import request, jsonify, g
from db import get_conn

SECRET = os.environ.get("JWT_SECRET", "permisosRH-secreto-2024").encode()
EXPIRY = 8 * 3600  # 8 horas en segundos

def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

def _b64decode(s: str) -> bytes:
    pad = 4 - len(s) % 4
    if pad != 4:
        s += "=" * pad
    return base64.urlsafe_b64decode(s)

def make_token(user_id: int, rol: str) -> str:
    header  = _b64encode(json.dumps({"alg":"HS256","typ":"JWT"}).encode())
    payload = _b64encode(json.dumps({
        "sub": user_id,
        "rol": rol,
        "exp": int(time.time()) + EXPIRY
    }).encode())
    msg = f"{header}.{payload}".encode()
    sig = _b64encode(hmac.new(SECRET, msg, hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}"

def decode_token(token: str) -> dict:
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("Token malformado")
    header, payload, sig = parts
    # Verificar firma
    msg      = f"{header}.{payload}".encode()
    expected = _b64encode(hmac.new(SECRET, msg, hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        raise ValueError("Firma inválida")
    data = json.loads(_b64decode(payload))
    # Verificar expiración
    if data.get("exp", 0) < int(time.time()):
        raise ValueError("Token expirado")
    return data

def _get_token():
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip()
    return request.cookies.get("token")

def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        raw = _get_token()
        if not raw:
            return jsonify(error="Token requerido"), 401
        try:
            data = decode_token(raw)
        except ValueError as e:
            return jsonify(error=str(e)), 401

        conn = get_conn()
        user = conn.execute(
            "SELECT * FROM usuarios WHERE id=? AND activo=1", (data["sub"],)
        ).fetchone()
        conn.close()

        if not user:
            return jsonify(error="Usuario no encontrado"), 401

        g.user = dict(user)
        return f(*args, **kwargs)
    return wrapper

def require_role(*roles):
    def decorator(f):
        @wraps(f)
        @login_required
        def wrapper(*args, **kwargs):
            if g.user["rol"] not in roles:
                return jsonify(error="Sin permisos suficientes"), 403
            return f(*args, **kwargs)
        return wrapper
    return decorator
