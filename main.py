import os
import re
import json
import asyncio
import urllib.parse
import sqlite3
import httpx
import requests
from ai_assistant import answer_buyer_chat, build_followup_summary, parse_erp_message
from datetime import datetime, timezone, timedelta
from fastapi import FastAPI, Request, Query, UploadFile, File, Form
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, FileResponse

app = FastAPI(title="AVISHA WhatsApp Bot & CRM")

# Environment Variables
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
PHONE_NUMBER_ID = os.getenv("PHONE_NUMBER_ID", "")
VERIFY_TOKEN = os.getenv("VERIFY_TOKEN", "avisha_verify_2026")
GOOGLE_SHEET_WEBHOOK_URL = os.getenv("GOOGLE_SHEET_WEBHOOK_URL", "")
BROCHURE_PDF_URL = os.getenv(
    "BROCHURE_PDF_URL",
    "https://raw.githubusercontent.com/salesavishabywer1-ship-it/avisha-whatsapp-bot/main/Avisha_Brochure.pdf",
)
SITE_MAPS_URL = os.getenv(
    "SITE_MAPS_URL",
    "https://maps.google.com/?q=Avisha+Bhoir+Colony+Chinchwad+Pune",
)
CRM_PASSWORD = os.getenv("CRM_PASSWORD", "avisha7121")
ADMIN_ALERT_PHONE = os.getenv("ADMIN_ALERT_PHONE", "")
DAILY_REPORT_PHONES = os.getenv("DAILY_REPORT_PHONES", "")
DAILY_BACKUP_FOLDER = os.getenv("DAILY_BACKUP_FOLDER", "Avisha Daily Backups")
ERP_SHEET_WEBHOOK_URL = os.getenv("ERP_SHEET_WEBHOOK_URL", "")
ERP_ADMIN_PHONES = os.getenv("ERP_ADMIN_PHONES", "918975462525,919130109252")
ERP_COMMANDS = ("IN ", "OUT ", "PAY ", "EXP ", "SALE ", "DEMAND ", "CONT ", "CORN ", "PAID ", "PAYMENT ", "CONTRACT ")
ERP_AI_HINTS = ("8MM", "12MM", "16MM", "18MM", "CEMENT", "STEEL", "REBAR", "MARKETING", "META ADS", "RERA", "SANCTION")
SUMMARY_TO_NUMBERS = os.getenv("SUMMARY_TO_NUMBERS", "")


def parse_erp_command_fallback(text: str) -> dict | None:
    raw = (text or "").strip()
    if not raw:
        return None
    low = raw.lower()
    tokens = raw.split()
    head = tokens[0].upper()

    if head in ("CORN", "CONTRACT", "CONTRACTOR"):
        head = "CONT"
    elif head in ("PAID", "PAYMENT"):
        head = "PAY"
    elif head in ("EXPENSE", "EXPS"):
        head = "EXP"

    if head not in ("IN", "OUT", "PAY", "CONT", "EXP"):
        return None

    mode = (
        "Cash" if "cash" in low
        else "NEFT" if "neft" in low
        else "RTGS" if "rtgs" in low
        else "UPI"
    )
    gst_type = "GST" if re.search(r"\bgst\b", low) and "non-gst" not in low and "without gst" not in low else "Non-GST"
    gst_pct = 18 if gst_type == "GST" else 0
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", raw)]

    if head == "PAY":
        amount = nums[0] if nums else 0
        party = tokens[1] if len(tokens) > 1 and not tokens[1].replace(".", "").isdigit() else "Vendor"
        return {
            "type": "PAY",
            "supplier_or_party": party.title(),
            "amount": amount,
            "mode": mode,
            "gst_type": gst_type,
            "gst_pct": gst_pct,
            "description": raw,
        }

    if head == "CONT":
        amount = nums[0] if nums else 0
        party = tokens[1] if len(tokens) > 1 and not tokens[1].replace(".", "").isdigit() else "Contractor"
        is_final = bool(re.search(r"\b(final|complete|completed|full|settle|settled|done|closed)\b", low))
        return {
            "type": "CONT",
            "supplier_or_party": party.title(),
            "work_area": "Site",
            "entry_type": "Final Payment" if is_final else "Advance",
            "amount": amount,
            "mode": mode,
            "gst_type": gst_type,
            "gst_pct": gst_pct,
            "description": raw,
        }

    if head == "OUT":
        qty = nums[0] if nums else 0
        material = tokens[1] if len(tokens) > 1 and not tokens[1].replace(".", "").isdigit() else "Material"
        work_area = " ".join(tokens[3:]) if len(tokens) > 3 else "Site"
        return {
            "type": "OUT",
            "material": material.title(),
            "qty": qty,
            "work_area": work_area,
            "description": raw,
        }

    if head == "EXP":
        amount = nums[0] if nums else 0
        cat = tokens[1].title() if len(tokens) > 1 else "Miscellaneous"
        return {
            "type": "EXP",
            "category": cat,
            "amount": amount,
            "mode": mode,
            "gst_type": gst_type,
            "gst_pct": gst_pct,
            "status": "Paid",
            "description": raw,
        }

    if head == "IN":
        qty = nums[0] if len(nums) > 0 else 0
        rate = nums[1] if len(nums) > 1 else 0
        material = tokens[1].title() if len(tokens) > 1 else "Material"
        unit = tokens[3] if len(tokens) > 3 and not tokens[3].replace(".", "").isdigit() else "Nos"
        vendor = tokens[5] if len(tokens) > 5 else (tokens[-1] if len(tokens) > 4 else "")
        return {
            "type": "IN",
            "material": material,
            "qty": qty,
            "unit": unit,
            "rate": rate,
            "supplier_or_party": vendor,
            "gst_type": gst_type,
            "gst_pct": gst_pct,
            "description": raw,
        }
    return None


def _resolve_chat_db_path() -> str:
    env_path = os.getenv("CHAT_DB_PATH", "").strip()
    if env_path:
        return env_path
    for candidate in ["/data/avisha_chats.db", "avisha_chats.db"]:
        parent = os.path.dirname(candidate)
        if not parent or (os.path.isdir(parent) and os.access(parent, os.W_OK)):
            return candidate
    return "avisha_chats.db"

CHAT_DB_PATH = _resolve_chat_db_path()

def init_chat_db():
    try:
        parent = os.path.dirname(CHAT_DB_PATH)
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(CHAT_DB_PATH)
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS chat_threads (
                phone TEXT PRIMARY KEY,
                name TEXT,
                bot_paused INTEGER DEFAULT 0,
                last_time TEXT,
                last_seq INTEGER DEFAULT 0,
                unread INTEGER DEFAULT 0
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT,
                seq INTEGER,
                sender TEXT,
                text TEXT,
                time TEXT,
                UNIQUE(phone, sender, text, time)
            )
        """)
        conn.commit()
        conn.close()
    except Exception as e:
        print("Chat DB init error:", e)

def db_save_message(phone: str, name: str, sender: str, text: str, ts: str, seq: int, thread: dict):
    try:
        conn = sqlite3.connect(CHAT_DB_PATH)
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO chat_threads (phone, name, bot_paused, last_time, last_seq, unread)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(phone) DO UPDATE SET
                name = CASE WHEN excluded.name != 'WhatsApp Lead' THEN excluded.name ELSE chat_threads.name END,
                bot_paused = excluded.bot_paused,
                last_time = excluded.last_time,
                last_seq = MAX(chat_threads.last_seq, excluded.last_seq),
                unread = excluded.unread
        """, (phone, thread["name"], 1 if thread.get("bot_paused") else 0, thread["last_time"], seq, thread.get("unread", 0)))
        cur.execute("""
            INSERT OR IGNORE INTO chat_messages (phone, seq, sender, text, time)
            VALUES (?, ?, ?, ?, ?)
        """, (phone, seq, sender, text, ts))
        conn.commit()
        conn.close()
    except Exception as e:
        print("DB save message error:", e)

def db_load_threads():
    global message_counter
    try:
        init_chat_db()
        conn = sqlite3.connect(CHAT_DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT phone, name, bot_paused, last_time, last_seq, unread FROM chat_threads")
        rows = cur.fetchall()
        for ph, name, paused, last_time, last_seq, unread in rows:
            chat_threads[ph] = {
                "phone": ph,
                "name": name or "WhatsApp Lead",
                "bot_paused": bool(paused),
                "last_time": last_time or "",
                "last_seq": int(last_seq or 0),
                "unread": int(unread or 0),
                "messages": [],
            }
            if int(last_seq or 0) > message_counter:
                message_counter = int(last_seq or 0)
        cur.execute("SELECT phone, seq, sender, text, time FROM chat_messages ORDER BY id ASC")
        for ph, seq, sender, text, ts in cur.fetchall():
            if ph in chat_threads:
                chat_threads[ph]["messages"].append({"seq": int(seq or 0), "sender": sender, "text": text, "time": ts})
        conn.close()
    except Exception as e:
        print("DB load threads error:", e)

IST = timezone(timedelta(hours=5, minutes=30))

# In-memory stores (synced with Google Sheet)
user_sessions = {}
chat_threads = {}
message_counter = 0
chats_hydrated = False
calling_list_cache = []
calling_hydrated = False


def now_ist_str():
    return datetime.now(IST).strftime("%d-%b-%Y, %I:%M %p")


def short_ist_time():
    return datetime.now(IST).strftime("%I:%M %p")


async def save_chat_to_sheet_bg(phone: str, name: str, sender: str, text: str, ts: str):
    if not GOOGLE_SHEET_WEBHOOK_URL:
        return
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            await client.post(
                GOOGLE_SHEET_WEBHOOK_URL,
                json={
                    "action": "log_chat",
                    "timestamp": ts,
                    "phone": phone,
                    "name": name or "WhatsApp Lead",
                    "sender": sender,
                    "message": text,
                },
            )
    except Exception as e:
        print("Chat log sync error:", e)


def log_chat_message(phone: str, name: str, sender: str, text: str, persist: bool = True):
    global message_counter
    clean = re.sub(r"\D", "", phone or "")
    if not clean:
        return
    message_counter += 1
    ts = now_ist_str()
    if clean not in chat_threads:
        chat_threads[clean] = {
            "phone": clean,
            "name": name or "WhatsApp Lead",
            "bot_paused": False,
            "last_time": short_ist_time(),
            "last_seq": message_counter,
            "unread": 0,
            "messages": [],
        }
    thread = chat_threads[clean]
    if name and name != "WhatsApp Lead":
        thread["name"] = name
    thread["last_time"] = short_ist_time()
    thread["last_seq"] = message_counter
    if sender == "customer":
        thread["unread"] = thread.get("unread", 0) + 1
    if not any(m.get("sender") == sender and m.get("text") == text and m.get("time") == ts for m in thread["messages"]):
        thread["messages"].append({"seq": message_counter, "sender": sender, "text": text, "time": ts})
    if len(thread["messages"]) > 200:
        thread["messages"] = thread["messages"][-200:]
    db_save_message(clean, thread["name"], sender, text, ts, message_counter, thread)

    if persist:
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(save_chat_to_sheet_bg(clean, thread["name"], sender, text, ts))
        except RuntimeError:
            pass


async def hydrate_chats_from_sheet():
    global chats_hydrated, message_counter
    if not chat_threads:
        db_load_threads()
    if chats_hydrated or not GOOGLE_SHEET_WEBHOOK_URL:
        return
    try:
        url = f"{GOOGLE_SHEET_WEBHOOK_URL}?action=chats"
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            resp = await client.get(url)
            data = resp.json()
            for r in data.get("chats", []):
                ph = re.sub(r"\D", "", str(r.get("phone", "")))
                if not ph:
                    continue
                message_counter += 1
                if ph not in chat_threads:
                    chat_threads[ph] = {
                        "phone": ph,
                        "name": r.get("name") or "WhatsApp Lead",
                        "bot_paused": False,
                        "last_time": str(r.get("timestamp", ""))[-8:],
                        "last_seq": message_counter,
                        "unread": 0,
                        "messages": [],
                    }
                thread = chat_threads[ph]
                if r.get("name") and r.get("name") != "WhatsApp Lead":
                    thread["name"] = r.get("name")
                thread["last_seq"] = message_counter
                thread["messages"].append({
                    "seq": message_counter,
                    "sender": r.get("sender", "bot"),
                    "text": r.get("message", ""),
                    "time": r.get("timestamp", ""),
                })
        chats_hydrated = True
    except Exception as e:
        print("Hydrate chats error:", e)


async def fetch_calling_list_from_sheet():
    global calling_list_cache, calling_hydrated
    if not GOOGLE_SHEET_WEBHOOK_URL:
        return calling_list_cache
    try:
        url = f"{GOOGLE_SHEET_WEBHOOK_URL}?action=calling_list"
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            resp = await client.get(url)
            data = resp.json()
            if "calling_list" in data and isinstance(data["calling_list"], list):
                calling_list_cache = data["calling_list"]
                calling_hydrated = True
    except Exception as e:
        print("Calling list fetch error:", e)
    return calling_list_cache


MESSAGES = {
    "en": {
        "ask_bhk": "Welcome to *AVISHA by WER1 Group*, *{name}*! 🙏\n\nWhich flat configuration are you looking for? Please select an option below:",
        "ask_budget": "Great choice (*{req}*), *{name}*! 👍\n\nWhat is your preferred budget range? Please select below:",
        "brochure_sent": "Thank you, *{name}*! 🙏\nYour inquiry for *{req}* (Budget: *{budget}*) has been noted, and we have sent the *AVISHA* E-Brochure above.\n\nWhen would you like to schedule a Site Visit?",
        "btn_pick_date": "Book Site Visit",
        "btn_call": "Call Me",
        "confirmed_visit": "✅ *Site Visit Confirmed!*\n\n📅 *Date:* {date_str}\n⏰ *Time:* {time_slot}\n📍 *Location:* {maps_url}\n\nWe look forward to welcoming you at *AVISHA by WER1 Group*! 🙏",
        "confirmed_call": "✅ Your callback request has been registered.\n\nOur sales executive will call you shortly.\n📍 *AVISHA by WER1 Group*",
        "brochure_fallback": "📄 *AVISHA Project E-Brochure:*\n{url}\n\nFeel free to message here anytime for pricing or site visit details.",
        "brochure_pending": "📄 The E-Brochure for *AVISHA by WER1 Group* will be shared on this number shortly."
    },
    "mr": {
        "ask_bhk": "नमस्कार *{name}*! 🙏\n*AVISHA by WER1 Group* मध्ये आपले स्वागत आहे.\n\nआपण कोणत्या फ्लॅट कॉन्फिगरेशनसाठी पाहत आहात? खालीलपैकी एक पर्याय निवडा:",
        "ask_budget": "उत्तम निवड (*{req}*), *{name}*! 👍\n\nआपले बजेट रेंज काय आहे? खालीलपैकी एक पर्याय निवडा:",
        "brochure_sent": "धन्यवाद *{name}*! 🙏\nआपली *{req}* (बजेट: *{budget}*) ची नोंद झाली आहे आणि वर *AVISHA* चे E-Brochure पाठवले आहे.\n\nतुम्हाला साइट व्हिजिट (Site Visit) बुक करायला आवडेल का?",
        "btn_pick_date": "साइट व्हिजिट बुक करा",
        "btn_call": "कॉल करा",
        "confirmed_visit": "✅ *आपली साइट व्हिजिट कन्फर्म झाली आहे!*\n\n📅 *तारीख:* {date_str}\n⏰ *वेळ:* {time_slot}\n📍 *लोकेशन:* {maps_url}\n\n*AVISHA by WER1 Group* मध्ये आपले स्वागत आहे! 🙏",
        "confirmed_call": "✅ आपली कॉल विनंती नोंदवली गेली आहे.\n\nआमचे सेल्स एक्झिक्युटिव्ह लवकरच आपल्याशी संपर्क साधतील.\n📍 *AVISHA by WER1 Group*",
        "brochure_fallback": "📄 *AVISHA Project E-Brochure:*\n{url}\n\nकधीही साइट व्हिजिट किंवा किंमतीच्या माहितीसाठी मला येथे मेसेज करा.",
        "brochure_pending": "📄 *AVISHA by WER1 Group* चे E-Brochure लवकरच आपल्या या नंबरवर शेअर केले जाईल."
    },
    "hi": {
        "ask_bhk": "नमस्ते *{name}*! 🙏\n*AVISHA by WER1 Group* में आपका स्वागत है।\n\nआप किस फ्लैट कॉन्फ़िगरेशन की तलाश में हैं? कृपया नीचे दिए गए विकल्पों में से चुनें:",
        "ask_budget": "बढ़िया विकल्प (*{req}*), *{name}*! 👍\n\nआपका पसंदीदा बजट रेंज क्या है? कृपया नीचे चुनें:",
        "brochure_sent": "धन्यवाद *{name}*! 🙏\nआपकी *{req}* (बजेट: *{budget}*) की जानकारी दर्ज कर ली गई है और ऊपर *AVISHA* का E-Brochure भेज दिया गया है।\n\nक्या आप साइट विज़िट (Site Visit) बुक करना चाहेंगे?",
        "btn_pick_date": "साइट विज़िट बुक करें",
        "btn_call": "कॉल करें",
        "confirmed_visit": "✅ *आपकी साइट विज़िट कन्फर्म हो गई है!*\n\n📅 *तारीख:* {date_str}\n⏰ *समय:* {time_slot}\n📍 *लोकेशन:* {maps_url}\n\n*AVISHA by WER1 Group* में आपका स्वागत है! 🙏",
        "confirmed_call": "✅ आपका कॉल अनुरोध दर्ज कर लिया गया है।\n\nहमारे सेल्स एग्जीक्यूटिव जल्द ही आपसे संपर्क करेंगे।\n📍 *AVISHA by WER1 Group*",
        "brochure_fallback": "📄 *AVISHA Project E-Brochure:*\n{url}\n\nकीमत या साइट विज़िट की जानकारी के लिए कभी भी यहाँ मैसेज करें।",
        "brochure_pending": "📄 *AVISHA by WER1 Group* का E-Brochure जल्द ही आपके इस नंबर पर शेयर किया जाएगा।"
    }
}


# ---------------------------------------------------------
# HELPER FUNCTIONS: WHATSAPP & GOOGLE SHEET SYNC
# ---------------------------------------------------------
async def send_whatsapp_text(to_phone: str, text: str, sender_role: str = "bot", log_to_crm: bool = True):
    if log_to_crm:
        log_chat_message(to_phone, "", sender_role, text)
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        return False
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    payload = {"messaging_product": "whatsapp", "to": to_phone, "type": "text", "text": {"body": text}}
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(url, headers=headers, json=payload)
        return resp.status_code < 400


async def send_whatsapp_buttons(to_phone: str, body_text: str, buttons: list):
    btn_labels = " | ".join([b["title"] for b in buttons[:3]])
    log_chat_message(to_phone, "", "bot", f"{body_text}\n[Options: {btn_labels}]")
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        return
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    btn_payload = [{"type": "reply", "reply": {"id": b["id"], "title": b["title"][:20]}} for b in buttons[:3]]
    payload = {
        "messaging_product": "whatsapp",
        "to": to_phone,
        "type": "interactive",
        "interactive": {"type": "button", "body": {"text": body_text}, "action": {"buttons": btn_payload}},
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        await client.post(url, headers=headers, json=payload)


async def send_whatsapp_list(to_phone: str, body_text: str, button_label: str, section_title: str, rows: list):
    row_titles = " | ".join([r["title"] for r in rows[:6]])
    log_chat_message(to_phone, "", "bot", f"{body_text}\n[List: {row_titles}]")
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        return
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    payload = {
        "messaging_product": "whatsapp",
        "to": to_phone,
        "type": "interactive",
        "interactive": {
            "type": "list",
            "body": {"text": body_text},
            "action": {"button": button_label[:20], "sections": [{"title": section_title[:24], "rows": rows[:10]}]},
        },
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        await client.post(url, headers=headers, json=payload)


async def send_date_picker(to_phone: str, lang: str = "en"):
    today = datetime.now(IST)
    rows = []
    for i in range(0, 6):
        d = today + timedelta(days=i)
        date_val = d.strftime("%d %b %Y")
        day_name = "Today" if i == 0 else ("Tomorrow" if i == 1 else d.strftime("%A"))
        rows.append({"id": f"vdate_{date_val}", "title": f"{day_name}, {d.strftime('%d %b')}"[:24], "description": date_val})
    prompt, btn = "📅 Please select your preferred *Site Visit Date*:", "Choose Date"
    if lang == "mr":
        prompt, btn = "📅 कृपया आपली पसंतीची *साइट व्हिजिट तारीख* निवडा:", "तारीख निवडा"
    elif lang == "hi":
        prompt, btn = "📅 कृपया अपनी पसंदीदा *साइट विज़िट तारीख* चुनें:", "तारीख चुनें"
    await send_whatsapp_list(to_phone, prompt, btn, "Available Dates", rows)


async def send_time_picker(to_phone: str, selected_date: str, lang: str = "en"):
    slots = [
        ("slot_10_12", "10:00 AM - 12:00 PM", "Morning Visit"),
        ("slot_12_02", "12:00 PM - 2:00 PM", "Mid-day Visit"),
        ("slot_03_05", "3:00 PM - 5:00 PM", "Afternoon Visit"),
        ("slot_05_07", "5:00 PM - 7:00 PM", "Evening Visit"),
    ]
    rows = [{"id": s[0], "title": s[1], "description": s[2]} for s in slots]
    prompt, btn = f"⏰ Great! Now choose a *Time Slot* for *{selected_date}*:", "Choose Time"
    if lang == "mr":
        prompt, btn = f"⏰ उत्तम! आता *{selected_date}* साठी *वेळ* निवडा:", "वेळ निवडा"
    elif lang == "hi":
        prompt, btn = f"⏰ बढ़िया! अब *{selected_date}* के लिए *समय* चुनें:", "समय चुनें"
    await send_whatsapp_list(to_phone, prompt, btn, "Time Slots", rows)


async def send_brochure(to_phone: str, lang: str = "en"):
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        return False
    t = MESSAGES.get(lang, MESSAGES["en"])
    msg_url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    media_url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/media"
    auth_headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}

    pdf_bytes = None
    for local_name in ["Avisha_Brochure.pdf", "AVISHA_Project_Brochure.pdf"]:
        if os.path.exists(local_name):
            with open(local_name, "rb") as f:
                pdf_bytes = f.read()
            break

    if not pdf_bytes and BROCHURE_PDF_URL and BROCHURE_PDF_URL.startswith("http"):
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            r = await client.get(BROCHURE_PDF_URL)
            if r.status_code == 200 and r.content:
                pdf_bytes = r.content

    if pdf_bytes:
        log_chat_message(to_phone, "", "bot", "📄 [Sent Avisha_Brochure.pdf]")
        async with httpx.AsyncClient(timeout=30.0) as client:
            up_resp = await client.post(
                media_url,
                headers=auth_headers,
                data={"messaging_product": "whatsapp"},
                files={"file": ("Avisha_Brochure.pdf", pdf_bytes, "application/pdf")},
            )
            if up_resp.status_code < 400:
                media_id = up_resp.json().get("id")
                payload = {
                    "messaging_product": "whatsapp",
                    "to": to_phone,
                    "type": "document",
                    "document": {
                        "id": media_id,
                        "caption": "AVISHA by WER1 Group - Official E-Brochure & Floor Plans",
                        "filename": "Avisha_Brochure.pdf",
                    },
                }
                await client.post(msg_url, headers={**auth_headers, "Content-Type": "application/json"}, json=payload)
                return True

    if BROCHURE_PDF_URL:
        await send_whatsapp_text(to_phone, t["brochure_fallback"].format(url=BROCHURE_PDF_URL))
        return True
    await send_whatsapp_text(to_phone, t["brochure_pending"])
    return False


@app.post("/api/doc-audit")
async def api_doc_audit(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    doc_no = str(body.get("doc_no", "")).strip()
    doc_type = str(body.get("doc_type", "DOC")).strip()
    if not doc_no:
        return JSONResponse(content={"error": "Missing doc_no"}, status_code=400)
    await sync_lead_to_sheet({
        "action": "log_chat",
        "timestamp": now_ist_str(),
        "phone": "DOC_AUDIT",
        "name": doc_type,
        "sender": "system",
        "message": f"USED_{doc_type}: {doc_no} | Client: {body.get('client', '')} | Flat: {body.get('flat', '')}",
    })
    return {"status": "ok"}


async def sync_lead_to_sheet(payload: dict):
    if not GOOGLE_SHEET_WEBHOOK_URL:
        return {"status": "no_url"}
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        resp = await client.post(GOOGLE_SHEET_WEBHOOK_URL, json=payload)
        try:
            return resp.json()
        except Exception:
            return {"status": "ok"}


async def fetch_leads_from_sheet():
    if not GOOGLE_SHEET_WEBHOOK_URL:
        return []
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        resp = await client.get(GOOGLE_SHEET_WEBHOOK_URL)
        try:
            return resp.json().get("leads", [])
        except Exception:
            return []


async def fetch_inventory_from_sheet():
    if not GOOGLE_SHEET_WEBHOOK_URL:
        return []
    url = f"{GOOGLE_SHEET_WEBHOOK_URL}?action=inventory"
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        resp = await client.get(url)
        try:
            return resp.json().get("inventory", [])
        except Exception:
            return []


def check_60day_duplicate(cust_phone: str, existing_leads: list):
    target = re.sub(r"\D", "", cust_phone or "")[-10:]
    if len(target) < 10:
        return None
    now_dt = datetime.now(IST).replace(tzinfo=None)
    for l in existing_leads:
        l_ph = re.sub(r"\D", "", str(l.get("phone", "")))[-10:]
        if l_ph == target:
            prev_source = l.get("campaign") or l.get("source") or "Existing Lead"
            prev_date_str = str(l.get("date", "") or "-")
            days_ago = None
            for fmt in ("%d-%b-%Y, %I:%M %p", "%d-%b-%Y", "%d %b %Y", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(prev_date_str[:20].strip(), fmt)
                    days_ago = (now_dt - dt).days
                    break
                except Exception:
                    continue
            if days_ago is None or days_ago <= 60:
                return {"prev_source": prev_source, "prev_date": prev_date_str, "days_ago": days_ago}
    return None


# ---------------------------------------------------------
# 1. HEALTH CHECK, APP ICON & PWA MANIFEST
# ---------------------------------------------------------
@app.on_event("startup")
async def on_startup():
    db_load_threads()
    asyncio.create_task(daily_backup_scheduler())

async def run_daily_backup_job():
    if not GOOGLE_SHEET_WEBHOOK_URL:
        return {"status": "no_url"}
    date_iso = datetime.now(IST).strftime("%Y-%m-%d")
    sheet_title = f"Avisha_Daily_Backup_{date_iso}"
    leads = await fetch_leads_from_sheet()
    inv = await fetch_inventory_from_sheet()
    calling = await fetch_calling_list_from_sheet()
    if not chat_threads:
        db_load_threads()
    payload = {
        "action": "daily_backup",
        "folder_name": DAILY_BACKUP_FOLDER,
        "date_folder": date_iso,
        "sheet_title": sheet_title,
        "timestamp": now_ist_str(),
        "leads": leads,
        "inventory": inv,
        "calling_list": calling,
        "chats": list(chat_threads.values()),
    }
    res = await sync_lead_to_sheet(payload)
    return {"status": "ok", "folder": DAILY_BACKUP_FOLDER, "sheet_title": sheet_title, "webhook": res}

async def daily_backup_scheduler():
    last_backup_date = ""
    while True:
        try:
            now = datetime.now(IST)
            today_str = now.strftime("%Y-%m-%d")
            if now.hour == 23 and now.minute >= 55 and last_backup_date != today_str:
                await run_daily_backup_job()
                last_backup_date = today_str
        except Exception as e:
            print("Daily backup scheduler error:", e)
        await asyncio.sleep(60)

@app.get("/api/daily-backup")
async def api_daily_backup(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    return await run_daily_backup_job()

@app.get("/")
async def home():
    return {
        "status": "running",
        "project": "AVISHA by WER1 Group",
        "crm_url": "/crm",
        "inquiry_form": "/inquiry",
        "inquiry_qr": "/inquiry-qr",
        "cp_register": "/cp-register",
        "cp_register_qr": "/cp-register-qr",
        "meta_webhook": "/meta-leads",
        "whatsapp_webhook": "/webhook",
    }


@app.get("/icon.jpeg")
@app.get("/icon.png")
async def serve_app_icon():
    if os.path.exists("icon.jpeg"):
        return FileResponse("icon.jpeg", media_type="image/jpeg")
    if os.path.exists("icon.png"):
        return FileResponse("icon.png", media_type="image/png")
    return JSONResponse(content={"error": "icon not found"}, status_code=404)


@app.get("/erp-manifest.json")
async def erp_manifest():
    icon_src = "/icon.jpeg" if os.path.exists("icon.jpeg") else ("/icon.png" if os.path.exists("icon.png") else "https://cdn-icons-png.flaticon.com/512/3135/3135715.png")
    icon_type = "image/jpeg" if icon_src.endswith(".jpeg") else "image/png"
    return JSONResponse(content={
        "name": "Avisha ERP",
        "short_name": "Avisha ERP",
        "start_url": "/erp",
        "display": "standalone",
        "background_color": "#2B080C",
        "theme_color": "#2B080C",
        "icons": [{"src": icon_src, "sizes": "512x512", "type": icon_type, "purpose": "any maskable"}],
    })


@app.get("/erp", response_class=HTMLResponse)
async def erp_app():
    return HTMLResponse("""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Avisha ERP</title>
  <link rel="manifest" href="/erp-manifest.json" />
  <link rel="icon" type="image/png" href="/assets/avisha-logo.png" />
  <meta name="theme-color" content="#2B080C" />
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-100 text-slate-800 font-sans min-h-screen">
  <div class="max-w-5xl mx-auto p-4 space-y-4">
    <div class="bg-[#2B080C] text-white p-4 rounded-2xl flex flex-wrap items-center justify-between gap-3 border-b-2 border-[#C89B3C]">
      <div class="flex items-center gap-3">
        <img src="/assets/avisha-logo.png" class="h-9 object-contain" />
        <div>
          <h1 class="text-base font-extrabold tracking-wide">AVISHA PROJECT ERP</h1>
          <p class="text-[11px] text-[#C89B3C]">Site Stock, Payments &amp; Expenses</p>
        </div>
      </div>
      <div class="flex gap-2">
        <a href="/crm" class="bg-white/15 text-white text-xs font-bold px-3 py-2 rounded-xl">CRM</a>
        <button onclick="loadErp()" class="bg-[#C89B3C] text-slate-950 text-xs font-bold px-3 py-2 rounded-xl">Refresh</button>
      </div>
    </div>
    <div class="grid grid-cols-3 gap-3">
      <div class="bg-white p-4 rounded-2xl shadow-sm border-l-4 border-slate-900"><p class="text-xs text-slate-500">Total Logged</p><p id="erpTotal" class="text-xl font-extrabold">₹0</p></div>
      <div class="bg-emerald-50 p-4 rounded-2xl shadow-sm border-l-4 border-emerald-600"><p class="text-xs text-emerald-700 font-semibold">Paid</p><p id="erpPaid" class="text-xl font-extrabold text-emerald-700">₹0</p></div>
      <div class="bg-rose-50 p-4 rounded-2xl shadow-sm border-l-4 border-rose-600"><p class="text-xs text-rose-700 font-semibold">Pending</p><p id="erpPending" class="text-xl font-extrabold text-rose-700">₹0</p></div>
    </div>
    <div id="erpTabs" class="flex flex-wrap gap-2"></div>
    <div id="erpBox" class="bg-white p-4 rounded-2xl shadow-sm overflow-x-auto text-xs">Loading ERP data...</div>
  </div>
  <script>
    let erpData = {};
    let activeTab = "Material_In";
    function fmtINR(n) { return "₹" + Math.round(Number(n) || 0).toLocaleString("en-IN"); }
    async function loadErp() {
      const res = await fetch("/api/erp-data");
      const json = await res.json();
      erpData = json.data || {};
      const keys = Object.keys(erpData);
      if (keys.length && !erpData[activeTab]) activeTab = keys[0];
      let total = 0, paid = 0;
      (erpData.Vendor_Payments || []).slice(1).forEach(r => paid += Number(r[2]) || 0);
      (erpData.Other_Expenses || []).slice(1).forEach(r => { const a = Number(r[5]) || 0; total += a; if (String(r[7] || "").toLowerCase() === "paid") paid += a; });
      (erpData.Material_In || []).slice(1).forEach(r => total += Number(r[8]) || 0);
      document.getElementById("erpTotal").innerText = fmtINR(total);
      document.getElementById("erpPaid").innerText = fmtINR(paid);
      document.getElementById("erpPending").innerText = fmtINR(Math.max(0, total - paid));
      document.getElementById("erpTabs").innerHTML = keys.map(k => `<button onclick="activeTab='${k}';renderErpTab()" class="px-3 py-1.5 rounded-xl text-xs font-bold ${k===activeTab?'bg-[#2B080C] text-[#F4E9D8]':'bg-white text-slate-800 border'}">${k}</button>`).join("");
      renderErpTab();
    }
    function renderErpTab() {
      const rows = erpData[activeTab] || [];
      if (!rows.length) { document.getElementById("erpBox").innerHTML = "<p class='text-slate-400'>No rows in " + activeTab + "</p>"; return; }
      const head = rows[0].map(c => `<th class="p-2 border-b text-left">${c}</th>`).join("");
      const body = rows.slice(1).map(r => `<tr class="border-b">${r.map(c => `<td class="p-2">${c}</td>`).join("")}</tr>`).join("");
      document.getElementById("erpBox").innerHTML = `<table class="w-full border-collapse"><tr class="bg-slate-100 font-bold">${head}</tr>${body}</table>`;
    }
    loadErp();
  </script>
</body>
</html>""")


@app.get("/api/erp-data")
async def api_erp_data():
    if not ERP_SHEET_WEBHOOK_URL:
        return {"status": "no_url", "data": {}}
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            r = await client.get(ERP_SHEET_WEBHOOK_URL)
            try:
                return r.json()
            except Exception:
                return {"status": "error", "data": {}}
    except Exception as e:
        return {"status": "error", "detail": str(e), "data": {}}


@app.post("/api/erp/delete")
async def api_erp_delete(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    if not ERP_SHEET_WEBHOOK_URL:
        return {"status": "no_url"}
    payload = {
        "action": "delete_row",
        "sheet": body.get("sheet"),
        "row_index": body.get("row_index"),
        "row_data": body.get("row_data"),
    }
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        r = await client.post(ERP_SHEET_WEBHOOK_URL, json=payload)
        try:
            return r.json()
        except Exception:
            return {"status": "ok"}


@app.get("/manifest.json")
async def crm_manifest():
    icon_src = "/icon.jpeg" if os.path.exists("icon.jpeg") else ("/icon.png" if os.path.exists("icon.png") else "https://cdn-icons-png.flaticon.com/512/3135/3135715.png")
    icon_type = "image/jpeg" if icon_src.endswith(".jpeg") else "image/png"
    return JSONResponse(content={
        "name": "Avisha CRM",
        "short_name": "Avisha CRM",
        "start_url": "/crm",
        "display": "standalone",
        "background_color": "#ffffff",
        "theme_color": "#0f172a",
        "icons": [{"src": icon_src, "sizes": "512x512", "type": icon_type, "purpose": "any maskable"}],
    })


# ---------------------------------------------------------
# 2. WHATSAPP CLOUD API WEBHOOK
# ---------------------------------------------------------
@app.get("/webhook")
async def verify_whatsapp_webhook(
    hub_mode: str = Query(None, alias="hub.mode"),
    hub_verify_token: str = Query(None, alias="hub.verify_token"),
    hub_challenge: str = Query(None, alias="hub.challenge"),
):
    if hub_mode == "subscribe" and hub_verify_token == VERIFY_TOKEN:
        return PlainTextResponse(content=hub_challenge or "", status_code=200)
    return PlainTextResponse(content="Verification failed", status_code=403)


@app.post("/webhook")
async def handle_whatsapp_message(request: Request):
    data = await request.json()
    try:
        for entry in data.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                messages = value.get("messages", [])
                contacts = value.get("contacts", [])
                profile_name = contacts[0].get("profile", {}).get("name", "WhatsApp Lead") if contacts else "WhatsApp Lead"

                for msg in messages:
                    from_phone = msg.get("from", "")
                    msg_type = msg.get("type", "")
                    text_body, button_id = "", ""
                    if msg_type == "text":
                        text_body = msg.get("text", {}).get("body", "").strip()
                    elif msg_type == "interactive":
                        interactive = msg.get("interactive", {})
                        if interactive.get("type") == "button_reply":
                            button_id = interactive.get("button_reply", {}).get("id", "")
                            text_body = interactive.get("button_reply", {}).get("title", "")
                        elif interactive.get("type") == "list_reply":
                            button_id = interactive.get("list_reply", {}).get("id", "")
                            text_body = interactive.get("list_reply", {}).get("title", "")
                    else:
                        text_body = f"[{msg_type.upper()} attachment]"

                    log_chat_message(from_phone, profile_name, "customer", text_body)

                    clean_ph = re.sub(r"\D", "", from_phone)
                    admin_ph = re.sub(r"\D", "", ADMIN_ALERT_PHONE)
                    if len(admin_ph) == 10:
                        admin_ph = "91" + admin_ph
                    if admin_ph and clean_ph != admin_ph:
                        alert_msg = (
                            f"🔔 *New Message on Avisha Bot!*\n"
                            f"👤 *Name:* {profile_name}\n📱 *Phone:* +{clean_ph}\n💬 *Msg:* {text_body}\n\n"
                            f"👉 Open CRM: https://avisha-whatsapp-bot.onrender.com/crm"
                        )
                        await send_whatsapp_text(admin_ph, alert_msg, sender_role="bot", log_to_crm=False)

                    if chat_threads.get(clean_ph, {}).get("bot_paused") and not (button_id.startswith("vdate_") or button_id.startswith("slot_")):
                        continue

                    # --- AVISHA PROJECT ERP AI ROUTER (Admin/Supervisor Only) ---
                    erp_admins = [re.sub(r"\D", "", p) for p in ERP_ADMIN_PHONES.split(",") if p.strip()]
                    upper_txt = text_body.upper()
                    is_erp_msg = clean_ph in erp_admins and (
                        upper_txt.startswith(ERP_COMMANDS) or any(h in upper_txt for h in ERP_AI_HINTS)
                    )
                    if ERP_SHEET_WEBHOOK_URL and is_erp_msg:
                        try:
                            parsed = await asyncio.to_thread(parse_erp_message, text_body)
                            p_type = str((parsed or {}).get("type", "UNKNOWN")).upper().strip()
                            if p_type not in ("IN", "OUT", "PAY", "CONT", "EXP"):
                                parsed = parse_erp_command_fallback(text_body) or {}
                                p_type = str(parsed.get("type", "UNKNOWN")).upper().strip()
                            if p_type not in ("IN", "OUT", "PAY", "CONT", "EXP"):
                                print("ERP UNKNOWN parse:", text_body, parsed)
                                reply_txt = (
                                    "⚠️ Could not classify ERP entry (UNKNOWN).\n"
                                    "Use: IN, OUT, PAY, CONT, or EXP one-line command."
                                )
                            else:
                                if p_type == "CONT" and not parsed.get("entry_type"):
                                    is_final = bool(re.search(r"\b(final|complete|completed|full|settle|settled|done|closed)\b", text_body.lower()))
                                    parsed["entry_type"] = "Final Payment" if is_final else "Advance"
                                async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
                                    erp_res = await client.post(
                                        ERP_SHEET_WEBHOOK_URL,
                                        json={"raw": text_body, "parsed": parsed},
                                    )
                                    try:
                                        erp_data = erp_res.json()
                                    except Exception:
                                        erp_data = {}
                                    saved_tab = erp_data.get("saved") or p_type
                                    label = parsed.get("material") or parsed.get("supplier_or_party") or parsed.get("category") or text_body
                                    reply_txt = erp_data.get("reply") or f"✅ ERP saved ({p_type} -> {saved_tab}): {label}"
                        except Exception as erp_err:
                            print("ERP sync error:", erp_err)
                            reply_txt = f"❌ ERP sync error: {erp_err}"
                        await send_whatsapp_text(from_phone, reply_txt, sender_role="bot", log_to_crm=False)
                        continue
                    # -----------------------------------------------------------------

                    await process_bot_conversation(from_phone, profile_name, text_body, button_id)
    except Exception as e:
        print("Webhook Error:", e)
    return JSONResponse(content={"status": "received"}, status_code=200)


async def process_bot_conversation(phone: str, name: str, text: str, button_id: str):
    session = user_sessions.get(phone, {"step": "start", "name": name, "req": "-", "budget": "-", "lang": "en"})
    lower_text = text.lower()
    lang = session.get("lang", "en")
    t = MESSAGES.get(lang, MESSAGES["en"])

    if button_id.startswith("vdate_"):
        selected_date = button_id.replace("vdate_", "").strip()
        session["visit_date"] = selected_date
        session["step"] = "picked_date"
        user_sessions[phone] = session
        await send_time_picker(phone, selected_date, lang)
        return

    if button_id.startswith("slot_"):
        date_str = session.get("visit_date", (datetime.now(IST) + timedelta(days=1)).strftime("%d %b %Y"))
        time_slot = text or "10:00 AM - 12:00 PM"
        visit_full = f"{date_str}, {time_slot}"
        await sync_lead_to_sheet({
            "action": "upsert", "name": session.get("name", name), "phone": phone,
            "requirement": session.get("req", "-"), "budget": session.get("budget", "-"),
            "visit_date": visit_full, "lead_status": "Site Visit Scheduled", "temperature": "Hot",
            "notes": f"Booked Slot: {visit_full} ({lang.upper()})",
        })
        session["step"] = "completed"
        user_sessions[phone] = session
        await send_whatsapp_text(phone, t["confirmed_visit"].format(date_str=date_str, time_slot=time_slot, maps_url=SITE_MAPS_URL))
        return

    if button_id in ["pick_visit_date", "visit_weekend", "visit_tomorrow"] or "visit" in lower_text or "व्हिजिट" in lower_text or "विज़िट" in lower_text:
        await send_date_picker(phone, lang)
        return

    if button_id == "call_me":
        await sync_lead_to_sheet({
            "action": "upsert", "name": session.get("name", name), "phone": phone,
            "requirement": session.get("req", "-"), "budget": session.get("budget", "-"),
            "lead_status": "Contacted", "temperature": "Hot", "notes": f"Requested Callback ({lang.upper()})",
        })
        await send_whatsapp_text(phone, t["confirmed_call"])
        return

    if button_id in ["lang_en", "lang_mr", "lang_hi"] or lower_text in ["english", "मराठी", "marathi", "हिंदी", "hindi"]:
        lang = "mr" if (button_id == "lang_mr" or lower_text in ["मराठी", "marathi"]) else ("hi" if (button_id == "lang_hi" or lower_text in ["हिंदी", "hindi"]) else "en")
        session["lang"], session["step"] = lang, "asked_bhk"
        user_sessions[phone] = session
        t = MESSAGES[lang]
        await send_whatsapp_buttons(phone, t["ask_bhk"].format(name=session["name"]), [
            {"id": "req_2bhk", "title": "2 BHK"}, {"id": "req_2_5bhk", "title": "2.5 BHK"}, {"id": "req_3bhk", "title": "3 BHK"},
        ])
        return

    if button_id in ["req_2bhk", "req_2_5bhk", "req_3bhk"] or any(k in lower_text for k in ["2 bhk", "2bhk", "2.5", "3 bhk", "3bhk"]):
        req = "2.5 BHK" if ("2.5" in lower_text or button_id == "req_2_5bhk") else ("3 BHK" if ("3" in lower_text or button_id == "req_3bhk") else "2 BHK")
        session["req"], session["step"] = req, "asked_budget"
        user_sessions[phone] = session
        await sync_lead_to_sheet({
            "action": "upsert", "name": session["name"], "phone": phone, "requirement": req,
            "campaign": "WhatsApp Bot", "lead_status": "New Lead", "temperature": "Warm", "notes": f"Selected {req} ({lang.upper()})",
        })
        await send_whatsapp_buttons(phone, t["ask_budget"].format(name=session["name"], req=req), [
            {"id": "bud_70_80", "title": "70L - 80L"}, {"id": "bud_80_1cr", "title": "80L - 1 Cr"}, {"id": "bud_1cr_120", "title": "1 Cr - 1.20 Cr"},
        ])
        return

    if button_id in ["bud_70_80", "bud_80_1cr", "bud_1cr_120"] or session.get("step") == "asked_budget":
        if button_id == "bud_70_80" or "70" in lower_text:
            budget = "70L - 80L"
        elif button_id == "bud_80_1cr" or "80" in lower_text:
            budget = "80L - 1 Cr"
        elif button_id == "bud_1cr_120" or "1.20" in lower_text or "1 cr" in lower_text:
            budget = "1 Cr - 1.20 Cr"
        else:
            budget = text if text else "70L - 80L"
        session["budget"], session["step"] = budget, "asked_visit"
        user_sessions[phone] = session
        await sync_lead_to_sheet({
            "action": "upsert", "name": session["name"], "phone": phone, "requirement": session.get("req", "-"),
            "budget": budget, "campaign": "WhatsApp Bot", "lead_status": "New Lead", "temperature": "Hot",
            "notes": f"Config: {session.get('req', '-')} | Budget: {budget} ({lang.upper()})",
        })
        await send_brochure(phone, lang)
        await send_whatsapp_buttons(phone, t["brochure_sent"].format(name=session["name"], req=session.get("req", "-"), budget=budget), [
            {"id": "pick_visit_date", "title": t["btn_pick_date"]}, {"id": "call_me", "title": t["btn_call"]},
        ])
        return

    if "brochure" in lower_text or "pdf" in lower_text or button_id == "get_brochure":
        await sync_lead_to_sheet({"action": "upsert", "name": session["name"], "phone": phone, "campaign": "WhatsApp Bot", "notes": f"Requested Brochure ({lang.upper()})"})
        await send_brochure(phone, lang)
        return

    if text and not button_id and not any(k in lower_text for k in ["hi", "hello", "namaste", "start", "menu"]):
        recent_msgs = chat_threads.get(re.sub(r"\D", "", phone), {}).get("messages", [])[-6:]
        recent_chat = "\n".join([f"{m.get('sender')}: {m.get('text')}" for m in recent_msgs])
        try:
            ai_reply = await asyncio.to_thread(answer_buyer_chat, session.get("name", name), text, recent_chat)
            if ai_reply:
                await send_whatsapp_text(phone, ai_reply, sender_role="bot")
                return
        except Exception as ai_err:
            print("Buyer AI fallback error:", ai_err)

    session["step"], session["name"] = "asked_lang", name
    user_sessions[phone] = session
    await sync_lead_to_sheet({"action": "upsert", "name": name, "phone": phone, "campaign": "WhatsApp Bot", "lead_status": "New Lead", "temperature": "Warm"})
    lang_welcome = f"Welcome to *AVISHA by WER1 Group*, *{name}*! 🙏\n\nPlease select your preferred language:\nकृपया आपली भाषा निवडा / कृपया अपनी भाषा चुनें:"
    await send_whatsapp_buttons(phone, lang_welcome, [
        {"id": "lang_en", "title": "English"}, {"id": "lang_mr", "title": "मराठी"}, {"id": "lang_hi", "title": "हिंदी"},
    ])


# ---------------------------------------------------------
# 3. META ADS INSTANT LEAD FORMS WEBHOOK (/meta-leads)
# ---------------------------------------------------------
@app.get("/meta-leads")
async def verify_meta_ads_webhook(
    hub_mode: str = Query(None, alias="hub.mode"),
    hub_verify_token: str = Query(None, alias="hub.verify_token"),
    hub_challenge: str = Query(None, alias="hub.challenge"),
):
    if hub_mode == "subscribe" and hub_verify_token == VERIFY_TOKEN:
        return PlainTextResponse(content=hub_challenge or "", status_code=200)
    return PlainTextResponse(content="Verification failed", status_code=403)


@app.post("/meta-leads")
async def handle_meta_ads_lead(request: Request):
    body = await request.json()
    try:
        for entry in body.get("entry", []):
            for change in entry.get("changes", []):
                if change.get("field") == "leadgen":
                    leadgen_id = change.get("value", {}).get("leadgen_id")
                    if leadgen_id and WHATSAPP_TOKEN:
                        await fetch_and_process_meta_lead(leadgen_id)
    except Exception as e:
        print("Meta Lead Webhook Error:", e)
    return JSONResponse(content={"status": "ok"}, status_code=200)


async def fetch_and_process_meta_lead(leadgen_id: str):
    url = f"https://graph.facebook.com/v21.0/{leadgen_id}?access_token={WHATSAPP_TOKEN}"
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(url)
        if resp.status_code != 200:
            return
        data = resp.json()
    lead_name, lead_phone, lead_req, lead_budget = "Meta Ad Lead", "", "-", "-"
    for item in data.get("field_data", []):
        fname = item.get("name", "").lower()
        fval = item.get("values", [""])[0]
        if "name" in fname:
            lead_name = fval
        elif "phone" in fname or "mobile" in fname or "number" in fname:
            lead_phone = re.sub(r"\D", "", fval)
        elif "bhk" in fname or "flat" in fname or "configuration" in fname or "requirement" in fname:
            lead_req = fval
        elif "budget" in fname or "price" in fname:
            lead_budget = fval
    if len(lead_phone) == 10:
        lead_phone = "91" + lead_phone
    await sync_lead_to_sheet({
        "action": "upsert", "name": lead_name, "phone": lead_phone, "requirement": lead_req,
        "budget": lead_budget, "campaign": "Meta Lead Ad", "lead_status": "New Lead",
        "temperature": "Warm", "notes": f"Lead ID: {leadgen_id}",
    })
    if lead_phone:
        await send_whatsapp_text(lead_phone, f"Thank you for inquiring about *AVISHA by WER1 Group*, *{lead_name}*! 🙏\n\nWe have shared the project E-Brochure below. Our sales executive will connect with you shortly.")
        await send_brochure(lead_phone, "en")


# ---------------------------------------------------------
# 4. DAILY SUMMARY REPORT & SITE VISIT REMINDER
# ---------------------------------------------------------
@app.get("/api/daily-report")
async def api_daily_report(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    leads = await fetch_leads_from_sheet()
    inv = await fetch_inventory_from_sheet()
    report_text = (
        f"📊 *AVISHA Daily Summary Report*\n📅 _{now_ist_str()}_\n\n"
        f"*Leads Overview:*\n"
        f"• Total Leads: *{len(leads)}*\n"
        f"• 🔥 Hot Leads: *{sum(1 for l in leads if l.get('temperature') == 'Hot')}*\n"
        f"• 🆕 New Leads: *{sum(1 for l in leads if l.get('lead_status') == 'New Lead')}*\n"
        f"• 📍 Site Visits: *{sum(1 for l in leads if 'Site Visit' in str(l.get('lead_status', '')))}*\n"
        f"• 🏆 Booked: *{sum(1 for l in leads if l.get('lead_status') == 'Booked')}*\n\n"
        f"*48-Flat Inventory:*\n"
        f"• ✅ Available: *{sum(1 for f in inv if f.get('status') == 'Available')}*\n"
        f"• ⏳ Hold: *{sum(1 for f in inv if f.get('status') == 'Hold')}*\n"
        f"• 🔒 Booked/Sold: *{sum(1 for f in inv if f.get('status') == 'Booked')}*\n\n"
        f"👉 Open CRM: https://avisha-whatsapp-bot.onrender.com/crm"
    )
    raw_phones = DAILY_REPORT_PHONES if DAILY_REPORT_PHONES.strip() else ADMIN_ALERT_PHONE
    target_phones = []
    for p in raw_phones.split(","):
        clean_p = re.sub(r"\D", "", p.strip())
        if len(clean_p) == 10:
            clean_p = "91" + clean_p
        if clean_p and clean_p not in target_phones:
            target_phones.append(clean_p)
    sent_count = 0
    for ph in target_phones:
        if await send_whatsapp_text(ph, report_text, sender_role="bot", log_to_crm=False):
            sent_count += 1
    return {"status": "sent" if sent_count > 0 else "no_phones", "sent_count": sent_count, "report": report_text}


@app.post("/api/followup-digest")
async def api_followup_digest(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    leads = body.get("leads")
    if leads is None:
        leads = await fetch_leads_from_sheet()
    raw_targets = SUMMARY_TO_NUMBERS.strip() or DAILY_REPORT_PHONES.strip() or ADMIN_ALERT_PHONE.strip()
    targets = []
    for p in raw_targets.split(","):
        clean_p = re.sub(r"\D", "", p.strip())
        if len(clean_p) == 10:
            clean_p = "91" + clean_p
        if clean_p and clean_p not in targets:
            targets.append(clean_p)
    if not targets:
        return JSONResponse(content={"error": "No SUMMARY_TO_NUMBERS configured"}, status_code=400)
    digest_text = await asyncio.to_thread(build_followup_summary, leads)
    sent = 0
    for ph in targets:
        if await send_whatsapp_text(ph, digest_text, sender_role="bot", log_to_crm=False):
            sent += 1
    return {"status": "sent", "sent_count": sent, "targets": targets, "digest": digest_text}


@app.post("/api/leads/remind")
async def api_send_visit_reminder(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = re.sub(r"\D", "", str(body.get("phone", "")))
    if len(phone) == 10:
        phone = "91" + phone
    name, visit_date = body.get("name", "Sir/Madam"), body.get("visit_date", "-")
    if not phone:
        return JSONResponse(content={"error": "Missing phone"}, status_code=400)
    if visit_date and visit_date != "-":
        msg = f"Hello *{name}*! 🙏\n\nThis is a friendly reminder for your upcoming *Site Visit* at *AVISHA by WER1 Group*:\n📅 *Schedule:* {visit_date}\n📍 *Google Maps Location:* {SITE_MAPS_URL}\n\nLooking forward to welcoming you!"
    else:
        msg = f"Hello *{name}*! 🙏\n\nThank you for your interest in *AVISHA by WER1 Group* (2, 2.5 & 3 BHK Residences, Chinchwad).\nWould you like to visit our site this week? Reply *Visit* to book your preferred slot!\n\n📍 *Location:* {SITE_MAPS_URL}"
    ok = await send_whatsapp_text(phone, msg, sender_role="agent")
    return {"status": "sent" if ok else "failed"}


# ---------------------------------------------------------
# 5. CRM APIs: LEADS, INVENTORY, CHATS & SEPARATE CALLING_LIST
# ---------------------------------------------------------
@app.get("/api/leads")
async def api_get_leads(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    return {"leads": await fetch_leads_from_sheet()}


@app.get("/api/inventory")
async def api_get_inventory(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    return {"inventory": await fetch_inventory_from_sheet()}


@app.post("/api/inventory/update")
async def api_update_inventory(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    return await sync_lead_to_sheet({
        "action": "update_inventory", "row": body.get("row"), "status": body.get("status"),
        "buyer_name": body.get("buyer_name", ""), "buyer_phone": body.get("buyer_phone", ""),
        "booking_date": body.get("booking_date", ""), "price_token": body.get("price_token", ""), "notes": body.get("notes", ""),
    })


@app.get("/api/sales")
async def api_get_sales(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    if not GOOGLE_SHEET_WEBHOOK_URL:
        return {"sales": []}
    url = f"{GOOGLE_SHEET_WEBHOOK_URL}?action=sales"
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        r = await client.get(url)
        try:
            return r.json()
        except Exception:
            return {"sales": []}


@app.post("/api/sales/add")
async def api_add_sale(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    res = await sync_lead_to_sheet({
        "action": "add_sale",
        "flat_no": str(body.get("flat_no", "")).strip(),
        "buyer_name": str(body.get("buyer_name", "")).strip(),
        "buyer_phone": re.sub(r"\D", "", str(body.get("buyer_phone", ""))),
        "config": str(body.get("config", "")).strip(),
        "ag_value": float(body.get("ag_value") or 0),
        "received": float(body.get("received") or 0),
        "booking_date": body.get("booking_date", now_ist_str()),
        "status": body.get("status", "Booked"),
        "notes": body.get("notes", ""),
    })
    return {"status": "ok", "webhook": res}


@app.post("/api/sales/delete")
async def api_delete_sale(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    res = await sync_lead_to_sheet({
        "action": "delete_sale",
        "row": body.get("row"),
        "flat_no": body.get("flat_no", ""),
    })
    return {"status": "ok", "webhook": res}


@app.get("/api/demands")
async def api_get_demands(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    if not GOOGLE_SHEET_WEBHOOK_URL:
        return {"demands": []}
    url = f"{GOOGLE_SHEET_WEBHOOK_URL}?action=demands"
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        r = await client.get(url)
        try:
            return r.json()
        except Exception:
            return {"demands": []}


@app.post("/api/demands/trigger")
async def api_trigger_demand(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    return await sync_lead_to_sheet({
        "action": "trigger_stage_demand",
        "stage": body.get("stage", ""),
        "pct": body.get("pct", 10),
        "due_date": body.get("due_date", ""),
    })


@app.post("/api/demands/mark-paid")
async def api_mark_demand_paid(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    return await sync_lead_to_sheet({
        "action": "mark_demand_paid",
        "row": body.get("row"),
        "paid_amount": body.get("paid_amount"),
        "notes": body.get("notes", "Received"),
    })


@app.post("/api/demands/delete")
async def api_delete_demand(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    res = await sync_lead_to_sheet({
        "action": "delete_demand",
        "row": body.get("row"),
        "flat_no": body.get("flat_no", ""),
        "stage": body.get("stage", ""),
    })
    return {"status": "ok", "webhook": res}


@app.get("/api/calling-list")
async def api_get_calling_list(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    return {"calling_list": await fetch_calling_list_from_sheet()}


@app.post("/api/calling-list/bulk-add")
async def api_bulk_add_calling(request: Request):
    global calling_list_cache
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    raw_items = body.get("items", [])
    added_items = []
    ts = now_ist_str()
    next_id = len(calling_list_cache) + 2
    for it in raw_items:
        ph = re.sub(r"\D", "", str(it.get("phone", "")))
        if len(ph) == 10:
            ph = "91" + ph
        if len(ph) < 10:
            continue
        rec = {
            "row": next_id, "date_added": ts,
            "name": str(it.get("name", "Contact")).strip() or "Contact",
            "phone": ph, "category": str(it.get("category", "Old Leads")).strip(),
            "status": "Pending", "next_followup": str(it.get("next_followup", "")).strip(),
            "last_called": "-", "notes": str(it.get("notes", "")).strip(),
        }
        next_id += 1
        calling_list_cache.insert(0, rec)
        added_items.append(rec)
    if added_items:
        await sync_lead_to_sheet({"action": "bulk_add_calling", "items": added_items})
    return {"status": "ok", "added": len(added_items)}


@app.post("/api/calling-list/update")
async def api_update_calling(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = re.sub(r"\D", "", str(body.get("phone", "")))
    if len(phone) == 10:
        phone = "91" + phone
    status, next_fu, notes = body.get("status", "Called"), body.get("next_followup", ""), body.get("notes", "")
    last_called = now_ist_str()
    for c in calling_list_cache:
        if re.sub(r"\D", "", str(c.get("phone", "")))[-10:] == phone[-10:]:
            c["status"], c["next_followup"], c["notes"], c["last_called"] = status, next_fu, notes, last_called
            break
    await sync_lead_to_sheet({
        "action": "update_calling", "phone": phone, "status": status,
        "next_followup": next_fu, "last_called": last_called, "notes": notes,
    })
    return {"status": "ok"}


@app.post("/api/calling-list/delete")
async def api_delete_calling(request: Request):
    global calling_list_cache
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = re.sub(r"\D", "", str(body.get("phone", "")))
    calling_list_cache = [c for c in calling_list_cache if re.sub(r"\D", "", str(c.get("phone", "")))[-10:] != phone[-10:]]
    await sync_lead_to_sheet({"action": "delete_calling", "phone": phone})
    return {"status": "ok"}


@app.get("/api/chats")
async def api_get_chats(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    if not chats_hydrated:
        await hydrate_chats_from_sheet()
    sorted_threads = sorted(chat_threads.values(), key=lambda x: x.get("last_seq", 0), reverse=True)
    return {"chats": sorted_threads, "latest_seq": message_counter}


@app.post("/api/chats/mark_read")
async def api_mark_chat_read(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = re.sub(r"\D", "", body.get("phone", ""))
    if phone in chat_threads:
        chat_threads[phone]["unread"] = 0
    return {"status": "ok"}


def normalize_in_phone(raw_phone: str) -> str:
    digits = re.sub(r"\D", "", str(raw_phone or ""))
    if digits.startswith("0") and len(digits) == 11:
        digits = "91" + digits[1:]
    elif len(digits) == 10:
        digits = "91" + digits
    return digits


@app.post("/api/chats/send")
async def api_send_chat(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = normalize_in_phone(body.get("phone", ""))
    message = body.get("message", "").strip()
    if not phone or not message:
        return JSONResponse(content={"error": "Missing phone or message"}, status_code=400)
    if phone in chat_threads:
        chat_threads[phone]["bot_paused"] = True
        chat_threads[phone]["unread"] = 0
    ok = await send_whatsapp_text(phone, message, sender_role="agent")
    return {"status": "sent" if ok else "fallback", "phone": phone, "thread": chat_threads.get(phone)}


@app.post("/api/chats/send_visit_picker")
async def api_send_visit_picker(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = normalize_in_phone(body.get("phone", ""))
    if not phone:
        return JSONResponse(content={"error": "Missing phone"}, status_code=400)
    lang = user_sessions.get(phone, {}).get("lang", "en")
    await send_date_picker(phone, lang)
    return {"status": "sent"}


@app.post("/api/chats/send_brochure")
async def api_send_chat_brochure(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = re.sub(r"\D", "", body.get("phone", ""))
    if len(phone) == 10:
        phone = "91" + phone
    if not phone:
        return JSONResponse(content={"error": "Missing phone"}, status_code=400)
    if phone in chat_threads:
        chat_threads[phone]["bot_paused"] = True
        chat_threads[phone]["unread"] = 0
    ok = await send_brochure(phone, "en")
    return {"status": "sent" if ok else "failed"}


@app.post("/api/chats/send_media")
async def api_send_chat_media(
    pwd: str = Form(""), phone: str = Form(""), name: str = Form("Lead"),
    caption: str = Form(""), file: UploadFile = File(...),
):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    clean_phone = re.sub(r"\D", "", phone)
    if len(clean_phone) == 10:
        clean_phone = "91" + clean_phone
    if not clean_phone or not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        return JSONResponse(content={"error": "Missing config or phone"}, status_code=400)
    file_bytes = await file.read()
    mime_type = file.content_type or "application/octet-stream"
    filename = file.filename or "attachment"
    is_image = mime_type.startswith("image/")
    upload_url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/media"
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    async with httpx.AsyncClient(timeout=30.0) as client:
        up_resp = await client.post(upload_url, headers=headers, data={"messaging_product": "whatsapp"}, files={"file": (filename, file_bytes, mime_type)})
        if up_resp.status_code >= 400:
            return JSONResponse(content={"error": "Media upload failed"}, status_code=400)
        media_id = up_resp.json().get("id")
        msg_url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
        payload = (
            {"messaging_product": "whatsapp", "to": clean_phone, "type": "image", "image": {"id": media_id, "caption": caption}}
            if is_image else
            {"messaging_product": "whatsapp", "to": clean_phone, "type": "document", "document": {"id": media_id, "filename": filename, "caption": caption}}
        )
        send_resp = await client.post(msg_url, headers={**headers, "Content-Type": "application/json"}, json=payload)
    if clean_phone in chat_threads:
        chat_threads[clean_phone]["bot_paused"] = True
        chat_threads[clean_phone]["unread"] = 0
    log_chat_message(clean_phone, name, "agent", f"📎 Sent file: {filename}" + (f"\n{caption}" if caption else ""))
    return {"status": "sent" if send_resp.status_code < 400 else "error"}


@app.post("/api/chats/toggle_bot")
async def api_toggle_bot(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = re.sub(r"\D", "", body.get("phone", ""))
    if phone in chat_threads:
        chat_threads[phone]["bot_paused"] = bool(body.get("paused", False))
        chat_threads[phone]["unread"] = 0
    return {"status": "ok", "bot_paused": chat_threads.get(phone, {}).get("bot_paused", False)}


@app.post("/api/leads/update")
async def api_update_lead(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    return await sync_lead_to_sheet({
        "action": "update_status", "row": body.get("row"), "lead_status": body.get("status"),
        "temperature": body.get("temperature"), "budget": body.get("budget"),
        "visit_date": body.get("visit_date"), "notes": body.get("notes"),
    })


@app.post("/api/leads/delete")
async def api_delete_lead(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    clean_phone = re.sub(r"\D", "", str(body.get("phone", "")))
    chat_threads.pop(clean_phone, None)
    user_sessions.pop(clean_phone, None)
    return await sync_lead_to_sheet({"action": "delete", "row": body.get("row"), "phone": clean_phone})


@app.post("/api/leads/add")
async def api_add_lead(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = re.sub(r"\D", "", body.get("phone", ""))
    if len(phone) == 10:
        phone = "91" + phone
    return await sync_lead_to_sheet({
        "action": "upsert", "name": body.get("name", "Walk-in / Call Lead"), "phone": phone,
        "requirement": body.get("requirement", "-"), "budget": body.get("budget", "-"),
        "campaign": body.get("source", "Manual CRM"), "visit_date": body.get("visit_date", "-"),
        "lead_status": body.get("status", "New Lead"), "temperature": body.get("temperature", "Warm"),
        "notes": body.get("notes", ""),
    })


# ---------------------------------------------------------
# 6. MAIN CRM WEB APP (/crm)
# ---------------------------------------------------------
@app.get("/crm", response_class=HTMLResponse)
async def crm_dashboard():
    html_content = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>AVISHA</title>
  <link rel="manifest" href="/manifest.json" />
  <link rel="icon" type="image/png" href="/assets/avisha-logo.png" />
  <link rel="apple-touch-icon" href="/icon.jpeg" />
  <meta name="theme-color" content="#2B080C" />
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <style>
    * { -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important; }
    .no-print { display: none; }
  </style>
</head>
<body class="bg-slate-100 text-slate-800 font-sans">
  <div id="loginBox" class="min-h-screen flex items-center justify-center p-4">
    <div class="bg-white p-6 rounded-2xl shadow-lg w-full max-w-sm border-t-4 border-[#2B080C]">
      <h1 class="text-lg font-extrabold text-[#2B080C] mb-2">AVISHA CRM</h1>
      <input id="pwdInput" type="password" placeholder="Enter CRM Password" class="w-full border rounded-lg px-3 py-2 mb-3" />
      <button onclick="login()" class="w-full bg-[#2B080C] text-[#F4E9D8] font-semibold py-2 rounded-lg">Open CRM</button>
      <p id="loginErr" class="text-red-600 text-xs mt-2 hidden">Invalid password.</p>
    </div>
  </div>
  <div id="crmApp" class="hidden max-w-6xl mx-auto p-4 space-y-4">
    <div class="bg-[#2B080C] text-white p-4 rounded-2xl flex justify-between items-center">
      <span class="font-extrabold">AVISHA CRM</span>
      <a href="/erp" class="bg-[#C89B3C] text-slate-950 text-xs font-bold px-3 py-2 rounded-xl">ERP</a>
    </div>
    <div id="leadsList" class="grid grid-cols-1 md:grid-cols-2 gap-3"></div>
  </div>
  <script>
    let crmPwd = localStorage.getItem("avisha_crm_pwd") || "";
    function login() { verifyAndStart(document.getElementById("pwdInput").value.trim()); }
    async function verifyAndStart(pwd) {
      const res = await fetch(`/api/leads?pwd=${encodeURIComponent(pwd)}`);
      if (res.status === 200) {
        crmPwd = pwd; localStorage.setItem("avisha_crm_pwd", pwd);
        loginBox.classList.add("hidden"); crmApp.classList.remove("hidden");
        const leads = (await res.json()).leads || [];
        leadsList.innerHTML = leads.map(l => `<div class="bg-white p-4 rounded-xl border"><strong>${l.name}</strong><p class="text-xs">${l.phone}</p></div>`).join("");
      } else { loginErr.classList.remove("hidden"); }
    }
    if (crmPwd) verifyAndStart(crmPwd);
  </script>
</body>
</html>"""
    return HTMLResponse(content=html_content)


# ---------------------------------------------------------
# 7. CUSTOMER INQUIRY & CP REGISTRATION
# ---------------------------------------------------------
def classify_source_bucket(source_raw: str) -> str:
    s = (source_raw or "").lower()
    if "channel partner" in s or s.startswith("cp"):
        return "Channel_Partner"
    if "instagram" in s or "insta" in s:
        return "Instagram"
    if "facebook" in s or "fb" in s:
        return "Facebook"
    if "whatsapp" in s:
        return "WhatsApp"
    return "Walk-in"


@app.post("/api/cp-lead")
@app.post("/api/inquiry")
async def api_submit_inquiry_lead(request: Request):
    body = await request.json()
    cust_name = str(body.get("customer_name", "")).strip() or "Site Visitor"
    cust_phone = re.sub(r"\D", "", str(body.get("customer_phone", "")))
    if len(cust_phone) == 10:
        cust_phone = "91" + cust_phone
    if not cust_phone:
        return JSONResponse(content={"error": "Customer mobile number is required"}, status_code=400)
    source_raw = str(body.get("source", "Site Hoarding / Walk-in")).strip()
    source_bucket = classify_source_bucket(source_raw)
    await sync_lead_to_sheet({
        "action": "upsert", "name": cust_name, "phone": cust_phone,
        "requirement": body.get("requirement", "2 BHK"), "budget": body.get("budget", "-"),
        "campaign": source_raw, "source_bucket": source_bucket,
        "visit_date": body.get("visit_date", now_ist_str()),
        "lead_status": "Site Visit Done", "temperature": "Hot", "notes": body.get("notes", "-"),
    })
    return {"status": "ok", "bucket": source_bucket}


@app.get("/inquiry", response_class=HTMLResponse)
async def customer_inquiry_form():
    return HTMLResponse("<h1>AVISHA Inquiry Form</h1>")


@app.get("/inquiry-qr", response_class=HTMLResponse)
async def inquiry_printable_qr(request: Request):
    form_url = str(request.base_url).rstrip("/") + "/inquiry"
    qr_img = f"https://api.qrserver.com/v1/create-qr-code/?size=420x420&data={urllib.parse.quote(form_url, safe='')}"
    return HTMLResponse(f"<img src='{qr_img}' />")


@app.post("/api/cp-register")
async def api_cp_register(request: Request):
    body = await request.json()
    cp_phone = re.sub(r"\D", "", str(body.get("cp_phone", "")))
    if len(cp_phone) == 10:
        cp_phone = "91" + cp_phone
    await sync_lead_to_sheet({
        "action": "upsert", "name": body.get("cp_name", "CP"), "phone": cp_phone,
        "requirement": "CP Empanelment", "campaign": "CP Registration",
    })
    return {"status": "ok"}


@app.get("/cp-register", response_class=HTMLResponse)
async def cp_empanelment_page():
    return HTMLResponse("<h1>AVISHA CP Registration</h1>")


@app.get("/cp-register-qr", response_class=HTMLResponse)
async def cp_register_printable_qr(request: Request):
    cp_url = str(request.base_url).rstrip("/") + "/cp-register"
    qr_img = f"https://api.qrserver.com/v1/create-qr-code/?size=420x420&data={urllib.parse.quote(cp_url, safe='')}"
    return HTMLResponse(f"<img src='{qr_img}' />")
