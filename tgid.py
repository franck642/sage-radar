import os, requests
from dotenv import load_dotenv
load_dotenv()
tok = os.environ.get("TELEGRAM_BOT_TOKEN")
if not tok:
    raise SystemExit("TELEGRAM_BOT_TOKEN absent de .env")
data = requests.get(f"https://api.telegram.org/bot{tok}/getUpdates", timeout=20).json()
if not data.get("ok"):
    raise SystemExit(f"Erreur Telegram : {data.get('description')}")
seen = {}
for u in data["result"]:
    chat = (u.get("message") or {}).get("chat")
    if chat:
        seen[chat["id"]] = chat.get("first_name") or chat.get("title")
if not seen:
    print("Aucun message trouvé : envoyez 'bonjour' à votre bot, puis relancez.")
for i, n in seen.items():
    print("chat_id =", i, "(", n, ")")
    