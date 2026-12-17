import os
import re
from flask import Flask, request, redirect, session
from werkzeug.security import generate_password_hash, check_password_hash
import sqlite3
try:
    import psycopg
    from psycopg.rows import dict_row
    DB_INTEGRITY_ERRORS = (sqlite3.IntegrityError, psycopg.IntegrityError)
except ImportError:
    psycopg = None
    dict_row = None
    DB_INTEGRITY_ERRORS = (sqlite3.IntegrityError,)
from html import escape
from datetime import date

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "local-development-only-key")
DB_NAME = "taskflow.db"
STATUSES = ["To Do", "In Progress", "Completed"]
PRIORITIES = ["Low", "Medium", "High"]


class DatabaseConnection:
    """Adapter for shared SQLite/PostgreSQL queries."""
    def __init__(self, connection, is_postgres=False):
        self.connection = connection
        self.is_postgres = is_postgres

    def execute(self, sql, params=()):
        if self.is_postgres:
            query = sql.replace("?", "%s")
            if query.lstrip().upper().startswith("INSERT OR IGNORE"):
                query = re.sub(r"^\s*INSERT OR IGNORE", "INSERT", query,
                               count=1, flags=re.IGNORECASE)
                query = query.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
            return self.connection.execute(query, params)
        return self.connection.execute(sql, params)

    def commit(self):
        return self.connection.commit()

    def close(self):
        return self.connection.close()


def get_db():
    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        if psycopg is None:
            raise RuntimeError(
                "PostgreSQL driver is missing. Install dependencies from requirements.txt."
            )
        connection = psycopg.connect(database_url, row_factory=dict_row)
        return DatabaseConnection(connection, is_postgres=True)
    connection = sqlite3.connect(DB_NAME)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return DatabaseConnection(connection)


def init_db():
    """Create tables in Neon PostgreSQL or local SQLite."""
    database_url = os.environ.get("DATABASE_URL")
    conn = get_db()

    if database_url:
        conn.execute("""CREATE TABLE IF NOT EXISTS users (
            id BIGSERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS projects (
            id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL, description TEXT,
            owner_id BIGINT, owner TEXT)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS tasks (
            id BIGSERIAL PRIMARY KEY, project_id BIGINT NOT NULL,
            title TEXT NOT NULL, description TEXT, assigned_to TEXT,
            priority TEXT DEFAULT 'Medium', status TEXT DEFAULT 'To Do',
            due_date TEXT)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS comments (
            id BIGSERIAL PRIMARY KEY, task_id BIGINT NOT NULL,
            username TEXT NOT NULL, comment TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS project_members (
            id BIGSERIAL PRIMARY KEY, project_id BIGINT NOT NULL,
            user_id BIGINT NOT NULL, role TEXT DEFAULT 'Member',
            UNIQUE(project_id, user_id))""")

        conn.execute("ALTER TABLE projects ADD COLUMN IF NOT EXISTS owner_id BIGINT")
        conn.execute("ALTER TABLE projects ADD COLUMN IF NOT EXISTS owner TEXT")
        conn.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS priority TEXT DEFAULT 'Medium'")
        conn.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS status TEXT DEFAULT 'To Do'")
        conn.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS assigned_to TEXT")
        conn.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS due_date TEXT")
    else:
        conn.execute("""CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL, password TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            description TEXT, owner_id INTEGER, owner TEXT)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL,
            title TEXT NOT NULL, description TEXT, assigned_to TEXT,
            priority TEXT DEFAULT 'Medium', status TEXT DEFAULT 'To Do',
            due_date TEXT)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL,
            username TEXT NOT NULL, comment TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS project_members (
            id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL, role TEXT DEFAULT 'Member',
            UNIQUE(project_id, user_id))""")

        project_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(projects)")
        }
        if "owner_id" not in project_columns:
            conn.execute("ALTER TABLE projects ADD COLUMN owner_id INTEGER")
        if "owner" not in project_columns:
            conn.execute("ALTER TABLE projects ADD COLUMN owner TEXT")

        task_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(tasks)")
        }
        if "priority" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN priority TEXT DEFAULT 'Medium'")
        if "status" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN status TEXT DEFAULT 'To Do'")
        if "assigned_to" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN assigned_to TEXT")
        if "due_date" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN due_date TEXT")

    # Restore owner membership for older projects.
    old_projects = conn.execute(
        "SELECT id, owner_id, owner FROM projects"
    ).fetchall()
    for project in old_projects:
        owner_id = project["owner_id"]
        if owner_id is None and project["owner"]:
            user = conn.execute(
                "SELECT id FROM users WHERE username = ?", (project["owner"],)
            ).fetchone()
            if user:
                owner_id = user["id"]
                conn.execute(
                    "UPDATE projects SET owner_id = ? WHERE id = ?",
                    (owner_id, project["id"])
                )
        if owner_id is not None:
            conn.execute("""
                INSERT OR IGNORE INTO project_members (project_id, user_id, role)
                VALUES (?, ?, 'Owner')
            """, (project["id"], owner_id))

    conn.commit()
    conn.close()


# Initialize database when the application starts
init_db()


def page(content):
    return """
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>TaskFlow</title>
        <style>
            * { box-sizing: border-box; }
            body {
                font-family: Arial, sans-serif;
                background: #f3f5fa;
                margin: 0;
                color: #222;
            }
            header {
                background: #263b80;
                color: white;
                padding: 18px 30px;
            }
            header h2 { margin: 0; }
            main {
                max-width: 1200px;
                margin: 25px auto;
                padding: 18px;
            }
            .card {
                background: white;
                padding: 20px;
                margin: 15px 0;
                border-radius: 12px;
                box-shadow: 0 2px 8px #ddd;
            }
            input, textarea, select {
                width: 100%;
                padding: 11px;
                margin: 8px 0 14px;
                border: 1px solid #ccc;
                border-radius: 6px;
                font: inherit;
            }
            textarea { min-height: 75px; resize: vertical; }
            button, .btn {
                background: #263b80;
                color: white;
                padding: 10px 15px;
                border: 0;
                border-radius: 6px;
                cursor: pointer;
                text-decoration: none;
                display: inline-block;
                font: inherit;
            }
            button:hover, .btn:hover { opacity: .9; }
            .danger { background: #c83d4d; }
            .secondary { background: #64748b; }
            .columns {
                display: grid;
                grid-template-columns: repeat(3, minmax(0, 1fr));
                gap: 15px;
                align-items: start;
            }
            .column {
                background: #e9edf7;
                padding: 14px;
                border-radius: 10px;
                min-height: 180px;
            }
            .task {
                background: white;
                padding: 14px;
                margin: 12px 0;
                border-radius: 8px;
                box-shadow: 0 1px 5px #ccc;
                overflow-wrap: anywhere;
            }
            .muted { color: #666; font-size: 14px; }
            .overdue { color: #c62828; font-weight: bold; }
            .due-soon { color: #a16207; font-weight: bold; }
            .stats {
                display: grid;
                grid-template-columns: repeat(4, minmax(0, 1fr));
                gap: 12px;
            }
            .stat {
                background: #eef2ff;
                padding: 16px;
                border-radius: 10px;
            }
            .stat strong { display: block; font-size: 25px; margin-top: 6px; }
            .progress-track {
                height: 12px;
                background: #e5e7eb;
                border-radius: 20px;
                overflow: hidden;
                margin: 8px 0;
            }
            .progress-fill {
                height: 100%;
                background: #2e8b57;
            }
            .filters {
                display: grid;
                grid-template-columns: 2fr 1fr 1fr auto;
                gap: 10px;
                align-items: end;
            }
            .filters input, .filters select { margin-bottom: 0; }
            .inline-form { display: inline-block; }
            a { color: #263b80; }
            header a { color: white; margin-left: 15px; }
            @media (max-width: 800px) {
                .columns { grid-template-columns: 1fr; }
                .stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
                .filters { grid-template-columns: 1fr; }
                main { padding: 12px; }
            }
            @media (max-width: 420px) {
                header { padding: 16px; }
                .stats { grid-template-columns: 1fr 1fr; }
                .card { padding: 15px; }
            }
        </style>
    </head>
    <body>
        <header><h2>TaskFlow</h2></header>
        <main>
    """ + content + """
        </main>
    </body>
    </html>
    """


def logged_in():
    return "user_id" in session


def get_project(project_id):
    if not logged_in():
        return None
    conn = get_db()
    project = conn.execute("""
        SELECT projects.*
        FROM projects
        JOIN project_members ON projects.id = project_members.project_id
        WHERE projects.id = ? AND project_members.user_id = ?
    """, (project_id, session["user_id"])).fetchone()
    conn.close()
    return project


def is_project_owner(project_id):
    if not logged_in():
        return False
    conn = get_db()
    membership = conn.execute("""
        SELECT role FROM project_members
        WHERE project_id = ? AND user_id = ?
    """, (project_id, session["user_id"])).fetchone()
    conn.close()
    return bool(membership and membership["role"] == "Owner")


def task_due_label(due_date):
    if not due_date:
        return "<p class='muted'>Due date: Not set</p>"
    try:
        parsed = date.fromisoformat(due_date)
    except ValueError:
        return "<p class='muted'>Due date: Invalid date</p>"

    today = date.today()
    if parsed < today:
        css_class = "overdue"
        label = "Overdue"
    elif parsed == today:
        css_class = "due-soon"
        label = "Due today"
    else:
        css_class = "muted"
        label = "Due date"
    return (
        f"<p class='{css_class}'>"
        f"{label}: {escape(parsed.strftime('%d %b %Y'))}</p>"
    )


@app.route("/")
def home():
    return redirect("/dashboard" if logged_in() else "/login")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not username or not password:
            return "Username and password are required.", 400

        conn = get_db()
        try:
            conn.execute(
                "INSERT INTO users (username, password) VALUES (?, ?)",
                (username, generate_password_hash(password))
            )
            conn.commit()
        except DB_INTEGRITY_ERRORS:
            conn.close()
            return "Username already exists. <a href='/register'>Try again</a>"
        conn.close()
        return redirect("/login")

    return page("""
        <div class="card">
            <h2>Create Account</h2>
            <form method="POST">
                <input name="username" placeholder="Username" required>
                <input name="password" type="password" placeholder="Password" required>
                <button type="submit">Register</button>
            </form>
            <p>Already registered? <a href="/login">Login</a></p>
        </div>
    """)


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        conn = get_db()
        user = conn.execute(
            "SELECT * FROM users WHERE username = ?", (username,)
        ).fetchone()
        conn.close()

        if user and check_password_hash(user["password"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            return redirect("/dashboard")
        return "Invalid username or password. <a href='/login'>Try again</a>"

    return page("""
        <div class="card">
            <h2>Login to TaskFlow</h2>
            <form method="POST">
                <input name="username" placeholder="Username" required>
                <input name="password" type="password" placeholder="Password" required>
                <button type="submit">Login</button>
            </form>
            <p>New user? <a href="/register">Create Account</a></p>
        </div>
    """)


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")


@app.route("/dashboard")
def dashboard():
    if not logged_in():
        return redirect("/login")

    conn = get_db()
    projects = conn.execute("""
        SELECT DISTINCT projects.*
        FROM projects
        JOIN project_members ON projects.id = project_members.project_id
        WHERE project_members.user_id = ?
        ORDER BY projects.id DESC
    """, (session["user_id"],)).fetchall()

    stats = conn.execute("""
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN status = 'To Do' THEN 1 ELSE 0 END) AS todo,
            SUM(CASE WHEN status = 'In Progress' THEN 1 ELSE 0 END) AS in_progress,
            SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END) AS completed
        FROM tasks
        JOIN project_members ON tasks.project_id = project_members.project_id
        WHERE project_members.user_id = ?
    """, (session["user_id"],)).fetchone()
    conn.close()

    total = stats["total"] or 0
    todo = stats["todo"] or 0
    in_progress = stats["in_progress"] or 0
    completed = stats["completed"] or 0

    content = f"""
        <h2>Welcome, {escape(session['username'])}!</h2>
        <p>Manage your projects and team tasks.</p>
        <p><a href="/logout">Logout</a></p>

        <div class="stats">
            <div class="stat">Total Tasks<strong>{total}</strong></div>
            <div class="stat">To Do<strong>{todo}</strong></div>
            <div class="stat">In Progress<strong>{in_progress}</strong></div>
            <div class="stat">Completed<strong>{completed}</strong></div>
        </div>

        <div class="card">
            <h3>Create New Project</h3>
            <form method="POST" action="/create_project">
                <input name="name" placeholder="Project Name" required>
                <textarea name="description" placeholder="Project Description"></textarea>
                <button type="submit">Create Project</button>
            </form>
        </div>
        <h2>My Projects</h2>
    """

    if not projects:
        content += '<div class="card">No projects yet. Create your first project!</div>'

    for project in projects:
        conn = get_db()
        project_stats = conn.execute("""
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END) AS completed
            FROM tasks WHERE project_id = ?
        """, (project["id"],)).fetchone()
        conn.close()

        project_total = project_stats["total"] or 0
        project_completed = project_stats["completed"] or 0
        progress = round((project_completed / project_total) * 100) if project_total else 0
        content += f"""
            <div class="card">
                <h3>{escape(project['name'])}</h3>
                <p>{escape(project['description'] or '')}</p>
                <p class="muted">Progress: {progress}% ({project_completed}/{project_total} tasks completed)</p>
                <div class="progress-track"><div class="progress-fill" style="width:{progress}%"></div></div>
                <a class="btn" href="/project/{project['id']}">Open Project Board</a>
        """
        if is_project_owner(project["id"]):
            content += f"""
                <form class="inline-form" method="POST" action="/delete_project/{project['id']}"
                      onsubmit="return confirm('Delete this project and all its tasks?');">
                    <button class="danger" type="submit">Delete Project</button>
                </form>
            """
        content += "</div>"

    return page(content)


@app.route("/create_project", methods=["POST"])
def create_project():
    if not logged_in():
        return redirect("/login")
    name = request.form.get("name", "").strip()
    description = request.form.get("description", "").strip()
    if name:
        conn = get_db()
        insert_sql = """
            INSERT INTO projects (name, description, owner_id, owner)
            VALUES (?, ?, ?, ?)
        """
        if os.environ.get("DATABASE_URL"):
            insert_sql += " RETURNING id"
        cursor = conn.execute(
            insert_sql,
            (name, description, session["user_id"], session["username"])
        )
        project_id = cursor.fetchone()["id"] if os.environ.get("DATABASE_URL") else cursor.lastrowid
        conn.execute("""
            INSERT OR IGNORE INTO project_members (project_id, user_id, role)
            VALUES (?, ?, 'Owner')
        """, (project_id, session["user_id"]))
        conn.commit()
        conn.close()
    return redirect("/dashboard")


@app.route("/project/<int:project_id>")
def project_board(project_id):
    if not logged_in():
        return redirect("/login")
    project = get_project(project_id)
    if not project:
        return "Project not found or access denied.", 404

    search_text = request.args.get("q", "").strip()
    filter_priority = request.args.get("priority", "")
    filter_assignee = request.args.get("assignee", "").strip()

    conn = get_db()
    query = "SELECT * FROM tasks WHERE project_id = ?"
    params = [project_id]

    if search_text:
        query += " AND (title LIKE ? OR description LIKE ?)"
        params.extend([f"%{search_text}%", f"%{search_text}%"])
    if filter_priority in PRIORITIES:
        query += " AND priority = ?"
        params.append(filter_priority)
    if filter_assignee:
        query += " AND assigned_to LIKE ?"
        params.append(f"%{filter_assignee}%")

    query += " ORDER BY id DESC"
    tasks = conn.execute(query, params).fetchall()

    all_comments = conn.execute("""
        SELECT comments.*
        FROM comments JOIN tasks ON comments.task_id = tasks.id
        WHERE tasks.project_id = ?
        ORDER BY comments.id DESC
    """, (project_id,)).fetchall()

    members = conn.execute("""
        SELECT users.username, project_members.role
        FROM project_members
        JOIN users ON project_members.user_id = users.id
        WHERE project_members.project_id = ?
        ORDER BY project_members.id
    """, (project_id,)).fetchall()
    conn.close()

    is_owner = is_project_owner(project_id)
    total_tasks = len(tasks)
    completed_tasks = sum(1 for task in tasks if task["status"] == "Completed")
    progress = round((completed_tasks / total_tasks) * 100) if total_tasks else 0

    content = f"""
        <p><a href="/dashboard">← Dashboard</a></p>
        <h2>{escape(project['name'])}</h2>
        <p>{escape(project['description'] or '')}</p>

        <div class="card">
            <h3>Project Progress: {progress}%</h3>
            <div class="progress-track"><div class="progress-fill" style="width:{progress}%"></div></div>
            <p class="muted">{completed_tasks} of {total_tasks} filtered tasks completed</p>
        </div>

        <div class="card">
            <h3>Team Members</h3>
            {''.join(f"<p>{escape(member['username'])} - {escape(member['role'])}</p>" for member in members)}
        </div>
    """

    if is_owner:
        content += f"""
            <div class="card">
                <h3>Add Team Member</h3>
                <form method="POST" action="/add_member/{project_id}">
                    <input name="username" placeholder="Enter registered username" required>
                    <button type="submit">Add Member</button>
                </form>
            </div>
        """

    content += f"""
        <div class="card">
            <h3>Create New Task</h3>
            <form method="POST" action="/create_task/{project_id}">
                <input name="title" placeholder="Task Title" required>
                <textarea name="description" placeholder="Task Description"></textarea>
                <input name="assigned_to" placeholder="Assigned To (username)">
                <label>Priority</label>
                <select name="priority">
                    <option>Low</option>
                    <option selected>Medium</option>
                    <option>High</option>
                </select>
                <label>Due Date</label>
                <input type="date" name="due_date" min="{date.today().isoformat()}">
                <label>Status</label>
                <select name="status">
                    <option>To Do</option>
                    <option>In Progress</option>
                    <option>Completed</option>
                </select>
                <button type="submit">Create Task</button>
            </form>
        </div>

        <div class="card">
            <h3>Search & Filter Tasks</h3>
            <form method="GET" class="filters">
                <div>
                    <label>Search</label>
                    <input name="q" value="{escape(search_text)}" placeholder="Search title or description">
                </div>
                <div>
                    <label>Priority</label>
                    <select name="priority">
                        <option value="">All priorities</option>
                        <option value="Low" {"selected" if filter_priority == "Low" else ""}>Low</option>
                        <option value="Medium" {"selected" if filter_priority == "Medium" else ""}>Medium</option>
                        <option value="High" {"selected" if filter_priority == "High" else ""}>High</option>
                    </select>
                </div>
                <div>
                    <label>Assigned To</label>
                    <input name="assignee" value="{escape(filter_assignee)}" placeholder="Username">
                </div>
                <button type="submit">Apply</button>
            </form>
            <p><a href="/project/{project_id}">Clear filters</a></p>
        </div>

        <h2>Project Board</h2>
        <div class="columns">
    """

    for status in STATUSES:
        content += f"<div class='column'><h3>{status}</h3>"
        status_tasks = [task for task in tasks if task["status"] == status]

        if not status_tasks:
            content += "<p class='muted'>No tasks here.</p>"

        for task in status_tasks:
            task_comments = [
                comment for comment in all_comments
                if comment["task_id"] == task["id"]
            ]
            content += f"""
                <div class="task">
                    <h4>{escape(task['title'])}</h4>
                    <p>{escape(task['description'] or '')}</p>
                    <p class="muted">Assigned to: {escape(task['assigned_to'] or 'Nobody')}</p>
                    <p class="muted">Priority: {escape(task['priority'] or 'Medium')}</p>
                    {task_due_label(task['due_date'] if 'due_date' in task.keys() else None)}
                    <h4>Comments</h4>
                    {''.join(f"<p><b>{escape(comment['username'])}:</b> {escape(comment['comment'])}</p>" for comment in task_comments)}
                    <form method="POST" action="/add_comment/{task['id']}">
                        <input name="comment" placeholder="Write a comment..." required>
                        <button type="submit">Add Comment</button>
                    </form>
                    <form method="POST" action="/update_task/{task['id']}">
                        <select name="status">
                            {''.join(f"<option {'selected' if status == option else ''}>{option}</option>" for option in STATUSES)}
                        </select>
                        <button type="submit">Update Status</button>
                    </form>
            """
            if is_owner:
                content += f"""
                    <form method="POST" action="/delete_task/{task['id']}"
                          onsubmit="return confirm('Delete this task?');">
                        <button class="danger" type="submit">Delete Task</button>
                    </form>
                """
            content += "</div>"
        content += "</div>"

    content += "</div>"
    return page(content)


@app.route("/create_task/<int:project_id>", methods=["POST"])
def create_task(project_id):
    if not logged_in():
        return redirect("/login")
    if not get_project(project_id):
        return "Project not found or access denied.", 404

    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    assigned_to = request.form.get("assigned_to", "").strip()
    priority = request.form.get("priority", "Medium")
    status = request.form.get("status", "To Do")
    due_date = request.form.get("due_date", "").strip() or None

    if priority not in PRIORITIES:
        priority = "Medium"
    if status not in STATUSES:
        status = "To Do"
    if due_date:
        try:
            date.fromisoformat(due_date)
        except ValueError:
            return "Please enter a valid due date.", 400

    if title:
        conn = get_db()
        conn.execute("""
            INSERT INTO tasks
            (project_id, title, description, assigned_to, priority, status, due_date)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (project_id, title, description, assigned_to, priority, status, due_date))
        conn.commit()
        conn.close()
    return redirect(f"/project/{project_id}")


@app.route("/add_comment/<int:task_id>", methods=["POST"])
def add_comment(task_id):
    if not logged_in():
        return redirect("/login")
    comment_text = request.form.get("comment", "").strip()

    conn = get_db()
    task = conn.execute("""
        SELECT tasks.id, tasks.project_id
        FROM tasks
        JOIN project_members ON tasks.project_id = project_members.project_id
        WHERE tasks.id = ? AND project_members.user_id = ?
    """, (task_id, session["user_id"])).fetchone()

    if not task:
        conn.close()
        return "Task not found or access denied.", 404
    if comment_text:
        conn.execute("""
            INSERT INTO comments (task_id, username, comment)
            VALUES (?, ?, ?)
        """, (task_id, session["username"], comment_text))
        conn.commit()

    project_id = task["project_id"]
    conn.close()
    return redirect(f"/project/{project_id}")


@app.route("/delete_task/<int:task_id>", methods=["POST"])
def delete_task(task_id):
    if not logged_in():
        return redirect("/login")
    conn = get_db()
    task = conn.execute("""
        SELECT tasks.id, tasks.project_id, projects.owner_id
        FROM tasks
        JOIN projects ON tasks.project_id = projects.id
        WHERE tasks.id = ?
    """, (task_id,)).fetchone()

    if not task or task["owner_id"] is None or int(task["owner_id"]) != int(session["user_id"]):
        conn.close()
        return "Task not found or access denied.", 404

    project_id = task["project_id"]
    conn.execute("DELETE FROM comments WHERE task_id = ?", (task_id,))
    conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    conn.commit()
    conn.close()
    return redirect(f"/project/{project_id}")


@app.route("/update_task/<int:task_id>", methods=["POST"])
def update_task(task_id):
    if not logged_in():
        return redirect("/login")
    conn = get_db()
    task = conn.execute("""
        SELECT tasks.id, tasks.project_id
        FROM tasks
        JOIN project_members ON tasks.project_id = project_members.project_id
        WHERE tasks.id = ? AND project_members.user_id = ?
    """, (task_id, session["user_id"])).fetchone()

    if not task:
        conn.close()
        return "Task not found or access denied.", 404

    status = request.form.get("status", "To Do")
    if status not in STATUSES:
        status = "To Do"
    conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, task_id))
    conn.commit()
    project_id = task["project_id"]
    conn.close()
    return redirect(f"/project/{project_id}")


@app.route("/delete_project/<int:project_id>", methods=["POST"])
def delete_project(project_id):
    if not logged_in():
        return redirect("/login")
    conn = get_db()
    project = conn.execute("""
        SELECT id FROM projects WHERE id = ? AND owner_id = ?
    """, (project_id, session["user_id"])).fetchone()

    if not project:
        conn.close()
        return "Project not found or access denied.", 404

    task_ids = conn.execute(
        "SELECT id FROM tasks WHERE project_id = ?", (project_id,)
    ).fetchall()
    for task in task_ids:
        conn.execute("DELETE FROM comments WHERE task_id = ?", (task["id"],))

    conn.execute("DELETE FROM tasks WHERE project_id = ?", (project_id,))
    conn.execute("DELETE FROM project_members WHERE project_id = ?", (project_id,))
    conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    conn.commit()
    conn.close()
    return redirect("/dashboard")


@app.route("/add_member/<int:project_id>", methods=["POST"])
def add_member(project_id):
    if not logged_in():
        return redirect("/login")
    if not is_project_owner(project_id):
        return "Only the project owner can add team members.", 403

    username = request.form.get("username", "").strip()
    conn = get_db()
    user = conn.execute(
        "SELECT id FROM users WHERE username = ?", (username,)
    ).fetchone()
    if not user:
        conn.close()
        return "User not found. Please enter a registered username.", 404

    conn.execute("""
        INSERT OR IGNORE INTO project_members (project_id, user_id, role)
        VALUES (?, ?, 'Member')
    """, (project_id, user["id"]))
    conn.commit()
    conn.close()
    return redirect(f"/project/{project_id}")


if __name__ == "__main__":
    init_db()
    app.run(
    host="0.0.0.0",
    port=int(os.environ.get("PORT", 5000)),
    debug=False
)
