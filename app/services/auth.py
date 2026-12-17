from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.security import hash_password, verify_password
from app.models import Customer
from app.schemas.auth import RegisterRequest

# Used to keep login timing similar whether or not the email exists.
_DUMMY_HASH = hash_password("not-a-real-password")


def register_customer(db: Session, data: RegisterRequest) -> Customer:
    email = data.email.lower()
    if db.scalar(select(Customer).where(func.lower(Customer.email) == email)):
        raise AppError(409, "EMAIL_ALREADY_REGISTERED", "A customer with this email already exists")
    customer = Customer(email=email, name=data.name.strip(), password_hash=hash_password(data.password))
    db.add(customer)
    db.commit()
    db.refresh(customer)
    return customer


def authenticate(db: Session, email: str, password: str) -> Customer:
    customer = db.scalar(select(Customer).where(func.lower(Customer.email) == email.lower()))
    if customer is None:
        verify_password(password, _DUMMY_HASH)
        raise AppError(401, "INVALID_CREDENTIALS", "Invalid email or password")
    if not verify_password(password, customer.password_hash):
        raise AppError(401, "INVALID_CREDENTIALS", "Invalid email or password")
    return customer
