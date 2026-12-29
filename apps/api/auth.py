"""Sign-in for the API. Nothing here trusts the request body."""

from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from apps.api.errors import ApiError
from packages.access import Caller, caller_for_token

_bearer = HTTPBearer(auto_error=False)


def signed_in(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> Caller:
    caller = credentials and caller_for_token(request.app.state.engine, credentials.credentials)
    if not caller:
        raise ApiError(401, "NOT_SIGNED_IN", "A valid access token is required.")
    request.state.caller = caller  # for the log
    return caller


def allowed(permission: str):
    """A dependency that returns the caller if their role has the permission."""

    def check(caller: Annotated[Caller, Depends(signed_in)]) -> Caller:
        if not caller.may(permission):
            raise ApiError(403, "NOT_ALLOWED", "Your role does not allow this.")
        return caller

    return check
