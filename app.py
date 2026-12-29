
import os
import re
import psycopg

from functools import wraps
from flask import Flask, render_template, request, jsonify, session
from psycopg.rows import dict_row
from werkzeug.security import generate_password_hash, check_password_hash
from google import genai

app = Flask(__name__)

app.secret_key = os.environ["SESSION_SECRET"]
app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30
)

DATABASE_URL = os.environ["DATABASE_URL"]

API_KEY = os.environ.get("GEMINI_API_KEY")
client = genai.Client(api_key=API_KEY) if API_KEY else None


def get_db():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id SERIAL PRIMARY KEY,
                username VARCHAR(30) UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id SERIAL PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                role VARCHAR(20) NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)


def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return jsonify({"error": "Giriş yapmalısın."}), 401
        return func(*args, **kwargs)
    return wrapper


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))

    if not re.fullmatch(r"[a-zA-Z0-9_]{3,30}", username):
        return jsonify({
            "error": "Kullanıcı adı 3-30 karakter olmalı. Harf, rakam ve _ kullanabilirsin."
        }), 400

    if len(password) < 8:
        return jsonify({"error": "Şifre en az 8 karakter olmalı."}), 400

    password_hash = generate_password_hash(password)

    try:
        with get_db() as conn:
            user = conn.execute(
                """
                INSERT INTO users (username, password_hash)
                VALUES (%s, %s)
                RETURNING id, username
                """,
                (username, password_hash)
            ).fetchone()

        session.clear()
        session["user_id"] = user["id"]
        session["username"] = user["username"]
        session.permanent = True

        return jsonify({"success": True, "username": user["username"]})

    except psycopg.errors.UniqueViolation:
        return jsonify({"error": "Bu kullanıcı adı zaten alınmış."}), 409


@app.route("/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))

    with get_db() as conn:
        user = conn.execute(
            "SELECT id, username, password_hash FROM users WHERE username = %s",
            (username,)
        ).fetchone()

    if not user or not check_password_hash(user["password_hash"], password):
        return jsonify({"error": "Kullanıcı adı veya şifre hatalı."}), 401

    session.clear()
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session.permanent = True

    return jsonify({"success": True, "username": user["username"]})


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"success": True})


@app.route("/me")
def me():
    if not session.get("user_id"):
        return jsonify({"logged_in": False})

    return jsonify({
        "logged_in": True,
        "username": session.get("username")
    })


@app.route("/history")
@login_required
def history():
    with get_db() as conn:
        messages = conn.execute(
            """
            SELECT role, content
            FROM messages
            WHERE user_id = %s
            ORDER BY id ASC
            """,
            (session["user_id"],)
        ).fetchall()

    return jsonify({"messages": messages})


@app.route("/clear-history", methods=["POST"])
@login_required
def clear_history():
    with get_db() as conn:
        conn.execute(
            "DELETE FROM messages WHERE user_id = %s",
            (session["user_id"],)
        )

    return jsonify({"success": True})


@app.route("/chat", methods=["POST"])
@login_required
def chat():
    if not client:
        return jsonify({"error": "Yapay zekâ API anahtarı ayarlanmamış."}), 500

    data = request.get_json(silent=True) or {}
    user_message = str(data.get("message", "")).strip()

    if not user_message:
        return jsonify({"error": "Mesaj boş olamaz."}), 400

    try:
        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=user_message
        )

        answer = response.text or "Yanıt oluşturulamadı."

        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO messages (user_id, role, content)
                VALUES (%s, %s, %s), (%s, %s, %s)
                """,
                (
                    session["user_id"], "user", user_message,
                    session["user_id"], "assistant", answer
                )
            )

        return jsonify({"cevap": answer, "response": answer})

    except Exception:
        app.logger.exception("Chat işlemi başarısız oldu.")
        return jsonify({"error": "Yanıt oluşturulurken bir hata oluştu."}), 500


init_db()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
