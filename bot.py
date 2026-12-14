import json
import os
import re
import sqlite3
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


class Bot:
    def __init__(self, db, domain, group, managers, api):
        self.db, self.domain, self.group, self.managers, self.api = db, domain, group, managers, api
        db.executescript("""
            CREATE TABLE IF NOT EXISTS drafts (chat INTEGER PRIMARY KEY, data TEXT);
            CREATE TABLE IF NOT EXISTS hints (
                id INTEGER PRIMARY KEY, chat INTEGER, contact TEXT, message TEXT,
                status TEXT DEFAULT 'new', manager INTEGER, card INTEGER,
                notified INTEGER DEFAULT 0
            );
        """)

    def send(self, chat, message, buttons=()):
        data = dict(chat_id=chat, text=message, link_preview_options={"is_disabled": True})
        if buttons:
            data["reply_markup"] = {"inline_keyboard": [[button] for button in buttons]}
        return self.api("sendMessage", **data)

    def save(self, chat, **data):
        with self.db:
            self.db.execute("REPLACE INTO drafts VALUES (?, ?)", (chat, json.dumps(data)))

    def handle(self, update):
        if "callback_query" in update:
            self.callback(update["callback_query"])
            return
        msg = update.get("message", {})
        if msg.get("chat", {}).get("type") != "private":
            return
        chat = msg["chat"]["id"]
        value = msg.get("text", "").strip()
        if re.fullmatch(r"/start(?:@TurboticaBot)?(?: +[A-Za-z0-9_-]{1,64})?", value, re.IGNORECASE):
            self.send(chat, "Пссс… маєш щось на оці в Турботіці? Ми делікатно натякнемо потрібній людині 🤫",
                      [{"text": "Натякнути 🎁", "callback_data": "begin"}])
            return
        row = self.db.execute("SELECT data FROM drafts WHERE chat=?", (chat,)).fetchone()
        draft = json.loads(row[0]) if row else {}
        if draft.get("step") == "links":
            links = list(dict.fromkeys(value.split()))
            try:
                valid = 1 <= len(links) <= 3 and len(value) <= 1800 and all(
                    (url := urlsplit(link)).scheme == "https" and
                    url.hostname in {self.domain, "www." + self.domain} and
                    url.netloc.lower() == url.hostname and url.path.strip("/")
                    for link in links)
            except ValueError:
                valid = False
            if not valid:
                self.send(chat, "Надішли 1–3 прямі HTTPS-посилання на товари Турботіки, кожне з нового рядка.")
                return
            self.save(chat, step="name", links=links)
            self.send(chat, "Як тебе назвати в натяку? Наприклад, Марінка.")
        elif draft.get("step") == "name":
            if not value or len(value) > 60 or "\n" in value:
                self.send(chat, "Введи ім’я одним рядком, до 60 символів.")
                return
            self.save(chat, step="contact", links=draft["links"], name=value)
            self.send(chat, "Кому натякнути? Надішли @username, https://t.me/username або номер у форматі +380…")
        elif draft.get("step") == "contact":
            username = re.fullmatch(r"(?:@|(?:https://)?t\.me/)([A-Za-z0-9_]{4,32})", value)
            phone = re.sub(r"[ ()-]", "", value)
            if not username and not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone):
                self.send(chat, "Перевір контакт. Підійде @username, t.me/username або телефон із кодом країни.")
                return
            contact = "@" + username[1] if username else phone
            message = (f"Пссс… {draft['name']} попросила нас дещо тобі підказати 👀\n"
                       "Ми ні на що не натякаємо. Просто раптом ти шукаєш, що покласти їй під ялинку 🎁\n"
                       "Ось що вона обрала в Турботіці:\n" + "\n".join(draft["links"]))
            nonce = os.urandom(8).hex()
            self.save(chat, step="preview", contact=contact, message=message, nonce=nonce)
            self.send(chat, f"Кому — {contact}\n\n{message}\n\n"
                      "Підтверджую, що прошу Турботіку надіслати один натяк за цим контактом.",
                      [{"text": "Підтвердити натяк", "callback_data": "confirm:" + nonce},
                       {"text": "Заповнити заново", "callback_data": "begin"}])

    def callback(self, query):
        chat = query.get("message", {}).get("chat", {}).get("id")
        actor = query["from"]["id"]
        action, _, key = query.get("data", "").partition(":")
        self.api("answerCallbackQuery", callback_query_id=query["id"])
        if chat == actor and action == "begin":
            self.save(chat, step="links")
            self.send(chat, "Кинь 1–3 посилання на товари з сайту Турботіки. Кожне з нового рядка 🎁")
        elif chat == actor and action == "confirm":
            with self.db:
                row = self.db.execute("SELECT data FROM drafts WHERE chat=?", (chat,)).fetchone()
                draft = json.loads(row[0]) if row else {}
                if draft.get("nonce") != key or draft.get("step") != "preview":
                    return
                self.db.execute("INSERT INTO hints (chat,contact,message) VALUES (?,?,?)",
                                (chat, draft["contact"], draft["message"]))
                self.db.execute("DELETE FROM drafts WHERE chat=?", (chat,))
            self.send(chat, "Заявку прийнято 🤫")
        elif chat == self.group and actor in self.managers and key.isdecimal():
            with self.db:
                if action == "take":
                    self.db.execute("UPDATE hints SET status='working', manager=? WHERE id=? AND status='new'",
                                    (actor, key))
                elif action in {"sent", "unavailable"}:
                    self.db.execute("UPDATE hints SET status=? WHERE id=? AND status='working' AND manager=?",
                                    (action, key, actor))
                else:
                    return
            row = self.db.execute("SELECT * FROM hints WHERE id=?", (key,)).fetchone()
            if row:
                self.card(row)

    def card(self, row):
        number, contact, status = row["id"], row["contact"], row["status"]
        label = {"new": "Нова заявка", "working": "В роботі", "sent": "Надіслано",
                 "unavailable": "Контакт недоступний"}[status]
        message = f"🎁 Натяк №{number} · {label}\nКому — {contact}\n\n{row['message']}"
        buttons = []
        if status == "new":
            buttons.append({"text": "Взяти в роботу", "callback_data": f"take:{number}"})
        elif status == "working":
            message += f"\n\nМенеджер: {row['manager']}"
            buttons = [
                {"text": label, "callback_data": f"{action}:{number}"}
                for action, label in [("sent", "Надіслано"), ("unavailable", "Контакт недоступний")]
            ]
        if status in {"new", "working"}:
            target = contact.removeprefix("@")
            buttons.insert(0, {"text": "Відкрити чат", "url": f"https://t.me/{target}"})
        if row["card"]:
            self.api("editMessageText", chat_id=self.group, message_id=row["card"], text=message,
                     reply_markup={"inline_keyboard": [[button] for button in buttons]},
                     link_preview_options={"is_disabled": True})
        else:
            card = self.send(self.group, message, buttons)
            with self.db:
                self.db.execute("UPDATE hints SET card=? WHERE id=?", (card["message_id"], number))

    def flush(self):
        for row in self.db.execute("SELECT * FROM hints WHERE card IS NULL").fetchall():
            self.card(row)
        for row in self.db.execute(
            "SELECT * FROM hints WHERE notified=0 AND status IN ('sent','unavailable')"
        ).fetchall():
            message = ("Твій натяк надіслано 🤫" if row["status"] == "sent" else
                       "Не вдалося зв’язатися. Можеш переслати цей натяк самостійно 👇\n\n" + row["message"])
            try:
                self.send(row["chat"], message)
            except TelegramError as error:
                if error.code != 403:
                    raise
            with self.db:
                self.db.execute("UPDATE hints SET notified=1 WHERE id=?", (row["id"],))


class TelegramError(Exception):
    def __init__(self, code):
        self.code = code


def main():
    from urllib.error import HTTPError, URLError

    token = os.environ["BOT_TOKEN"]

    def api(method, **data):
        request = Request(f"https://api.telegram.org/bot{token}/{method}",
                          json.dumps(data).encode(), {"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=40) as response:
                result = json.load(response)
        except HTTPError as error:
            result = json.load(error)
        if result["ok"]:
            return result["result"]
        if method == "editMessageText" and "message is not modified" in result.get("description", ""):
            return None
        raise TelegramError(result.get("error_code"))

    db = sqlite3.connect(os.environ.get("BOT_DB", "hints.sqlite3"))
    db.row_factory = sqlite3.Row
    bot = Bot(db, os.environ["SHOP_DOMAIN"].lower().removeprefix("www."),
              int(os.environ["ADMIN_CHAT_ID"]),
              {int(value) for value in os.environ["MANAGER_IDS"].split(",")}, api)
    offset = 0
    while True:
        try:
            bot.flush()
        except (TelegramError, URLError, TimeoutError):
            print("Черга Telegram тимчасово недоступна.", flush=True)
        try:
            for update in api("getUpdates", offset=offset, timeout=20,
                              allowed_updates=["message", "callback_query"]):
                try:
                    bot.handle(update)
                except (TelegramError, URLError, TimeoutError):
                    print("Помилка доставки відповіді Telegram.", flush=True)
                offset = update["update_id"] + 1
        except (TelegramError, URLError, TimeoutError):
            time.sleep(3)


if __name__ == "__main__":
    main()
