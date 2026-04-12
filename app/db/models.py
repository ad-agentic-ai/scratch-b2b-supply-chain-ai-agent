"""
Database ORM Models

Defines the core logical data mapping schemas utilized structurally by SQLAlchemy. Covers Customers,
Products, and the Machine Learning relational mappings used for predicting Product Companions (Upselling algorithms).

Dialect compatibility
---------------------
Uses SQLAlchemy's built-in `Uuid` type (added in 2.0) instead of the PostgreSQL-specific
`sqlalchemy.dialects.postgresql.UUID`.  SQLAlchemy renders `Uuid` as:
  - native UUID column on PostgreSQL
  - CHAR(32) on SQLite

This means the same models work for both the PostgreSQL-backed Modes A/B and the
SQLite-backed Mode C (native uv development) without any code-path changes.
"""

import uuid
from typing import List, Optional
from sqlalchemy import String, Numeric, Integer, ForeignKey, Uuid
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    phone_number: Mapped[str] = mapped_column(String, index=True, unique=True)
    company_name: Mapped[str] = mapped_column(String)
    contract_discount_pct: Mapped[float] = mapped_column(Numeric(5, 2), default=0.0)

    # For simplicity in MVP, we track past orders
    orders: Mapped[List["Order"]] = relationship(back_populates="customer", cascade="all, delete-orphan")


class Product(Base):
    __tablename__ = "products"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    sku: Mapped[str] = mapped_column(String, unique=True, index=True)
    logical_name: Mapped[str] = mapped_column(String)
    base_price: Mapped[float] = mapped_column(Numeric(10, 2))
    stock_level: Mapped[int] = mapped_column(Integer, default=0)

    # Note: pgvector can be added here if semantic search is fully implemented
    # logical_vector: Mapped[list[float]] = mapped_column(Vector(1536))


class ProductCompanion(Base):
    __tablename__ = "product_companions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    primary_product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"), index=True)
    companion_product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"))
    confidence_score: Mapped[float] = mapped_column(Numeric(5, 4))  # E.g., 0.95 for 95% confidence

    primary_product: Mapped[Product] = relationship(foreign_keys=[primary_product_id])
    companion_product: Mapped[Product] = relationship(foreign_keys=[companion_product_id])


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"))
    status: Mapped[str] = mapped_column(String, default="pending")  # pending, confirmed, fulfilled
    planned_delivery_date: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    customer: Mapped[Customer] = relationship(back_populates="orders")
    lines: Mapped[List["OrderLine"]] = relationship(back_populates="order", cascade="all, delete-orphan")


class OrderLine(Base):
    __tablename__ = "order_lines"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"))
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[float] = mapped_column(Numeric(10, 2))

    order: Mapped[Order] = relationship(back_populates="lines")
    product: Mapped[Product] = relationship()
