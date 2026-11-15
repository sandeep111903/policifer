
import os
import psycopg
from dotenv import load_dotenv

load_dotenv()
try:
    conn = psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=10)
    cur = conn.cursor()
    cur.execute('UPDATE figures SET description_status = ''PENDING'' WHERE description_status = ''FAILED''')
    conn.commit()
    print('Reset completed.')
    conn.close()
except Exception as e:
    print('Error:', e)

