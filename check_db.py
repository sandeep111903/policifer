
import os
import psycopg
from dotenv import load_dotenv

load_dotenv()
try:
    conn = psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=10)
    cur = conn.cursor()
    cur.execute('SELECT COUNT(*) FROM documents')
    print('Connected! documents count:', cur.fetchone()[0])
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' ORDER BY table_name")
    print('Tables:', [r[0] for r in cur.fetchall()])
    conn.close()
except Exception as e:
    print('Error:', e)

