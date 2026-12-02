import os
from flask import Flask, render_template, request, jsonify
from google import genai

app = Flask(__name__)

# Render Environment kısmından GEMINI_API_KEY değişkenini alır
API_KEY = os.environ.get("GEMINI_API_KEY")

# Gemini API istemcisini başlatır
client = genai.Client(api_key=API_KEY)

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/chat", methods=["POST"])
def chat():
    try:
        # JSON, Form veya gelen tüm verileri güvenle yakala
        data = request.get_json(force=True, silent=True) or request.form or {}
        
        # HTML'den gelebilecek tüm alternatif anahtar isimlerini kontrol et
        user_message = data.get("message") or data.get("mesaj") or data.get("prompt") or data.get("text") or ""

        # Eğer veri string değilse güvenli formata çevir
        if isinstance(user_message, dict):
            user_message = str(user_message)

        if not str(user_message).strip():
            return jsonify({"error": "Mesaj boş olamaz."}), 400

        # Gemini model çağrısı (Hata mesajının önerdiği güncel model adı kullanıldı)
        response = client.models.generate_content(
            model='gemini-3.5-flash-lite',
            contents=str(user_message),
        )

        return jsonify({"cevap": response.text, "response": response.text})

    except Exception as e:
        return jsonify({"error": str(e)}), 500

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
```[cite: 3]
