
import os
import re
import logging

import psycopg
from psycopg.rows import dict_row

from flask import Flask, render_template, request, jsonify, session
from werkzeug.security import generate_password_hash, check_password_hash
from google import genai

app = Flask(__name__)

# Güvenli oturum ayarı
app.secret_key = os.environ.get("SESSION_SECRET")
if not app.secret_key:
    raise RuntimeError("SESSION_SECRET ortam değişkeni eksik.")

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_SAMESITE="Lax"
)

# Veritabanı bağlantısı
DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL ortam değişkeni eksik.")

if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

# Gemini
API_KEY = os.environ.get("GEMINI_API_KEY")
client = genai.Client(api_key=API_KEY) if API_KEY else None


def get_db():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id BIGSERIAL PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                role TEXT NOT NULL CHECK (role IN ('user', 'bot')),
                content TEXT NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)


# Veritabanı tablolarını hazırla
init_db()


def login_required():
    return session.get("user_id")


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}

    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))

    if not re.fullmatch(r"[A-Za-z0-9_]{3,24}", username):
        return jsonify({
            "error": "Kullanıcı adı 3-24 karakter olmalı; harf, rakam ve _ kullanılabilir."
        }), 400

    if len(password) < 8:
        return jsonify({
            "error": "Şifre en az 8 karakter olmalı."
        }), 400

    password_hash = generate_password_hash(password)

    try:
        with get_db() as conn:
            user = conn.execute("""
                INSERT INTO users (username, password_hash)
                VALUES (%s, %s)
                RETURNING id, username
            """, (username, password_hash)).fetchone()

        session.clear()
        session["user_id"] = user["id"]

        return jsonify({
            "ok": True,
            "username": user["username"]
        })

    except psycopg.errors.UniqueViolation:
        return jsonify({"error": "Bu kullanıcı adı zaten kullanılıyor."}), 409

    except Exception:
        logging.exception("Kayıt işlemi başarısız.")
        return jsonify({"error": "Kayıt sırasında bir hata oluştu."}), 500


@app.route("/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}

    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))

    try:
        with get_db() as conn:
            user = conn.execute("""
                SELECT id, username, password_hash
                FROM users
                WHERE username = %s
            """, (username,)).fetchone()

        if not user or not check_password_hash(user["password_hash"], password):
            return jsonify({"error": "Kullanıcı adı veya şifre hatalı."}), 401

        session.clear()
        session["user_id"] = user["id"]

        return jsonify({
            "ok": True,
            "username": user["username"]
        })

    except Exception:
        logging.exception("Giriş işlemi başarısız.")
        return jsonify({"error": "Giriş sırasında bir hata oluştu."}), 500


@app.route("/me", methods=["GET"])
def me():
    user_id = login_required()

    if not user_id:
        return jsonify({"logged_in": False})

    try:
        with get_db() as conn:
            user = conn.execute("""
                SELECT username
                FROM users
                WHERE id = %s
            """, (user_id,)).fetchone()

        if not user:
            session.clear()
            return jsonify({"logged_in": False})

        return jsonify({
            "logged_in": True,
            "username": user["username"],
            "is_admin": False
        })

    except Exception:
        logging.exception("Kullanıcı bilgisi alınamadı.")
        return jsonify({"error": "Kullanıcı bilgisi alınamadı."}), 500


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/history", methods=["GET"])
def history():
    user_id = login_required()

    if not user_id:
        return jsonify({"error": "Önce giriş yapmalısın."}), 401

    try:
        with get_db() as conn:
            messages = conn.execute("""
                SELECT role, content
                FROM messages
                WHERE user_id = %s
                ORDER BY id ASC
            """, (user_id,)).fetchall()

        return jsonify({"messages": messages})

    except Exception:
        logging.exception("Sohbet geçmişi alınamadı.")
        return jsonify({"error": "Sohbet geçmişi alınamadı."}), 500


@app.route("/clear-history", methods=["POST"])
def clear_history():
    user_id = login_required()

    if not user_id:
        return jsonify({"error": "Önce giriş yapmalısın."}), 401

    try:
        with get_db() as conn:
            conn.execute("""
                DELETE FROM messages
                WHERE user_id = %s
            """, (user_id,))

        return jsonify({"ok": True})

    except Exception:
        logging.exception("Sohbet geçmişi silinemedi.")
        return jsonify({"error": "Sohbet geçmişi silinemedi."}), 500


@app.route("/chat", methods=["POST"])
def chat():
    user_id = login_required()

    if not user_id:
        return jsonify({"error": "Önce giriş yapmalısın."}), 401

    if not client:
        return jsonify({"error": "Gemini API anahtarı sunucuda ayarlanmamış."}), 503

    data = request.get_json(silent=True) or {}
    user_message = str(data.get("message", "")).strip()

    if not user_message:
        return jsonify({"error": "Mesaj boş olamaz."}), 400

    if len(user_message) > 10000:
        return jsonify({"error": "Mesaj çok uzun."}), 400

    try:
        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=user_message
        )

        answer = response.text or "Şu anda yanıt oluşturamadım."

        # Mesajları yalnızca giriş yapan kullanıcının hesabına kaydet
        with get_db() as conn:
            conn.execute("""
                INSERT INTO messages (user_id, role, content)
                VALUES (%s, 'user', %s), (%s, 'bot', %s)
            """, (user_id, user_message, user_id, answer))

        return jsonify({
            "cevap": answer,
            "response": answer
        })

    except Exception:
        logging.exception("Yapay zekâ yanıtı oluşturulamadı.")
        return jsonify({
            "error": "Yanıt oluşturulurken bir hata oluştu. Lütfen tekrar dene."
        }), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
