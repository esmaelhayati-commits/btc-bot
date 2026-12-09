import os
import requests

token = os.environ["BOT_TOKEN"].strip()
chat_id = os.environ["CHAT_ID"].strip()

me = requests.get("https://telegram.org" + token + "/getMe").json()
print("BOT USERNAME:", me)

res = requests.post(
    "https://telegram.org" + token + "/sendMessage",
    json={"chat_id": chat_id, "text": "✅ تست مستقیم آربیتراژ رسید!"}
).json()
print("TELEGRAM RESPONSE:", res)
