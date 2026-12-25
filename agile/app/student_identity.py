"""Student identifiers used by group booking invitations."""


def init_student_identities(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS student_identities (
            username TEXT PRIMARY KEY
                REFERENCES users(username),
            student_id TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL
        )
    """)

    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS
            student_identity_email_lower
        ON student_identities (LOWER(email))
    """)


def set_student_identity(db, username, student_id, email):
    student_id = student_id.strip()
    email = email.strip().lower()

    if not student_id or "@" in student_id:
        return "請輸入有效學號。"

    if "@" not in email:
        return "請輸入有效 Email。"

    student = db.execute("""
        SELECT username FROM users
        WHERE username = ? AND role = 'student'
    """, (username,)).fetchone()

    if not student:
        return "找不到學生帳號。"

    duplicate = db.execute("""
        SELECT username FROM student_identities
        WHERE username <> ?
          AND (student_id = ? OR LOWER(email) = ?)
    """, (
        username, student_id, email
    )).fetchone()

    if duplicate:
        return "學號或 Email 已被使用。"

    db.execute("""
        INSERT INTO student_identities (
            username, student_id, email
        )
        VALUES (?, ?, ?)
        ON CONFLICT(username) DO UPDATE SET
            student_id = excluded.student_id,
            email = excluded.email
    """, (
        username, student_id, email
    ))

    return None


def resolve_student(db, identifier):
    identifier = identifier.strip()

    row = db.execute("""
        SELECT u.username
        FROM student_identities AS s
        JOIN users AS u ON u.username = s.username
        WHERE u.role = 'student'
          AND (
              s.student_id = ?
              OR LOWER(s.email) = ?
          )
    """, (
        identifier, identifier.lower()
    )).fetchone()

    return row[0] if row else None