"""
Model Context Protocol (MCP) Server

A standalone microservice built with FastMCP.
It acts as the "Brain" of the data layer, encapsulating all B2B business logic.

API Compatibility:
  Uses FastMCP's http_app() with Streamable HTTP transport — modern HTTP protocol for MCP.
"""

import uuid
from typing import List

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from fastmcp import FastMCP

from app.db.init_db import SessionLocal, init_db
from app.db.models import Customer, Product, ProductCompanion

# 1. Initialize FastMCP
mcp = FastMCP("B2B Supply Chain")


# 2. Define tools
@mcp.tool()
def get_customer_info(phone_number: str) -> str:
    """Verifies a caller's identity via phone number."""
    with SessionLocal() as db:
        customer = (
            db.query(Customer).filter(Customer.phone_number == phone_number).first()
        )
        if customer:
            return f"{customer.id}|{customer.company_name}"
        return "NOT_FOUND"


@mcp.tool()
def resolve_logical_part(logical_name: str) -> str:
    """Resolves a fuzzy part name to a canonical SKU."""
    with SessionLocal() as db:
        product = (
            db.query(Product)
            .filter(Product.logical_name.ilike(f"%{logical_name}%"))
            .first()
        )
        if product:
            return product.sku
        return "NOT_FOUND"


@mcp.tool()
def get_b2b_price(customer_id: str, sku: str) -> str:
    """Calculates the contractual B2B price with discounts."""
    with SessionLocal() as db:
        product = db.query(Product).filter(Product.sku == sku).first()
        if not product:
            return "Error: Product not found."
        customer = (
            db.query(Customer).filter(Customer.id == uuid.UUID(customer_id)).first()
        )
        if not customer:
            return "Error: Customer not found."
        discount_multiplier = (100.0 - float(customer.contract_discount_pct)) / 100.0
        final_price = float(product.base_price) * discount_multiplier
        discount_pct = float(customer.contract_discount_pct)
        discount_str = f"{discount_pct:g}"
        return f"${final_price:.2f} (Base: ${product.base_price:.2f}, Discount: {discount_str}%)"


@mcp.tool()
def get_upsell_recommendations(current_cart_skus: List[str]) -> str:
    """Finds companion products for upselling."""
    if not current_cart_skus:
        return "No items in cart."
    with SessionLocal() as db:
        cart_products = (
            db.query(Product).filter(Product.sku.in_(current_cart_skus)).all()
        )
        cart_ids = [p.id for p in cart_products]
        if not cart_ids:
            return "Could not match cart SKUs."
        companions = (
            db.query(ProductCompanion)
            .filter(ProductCompanion.primary_product_id.in_(cart_ids))
            .limit(3)
            .all()
        )
        results = []
        for comp in companions:
            c_prod = (
                db.query(Product)
                .filter(Product.id == comp.companion_product_id)
                .first()
            )
            if c_prod:
                results.append(
                    f"Consider suggesting: {c_prod.logical_name} (SKU: {c_prod.sku})"
                )
        return "\n".join(results) if results else "No recommendations."


# 3. Build the FastMCP HTTP ASGI app (must be created before the FastAPI parent app
#    so its lifespan can be wired in below).
from contextlib import asynccontextmanager

mcp_http_app = mcp.http_app(transport="streamable-http", path="/")


@asynccontextmanager
async def lifespan(app):
    """Combined lifespan: seed the DB, then run the MCP session-manager task group."""
    init_db()
    async with mcp_http_app.lifespan(app):
        yield


api = FastAPI(title="B2B MCP Sidecar", lifespan=lifespan)


@api.get("/health")
async def health_check():
    return JSONResponse({"status": "ok"})


@api.get("/", response_class=HTMLResponse)
async def dashboard():
    tools = [
        ("get_customer_info", "Verifies a caller's identity via phone number."),
        ("resolve_logical_part", "Resolves a fuzzy part name to a canonical SKU."),
        ("get_b2b_price", "Calculates the contractual B2B price with discounts."),
        ("get_upsell_recommendations", "Finds companion products for upselling."),
    ]
    cards = "\n".join(
        f'<div class="tool-card"><h3>{name}</h3><p>{desc}</p></div>'
        for name, desc in tools
    )
    return f"""<!DOCTYPE html>
<html><head><title>B2B MCP Tool Registry</title></head>
<body>
<h1>B2B MCP Tool Registry</h1>
<p>Tools are accessible via Streamable HTTP at /mcp/</p>
{cards}
</body></html>"""


# 4. Mount the pre-built FastMCP HTTP ASGI app.
# path="/" ensures the internal route sits at "/" so requests to the FastAPI
# mount-point "/mcp/" are forwarded correctly.
api.mount("/mcp/", mcp_http_app)

app = api
