
import sqlite3

conn = sqlite3.connect("taskflow.db")

columns = [
    row[1] for row in conn.execute("PRAGMA table_info(projects)")
]

if "owner_id" not in columns:
    conn.execute("ALTER TABLE projects ADD COLUMN owner_id INTEGER")

conn.commit()
conn.close()

print("Database updated successfully!")
