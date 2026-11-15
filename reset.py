import os
import psycopg
from dotenv import load_dotenv

load_dotenv()
conn = psycopg.connect(os.environ["DATABASE_URL"])
conn.execute("UPDATE figures SET description_status = 'PENDING'")
conn.commit()
print('Reset done')
