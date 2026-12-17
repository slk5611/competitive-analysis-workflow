from fastapi import APIRouter, status

from app.api.deps import DB, CurrentCustomer
from app.core.security import create_access_token
from app.schemas.auth import CustomerOut, LoginRequest, RegisterRequest, TokenResponse
from app.services import auth as auth_service

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=CustomerOut, status_code=status.HTTP_201_CREATED)
def register(data: RegisterRequest, db: DB):
    return auth_service.register_customer(db, data)


@router.post("/login", response_model=TokenResponse)
def login(data: LoginRequest, db: DB):
    customer = auth_service.authenticate(db, data.email, data.password)
    token, expires_in = create_access_token(customer.id)
    return TokenResponse(access_token=token, expires_in=expires_in)


@router.get("/me", response_model=CustomerOut)
def me(customer: CurrentCustomer):
    return customer
