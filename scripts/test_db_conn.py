import os
import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

load_dotenv()
db_url = os.environ["DATABASE_URL"]
with psycopg.connect(db_url, row_factory=dict_row) as conn:
    with conn.cursor() as cur:
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'fin' ORDER BY table_name")
        tables = [r["table_name"] for r in cur.fetchall()]
        print(f"Connected to DB! Found {len(tables)} tables in 'fin' schema:")
        for t in tables:
            print(" -", t)
