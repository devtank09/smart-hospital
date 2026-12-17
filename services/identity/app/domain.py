"""Pure identity logic: signing keys / JWKS, token minting, password hashing, lockout, env parsing."""

from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

HASHER = PasswordHasher()  # argon2id by default
# Pre-computed hash used to equalise timing when the username does not exist.
_DUMMY_HASH = HASHER.hash("not-a-real-password")

LOCKOUT_THRESHOLD = 5
LOCKOUT_MINUTES = 15
PERSONAS = {
    "patient1": "patient", "receptionist1": "receptionist", "doctor1": "doctor", "nurse1": "nurse",
    "labtech1": "lab_technician", "pharmacist1": "pharmacist", "billing1": "billing_officer",
    "admin1": "admin", "sre1": "sre",
}

# docs/06 §2 role-based access matrix (R read, W write, O own, A approve).
PERMISSION_MATRIX: dict[str, dict[str, str]] = {
    "patient": {"patient": "R/W (O)", "appointments": "R/W (O)", "emr": "R summary (O)", "lab": "R released (O)",
                "pharmacy": "-", "billing": "R (O)", "beds": "-", "telemetry": "-"},
    "receptionist": {"patient": "R/W", "appointments": "R/W", "emr": "-", "lab": "-", "pharmacy": "-",
                     "billing": "-", "beds": "R", "telemetry": "-"},
    "doctor": {"patient": "R", "appointments": "R", "emr": "R/W/A", "lab": "R, order", "pharmacy": "R, prescribe",
               "billing": "-", "beds": "R", "telemetry": "-"},
    "nurse": {"patient": "R", "appointments": "R", "emr": "R/W (vitals)", "lab": "R", "pharmacy": "R",
              "billing": "-", "beds": "R/W", "telemetry": "-"},
    "lab_technician": {"patient": "R minimal", "appointments": "-", "emr": "-", "lab": "R/W", "pharmacy": "-",
                       "billing": "-", "beds": "-", "telemetry": "-"},
    "pharmacist": {"patient": "R minimal", "appointments": "-", "emr": "R prescriptions (+ allergies)", "lab": "-",
                   "pharmacy": "R/W/A", "billing": "-", "beds": "-", "telemetry": "-"},
    "billing_officer": {"patient": "R minimal (+ insurance)", "appointments": "R", "emr": "-", "lab": "-",
                        "pharmacy": "-", "billing": "R/W/A", "beds": "-", "telemetry": "-"},
    "admin": {"patient": "R", "appointments": "R", "emr": "-", "lab": "-", "pharmacy": "R", "billing": "R",
              "beds": "R/W", "telemetry": "R aggregates"},
    "sre": {"patient": "-", "appointments": "-", "emr": "-", "lab": "-", "pharmacy": "-", "billing": "-",
            "beds": "-", "telemetry": "R (no patient content)"},
    "system": {"*": "Scoped by agent claim + forwarded user token (tool_allowlist.yaml)"},
}


def _b64u(n: int) -> str:
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@dataclass
class SigningKey:
    private_pem: str
    public_pem: str
    kid: str
    jwk: dict

    @classmethod
    def from_pem(cls, pem: str) -> SigningKey:
        key = serialization.load_pem_private_key(pem.encode(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError("JWT signing key must be RSA")
        pub = key.public_key()
        nums = pub.public_numbers()
        e, n = _b64u(nums.e), _b64u(nums.n)
        # RFC 7638 thumbprint as kid
        canon = json.dumps({"e": e, "kty": "RSA", "n": n}, separators=(",", ":"), sort_keys=True)
        kid = base64.urlsafe_b64encode(hashlib.sha256(canon.encode()).digest()).rstrip(b"=").decode()
        public_pem = pub.public_bytes(serialization.Encoding.PEM,
                                      serialization.PublicFormat.SubjectPublicKeyInfo).decode()
        jwk = {"kty": "RSA", "use": "sig", "alg": "RS256", "kid": kid, "n": n, "e": e}
        return cls(private_pem=pem, public_pem=public_pem, kid=kid, jwk=jwk)

    @classmethod
    def generate(cls) -> SigningKey:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        return cls.from_pem(pem)

    def jwks(self) -> dict:
        return {"keys": [self.jwk]}

    def mint(self, *, sub: str, role: str, issuer: str, audience: str, ttl: int, patient_id: str | None = None,
             staff_id: str | None = None, agent: str | None = None) -> tuple[str, dict]:
        now = int(time.time())
        claims: dict = {"sub": sub, "role": role, "iss": issuer, "aud": audience, "iat": now, "exp": now + ttl,
                        "jti": uuid.uuid4().hex}
        if patient_id:
            claims["patient_id"] = str(patient_id)
        if staff_id:
            claims["staff_id"] = str(staff_id)
        if agent:
            claims["agent"] = agent
        token = jwt.encode(claims, self.private_pem, algorithm="RS256", headers={"kid": self.kid})
        return token, claims


def hash_secret(secret: str) -> str:
    return HASHER.hash(secret)


def verify_secret(stored_hash: str | None, secret: str) -> bool:
    try:
        return HASHER.verify(stored_hash or _DUMMY_HASH, secret) and stored_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def is_locked(locked_until: datetime | None, now: datetime) -> bool:
    return locked_until is not None and locked_until > now


def register_failure(failed_attempts: int, now: datetime) -> tuple[int, datetime | None]:
    """Return the new (failed_attempts, locked_until) after a bad password."""
    n = failed_attempts + 1
    if n >= LOCKOUT_THRESHOLD:
        return 0, now + timedelta(minutes=LOCKOUT_MINUTES)
    return n, None


def parse_system_clients(raw: str) -> list[tuple[str, str, str]]:
    """``"client_id:secret:agent;..."`` → [(client_id, secret, agent)]. Malformed entries are skipped."""
    out = []
    for part in (raw or "").split(";"):
        bits = part.strip().split(":")
        if len(bits) == 3 and all(b.strip() for b in bits):
            out.append((bits[0].strip(), bits[1].strip(), bits[2].strip()))
    return out
