"""Sign in, sign out, and who is asking."""

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from pydantic import BaseModel, StringConstraints
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.api.guard import SignInLimit, address_of
from app.db.models import Role, User
from app.db.session import get_engine
from app.settings import Settings, get_settings
from app.users import SESSION_SECONDS, make_token, read_token, sign_in

COOKIE = "session"
router = APIRouter(prefix="/api")
Db = Annotated[Engine, Depends(get_engine)]
Config = Annotated[Settings, Depends(get_settings)]


def signed_in(
    engine: Db, settings: Config, session: Annotated[str | None, Cookie()] = None
) -> User:
    with Session(engine, expire_on_commit=False) as db:
        user = read_token(db, session, settings.session_secret) if session else None
    if user is None:
        raise HTTPException(401, "Sign in to continue.")
    return user


Officer = Annotated[User, Depends(signed_in)]


class Credentials(BaseModel):
    username: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
    password: Annotated[str, StringConstraints(max_length=200)]


class Me(BaseModel):
    username: str
    display_name: str
    role: Role

    @classmethod
    def of(cls, user: User) -> "Me":
        return cls(username=user.username, display_name=user.display_name, role=user.role)


def sign_in_limit(request: Request) -> SignInLimit:
    limit: SignInLimit = request.app.state.sign_in_limit
    return limit


@router.post("/auth/login")
def login(
    body: Credentials,
    request: Request,
    response: Response,
    engine: Db,
    settings: Config,
    limit: Annotated[SignInLimit, Depends(sign_in_limit)],
) -> Me:
    address = address_of(request)
    with Session(engine) as db:
        with limit:
            limit.check(address)
            user = sign_in(db, body.username, body.password)
        if user is None:
            limit.failed(address)
            raise HTTPException(401, "The user name or password is wrong.")
        response.set_cookie(
            COOKIE,
            make_token(user, settings.session_secret),
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            secure=settings.public_base_url.startswith("https:"),
        )
        return Me.of(user)


@router.post("/auth/logout", status_code=204)
def logout(response: Response) -> None:
    response.delete_cookie(COOKIE)


@router.get("/me")
def me(user: Officer) -> Me:
    return Me.of(user)
