import os
import secrets

from fastapi import Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

security = HTTPBearer()


def verify_token(
    credentials: HTTPAuthorizationCredentials = Depends(security),
):
    api_token = os.getenv("APP_API_TOKEN")
    if not api_token:
        raise HTTPException(
            status_code=503,
            detail="Authentication is not configured",
        )
    if not secrets.compare_digest(
        credentials.credentials, api_token
    ):
        raise HTTPException(status_code=401, detail="Invalid token")

    return os.getenv("APP_TENANT_ID", "ironwood-health-alliance")
