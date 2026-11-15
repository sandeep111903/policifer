import os
import psycopg
from dotenv import load_dotenv

load_dotenv()
db_url = os.environ["DATABASE_URL"]
with psycopg.connect(db_url) as conn:
    with conn.cursor() as cur:
        cur.execute("ALTER TABLE fin.case_ratios DROP CONSTRAINT IF EXISTS case_ratios_status_check;")
        cur.execute("""
            ALTER TABLE fin.case_ratios ADD CONSTRAINT case_ratios_status_check
            CHECK (status IN (
                'OK', 'MISSING_INPUTS', 'DEPENDS_ON_REVIEW', 'DIVISION_BY_ZERO',
                'NEGATIVE_OR_ZERO_EBITDA', 'INVALID_TOTAL_ASSETS', 'PARTIAL'
            ));
        """)
        conn.commit()
print("Postgres case_ratios constraint updated successfully!")
