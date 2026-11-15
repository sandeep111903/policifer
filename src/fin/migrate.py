import os
import psycopg
from dotenv import load_dotenv

load_dotenv()


def _require_db_url() -> str:
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL environment variable is not set")
    return db_url


def run_migration(clear_data: bool = True) -> None:
    migration_file = "db/migrations/fin/001_create_fin_schema.sql"
    with open(migration_file, "r", encoding="utf-8") as f:
        sql = f.read()

    print("Connecting to database...")
    with psycopg.connect(_require_db_url(), autocommit=True) as conn:
        with conn.cursor() as cur:
            if clear_data:
                print("Clearing existing data in fin.* tables prior to schema changes...")
                cur.execute(
                    """
                    DO $$
                    DECLARE
                        r RECORD;
                    BEGIN
                        FOR r IN (SELECT tablename FROM pg_tables WHERE schemaname = 'fin') LOOP
                            EXECUTE 'TRUNCATE TABLE fin.' || quote_ident(r.tablename) || ' RESTART IDENTITY CASCADE';
                        END LOOP;
                    END $$;
                    """
                )
                print("All existing fin.* table data cleared.")

            print("Executing migration 001_create_fin_schema.sql...")
            cur.execute(sql)
            print("Migration applied successfully!")

            # Verify tables in fin schema
            cur.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'fin' ORDER BY table_name"
            )
            tables = [r[0] for r in cur.fetchall()]
            print(f"Verified {len(tables)} tables in schema 'fin':")
            for t in tables:
                print(f"  - fin.{t}")


if __name__ == "__main__":
    run_migration(clear_data=True)
