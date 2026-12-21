import os
import re
import json
import asyncio
import urllib.parse
import sqlite3
import base64
import httpx
import requests
from datetime import datetime, timezone, timedelta
from fastapi import FastAPI, Request, Query, UploadFile, File, Form
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, FileResponse, Response

from ai_assistant import answer_buyer_chat, build_followup_summary, parse_erp_message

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
SUMMARY_TO_NUMBERS = os.getenv("SUMMARY_TO_NUMBERS", "")
DAILY_BACKUP_FOLDER = os.getenv("DAILY_BACKUP_FOLDER", "Avisha Daily Backups")
ERP_SHEET_WEBHOOK_URL = os.getenv("ERP_SHEET_WEBHOOK_URL", "")
ERP_ADMIN_PHONES = os.getenv("ERP_ADMIN_PHONES", "918975462525,919130109252")
ERP_COMMANDS = ("IN ", "OUT ", "PAY ", "EXP ", "SALE ", "DEMAND ", "CONT ")
ERP_AI_HINTS = ("8MM", "12MM", "16MM", "CEMENT", "STEEL", "REBAR", "MARKETING", "META ADS", "RERA", "SANCTION")

IST = timezone(timedelta(hours=5, minutes=30))

# In-memory stores (synced with Google Sheet + SQLite)
user_sessions = {}
chat_threads = {}
message_counter = 0
chats_hydrated = False
calling_list_cache = []
calling_hydrated = False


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
        for ph, name, paused, last_time, last_seq, unread in cur.fetchall():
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


def now_ist_str():
    return datetime.now(IST).strftime("%d-%b-%Y, %I:%M %p")


def short_ist_time():
    return datetime.now(IST).strftime("%I:%M %p")


def get_summary_targets() -> list:
    raw = SUMMARY_TO_NUMBERS.strip() or DAILY_REPORT_PHONES.strip() or ADMIN_ALERT_PHONE.strip()
    out = []
    for p in raw.split(","):
        clean_p = re.sub(r"\D", "", p.strip())
        if len(clean_p) == 10:
            clean_p = "91" + clean_p
        if clean_p and clean_p not in out:
            out.append(clean_p)
    return out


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


def _post_erp_webhook_sync(payload: dict) -> dict:
    resp = requests.post(ERP_SHEET_WEBHOOK_URL, json=payload, timeout=20)
    try:
        return resp.json()
    except Exception:
        return {"status": "ok", "reply": "ERP entry synced."}


@app.on_event("startup")
async def on_startup():
    db_load_threads()


@app.get("/")
async def home():
    return {"status": "running", "project": "AVISHA by WER1 Group", "crm_url": "/crm"}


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

                    # 1. ERP AI Command Router (Admin/Supervisor only)
                    erp_admins = [re.sub(r"\D", "", p) for p in ERP_ADMIN_PHONES.split(",") if p.strip()]
                    upper_txt = text_body.upper()
                    is_erp_msg = clean_ph in erp_admins and (
                        upper_txt.startswith(ERP_COMMANDS) or any(h in upper_txt for h in ERP_AI_HINTS)
                    )
                    if ERP_SHEET_WEBHOOK_URL and is_erp_msg:
                        try:
                            parsed = await asyncio.to_thread(parse_erp_message, text_body)
                            payload = (
                                {"raw": text_body, "parsed": parsed}
                                if parsed.get("type") in ("IN", "OUT", "PAY", "EXP")
                                else {"action": "erp_whatsapp", "message": text_body}
                            )
                            erp_data = await asyncio.to_thread(_post_erp_webhook_sync, payload)
                            reply_txt = erp_data.get("reply") or f"✅ ERP saved ({parsed.get('type', 'OK')}): {parsed.get('material') or parsed.get('category') or text_body}"
                        except Exception as erp_err:
                            reply_txt = f"❌ ERP sync error: {erp_err}"
                        await send_whatsapp_text(from_phone, reply_txt, sender_role="bot", log_to_crm=False)
                        continue

                    # Admin alert for non-admin messages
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

                    await process_bot_conversation(from_phone, profile_name, text_body, button_id)
    except Exception as e:
        print("Webhook Error:", e)
    return JSONResponse(content={"status": "received"}, status_code=200)


async def process_bot_conversation(phone: str, name: str, text: str, button_id: str):
    session = user_sessions.get(phone, {"step": "start", "name": name, "req": "-", "budget": "-", "lang": "en"})
    lower_text = text.lower()
    lang = session.get("lang", "en")

    if button_id in ["lang_en", "lang_mr", "lang_hi"] or lower_text in ["english", "मराठी", "marathi", "हिंदी", "hindi"]:
        lang = "mr" if (button_id == "lang_mr" or lower_text in ["मराठी", "marathi"]) else ("hi" if (button_id == "lang_hi" or lower_text in ["हिंदी", "hindi"]) else "en")
        session["lang"], session["step"] = lang, "asked_bhk"
        user_sessions[phone] = session
        await send_whatsapp_buttons(phone, f"Welcome to *AVISHA by WER1 Group*, *{name}*! Select BHK:", [
            {"id": "req_2bhk", "title": "2 BHK"}, {"id": "req_2_5bhk", "title": "2.5 BHK"}, {"id": "req_3bhk", "title": "3 BHK"},
        ])
        return

    if button_id.startswith("vdate_") or button_id.startswith("slot_") or button_id in ["req_2bhk", "req_2_5bhk", "req_3bhk", "bud_70_80", "bud_80_1cr", "bud_1cr_120", "call_me", "pick_visit_date"]:
        await send_whatsapp_text(phone, "Thank you! Our Avisha team has noted your selection and will share details shortly.")
        return

    # Natural Buyer Q&A via Gemini AI
    recent_msgs = chat_threads.get(re.sub(r"\D", "", phone), {}).get("messages", [])[-6:]
    recent_chat = "\n".join([f"{m.get('sender')}: {m.get('text')}" for m in recent_msgs])
    ai_reply = await asyncio.to_thread(answer_buyer_chat, name, text, recent_chat)
    await send_whatsapp_text(phone, ai_reply, sender_role="bot")


@app.post("/api/followup-digest")
async def api_followup_digest(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    leads = body.get("leads") or []
    targets = get_summary_targets()
    if not targets:
        return JSONResponse(content={"error": "No SUMMARY_TO_NUMBERS configured"}, status_code=400)
    digest_text = await asyncio.to_thread(build_followup_summary, leads)
    sent = 0
    for ph in targets:
        if await send_whatsapp_text(ph, digest_text, sender_role="bot", log_to_crm=False):
            sent += 1
    return {"status": "sent", "sent_count": sent, "targets": targets, "digest": digest_text}
