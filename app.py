
import os
import re
import io
import logging

import psycopg
from psycopg.rows import dict_row

from flask import (
    Flask, render_template, request, jsonify,
    session, send_file, url_for
)

from werkzeug.security import generate_password_hash, check_password_hash
from google import genai
from google.genai import types


# --------------------------------------------------
# UYGULAMA AYARLARI
# --------------------------------------------------

app = Flask(__name__)

logging.basicConfig(level=logging.INFO)

app.secret_key = os.environ.get("SESSION_SECRET")

if not app.secret_key:
    raise RuntimeError("SESSION_SECRET eksik.")

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_SAMESITE="Lax",
    MAX_CONTENT_LENGTH=6 * 1024 * 1024
)


# --------------------------------------------------
# VERİTABANI
# --------------------------------------------------

DATABASE_URL = os.environ.get("DATABASE_URL")

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL eksik.")

if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgres://", "postgresql://", 1
    )


def get_db():
    return psycopg.connect(
        DATABASE_URL,
        row_factory=dict_row
    )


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
                user_id BIGINT NOT NULL
                    REFERENCES users(id) ON DELETE CASCADE,
                role TEXT NOT NULL
                    CHECK (role IN ('user', 'bot')),
                content TEXT NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)

        conn.execute("""
            ALTER TABLE messages
            ADD COLUMN IF NOT EXISTS image_data BYTEA
        """)

        conn.execute("""
            ALTER TABLE messages
            ADD COLUMN IF NOT EXISTS image_mime_type TEXT
        """)

        # Kullanıcı ID sayacını mevcut kayıtlarla eşitle.
        # Mevcut kullanıcıları silmez veya değiştirmez.
        conn.execute("""
            SELECT setval(
                pg_get_serial_sequence('users', 'id'),
                GREATEST(
                    COALESCE((SELECT MAX(id) FROM users), 0),
                    (
                        SELECT last_value
                        FROM users_id_seq
                    )
                ),
                TRUE
            )
        """)

        logging.info("Veritabanı kontrol edildi.")


init_db()


# --------------------------------------------------
# GEMINI
# --------------------------------------------------

API_KEY = os.environ.get("GEMINI_API_KEY")

client = genai.Client(api_key=API_KEY) if API_KEY else None

MODEL_NAME = os.environ.get(
    "GEMINI_MODEL",
    "gemini-3.5-flash-lite"
)


# --------------------------------------------------
# YARDIMCI FONKSİYONLAR
# --------------------------------------------------

def current_user_id():
    return session.get("user_id")


def validate_image(image_bytes, mime_type):

    if not image_bytes:
        return False

    if len(image_bytes) > 5 * 1024 * 1024:
        return False

    signatures = {
        "image/jpeg": image_bytes.startswith(b"\xff\xd8\xff"),

        "image/png": image_bytes.startswith(
            b"\x89PNG\r\n\x1a\n"
        ),

        "image/webp": (
            len(image_bytes) >= 12
            and image_bytes[:4] == b"RIFF"
            and image_bytes[8:12] == b"WEBP"
        )
    }

    return signatures.get(mime_type, False)


# --------------------------------------------------
# ANA SAYFA
# --------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


# --------------------------------------------------
# HESAP OLUŞTURMA
# --------------------------------------------------

@app.route("/register", methods=["POST"])
def register():

    data = request.get_json(silent=True) or {}

    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))

    if not re.fullmatch(r"[A-Za-z0-9_]{3,24}", username):
        return jsonify({
            "error": "Kullanıcı adı 3-24 karakter olmalı."
        }), 400

    if len(password) < 8:
        return jsonify({
            "error": "Şifre en az 8 karakter olmalı."
        }), 400

    try:

        with get_db() as conn:

            user = conn.execute("""
                INSERT INTO users (
                    username,
                    password_hash
                )
                VALUES (%s, %s)

                ON CONFLICT (username) DO NOTHING

                RETURNING id, username
            """, (
                username,
                generate_password_hash(password)
            )).fetchone()

        if not user:
            return jsonify({
                "error": "Bu kullanıcı adı zaten kullanılıyor."
            }), 409

        session.clear()
        session["user_id"] = user["id"]

        return jsonify({
            "ok": True,
            "username": user["username"]
        }), 201

    except Exception:

        logging.exception("Kayıt hatası")

        return jsonify({
            "error": "Kayıt sırasında bir veritabanı hatası oluştu."
        }), 500


# --------------------------------------------------
# GİRİŞ YAPMA
# --------------------------------------------------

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

        if not user or not check_password_hash(
            user["password_hash"], password
        ):

            return jsonify({
                "error": "Kullanıcı adı veya şifre hatalı."
            }), 401

        session.clear()
        session["user_id"] = user["id"]

        return jsonify({
            "ok": True,
            "username": user["username"]
        })

    except Exception:

        logging.exception("Giriş hatası")

        return jsonify({
            "error": "Giriş sırasında hata oluştu."
        }), 500


# --------------------------------------------------
# KULLANICI BİLGİSİ
# --------------------------------------------------

@app.route("/me")
def me():

    user_id = current_user_id()

    if not user_id:
        return jsonify({
            "logged_in": False
        })

    try:

        with get_db() as conn:

            user = conn.execute("""
                SELECT username
                FROM users
                WHERE id = %s
            """, (user_id,)).fetchone()

        if not user:

            session.clear()

            return jsonify({
                "logged_in": False
            })

        return jsonify({
            "logged_in": True,
            "username": user["username"],
            "user": {
                "username": user["username"]
            },
            "is_admin": False
        })

    except Exception:

        logging.exception("Kullanıcı bilgisi hatası")

        return jsonify({
            "error": "Kullanıcı bilgisi alınamadı."
        }), 500


# --------------------------------------------------
# ÇIKIŞ
# --------------------------------------------------

@app.route("/logout", methods=["POST"])
def logout():

    session.clear()

    return jsonify({
        "ok": True
    })


# --------------------------------------------------
# SOHBET GEÇMİŞİ
# --------------------------------------------------

@app.route("/history")
def history():

    user_id = current_user_id()

    if not user_id:
        return jsonify({
            "error": "Önce giriş yapmalısın."
        }), 401

    try:

        with get_db() as conn:

            rows = conn.execute("""
                SELECT
                    id,
                    role,
                    content,
                    image_data IS NOT NULL AS has_image

                FROM messages

                WHERE user_id = %s

                ORDER BY id ASC
            """, (user_id,)).fetchall()

        messages = []

        for row in rows:

            item = {
                "id": row["id"],
                "role": row["role"],
                "content": row["content"]
            }

            if row["has_image"]:

                item["image_url"] = url_for(
                    "get_image",
                    message_id=row["id"]
                )

            messages.append(item)

        return jsonify({
            "messages": messages
        })

    except Exception:

        logging.exception("Geçmiş yükleme hatası")

        return jsonify({
            "error": "Sohbet geçmişi alınamadı."
        }), 500


# --------------------------------------------------
# RESİM GÖRÜNTÜLEME
# --------------------------------------------------

@app.route("/image/<int:message_id>")
def get_image(message_id):

    user_id = current_user_id()

    if not user_id:
        return jsonify({
            "error": "Giriş gerekli."
        }), 401

    try:

        with get_db() as conn:

            row = conn.execute("""
                SELECT
                    image_data,
                    image_mime_type

                FROM messages

                WHERE id = %s
                  AND user_id = %s
                  AND image_data IS NOT NULL
            """, (
                message_id,
                user_id
            )).fetchone()

        if not row:
            return jsonify({
                "error": "Resim bulunamadı."
            }), 404

        return send_file(
            io.BytesIO(bytes(row["image_data"])),
            mimetype=row["image_mime_type"],
            download_name="linuxbot-image",
            as_attachment=False,
            max_age=0
        )

    except Exception:

        logging.exception("Resim yükleme hatası")

        return jsonify({
            "error": "Resim açılamadı."
        }), 500


# --------------------------------------------------
# SOHBET GEÇMİŞİNİ TEMİZLE
# --------------------------------------------------

@app.route("/clear-history", methods=["POST"])
def clear_history():

    user_id = current_user_id()

    if not user_id:
        return jsonify({
            "error": "Önce giriş yapmalısın."
        }), 401

    try:

        with get_db() as conn:

            conn.execute("""
                DELETE FROM messages
                WHERE user_id = %s
            """, (user_id,))

        return jsonify({
            "ok": True
        })

    except Exception:

        logging.exception("Geçmiş silme hatası")

        return jsonify({
            "error": "Geçmiş silinemedi."
        }), 500


# --------------------------------------------------
# LINUXBOT SOHBET
# --------------------------------------------------

@app.route("/chat", methods=["POST"])
def chat():

    user_id = current_user_id()

    if not user_id:
        return jsonify({
            "error": "Önce giriş yapmalısın."
        }), 401

    if not client:
        return jsonify({
            "error": "Gemini API anahtarı ayarlanmamış."
        }), 503

    image_bytes = None
    image_mime_type = None

    if (
        request.content_type
        and request.content_type.startswith("multipart/form-data")
    ):

        user_message = request.form.get(
            "message", ""
        ).strip()

        uploaded_image = request.files.get("image")

        if uploaded_image and uploaded_image.filename:

            image_bytes = uploaded_image.read()
            image_mime_type = uploaded_image.mimetype

            if not validate_image(
                image_bytes,
                image_mime_type
            ):

                return jsonify({
                    "error": "Geçerli bir JPEG, PNG veya WEBP resmi seç."
                }), 400

    else:

        data = request.get_json(silent=True) or {}

        user_message = str(
            data.get("message", "")
        ).strip()

    if not user_message and not image_bytes:

        return jsonify({
            "error": "Mesaj veya resim göndermelisin."
        }), 400

    if len(user_message) > 10000:

        return jsonify({
            "error": "Mesaj çok uzun."
        }), 400

    if image_bytes:

        prompt = user_message or "Bu resmi incele ve açıkla."

        image_part = types.Part.from_bytes(
            data=image_bytes,
            mime_type=image_mime_type
        )

        contents = [
            image_part,
            prompt
        ]

        saved_text = user_message or "Resim gönderildi."

    else:

        contents = user_message
        saved_text = user_message

    try:

        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=contents
        )

        answer = (
            response.text
            or "Şu anda yanıt oluşturamadım."
        )

        with get_db() as conn:

            conn.execute("""
                INSERT INTO messages (
                    user_id,
                    role,
                    content,
                    image_data,
                    image_mime_type
                )

                VALUES (%s, 'user', %s, %s, %s)
            """, (
                user_id,
                saved_text,
                image_bytes,
                image_mime_type
            ))

            conn.execute("""
                INSERT INTO messages (
                    user_id,
                    role,
                    content
                )

                VALUES (%s, 'bot', %s)
            """, (
                user_id,
                answer
            ))

        return jsonify({
            "cevap": answer,
            "response": answer
        })

    except Exception:

        logging.exception("Gemini yanıt hatası")

        return jsonify({
            "error": "Yanıt oluşturulurken bir hata oluştu."
        }), 500


# --------------------------------------------------
# DOSYA BOYUTU HATASI
# --------------------------------------------------

@app.errorhandler(413)
def too_large(error):

    return jsonify({
        "error": "Yüklenen dosya çok büyük."
    }), 413


# --------------------------------------------------
# UYGULAMAYI BAŞLAT
# --------------------------------------------------

if __name__ == "__main__":

    port = int(
        os.environ.get("PORT", 5000)
    )

    app.run(
        host="0.0.0.0",
        port=port
    )
