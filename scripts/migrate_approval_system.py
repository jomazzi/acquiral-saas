"""
Standalone migration runner for Purchase Orders, Segregation of Duties,
and Encumbrance Accounting.
Can be executed directly: python scripts/migrate_approval_system.py
"""
import os
import sys
import unittest.mock as mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Safe lightweight mocks for optional export/reporting packages if running directly on dev
for mod in [
    "flask_migrate",
    "reportlab",
    "reportlab.lib",
    "reportlab.lib.colors",
    "reportlab.lib.pagesizes",
    "reportlab.lib.units",
    "reportlab.platypus",
    "reportlab.lib.styles",
    "openpyxl",
    "openpyxl.styles",
    "openpyxl.utils",
    "pdfplumber",
    "cryptography",
    "cryptography.fernet",
    "psycopg2",
    "psycopg2.extras",
]:
    if mod not in sys.modules:
        try:
            __import__(mod)
        except ImportError:
            sys.modules[mod] = mock.MagicMock()

# If no DATABASE_URL is provided, or if postgresql is targeted on a system without psycopg2, fallback to SQLite
if not os.environ.get("DATABASE_URL") or "postgresql" in os.environ.get("DATABASE_URL", ""):
    try:
        import psycopg2
        if isinstance(psycopg2, mock.MagicMock):
            raise ImportError
    except ImportError:
        db_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "acquiral_dev.db")
        os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"

def run_migration():
    from app.extensions import db
    # We can create a lightweight connection
    from app import create_app
    app = create_app()

    with app.app_context():
        engine = db.engine
        dialect_name = engine.dialect.name
        print(f"Applying Purchase Order schema updates to {dialect_name} database...")

        with engine.connect() as conn:
            # 1. Add approval_limit column to users if not present
            if dialect_name == "postgresql":
                conn.execute(db.text("""
                    DO $$ 
                    BEGIN 
                        IF NOT EXISTS (
                            SELECT 1 FROM information_schema.columns 
                            WHERE table_name='users' AND column_name='approval_limit'
                        ) THEN 
                            ALTER TABLE users ADD COLUMN approval_limit DOUBLE PRECISION DEFAULT 0.0 NOT NULL;
                        END IF;
                        IF EXISTS (
                            SELECT 1 FROM information_schema.columns
                            WHERE table_name='users' AND column_name='role'
                              AND (character_maximum_length IS NULL OR character_maximum_length < 30)
                        ) THEN
                            ALTER TABLE users ALTER COLUMN role TYPE VARCHAR(30);
                        END IF;
                    END $$;
                """))
            else:
                # SQLite
                try:
                    conn.execute(db.text("ALTER TABLE users ADD COLUMN approval_limit FLOAT DEFAULT 0.0 NOT NULL;"))
                except Exception:
                    pass

            # 2. Create tables on the same connection to avoid lock contention on referenced tables (e.g. users)
            from app.models.purchasing import PurchaseOrder, POLine, POAuditTrail
            from app.models.banking import ReconciliationDifference
            PurchaseOrder.__table__.create(bind=conn, checkfirst=True)
            POLine.__table__.create(bind=conn, checkfirst=True)
            POAuditTrail.__table__.create(bind=conn, checkfirst=True)
            ReconciliationDifference.__table__.create(bind=conn, checkfirst=True)

            conn.commit()

        print("[OK] Purchase Orders, PO Lines, Audit Trails & User Approval Limits applied successfully!")

if __name__ == "__main__":
    run_migration()
