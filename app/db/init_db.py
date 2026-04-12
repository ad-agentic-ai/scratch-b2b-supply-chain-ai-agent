"""
Database Bootstrapper & Resilient Seeder

Orchestrates schema construction and mock data seeding for the B2B supply chain
MCP microservice. Includes a 'wait_for_postgres' polling loop to ensure container
stability during cold-starts in multi-service Docker Compose environments.

Authentication strategy
-----------------------
Local / Docker Compose (MODEL_PROVIDER=ollama):
  DATABASE_URL env var contains a full postgresql+psycopg://user:password@host/db
  connection string — set in docker-compose.yml.

Azure (MODEL_PROVIDER=azure):
  DATABASE_URL contains a *passwordless* DSN:
    postgresql+psycopg://agentadmin@<host>:5432/supply_chain_db

  A fresh Entra (Azure AD) token is fetched via ManagedIdentityCredential and
  injected as the password before each engine is created.  PostgreSQL Flexible
  Server validates the short-lived token against Entra — no static password is
  required or stored anywhere.

Seed data is calibrated to match the assertions in the integration test suite:
  - Customer: Global Manufacturing (+15551234567), 15% discount
  - Product:  GASK-12-IND (12-inch industrial gasket), base $150.00
  - Companion: Sealing Compound (SEAL-COMP) with high confidence score
"""
import os
import uuid
import time
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

from app.db.models import Base, Customer, Product, ProductCompanion

# ---------------------------------------------------------------------------
# Resolve DATABASE_URL — with optional Managed Identity token injection
# ---------------------------------------------------------------------------

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./supply_chain.db")
PROVIDER = os.getenv("MODEL_PROVIDER", "ollama").lower()

# Postgres token scope for Azure AD authentication
_PG_TOKEN_SCOPE = "https://ossrdbms-aad.database.windows.net/.default"


def _build_engine():
    """
    Build a SQLAlchemy engine, injecting an Entra token as the password when
    running in Azure (MODEL_PROVIDER=azure).

    In local/Docker mode the DATABASE_URL already contains the password, so
    no token is needed.
    """
    # SQLite shortcut (unit tests / offline dev)
    if "sqlite" in DATABASE_URL:
        return create_engine(DATABASE_URL, connect_args={"check_same_thread": False})

    if PROVIDER == "azure":
        # Lazy import — azure-identity is not required for local dev
        try:
            from azure.identity import ManagedIdentityCredential  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "azure-identity package is required when MODEL_PROVIDER=azure. "
                "Add 'azure-identity' to requirements.txt."
            ) from exc

        credential = ManagedIdentityCredential()

        def _get_token():
            token = credential.get_token(_PG_TOKEN_SCOPE)
            return token.token

        eng = create_engine(DATABASE_URL, connect_args={"sslmode": "require"})

        # Inject a fresh Entra token before every new connection is opened.
        # psycopg3 supports passing 'password' in the execution-level options dict.
        @event.listens_for(eng, "do_connect")
        def provide_token(dialect, conn_rec, cargs, cparams):
            cparams["password"] = _get_token()

        return eng

    # Local / Docker Compose — connection string already has the password
    return create_engine(DATABASE_URL)


engine = _build_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


# ---------------------------------------------------------------------------
# Startup helper
# ---------------------------------------------------------------------------

def wait_for_postgres(timeout: int = 60) -> bool:
    """
    Poll the database connection until it's ready or the timeout elapses.
    Prevents startup crashes in Docker Compose when the app boots before Postgres.
    """
    start_time = time.time()
    while True:
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
                return True
        except Exception:
            if time.time() - start_time > timeout:
                return False
            time.sleep(2)


# ---------------------------------------------------------------------------
# Schema init + seeding
# ---------------------------------------------------------------------------

def init_db():
    """Drop, recreate, and seed all tables with canonical B2B test data."""
    if not wait_for_postgres():
        print("CRITICAL: Database not available after timeout. Skipping init.")
        return

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    db = SessionLocal()

    try:
        # ── Customers ────────────────────────────────────────────────────────
        c1 = Customer(
            id=uuid.uuid4(),
            phone_number="+15551234567",
            company_name="Global Manufacturing",   # matches test assertion
            contract_discount_pct=15.0             # 15% → $127.50 on GASK-12-IND
        )
        c2 = Customer(
            id=uuid.uuid4(),
            phone_number="+15559876543",
            company_name="Globex Industries",
            contract_discount_pct=5.0
        )
        db.add_all([c1, c2])

        # ── Products ─────────────────────────────────────────────────────────
        p_gasket = Product(
            sku="GASK-12-IND",               # matches test assertion exactly
            logical_name="12-inch gasket",
            base_price=150.00,              # $150 * 0.85 = $127.50
            stock_level=500
        )
        p_bolts = Product(
            sku="BOLT-M12",
            logical_name="M12 fixing bolts",
            base_price=8.00,
            stock_level=2000
        )
        p_sealant = Product(
            sku="SEAL-COMP",
            logical_name="Sealing Compound",  # matches upsell assertion
            base_price=45.00,
            stock_level=200
        )
        db.add_all([p_gasket, p_bolts, p_sealant])
        db.commit()  # commit first so PKs are available for companions

        # ── Product Companions (gap analysis upsell data) ─────────────────────
        comp1 = ProductCompanion(
            primary_product_id=p_gasket.id,
            companion_product_id=p_sealant.id,
            confidence_score=0.92   # high confidence → appears in upsell test
        )
        comp2 = ProductCompanion(
            primary_product_id=p_gasket.id,
            companion_product_id=p_bolts.id,
            confidence_score=0.75
        )
        db.add_all([comp1, comp2])
        db.commit()
        print("✅ Database seeded successfully.")

    except Exception as e:
        print(f"Error seeding DB: {e}")
        db.rollback()
    finally:
        db.close()


if __name__ == "__main__":
    init_db()
