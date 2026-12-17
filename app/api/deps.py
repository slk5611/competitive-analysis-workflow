from typing import Annotated

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import decode_access_token
from app.models import Customer

_bearer = HTTPBearer(auto_error=False)

DB = Annotated[Session, Depends(get_db)]


def get_current_customer(
    db: DB, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> Customer:
    """Resolve the customer from the bearer token."""
    if creds is None:
        raise AppError(401, "UNAUTHORIZED", "Missing bearer token")
    try:
        customer_id = decode_access_token(creds.credentials)
    except (jwt.PyJWTError, ValueError):
        raise AppError(401, "UNAUTHORIZED", "Invalid or expired token") from None
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise AppError(401, "UNAUTHORIZED", "Unknown customer")
    return customer


CurrentCustomer = Annotated[Customer, Depends(get_current_customer)]
