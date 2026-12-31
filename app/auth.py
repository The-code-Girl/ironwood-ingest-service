import os
import secrets

from fastapi import Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

security = HTTPBearer()

APP_API_TOKEN = os.getenv("APP_API_TOKEN", "local-dev-token")


def verify_token(
    credentials: HTTPAuthorizationCredentials = Depends(security),
):
    if not secrets.compare_digest(
        credentials.credentials, APP_API_TOKEN
    ):
        raise HTTPException(status_code=401, detail="Invalid token")

    return True
