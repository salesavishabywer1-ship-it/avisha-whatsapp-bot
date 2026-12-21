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
ERP_COMMANDS = ("IN ", "OUT ", "PAY ", "EXP ", "SALE ", "DEMAND ", "CONT ")
ERP_AI_HINTS = ("8MM", "12MM", "16MM", "18MM", "CEMENT", "STEEL", "REBAR", "MARKETING", "META ADS", "RERA", "SANCTION")
SUMMARY_TO_NUMBERS = os.getenv("SUMMARY_TO_NUMBERS", "")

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

import base64
from fastapi.responses import Response

AVISHA_LOGO_B64 = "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"
WER1_LOGO_B64 = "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"
RERA_QR_B64 = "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"


@app.get("/assets/avisha-logo.png")
async def serve_avisha_logo():
    return Response(content=base64.b64decode(AVISHA_LOGO_B64), media_type="image/png")


@app.get("/assets/wer1-logo.png")
async def serve_wer1_logo():
    return Response(content=base64.b64decode(WER1_LOGO_B64), media_type="image/png")


@app.get("/assets/rera-qr.png")
async def serve_rera_qr():
    return Response(content=base64.b64decode(RERA_QR_B64), media_type="image/png")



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
                            if p_type not in ("IN", "OUT", "PAY", "EXP"):
                                print("ERP UNKNOWN parse:", text_body, parsed)
                                reply_txt = (
                                    "⚠️ Could not classify ERP entry (UNKNOWN).\n"
                                    "Use: IN <Material> <Qty> <Unit> <Rate> <Vendor> or EXP <Category> <Amount> <Mode>"
                                )
                            else:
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
                                    reply_txt = erp_data.get("reply") or f"✅ ERP saved ({p_type} -> {saved_tab}): {parsed.get('material') or parsed.get('category') or text_body}"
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


# --- FLAT SALES & DEMAND TRACKER (OPTION B) ---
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
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <style>
    * { -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important; }
    .maroon-bg { background-color: #2B080C; }
    .maroon-dark { background-color: #230B06; }
    .maroon-mid { background-color: #400F14; }
    .cream-bg { background-color: #FCF9F4; }
    .beige-bg { background-color: #F4E9D8; }
    .gold-text { color: #C89B3C; }
    .gold-border { border-color: #C89B3C; }
    .maroon-text { color: #2B080C; }
    @page { size: A4; margin: 0; }
    @media print {
      html, body { margin: 0 !important; padding: 0 !important; background: #ffffff !important; }
      body * { visibility: hidden !important; }
      body.print-costsheet #costSheetPrintArea, body.print-costsheet #costSheetPrintArea * { visibility: visible !important; }
      body.print-costsheet #costSheetPrintArea {
        position: absolute; left: 0; top: 0; width: 100%;
        box-shadow: none !important; border: none !important; border-radius: 0 !important;
        padding: 10mm 10mm !important; margin: 0 !important;
      }
      body.print-receipt #receiptPrintArea, body.print-receipt #receiptPrintArea * { visibility: visible !important; }
      body.print-receipt #receiptPrintArea {
        position: absolute; left: 0; top: 0; width: 100%;
        box-shadow: none !important; border: none !important; border-radius: 0 !important;
        padding: 7mm 9mm !important; margin: 0 !important;
      }
      body.print-letter #letterPrintArea, body.print-letter #letterPrintArea * { visibility: visible !important; }
      body.print-letter #letterPrintArea {
        position: absolute; left: 0; top: 0; width: 100%;
        box-shadow: none !important; border: none !important; border-radius: 0 !important;
        padding: 10mm 12mm !important; margin: 0 !important;
      }
      .no-print { display: none !important; }
    }
  </style>
</head>
<body class="bg-slate-100 text-slate-800 font-sans">

  <div id="toastBanner" onclick="openToastChat()" class="no-print hidden fixed top-4 right-4 left-4 sm:left-auto sm:w-96 bg-emerald-900 text-white p-3.5 rounded-2xl shadow-2xl border-2 border-emerald-400 z-50 cursor-pointer flex items-center justify-between gap-3">
    <div>
      <p class="text-[11px] font-bold uppercase tracking-wider text-emerald-300">🔔 New WhatsApp Message</p>
      <p id="toastTitle" class="font-bold text-sm">Customer</p>
      <p id="toastBody" class="text-xs text-emerald-100 truncate max-w-[240px]">Message text</p>
    </div>
    <span class="bg-emerald-500 text-slate-950 font-bold text-xs px-2.5 py-1.5 rounded-xl">Reply</span>
  </div>

  <!-- Login Screen -->
  <div id="loginBox" class="no-print min-h-screen flex items-center justify-center p-4">
    <div class="bg-white p-6 rounded-2xl shadow-lg w-full max-w-sm border-t-4 border-[#2B080C]">
      <div class="flex items-center justify-between bg-[#2B080C] p-3 rounded-xl mb-4">
        <img src="/assets/avisha-logo.png" class="h-8 object-contain" />
        <img src="/assets/wer1-logo.png" class="h-7 object-contain" />
      </div>
      <p class="text-xs text-slate-500 mb-3 font-semibold">Shreenath Bhavana Developers • WER1 Group</p>
      <input id="pwdInput" type="password" placeholder="Enter CRM Password" class="w-full border border-slate-300 rounded-lg px-3 py-2 mb-3 focus:outline-none focus:ring-2 focus:ring-amber-500" />
      <button onclick="login()" class="w-full bg-[#2B080C] text-[#F4E9D8] font-semibold py-2 rounded-lg hover:bg-[#400F14]">Open CRM</button>
      <p id="loginErr" class="text-red-600 text-xs mt-2 hidden">Invalid password. Try again.</p>
    </div>
  </div>

  <!-- Main CRM Dashboard -->
  <div id="crmApp" class="hidden max-w-6xl mx-auto p-3 sm:p-4 pb-20">
    <div class="no-print flex flex-wrap items-center justify-between gap-3 bg-[#2B080C] text-white p-3.5 rounded-2xl shadow-md mb-4 border-b-2 border-[#C89B3C]">
      <div class="flex items-center gap-3">
        <img src="/assets/avisha-logo.png" class="h-9 object-contain" />
        <div class="border-l border-amber-500/40 pl-3">
          <p class="text-xs font-bold text-[#F4E9D8] tracking-wide">SHREENATH BHAVANA DEVELOPERS</p>
          <p class="text-[10px] text-[#C89B3C]">WER1 Group • Chinchwad, Pune</p>
        </div>
      </div>
      <div class="flex flex-wrap gap-1.5">
        <button onclick="switchTab('leads')" class="bg-white text-slate-900 font-bold text-xs px-2.5 py-2 rounded-xl">📊 Leads</button>
        <button onclick="switchTab('calling')" class="bg-blue-600 text-white font-bold text-xs px-2.5 py-2 rounded-xl hover:bg-blue-500">📞 Calling</button>
        <button onclick="switchTab('inventory')" class="bg-amber-600 text-white font-bold text-xs px-2.5 py-2 rounded-xl hover:bg-amber-500">🏢 Inventory</button>
        <button onclick="switchTab('sales')" class="bg-teal-600 text-white font-bold text-xs px-2.5 py-2 rounded-xl hover:bg-teal-500">🏠 Flat Sales</button>
        <button onclick="switchTab('demands')" class="bg-fuchsia-600 text-white font-bold text-xs px-2.5 py-2 rounded-xl hover:bg-fuchsia-500">📅 Demands</button>
        <button onclick="switchTab('costsheet')" class="bg-yellow-400 text-slate-950 font-bold text-xs px-2.5 py-2 rounded-xl hover:bg-yellow-300">💰 Cost Sheet</button>
        <button onclick="switchTab('receipt')" class="bg-rose-500 text-white font-bold text-xs px-2.5 py-2 rounded-xl hover:bg-rose-400">🧾 Receipt</button>
        <button onclick="switchTab('letters')" class="bg-indigo-600 text-white font-bold text-xs px-2.5 py-2 rounded-xl hover:bg-indigo-500">📄 Letters</button>
        <button onclick="switchTab('chat')" class="bg-emerald-600 text-white font-bold text-xs px-2.5 py-2 rounded-xl hover:bg-emerald-500">
          💬 Chat <span id="unreadBadge" class="hidden ml-1 bg-rose-500 text-white text-[10px] px-1.5 py-0.5 rounded-full">0</span>
        </button>
        <a href="/inquiry" target="_blank" class="bg-orange-500 text-white font-bold text-xs px-2.5 py-2 rounded-xl">📋 Form</a>
        <a href="/inquiry-qr" target="_blank" class="bg-orange-700 text-white font-bold text-xs px-2 py-2 rounded-xl">QR</a>
        <a href="/cp-register" target="_blank" class="bg-amber-700 text-white font-bold text-xs px-2.5 py-2 rounded-xl">🤝 CP</a>
        <a href="/cp-register-qr" target="_blank" class="bg-amber-900 text-white font-bold text-xs px-2 py-2 rounded-xl">QR</a>
        <button onclick="sendDailyReport()" class="bg-purple-600 text-white font-semibold text-xs px-2.5 py-2 rounded-xl">📋 Report</button>
        <button onclick="runDailyBackup()" class="bg-cyan-700 text-white font-semibold text-xs px-2.5 py-2 rounded-xl">💾 Backup</button>
        <button onclick="openAddModal()" class="bg-[#C89B3C] text-slate-950 font-bold text-xs px-2.5 py-2 rounded-xl">+ Lead</button>
        <button onclick="refreshAll()" class="bg-white/15 text-white text-xs px-2.5 py-2 rounded-xl">↻</button>
      </div>
    </div>

    <!-- VIEW 1: LEADS -->
    <div id="leadsView" class="no-print">
      <div class="grid grid-cols-2 sm:grid-cols-5 gap-3 mb-4">
        <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-slate-800"><p class="text-xs text-slate-500">Total Leads</p><p id="statTotal" class="text-2xl font-bold">0</p></div>
        <div class="bg-rose-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-rose-500"><p class="text-xs text-rose-700 font-semibold">🔥 Hot Leads</p><p id="statHot" class="text-2xl font-bold text-rose-600">0</p></div>
        <div class="bg-sky-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-sky-500"><p class="text-xs text-sky-700 font-semibold">🆕 New Leads</p><p id="statNew" class="text-2xl font-bold text-sky-600">0</p></div>
        <div class="bg-amber-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-amber-500"><p class="text-xs text-amber-700 font-semibold">📍 Site Visits</p><p id="statVisits" class="text-2xl font-bold text-amber-600">0</p></div>
        <div class="bg-emerald-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-emerald-500 col-span-2 sm:col-span-1"><p class="text-xs text-emerald-700 font-semibold">🏆 Booked</p><p id="statBooked" class="text-2xl font-bold text-emerald-600">0</p></div>
      </div>

      <div class="grid grid-cols-1 md:grid-cols-3 gap-4 mb-4">
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center"><h3 class="text-xs font-bold uppercase text-slate-500 mb-2">Lead Temperature</h3><div class="w-44 h-44"><canvas id="tempChart"></canvas></div></div>
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center"><h3 class="text-xs font-bold uppercase text-slate-500 mb-2">Configuration Demand</h3><div class="w-44 h-44"><canvas id="bhkChart"></canvas></div></div>
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center"><h3 class="text-xs font-bold uppercase text-slate-500 mb-2">Budget Distribution</h3><div class="w-44 h-44"><canvas id="budgetChart"></canvas></div></div>
      </div>

      <div class="bg-white p-3.5 rounded-2xl shadow-sm mb-4 flex flex-wrap gap-2">
        <input id="searchInput" oninput="renderLeads()" type="text" placeholder="Search name or phone..." class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm flex-1 min-w-[180px]" />
        <select id="tempFilter" onchange="renderLeads()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm"><option value="ALL">All Temp</option><option value="Hot">🔥 Hot</option><option value="Warm">🌤️ Warm</option><option value="Cold">❄️ Cold</option></select>
        <select id="statusFilter" onchange="renderLeads()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm"><option value="ALL">All Status</option><option value="New Lead">New Lead</option><option value="Contacted">Contacted</option><option value="Site Visit Scheduled">Site Visit Scheduled</option><option value="Site Visit Done">Site Visit Done</option><option value="Booked">Booked</option><option value="Not Interested">Not Interested</option></select>
        <select id="reqFilter" onchange="renderLeads()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm"><option value="ALL">All BHK</option><option value="2 BHK">2 BHK</option><option value="2.5 BHK">2.5 BHK</option><option value="3 BHK">3 BHK</option></select>
        <select id="sourceFilter" onchange="renderLeads()" class="border border-amber-400 bg-amber-50 rounded-xl px-3 py-1.5 text-sm font-semibold"><option value="ALL">All Sources</option><option value="walk">🚶 Walk-in</option><option value="facebook">📘 Facebook</option><option value="instagram">📸 Instagram</option><option value="whatsapp">💬 WhatsApp Bot</option><option value="cp">🤝 CP</option></select>
        <button onclick="exportLeadsCSV()" class="bg-sky-600 text-white font-semibold text-xs px-3 py-1.5 rounded-xl">⬇️ Export CSV</button>
      </div>
      <div id="leadsList" class="grid grid-cols-1 md:grid-cols-2 gap-3.5"></div>
    </div>

    <!-- VIEW 2: SEPARATE CALLING_LIST -->
    <div id="callingView" class="no-print hidden space-y-4">
      <div class="grid grid-cols-3 gap-3">
        <div class="bg-blue-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-blue-600"><p class="text-xs text-blue-700 font-semibold">⏳ Pending Calls</p><p id="clPending" class="text-2xl font-bold text-blue-700">0</p></div>
        <div class="bg-emerald-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-emerald-600"><p class="text-xs text-emerald-700 font-semibold">✅ Called</p><p id="clCalled" class="text-2xl font-bold text-emerald-700">0</p></div>
        <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-slate-800"><p class="text-xs text-slate-500 font-semibold">📋 Total in Queue</p><p id="clTotal" class="text-2xl font-bold text-slate-900">0</p></div>
      </div>

      <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 space-y-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 class="text-sm font-extrabold text-slate-900">📋 Bulk Import to Separate <span class="text-blue-600">Calling_List</span></h2>
            <p class="text-[11px] text-slate-500">Imported contacts stay separate from your main Meta &amp; WhatsApp leads. Paste names and numbers from WhatsApp, Excel, or notes:</p>
          </div>
          <select id="bulkCategory" class="border-2 border-blue-400 bg-blue-50 rounded-xl px-3 py-1.5 text-xs font-bold text-blue-900">
            <option value="Old Leads">🗂️ Old Leads</option>
            <option value="CP Agent">🤝 CP Agent</option>
          </select>
        </div>
        <textarea id="bulkPasteInput" rows="3" placeholder="Example:&#10;Rahul Patil 9822112233&#10;Sneha Kulkarni - 9130445566" class="w-full border border-slate-300 rounded-xl p-3 text-xs focus:ring-2 focus:ring-blue-500 outline-none"></textarea>
        <div class="flex flex-wrap gap-2">
          <button onclick="parseBulkNumbers()" class="bg-slate-900 hover:bg-slate-800 text-amber-400 font-bold text-xs px-4 py-2 rounded-xl">⚡ Parse Numbers</button>
          <button id="saveParsedBtn" onclick="saveParsedToCallingList()" class="hidden bg-blue-600 hover:bg-blue-700 text-white font-bold text-xs px-4 py-2 rounded-xl">✅ Add All to Calling_List</button>
          <span id="parseStatus" class="text-xs font-semibold text-slate-600 self-center"></span>
        </div>
        <div id="parsedPreview" class="hidden max-h-40 overflow-y-auto divide-y divide-slate-100 border rounded-xl p-2 bg-slate-50 text-xs"></div>
      </div>

      <div class="bg-white p-3 rounded-2xl shadow-sm flex flex-wrap gap-2 items-center">
        <input id="clSearch" oninput="renderCallingList()" type="text" placeholder="Search name or phone..." class="border border-slate-300 rounded-xl px-3 py-1.5 text-xs flex-1 min-w-[160px]" />
        <select id="clCatFilter" onchange="renderCallingList()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-xs font-semibold">
          <option value="ALL">All Categories</option><option value="Old Leads">🗂️ Old Leads</option><option value="CP Agent">🤝 CP Agent</option>
        </select>
        <select id="clStatusFilter" onchange="renderCallingList()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-xs font-semibold">
          <option value="Pending">⏳ Pending Only</option><option value="ALL">All Status</option><option value="Interested">🔥 Interested</option><option value="Callback">📅 Callback</option><option value="Not Picked">📵 Not Picked</option><option value="Not Interested">❌ Not Interested</option>
        </select>
      </div>
      <div id="callingListContainer" class="grid grid-cols-1 md:grid-cols-2 gap-3"></div>
    </div>

    <!-- VIEW 3: FLAT INVENTORY -->
    <div id="inventoryView" class="no-print hidden">
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-4">
        <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-slate-800"><p class="text-xs text-slate-500">Total Flats</p><p id="invTotal" class="text-2xl font-bold">48</p></div>
        <div class="bg-emerald-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-emerald-500"><p class="text-xs text-emerald-700 font-semibold">✅ Available</p><p id="invAvail" class="text-2xl font-bold text-emerald-600">0</p></div>
        <div class="bg-amber-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-amber-500"><p class="text-xs text-amber-700 font-semibold">⏳ Hold</p><p id="invHold" class="text-2xl font-bold text-amber-600">0</p></div>
        <div class="bg-rose-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-rose-500"><p class="text-xs text-rose-700 font-semibold">🔒 Booked / Sold</p><p id="invBooked" class="text-2xl font-bold text-rose-600">0</p></div>
      </div>
      <!-- Type-wise Inventory Summary (2 BHK 619, 2 BHK 640, 2.5 BHK 805, 3 BHK 983) -->
      <div class="bg-white p-3.5 rounded-2xl shadow-sm border border-slate-200 mb-4">
        <div class="flex items-center justify-between mb-2.5">
          <h3 class="text-xs font-extrabold uppercase tracking-wider text-[#2B080C]">📊 Type-wise Availability Summary</h3>
          <span class="text-[10px] text-slate-500 font-semibold">Click card to filter</span>
        </div>
        <div id="invTypeSummary" class="grid grid-cols-2 lg:grid-cols-4 gap-2.5"></div>
      </div>
      <div class="bg-white p-3 rounded-2xl shadow-sm mb-4 flex flex-wrap gap-2 items-center justify-between">
        <div class="flex flex-wrap gap-1.5">
          <button onclick="setInvFilter('ALL')" class="inv-f-btn bg-slate-900 text-white text-xs font-bold px-3 py-1.5 rounded-xl">All (48)</button>
          <button onclick="setInvFilter('805')" class="inv-f-btn bg-slate-100 text-slate-800 text-xs font-bold px-3 py-1.5 rounded-xl">2.5 BHK (805)</button>
          <button onclick="setInvFilter('619')" class="inv-f-btn bg-slate-100 text-slate-800 text-xs font-bold px-3 py-1.5 rounded-xl">2 BHK (619)</button>
          <button onclick="setInvFilter('640')" class="inv-f-btn bg-slate-100 text-slate-800 text-xs font-bold px-3 py-1.5 rounded-xl">2 BHK (640)</button>
          <button onclick="setInvFilter('983')" class="inv-f-btn bg-slate-100 text-slate-800 text-xs font-bold px-3 py-1.5 rounded-xl">3 BHK (983)</button>
        </div>
        <select id="invStatusFilter" onchange="renderInventory()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-xs font-semibold">
          <option value="ALL">All Status</option><option value="Available">Available</option><option value="Hold">Hold</option><option value="Booked">Booked</option>
        </select>
      </div>
      <div id="inventoryList" class="space-y-4"></div>
    </div>

    <!-- VIEW 4: OFFICIAL AVISHA FLAT COST SHEET (DITTO PDF DESIGN) -->
    <div id="costsheetView" class="hidden grid grid-cols-1 lg:grid-cols-12 gap-4">
      <div class="no-print lg:col-span-5 bg-white p-5 rounded-2xl shadow-sm border border-slate-200 space-y-3 text-xs h-fit">
        <h2 class="text-base font-extrabold text-[#2B080C] border-b pb-2">💰 Official Flat Cost Sheet</h2>
        <div class="grid grid-cols-2 gap-2.5">
          <div>
            <label class="block font-bold text-slate-600 mb-1">Select Flat (Inventory)</label>
            <select id="csFlatSelect" onchange="onCsFlatChange()" class="w-full border rounded-xl px-2.5 py-2 bg-white font-semibold"><option value="">-- Choose Flat --</option></select>
          </div>
          <div>
            <label class="block font-bold text-slate-600 mb-1">Quick Preset Type</label>
            <select id="csPreset" onchange="applyCsPreset()" class="w-full border border-amber-400 bg-amber-50 rounded-xl px-2.5 py-2 font-bold">
              <option value="">-- Optional Shortcut --</option>
              <option value="101|2.5 BHK|805">2.5 BHK (805 sq.ft)</option>
              <option value="102|2 BHK|619">2 BHK (619 sq.ft)</option>
              <option value="103|2 BHK|640">2 BHK (640 sq.ft)</option>
              <option value="104|3 BHK|983">3 BHK (983 sq.ft)</option>
            </select>
          </div>
        </div>
        <div class="grid grid-cols-2 gap-2.5">
          <div><label class="block font-bold text-slate-600 mb-1">Customer Name</label><input id="csCustName" oninput="calcCostSheet()" type="text" placeholder="e.g. Mr. Rahul Patil" class="w-full border rounded-xl px-2.5 py-2" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Customer WhatsApp</label><input id="csCustPhone" type="tel" placeholder="10-digit mobile" class="w-full border rounded-xl px-2.5 py-2" /></div>
        </div>
        <div class="grid grid-cols-3 gap-2.5">
          <div><label class="block font-bold text-slate-600 mb-1">Flat No.</label><input id="csFlatNo" oninput="calcCostSheet()" type="text" value="103" class="w-full border rounded-xl px-2.5 py-2 font-bold" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Type</label><input id="csConfig" oninput="calcCostSheet()" type="text" value="2 BHK" class="w-full border rounded-xl px-2.5 py-2" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Carpet (sq.ft)</label><input id="csCarpet" oninput="calcCostSheet()" type="number" value="640" class="w-full border rounded-xl px-2.5 py-2 font-bold" /></div>
        </div>
        <div class="grid grid-cols-3 gap-2.5">
          <div><label class="block font-bold text-slate-600 mb-1">Rate (₹/sq.ft)</label><input id="csRate" oninput="calcCostSheet()" type="number" value="11475" class="w-full border border-emerald-400 bg-emerald-50/40 rounded-xl px-2.5 py-2 font-bold" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Floor Rise (₹)</label><input id="csFloorRise" oninput="calcCostSheet()" type="number" value="0" class="w-full border rounded-xl px-2.5 py-2" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Legal (₹)</label><input id="csLegal" oninput="calcCostSheet()" type="number" value="15000" class="w-full border rounded-xl px-2.5 py-2" /></div>
        </div>
        <div class="grid grid-cols-3 gap-2.5">
          <div><label class="block font-bold text-slate-600 mb-1">Stamp Duty (%)</label><input id="csStampPct" oninput="calcCostSheet()" type="number" value="7" step="0.5" class="w-full border rounded-xl px-2.5 py-2" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Reg. Charges (₹)</label><input id="csReg" oninput="calcCostSheet()" type="number" value="30000" class="w-full border rounded-xl px-2.5 py-2" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">GST (%)</label><input id="csGstPct" oninput="calcCostSheet()" type="number" value="5" step="0.5" class="w-full border rounded-xl px-2.5 py-2" /></div>
        </div>
        <!-- Easy Negotiation / Discount Box -->
        <div class="bg-amber-50 border border-amber-300 rounded-xl p-2.5 space-y-2">
          <p class="text-[11px] font-extrabold text-[#2B080C]">🎯 Easy Discount / Final Price (Negotiation)</p>
          <div class="grid grid-cols-2 gap-2.5">
            <div>
              <label class="block text-[10px] font-bold text-slate-700 mb-1">Discount on Agreement (₹)</label>
              <input id="csDiscount" oninput="onCsDiscountInput()" type="number" value="0" placeholder="e.g. 200000" class="w-full border border-amber-400 bg-white rounded-xl px-2.5 py-1.5 font-bold text-rose-700" />
            </div>
            <div>
              <label class="block text-[10px] font-bold text-slate-700 mb-1">OR Final Total With Tax (₹)</label>
              <input id="csTargetTotal" oninput="onCsTargetTotalInput()" type="number" placeholder="e.g. 7800000" class="w-full border border-emerald-500 bg-white rounded-xl px-2.5 py-1.5 font-bold text-emerald-800" />
            </div>
          </div>
          <p class="text-[10px] text-slate-600">Enter a discount amount (e.g., <strong>200000</strong>) in the left box to deduct from Agreement Value, or enter a final all-inclusive price (e.g., <strong>7800000</strong>) in the right box — Agreement Value and taxes will adjust automatically.</p>
        </div>
        <div class="flex flex-wrap gap-2 pt-2 border-t">
          <button onclick="sendCostSheetWhatsApp()" class="flex-1 bg-emerald-600 hover:bg-emerald-700 text-white font-bold py-2.5 px-3 rounded-xl">💬 Send on WhatsApp</button>
          <button onclick="copyCostSheetText()" class="bg-slate-200 hover:bg-slate-300 text-slate-900 font-bold py-2.5 px-3 rounded-xl">📋 Copy</button>
          <button onclick="printSection('costsheet')" class="bg-[#2B080C] hover:bg-[#400F14] text-[#F4E9D8] font-bold py-2.5 px-3 rounded-xl">🖨️ Print / PDF</button>
        </div>
      </div>

      <!-- Printable Official Cost Sheet matching Avisha Cost Sheet PDF -->
      <div id="costSheetPrintArea" class="lg:col-span-7 bg-[#FCF9F4] rounded-xl shadow-md border-2 border-[#2B080C] overflow-hidden">
        <!-- Deep Maroon Header Banner with Exact Avisha & WER1 Logos -->
        <div class="bg-[#2B080C] text-white px-5 py-3.5 flex items-center justify-between border-b-2 border-[#C89B3C]">
          <img src="/assets/avisha-logo.png" class="h-11 object-contain" />
          <div class="text-center px-2">
            <h3 class="text-lg sm:text-xl font-extrabold tracking-widest text-white">FLAT COST SHEET</h3>
            <p class="text-[9px] font-semibold tracking-wider text-[#F4E9D8] uppercase mt-0.5">AVISHA – WER1 GROUP | CHINCHWAD, PUNE – 411033</p>
          </div>
          <img src="/assets/wer1-logo.png" class="h-10 object-contain" />
        </div>
        <!-- Sub-bar -->
        <div class="bg-[#F4E9D8] text-[#2B080C] px-4 py-1.5 flex justify-between items-center text-[10px] font-extrabold border-b border-[#B59B82]">
          <span>PROJECT BY: SHREENATH BHAVANA DEVELOPERS</span>
          <span>ENQUIRY: 9130109252 / 8975462525</span>
        </div>

        <div class="p-4 space-y-3">
          <div class="bg-white border border-[#D9CCB9] rounded-lg px-3 py-1.5 flex flex-wrap justify-between text-[11px] text-[#2B080C]">
            <span><strong>Client Name:</strong> <span id="outClient">Valued Customer</span></span>
            <span><strong>Unit / Flat No.:</strong> <span id="outFlat" class="font-extrabold">103</span></span>
            <span><strong>Date:</strong> <span id="outCsDate"></span></span>
          </div>

          <!-- FLAT-WISE COST DETAILS -->
          <div>
            <div class="bg-[#400F14] text-[#F4E9D8] text-[10px] font-extrabold uppercase tracking-wider px-3 py-1 rounded-t">FLAT-WISE COST DETAILS</div>
            <div class="overflow-x-auto">
              <table class="w-full text-[10px] border border-[#B59B82] border-collapse bg-white">
                <thead class="bg-[#2B080C] text-[#F4E9D8]">
                  <tr>
                    <th class="border border-[#5c2b30] p-1.5 text-left">FLAT NO.</th>
                    <th class="border border-[#5c2b30] p-1.5 text-left">TYPE</th>
                    <th class="border border-[#5c2b30] p-1.5 text-right">CARPET<br/>(SQ.FT.)</th>
                    <th class="border border-[#5c2b30] p-1.5 text-right">AGREEMENT<br/>VALUE (₹)</th>
                    <th class="border border-[#5c2b30] p-1.5 text-right">STAMP DUTY<br/><span id="outStampLbl">7</span>% (₹)</th>
                    <th class="border border-[#5c2b30] p-1.5 text-right">REG.<br/>CHARGES (₹)</th>
                    <th class="border border-[#5c2b30] p-1.5 text-right">GST<br/><span id="outGstLbl">5</span>% (₹)</th>
                    <th class="border border-[#5c2b30] p-1.5 text-right">LEGAL<br/>(₹)</th>
                    <th class="border border-[#5c2b30] p-1.5 text-right bg-[#C89B3C] text-[#2B080C]">TOTAL COST<br/>(₹)</th>
                  </tr>
                </thead>
                <tbody>
                  <tr class="font-bold text-[#2B080C] bg-[#FCF9F4]">
                    <td id="tblFlat" class="border border-[#D9CCB9] p-2">103</td>
                    <td id="tblType" class="border border-[#D9CCB9] p-2">2 BHK</td>
                    <td id="tblCarpet" class="border border-[#D9CCB9] p-2 text-right">640</td>
                    <td id="tblAgVal" class="border border-[#D9CCB9] p-2 text-right">73,44,000</td>
                    <td id="tblStamp" class="border border-[#D9CCB9] p-2 text-right">5,14,080</td>
                    <td id="tblReg" class="border border-[#D9CCB9] p-2 text-right">30,000</td>
                    <td id="tblGst" class="border border-[#D9CCB9] p-2 text-right">3,67,200</td>
                    <td id="tblLegal" class="border border-[#D9CCB9] p-2 text-right">15,000</td>
                    <td id="tblTotal" class="border border-[#D9CCB9] p-2 text-right bg-[#F4E9D8] text-[#2B080C] font-extrabold">82,70,280</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <!-- STAGE-WISE CONSTRUCTION LINKED PAYMENT PLAN -->
          <div>
            <div class="bg-[#400F14] text-[#F4E9D8] text-[10px] font-extrabold uppercase tracking-wider px-3 py-1 rounded-t">STAGE-WISE CONSTRUCTION LINKED PAYMENT PLAN</div>
            <table class="w-full text-[10px] border border-[#B59B82] border-collapse bg-white">
              <thead class="bg-[#F4E9D8] text-[#2B080C]">
                <tr>
                  <th class="border border-[#D9CCB9] p-1 text-center w-9">NO.</th>
                  <th class="border border-[#D9CCB9] p-1 text-left">PAYMENT MILESTONE</th>
                  <th class="border border-[#D9CCB9] p-1 text-center w-16">PERCENTAGE</th>
                  <th class="border border-[#D9CCB9] p-1 text-right w-24">AMOUNT (₹)</th>
                </tr>
              </thead>
              <tbody id="csScheduleBody"></tbody>
            </table>
          </div>

          <!-- TERMS & CONDITIONS -->
          <div class="bg-[#F4E9D8]/60 border border-[#D9CCB9] rounded-lg p-2.5 text-[9.5px] text-[#2B080C] space-y-0.5 leading-snug">
            <p class="font-extrabold uppercase text-[#400F14] mb-1">TERMS &amp; CONDITIONS / NOTES</p>
            <p>1. Booking Amount: ₹1,00,000/- at the time of booking.</p>
            <p>2. Government charges &amp; taxes are subject to change and applicable as per Government notifications at the time of registration.</p>
            <p>3. TDS 1% on agreement value (applicable to agreement value ₹50 lakh &amp; above) to be paid by customer after agreement.</p>
            <p>4. Agreement should be done within 30 days from the date of booking.</p>
            <p>5. Booking amount &amp; all payments strictly in favour of <strong>"SHREENATH BHAVANA DEVELOPERS"</strong>.</p>
            <p>6. In case of booking cancellation, administration charges will be ₹25,000/-.</p>
            <p>7. Maintenance Charges: Rs. 3/- per sq.ft. + GST for 24 months.</p>
            <p>8. Bank Facility Approved By: <strong>HDFC, AXIS, ICICI, SBI</strong>.</p>
            <p>9. Contact Details: 9130109252 / 8975462525 | Email: enquiry@wer1group.in | Web: wer1group.in.</p>
          </div>

          <!-- Site Address + Exact MahaRERA QR Box -->
          <div class="bg-white border border-[#D9CCB9] rounded-lg p-2.5 flex items-center justify-between gap-3 text-[9.5px] text-[#2B080C]">
            <div>
              <p class="font-extrabold text-[#400F14] uppercase">Site Address</p>
              <p class="font-bold">Avisha - WER1 Group</p>
              <p>Survey No. 269/1, CTS No. 4440 &amp; 4441, Plot No. 49 &amp; 50, Bhoir Colony, Chinchwad, Pune, Haveli, Maharashtra - 411033</p>
              <p class="text-slate-600">Web: wer1group.in | Email: enquiry@wer1group.in</p>
            </div>
            <div class="flex items-center gap-2 shrink-0 border-l border-[#D9CCB9] pl-3">
              <img src="/assets/rera-qr.png" class="w-12 h-12 object-contain border border-slate-200 p-0.5 bg-white" />
              <div class="text-left">
                <p class="font-bold text-[#400F14]">MahaRERA Reg. No.</p>
                <p class="font-extrabold text-[10px]">PR1260002602876</p>
                <p class="text-[8.5px] text-slate-500">maharera.mahaonline.gov.in</p>
              </div>
            </div>
          </div>

          <!-- Signatures -->
          <div class="grid grid-cols-2 gap-8 pt-6 text-[10px] font-bold text-[#2B080C] text-center">
            <div class="border-t border-[#400F14] pt-1">Customer Name &amp; Signature</div>
            <div class="border-t border-[#400F14] pt-1">Sales Executive / Authorised Signatory</div>
          </div>
        </div>

        <!-- Bottom Maroon Strip -->
        <div class="bg-[#2B080C] text-[#F4E9D8] px-4 py-1.5 flex justify-between text-[9.5px] font-semibold">
          <span>MahaRERA: PR1260002602876</span>
          <span>Call / WhatsApp: 9130109252 / 8975462525</span>
        </div>
      </div>
    </div>

    <!-- VIEW 5: OFFICIAL PAYMENT RECEIPT (DITTO PDF DESIGN — CUSTOMER COPY + OFFICE COPY) -->
    <div id="receiptView" class="hidden grid grid-cols-1 lg:grid-cols-12 gap-4">
      <div class="no-print lg:col-span-5 bg-white p-5 rounded-2xl shadow-sm border border-slate-200 space-y-3 text-xs h-fit">
        <h2 class="text-base font-extrabold text-[#230B06] border-b pb-2">🧾 Payment Receipt Generator</h2>
        <div class="grid grid-cols-2 gap-2.5">
          <div><label class="block font-bold text-slate-600 mb-1">Receipt No.</label><input id="rcNo" oninput="renderReceipt()" type="text" value="AVS-2026-001" class="w-full border rounded-xl px-2.5 py-2 font-bold" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Date</label><input id="rcDate" oninput="renderReceipt()" type="date" class="w-full border rounded-xl px-2.5 py-2" /></div>
        </div>
        <div class="grid grid-cols-2 gap-2.5">
          <div>
            <label class="block font-bold text-slate-600 mb-1">Select Flat (Auto-fill)</label>
            <select id="rcFlatSelect" onchange="onRcFlatChange()" class="w-full border rounded-xl px-2.5 py-2 bg-white font-semibold"><option value="">-- Choose Flat --</option></select>
          </div>
          <div><label class="block font-bold text-slate-600 mb-1">Unit / Flat No.</label><input id="rcFlatNo" oninput="renderReceipt()" type="text" placeholder="e.g. 103" class="w-full border rounded-xl px-2.5 py-2 font-bold" /></div>
        </div>
        <div class="grid grid-cols-2 gap-2.5">
          <div><label class="block font-bold text-slate-600 mb-1">Type / Config</label><input id="rcConfig" oninput="renderReceipt()" type="text" value="2 BHK (640 sq.ft)" class="w-full border rounded-xl px-2.5 py-2" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Mobile Number</label><input id="rcPhone" oninput="renderReceipt()" type="tel" placeholder="10-digit mobile" class="w-full border rounded-xl px-2.5 py-2" /></div>
        </div>
        <div><label class="block font-bold text-slate-600 mb-1">Received With Thanks From (Mr. / Mrs. / Ms.)</label><input id="rcName" oninput="renderReceipt()" type="text" placeholder="Customer Full Name" class="w-full border rounded-xl px-2.5 py-2 font-semibold" /></div>
        <div class="grid grid-cols-2 gap-2.5">
          <div><label class="block font-bold text-slate-600 mb-1">Amount Received (₹)</label><input id="rcAmount" oninput="renderReceipt()" type="number" value="100000" class="w-full border border-emerald-400 bg-emerald-50/40 rounded-xl px-2.5 py-2 font-extrabold" /></div>
          <div>
            <label class="block font-bold text-slate-600 mb-1">Payment Mode</label>
            <select id="rcMode" onchange="renderReceipt()" class="w-full border rounded-xl px-2.5 py-2 bg-white font-bold">
              <option value="Cheque">Cheque</option>
              <option value="DD">DD</option>
              <option value="NEFT/RTGS">NEFT/RTGS</option>
              <option value="UPI">UPI</option>
            </select>
          </div>
        </div>
        <div class="grid grid-cols-2 gap-2.5">
          <div><label class="block font-bold text-slate-600 mb-1">Cheque / UTR No. &amp; Date</label><input id="rcRef" oninput="renderReceipt()" type="text" placeholder="e.g. CHQ 452109 / 19-Dec-2026" class="w-full border rounded-xl px-2.5 py-2" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Bank &amp; Branch</label><input id="rcBank" oninput="renderReceipt()" type="text" placeholder="e.g. HDFC Bank, Chinchwad" class="w-full border rounded-xl px-2.5 py-2" /></div>
        </div>
        <div>
          <label class="block font-bold text-slate-600 mb-1">Towards / Payment Milestone</label>
          <select id="rcMilestone" onchange="renderReceipt()" class="w-full border rounded-xl px-2.5 py-2 bg-white">
            <option value="Booking Amount (10%)">Booking Amount (10%)</option>
            <option value="Execution & Registration of Agreement for Sale (20%)">Execution &amp; Registration of Agreement for Sale (20%)</option>
            <option value="Completion of Basement & Plinth (10%)">Completion of Basement &amp; Plinth (10%)</option>
            <option value="Completion of 3rd Floor Slab (10%)">Completion of 3rd Floor Slab (10%)</option>
            <option value="Completion of 6th Floor Slab (10%)">Completion of 6th Floor Slab (10%)</option>
            <option value="Completion of 9th Floor Slab (10%)">Completion of 9th Floor Slab (10%)</option>
            <option value="Completion of 12th Floor Slab (10%)">Completion of 12th Floor Slab (10%)</option>
            <option value="Completion of Brick work & Plaster work (5%)">Completion of Brick work &amp; Plaster work (5%)</option>
            <option value="Completion of Tiles work (5%)">Completion of Tiles work (5%)</option>
            <option value="Completion of Sanitary, Lifts, Plumbing work (5%)">Completion of Sanitary, Lifts, Plumbing work (5%)</option>
            <option value="At the time of Possession (5%)">At the time of Possession (5%)</option>
            <option value="Token / Part Booking Amount">Token / Part Booking Amount</option>
          </select>
        </div>
        <div class="flex flex-wrap gap-2 pt-2 border-t">
          <button onclick="sendReceiptWhatsApp()" class="flex-1 bg-emerald-600 hover:bg-emerald-700 text-white font-bold py-2.5 px-3 rounded-xl">💬 Send Receipt on WhatsApp</button>
          <button onclick="printSection('receipt')" class="bg-[#230B06] hover:bg-[#400F14] text-[#F4E9D8] font-bold py-2.5 px-3 rounded-xl">🖨️ Print Customer + Office Copy</button>
        </div>
      </div>

      <!-- Printable Dual Receipt Area matching Avisha_Payment_Receipt.pdf -->
      <div id="receiptPrintArea" class="lg:col-span-7 bg-white p-3.5 rounded-xl shadow-md border border-slate-300 space-y-2.5">
        <div id="rcCustomerCopy"></div>
        <div class="border-t-2 border-dashed border-[#8A7466] my-1.5 relative text-center">
          <span class="bg-white px-3 text-[9px] font-extrabold text-[#230B06] uppercase tracking-widest -top-2 relative">✂ CUT HERE - OFFICE COPY BELOW</span>
        </div>
        <div id="rcOfficeCopy"></div>
      </div>
    </div>

    <!-- VIEW 5B: OFFICIAL LETTERS (WELCOME, ALLOTMENT, DEMAND) -->
    <div id="lettersView" class="hidden grid grid-cols-1 lg:grid-cols-12 gap-4">
      <div class="no-print lg:col-span-5 bg-white p-5 rounded-2xl shadow-sm border border-slate-200 space-y-3 text-xs h-fit">
        <h2 class="text-base font-extrabold text-[#2B080C] border-b pb-2">📄 Official Letters Generator</h2>
        <div class="grid grid-cols-3 gap-1.5 bg-slate-100 p-1 rounded-xl">
          <button id="ltBtnWelcome" onclick="setLetterType('welcome')" class="lt-type-btn bg-[#2B080C] text-[#F4E9D8] font-bold py-2 px-2 rounded-lg text-[11px]">Welcome</button>
          <button id="ltBtnAllotment" onclick="setLetterType('allotment')" class="lt-type-btn text-slate-700 font-bold py-2 px-2 rounded-lg text-[11px]">Allotment</button>
          <button id="ltBtnDemand" onclick="setLetterType('demand')" class="lt-type-btn text-slate-700 font-bold py-2 px-2 rounded-lg text-[11px]">Demand</button>
        </div>
        <div class="grid grid-cols-2 gap-2.5">
          <div>
            <label class="block font-bold text-slate-600 mb-1">Select Flat (Auto-fill)</label>
            <select id="ltFlatSelect" onchange="onLtFlatChange()" class="w-full border rounded-xl px-2.5 py-2 bg-white font-semibold"><option value="">-- Choose Flat --</option></select>
          </div>
          <div><label class="block font-bold text-slate-600 mb-1">Date</label><input id="ltDate" oninput="renderLetter()" type="date" class="w-full border rounded-xl px-2.5 py-2" /></div>
        </div>
        <div class="grid grid-cols-2 gap-2.5">
          <div><label class="block font-bold text-slate-600 mb-1">Reference No.</label><input id="ltRefNo" oninput="renderLetter()" type="text" value="AVS/WL/2026/001" class="w-full border rounded-xl px-2.5 py-2 font-bold" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Mobile Number</label><input id="ltPhone" oninput="renderLetter()" type="tel" placeholder="10-digit mobile" class="w-full border rounded-xl px-2.5 py-2" /></div>
        </div>
        <div><label class="block font-bold text-slate-600 mb-1">Customer Full Name (Mr. / Mrs. / Ms.)</label><input id="ltName" oninput="renderLetter()" type="text" placeholder="e.g. Mr. Rahul Patil" class="w-full border rounded-xl px-2.5 py-2 font-semibold" /></div>
        <div><label class="block font-bold text-slate-600 mb-1">Customer Address</label><input id="ltAddress" oninput="renderLetter()" type="text" placeholder="e.g. Chinchwad, Pune - 411033" class="w-full border rounded-xl px-2.5 py-2" /></div>
        <div class="grid grid-cols-3 gap-2.5">
          <div><label class="block font-bold text-slate-600 mb-1">Flat No.</label><input id="ltFlatNo" oninput="renderLetter()" type="text" value="103" class="w-full border rounded-xl px-2.5 py-2 font-bold" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Floor</label><input id="ltFloor" oninput="renderLetter()" type="text" value="1st Floor" class="w-full border rounded-xl px-2.5 py-2" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Carpet (sq.ft)</label><input id="ltCarpet" oninput="renderLetter()" type="number" value="640" class="w-full border rounded-xl px-2.5 py-2 font-bold" /></div>
        </div>
        <div class="grid grid-cols-2 gap-2.5">
          <div><label class="block font-bold text-slate-600 mb-1">Configuration / Type</label><input id="ltConfig" oninput="renderLetter()" type="text" value="2 BHK" class="w-full border rounded-xl px-2.5 py-2" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Agreement Value (₹)</label><input id="ltAgVal" oninput="renderLetter()" type="number" value="7344000" class="w-full border border-emerald-400 bg-emerald-50/40 rounded-xl px-2.5 py-2 font-bold" /></div>
        </div>
        <div id="ltBookingFields" class="grid grid-cols-2 gap-2.5">
          <div><label class="block font-bold text-slate-600 mb-1">Booking Amount Paid (₹)</label><input id="ltPaidAmt" oninput="renderLetter()" type="number" value="100000" class="w-full border rounded-xl px-2.5 py-2 font-bold" /></div>
          <div><label class="block font-bold text-slate-600 mb-1">Receipt / Payment Ref.</label><input id="ltPayRef" oninput="renderLetter()" type="text" placeholder="e.g. AVS-2026-001" class="w-full border rounded-xl px-2.5 py-2" /></div>
        </div>
        <div id="ltDemandFields" class="hidden bg-amber-50 border border-amber-300 rounded-xl p-3 space-y-2.5">
          <p class="text-[11px] font-extrabold text-[#2B080C]">💰 Demand Stage Details</p>
          <div>
            <label class="block font-bold text-slate-700 mb-1">Completed Milestone / Stage</label>
            <select id="ltMilestone" onchange="onLtMilestoneChange()" class="w-full border rounded-xl px-2.5 py-2 bg-white font-semibold">
              <option value="10">1. At the time of Booking (10%)</option>
              <option value="20">2. On Execution &amp; Registration of Agreement (20%)</option>
              <option value="10">3. Completion of Basement &amp; Plinth (10%)</option>
              <option value="10">4. Completion of 3rd Floor Slab (10%)</option>
              <option value="10">5. Completion of 6th Floor Slab (10%)</option>
              <option value="10">6. Completion of 9th Floor Slab (10%)</option>
              <option value="10">7. Completion of 12th Floor Slab (10%)</option>
              <option value="5">8. Completion of Brick work &amp; Plaster work (5%)</option>
              <option value="5">9. Completion of Tiles work (5%)</option>
              <option value="5">10. Completion of Sanitary, Lifts, Plumbing work (5%)</option>
              <option value="5">11. At the time of Possession (5%)</option>
            </select>
          </div>
          <div class="grid grid-cols-3 gap-2">
            <div><label class="block text-[10px] font-bold text-slate-700 mb-1">Stage %</label><input id="ltStagePct" oninput="renderLetter()" type="number" value="10" step="0.5" class="w-full border rounded-xl px-2 py-1.5 font-bold bg-white" /></div>
            <div><label class="block text-[10px] font-bold text-slate-700 mb-1">GST %</label><input id="ltGstPct" oninput="renderLetter()" type="number" value="5" step="0.5" class="w-full border rounded-xl px-2 py-1.5 font-bold bg-white" /></div>
            <div><label class="block text-[10px] font-bold text-slate-700 mb-1">Due Date</label><input id="ltDueDate" oninput="renderLetter()" type="date" class="w-full border rounded-xl px-2 py-1.5 bg-white" /></div>
          </div>
        </div>
        <div class="flex flex-wrap gap-2 pt-2 border-t">
          <button onclick="sendLetterWhatsApp()" class="flex-1 bg-emerald-600 hover:bg-emerald-700 text-white font-bold py-2.5 px-3 rounded-xl">💬 Send on WhatsApp</button>
          <button onclick="printSection('letter')" class="bg-[#2B080C] hover:bg-[#400F14] text-[#F4E9D8] font-bold py-2.5 px-3 rounded-xl">🖨️ Print / PDF</button>
        </div>
      </div>

      <!-- Printable Official Letter Preview -->
      <div id="letterPrintArea" class="lg:col-span-7 bg-[#FCF9F4] rounded-xl shadow-md border-2 border-[#2B080C] overflow-hidden">
        <div id="ltBrandBanner" class="bg-[#2B080C] text-white px-5 py-3.5 flex items-center justify-between border-b-2 border-[#C89B3C]">
          <img src="/assets/avisha-logo.png" class="h-11 object-contain" />
          <div class="text-center px-2">
            <h3 id="ltBannerTitle" class="text-lg font-extrabold tracking-widest text-white">WELCOME LETTER</h3>
            <p class="text-[9px] font-semibold tracking-wider text-[#F4E9D8] uppercase mt-0.5">AVISHA – WER1 GROUP | CHINCHWAD, PUNE – 411033</p>
          </div>
          <img src="/assets/wer1-logo.png" class="h-10 object-contain" />
        </div>
        <div id="ltGovtHeader" class="hidden bg-white text-[#2B080C] px-6 py-4 border-b-2 border-[#2B080C] text-center">
          <p class="text-xs font-extrabold tracking-widest uppercase">SHREENATH BHAVANA DEVELOPERS (WER1 GROUP)</p>
          <h3 id="ltGovtTitle" class="text-lg font-extrabold tracking-wider uppercase mt-0.5">ALLOTMENT LETTER</h3>
          <p class="text-[10px] text-slate-600 mt-0.5">Survey No. 269/1, Bhoir Colony, Chinchwad, Pune - 411033 | MahaRERA: PR1260002602876</p>
        </div>
        <div class="bg-[#F4E9D8] text-[#2B080C] px-4 py-1.5 flex justify-between items-center text-[10px] font-extrabold border-b border-[#B59B82]">
          <span>PROJECT BY: SHREENATH BHAVANA DEVELOPERS</span>
          <span>ENQUIRY: 9130109252 / 8975462525</span>
        </div>
        <div id="ltBodyContent" class="p-6 text-[11.5px] leading-relaxed text-[#2B080C] bg-white space-y-3 min-h-[520px]"></div>
        <div class="bg-[#2B080C] text-[#F4E9D8] px-4 py-1.5 flex justify-between text-[9.5px] font-semibold">
          <span>MahaRERA: PR1260002602876</span>
          <span>Survey No. 269/1, Bhoir Colony, Chinchwad, Pune - 411033</span>
        </div>
      </div>
    </div>

    <!-- VIEW 5C: FLAT SALES -->
    <div id="salesView" class="no-print hidden space-y-4">
      <div class="grid grid-cols-2 sm:grid-cols-3 gap-3">
        <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-slate-800"><p class="text-xs text-slate-500">Total Booked Flats</p><p id="slTotal" class="text-2xl font-bold">0</p></div>
        <div class="bg-emerald-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-emerald-500"><p class="text-xs text-emerald-700 font-semibold">💰 Total Received</p><p id="slReceived" class="text-xl font-bold text-emerald-700">₹0</p></div>
        <div class="bg-rose-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-rose-500 col-span-2 sm:col-span-1"><p class="text-xs text-rose-700 font-semibold">⏳ Total Balance</p><p id="slBalance" class="text-xl font-bold text-rose-600">₹0</p></div>
      </div>

      <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 space-y-3 text-xs">
        <h2 class="text-sm font-extrabold text-[#2B080C]">🏠 Add Flat Sale Record</h2>
        <div class="grid grid-cols-1 sm:grid-cols-5 gap-2.5">
          <select id="slFlatSelect" onchange="onSaleFlatSelect()" class="border border-amber-400 bg-amber-50 rounded-xl px-2.5 py-2 font-bold"><option value="">-- Choose Flat --</option></select>
          <input id="slFlatNo" oninput="onSaleFlatAutoFill()" type="text" placeholder="Flat No (e.g. 103)" class="border rounded-xl px-2.5 py-2 font-bold" />
          <input id="slBuyer" type="text" placeholder="Buyer Name" class="border rounded-xl px-2.5 py-2" />
          <input id="slPhone" type="tel" placeholder="Mobile (10 digits)" class="border rounded-xl px-2.5 py-2" />
          <input id="slConfig" type="text" placeholder="Config (e.g. 2 BHK)" class="border rounded-xl px-2.5 py-2" />
        </div>
        <div class="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
          <input id="slAgVal" type="number" placeholder="Agreement Value (₹)" class="border rounded-xl px-2.5 py-2 font-bold" />
          <input id="slRecAmt" type="number" placeholder="Received Amt (₹)" class="border rounded-xl px-2.5 py-2" />
          <select id="slStatus" class="border rounded-xl px-2.5 py-2 bg-white font-semibold"><option>Booked</option><option>Registered</option><option>Cancelled</option></select>
          <button onclick="saveFlatSale()" class="bg-[#2B080C] text-[#F4E9D8] font-bold py-2 px-3 rounded-xl">+ Save Sale</button>
        </div>
      </div>

      <div class="bg-white p-3 rounded-2xl shadow-sm border border-slate-200 overflow-x-auto">
        <div id="salesTableBox" class="text-xs">Loading...</div>
      </div>
    </div>

    <!-- VIEW 5D: DEMAND TRACKER (OPTION B: STAGE TRIGGER + DUE DATE) -->
    <div id="demandsView" class="no-print hidden space-y-4">
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-3">
        <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-slate-800"><p class="text-xs text-slate-500">Total Demands</p><p id="dmTotal" class="text-2xl font-bold">0</p></div>
        <div class="bg-rose-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-rose-500"><p class="text-xs text-rose-700 font-semibold">🔴 Overdue</p><p id="dmOverdue" class="text-2xl font-bold text-rose-600">0</p></div>
        <div class="bg-amber-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-amber-500"><p class="text-xs text-amber-700 font-semibold">🟡 Pending / Due Soon</p><p id="dmPending" class="text-2xl font-bold text-amber-600">0</p></div>
        <div class="bg-emerald-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-emerald-500"><p class="text-xs text-emerald-700 font-semibold">🟢 Paid</p><p id="dmPaid" class="text-2xl font-bold text-emerald-600">0</p></div>
      </div>

      <div class="bg-amber-50 p-4 rounded-2xl shadow-sm border-2 border-[#C89B3C] space-y-3 text-xs">
        <h2 class="text-sm font-extrabold text-[#2B080C]">⚡ Trigger Stage Demand (For All Booked Flats)</h2>
        <div class="grid grid-cols-1 sm:grid-cols-4 gap-2.5">
          <select id="dmStage" onchange="onDmStageChange()" class="border rounded-xl px-2.5 py-2 bg-white font-bold">
            <option value="At the time of Booking|10">Booking (10%)</option>
            <option value="On Execution & Registration of Agreement|20">Agreement Reg. (20%)</option>
            <option value="Completion of Basement & Plinth|10">Basement &amp; Plinth (10%)</option>
            <option value="Completion of 3rd floor Slab|10">3rd Floor Slab (10%)</option>
            <option value="Completion of 6th floor Slab|10">6th Floor Slab (10%)</option>
            <option value="Completion of 9th floor Slab|10">9th Floor Slab (10%)</option>
            <option value="Completion of 12th floor Slab|10">12th Floor Slab (10%)</option>
            <option value="Completion of Brick work & Plaster work|5">Brickwork &amp; Plaster (5%)</option>
            <option value="Completion of Tiles work|5">Tiles Work (5%)</option>
            <option value="Completion of Sanitary, Lifts, Plumbing work|5">Sanitary/Lifts/Plumbing (5%)</option>
            <option value="At the time of Possession|5">Possession (5%)</option>
          </select>
          <input id="dmPct" type="number" value="10" step="0.5" placeholder="Stage %" class="border rounded-xl px-2.5 py-2 bg-white font-bold" />
          <input id="dmDueDate" type="date" class="border rounded-xl px-2.5 py-2 bg-white font-bold" />
          <button onclick="triggerStageDemand()" class="bg-[#2B080C] hover:bg-[#400F14] text-[#F4E9D8] font-extrabold py-2 px-3 rounded-xl">🚀 Trigger Demand</button>
        </div>
        <p class="text-[10.5px] text-slate-600">Already triggered flats for the same stage will be skipped automatically (duplicate protection).</p>
      </div>

      <div class="bg-white p-3 rounded-2xl shadow-sm border border-slate-200 overflow-x-auto">
        <div id="demandsTableBox" class="text-xs">Loading...</div>
      </div>
    </div>

    <!-- VIEW 6: LIVE WHATSAPP CHAT INBOX -->
    <div id="chatView" class="no-print hidden bg-white rounded-2xl shadow-md border border-slate-200 overflow-hidden grid grid-cols-1 md:grid-cols-3 min-h-[72vh]">
      <div class="border-r border-slate-200 flex flex-col bg-slate-50">
        <div class="p-3 bg-emerald-800 text-white font-semibold text-sm flex justify-between items-center"><span>WhatsApp Chats</span><button onclick="loadChats()" class="text-xs bg-emerald-700 px-2 py-1 rounded">Sync</button></div>
        <div id="chatContacts" class="divide-y divide-slate-200 overflow-y-auto max-h-[65vh]"></div>
      </div>
      <div class="md:col-span-2 flex flex-col bg-[#efeae2]">
        <div class="p-3 bg-emerald-900 text-white flex justify-between items-center">
          <div><p id="activeChatName" class="font-bold text-sm">Select a customer chat</p><p id="activeChatPhone" class="text-[11px] text-emerald-200">Live WhatsApp Cloud Inbox</p></div>
          <button id="botToggleBtn" onclick="toggleBotForActive()" class="hidden text-xs font-semibold px-3 py-1.5 rounded-lg bg-amber-500 text-slate-950">Bot: Active</button>
        </div>
        <div id="chatMessages" class="flex-1 p-4 space-y-2.5 overflow-y-auto max-h-[50vh]"><p class="text-center text-xs text-slate-500 mt-10">Select a customer from the left list to view messages.</p></div>
        <div class="px-2.5 py-2 bg-slate-200/80 border-t flex gap-1.5 overflow-x-auto">
          <button onclick="sendQuickBrochure()" class="shrink-0 bg-emerald-700 text-white text-[11px] font-bold px-2.5 py-1.5 rounded-full">📄 Send Brochure</button>
          <button onclick="sendQuickText('location')" class="shrink-0 bg-white border text-[11px] font-semibold px-2.5 py-1.5 rounded-full">📍 Location</button>
          <button onclick="sendQuickText('plans')" class="shrink-0 bg-white border text-[11px] font-semibold px-2.5 py-1.5 rounded-full">📐 Floor Plans</button>
          <button onclick="sendQuickText('visit')" class="shrink-0 bg-white border text-[11px] font-semibold px-2.5 py-1.5 rounded-full">📅 Ask Visit</button>
        </div>
        <div class="p-2.5 bg-slate-100 border-t flex items-center gap-2">
          <label class="cursor-pointer bg-slate-200 px-3 py-2 rounded-full text-base font-bold">📎<input id="chatFileInput" type="file" accept=".pdf,image/*,.doc,.docx,.xls,.xlsx" class="hidden" onchange="sendChatMedia(this)" /></label>
          <input id="chatReplyInput" onkeydown="if(event.key==='Enter') sendChatReply()" type="text" placeholder="Type message..." class="flex-1 rounded-full border px-4 py-2 text-sm" />
          <button onclick="sendChatReply()" class="bg-emerald-600 text-white font-semibold text-sm px-4 py-2 rounded-full">Send ➤</button>
        </div>
      </div>
    </div>
  </div>

  <!-- Post-Call Modal -->
  <div id="postCallModal" class="no-print hidden fixed inset-0 bg-black/60 flex items-center justify-center p-4 z-50">
    <div class="bg-white rounded-2xl p-5 w-full max-w-md shadow-2xl space-y-3 text-sm">
      <div class="flex justify-between items-start border-b pb-2">
        <div><p class="text-[10px] font-bold uppercase text-blue-600">📞 Post-Call Update &amp; WhatsApp Share</p><h3 id="pcName" class="text-lg font-extrabold text-slate-900">Contact</h3><p id="pcPhone" class="text-xs text-slate-500">+91</p></div>
        <button onclick="closePostCallModal()" class="text-slate-400 font-bold text-lg">✕</button>
      </div>
      <div class="bg-emerald-50 border border-emerald-200 rounded-xl p-3 space-y-2">
        <p class="text-xs font-bold text-emerald-900">Share AVISHA Details on WhatsApp (1-Click):</p>
        <div class="flex flex-wrap gap-1.5">
          <button onclick="sendPostCallWa('brochure')" class="bg-emerald-600 text-white text-xs font-bold px-2.5 py-1.5 rounded-lg">📄 Brochure PDF</button>
          <button onclick="sendPostCallWa('details')" class="bg-white border border-emerald-400 text-emerald-900 text-xs font-bold px-2.5 py-1.5 rounded-lg">🏠 Flat Details</button>
          <button onclick="sendPostCallWa('location')" class="bg-white border border-emerald-400 text-emerald-900 text-xs font-bold px-2.5 py-1.5 rounded-lg">📍 Location</button>
          <button onclick="sendPostCallWa('cp_reg')" class="bg-amber-100 border border-amber-400 text-amber-900 text-xs font-bold px-2.5 py-1.5 rounded-lg">🤝 CP Reg Link</button>
        </div>
      </div>
      <div class="grid grid-cols-2 gap-2">
        <div><label class="block text-xs font-bold text-slate-600 mb-1">Call Outcome</label><select id="pcStatus" class="w-full border rounded-xl px-2.5 py-2 text-xs font-semibold"><option value="Interested">🔥 Interested</option><option value="Callback">📅 Callback</option><option value="Not Picked">📵 Not Picked</option><option value="Not Interested">❌ Not Interested</option></select></div>
        <div><label class="block text-xs font-bold text-slate-600 mb-1">Next Follow-up</label><input id="pcNextDate" type="date" class="w-full border rounded-xl px-2.5 py-2 text-xs" /></div>
      </div>
      <textarea id="pcNotes" rows="2" placeholder="Call notes / remarks..." class="w-full border rounded-xl px-3 py-2 text-xs"></textarea>
      <div class="flex justify-end gap-2 pt-1">
        <button onclick="closePostCallModal()" class="px-3 py-2 text-xs rounded-xl border font-semibold">Skip</button>
        <button onclick="savePostCall()" class="px-4 py-2 text-xs rounded-xl bg-slate-900 text-amber-400 font-bold">Save Call Log ✓</button>
      </div>
    </div>
  </div>

  <!-- Add Lead Modal -->
  <div id="addModal" class="no-print hidden fixed inset-0 bg-black/50 flex items-center justify-center p-4 z-50">
    <div class="bg-white rounded-2xl p-5 w-full max-w-md shadow-xl space-y-2.5 text-sm">
      <h2 class="text-lg font-bold">Add New Walk-in / Call Lead</h2>
      <input id="mName" type="text" placeholder="Customer Name" class="w-full border rounded-xl px-3 py-2" />
      <input id="mPhone" type="tel" placeholder="Mobile Number (10 digits)" class="w-full border rounded-xl px-3 py-2" />
      <div class="grid grid-cols-2 gap-2">
        <select id="mReq" class="border rounded-xl px-3 py-2"><option value="2 BHK">2 BHK</option><option value="2.5 BHK">2.5 BHK</option><option value="3 BHK">3 BHK</option></select>
        <select id="mBudget" class="border rounded-xl px-3 py-2"><option value="-">Budget</option><option value="70L - 80L">70L - 80L</option><option value="80L - 1 Cr">80L - 1 Cr</option><option value="1 Cr - 1.20 Cr">1 Cr - 1.20 Cr</option></select>
      </div>
      <div class="grid grid-cols-2 gap-2">
        <select id="mTemp" class="border rounded-xl px-3 py-2"><option value="Hot">🔥 Hot</option><option value="Warm" selected>🌤️ Warm</option><option value="Cold">❄️ Cold</option></select>
        <select id="mSource" class="border rounded-xl px-3 py-2"><option value="Site Walk-in">Site Walk-in</option><option value="Phone Call">Phone Call</option><option value="Channel Partner">Channel Partner</option></select>
      </div>
      <input id="mVisit" type="text" placeholder="Visit Date" class="w-full border rounded-xl px-3 py-2" />
      <input id="mNotes" type="text" placeholder="Notes" class="w-full border rounded-xl px-3 py-2" />
      <div class="flex justify-end gap-2 pt-2">
        <button onclick="closeAddModal()" class="px-4 py-2 text-sm rounded-xl border">Cancel</button>
        <button onclick="saveNewLead()" class="px-4 py-2 text-sm rounded-xl bg-slate-900 text-white font-semibold">Save Lead</button>
      </div>
    </div>
  </div>

  <!-- Edit Flat Modal -->
  <div id="invModal" class="no-print hidden fixed inset-0 bg-black/50 flex items-center justify-center p-4 z-50">
    <div class="bg-white rounded-2xl p-5 w-full max-w-md shadow-xl space-y-2.5 text-sm">
      <div class="flex justify-between items-start gap-2">
        <div><h2 id="invModalTitle" class="text-lg font-bold">Flat Details</h2><p id="invModalSub" class="text-xs text-slate-500"></p></div>
        <div class="flex gap-1">
          <button onclick="openCostSheetForEditingFlat()" class="bg-yellow-400 text-slate-950 font-bold text-[11px] px-2.5 py-1.5 rounded-xl">💰 Cost</button>
          <button onclick="openReceiptForEditingFlat()" class="bg-rose-500 text-white font-bold text-[11px] px-2.5 py-1.5 rounded-xl">🧾 Receipt</button>
        </div>
      </div>
      <select id="iStatus" class="w-full border rounded-xl px-3 py-2 font-semibold"><option value="Available">✅ Available</option><option value="Hold">⏳ Hold</option><option value="Booked">🔒 Booked</option></select>
      <input id="iBuyerName" type="text" placeholder="Buyer Name" class="w-full border rounded-xl px-3 py-2" />
      <input id="iBuyerPhone" type="tel" placeholder="Buyer Mobile" class="w-full border rounded-xl px-3 py-2" />
      <div class="grid grid-cols-2 gap-2">
        <input id="iBookDate" type="text" placeholder="Booking Date" class="border rounded-xl px-3 py-2" />
        <input id="iPriceToken" type="text" placeholder="Price / Token" class="border rounded-xl px-3 py-2" />
      </div>
      <textarea id="iNotes" rows="2" placeholder="Notes..." class="w-full border rounded-xl px-3 py-2"></textarea>
      <div class="flex justify-end gap-2 pt-2">
        <button onclick="closeInvModal()" class="px-4 py-2 text-sm rounded-xl border">Cancel</button>
        <button onclick="saveFlatDetails()" class="px-4 py-2 text-sm rounded-xl bg-slate-900 text-white font-semibold">Save</button>
      </div>
    </div>
  </div>

<script>
  let crmPwd = localStorage.getItem("avisha_crm_pwd") || "";
  let allLeads = [], allInventory = [], allCalling = [], parsedBulk = [];
  let invCarpetFilter = "ALL", editingFlatRow = null, allChats = [], activeChatPhone = "";
  let activeCallItem = null, toastPhone = "", toastName = "", charts = {};

  const PAYMENT_MILESTONES = [
    [1, "At the time of Booking", 10],
    [2, "On Execution & Registration of Agreement for Sale", 20],
    [3, "Completion of Basement & Plinth", 10],
    [4, "Completion of 3rd floor Slab", 10],
    [5, "Completion of 6th floor Slab", 10],
    [6, "Completion of 9th floor Slab", 10],
    [7, "Completion of 12th floor Slab", 10],
    [8, "Completion of Brick work & Plaster work", 5],
    [9, "Completion of Tiles work", 5],
    [10, "Completion of Sanitary, Lifts, Plumbing work", 5],
    [11, "At the time of Possession", 5]
  ];

  document.getElementById("rcDate").valueAsDate = new Date();
  document.getElementById("ltDate").valueAsDate = new Date();
  (function(){ const dd = new Date(); dd.setDate(dd.getDate() + 10); document.getElementById("ltDueDate").valueAsDate = dd; })();
  let currentLetterType = "welcome";
  let usedDocNos = new Set(JSON.parse(localStorage.getItem("avisha_used_doc_nos") || "[]"));

  function normDocNo(s) {
    return String(s || "").trim().toUpperCase().replace(/\s+/g, "");
  }

  function hydrateUsedDocNosFromChats() {
    (allChats || []).forEach(th => {
      (th.messages || []).forEach(m => {
        const txt = String(m.text || "");
        const matches = txt.match(/AVS[-/]?(?:WL|AL|DL)?[-/]?2026[-/]?\d+/gi) || [];
        matches.forEach(x => usedDocNos.add(normDocNo(x)));
      });
    });
    try { localStorage.setItem("avisha_used_doc_nos", JSON.stringify(Array.from(usedDocNos))); } catch (e) {}
  }

  function isDocNoUsed(docNo) {
    const n = normDocNo(docNo);
    if (!n) return false;
    hydrateUsedDocNosFromChats();
    return usedDocNos.has(n);
  }

  function markDocNoUsed(docNo, docType, clientName, flatNo) {
    const n = normDocNo(docNo);
    if (!n) return;
    usedDocNos.add(n);
    try { localStorage.setItem("avisha_used_doc_nos", JSON.stringify(Array.from(usedDocNos))); } catch (e) {}
    if (crmPwd) {
      fetch("/api/doc-audit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pwd: crmPwd, doc_no: n, doc_type: docType || "DOC", client: clientName || "", flat: flatNo || "" })
      }).catch(() => {});
      // Record audit log via leads/add-free webhook? No, keep main.py clean without extra sheet action changes.
    }
  }

  function guardDocNoBeforeAction(docNo, docType, clientName, flatNo) {
    const raw = String(docNo || "").trim();
    if (!raw) {
      alert("Please enter a Reference / Receipt Number (duplicate numbers are blocked).");
      return false;
    }
    if (isDocNoUsed(raw)) {
      alert(`❌ Duplicate Number Blocked! "${raw}" has already been used. Please enter a new unique number.`);
      return false;
    }
    markDocNoUsed(raw, docType, clientName, flatNo);
    return true;
  }
  document.getElementById("outCsDate").innerText = new Date().toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" });

  if (crmPwd) verifyAndStart(crmPwd);
  function fmtNum(n) { return Math.round(Number(n) || 0).toLocaleString("en-IN"); }
  function fmtINR(n) { return "₹" + fmtNum(n); }
  function login() { verifyAndStart(document.getElementById("pwdInput").value.trim()); }

  function numberToIndianWords(num) {
    num = Math.round(Number(num) || 0);
    if (num === 0) return "Zero Rupees Only";
    const a = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"];
    const b = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"];
    function twoDigit(n) { return n < 20 ? a[n] : (b[Math.floor(n / 10)] + (n % 10 ? " " + a[n % 10] : "")); }
    function threeDigit(n) {
      let str = "";
      if (Math.floor(n / 100) > 0) { str += a[Math.floor(n / 100)] + " Hundred"; n %= 100; if (n > 0) str += " "; }
      if (n > 0) str += twoDigit(n);
      return str;
    }
    let res = "";
    const crore = Math.floor(num / 10000000); num %= 10000000;
    const lakh = Math.floor(num / 100000); num %= 100000;
    const thousand = Math.floor(num / 1000); num %= 1000;
    if (crore > 0) res += threeDigit(crore) + " Crore ";
    if (lakh > 0) res += twoDigit(lakh) + " Lakh ";
    if (thousand > 0) res += twoDigit(thousand) + " Thousand ";
    if (num > 0) res += threeDigit(num);
    return res.trim() + " Rupees Only";
  }

  function printSection(mode) {
    if (mode === "receipt") {
      const rcNo = document.getElementById("rcNo").value.trim();
      if (!guardDocNoBeforeAction(rcNo, "RECEIPT", document.getElementById("rcName").value, document.getElementById("rcFlatNo").value)) return;
    } else if (mode === "letter") {
      const refNo = document.getElementById("ltRefNo").value.trim();
      if (!guardDocNoBeforeAction(refNo, currentLetterType.toUpperCase(), document.getElementById("ltName").value, document.getElementById("ltFlatNo").value)) return;
    }
    const oldTitle = document.title;
    document.title = mode === "receipt" ? "Avisha_Payment_Receipt" : (mode === "letter" ? ("Avisha_" + currentLetterType + "_Letter") : "Avisha_Cost_Sheet");
    document.body.classList.remove("print-costsheet", "print-receipt", "print-letter");
    document.body.classList.add(mode === "receipt" ? "print-receipt" : (mode === "letter" ? "print-letter" : "print-costsheet"));
    window.print();
    setTimeout(() => { document.title = oldTitle; }, 500);
  }

  function normalizeLead(l) {
    return { ...l, row: l.row_index || l.row || l.id, status: l.lead_status || l.status || "New Lead", temperature: l.temperature || "Warm", budget: (l.budget && l.budget !== "0") ? l.budget : "-", source: l.campaign || l.platform || l.source || "Direct" };
  }

  async function verifyAndStart(pwd) {
    const errEl = document.getElementById("loginErr");
    errEl.classList.add("hidden");
    try {
      const res = await fetch(`/api/leads?pwd=${encodeURIComponent(pwd)}`);
      if (res.status === 200) {
        crmPwd = pwd;
        localStorage.setItem("avisha_crm_pwd", pwd);
        document.getElementById("loginBox").classList.add("hidden");
        document.getElementById("crmApp").classList.remove("hidden");
        const data = await res.json();
        allLeads = (data.leads || []).map(normalizeLead);
        updateStatsAndCharts();
        renderLeads();
        Promise.allSettled([loadChats(), loadCallingList(), loadInventory()]);
        calcCostSheet();
        renderReceipt();
        renderLetter();
        if (!window.__avishaChatPoll) {
          window.__avishaChatPoll = setInterval(loadChats, 5000);
        }
      } else {
        errEl.innerText = res.status === 401 ? "Invalid password. Try again." : `Server error (${res.status}).`;
        errEl.classList.remove("hidden");
      }
    } catch (e) {
      errEl.innerText = "Network error while logging in.";
      errEl.classList.remove("hidden");
    }
  }

  async function refreshAll() { await loadLeads(); await loadCallingList(); await loadInventory(); await loadChats(); }
  async function loadLeads() {
    const res = await fetch(`/api/leads?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status === 200) { allLeads = ((await res.json()).leads || []).map(normalizeLead); updateStatsAndCharts(); renderLeads(); }
  }

  function switchTab(tab) {
    ["leadsView", "callingView", "inventoryView", "salesView", "demandsView", "costsheetView", "receiptView", "lettersView", "chatView"].forEach(id => document.getElementById(id).classList.add("hidden"));
    if (tab === "calling") { document.getElementById("callingView").classList.remove("hidden"); loadCallingList(); }
    else if (tab === "inventory") { document.getElementById("inventoryView").classList.remove("hidden"); loadInventory(); }
    else if (tab === "sales") { document.getElementById("salesView").classList.remove("hidden"); loadSales(); }
    else if (tab === "demands") { document.getElementById("demandsView").classList.remove("hidden"); loadDemands(); }
    else if (tab === "costsheet") { document.getElementById("costsheetView").classList.remove("hidden"); if (!allInventory.length) loadInventory(); calcCostSheet(); }
    else if (tab === "receipt") { document.getElementById("receiptView").classList.remove("hidden"); if (!allInventory.length) loadInventory(); renderReceipt(); }
    else if (tab === "letters") { document.getElementById("lettersView").classList.remove("hidden"); if (!allInventory.length) loadInventory(); renderLetter(); }
    else if (tab === "chat") { document.getElementById("chatView").classList.remove("hidden"); loadChats(); }
    else document.getElementById("leadsView").classList.remove("hidden");
  }

  // --- FLAT SALES & DEMAND TRACKER JS ---
  let allSales = [], allDemands = [];
  (function(){ const d = document.getElementById("dmDueDate"); if (d) { const dd = new Date(); dd.setDate(dd.getDate() + 10); d.valueAsDate = dd; } })();

  function onDmStageChange() {
    const val = document.getElementById("dmStage").value.split("|");
    document.getElementById("dmPct").value = val[1] || 10;
  }

  function renderSalesTable() {
    document.getElementById("slTotal").innerText = allSales.length;
    const rec = allSales.reduce((a, b) => a + (Number(b.received) || 0), 0);
    const bal = allSales.reduce((a, b) => a + (Number(b.balance) || 0), 0);
    document.getElementById("slReceived").innerText = fmtINR(rec);
    document.getElementById("slBalance").innerText = fmtINR(bal);
    if (!allSales.length) {
      document.getElementById("salesTableBox").innerHTML = `<p class="text-center text-slate-400 py-6">No flat sales recorded yet.</p>`;
      return;
    }
    document.getElementById("salesTableBox").innerHTML = `<table class="w-full border-collapse text-left">
      <tr class="bg-[#2B080C] text-[#F4E9D8]"><th class="p-2">Flat</th><th class="p-2">Buyer</th><th class="p-2">Phone</th><th class="p-2">Config</th><th class="p-2 text-right">Ag. Value</th><th class="p-2 text-right">Received</th><th class="p-2 text-right">Balance</th><th class="p-2">Status</th><th class="p-2">Action</th></tr>
      ${allSales.map((s, idx) => {
        const rIdx = Number(s.row_index) || (idx + 2);
        const fNo = String(s.flat_no || "").replace(/[^a-zA-Z0-9-]/g, "");
        return `<tr class="border-b"><td class="p-2 font-bold">${s.flat_no}</td><td class="p-2">${s.buyer_name}</td><td class="p-2">${s.buyer_phone}</td><td class="p-2">${s.config}</td><td class="p-2 text-right font-semibold">${fmtINR(s.ag_value)}</td><td class="p-2 text-right text-emerald-700 font-bold">${fmtINR(s.received)}</td><td class="p-2 text-right text-rose-600 font-bold">${fmtINR(s.balance)}</td><td class="p-2"><span class="px-2 py-0.5 rounded bg-slate-100 font-bold">${s.status}</span></td><td class="p-2"><button type="button" onclick="deleteFlatSale(${rIdx}, '${fNo}')" class="bg-rose-100 hover:bg-rose-200 text-rose-700 font-bold px-2.5 py-1 rounded-lg cursor-pointer">🗑️ Delete</button></td></tr>`;
      }).join("")}
    </table>`;
  }

  async function loadSales() {
    if (!crmPwd) return;
    const res = await fetch(`/api/sales?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status !== 200) return;
    allSales = (await res.json()).sales || [];
    renderSalesTable();
  }

  function onSaleFlatSelect() {
    const val = String(document.getElementById("slFlatSelect").value || "").trim();
    if (!val) return;
    document.getElementById("slFlatNo").value = val;
    document.getElementById("slAgVal").value = "";
    document.getElementById("slRecAmt").value = "";
    onSaleFlatAutoFill();
  }

  function onSaleFlatAutoFill() {
    const fno = String(document.getElementById("slFlatNo").value || "").trim();
    const flat = allInventory.find(f => String(f.flat_no).trim() === fno);
    if (!flat) return;
    document.getElementById("slBuyer").value = flat.buyer_name || "";
    document.getElementById("slPhone").value = flat.buyer_phone || "";
    document.getElementById("slConfig").value = flat.config || "";
    const carpetNum = parseInt(String(flat.carpet || "").replace(/\D/g, ""), 10) || 0;
    if (carpetNum > 0) document.getElementById("slAgVal").value = carpetNum * 11475;
    const rawTok = String(flat.price_token || "");
    const tokMatch = rawTok.match(/[\d,]+/);
    if (tokMatch) {
      const tokVal = parseInt(tokMatch[0].replace(/,/g, ""), 10) || 0;
      if (tokVal > 0) document.getElementById("slRecAmt").value = tokVal;
    }
    if (flat.status === "Booked" || flat.status === "Registered") document.getElementById("slStatus").value = flat.status;
  }

  async function deleteFlatSale(row, flatNo) {
    if (!confirm(`Delete Flat Sale entry for Flat ${flatNo}?`)) return;
    try {
      const res = await fetch("/api/sales/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pwd: crmPwd, row: row || "", flat_no: flatNo || "" })
      });
      const data = await res.json();
      if (!res.ok) return alert(data.error || "Delete failed");
      allSales = allSales.filter((s, idx) => {
        if (row && s.row_index) return Number(s.row_index) !== Number(row);
        if (row && !s.row_index) return (idx + 2) !== Number(row);
        return String(s.flat_no) !== String(flatNo);
      });
      renderSalesTable();
      await loadSales();
    } catch (e) {
      alert("Network error while deleting sale.");
    }
  }

  async function saveFlatSale() {
    const payload = {
      pwd: crmPwd,
      flat_no: document.getElementById("slFlatNo").value.trim(),
      buyer_name: document.getElementById("slBuyer").value.trim(),
      buyer_phone: document.getElementById("slPhone").value.trim(),
      config: document.getElementById("slConfig").value.trim(),
      ag_value: Number(document.getElementById("slAgVal").value) || 0,
      received: Number(document.getElementById("slRecAmt").value) || 0,
      status: document.getElementById("slStatus").value
    };
    if (!payload.flat_no || !payload.buyer_name) return alert("Enter Flat No & Buyer Name.");
    const res = await fetch("/api/sales/add", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    const data = await res.json();
    if (!res.ok) return alert(data.error || "Save failed");
    allSales.push({
      row_index: allSales.length + 2,
      flat_no: payload.flat_no,
      buyer_name: payload.buyer_name,
      buyer_phone: payload.buyer_phone,
      config: payload.config,
      ag_value: payload.ag_value,
      received: payload.received,
      balance: Math.max(0, payload.ag_value - payload.received),
      status: payload.status
    });
    renderSalesTable();
    ["slFlatSelect", "slFlatNo", "slBuyer", "slPhone", "slConfig", "slAgVal", "slRecAmt"].forEach(id => { const el = document.getElementById(id); if (el) el.value = ""; });
    await loadSales();
  }
  async function loadDemands() {
    if (!crmPwd) return;
    const res = await fetch(`/api/demands?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status !== 200) return;
    allDemands = (await res.json()).demands || [];
    const today = new Date(); today.setHours(0, 0, 0, 0);
    let overdue = 0, pending = 0, paid = 0;
    const rowsHtml = allDemands.map((d, idx) => {
      const rIdx = Number(d.row_index) || (idx + 2);
      const fNo = String(d.flat_no || "").replace(/[^a-zA-Z0-9-]/g, "");
      const stg = String(d.stage || "").replace(/'/g, "");
      const isPaid = String(d.status || "").toLowerCase() === "paid";
      let badge = `<span class="px-2 py-0.5 rounded bg-amber-100 text-amber-800 font-bold">🟡 Pending</span>`;
      if (isPaid) { paid++; badge = `<span class="px-2 py-0.5 rounded bg-emerald-100 text-emerald-700 font-bold">🟢 Paid</span>`; }
      else {
        const dt = d.due_date ? new Date(d.due_date) : null;
        if (dt && !isNaN(dt) && dt < today) { overdue++; badge = `<span class="px-2 py-0.5 rounded bg-rose-100 text-rose-700 font-bold">🔴 Overdue</span>`; }
        else pending++;
      }
      return `<tr class="border-b">
        <td class="p-2 font-bold">${d.flat_no}</td>
        <td class="p-2">${d.buyer_name}<br/><span class="text-[10px] text-slate-500">${d.buyer_phone}</span></td>
        <td class="p-2">${d.stage} (${d.pct}%)</td>
        <td class="p-2 text-right font-bold">${fmtINR(d.due_amount)}</td>
        <td class="p-2 text-right text-emerald-700">${fmtINR(d.paid_amount)}</td>
        <td class="p-2">${d.due_date || "-"}</td>
        <td class="p-2">${badge}</td>
        <td class="p-2"><button type="button" onclick="deleteDemand(${rIdx}, '${fNo}', '${stg}')" class="bg-rose-100 hover:bg-rose-200 text-rose-700 font-bold px-2.5 py-1 rounded-lg cursor-pointer">🗑️ Delete</button></td>
      </tr>`;
    }).join("");
    document.getElementById("dmTotal").innerText = allDemands.length;
    document.getElementById("dmOverdue").innerText = overdue;
    document.getElementById("dmPending").innerText = pending;
    document.getElementById("dmPaid").innerText = paid;
    document.getElementById("demandsTableBox").innerHTML = allDemands.length
      ? `<table class="w-full border-collapse text-left"><tr class="bg-[#2B080C] text-[#F4E9D8]"><th class="p-2">Flat</th><th class="p-2">Buyer</th><th class="p-2">Stage</th><th class="p-2 text-right">Due</th><th class="p-2 text-right">Paid</th><th class="p-2">Due Date</th><th class="p-2">Status</th><th class="p-2">Delete</th></tr>${rowsHtml}</table>`
      : `<p class="text-center text-slate-400 py-6">No demands triggered yet.</p>`;
  }

  async function deleteDemand(row, flatNo, stage) {
    if (!confirm(`Delete demand for Flat ${flatNo} (${stage})?`)) return;
    const res = await fetch("/api/demands/delete", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pwd: crmPwd, row, flat_no: flatNo, stage })
    });
    if (!res.ok) return alert("Delete failed");
    allDemands = allDemands.filter((d, i) => (Number(d.row_index) || i + 2) !== Number(row));
    loadDemands();
  }

    async function triggerStageDemand() {
    const val = document.getElementById("dmStage").value.split("|");
    const stage = val[0];
    const pct = Number(document.getElementById("dmPct").value) || 10;
    const due_date = document.getElementById("dmDueDate").value;
    const bookedCount = allInventory.filter(f => f.status === "Booked").length || allSales.length;
    if (!confirm(`Confirm Demand Trigger:\n• Stage: ${stage} (${pct}%)\n• Due Date: ${due_date || "-"}\n• Target Booked Flats: ${bookedCount}\n\nPress OK to trigger demands.`)) return;
    const res = await fetch("/api/demands/trigger", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pwd: crmPwd, stage, pct, due_date })
    });
    const data = await res.json();
    alert(`✅ Demand triggered! New demands added: ${data.count || 0}`);
    loadDemands();
  }

  async function markDemandPaid(row, dueAmt) {
    if (!confirm(`Mark ₹${dueAmt} as PAID?`)) return;
    await fetch("/api/demands/mark-paid", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pwd: crmPwd, row, paid_amount: dueAmt, notes: "Paid via CRM" })
    });
    loadDemands();
  }

  // --- COST SHEET ---
  function populateFlatDropdowns() {
    const opts = `<option value="">-- Choose Flat --</option>` + allInventory.map(f => `<option value="${f.flat_no}">Flat ${f.flat_no} (${f.config} • ${f.carpet} sq.ft • ${f.status})</option>`).join("");
    ["csFlatSelect", "rcFlatSelect", "ltFlatSelect", "slFlatSelect"].forEach(id => {
      const sel = document.getElementById(id);
      const cur = sel.value; sel.innerHTML = opts; if (cur) sel.value = cur;
    });
  }
  function applyCsPreset() {
    const v = document.getElementById("csPreset").value; if (!v) return;
    const [fno, cfg, area] = v.split("|");
    document.getElementById("csFlatNo").value = fno;
    document.getElementById("csConfig").value = cfg;
    document.getElementById("csCarpet").value = area;
    document.getElementById("csRate").value = 11475;
    document.getElementById("csFloorRise").value = 0;
    document.getElementById("csDiscount").value = 0;
    document.getElementById("csTargetTotal").value = "";
    calcCostSheet();
  }
  function onCsFlatChange() {
    const flat = allInventory.find(f => String(f.flat_no) === String(document.getElementById("csFlatSelect").value)); if (!flat) return;
    document.getElementById("csFlatNo").value = flat.flat_no;
    document.getElementById("csConfig").value = flat.config || "2 BHK";
    document.getElementById("csCarpet").value = parseInt(flat.carpet) || 640;
    document.getElementById("csDiscount").value = 0;
    document.getElementById("csTargetTotal").value = "";
    if (flat.buyer_name) document.getElementById("csCustName").value = flat.buyer_name;
    if (flat.buyer_phone) document.getElementById("csCustPhone").value = flat.buyer_phone;
    calcCostSheet();
  }
  function onCsDiscountInput() {
    document.getElementById("csTargetTotal").value = "";
    calcCostSheet();
  }
  function onCsTargetTotalInput() {
    const target = Number(document.getElementById("csTargetTotal").value) || 0;
    if (target <= 0) { calcCostSheet(); return; }
    const carpet = Number(document.getElementById("csCarpet").value) || 0;
    const rate = Number(document.getElementById("csRate").value) || 11475;
    const fr = Number(document.getElementById("csFloorRise").value) || 0;
    const stampPct = Number(document.getElementById("csStampPct").value) || 0;
    const reg = Number(document.getElementById("csReg").value) || 0;
    const gstPct = Number(document.getElementById("csGstPct").value) || 0;
    const legal = Number(document.getElementById("csLegal").value) || 0;
    const baseAg = Math.round(carpet * rate + fr);
    const reqAg = Math.round((target - reg - legal) / (1 + (stampPct + gstPct) / 100));
    document.getElementById("csDiscount").value = Math.max(0, baseAg - reqAg);
    calcCostSheet(reqAg);
  }
  function openCostSheetForEditingFlat() {
    const flat = allInventory.find(f => f.row_index === editingFlatRow);
    closeInvModal(); switchTab("costsheet");
    if (flat) { document.getElementById("csFlatSelect").value = flat.flat_no; onCsFlatChange(); }
  }
  function calcCostSheet(overrideAgVal) {
    const client = document.getElementById("csCustName").value.trim() || "Valued Customer";
    const flatNo = document.getElementById("csFlatNo").value.trim() || "-";
    const cfg = document.getElementById("csConfig").value.trim() || "2 BHK";
    const carpet = Number(document.getElementById("csCarpet").value) || 0;
    const rate = Number(document.getElementById("csRate").value) || 11475;
    const fr = Number(document.getElementById("csFloorRise").value) || 0;
    const disc = Number(document.getElementById("csDiscount").value) || 0;
    const stampPct = Number(document.getElementById("csStampPct").value) || 0;
    const reg = Number(document.getElementById("csReg").value) || 0;
    const gstPct = Number(document.getElementById("csGstPct").value) || 0;
    const legal = Number(document.getElementById("csLegal").value) || 0;

    const agVal = (typeof overrideAgVal === "number" && overrideAgVal > 0) ? overrideAgVal : Math.max(0, Math.round(carpet * rate + fr - disc));
    const stamp = Math.round(agVal * (stampPct / 100));
    const gst = Math.round(agVal * (gstPct / 100));
    const total = agVal + stamp + reg + gst + legal;

    document.getElementById("outClient").innerText = client;
    document.getElementById("outFlat").innerText = flatNo;
    document.getElementById("outStampLbl").innerText = stampPct;
    document.getElementById("outGstLbl").innerText = gstPct;
    document.getElementById("tblFlat").innerText = flatNo;
    document.getElementById("tblType").innerText = cfg;
    document.getElementById("tblCarpet").innerText = carpet;
    document.getElementById("tblAgVal").innerText = fmtNum(agVal);
    document.getElementById("tblStamp").innerText = fmtNum(stamp);
    document.getElementById("tblReg").innerText = fmtNum(reg);
    document.getElementById("tblGst").innerText = fmtNum(gst);
    document.getElementById("tblLegal").innerText = fmtNum(legal);
    document.getElementById("tblTotal").innerText = fmtNum(total);

    document.getElementById("csScheduleBody").innerHTML = PAYMENT_MILESTONES.map(([no, desc, pct], idx) => `
      <tr class="${idx % 2 === 0 ? 'bg-white' : 'bg-[#FCF9F4]'}">
        <td class="border border-[#D9CCB9] p-1 text-center font-semibold text-[#2B080C]">${no}</td>
        <td class="border border-[#D9CCB9] p-1 text-[#2B080C]">${desc}</td>
        <td class="border border-[#D9CCB9] p-1 text-center font-bold text-[#400F14]">${pct}%</td>
        <td class="border border-[#D9CCB9] p-1 text-right font-semibold text-[#2B080C]">${fmtINR(agVal * pct / 100)}</td>
      </tr>`).join("") + `
      <tr class="bg-[#2B080C] text-[#F4E9D8] font-extrabold">
        <td colspan="2" class="border border-[#5c2b30] p-1.5 text-right">TOTAL</td>
        <td class="border border-[#5c2b30] p-1.5 text-center">100%</td>
        <td class="border border-[#5c2b30] p-1.5 text-right">${fmtINR(agVal)}</td>
      </tr>`;

    return `🏠 *AVISHA — FLAT COST SHEET*\\n_(Project by Shreenath Bhavana Developers • WER1 Group)_\\n\\n👤 *Client:* ${client}\\n🏢 *Flat No:* ${flatNo} | *Type:* ${cfg} | *Carpet:* ${carpet} sq.ft\\n\\n• Agreement Value: ${fmtINR(agVal)}\\n• Stamp Duty (${stampPct}%): ${fmtINR(stamp)}\\n• Registration Charges: ${fmtINR(reg)}\\n• GST (${gstPct}%): ${fmtINR(gst)}\\n• Legal Charges: ${fmtINR(legal)}\\n💰 *TOTAL COST: ${fmtINR(total)}*\\n\\n📌 *Terms:* Booking ₹1,00,000/- | Maintenance Rs. 3/- per sq.ft. + GST for 24 months | TDS 1% applicable above ₹50L | Approved Banks: HDFC, AXIS, ICICI, SBI.\\n📍 Bhoir Colony, Chinchwad, Pune - 411033 | MahaRERA: PR1260002602876\\n📞 Enquiry: 9130109252 / 8975462525`;
  }
  function copyCostSheetText() { navigator.clipboard.writeText(calcCostSheet()).then(() => alert("✅ Cost Sheet copied!")); }
  function cleanInPhoneJs(raw) {
    let d = String(raw || "").replace(/\\D/g, "");
    if (d.startsWith("0") && d.length === 11) d = "91" + d.slice(1);
    else if (d.length === 10) d = "91" + d;
    return d;
  }
  async function sendCostSheetWhatsApp() {
    const phone = cleanInPhoneJs(document.getElementById("csCustPhone").value);
    if (phone.length < 12) return alert("Enter valid 10-digit Customer WhatsApp number.");
    const msg = calcCostSheet();
    try {
      const res = await fetch("/api/chats/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone, name: document.getElementById("csCustName").value || "Client", message: msg }) });
      const data = await res.json();
      if (res.ok && data.status === "sent") {
        alert("✅ Official Cost Sheet sent via WhatsApp Bot!");
        return;
      }
    } catch (e) {}
    window.open(`https://wa.me/${phone}?text=${encodeURIComponent(msg)}`, "_blank");
  }

  // --- PAYMENT RECEIPT (EXACT PDF FORMAT) ---
  function onRcFlatChange() {
    const flat = allInventory.find(f => String(f.flat_no) === String(document.getElementById("rcFlatSelect").value)); if (!flat) return;
    document.getElementById("rcFlatNo").value = flat.flat_no;
    document.getElementById("rcConfig").value = `${flat.config} (${flat.carpet} sq.ft)`;
    if (flat.buyer_name) document.getElementById("rcName").value = flat.buyer_name;
    if (flat.buyer_phone) document.getElementById("rcPhone").value = flat.buyer_phone;
    renderReceipt();
  }
  function openReceiptForEditingFlat() {
    const flat = allInventory.find(f => f.row_index === editingFlatRow);
    closeInvModal(); switchTab("receipt");
    if (flat) { document.getElementById("rcFlatSelect").value = flat.flat_no; onRcFlatChange(); }
  }

  function buildReceiptCard(copyLabel) {
    const rcNo = document.getElementById("rcNo").value.trim() || "";
    const rawDate = document.getElementById("rcDate").value;
    const rcDate = rawDate ? new Date(rawDate).toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" }) : "";
    const flatNo = document.getElementById("rcFlatNo").value.trim() || "";
    const cfg = document.getElementById("rcConfig").value.trim() || "";
    const name = document.getElementById("rcName").value.trim() || "";
    const phone = document.getElementById("rcPhone").value.trim() || "";
    const amt = Number(document.getElementById("rcAmount").value) || 0;
    const words = amt > 0 ? numberToIndianWords(amt) : "";
    const mode = document.getElementById("rcMode").value;
    const ref = document.getElementById("rcRef").value.trim() || "";
    const bank = document.getElementById("rcBank").value.trim() || "";
    const milestone = document.getElementById("rcMilestone").value;
    const chk = m => (mode === m ? "☑" : "☐");

    return `
      <div class="border-2 border-[#230B06] rounded-md overflow-hidden bg-white text-[#230B06]">
        <!-- Exact Maroon Banner with Avisha & WER1 Logos -->
        <div class="bg-[#230B06] text-white px-4 py-2 flex items-center justify-between border-b-2 border-[#C89B3C]">
          <img src="/assets/avisha-logo.png" class="h-8 object-contain" />
          <div class="text-center">
            <p class="text-sm font-extrabold tracking-widest text-white leading-tight">PAYMENT RECEIPT</p>
            <p class="text-[8.5px] font-bold tracking-wider text-[#C89B3C] uppercase">${copyLabel} • SHREENATH BHAVANA DEVELOPERS</p>
          </div>
          <img src="/assets/wer1-logo.png" class="h-7 object-contain" />
        </div>
        <!-- Sub-bar -->
        <div class="bg-[#F4E9D8] px-3 py-1 flex justify-between text-[8.5px] font-extrabold text-[#230B06] border-b border-[#D9CCB9]">
          <span>PROJECT BY: SHREENATH BHAVANA DEVELOPERS</span>
          <span>ENQUIRY: 9130109252 / 8975462525</span>
        </div>
        <!-- Receipt Details Bar -->
        <div class="bg-[#230B06]/10 px-3 py-1 flex justify-between text-[8.5px] font-extrabold text-[#230B06] border-b border-[#D9CCB9]">
          <span>RECEIPT DETAILS (${copyLabel})</span>
          <span>GSTIN: 27AFQFS0784L1Z6</span>
        </div>

        <!-- Exact Bordered Form Fields -->
        <div class="p-2.5 space-y-1.5 text-[9.5px]">
          <div class="grid grid-cols-4 border border-[#8A7466] divide-x divide-[#8A7466]">
            <div class="p-1"><span class="block text-[7.5px] font-bold text-[#5c4a3e]">RECEIPT NO.</span><strong class="text-[10px]">${rcNo || "&nbsp;"}</strong></div>
            <div class="p-1"><span class="block text-[7.5px] font-bold text-[#5c4a3e]">DATE</span><strong class="text-[10px]">${rcDate || "&nbsp;"}</strong></div>
            <div class="p-1"><span class="block text-[7.5px] font-bold text-[#5c4a3e]">UNIT / FLAT NO.</span><strong class="text-[10px]">${flatNo || "&nbsp;"}</strong></div>
            <div class="p-1"><span class="block text-[7.5px] font-bold text-[#5c4a3e]">TYPE / CONFIG</span><strong class="text-[10px]">${cfg || "&nbsp;"}</strong></div>
          </div>

          <div class="grid grid-cols-3 border border-[#8A7466] divide-x divide-[#8A7466]">
            <div class="col-span-2 p-1"><span class="block text-[7.5px] font-bold text-[#5c4a3e]">RECEIVED WITH THANKS FROM (MR. / MRS. / MS.)</span><strong class="text-[10px]">${name || "&nbsp;"}</strong></div>
            <div class="p-1"><span class="block text-[7.5px] font-bold text-[#5c4a3e]">MOBILE NUMBER</span><strong class="text-[10px]">${phone || "&nbsp;"}</strong></div>
          </div>

          <div class="grid grid-cols-3 border border-[#8A7466] divide-x divide-[#8A7466]">
            <div class="p-1 bg-[#FCF9F4]"><span class="block text-[7.5px] font-bold text-[#5c4a3e]">AMOUNT RECEIVED (IN FIGURES ₹)</span><strong class="text-[11px] font-extrabold">${amt > 0 ? fmtINR(amt) + "/-" : "₹"}</strong></div>
            <div class="col-span-2 p-1"><span class="block text-[7.5px] font-bold text-[#5c4a3e]">AMOUNT IN WORDS (RUPEES)</span><strong class="text-[9.5px] italic">${words || "&nbsp;"}</strong></div>
          </div>

          <div class="grid grid-cols-3 border border-[#8A7466] divide-x divide-[#8A7466]">
            <div class="p-1"><span class="block text-[7.5px] font-bold text-[#5c4a3e]">PAYMENT MODE</span><span class="font-bold text-[9px]">${chk("Cheque")} Cheque &nbsp;${chk("DD")} DD &nbsp;${chk("NEFT/RTGS")} NEFT/RTGS &nbsp;${chk("UPI")} UPI</span></div>
            <div class="p-1"><span class="block text-[7.5px] font-bold text-[#5c4a3e]">CHEQUE / UTR NO. &amp; DATE</span><strong class="text-[9.5px]">${ref || "&nbsp;"}</strong></div>
            <div class="p-1"><span class="block text-[7.5px] font-bold text-[#5c4a3e]">BANK &amp; BRANCH</span><strong class="text-[9.5px]">${bank || "&nbsp;"}</strong></div>
          </div>

          <div class="border border-[#8A7466] p-1">
            <span class="block text-[7.5px] font-bold text-[#5c4a3e]">TOWARDS / PAYMENT MILESTONE (E.G. BOOKING / AGREEMENT / PLINTH / SLAB NO.)</span>
            <strong class="text-[10px]">${milestone}</strong>
          </div>

          <p class="text-[8px] text-[#5c4a3e] leading-tight pt-0.5">
            <strong>Note:</strong> Subject to realisation of Cheque/DD/Online Transfer. All payments strictly in favour of <strong>"SHREENATH BHAVANA DEVELOPERS"</strong>. Site: Survey No. 269/1, CTS No. 4440 &amp; 4441, Plot No. 49 &amp; 50, Bhoir Colony, Chinchwad, Pune - 411033. MahaRERA: PR1260002602876.
          </p>

          <div class="grid grid-cols-3 gap-3 pt-4 text-[8.5px] text-center font-bold text-[#230B06] items-end">
            <div class="border-t border-[#230B06] pt-1">Payer / Customer Signature</div>
            <div class="border border-dashed border-[#8A7466] py-1.5 text-[7.5px] text-[#8A7466]">Affix Revenue Stamp (If Req.)</div>
            <div class="border-t border-[#230B06] pt-1">For SHREENATH BHAVANA DEVELOPERS</div>
          </div>
        </div>
      </div>`;
  }

  function renderReceipt() {
    document.getElementById("rcCustomerCopy").innerHTML = buildReceiptCard("CUSTOMER COPY");
    document.getElementById("rcOfficeCopy").innerHTML = buildReceiptCard("OFFICE COPY");
  }

  async function sendReceiptWhatsApp() {
    const phone = cleanInPhoneJs(document.getElementById("rcPhone").value);
    if (phone.length < 12) return alert("Enter valid 10-digit Customer Mobile Number.");
    const rcNo = document.getElementById("rcNo").value.trim();
    if (!guardDocNoBeforeAction(rcNo, "RECEIPT", document.getElementById("rcName").value, document.getElementById("rcFlatNo").value)) return;
    const amt = Number(document.getElementById("rcAmount").value) || 0;
    const msg = `🧾 *AVISHA — OFFICIAL PAYMENT RECEIPT (CUSTOMER COPY)*\\n_Shreenath Bhavana Developers • WER1 Group_\\nGSTIN: 27AFQFS0784L1Z6\\n\\n• *Receipt No:* ${document.getElementById("rcNo").value}\\n• *Date:* ${document.getElementById("rcDate").value}\\n• *Flat No:* ${document.getElementById("rcFlatNo").value} (${document.getElementById("rcConfig").value})\\n• *Received From:* ${document.getElementById("rcName").value}\\n• *Amount:* *${fmtINR(amt)}/-* (${numberToIndianWords(amt)})\\n• *Mode:* ${document.getElementById("rcMode").value} | *Ref:* ${document.getElementById("rcRef").value || "-"}\\n• *Bank:* ${document.getElementById("rcBank").value || "-"}\\n• *Towards:* ${document.getElementById("rcMilestone").value}\\n\\n_Subject to realisation of Cheque/DD/Online Transfer. All payments strictly in favour of SHREENATH BHAVANA DEVELOPERS._\\n📍 Bhoir Colony, Chinchwad, Pune - 411033 | MahaRERA: PR1260002602876`;
    try {
      const res = await fetch("/api/chats/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone, name: document.getElementById("rcName").value || "Client", message: msg }) });
      const data = await res.json();
      if (res.ok && data.status === "sent") {
        alert("✅ Payment Receipt sent via WhatsApp Bot!");
        return;
      }
    } catch (e) {}
    window.open(`https://wa.me/${phone}?text=${encodeURIComponent(msg)}`, "_blank");
  }


  // --- OFFICIAL LETTERS (WELCOME / ALLOTMENT / DEMAND) ---
  function setLetterType(t) {
    currentLetterType = t;
    const map = { welcome: "ltBtnWelcome", allotment: "ltBtnAllotment", demand: "ltBtnDemand" };
    Object.entries(map).forEach(([k, id]) => {
      const btn = document.getElementById(id);
      if (!btn) return;
      if (k === t) { btn.className = "lt-type-btn bg-[#2B080C] text-[#F4E9D8] font-bold py-2 px-2 rounded-lg text-[11px]"; }
      else { btn.className = "lt-type-btn text-slate-700 font-bold py-2 px-2 rounded-lg text-[11px]"; }
    });
    document.getElementById("ltDemandFields").classList.toggle("hidden", t !== "demand");
    document.getElementById("ltBookingFields").classList.toggle("hidden", t === "demand");
    const refPrefix = t === "allotment" ? "AL" : (t === "demand" ? "DL" : "WL");
    document.getElementById("ltRefNo").value = `AVS/${refPrefix}/2026/`;
    const isOfficial = (t === "allotment" || t === "demand");
      const bb = document.getElementById("ltBrandBanner");
      const gh = document.getElementById("ltGovtHeader");
      const sb = document.getElementById("ltSubBar");
      if (bb) bb.classList.toggle("hidden", isOfficial);
      if (gh) gh.classList.toggle("hidden", !isOfficial);
      if (sb) sb.classList.toggle("hidden", isOfficial);
      const titleTxt = t === "allotment" ? "ALLOTMENT LETTER" : (t === "demand" ? "DEMAND LETTER" : "WELCOME LETTER");
      document.getElementById("ltBannerTitle").innerText = titleTxt;
      const gt = document.getElementById("ltGovtTitle");
      if (gt) gt.innerText = titleTxt;
    renderLetter();
  }

  function onLtFlatChange() {
    const flat = allInventory.find(f => String(f.flat_no) === String(document.getElementById("ltFlatSelect").value));
    if (!flat) return;
    document.getElementById("ltFlatNo").value = flat.flat_no;
    document.getElementById("ltFloor").value = flat.floor || "1st Floor";
    document.getElementById("ltConfig").value = flat.config || "2 BHK";
    document.getElementById("ltCarpet").value = parseInt(flat.carpet) || 640;
    if (flat.buyer_name) document.getElementById("ltName").value = flat.buyer_name;
    if (flat.buyer_phone) document.getElementById("ltPhone").value = flat.buyer_phone;
    renderLetter();
  }

  function onLtMilestoneChange() {
    const sel = document.getElementById("ltMilestone");
    document.getElementById("ltStagePct").value = sel.value || 10;
    renderLetter();
  }

  function renderLetter() {
    const box = document.getElementById("ltBodyContent");
    if (!box) return;
    const rawDate = document.getElementById("ltDate").value;
    const dtStr = rawDate ? new Date(rawDate).toLocaleDateString("en-IN", { day: "2-digit", month: "long", year: "numeric" }) : "";
    const refNo = document.getElementById("ltRefNo").value.trim() || "AVS/2026/001";
    const name = document.getElementById("ltName").value.trim() || "Valued Customer";
    const phone = document.getElementById("ltPhone").value.trim() || "";
    const addr = document.getElementById("ltAddress").value.trim() || "Pune, Maharashtra";
    const flatNo = document.getElementById("ltFlatNo").value.trim() || "103";
    const floor = document.getElementById("ltFloor").value.trim() || "1st Floor";
    const cfg = document.getElementById("ltConfig").value.trim() || "2 BHK";
    const carpet = Number(document.getElementById("ltCarpet").value) || 640;
    const agVal = Number(document.getElementById("ltAgVal").value) || 0;
    const paidAmt = Number(document.getElementById("ltPaidAmt").value) || 0;
    const payRef = document.getElementById("ltPayRef").value.trim() || "—";

    const headerBlock = `
      <div class="flex justify-between items-start text-[10.5px] border-b border-[#D9CCB9] pb-2">
        <div><strong>Ref. No.:</strong> ${refNo}</div>
        <div><strong>Date:</strong> ${dtStr}</div>
      </div>
      <div class="text-[11px]">
        <p class="font-bold">To,</p>
        <p class="font-extrabold text-[12px]">${name}</p>
        <p>${addr}</p>
        ${phone ? `<p>Mobile: ${phone}</p>` : ""}
      </div>`;

    const signBlock = `
      <div class="pt-6 flex justify-between items-end text-[10.5px]">
        <div>
          <p class="text-[9.5px] text-slate-600">Site: Survey No. 269/1, Bhoir Colony, Chinchwad, Pune - 411033</p>
          <p class="text-[9.5px] text-slate-600">Email: enquiry@wer1group.in | Web: wer1group.in</p>
        </div>
        <div class="text-right">
          <p class="font-bold text-[#2B080C]">For SHREENATH BHAVANA DEVELOPERS</p>
          <div class="h-10"></div>
          <p class="border-t border-[#2B080C] pt-1 font-bold">Authorised Signatory</p>
        </div>
      </div>`;

    if (currentLetterType === "welcome") {
      box.innerHTML = `${headerBlock}
        <p class="bg-[#F4E9D8] px-3 py-1.5 rounded font-extrabold text-[11px] border-l-4 border-[#2B080C]">Subject: Welcome to the AVISHA Family – Flat No. ${flatNo}</p>
        <p>Dear <strong>${name}</strong>,</p>
        <p>Warm greetings from <strong>Shreenath Bhavana Developers (WER1 Group)</strong>!</p>
        <p>We are delighted to welcome you to the <strong>AVISHA</strong> family. Thank you for choosing <strong>Flat No. ${flatNo}</strong> (${cfg}, RERA Carpet Area: <strong>${carpet} sq.ft.</strong>) on the <strong>${floor}</strong> at our prestigious residential project <strong>AVISHA</strong>, situated at Bhoir Colony, Chinchwad, Pune – 411033 (MahaRERA Reg. No.: <strong>PR1260002602876</strong>).</p>
        <div class="border border-[#D9CCB9] bg-[#FCF9F4] rounded-lg p-3 text-[10.5px] grid grid-cols-2 gap-1.5">
          <div><strong>Unit / Flat No.:</strong> ${flatNo} (${floor})</div>
          <div><strong>Configuration:</strong> ${cfg}</div>
          <div><strong>RERA Carpet Area:</strong> ${carpet} sq.ft.</div>
          <div><strong>Booking Amt. Received:</strong> ${fmtINR(paidAmt)}/-</div>
        </div>
        <p>We acknowledge receipt of your booking amount of <strong>${fmtINR(paidAmt)}/-</strong> (Ref: ${payRef}). Our sales and customer relationship team will be happy to assist you through every step—from agreement registration to home loan coordination and possession.</p>
        <p>Once again, congratulations on your new home, and welcome to graceful living at <strong>AVISHA</strong>.</p>
        ${signBlock}`;
      return `🏠 *WELCOME TO AVISHA!*\n_Shreenath Bhavana Developers • WER1 Group_\n\nDear *${name}*,\nCongratulations on booking *Flat No. ${flatNo}* (${cfg}, ${carpet} sq.ft., ${floor}) at *AVISHA*, Chinchwad, Pune.\n• Booking Amount Received: *${fmtINR(paidAmt)}/-* (Ref: ${payRef})\n• MahaRERA: PR1260002602876\n\nOur team will assist you with agreement registration and next steps. Welcome to the AVISHA family! 🙏`;
    }

    if (currentLetterType === "allotment") {
      box.innerHTML = `${headerBlock}
        <p class="bg-[#F4E9D8] px-3 py-1.5 rounded font-extrabold text-[11px] border-l-4 border-[#2B080C]">Subject: Letter of Allotment – Flat No. ${flatNo}, ${floor}, AVISHA</p>
        <p>Dear <strong>${name}</strong>,</p>
        <p>With reference to your booking application and payment of <strong>${fmtINR(paidAmt)}/-</strong> (Ref: ${payRef}), we are pleased to formally allot to you the following residential unit in our project <strong>AVISHA</strong>, registered under MahaRERA No. <strong>PR1260002602876</strong>:</p>
        <table class="w-full text-[10.5px] border border-[#B59B82] border-collapse">
          <tr class="bg-[#2B080C] text-[#F4E9D8]"><th class="p-1.5 text-left border border-[#5c2b30]">Particulars</th><th class="p-1.5 text-left border border-[#5c2b30]">Details</th></tr>
          <tr><td class="p-1.5 border border-[#D9CCB9] font-bold">Project Name</td><td class="p-1.5 border border-[#D9CCB9]">AVISHA (Bhoir Colony, Chinchwad, Pune – 411033)</td></tr>
          <tr class="bg-[#FCF9F4]"><td class="p-1.5 border border-[#D9CCB9] font-bold">Unit / Flat No. &amp; Floor</td><td class="p-1.5 border border-[#D9CCB9]">Flat No. ${flatNo}, ${floor}</td></tr>
          <tr><td class="p-1.5 border border-[#D9CCB9] font-bold">Configuration &amp; Carpet Area</td><td class="p-1.5 border border-[#D9CCB9]">${cfg} – ${carpet} sq.ft. (RERA Carpet)</td></tr>
          <tr class="bg-[#FCF9F4]"><td class="p-1.5 border border-[#D9CCB9] font-bold">Agreed Consideration Value</td><td class="p-1.5 border border-[#D9CCB9] font-extrabold">${fmtINR(agVal)}/- (${numberToIndianWords(agVal)})</td></tr>
          <tr><td class="p-1.5 border border-[#D9CCB9] font-bold">Booking Amount Received</td><td class="p-1.5 border border-[#D9CCB9] font-bold">${fmtINR(paidAmt)}/- (Ref: ${payRef})</td></tr>
        </table>
        <p class="text-[10px] leading-snug"><strong>Key Terms:</strong> (1) Stamp Duty, Registration, GST, Legal, and Maintenance charges (Rs. 3/- per sq.ft. + GST for 24 months) are payable extra as applicable. (2) Agreement for Sale shall be executed and registered within 30 days of booking. (3) TDS @1% is applicable on agreement value of ₹50 Lakh and above. (4) This allotment is strictly subject to timely payment of stage-wise instalments and execution of the registered Agreement for Sale.</p>
        ${signBlock}`;
      return `📄 *ALLOTMENT LETTER — AVISHA*\n_Shreenath Bhavana Developers • WER1 Group_\n\nDear *${name}*,\nRef: ${refNo} | Date: ${dtStr}\nWe are pleased to allot *Flat No. ${flatNo}* (${floor}, ${cfg}, ${carpet} sq.ft.) at *AVISHA*, Chinchwad, Pune.\n• Agreement Value: *${fmtINR(agVal)}/-*\n• Booking Received: *${fmtINR(paidAmt)}/-* (Ref: ${payRef})\n• MahaRERA: PR1260002602876\n\nPlease complete Agreement for Sale registration within 30 days. Contact: 9130109252 / 8975462525.`;
    }

    // Demand Letter
    const mSel = document.getElementById("ltMilestone");
    const mText = mSel ? mSel.options[mSel.selectedIndex].text : "1. At the time of Booking (10%)";
    const stagePct = Number(document.getElementById("ltStagePct").value) || 0;
    const gstPct = Number(document.getElementById("ltGstPct").value) || 5;
    const dueRaw = document.getElementById("ltDueDate").value;
    const dueStr = dueRaw ? new Date(dueRaw).toLocaleDateString("en-IN", { day: "2-digit", month: "long", year: "numeric" }) : "Within 10 days";
    const stageAmt = Math.round(agVal * stagePct / 100);
    const gstAmt = Math.round(stageAmt * gstPct / 100);
    const totalDue = stageAmt + gstAmt;

    box.innerHTML = `${headerBlock}
      <p class="bg-[#F4E9D8] px-3 py-1.5 rounded font-extrabold text-[11px] border-l-4 border-[#2B080C]">Subject: Payment Demand Notice – Flat No. ${flatNo} (${stagePct}% Stage)</p>
      <p>Dear <strong>${name}</strong>,</p>
      <p>We are pleased to inform you that construction work at <strong>AVISHA</strong> (Bhoir Colony, Chinchwad, Pune) has reached the milestone: <strong>${mText}</strong>.</p>
      <p>As per the agreed Construction-Linked Payment Plan for <strong>Flat No. ${flatNo}</strong> (${cfg}, Agreement Value: ${fmtINR(agVal)}/-), kindly arrange the following payment on or before <strong>${dueStr}</strong>:</p>
      <table class="w-full text-[10.5px] border border-[#B59B82] border-collapse">
        <tr class="bg-[#2B080C] text-[#F4E9D8]"><th class="p-1.5 text-left border border-[#5c2b30]">Description</th><th class="p-1.5 text-right border border-[#5c2b30]">Amount (₹)</th></tr>
        <tr><td class="p-1.5 border border-[#D9CCB9]">Stage Instalment – ${mText}</td><td class="p-1.5 border border-[#D9CCB9] text-right font-bold">${fmtINR(stageAmt)}/-</td></tr>
        <tr class="bg-[#FCF9F4]"><td class="p-1.5 border border-[#D9CCB9]">GST @ ${gstPct}% on Stage Amount</td><td class="p-1.5 border border-[#D9CCB9] text-right font-bold">${fmtINR(gstAmt)}/-</td></tr>
        <tr class="bg-[#F4E9D8] font-extrabold text-[#2B080C]"><td class="p-1.5 border border-[#D9CCB9]">TOTAL AMOUNT PAYABLE</td><td class="p-1.5 border border-[#D9CCB9] text-right">${fmtINR(totalDue)}/-</td></tr>
      </table>
      <p class="text-[10.5px]"><strong>In Words:</strong> <em>${numberToIndianWords(totalDue)}</em></p>
      <p class="text-[10px]">All payments strictly in favour of <strong>"SHREENATH BHAVANA DEVELOPERS"</strong> via Cheque / DD / NEFT / RTGS. Please share the payment confirmation (UTR / Cheque details) with our office to issue an official receipt.</p>
      ${signBlock}`;
    return `📢 *PAYMENT DEMAND NOTICE — AVISHA*\n_Shreenath Bhavana Developers • WER1 Group_\n\nDear *${name}*,\nRef: ${refNo} | Flat No. *${flatNo}* (${cfg})\nConstruction milestone reached: *${mText}*\n\n• Stage Amount (${stagePct}%): ${fmtINR(stageAmt)}/-\n• GST (${gstPct}%): ${fmtINR(gstAmt)}/-\n💰 *TOTAL PAYABLE: ${fmtINR(totalDue)}/-*\n📅 *Due Date:* ${dueStr}\n\nAll payments strictly in favour of *SHREENATH BHAVANA DEVELOPERS*. Contact: 9130109252 / 8975462525.`;
  }

  async function sendLetterWhatsApp() {
    const phone = cleanInPhoneJs(document.getElementById("ltPhone").value);
    if (phone.length < 12) return alert("Enter valid 10-digit Customer Mobile Number.");
    const refNo = document.getElementById("ltRefNo").value.trim();
    if (!guardDocNoBeforeAction(refNo, currentLetterType.toUpperCase(), document.getElementById("ltName").value, document.getElementById("ltFlatNo").value)) return;
    const msg = renderLetter();
    try {
      const res = await fetch("/api/chats/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone, name: document.getElementById("ltName").value || "Client", message: msg }) });
      const data = await res.json();
      if (res.ok && data.status === "sent") {
        alert("✅ Letter sent via WhatsApp Bot!");
        return;
      }
    } catch (e) {}
    window.open(`https://wa.me/${phone}?text=${encodeURIComponent(msg)}`, "_blank");
  }

  // --- SEPARATE CALLING_LIST ---
  async function loadCallingList() {
    if (!crmPwd) return;
    const res = await fetch(`/api/calling-list?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status === 200) { allCalling = (await res.json()).calling_list || []; renderCallingList(); }
  }
  function parseBulkNumbers() {
    const raw = document.getElementById("bulkPasteInput").value || "", cat = document.getElementById("bulkCategory").value;
    const existingSet = new Set([...allCalling.map(c => String(c.phone || "").replace(/\\D/g, "").slice(-10)), ...allLeads.map(l => String(l.phone || "").replace(/\\D/g, "").slice(-10))]);
    const seen = new Set(); parsedBulk = [];
    raw.split(/\\r?\\n/).filter(l => l.trim()).forEach(line => {
      const m = line.match(/(?:\\+?91[\\s-]?)?([6-9]\\d{9})/); if (!m || seen.has(m[1])) return;
      seen.add(m[1]);
      let name = line.replace(m[0], "").replace(/[-:,|•\\t]+/g, " ").trim();
      if (!name || name.length < 2) name = cat === "CP Agent" ? "CP Partner" : "Old Lead";
      parsedBulk.push({ name, phone: "91" + m[1], category: cat, isDup: existingSet.has(m[1]) });
    });
    const prev = document.getElementById("parsedPreview"), btn = document.getElementById("saveParsedBtn");
    document.getElementById("parseStatus").innerText = `${parsedBulk.length} numbers found`;
    if (!parsedBulk.length) { prev.classList.add("hidden"); btn.classList.add("hidden"); return; }
    prev.innerHTML = parsedBulk.map(p => `<div class="py-1 flex justify-between"><span><strong>${p.name}</strong> (+${p.phone})</span><span class="${p.isDup ? 'text-rose-600 font-bold' : 'text-emerald-700'}">${p.isDup ? '⚠️ Already in CRM' : '✓ New'}</span></div>`).join("");
    prev.classList.remove("hidden"); btn.classList.remove("hidden");
  }
  async function saveParsedToCallingList() {
    if (!parsedBulk.length) return;
    const btn = document.getElementById("saveParsedBtn"); btn.disabled = true; btn.innerText = "Saving...";
    const res = await fetch("/api/calling-list/bulk-add", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, items: parsedBulk }) });
    btn.disabled = false; btn.innerText = "✅ Add All to Calling_List";
    if (res.status === 200) { document.getElementById("bulkPasteInput").value = ""; document.getElementById("parsedPreview").classList.add("hidden"); btn.classList.add("hidden"); document.getElementById("parseStatus").innerText = "✅ Added!"; await loadCallingList(); }
  }
  function renderCallingList() {
    const q = (document.getElementById("clSearch").value || "").toLowerCase(), cat = document.getElementById("clCatFilter").value, st = document.getElementById("clStatusFilter").value;
    document.getElementById("clTotal").innerText = allCalling.length;
    document.getElementById("clPending").innerText = allCalling.filter(c => (c.status || "Pending") === "Pending").length;
    document.getElementById("clCalled").innerText = allCalling.filter(c => (c.status || "Pending") !== "Pending").length;
    const filtered = allCalling.filter(c => ((c.name || "").toLowerCase().includes(q) || String(c.phone || "").includes(q)) && (cat === "ALL" || c.category === cat) && (st === "ALL" || (c.status || "Pending") === st));
    document.getElementById("callingListContainer").innerHTML = filtered.map(c => {
      const ph = String(c.phone || "").replace(/\\D/g, ""), sn = (c.name || "Contact").replace(/'/g, "");
      const catBadge = c.category === "CP Agent" ? "bg-amber-100 text-amber-800" : "bg-blue-100 text-blue-800";
      return `<div class="bg-white p-4 rounded-2xl shadow-sm border space-y-2"><div class="flex justify-between"><div><span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded ${catBadge}">${c.category || "Old Leads"}</span> <span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded bg-slate-100">${c.status || "Pending"}</span><h3 class="text-sm font-bold text-slate-900 mt-1">${c.name}</h3><p class="text-xs text-slate-500">+${ph}</p></div><button onclick="deleteCallingItem('${ph}')" class="text-rose-500 text-xs">🗑️</button></div>${c.notes ? `<p class="text-xs text-slate-600 bg-slate-50 p-2 rounded-lg">${c.notes}</p>` : ""}<div class="flex gap-2 pt-2 border-t"><a href="tel:+${ph}" onclick="openPostCallModal('${ph}','${sn}','${(c.notes || "").replace(/'/g, "")}')" class="flex-1 text-center bg-blue-600 text-white font-bold text-xs py-2 rounded-xl">📞 Call Now</a><button onclick="openPostCallModal('${ph}','${sn}','${(c.notes || "").replace(/'/g, "")}')" class="bg-emerald-600 text-white font-bold text-xs px-3 py-2 rounded-xl">💬 WA / Log</button></div></div>`;
    }).join("") || `<div class="col-span-2 bg-white p-6 rounded-2xl text-center text-xs text-slate-400">No contacts in Calling_List.</div>`;
  }
  function openPostCallModal(phone, name, notes) { activeCallItem = { phone, name }; document.getElementById("pcName").innerText = name; document.getElementById("pcPhone").innerText = "+" + phone; document.getElementById("pcNotes").value = notes || ""; document.getElementById("postCallModal").classList.remove("hidden"); }
  function closePostCallModal() { document.getElementById("postCallModal").classList.add("hidden"); }
  async function sendPostCallWa(type) {
    if (!activeCallItem) return;
    if (type === "brochure") { await fetch("/api/chats/send_brochure", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone: activeCallItem.phone }) }); return alert("✅ Brochure sent!"); }
    const msgs = { details: `Hello *${activeCallItem.name}*! 🙏\\nSharing details of *AVISHA Residences by WER1 Group* (Chinchwad, Pune):\\n• 2 BHK (619 & 640 sq.ft)\\n• 2.5 BHK (805 sq.ft)\\n• 3 BHK (983 sq.ft)\\n0 Shared Walls • MahaRERA: PR1260002602876`, location: `📍 *AVISHA Site Location:*\\nBhoir Colony, Chinchwad, Pune\\nhttps://maps.google.com/?q=Avisha+Bhoir+Colony+Chinchwad+Pune`, cp_reg: `🤝 *AVISHA Channel Partner Registration:*\\nhttps://avisha-whatsapp-bot.onrender.com/cp-register` };
    await fetch("/api/chats/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone: activeCallItem.phone, name: activeCallItem.name, message: msgs[type] }) });
    alert("✅ Sent!");
  }
  async function savePostCall() {
    if (!activeCallItem) return;
    await fetch("/api/calling-list/update", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone: activeCallItem.phone, status: document.getElementById("pcStatus").value, next_followup: document.getElementById("pcNextDate").value, notes: document.getElementById("pcNotes").value.trim() }) });
    closePostCallModal(); await loadCallingList();
  }
  async function deleteCallingItem(phone) { if (!confirm("Remove +" + phone + "?")) return; await fetch("/api/calling-list/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone }) }); loadCallingList(); }

  // --- INVENTORY ---
  async function loadInventory() {
    if (!crmPwd) return;
    const res = await fetch(`/api/inventory?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status === 200) { allInventory = (await res.json()).inventory || []; renderInventory(); populateFlatDropdowns(); }
  }
  function setInvFilter(carpet) { invCarpetFilter = carpet; renderInventory(); }
  function renderInventory() {
    const stFilter = document.getElementById("invStatusFilter").value;
    document.getElementById("invTotal").innerText = allInventory.length || 48;
    document.getElementById("invAvail").innerText = allInventory.filter(f => f.status === "Available").length;
    document.getElementById("invHold").innerText = allInventory.filter(f => f.status === "Hold").length;
    document.getElementById("invBooked").innerText = allInventory.filter(f => f.status === "Booked").length;
    const typeDefs = [
      { key: "619", label: "2 BHK (619 sq.ft)", sub: "2 BHK (Type A)" },
      { key: "640", label: "2 BHK (640 sq.ft)", sub: "2 BHK (Type B)" },
      { key: "805", label: "2.5 BHK (805 sq.ft)", sub: "2.5 BHK" },
      { key: "983", label: "3 BHK (983 sq.ft)", sub: "3 BHK" }
    ];
    const sumBox = document.getElementById("invTypeSummary");
    if (sumBox) {
      sumBox.innerHTML = typeDefs.map(t => {
        const list = allInventory.filter(f => String(f.carpet || "").includes(t.key));
        const tot = list.length;
        const booked = list.filter(f => f.status === "Booked").length;
        const hold = list.filter(f => f.status === "Hold").length;
        const avail = list.filter(f => f.status === "Available").length;
        const activeRing = invCarpetFilter === t.key ? "ring-2 ring-[#2B080C] bg-[#FCF9F4]" : "bg-slate-50 hover:bg-slate-100";
        return `<div onclick="setInvFilter('${t.key}')" class="${activeRing} border border-slate-200 rounded-xl p-2.5 cursor-pointer transition">
          <div class="flex items-center justify-between gap-1 mb-1.5">
            <div><p class="text-xs font-extrabold text-[#2B080C]">${t.label}</p><p class="text-[10px] text-slate-500">${t.sub}</p></div>
            <span class="text-[10px] font-extrabold bg-slate-200 text-slate-800 px-1.5 py-0.5 rounded-md">Total: ${tot}</span>
          </div>
          <div class="grid grid-cols-3 gap-1 text-center text-[10px] font-bold">
            <div class="bg-rose-100 text-rose-700 rounded-lg py-1"><span class="block text-sm font-extrabold">${booked}</span>Sold</div>
            <div class="bg-amber-100 text-amber-800 rounded-lg py-1"><span class="block text-sm font-extrabold">${hold}</span>Hold</div>
            <div class="bg-emerald-100 text-emerald-700 rounded-lg py-1"><span class="block text-sm font-extrabold">${avail}</span>Available</div>
          </div>
        </div>`;
      }).join("");
    }
    const filtered = allInventory.filter(f => (invCarpetFilter === "ALL" || String(f.carpet).includes(invCarpetFilter)) && (stFilter === "ALL" || f.status === stFilter));
    const floors = {}; filtered.forEach(f => { const fl = f.floor || "Other"; if (!floors[fl]) floors[fl] = []; floors[fl].push(f); });
    const floorNames = Object.keys(floors).sort((a, b) => (parseInt(a) || 99) - (parseInt(b) || 99));
    document.getElementById("inventoryList").innerHTML = floorNames.map(fl => {
      const fNum = parseInt(fl) || 0, isRef = (fNum === 8 || fNum === 12);
      return `<div class="bg-white p-3.5 rounded-2xl shadow-sm border ${isRef ? 'border-orange-400' : 'border-slate-200'}"><h3 class="text-xs font-extrabold uppercase mb-2">${fl} ${isRef ? '🛡️ Refuge Floor' : ''}</h3><div class="grid grid-cols-2 sm:grid-cols-4 gap-2">${floors[fl].map(f => {
        const cls = f.status === "Booked" ? "bg-rose-50 border-rose-400" : f.status === "Hold" ? "bg-amber-50 border-amber-400" : "bg-emerald-50 border-emerald-400";
        return `<div onclick="openInvModal(${f.row_index})" class="${cls} border-2 rounded-xl p-2.5 cursor-pointer"><div class="flex justify-between font-extrabold text-sm"><span>${f.flat_no}</span><span class="text-[10px]">${f.status}</span></div><p class="text-[11px]">${f.config} • ${f.carpet}</p><p class="text-[10px] truncate font-semibold">${f.buyer_name || 'Available'}</p></div>`;
      }).join("")}</div></div>`;
    }).join("");
  }
  function openInvModal(rowIndex) {
    const flat = allInventory.find(f => f.row_index === rowIndex); if (!flat) return;
    editingFlatRow = rowIndex;
    document.getElementById("invModalTitle").innerText = `Flat ${flat.flat_no} (${flat.floor})`;
    document.getElementById("invModalSub").innerText = `${flat.config} • ${flat.carpet} sq.ft`;
    document.getElementById("iStatus").value = flat.status || "Available";
    document.getElementById("iBuyerName").value = flat.buyer_name || "";
    document.getElementById("iBuyerPhone").value = flat.buyer_phone || "";
    document.getElementById("iBookDate").value = flat.booking_date || "";
    document.getElementById("iPriceToken").value = flat.price_token || "";
    document.getElementById("iNotes").value = flat.notes || "";
    document.getElementById("invModal").classList.remove("hidden");
  }
  function closeInvModal() { document.getElementById("invModal").classList.add("hidden"); }
  async function saveFlatDetails() {
    if (!editingFlatRow) return;
    const payload = { pwd: crmPwd, row: editingFlatRow, status: document.getElementById("iStatus").value, buyer_name: document.getElementById("iBuyerName").value, buyer_phone: document.getElementById("iBuyerPhone").value, booking_date: document.getElementById("iBookDate").value, price_token: document.getElementById("iPriceToken").value, notes: document.getElementById("iNotes").value };
    closeInvModal();
    await fetch("/api/inventory/update", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    await loadInventory();
  }

  // --- CHATS & LEADS ---
  function openLeadChat(phone, name) { switchTab("chat"); selectChatThread(phone, name); }
  async function loadChats() {
    if (!crmPwd) return;
    const res = await fetch(`/api/chats?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status !== 200) return;
    allChats = (await res.json()).chats || [];
    const totalUnread = allChats.reduce((acc, c) => acc + (c.unread || 0), 0);
    const badge = document.getElementById("unreadBadge");
    if (totalUnread > 0) { badge.innerText = totalUnread; badge.classList.remove("hidden"); } else badge.classList.add("hidden");
    document.getElementById("chatContacts").innerHTML = allChats.map(c => `<div onclick="selectChatThread('${c.phone}', '${(c.name || "").replace(/'/g, "")}')" class="p-3 cursor-pointer ${c.phone === activeChatPhone ? 'bg-emerald-50' : 'bg-white'}"><p class="font-bold text-sm truncate">${c.name || c.phone}</p><p class="text-[11px] text-slate-500">+${c.phone}</p></div>`).join("") || `<p class="p-4 text-xs text-slate-400">No chats yet.</p>`;
    hydrateUsedDocNosFromChats();
    if (activeChatPhone) renderActiveChatMessages();
  }
  async function selectChatThread(phone, name) {
    activeChatPhone = phone;
    document.getElementById("activeChatName").innerText = name || phone;
    document.getElementById("activeChatPhone").innerText = "+" + phone;
    document.getElementById("botToggleBtn").classList.remove("hidden");
    renderActiveChatMessages();
    await fetch("/api/chats/mark_read", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone }) });
  }
  function renderActiveChatMessages() {
    const thread = allChats.find(c => c.phone === activeChatPhone);
    const box = document.getElementById("chatMessages"); if (!thread) return;
    document.getElementById("botToggleBtn").innerText = thread.bot_paused ? "⏸ Bot Paused" : "🤖 Bot Active";
    box.innerHTML = (thread.messages || []).map(m => `<div class="flex ${m.sender === 'customer' ? 'justify-start' : 'justify-end'}"><div class="max-w-[80%] px-3 py-2 rounded-2xl text-xs ${m.sender === 'customer' ? 'bg-white' : 'bg-[#d9fdd3]'}"><p class="whitespace-pre-line">${m.text}</p><p class="text-[9px] text-slate-400 text-right">${m.time || ""}</p></div></div>`).join("");
    box.scrollTop = box.scrollHeight;
  }
  async function sendQuickBrochure() { if (!activeChatPhone) return; await fetch("/api/chats/send_brochure", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone: activeChatPhone }) }); loadChats(); }
  async function sendQuickText(t) {
    if (!activeChatPhone) return;
    if (t === "visit") {
      await fetch("/api/chats/send_visit_picker", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone: activeChatPhone }) });
      loadChats();
      return;
    }
    const m = {
      location: "📍 *AVISHA Residences — Site Location*\\nBhoir Colony, Chinchwad, Pune - 411033\\n🗺️ https://maps.google.com/?q=Avisha+Bhoir+Colony+Chinchwad+Pune",
      plans: "✨ *AVISHA RESIDENCES — CARPET AREA & CONFIGURATIONS* ✨\\n_A Gift of Graceful Living • WER1 Group, Chinchwad_\\n\\n🏡 *Spacious Residences (RERA Carpet):*\\n▪ *2 BHK (Type A):* 619 sq.ft.\\n▪ *2 BHK (Type B):* 640 sq.ft.\\n▪ *2.5 BHK:* 805 sq.ft.\\n▪ *3 BHK:* 983 sq.ft.\\n\\n🌟 *Why Choose AVISHA?*\\n✔ 0 Shared Walls — Complete Privacy & Ventilation\\n✔ Rooftop Lifestyle Amenities\\n✔ MahaRERA Reg.: PR1260002602876\\n\\n_Reply *Visit* to book your Site Visit or ask for a detailed Cost Sheet!_"
    }[t];
    await fetch("/api/chats/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone: activeChatPhone, message: m }) });
    loadChats();
  }
  async function sendChatReply() {
    const inp = document.getElementById("chatReplyInput"); if (!activeChatPhone || !inp.value.trim()) return;
    const msg = inp.value.trim(); inp.value = "";
    await fetch("/api/chats/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone: activeChatPhone, message: msg }) });
    loadChats();
  }
  async function sendChatMedia(input) {
    if (!activeChatPhone || !input.files[0]) return;
    const fd = new FormData(); fd.append("pwd", crmPwd); fd.append("phone", activeChatPhone); fd.append("file", input.files[0]);
    await fetch("/api/chats/send_media", { method: "POST", body: fd }); input.value = ""; loadChats();
  }
  async function toggleBotForActive() {
    const th = allChats.find(c => c.phone === activeChatPhone);
    await fetch("/api/chats/toggle_bot", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone: activeChatPhone, paused: th ? !th.bot_paused : true }) });
    loadChats();
  }
  function renderDonut(id, labels, values, colors) {
    const ctx = document.getElementById(id).getContext("2d");
    if (charts[id]) charts[id].destroy();
    charts[id] = new Chart(ctx, { type: "doughnut", data: { labels, datasets: [{ data: values, backgroundColor: colors }] }, options: { responsive: true, maintainAspectRatio: false, cutout: "62%", plugins: { legend: { position: "bottom", labels: { boxWidth: 10, font: { size: 10 } } } } } });
  }
  function updateStatsAndCharts() {
    document.getElementById("statTotal").innerText = allLeads.length;
    document.getElementById("statHot").innerText = allLeads.filter(l => l.temperature === "Hot").length;
    document.getElementById("statNew").innerText = allLeads.filter(l => l.status === "New Lead").length;
    document.getElementById("statVisits").innerText = allLeads.filter(l => (l.status || "").includes("Site Visit")).length;
    document.getElementById("statBooked").innerText = allLeads.filter(l => l.status === "Booked").length;
    renderDonut("tempChart", ["Hot", "Warm", "Cold"], [allLeads.filter(l => l.temperature === "Hot").length, allLeads.filter(l => l.temperature === "Warm").length, allLeads.filter(l => l.temperature === "Cold").length], ["#f43f5e", "#f59e0b", "#38bdf8"]);
    renderDonut("bhkChart", ["2 BHK", "2.5 BHK", "3 BHK"], [allLeads.filter(l => (l.requirement || "").includes("2 BHK") && !(l.requirement || "").includes("2.5")).length, allLeads.filter(l => (l.requirement || "").includes("2.5")).length, allLeads.filter(l => (l.requirement || "").includes("3 BHK")).length], ["#6366f1", "#10b981", "#f97316"]);
    renderDonut("budgetChart", ["70L-80L", "80L-1Cr", "1Cr+"], [allLeads.filter(l => (l.budget || "").includes("70")).length, allLeads.filter(l => (l.budget || "").includes("80L")).length, allLeads.filter(l => (l.budget || "").includes("1.20")).length], ["#14b8a6", "#8b5cf6", "#ec4899"]);
  }
  function sourceIconBadge(srcVal) {
    const s = String(srcVal || "").toLowerCase();
    if (s.includes("cp") || s.includes("channel")) return "🤝 CP";
    if (s.includes("insta")) return "📸 Instagram";
    if (s.includes("face") || s.includes("fb") || s.includes("meta")) return "📘 Facebook";
    if (s.includes("whatsapp")) return "💬 WhatsApp";
    if (s.includes("walk") || s.includes("hoarding")) return "🚶 Walk-in";
    return "📌 " + (srcVal || "Direct");
  }

  function tempBadgeHtml(temp) {
    if (temp === "Hot") return `<span class="text-[10px] font-extrabold px-2 py-0.5 rounded bg-rose-100 text-rose-700">🔥 Hot</span>`;
    if (temp === "Cold") return `<span class="text-[10px] font-extrabold px-2 py-0.5 rounded bg-sky-100 text-sky-700">❄️ Cold</span>`;
    return `<span class="text-[10px] font-extrabold px-2 py-0.5 rounded bg-amber-100 text-amber-800">🌤️ Warm</span>`;
  }

  function renderLeads() {
    const q = document.getElementById("searchInput").value.toLowerCase(), tp = document.getElementById("tempFilter").value, st = document.getElementById("statusFilter").value, rq = document.getElementById("reqFilter").value, sr = document.getElementById("sourceFilter").value;
    const filtered = allLeads.filter(l => ((l.name || "").toLowerCase().includes(q) || (l.phone || "").includes(q)) && (tp === "ALL" || l.temperature === tp) && (st === "ALL" || l.status === st) && (rq === "ALL" || (l.requirement || "").includes(rq)) && (sr === "ALL" || (l.source || "").toLowerCase().includes(sr.toLowerCase())));
    document.getElementById("leadsList").innerHTML = filtered.map(l => {
      const ph = (l.phone || "").replace(/\\D/g, ""), sn = (l.name || "Lead").replace(/'/g, "");
      const isDup = String(l.notes || "").includes("DUPLICATE LEAD");
      const hasVisit = l.visit_date && l.visit_date !== "-";
      return `<div class="bg-white p-4 rounded-2xl shadow-sm border space-y-2.5">
        <div class="flex justify-between items-start gap-2">
          <div>
            <div class="flex flex-wrap gap-1 items-center">
              <span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded bg-slate-100 text-slate-800">${sourceIconBadge(l.source)}</span>
              ${tempBadgeHtml(l.temperature)}
              <span class="text-[10px] font-bold px-2 py-0.5 rounded bg-indigo-50 text-indigo-800">${l.status}</span>
              ${isDup ? `<span class="text-[10px] font-bold px-2 py-0.5 rounded bg-rose-600 text-white">⚠️ 60-Day Dup</span>` : ""}
            </div>
            <h3 class="font-bold text-slate-900 mt-1.5">${l.name}</h3>
            <p class="text-xs text-slate-500">+${ph} • Budget: <strong>${l.budget || "-"}</strong></p>
          </div>
          <span class="text-xs font-extrabold text-indigo-700 bg-indigo-50 px-2.5 py-1 rounded-xl shrink-0">${l.requirement || "-"}</span>
        </div>
        ${hasVisit ? `<p class="text-[11px] font-bold text-amber-800 bg-amber-50 border border-amber-200 px-2.5 py-1 rounded-lg">📍 Site Visit: ${l.visit_date}</p>` : ""}
        <p class="text-xs text-slate-600">${l.notes || "-"}</p>
        <div class="grid grid-cols-2 gap-1.5 text-[11px]">
          <select onchange="quickUpdateLead(${l.row}, 'temperature', this.value, '${l.status}')" class="border rounded-lg px-2 py-1 bg-slate-50 font-semibold">
            <option value="Hot" ${l.temperature==='Hot'?'selected':''}>🔥 Hot</option>
            <option value="Warm" ${l.temperature==='Warm'?'selected':''}>🌤️ Warm</option>
            <option value="Cold" ${l.temperature==='Cold'?'selected':''}>❄️ Cold</option>
          </select>
          <select onchange="quickUpdateLead(${l.row}, 'status', this.value, '${l.temperature}')" class="border rounded-lg px-2 py-1 bg-slate-50 font-semibold">
            <option value="New Lead" ${l.status==='New Lead'?'selected':''}>🆕 New Lead</option>
            <option value="Contacted" ${l.status==='Contacted'?'selected':''}>📞 Contacted</option>
            <option value="Site Visit Scheduled" ${l.status==='Site Visit Scheduled'?'selected':''}>📍 Visit Scheduled</option>
            <option value="Site Visit Done" ${l.status==='Site Visit Done'?'selected':''}>✅ Visit Done</option>
            <option value="Booked" ${l.status==='Booked'?'selected':''}>🏆 Booked</option>
            <option value="Not Interested" ${l.status==='Not Interested'?'selected':''}>❌ Not Interested</option>
          </select>
        </div>
        <div class="flex flex-wrap gap-1.5 pt-2 border-t">
          <a href="tel:+${ph}" class="bg-slate-900 text-white text-xs font-semibold px-2.5 py-1.5 rounded-lg">Call</a>
          <button type="button" onclick="openLeadChat('${ph}','${sn}')" class="bg-emerald-600 text-white text-xs font-semibold px-2.5 py-1.5 rounded-lg">💬 Chat</button>
          <button type="button" onclick="remindLeadVisit('${ph}','${sn}','${String(l.visit_date || '-').replace(/'/g, '')}')" class="bg-amber-100 text-amber-900 text-xs font-bold px-2.5 py-1.5 rounded-lg">🔔 Remind</button>
          <button type="button" onclick="deleteLead(${l.row},'${ph}','${sn}')" class="bg-rose-100 text-rose-700 text-xs font-semibold px-2.5 py-1.5 rounded-lg ml-auto">🗑️</button>
        </div>
      </div>`;
    }).join("") || `<div class="col-span-2 text-center py-8 text-slate-400">No leads found.</div>`;
  }

  async function quickUpdateLead(row, field, val, fallback) {
    const payload = {
      pwd: crmPwd,
      row,
      status: field === "status" ? val : fallback,
      temperature: field === "temperature" ? val : fallback
    };
    await fetch("/api/leads/update", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    loadLeads();
  }

  async function remindLeadVisit(phone, name, visitDate) {
    const res = await fetch("/api/leads/remind", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pwd: crmPwd, phone, name, visit_date: visitDate })
    });
    const d = await res.json();
    alert(d.status === "sent" ? `✅ Reminder sent to ${name}!` : "Reminder queued/checked.");
  }
  async function deleteLead(row, phone, name) { if (!confirm(`Delete ${name}?`)) return; await fetch("/api/leads/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, row, phone }) }); loadLeads(); }
  function openAddModal() { document.getElementById("addModal").classList.remove("hidden"); }
  function closeAddModal() { document.getElementById("addModal").classList.add("hidden"); }
  async function saveNewLead() {
    await fetch("/api/leads/add", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, name: document.getElementById("mName").value, phone: document.getElementById("mPhone").value, requirement: document.getElementById("mReq").value, budget: document.getElementById("mBudget").value, temperature: document.getElementById("mTemp").value, source: document.getElementById("mSource").value, visit_date: document.getElementById("mVisit").value, notes: document.getElementById("mNotes").value }) });
    closeAddModal(); loadLeads();
  }
  function exportLeadsCSV() {
    const csv = ["Name,Phone,Req,Budget,Source,Status", ...allLeads.map(l => `"${l.name}","${l.phone}","${l.requirement}","${l.budget}","${l.source}","${l.status}"`)].join("\\n");
    const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" })); a.download = "Avisha_Leads.csv"; a.click();
  }
  async function sendDailyReport() { if (!confirm("Send Daily Report?")) return; const d = await (await fetch(`/api/daily-report?pwd=${encodeURIComponent(crmPwd)}`)).json(); alert(d.status === "sent" ? "✅ Report sent!" : d.report); }
  async function runDailyBackup() { if (!confirm("Save today's backup to Avisha Daily Backups folder?")) return; const d = await (await fetch(`/api/daily-backup?pwd=${encodeURIComponent(crmPwd)}`)).json(); alert(d.status === "ok" ? `✅ Backup sent: ${d.sheet_title} (${d.folder})` : (d.error || "Backup triggered")); }
  function openToastChat() { document.getElementById("toastBanner").classList.add("hidden"); if (toastPhone) openLeadChat(toastPhone, toastName); }
</script>
</body>
</html>"""
    return HTMLResponse(content=html_content)


# ---------------------------------------------------------
# 7. FULL CUSTOMER INQUIRY FORM & PRINTABLE QR (60-DAY DUP CHECK)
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
    cp_name, cp_firm = str(body.get("cp_name", "")).strip(), str(body.get("cp_firm", "")).strip()
    cp_phone = re.sub(r"\D", "", str(body.get("cp_phone", "")))
    if source_bucket == "Channel_Partner" and (not cp_name or not cp_firm or len(cp_phone) < 10):
        return JSONResponse(content={"error": "CP Name, Firm Name, and 10-digit CP Mobile are required."}, status_code=400)
    source_label = f"CP - {cp_name} ({cp_firm})" if source_bucket == "Channel_Partner" else source_raw

    dup_info = check_60day_duplicate(cust_phone, await fetch_leads_from_sheet())
    notes_parts = []
    if dup_info:
        notes_parts.append(f"⚠️ DUPLICATE LEAD (Existing: {dup_info['prev_source']} on {dup_info['prev_date']})")
    if body.get("area"):
        notes_parts.append(f"Area: {body['area']}")
    if body.get("floor_band"):
        notes_parts.append(f"Floor: {body['floor_band']}")
    if source_bucket == "Channel_Partner":
        notes_parts.append(f"CP: {cp_name} | Firm: {cp_firm} | Ph: {cp_phone}")
    if body.get("notes"):
        notes_parts.append(str(body["notes"]).strip())
    final_notes = " | ".join(notes_parts) or "-"

    await sync_lead_to_sheet({
        "action": "upsert", "name": cust_name, "phone": cust_phone,
        "requirement": body.get("requirement", "2 BHK"), "budget": body.get("budget", "-"),
        "campaign": source_label, "source_bucket": source_bucket,
        "visit_date": body.get("visit_date", now_ist_str()),
        "lead_status": "Site Visit Done", "temperature": "Hot", "notes": final_notes,
    })

    # Log inquiry into WhatsApp CRM Chat Inbox & Chats sheet so it appears in CRM Chat tab
    inbox_summary = (
        f"📋 Form Inquiry ({source_label})\n"
        f"🏠 {body.get('requirement', '2 BHK')} | Budget: {body.get('budget', '-')}"
        + (f"\n📝 {final_notes}" if final_notes != "-" else "")
    )
    log_chat_message(cust_phone, cust_name, "customer", inbox_summary)

    # Send confirmation + brochure to customer on WhatsApp (if Cloud API configured)
    welcome_msg = (
        f"Thank you for visiting *AVISHA by WER1 Group*, *{cust_name}*! 🙏\n\n"
        f"We have registered your inquiry for *{body.get('requirement', '2 BHK')}*. "
        f"Our sales executive will connect with you shortly."
    )
    sent_cust = await send_whatsapp_text(cust_phone, welcome_msg, sender_role="bot")
    if sent_cust:
        await send_brochure(cust_phone, "en")

    admin_ph = re.sub(r"\D", "", ADMIN_ALERT_PHONE)
    if len(admin_ph) == 10:
        admin_ph = "91" + admin_ph
    if admin_ph:
        dup_banner = f"🚨 *60-DAY DUPLICATE ALERT!* Existing: *{dup_info['prev_source']}*\n\n" if dup_info else ""
        await send_whatsapp_text(
            admin_ph,
            f"{dup_banner}📋 *New {source_bucket} Inquiry:* {cust_name} (+{cust_phone})\n🏠 {body.get('requirement')} | Budget: {body.get('budget', '-')}\n📣 Source: {source_label}\n📝 {final_notes}",
            sender_role="bot",
            log_to_crm=False,
        )

    return {"status": "ok", "bucket": source_bucket, "duplicate": bool(dup_info), "prev_source": dup_info["prev_source"] if dup_info else ""}


@app.get("/cp-form", response_class=HTMLResponse)
@app.get("/inquiry", response_class=HTMLResponse)
async def customer_inquiry_form():
    return HTMLResponse("""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>AVISHA | Customer Inquiry Form</title>
  <link rel="icon" type="image/png" href="/assets/avisha-logo.png" />
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-[#FCF9F4] min-h-screen flex items-center justify-center p-4">
  <div class="bg-white rounded-3xl shadow-xl border-2 border-[#2B080C] w-full max-w-lg overflow-hidden">
    <div class="bg-[#2B080C] text-white px-5 py-4 flex items-center justify-between border-b-2 border-[#C89B3C]">
      <img src="/assets/avisha-logo.png" class="h-10 object-contain" />
      <div class="text-center">
        <h1 class="text-base font-extrabold tracking-wider">CUSTOMER INQUIRY FORM</h1>
        <p class="text-[10px] text-[#C89B3C] font-semibold">SHREENATH BHAVANA DEVELOPERS • CHINCHWAD</p>
      </div>
      <img src="/assets/wer1-logo.png" class="h-9 object-contain" />
    </div>
    <div class="bg-[#F4E9D8] px-5 py-1.5 flex justify-between text-[10px] font-bold text-[#2B080C]">
      <span>MahaRERA: PR1260002602876</span>
      <a href="/inquiry-qr" target="_blank" class="underline">📱 View / Print QR</a>
    </div>

    <form id="inqForm" onsubmit="submitInquiry(event)" class="p-5 space-y-3 text-sm">
      <div>
        <label class="block text-xs font-bold text-slate-700 mb-1">Visitor Full Name *</label>
        <input id="cName" required type="text" placeholder="Enter Full Name" class="w-full border border-slate-300 rounded-xl px-3 py-2" />
      </div>
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">Mobile / WhatsApp Number *</label>
          <input id="cPhone" required type="tel" pattern="[0-9]{10,12}" placeholder="10-digit Mobile" class="w-full border border-slate-300 rounded-xl px-3 py-2" />
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">Current Residence / Area</label>
          <input id="cArea" type="text" placeholder="e.g. Chinchwad, Akurdi" class="w-full border border-slate-300 rounded-xl px-3 py-2" />
        </div>
      </div>
      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">Flat Configuration *</label>
          <select id="cReq" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="2 BHK (619 sq.ft)">2 BHK (619 sq.ft)</option>
            <option value="2 BHK (640 sq.ft)">2 BHK (640 sq.ft)</option>
            <option value="2.5 BHK (805 sq.ft)">2.5 BHK (805 sq.ft)</option>
            <option value="3 BHK (983 sq.ft)">3 BHK (983 sq.ft)</option>
          </select>
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">Preferred Budget *</label>
          <select id="cBudget" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="70L - 80L">70L - 80L</option>
            <option value="80L - 1 Cr">80L - 1 Cr</option>
            <option value="1 Cr - 1.20 Cr">1 Cr - 1.20 Cr</option>
            <option value="1.20 Cr+">1.20 Cr+</option>
          </select>
        </div>
      </div>
      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">Preferred Floor</label>
          <select id="cFloor" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="Any Floor">Any Floor</option>
            <option value="Lower (1st - 4th)">Lower (1st - 4th)</option>
            <option value="Mid (5th - 8th)">Mid (5th - 8th)</option>
            <option value="Higher (9th - 12th)">Higher (9th - 12th)</option>
          </select>
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">How did you hear about us? *</label>
          <select id="cSource" onchange="toggleCpBox()" class="w-full border-2 border-[#C89B3C] bg-[#FCF9F4] rounded-xl px-3 py-2 font-semibold">
            <option value="Site Hoarding / Walk-in">Site Hoarding / Walk-in</option>
            <option value="Facebook Ad">Facebook Ad</option>
            <option value="Instagram Ad">Instagram Ad</option>
            <option value="WhatsApp">WhatsApp</option>
            <option value="Friend / Family Referral">Friend / Family Referral</option>
            <option value="Channel Partner (CP)">Channel Partner (CP)</option>
          </select>
        </div>
      </div>

      <!-- Conditional Channel Partner Details -->
      <div id="cpBox" class="hidden bg-[#F4E9D8] border border-[#C89B3C] p-3.5 rounded-2xl space-y-2.5">
        <p class="text-xs font-extrabold text-[#2B080C] uppercase">🤝 Channel Partner (CP) Details (Mandatory)</p>
        <input id="cpName" type="text" placeholder="CP Executive Name *" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white" />
        <div class="grid grid-cols-2 gap-2">
          <input id="cpFirm" type="text" placeholder="CP Firm / Agency Name *" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white" />
          <input id="cpPhone" type="tel" placeholder="CP 10-digit Mobile *" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white" />
        </div>
      </div>

      <div>
        <label class="block text-xs font-bold text-slate-700 mb-1">Notes / Specific Requirement</label>
        <textarea id="cNotes" rows="2" placeholder="Optional remarks..." class="w-full border border-slate-300 rounded-xl px-3 py-2"></textarea>
      </div>

      <button id="subBtn" type="submit" class="w-full bg-[#2B080C] hover:bg-[#400F14] text-[#F4E9D8] font-extrabold py-3 rounded-xl shadow-md">Submit Site Inquiry ✓</button>
    </form>

    <div id="okBox" class="hidden p-8 text-center space-y-2">
      <div class="text-5xl">✅</div>
      <h2 class="text-xl font-extrabold text-[#2B080C]">Thank You for Visiting AVISHA!</h2>
      <p id="okSub" class="text-xs text-slate-600">Your inquiry has been registered with Shreenath Bhavana Developers.</p>
      <button onclick="location.reload()" class="mt-3 bg-[#2B080C] text-[#F4E9D8] text-xs font-bold px-4 py-2 rounded-xl">Submit Another Inquiry</button>
    </div>
  </div>
  <script>
    function toggleCpBox() {
      const isCp = document.getElementById("cSource").value === "Channel Partner (CP)";
      document.getElementById("cpBox").classList.toggle("hidden", !isCp);
      ["cpName", "cpFirm", "cpPhone"].forEach(id => document.getElementById(id).required = isCp);
    }
    async function submitInquiry(e) {
      e.preventDefault();
      const btn = document.getElementById("subBtn"); btn.disabled = true; btn.innerText = "Submitting...";
      const res = await fetch("/api/inquiry", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          customer_name: cName.value, customer_phone: cPhone.value, area: cArea.value,
          requirement: cReq.value, budget: cBudget.value, floor_band: cFloor.value,
          source: cSource.value, cp_name: cpName.value, cp_firm: cpFirm.value, cp_phone: cpPhone.value, notes: cNotes.value
        })
      });
      const data = await res.json();
      if (res.status === 200) {
        inqForm.classList.add("hidden"); okBox.classList.remove("hidden");
        if (data.duplicate) okSub.innerText = "Note: This mobile number is already registered in our system (" + data.prev_source + ").";
      } else { btn.disabled = false; btn.innerText = "Submit Site Inquiry ✓"; alert(data.error || "Error submitting form"); }
    }
  </script>
</body>
</html>""")


@app.get("/cp-qr", response_class=HTMLResponse)
@app.get("/inquiry-qr", response_class=HTMLResponse)
async def inquiry_printable_qr(request: Request):
    form_url = str(request.base_url).rstrip("/") + "/inquiry"
    qr_img = f"https://api.qrserver.com/v1/create-qr-code/?size=420x420&data={urllib.parse.quote(form_url, safe='')}"
    return HTMLResponse(f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" /><meta name="viewport" content="width=device-width,initial-scale=1.0" />
  <title>AVISHA | Customer Inquiry QR</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <style>@page {{ size: A4; margin: 0; }} * {{ -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important; }} @media print {{ .no-print {{ display: none !important; }} }}</style>
</head>
<body class="bg-slate-100 min-h-screen flex flex-col items-center justify-center p-6">
  <div class="bg-[#FCF9F4] rounded-3xl border-4 border-[#2B080C] shadow-2xl w-full max-w-md overflow-hidden text-center">
    <div class="bg-[#2B080C] px-6 py-4 flex items-center justify-between border-b-2 border-[#C89B3C]">
      <img src="/assets/avisha-logo.png" class="h-10 object-contain" />
      <img src="/assets/wer1-logo.png" class="h-9 object-contain" />
    </div>
    <div class="p-6 space-y-3">
      <p class="text-xs font-extrabold tracking-widest text-[#C89B3C] uppercase">WELCOME TO AVISHA RESIDENCES</p>
      <h1 class="text-2xl font-extrabold text-[#2B080C]">SCAN FOR SITE INQUIRY</h1>
      <p class="text-xs text-slate-600">2, 2.5 &amp; 3 BHK Residences • Bhoir Colony, Chinchwad, Pune</p>
      <div class="bg-white p-4 rounded-2xl border-2 border-[#C89B3C] inline-block shadow-sm">
        <img src="{qr_img}" class="w-60 h-60 mx-auto" />
      </div>
      <p class="text-[11px] font-bold text-[#2B080C]">SHREENATH BHAVANA DEVELOPERS</p>
      <p class="text-[10px] text-slate-500">Enquiry: 9130109252 / 8975462525 | MahaRERA: PR1260002602876</p>
    </div>
  </div>
  <div class="no-print mt-5 flex gap-3">
    <button onclick="window.print()" class="bg-[#2B080C] text-[#F4E9D8] font-bold text-xs px-5 py-2.5 rounded-xl shadow">🖨️ Print QR Standee</button>
    <a href="/inquiry" class="bg-white border border-slate-300 text-slate-800 font-bold text-xs px-5 py-2.5 rounded-xl">Open Form ↗</a>
  </div>
</body>
</html>""")


# ---------------------------------------------------------
# 8. FULL CHANNEL PARTNER (CP) REGISTRATION & PRINTABLE QR
# ---------------------------------------------------------
@app.post("/api/cp-register")
async def api_cp_register(request: Request):
    body = await request.json()
    cp_name = str(body.get("cp_name", "")).strip()
    firm_name = str(body.get("firm_name", "")).strip()
    rera_no = str(body.get("rera_no", "")).strip()
    cp_phone = re.sub(r"\D", "", str(body.get("cp_phone", "")))
    if len(cp_phone) == 10:
        cp_phone = "91" + cp_phone
    if not cp_name or not firm_name or len(cp_phone) < 10 or not rera_no:
        return JSONResponse(content={"error": "Name, Firm Name, 10-digit Mobile & MahaRERA No. are required."}, status_code=400)

    notes_parts = [f"RERA: {rera_no}", f"Firm: {firm_name}"]
    if body.get("email"):
        notes_parts.append(f"Email: {body['email']}")
    if body.get("office_area"):
        notes_parts.append(f"Office: {body['office_area']}")
    if body.get("team_size"):
        notes_parts.append(f"Team: {body['team_size']}")
    if body.get("notes"):
        notes_parts.append(str(body["notes"]).strip())

    await sync_lead_to_sheet({
        "action": "upsert", "name": f"{cp_name} ({firm_name})", "phone": cp_phone,
        "requirement": "CP Empanelment", "budget": "-", "campaign": "CP Registration",
        "visit_date": now_ist_str(), "lead_status": "New Lead", "temperature": "Warm",
        "notes": " | ".join(notes_parts),
    })

    admin_ph = re.sub(r"\D", "", ADMIN_ALERT_PHONE)
    if len(admin_ph) == 10:
        admin_ph = "91" + admin_ph
    if admin_ph:
        await send_whatsapp_text(admin_ph, f"🤝 *New CP Registered:* {cp_name} ({firm_name})\n📱 +{cp_phone} | RERA: {rera_no}", sender_role="bot", log_to_crm=False)

    return {"status": "ok"}


@app.get("/cp-register", response_class=HTMLResponse)
async def cp_empanelment_page():
    return HTMLResponse("""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" /><meta name="viewport" content="width=device-width,initial-scale=1.0" />
  <title>AVISHA | Channel Partner Registration</title>
  <link rel="icon" type="image/png" href="/assets/avisha-logo.png" />
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-[#FCF9F4] min-h-screen flex items-center justify-center p-4">
  <div class="bg-white rounded-3xl shadow-xl border-2 border-[#2B080C] w-full max-w-lg overflow-hidden">
    <div class="bg-[#2B080C] text-white px-5 py-4 flex items-center justify-between border-b-2 border-[#C89B3C]">
      <img src="/assets/avisha-logo.png" class="h-10 object-contain" />
      <div class="text-center">
        <h1 class="text-sm sm:text-base font-extrabold tracking-wider">CHANNEL PARTNER REGISTRATION</h1>
        <p class="text-[10px] text-[#C89B3C] font-semibold">SHREENATH BHAVANA DEVELOPERS • WER1 GROUP</p>
      </div>
      <img src="/assets/wer1-logo.png" class="h-9 object-contain" />
    </div>
    <div class="bg-[#F4E9D8] px-5 py-1.5 flex justify-between text-[10px] font-bold text-[#2B080C]">
      <span>MahaRERA: PR1260002602876</span>
      <a href="/cp-register-qr" target="_blank" class="underline">📱 View / Print CP QR</a>
    </div>

    <form id="cpForm" onsubmit="submitCp(event)" class="p-5 space-y-3 text-sm">
      <div>
        <label class="block text-xs font-bold text-slate-700 mb-1">Authorized Person Name *</label>
        <input id="pName" required placeholder="Full Name" class="w-full border border-slate-300 rounded-xl px-3 py-2" />
      </div>
      <div>
        <label class="block text-xs font-bold text-slate-700 mb-1">Firm / Agency Name *</label>
        <input id="pFirm" required placeholder="Agency / Company Name" class="w-full border border-slate-300 rounded-xl px-3 py-2" />
      </div>
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">Mobile / WhatsApp *</label>
          <input id="pPhone" required type="tel" pattern="[0-9]{10,12}" placeholder="10-digit Mobile" class="w-full border border-slate-300 rounded-xl px-3 py-2" />
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">Email ID</label>
          <input id="pEmail" type="email" placeholder="email@agency.com" class="w-full border border-slate-300 rounded-xl px-3 py-2" />
        </div>
      </div>
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">MahaRERA Reg. No. *</label>
          <input id="pRera" required placeholder="A52100XXXXXX" class="w-full border-2 border-[#C89B3C] bg-[#FCF9F4] rounded-xl px-3 py-2 uppercase font-bold" />
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">Office Area / City</label>
          <input id="pArea" placeholder="e.g. Chinchwad, Wakad" class="w-full border border-slate-300 rounded-xl px-3 py-2" />
        </div>
      </div>
      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">Sales Team Size</label>
          <select id="pTeam" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="Individual">Individual</option>
            <option value="2 - 5 Members">2 - 5 Members</option>
            <option value="5 - 15 Members">5 - 15 Members</option>
            <option value="15+ Members">15+ Members</option>
          </select>
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">Notes</label>
          <input id="pNotes" placeholder="Optional" class="w-full border border-slate-300 rounded-xl px-3 py-2" />
        </div>
      </div>
      <button id="cpBtn" type="submit" class="w-full bg-[#2B080C] hover:bg-[#400F14] text-[#F4E9D8] font-extrabold py-3 rounded-xl shadow-md">Register as Channel Partner ✓</button>
    </form>

    <div id="cpOk" class="hidden p-8 text-center space-y-2">
      <div class="text-5xl">🤝</div>
      <h2 class="text-xl font-extrabold text-[#2B080C]">CP Empanelment Successful!</h2>
      <p class="text-xs text-slate-600">Welcome to AVISHA by WER1 Group. Our sales team will connect with you shortly.</p>
    </div>
  </div>
  <script>
    async function submitCp(e) {
      e.preventDefault();
      const btn = document.getElementById("cpBtn"); btn.disabled = true; btn.innerText = "Registering...";
      const res = await fetch("/api/cp-register", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cp_name: pName.value, firm_name: pFirm.value, cp_phone: pPhone.value, email: pEmail.value, rera_no: pRera.value, office_area: pArea.value, team_size: pTeam.value, notes: pNotes.value })
      });
      const data = await res.json();
      if (res.status === 200) { cpForm.classList.add("hidden"); cpOk.classList.remove("hidden"); }
      else { btn.disabled = false; btn.innerText = "Register as Channel Partner ✓"; alert(data.error || "Error"); }
    }
  </script>
</body>
</html>""")


@app.get("/cp-register-qr", response_class=HTMLResponse)
async def cp_register_printable_qr(request: Request):
    cp_url = str(request.base_url).rstrip("/") + "/cp-register"
    qr_img = f"https://api.qrserver.com/v1/create-qr-code/?size=420x420&data={urllib.parse.quote(cp_url, safe='')}"
    return HTMLResponse(f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" /><meta name="viewport" content="width=device-width,initial-scale=1.0" />
  <title>AVISHA | CP Registration QR</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <style>@page {{ size: A4; margin: 0; }} * {{ -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important; }} @media print {{ .no-print {{ display: none !important; }} }}</style>
</head>
<body class="bg-slate-100 min-h-screen flex flex-col items-center justify-center p-6">
  <div class="bg-[#FCF9F4] rounded-3xl border-4 border-[#2B080C] shadow-2xl w-full max-w-md overflow-hidden text-center">
    <div class="bg-[#2B080C] px-6 py-4 flex items-center justify-between border-b-2 border-[#C89B3C]">
      <img src="/assets/avisha-logo.png" class="h-10 object-contain" />
      <img src="/assets/wer1-logo.png" class="h-9 object-contain" />
    </div>
    <div class="p-6 space-y-3">
      <p class="text-xs font-extrabold tracking-widest text-[#C89B3C] uppercase">SHREENATH BHAVANA DEVELOPERS</p>
      <h1 class="text-2xl font-extrabold text-[#2B080C]">CHANNEL PARTNER REGISTRATION</h1>
      <p class="text-xs text-slate-600">Scan to register your agency &amp; MahaRERA details with AVISHA</p>
      <div class="bg-white p-4 rounded-2xl border-2 border-[#C89B3C] inline-block shadow-sm">
        <img src="{qr_img}" class="w-60 h-60 mx-auto" />
      </div>
      <p class="text-[10px] text-slate-500">Enquiry: 9130109252 / 8975462525 | MahaRERA: PR1260002602876</p>
    </div>
  </div>
  <div class="no-print mt-5 flex gap-3">
    <button onclick="window.print()" class="bg-[#2B080C] text-[#F4E9D8] font-bold text-xs px-5 py-2.5 rounded-xl shadow">🖨️ Print CP QR Standee</button>
    <a href="/cp-register" class="bg-white border border-slate-300 text-slate-800 font-bold text-xs px-5 py-2.5 rounded-xl">Open CP Form ↗</a>
  </div>
</body>
</html>""")
