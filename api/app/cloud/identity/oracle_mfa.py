"""The MFA TOTP device calls: one device per user, a seed made once, and activation with a code.

The codes follow RFC 6238 (HMAC-SHA1, six digits, 30 seconds), and a code is accepted from the
step before, the step of now, or the step after, as an app's clock may be a little off. A step
that was accepted once is not accepted again. After `lock_failures` wrong codes the device is
locked for `lock_minutes`, and a locked device answers 429 until then.
"""

import base64
import hashlib
import hmac
import secrets
import struct
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.cloud import auth, secret_store
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.identity import oracle_shape as shape
from app.cloud.identity.oracle_common import (
    HIDDEN,
    Kept,
    body_json,
    done,
    ocid,
    reply,
    row_of,
    saved,
)
from app.cloud.identity.oracle_users import find_user
from app.cloud.identity.settings_oracle import IdentityOracleSettings
from app.cloud.identity.tables_oracle import OciMfaDevice as Device

STEP_SECONDS = 30
DIGITS = 6
SEED_BYTES = 20
LOCKED = Refused(
    "TooManyRequests", "Too many wrong codes. The device is locked for a while.", 429
)  # not confirmed: the cloud's own error for a locked device
NO_SEED = Refused("IncorrectState", "Generate the seed before the device is activated.", 409)


def totp(seed: bytes, step: int) -> str:
    """The code of one time step. HMAC is the standard primitive here; nothing is made up."""
    mac = hmac.new(seed, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    value = int.from_bytes(mac[offset : offset + 4], "big") & 0x7FFFFFFF
    return f"{value % 10**DIGITS:0{DIGITS}d}"


def step_of(when: datetime) -> int:
    return int(when.timestamp()) // STEP_SECONDS


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when is not None else None


def device_json(row: Device, seed: str | None = None) -> dict[str, Any]:
    answer: dict[str, Any] = {
        "id": ocid("mfaTotpDevice", row.id),
        "userId": ocid("user", row.user_id),
        "timeCreated": _iso(row.created_at),
        "timeExpires": None,
        "lifecycleState": "ACTIVE" if row.activated else "CREATING",
        "inactiveStatus": None,
        "isActivated": row.activated,
    }
    if seed is not None:
        answer["seed"] = seed
    return answer


async def _device(call: Call, caller: Caller, user_ocid: str, device_ocid: str) -> Device:
    user = await find_user(call, caller, user_ocid, lock=True)
    # Locked, so that parallel codes are counted one after the other.
    row = await call.session.scalar(
        select(Device)
        .where(Device.id == row_of("mfaTotpDevice", device_ocid), Device.user_id == user.id)
        .with_for_update()
    )
    if row is None:
        raise HIDDEN
    return row


async def create_device(call: Call, caller: Caller, user_ocid: str) -> Any:
    user = await find_user(call, caller, user_ocid, lock=True)
    existing = await call.session.scalar(select(Device).where(Device.user_id == user.id))
    if existing is not None:
        raise Refused("Conflict", "The user already has an MFA device.", 409)
    row = Device(tenancy=user.tenancy, user_id=user.id)
    call.session.add(row)
    await saved(call.session, row)
    return reply(call, device_json(row))


async def list_devices(call: Call, caller: Caller, user_ocid: str) -> Any:
    user = await find_user(call, caller, user_ocid)
    rows = await call.session.scalars(select(Device).where(Device.user_id == user.id))
    return reply(call, [device_json(row) for row in rows.all()])


async def get_device(call: Call, caller: Caller, user_ocid: str, device_ocid: str) -> Any:
    return reply(call, device_json(await _device(call, caller, user_ocid, device_ocid)))


async def generate_seed(call: Call, caller: Caller, user_ocid: str, device_ocid: str) -> Any:
    """A seed is made once, and it is shown here. It is not shown again by a later read."""
    row = await _device(call, caller, user_ocid, device_ocid)
    if row.activated:
        raise Refused("IncorrectState", "The device is already activated.", 409)
    raw = secrets.token_bytes(SEED_BYTES)
    await call.session.flush()
    row.seed_sealed = secret_store.seal(
        auth.server_secret(call.settings), raw, secret_id=row.user_id, version_id=row.id
    )
    await call.session.flush()
    seed = base64.b32encode(raw).decode().rstrip("=")
    return reply(call, device_json(row, seed=seed))


async def activate(
    call: Call, caller: Caller, user_ocid: str, device_ocid: str, settings: IdentityOracleSettings
) -> Any:
    row = await _device(call, caller, user_ocid, device_ocid)
    now = call.now
    if row.locked_until is not None and row.locked_until > now:
        raise LOCKED
    if row.seed_sealed is None:
        raise NO_SEED
    body = await body_json(call)
    code = body.get("totpToken")
    if not isinstance(code, str) or not code.isdecimal() or len(code) != DIGITS:
        raise shape.invalid("totpToken must be the six digits of the app.")
    seed = _open_seed(call, row)
    matched = _matching_step(seed, code, step_of(now), row.last_step)
    if matched is None:
        _count_failure(row, settings, now)
        # Kept: the count is committed with the refusal, so a guesser cannot undo it by retrying.
        raise Kept("InvalidParameter", "The code is not right.", 400)
    row.activated = True
    row.last_step = matched
    row.failures = 0
    row.locked_until = None
    await call.session.flush()
    return reply(call, device_json(row))


def _open_seed(call: Call, row: Device) -> bytes:
    assert row.seed_sealed is not None
    return secret_store.open_value(
        auth.server_secret(call.settings), row.seed_sealed, row.user_id, row.id
    )


def _matching_step(seed: bytes, code: str, now_step: int, last_step: int) -> int | None:
    """The step the code matches in the window, if it is newer than the last accepted step."""
    # ASCII only: compare_digest refuses other digits as text, and would fail as a server error.
    if not code.isascii():
        return None
    for step in (now_step - 1, now_step, now_step + 1):
        if step > last_step and hmac.compare_digest(totp(seed, step), code):
            return step
    return None


def _count_failure(row: Device, settings: IdentityOracleSettings, now: datetime) -> None:
    row.failures += 1
    if row.failures >= settings.lock_failures:
        row.locked_until = now + timedelta(minutes=settings.lock_minutes)
        row.failures = 0


async def delete_device(call: Call, caller: Caller, user_ocid: str, device_ocid: str) -> Any:
    row = await _device(call, caller, user_ocid, device_ocid)
    await call.session.delete(row)
    await call.session.flush()
    return done(call)
