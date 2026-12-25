"""Officer accounts: passwords and signed session cookies.

    python -m app.users officer1 "First Officer"          # prints a new password, once
    python -m app.users admin1 "Team Lead" --admin

Run it again for the same name to replace a lost password. That also ends open sessions.
"""

import argparse
import hashlib
import hmac
import secrets
import time
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit.log import record
from app.db.models import Role, User
from app.db.session import get_engine

SESSION_SECONDS = 12 * 60 * 60
_COST = {"n": 2**14, "r": 8, "p": 1}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, **_COST).hex()}"


def password_matches(password: str, stored: str) -> bool:
    salt, digest = stored.split("$")
    found = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **_COST)
    return hmac.compare_digest(found.hex(), digest)


_NOBODY = hash_password(secrets.token_hex(16))


def sign_in(session: Session, username: str, password: str) -> User | None:
    user = session.scalar(select(User).where(User.username == username))
    # An unknown name takes as long as a wrong password, so names cannot be guessed.
    correct = password_matches(password, user.password_hash if user else _NOBODY)
    return user if correct else None


def make_token(user: User, secret: str, *, now: float | None = None) -> str:
    expires = int((time.time() if now is None else now) + SESSION_SECONDS)
    return f"{user.id}.{expires}.{_signature(user, expires, secret)}"


def read_token(session: Session, token: str, secret: str) -> User | None:
    try:
        user_id, expires_text, signature = token.split(".")
        user, expires = session.get(User, UUID(user_id)), int(expires_text)
    except ValueError:
        return None
    if user is None or expires < time.time():
        return None
    correct = hmac.compare_digest(signature.encode(), _signature(user, expires, secret).encode())
    return user if correct else None


def _signature(user: User, expires: int, secret: str) -> str:
    # With the password hash inside, a new password makes old cookies useless.
    text = f"{user.id}.{expires}.{user.password_hash}"
    return hmac.new(secret.encode(), text.encode(), hashlib.sha256).hexdigest()


def set_password(session: Session, username: str, display_name: str, role: Role) -> str:
    """Creates the account if needed. Returns the new password, which is not kept."""
    password = secrets.token_urlsafe(12)
    user = session.scalar(select(User).where(User.username == username))
    action = "user.password_replaced" if user else "user.created"
    if user is None:
        user = User(username=username)
        session.add(user)
    user.display_name, user.role = display_name, role
    user.password_hash = hash_password(password)
    record(session, action, after={"username": username, "role": role.value})
    return password


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.users")
    parser.add_argument("username")
    parser.add_argument("display_name")
    parser.add_argument("--admin", action="store_true")
    args = parser.parse_args()
    role = Role.ADMIN if args.admin else Role.OFFICER
    with Session(get_engine()) as session, session.begin():
        password = set_password(session, args.username, args.display_name, role)
    print(f"{args.username}: {password}")


if __name__ == "__main__":
    main()
