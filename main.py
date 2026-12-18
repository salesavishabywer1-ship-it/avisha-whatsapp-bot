import os
import re
import json
import asyncio
import urllib.parse
import httpx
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
# Fakta 1 Admin number (Live messages & leads alerts sathi)
ADMIN_ALERT_PHONE = os.getenv("ADMIN_ALERT_PHONE", "")
# 3 Numbers comma ne separate (Fakta roj ratri 9:00 PM Daily Report sathi)
DAILY_REPORT_PHONES = os.getenv("DAILY_REPORT_PHONES", "")

IST = timezone(timedelta(hours=5, minutes=30))

# In-memory user session & live chat store (synced with Google Sheet 'Chats' tab)
user_sessions = {}
chat_threads = {}
message_counter = 0
chats_hydrated = False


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
    thread["messages"].append({
        "seq": message_counter,
        "sender": sender,
        "text": text,
        "time": ts,
    })
    if len(thread["messages"]) > 100:
        thread["messages"] = thread["messages"][-100:]

    if persist:
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(save_chat_to_sheet_bg(clean, thread["name"], sender, text, ts))
        except RuntimeError:
            pass


async def hydrate_chats_from_sheet():
    global chats_hydrated, message_counter
    if chats_hydrated or not GOOGLE_SHEET_WEBHOOK_URL:
        return
    try:
        url = f"{GOOGLE_SHEET_WEBHOOK_URL}?action=chats"
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            resp = await client.get(url)
            data = resp.json()
            rows = data.get("chats", [])
            for r in rows:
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


# Multi-language Content Dictionary (Google Calendar removed — Location only)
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
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "messaging_product": "whatsapp",
        "to": to_phone,
        "type": "text",
        "text": {"body": text},
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(url, headers=headers, json=payload)
        return resp.status_code < 400


async def send_whatsapp_buttons(to_phone: str, body_text: str, buttons: list):
    btn_labels = " | ".join([b["title"] for b in buttons[:3]])
    log_chat_message(to_phone, "", "bot", f"{body_text}\n[Options: {btn_labels}]")
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        return
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json",
    }
    btn_payload = [
        {"type": "reply", "reply": {"id": b["id"], "title": b["title"][:20]}}
        for b in buttons[:3]
    ]
    payload = {
        "messaging_product": "whatsapp",
        "to": to_phone,
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": body_text},
            "action": {"buttons": btn_payload},
        },
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        await client.post(url, headers=headers, json=payload)


async def send_whatsapp_list(to_phone: str, body_text: str, button_label: str, section_title: str, rows: list):
    row_titles = " | ".join([r["title"] for r in rows[:6]])
    log_chat_message(to_phone, "", "bot", f"{body_text}\n[List: {row_titles}]")
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        return
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "messaging_product": "whatsapp",
        "to": to_phone,
        "type": "interactive",
        "interactive": {
            "type": "list",
            "body": {"text": body_text},
            "action": {
                "button": button_label[:20],
                "sections": [{"title": section_title[:24], "rows": rows[:10]}],
            },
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
        rows.append({
            "id": f"vdate_{date_val}",
            "title": f"{day_name}, {d.strftime('%d %b')}"[:24],
            "description": date_val,
        })
    prompt = "📅 Please select your preferred *Site Visit Date*:"
    btn = "Choose Date"
    if lang == "mr":
        prompt = "📅 कृपया आपली पसंतीची *साइट व्हिजिट तारीख* निवडा:"
        btn = "तारीख निवडा"
    elif lang == "hi":
        prompt = "📅 कृपया अपनी पसंदीदा *साइट विज़िट तारीख* चुनें:"
        btn = "तारीख चुनें"
    await send_whatsapp_list(to_phone, prompt, btn, "Available Dates", rows)


async def send_time_picker(to_phone: str, selected_date: str, lang: str = "en"):
    slots = [
        ("slot_10_12", "10:00 AM - 12:00 PM", "Morning Visit"),
        ("slot_12_02", "12:00 PM - 2:00 PM", "Mid-day Visit"),
        ("slot_03_05", "3:00 PM - 5:00 PM", "Afternoon Visit"),
        ("slot_05_07", "5:00 PM - 7:00 PM", "Evening Visit"),
    ]
    rows = [{"id": s[0], "title": s[1], "description": s[2]} for s in slots]
    prompt = f"⏰ Great! Now choose a *Time Slot* for *{selected_date}*:"
    btn = "Choose Time"
    if lang == "mr":
        prompt = f"⏰ उत्तम! आता *{selected_date}* साठी *वेळ* निवडा:"
        btn = "वेळ निवडा"
    elif lang == "hi":
        prompt = f"⏰ बढ़िया! अब *{selected_date}* के लिए *समय* चुनें:"
        btn = "समय चुनें"
    await send_whatsapp_list(to_phone, prompt, btn, "Time Slots", rows)


async def send_brochure(to_phone: str, lang: str = "en"):
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        return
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
                await client.post(
                    msg_url,
                    headers={**auth_headers, "Content-Type": "application/json"},
                    json=payload,
                )
                return

    if BROCHURE_PDF_URL:
        await send_whatsapp_text(to_phone, t["brochure_fallback"].format(url=BROCHURE_PDF_URL))
    else:
        await send_whatsapp_text(to_phone, t["brochure_pending"])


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
            data = resp.json()
            return data.get("leads", [])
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


# ---------------------------------------------------------
# 1. HEALTH CHECK, APP ICON & PWA MANIFEST
# ---------------------------------------------------------
@app.get("/")
async def home():
    return {
        "status": "running",
        "project": "AVISHA by WER1 Group",
        "crm_url": "/crm",
        "inquiry_form": "/inquiry",
        "cp_form": "/cp-form",
        "cp_qr": "/cp-qr",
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
        entries = data.get("entry", [])
        for entry in entries:
            for change in entry.get("changes", []):
                value = change.get("value", {})
                messages = value.get("messages", [])
                contacts = value.get("contacts", [])
                profile_name = (
                    contacts[0].get("profile", {}).get("name", "WhatsApp Lead")
                    if contacts
                    else "WhatsApp Lead"
                )

                for msg in messages:
                    from_phone = msg.get("from", "")
                    msg_type = msg.get("type", "")
                    text_body = ""
                    button_id = ""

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

                    # Live alerts FAKTA 1 ADMIN_ALERT_PHONE var jatil
                    clean_ph = re.sub(r"\D", "", from_phone)
                    admin_ph = re.sub(r"\D", "", ADMIN_ALERT_PHONE)
                    if len(admin_ph) == 10:
                        admin_ph = "91" + admin_ph

                    if admin_ph and clean_ph != admin_ph:
                        alert_msg = (
                            f"🔔 *New Message on Avisha Bot!*\n"
                            f"👤 *Name:* {profile_name}\n"
                            f"📱 *Phone:* +{clean_ph}\n"
                            f"💬 *Msg:* {text_body}\n\n"
                            f"👉 Open CRM: https://avisha-whatsapp-bot.onrender.com/crm"
                        )
                        await send_whatsapp_text(admin_ph, alert_msg, sender_role="bot", log_to_crm=False)

                    if chat_threads.get(clean_ph, {}).get("bot_paused"):
                        continue

                    await process_bot_conversation(from_phone, profile_name, text_body, button_id)
    except Exception as e:
        print("Webhook Error:", e)

    return JSONResponse(content={"status": "received"}, status_code=200)


async def process_bot_conversation(phone: str, name: str, text: str, button_id: str):
    session = user_sessions.get(
        phone, {"step": "start", "name": name, "req": "-", "budget": "-", "lang": "en"}
    )
    lower_text = text.lower()
    lang = session.get("lang", "en")
    t = MESSAGES.get(lang, MESSAGES["en"])

    # A. Handle Date Selection (List Reply)
    if button_id.startswith("vdate_"):
        selected_date = button_id.replace("vdate_", "").strip()
        session["visit_date"] = selected_date
        session["step"] = "picked_date"
        user_sessions[phone] = session
        await send_time_picker(phone, selected_date, lang)
        return

    # B. Handle Time Slot Selection (List Reply)
    if button_id.startswith("slot_"):
        date_str = session.get("visit_date", (datetime.now(IST) + timedelta(days=1)).strftime("%d %b %Y"))
        time_slot = text or "10:00 AM - 12:00 PM"
        visit_full = f"{date_str}, {time_slot}"

        await sync_lead_to_sheet({
            "action": "upsert",
            "name": session.get("name", name),
            "phone": phone,
            "requirement": session.get("req", "-"),
            "budget": session.get("budget", "-"),
            "visit_date": visit_full,
            "lead_status": "Site Visit Scheduled",
            "temperature": "Hot",
            "notes": f"Booked Slot: {visit_full} ({lang.upper()})",
        })
        session["step"] = "completed"
        user_sessions[phone] = session

        await send_whatsapp_text(
            phone,
            t["confirmed_visit"].format(
                date_str=date_str,
                time_slot=time_slot,
                maps_url=SITE_MAPS_URL,
            ),
        )
        return

    # C. Trigger Site Visit Date Picker
    if button_id in ["pick_visit_date", "visit_weekend", "visit_tomorrow"] or "visit" in lower_text or "व्हिजिट" in lower_text or "विज़िट" in lower_text:
        await send_date_picker(phone, lang)
        return

    # D. Callback Request
    if button_id == "call_me":
        await sync_lead_to_sheet({
            "action": "upsert",
            "name": session.get("name", name),
            "phone": phone,
            "requirement": session.get("req", "-"),
            "budget": session.get("budget", "-"),
            "lead_status": "Contacted",
            "temperature": "Hot",
            "notes": f"Requested Callback ({lang.upper()})",
        })
        await send_whatsapp_text(phone, t["confirmed_call"])
        return

    # E. Language Selection
    if button_id in ["lang_en", "lang_mr", "lang_hi"] or lower_text in ["english", "मराठी", "marathi", "हिंदी", "hindi"]:
        if button_id == "lang_mr" or lower_text in ["मराठी", "marathi"]:
            lang = "mr"
        elif button_id == "lang_hi" or lower_text in ["हिंदी", "hindi"]:
            lang = "hi"
        else:
            lang = "en"
        session["lang"] = lang
        session["step"] = "asked_bhk"
        user_sessions[phone] = session
        t = MESSAGES[lang]
        await send_whatsapp_buttons(
            phone,
            t["ask_bhk"].format(name=session["name"]),
            [
                {"id": "req_2bhk", "title": "2 BHK"},
                {"id": "req_2_5bhk", "title": "2.5 BHK"},
                {"id": "req_3bhk", "title": "3 BHK"},
            ],
        )
        return

    # F. BHK Selection
    if button_id in ["req_2bhk", "req_2_5bhk", "req_3bhk"] or any(k in lower_text for k in ["2 bhk", "2bhk", "2.5", "3 bhk", "3bhk"]):
        if "2.5" in lower_text or button_id == "req_2_5bhk":
            req = "2.5 BHK"
        elif "3" in lower_text or button_id == "req_3bhk":
            req = "3 BHK"
        else:
            req = "2 BHK"
        session["req"] = req
        session["step"] = "asked_budget"
        user_sessions[phone] = session
        await sync_lead_to_sheet({
            "action": "upsert",
            "name": session["name"],
            "phone": phone,
            "requirement": req,
            "campaign": "WhatsApp Bot",
            "lead_status": "New Lead",
            "temperature": "Warm",
            "notes": f"Selected {req} ({lang.upper()})",
        })
        await send_whatsapp_buttons(
            phone,
            t["ask_budget"].format(name=session["name"], req=req),
            [
                {"id": "bud_70_80", "title": "70L - 80L"},
                {"id": "bud_80_1cr", "title": "80L - 1 Cr"},
                {"id": "bud_1cr_120", "title": "1 Cr - 1.20 Cr"},
            ],
        )
        return

    # G. Budget Selection
    if button_id in ["bud_70_80", "bud_80_1cr", "bud_1cr_120"] or session.get("step") == "asked_budget":
        if button_id == "bud_70_80" or "70" in lower_text:
            budget = "70L - 80L"
        elif button_id == "bud_80_1cr" or "80" in lower_text:
            budget = "80L - 1 Cr"
        elif button_id == "bud_1cr_120" or "1.20" in lower_text or "1 cr" in lower_text:
            budget = "1 Cr - 1.20 Cr"
        else:
            budget = text if text else "70L - 80L"
        session["budget"] = budget
        session["step"] = "asked_visit"
        user_sessions[phone] = session
        await sync_lead_to_sheet({
            "action": "upsert",
            "name": session["name"],
            "phone": phone,
            "requirement": session.get("req", "-"),
            "budget": budget,
            "campaign": "WhatsApp Bot",
            "lead_status": "New Lead",
            "temperature": "Hot",
            "notes": f"Config: {session.get('req', '-')} | Budget: {budget} ({lang.upper()})",
        })
        await send_brochure(phone, lang)
        await send_whatsapp_buttons(
            phone,
            t["brochure_sent"].format(name=session["name"], req=session.get("req", "-"), budget=budget),
            [
                {"id": "pick_visit_date", "title": t["btn_pick_date"]},
                {"id": "call_me", "title": t["btn_call"]},
            ],
        )
        return

    # H. Brochure Keyword
    if "brochure" in lower_text or "pdf" in lower_text or button_id == "get_brochure":
        await sync_lead_to_sheet({
            "action": "upsert",
            "name": session["name"],
            "phone": phone,
            "campaign": "WhatsApp Bot",
            "notes": f"Requested Brochure ({lang.upper()})",
        })
        await send_brochure(phone, lang)
        return

    # I. Welcome / Language Prompt
    session["step"] = "asked_lang"
    session["name"] = name
    user_sessions[phone] = session
    await sync_lead_to_sheet({
        "action": "upsert",
        "name": name,
        "phone": phone,
        "campaign": "WhatsApp Bot",
        "lead_status": "New Lead",
        "temperature": "Warm",
    })
    lang_welcome = (
        f"Welcome to *AVISHA by WER1 Group*, *{name}*! 🙏\n\n"
        "Please select your preferred language:\n"
        "कृपया आपली भाषा निवडा / कृपया अपनी भाषा चुनें:"
    )
    await send_whatsapp_buttons(
        phone,
        lang_welcome,
        [
            {"id": "lang_en", "title": "English"},
            {"id": "lang_mr", "title": "मराठी"},
            {"id": "lang_hi", "title": "हिंदी"},
        ],
    )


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
                    value = change.get("value", {})
                    leadgen_id = value.get("leadgen_id")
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

    field_data = data.get("field_data", [])
    lead_name, lead_phone, lead_req, lead_budget = "Meta Ad Lead", "", "-", "-"
    for item in field_data:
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
        "action": "upsert",
        "name": lead_name,
        "phone": lead_phone,
        "requirement": lead_req,
        "budget": lead_budget,
        "campaign": "Meta Lead Ad",
        "lead_status": "New Lead",
        "temperature": "Warm",
        "notes": f"Lead ID: {leadgen_id}",
    })
    if lead_phone:
        await send_whatsapp_text(
            lead_phone,
            f"Thank you for inquiring about *AVISHA by WER1 Group*, *{lead_name}*! 🙏\n\nWe have shared the project E-Brochure below. Our sales executive will connect with you shortly.",
        )
        await send_brochure(lead_phone, "en")


# ---------------------------------------------------------
# 4. DAILY SUMMARY REPORT (3 NUMBERS) & SITE VISIT REMINDER
# ---------------------------------------------------------
@app.get("/api/daily-report")
async def api_daily_report(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    leads = await fetch_leads_from_sheet()
    inv = await fetch_inventory_from_sheet()

    total_leads = len(leads)
    hot_leads = sum(1 for l in leads if l.get("temperature") == "Hot")
    new_leads = sum(1 for l in leads if l.get("lead_status") == "New Lead")
    visits = sum(1 for l in leads if "Site Visit" in str(l.get("lead_status", "")))
    booked_leads = sum(1 for l in leads if l.get("lead_status") == "Booked")

    inv_avail = sum(1 for f in inv if f.get("status") == "Available")
    inv_hold = sum(1 for f in inv if f.get("status") == "Hold")
    inv_booked = sum(1 for f in inv if f.get("status") == "Booked")

    report_text = (
        f"📊 *AVISHA Daily Summary Report*\n"
        f"📅 _{now_ist_str()}_\n\n"
        f"*Leads Overview:*\n"
        f"• Total Leads: *{total_leads}*\n"
        f"• 🔥 Hot Leads: *{hot_leads}*\n"
        f"• 🆕 New Leads: *{new_leads}*\n"
        f"• 📍 Site Visits: *{visits}*\n"
        f"• 🏆 Booked: *{booked_leads}*\n\n"
        f"*48-Flat Inventory:*\n"
        f"• ✅ Available: *{inv_avail}*\n"
        f"• ⏳ Hold: *{inv_hold}*\n"
        f"• 🔒 Booked/Sold: *{inv_booked}*\n\n"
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
        ok = await send_whatsapp_text(ph, report_text, sender_role="bot", log_to_crm=False)
        if ok:
            sent_count += 1

    return {
        "status": "sent" if sent_count > 0 else "no_phones",
        "sent_count": sent_count,
        "report": report_text,
    }


@app.post("/api/leads/remind")
async def api_send_visit_reminder(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = re.sub(r"\D", "", str(body.get("phone", "")))
    if len(phone) == 10:
        phone = "91" + phone
    name = body.get("name", "Sir/Madam")
    visit_date = body.get("visit_date", "-")
    if not phone:
        return JSONResponse(content={"error": "Missing phone"}, status_code=400)

    if visit_date and visit_date != "-":
        msg = (
            f"Hello *{name}*! 🙏\n\n"
            f"This is a friendly reminder for your upcoming *Site Visit* at *AVISHA by WER1 Group*:\n"
            f"📅 *Schedule:* {visit_date}\n"
            f"📍 *Google Maps Location:* {SITE_MAPS_URL}\n\n"
            f"Looking forward to welcoming you! Feel free to reply if you need any help with directions."
        )
    else:
        msg = (
            f"Hello *{name}*! 🙏\n\n"
            f"Thank you for your interest in *AVISHA by WER1 Group* (2, 2.5 & 3 BHK Residences, Chinchwad).\n"
            f"Would you like to visit our site this week? Reply *Visit* to book your preferred date & time slot!\n\n"
            f"📍 *Location:* {SITE_MAPS_URL}"
        )
    ok = await send_whatsapp_text(phone, msg, sender_role="agent")
    return {"status": "sent" if ok else "failed"}


# ---------------------------------------------------------
# 5. CUSTOM WEB APP CRM, INVENTORY & LIVE WHATSAPP API
# ---------------------------------------------------------
@app.get("/api/leads")
async def api_get_leads(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    leads = await fetch_leads_from_sheet()
    return {"leads": leads}


@app.get("/api/inventory")
async def api_get_inventory(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    inv = await fetch_inventory_from_sheet()
    return {"inventory": inv}


@app.post("/api/inventory/update")
async def api_update_inventory(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    res = await sync_lead_to_sheet({
        "action": "update_inventory",
        "row": body.get("row"),
        "status": body.get("status"),
        "buyer_name": body.get("buyer_name", ""),
        "buyer_phone": body.get("buyer_phone", ""),
        "booking_date": body.get("booking_date", ""),
        "price_token": body.get("price_token", ""),
        "notes": body.get("notes", ""),
    })
    return res


@app.get("/api/chats")
async def api_get_chats(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    if not chats_hydrated:
        await hydrate_chats_from_sheet()
    sorted_threads = sorted(
        chat_threads.values(),
        key=lambda x: x.get("last_seq", 0),
        reverse=True,
    )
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


@app.post("/api/chats/send")
async def api_send_chat(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = re.sub(r"\D", "", body.get("phone", ""))
    if len(phone) == 10:
        phone = "91" + phone
    message = body.get("message", "").strip()
    if not phone or not message:
        return JSONResponse(content={"error": "Missing phone or message"}, status_code=400)
    if phone in chat_threads:
        chat_threads[phone]["bot_paused"] = True
        chat_threads[phone]["unread"] = 0
    ok = await send_whatsapp_text(phone, message, sender_role="agent")
    return {"status": "sent" if ok else "logged", "thread": chat_threads.get(phone)}


@app.post("/api/chats/send_media")
async def api_send_chat_media(
    pwd: str = Form(""),
    phone: str = Form(""),
    name: str = Form("Lead"),
    caption: str = Form(""),
    file: UploadFile = File(...),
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
    files = {"file": (filename, file_bytes, mime_type)}
    data_form = {"messaging_product": "whatsapp"}

    async with httpx.AsyncClient(timeout=30.0) as client:
        up_resp = await client.post(upload_url, headers=headers, data=data_form, files=files)
        if up_resp.status_code >= 400:
            return JSONResponse(content={"error": "Media upload failed", "details": up_resp.text}, status_code=400)
        media_id = up_resp.json().get("id")
        msg_url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
        if is_image:
            payload = {"messaging_product": "whatsapp", "to": clean_phone, "type": "image", "image": {"id": media_id, "caption": caption}}
        else:
            payload = {"messaging_product": "whatsapp", "to": clean_phone, "type": "document", "document": {"id": media_id, "filename": filename, "caption": caption}}
        send_resp = await client.post(
            msg_url,
            headers={"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"},
            json=payload,
        )

    if clean_phone in chat_threads:
        chat_threads[clean_phone]["bot_paused"] = True
        chat_threads[clean_phone]["unread"] = 0
    label = f"📎 Sent file: {filename}" + (f"\n{caption}" if caption else "")
    log_chat_message(clean_phone, name, "agent", label)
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
    res = await sync_lead_to_sheet({
        "action": "update_status",
        "row": body.get("row"),
        "lead_status": body.get("status"),
        "temperature": body.get("temperature"),
        "budget": body.get("budget"),
        "visit_date": body.get("visit_date"),
        "notes": body.get("notes"),
    })
    return res


@app.post("/api/leads/delete")
async def api_delete_lead(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    clean_phone = re.sub(r"\D", "", str(body.get("phone", "")))
    if clean_phone in chat_threads:
        del chat_threads[clean_phone]
    if clean_phone in user_sessions:
        del user_sessions[clean_phone]
    res = await sync_lead_to_sheet({"action": "delete", "row": body.get("row"), "phone": clean_phone})
    return res


@app.post("/api/leads/add")
async def api_add_lead(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = re.sub(r"\D", "", body.get("phone", ""))
    if len(phone) == 10:
        phone = "91" + phone
    res = await sync_lead_to_sheet({
        "action": "upsert",
        "name": body.get("name", "Walk-in / Call Lead"),
        "phone": phone,
        "requirement": body.get("requirement", "-"),
        "budget": body.get("budget", "-"),
        "campaign": body.get("source", "Manual CRM"),
        "visit_date": body.get("visit_date", "-"),
        "lead_status": body.get("status", "New Lead"),
        "temperature": body.get("temperature", "Warm"),
        "notes": body.get("notes", ""),
    })
    return res


@app.get("/crm", response_class=HTMLResponse)
async def crm_dashboard():
    html_content = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Avisha CRM | Sales, Inventory & WhatsApp</title>
  <link rel="manifest" href="/manifest.json" />
  <link rel="icon" type="image/jpeg" href="/icon.jpeg" />
  <link rel="apple-touch-icon" href="/icon.jpeg" />
  <meta name="theme-color" content="#0f172a" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
  <meta name="apple-mobile-web-app-title" content="Avisha CRM" />
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
</head>
<body class="bg-slate-100 text-slate-800 font-sans">

  <!-- Incoming Message Toast Banner -->
  <div id="toastBanner" onclick="openToastChat()" class="hidden fixed top-4 right-4 left-4 sm:left-auto sm:w-96 bg-emerald-900 text-white p-3.5 rounded-2xl shadow-2xl border-2 border-emerald-400 z-50 cursor-pointer flex items-center justify-between gap-3">
    <div>
      <p class="text-[11px] font-bold uppercase tracking-wider text-emerald-300">🔔 New WhatsApp Message</p>
      <p id="toastTitle" class="font-bold text-sm">Customer</p>
      <p id="toastBody" class="text-xs text-emerald-100 truncate max-w-[240px]">Message text</p>
    </div>
    <span class="bg-emerald-500 text-slate-950 font-bold text-xs px-2.5 py-1.5 rounded-xl">Reply</span>
  </div>

  <!-- Login Screen -->
  <div id="loginBox" class="min-h-screen flex items-center justify-center p-4">
    <div class="bg-white p-6 rounded-2xl shadow-lg w-full max-w-sm">
      <div class="flex items-center gap-3 mb-3">
        <img src="/icon.jpeg" onerror="this.style.display='none'" class="w-12 h-12 rounded-xl object-contain border border-slate-200" />
        <div>
          <h1 class="text-2xl font-bold text-slate-900">Avisha CRM</h1>
          <p class="text-xs text-slate-500">WER1 Group — Sales & Inventory</p>
        </div>
      </div>
      <input id="pwdInput" type="password" placeholder="Enter CRM Password"
        class="w-full border border-slate-300 rounded-lg px-3 py-2 mb-3 focus:outline-none focus:ring-2 focus:ring-amber-500" />
      <button onclick="login()" class="w-full bg-slate-900 text-white font-semibold py-2 rounded-lg hover:bg-slate-800">
        Open CRM
      </button>
      <p id="loginErr" class="text-red-600 text-xs mt-2 hidden">Invalid password. Try again.</p>
    </div>
  </div>

  <!-- Main CRM Dashboard -->
  <div id="crmApp" class="hidden max-w-6xl mx-auto p-3 sm:p-4 pb-20">
    <!-- Top Header -->
    <div class="flex flex-wrap items-center justify-between gap-3 bg-gradient-to-r from-slate-900 via-slate-800 to-slate-900 text-white p-4 rounded-2xl shadow-md mb-4">
      <div class="flex items-center gap-3">
        <img src="/icon.jpeg" onerror="this.style.display='none'" class="w-10 h-10 rounded-xl bg-white p-0.5 object-contain" />
        <div>
          <h1 class="text-lg sm:text-xl font-bold tracking-wide">Avisha CRM</h1>
          <p class="text-[11px] text-slate-300">IST Live Synced • Chats Saved in Sheet</p>
        </div>
      </div>
      <div class="flex flex-wrap gap-1.5">
        <button id="tabLeadsBtn" onclick="switchTab('leads')" class="bg-white text-slate-900 font-bold text-xs px-3 py-2 rounded-xl">📊 Leads</button>
        <button id="tabInvBtn" onclick="switchTab('inventory')" class="bg-amber-600 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-amber-500">🏢 Inventory</button>
        <button id="tabChatBtn" onclick="switchTab('chat')" class="bg-emerald-600 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-emerald-500">
          💬 Chat <span id="unreadBadge" class="hidden ml-1 bg-rose-500 text-white text-[10px] px-1.5 py-0.5 rounded-full">0</span>
        </button>
        <a href="/inquiry" target="_blank" class="bg-orange-500 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-orange-400">📋 Inquiry Form</a>
        <a href="/inquiry-qr" target="_blank" class="bg-slate-600 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-slate-500">📱 Form QR</a>
        <button onclick="sendDailyReport()" class="bg-purple-600 text-white font-semibold text-xs px-3 py-2 rounded-xl hover:bg-purple-500" title="Send Summary Report to 3 Numbers">📋 Report</button>
        <button onclick="exportLeadsCSV()" class="bg-sky-600 text-white font-semibold text-xs px-3 py-2 rounded-xl hover:bg-sky-500" title="Download Leads Excel/CSV">⬇️ Leads</button>
        <button onclick="exportInventoryCSV()" class="bg-teal-600 text-white font-semibold text-xs px-3 py-2 rounded-xl hover:bg-teal-500" title="Download Inventory Excel/CSV">⬇️ Inv</button>
        <button id="notifBtn" onclick="enableNotifications()" class="bg-indigo-600 text-white font-semibold text-xs px-2.5 py-2 rounded-xl hover:bg-indigo-500">🔔</button>
        <button onclick="openAddModal()" class="bg-amber-400 text-slate-950 font-semibold text-xs px-3 py-2 rounded-xl hover:bg-amber-300">+ Lead</button>
        <button onclick="refreshAll()" class="bg-slate-700 text-white text-xs px-2.5 py-2 rounded-xl hover:bg-slate-600">↻</button>
      </div>
    </div>

    <!-- VIEW 1: LEADS & GRAPHS -->
    <div id="leadsView">
      <div class="grid grid-cols-2 sm:grid-cols-5 gap-3 mb-4">
        <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-slate-800">
          <p class="text-xs text-slate-500">Total Leads</p>
          <p id="statTotal" class="text-2xl font-bold">0</p>
        </div>
        <div class="bg-rose-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-rose-500">
          <p class="text-xs text-rose-700 font-semibold">🔥 Hot Leads</p>
          <p id="statHot" class="text-2xl font-bold text-rose-600">0</p>
        </div>
        <div class="bg-sky-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-sky-500">
          <p class="text-xs text-sky-700 font-semibold">🆕 New Leads</p>
          <p id="statNew" class="text-2xl font-bold text-sky-600">0</p>
        </div>
        <div class="bg-amber-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-amber-500">
          <p class="text-xs text-amber-700 font-semibold">📍 Site Visits</p>
          <p id="statVisits" class="text-2xl font-bold text-amber-600">0</p>
        </div>
        <div class="bg-emerald-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-emerald-500 col-span-2 sm:col-span-1">
          <p class="text-xs text-emerald-700 font-semibold">🏆 Booked</p>
          <p id="statBooked" class="text-2xl font-bold text-emerald-600">0</p>
        </div>
      </div>

      <div class="grid grid-cols-1 md:grid-cols-3 gap-4 mb-4">
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center">
          <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">Lead Temperature (Hot / Warm / Cold)</h3>
          <div class="w-44 h-44"><canvas id="tempChart"></canvas></div>
        </div>
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center">
          <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">Configuration Demand (BHK)</h3>
          <div class="w-44 h-44"><canvas id="bhkChart"></canvas></div>
        </div>
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center">
          <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">Budget Distribution</h3>
          <div class="w-44 h-44"><canvas id="budgetChart"></canvas></div>
        </div>
      </div>

      <div class="bg-white p-3.5 rounded-2xl shadow-sm mb-4 flex flex-wrap gap-2">
        <input id="searchInput" oninput="renderLeads()" type="text" placeholder="Search name or phone..."
          class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm flex-1 min-w-[180px]" />
        <select id="tempFilter" onchange="renderLeads()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm font-medium">
          <option value="ALL">All Temp (Hot/Cold)</option>
          <option value="Hot">🔥 Hot</option>
          <option value="Warm">🌤️ Warm</option>
          <option value="Cold">❄️ Cold</option>
        </select>
        <select id="statusFilter" onchange="renderLeads()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm">
          <option value="ALL">All Status</option>
          <option value="New Lead">New Lead</option>
          <option value="Contacted">Contacted</option>
          <option value="Site Visit Scheduled">Site Visit Scheduled</option>
          <option value="Site Visit Done">Site Visit Done</option>
          <option value="Booked">Booked</option>
          <option value="Not Interested">Not Interested</option>
        </select>
        <select id="reqFilter" onchange="renderLeads()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm">
          <option value="ALL">All BHK</option>
          <option value="2 BHK">2 BHK</option>
          <option value="2.5 BHK">2.5 BHK</option>
          <option value="3 BHK">3 BHK</option>
        </select>
        <select id="budgetFilter" onchange="renderLeads()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm">
          <option value="ALL">All Budget</option>
          <option value="70L - 80L">70L - 80L</option>
          <option value="80L - 1 Cr">80L - 1 Cr</option>
          <option value="1 Cr - 1.20 Cr">1 Cr - 1.20 Cr</option>
        </select>
        <select id="sourceFilter" onchange="renderLeads()" class="border border-amber-400 bg-amber-50 rounded-xl px-3 py-1.5 text-sm font-semibold">
          <option value="ALL">All Sources</option>
          <option value="WALKIN">🚶 Site Walk-in</option>
          <option value="FACEBOOK">📘 Facebook</option>
          <option value="INSTAGRAM">📸 Instagram</option>
          <option value="WHATSAPP">💬 WhatsApp Bot</option>
          <option value="CP">🤝 Channel Partner</option>
          <option value="PHONE">📞 Phone Call</option>
          <option value="REFERENCE">⭐ Reference</option>
        </select>
      </div>

      <div id="leadsList" class="grid grid-cols-1 md:grid-cols-2 gap-3.5"></div>
    </div>

    <!-- VIEW 2: FLAT INVENTORY + SUMMARY CHARTS -->
    <div id="inventoryView" class="hidden">
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-4">
        <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-slate-800">
          <p class="text-xs text-slate-500">Total Flats</p>
          <p id="invTotal" class="text-2xl font-bold">48</p>
        </div>
        <div class="bg-emerald-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-emerald-500">
          <p class="text-xs text-emerald-700 font-semibold">✅ Available</p>
          <p id="invAvail" class="text-2xl font-bold text-emerald-600">0</p>
        </div>
        <div class="bg-amber-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-amber-500">
          <p class="text-xs text-amber-700 font-semibold">⏳ Hold</p>
          <p id="invHold" class="text-2xl font-bold text-amber-600">0</p>
        </div>
        <div class="bg-rose-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-rose-500">
          <p class="text-xs text-rose-700 font-semibold">🔒 Booked / Sold</p>
          <p id="invBooked" class="text-2xl font-bold text-rose-600">0</p>
        </div>
      </div>

      <!-- Inventory Summary Charts -->
      <div class="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center">
          <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">Overall Inventory Status (48 Flats)</h3>
          <div class="w-48 h-48"><canvas id="invStatusChart"></canvas></div>
        </div>
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center">
          <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">Availability by Configuration</h3>
          <div class="w-full h-48"><canvas id="invConfigChart"></canvas></div>
        </div>
      </div>

      <div class="bg-white p-3 rounded-2xl shadow-sm mb-4 flex flex-wrap gap-2 items-center justify-between">
        <div class="flex flex-wrap gap-1.5">
          <button onclick="setInvFilter('ALL')" class="inv-f-btn bg-slate-900 text-white text-xs font-bold px-3 py-1.5 rounded-xl">All (48)</button>
          <button onclick="setInvFilter('805')" class="inv-f-btn bg-slate-100 text-slate-800 text-xs font-bold px-3 py-1.5 rounded-xl">1 Series: 2.5 BHK (805)</button>
          <button onclick="setInvFilter('619')" class="inv-f-btn bg-slate-100 text-slate-800 text-xs font-bold px-3 py-1.5 rounded-xl">2 Series: 2 BHK (619)</button>
          <button onclick="setInvFilter('640')" class="inv-f-btn bg-slate-100 text-slate-800 text-xs font-bold px-3 py-1.5 rounded-xl">3 Series: 2 BHK (640)</button>
          <button onclick="setInvFilter('983')" class="inv-f-btn bg-slate-100 text-slate-800 text-xs font-bold px-3 py-1.5 rounded-xl">4 Series: 3 BHK (983)</button>
        </div>
        <select id="invStatusFilter" onchange="renderInventory()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-xs font-semibold">
          <option value="ALL">All Status</option>
          <option value="Available">Available</option>
          <option value="Hold">Hold</option>
          <option value="Booked">Booked</option>
        </select>
      </div>

      <div id="inventoryList" class="space-y-4"></div>
    </div>

    <!-- VIEW 3: LIVE WHATSAPP CHAT INBOX -->
    <div id="chatView" class="hidden bg-white rounded-2xl shadow-md border border-slate-200 overflow-hidden grid grid-cols-1 md:grid-cols-3 min-h-[72vh]">
      <div class="border-r border-slate-200 flex flex-col bg-slate-50">
        <div class="p-3 bg-emerald-800 text-white font-semibold text-sm flex justify-between items-center">
          <span>WhatsApp Conversations</span>
          <button onclick="loadChats()" class="text-xs bg-emerald-700 px-2 py-1 rounded">Sync</button>
        </div>
        <div id="chatContacts" class="divide-y divide-slate-200 overflow-y-auto max-h-[65vh]"></div>
      </div>

      <div class="md:col-span-2 flex flex-col bg-[#efeae2]">
        <div id="chatHeader" class="p-3 bg-emerald-900 text-white flex justify-between items-center">
          <div>
            <p id="activeChatName" class="font-bold text-sm">Select a customer chat</p>
            <p id="activeChatPhone" class="text-[11px] text-emerald-200">Live WhatsApp Cloud Inbox</p>
          </div>
          <button id="botToggleBtn" onclick="toggleBotForActive()" class="hidden text-xs font-semibold px-3 py-1.5 rounded-lg bg-amber-500 text-slate-950">
            Bot: Active
          </button>
        </div>

        <div id="chatMessages" class="flex-1 p-4 space-y-2.5 overflow-y-auto max-h-[55vh]">
          <p class="text-center text-xs text-slate-500 mt-10">डाव्या यादीतून कस्टमर निवडा किंवा लीड कार्डवरील 'Chat' बटण दाबा.</p>
        </div>

        <div class="p-2.5 bg-slate-100 border-t border-slate-300 flex items-center gap-2">
          <label class="cursor-pointer bg-slate-200 hover:bg-slate-300 text-slate-800 px-3 py-2 rounded-full text-base font-bold flex items-center justify-center" title="Attach PDF, Cost Sheet, or Photo">
            📎
            <input id="chatFileInput" type="file" accept=".pdf,image/*,.doc,.docx,.xls,.xlsx" class="hidden" onchange="sendChatMedia(this)" />
          </label>
          <input id="chatReplyInput" onkeydown="if(event.key==='Enter') sendChatReply()" type="text"
            placeholder="Type message or caption before attaching..."
            class="flex-1 rounded-full border border-slate-300 px-4 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-emerald-600" />
          <button onclick="sendChatReply()" class="bg-emerald-600 text-white font-semibold text-sm px-4 py-2 rounded-full hover:bg-emerald-700">
            Send ➤
          </button>
        </div>
      </div>
    </div>
  </div>

  <!-- Add Lead Modal -->
  <div id="addModal" class="hidden fixed inset-0 bg-black/50 flex items-center justify-center p-4 z-50">
    <div class="bg-white rounded-2xl p-5 w-full max-w-md shadow-xl">
      <h2 class="text-lg font-bold mb-3">Add New Walk-in / Call Lead</h2>
      <div class="space-y-2.5 text-sm">
        <input id="mName" type="text" placeholder="Customer Name" class="w-full border rounded-xl px-3 py-2" />
        <input id="mPhone" type="tel" placeholder="Mobile Number (10 digits)" class="w-full border rounded-xl px-3 py-2" />
        <div class="grid grid-cols-2 gap-2">
          <select id="mReq" class="w-full border rounded-xl px-3 py-2">
            <option value="2 BHK">2 BHK</option>
            <option value="2.5 BHK">2.5 BHK</option>
            <option value="3 BHK">3 BHK</option>
            <option value="-">Not Decided</option>
          </select>
          <select id="mBudget" class="w-full border rounded-xl px-3 py-2">
            <option value="-">Select Budget</option>
            <option value="70L - 80L">70L - 80L</option>
            <option value="80L - 1 Cr">80L - 1 Cr</option>
            <option value="1 Cr - 1.20 Cr">1 Cr - 1.20 Cr</option>
          </select>
        </div>
        <div class="grid grid-cols-2 gap-2">
          <select id="mTemp" class="w-full border rounded-xl px-3 py-2">
            <option value="Hot">🔥 Hot</option>
            <option value="Warm" selected>🌤️ Warm</option>
            <option value="Cold">❄️ Cold</option>
          </select>
          <select id="mSource" class="w-full border rounded-xl px-3 py-2">
            <option value="Site Walk-in">Site Walk-in</option>
            <option value="Phone Call">Phone Call</option>
            <option value="Channel Partner">Channel Partner</option>
            <option value="Reference">Reference</option>
          </select>
        </div>
        <input id="mVisit" type="text" placeholder="Visit Date (e.g. 20 Dec 2026, 10 AM)" class="w-full border rounded-xl px-3 py-2" />
        <input id="mNotes" type="text" placeholder="Notes / Remarks" class="w-full border rounded-xl px-3 py-2" />
      </div>
      <div class="flex justify-end gap-2 mt-4">
        <button onclick="closeAddModal()" class="px-4 py-2 text-sm rounded-xl border">Cancel</button>
        <button onclick="saveNewLead()" class="px-4 py-2 text-sm rounded-xl bg-slate-900 text-white font-semibold">Save Lead</button>
      </div>
    </div>
  </div>

  <!-- Edit Flat Inventory Modal -->
  <div id="invModal" class="hidden fixed inset-0 bg-black/50 flex items-center justify-center p-4 z-50">
    <div class="bg-white rounded-2xl p-5 w-full max-w-md shadow-xl">
      <h2 id="invModalTitle" class="text-lg font-bold mb-1">Flat Details</h2>
      <p id="invModalSub" class="text-xs text-slate-500 mb-3">Config & Carpet Area</p>
      <div class="space-y-2.5 text-sm">
        <label class="block text-xs font-bold text-slate-600">Status</label>
        <select id="iStatus" class="w-full border rounded-xl px-3 py-2 font-semibold">
          <option value="Available">✅ Available</option>
          <option value="Hold">⏳ Hold</option>
          <option value="Booked">🔒 Booked / Sold</option>
        </select>
        <input id="iBuyerName" type="text" placeholder="Buyer Name" class="w-full border rounded-xl px-3 py-2" />
        <input id="iBuyerPhone" type="tel" placeholder="Buyer Mobile Number" class="w-full border rounded-xl px-3 py-2" />
        <div class="grid grid-cols-2 gap-2">
          <input id="iBookDate" type="text" placeholder="Booking Date" class="w-full border rounded-xl px-3 py-2" />
          <input id="iPriceToken" type="text" placeholder="Total Price / Token (₹)" class="w-full border rounded-xl px-3 py-2" />
        </div>
        <textarea id="iNotes" rows="2" placeholder="Notes / Payment details..." class="w-full border rounded-xl px-3 py-2"></textarea>
      </div>
      <div class="flex justify-end gap-2 mt-4">
        <button onclick="closeInvModal()" class="px-4 py-2 text-sm rounded-xl border">Cancel</button>
        <button onclick="saveFlatDetails()" class="px-4 py-2 text-sm rounded-xl bg-slate-900 text-white font-semibold">Save to Sheet</button>
      </div>
    </div>
  </div>

<script>
  let crmPwd = localStorage.getItem("avisha_crm_pwd") || "";
  let allLeads = [];
  let allInventory = [];
  let invCarpetFilter = "ALL";
  let editingFlatRow = null;
  let allChats = [];
  let activeChatPhone = "";
  let lastKnownSeq = null;
  let toastPhone = "";
  let toastName = "";
  let charts = {};

  if (crmPwd) verifyAndStart(crmPwd);

  function downloadCSV(filename, headers, rows) {
    const csvLines = [headers.join(",")];
    rows.forEach(r => {
      const escaped = r.map(v => `"${String(v ?? "").replace(/"/g, '""')}"`);
      csvLines.push(escaped.join(","));
    });
    const blob = new Blob([csvLines.join("\\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  }

  function exportLeadsCSV() {
    if (!allLeads.length) return alert("No leads to export.");
    const headers = ["Row", "Date", "Name", "Phone", "Requirement", "Budget", "Source", "Visit Date", "Status", "Temperature", "Notes"];
    const rows = allLeads.map(l => [l.row, l.date, l.name, l.phone, l.requirement, l.budget, l.source, l.visit_date, l.status, l.temperature, l.notes]);
    downloadCSV("Avisha_Leads_Export.csv", headers, rows);
  }

  async function exportInventoryCSV() {
    if (!allInventory.length) await loadInventory();
    if (!allInventory.length) return alert("No inventory data to export.");
    const headers = ["Floor", "Flat No", "Config", "Carpet (sq.ft)", "Status", "Buyer Name", "Buyer Phone", "Booking Date", "Price/Token", "Notes"];
    const rows = allInventory.map(f => [f.floor, f.flat_no, f.config, f.carpet, f.status, f.buyer_name, f.buyer_phone, f.booking_date, f.price_token, f.notes]);
    downloadCSV("Avisha_Inventory_Export.csv", headers, rows);
  }

  async function sendDailyReport() {
    if (!confirm("Send Daily Summary Report to all 3 partner WhatsApp numbers now?")) return;
    const res = await fetch(`/api/daily-report?pwd=${encodeURIComponent(crmPwd)}`);
    const data = await res.json();
    if (data.status === "sent") alert(`✅ Daily Summary Report sent to ${data.sent_count} WhatsApp number(s)!`);
    else alert("Report generated (set DAILY_REPORT_PHONES in Render to receive on WhatsApp):\\n\\n" + (data.report || ""));
  }

  async function sendReminder(phone, name, visitDate) {
    if (!confirm(`Send Site Visit Reminder / Follow-up to ${name} (+${phone})?`)) return;
    const res = await fetch("/api/leads/remind", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pwd: crmPwd, phone, name, visit_date: visitDate })
    });
    if (res.status === 200) {
      alert(`✅ Reminder sent to ${name}!`);
      loadChats();
    } else {
      alert("Failed to send reminder.");
    }
  }

  function playAlertBeep() {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(880, ctx.currentTime);
      osc.frequency.setValueAtTime(1174, ctx.currentTime + 0.12);
      gain.gain.setValueAtTime(0.25, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.35);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.35);
    } catch (e) {}
  }

  function enableNotifications() {
    playAlertBeep();
    if ("Notification" in window) {
      Notification.requestPermission().then(perm => {
        const btn = document.getElementById("notifBtn");
        if (perm === "granted") {
          btn.innerText = "🔔 ON";
          btn.classList.replace("bg-indigo-600", "bg-emerald-700");
        }
      });
    }
  }

  function triggerIncomingAlert(chatObj, msgText) {
    playAlertBeep();
    toastPhone = chatObj.phone;
    toastName = chatObj.name || chatObj.phone;
    document.getElementById("toastTitle").innerText = `${toastName} (+${toastPhone})`;
    document.getElementById("toastBody").innerText = msgText;
    const banner = document.getElementById("toastBanner");
    banner.classList.remove("hidden");
    setTimeout(() => banner.classList.add("hidden"), 8000);
    if ("Notification" in window && Notification.permission === "granted") {
      new Notification(`New WhatsApp: ${toastName}`, { body: msgText, icon: "/icon.jpeg" });
    }
  }

  function openToastChat() {
    document.getElementById("toastBanner").classList.add("hidden");
    if (toastPhone) openLeadChat(toastPhone, toastName);
  }

  function login() { verifyAndStart(document.getElementById("pwdInput").value.trim()); }

  function formatIstDate(raw) {
    if (!raw) return "";
    const s = String(raw);
    if (s.includes("GMT") || s.includes("Standard Time")) {
      const d = new Date(s);
      if (!isNaN(d.getTime())) {
        if (s.includes("00:00:00")) {
          return d.toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric" });
        }
        return d.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: true });
      }
    }
    return s;
  }

  function normalizeLead(l) {
    return {
      ...l,
      date: formatIstDate(l.date),
      visit_date: formatIstDate(l.visit_date),
      row: l.row_index || l.row || l.id,
      status: l.lead_status || l.status || "New Lead",
      temperature: l.temperature || "Warm",
      budget: (l.budget && l.budget !== "0") ? l.budget : "-",
      source: l.campaign || l.platform || l.source || "Direct"
    };
  }

  async function verifyAndStart(pwd) {
    const res = await fetch(`/api/leads?pwd=${encodeURIComponent(pwd)}`);
    if (res.status === 200) {
      crmPwd = pwd;
      localStorage.setItem("avisha_crm_pwd", pwd);
      document.getElementById("loginBox").classList.add("hidden");
      document.getElementById("crmApp").classList.remove("hidden");
      const data = await res.json();
      allLeads = (data.leads || []).map(normalizeLead).sort((a, b) => (a.row || 9999) - (b.row || 9999));
      updateStatsAndCharts();
      renderLeads();
      loadChats();
      setInterval(loadChats, 5000);
    } else {
      document.getElementById("loginErr").classList.remove("hidden");
    }
  }

  async function refreshAll() {
    await loadLeads();
    await loadInventory();
    await loadChats();
  }

  async function loadLeads() {
    const res = await fetch(`/api/leads?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status === 200) {
      const data = await res.json();
      allLeads = (data.leads || []).map(normalizeLead).sort((a, b) => (a.row || 9999) - (b.row || 9999));
      updateStatsAndCharts();
      renderLeads();
    }
  }

  function switchTab(tab) {
    document.getElementById("leadsView").classList.add("hidden");
    document.getElementById("inventoryView").classList.add("hidden");
    document.getElementById("chatView").classList.add("hidden");
    if (tab === "inventory") {
      document.getElementById("inventoryView").classList.remove("hidden");
      loadInventory();
    } else if (tab === "chat") {
      document.getElementById("chatView").classList.remove("hidden");
      loadChats();
    } else {
      document.getElementById("leadsView").classList.remove("hidden");
    }
  }

  async function loadInventory() {
    if (!crmPwd) return;
    const res = await fetch(`/api/inventory?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status === 200) {
      const data = await res.json();
      allInventory = data.inventory || [];
      renderInventory();
    }
  }

  function setInvFilter(carpet) {
    invCarpetFilter = carpet;
    document.querySelectorAll(".inv-f-btn").forEach(b => {
      b.classList.remove("bg-slate-900", "text-white");
      b.classList.add("bg-slate-100", "text-slate-800");
    });
    event.target.classList.remove("bg-slate-100", "text-slate-800");
    event.target.classList.add("bg-slate-900", "text-white");
    renderInventory();
  }

  function updateInventoryCharts() {
    const avail = allInventory.filter(f => f.status === "Available").length;
    const hold = allInventory.filter(f => f.status === "Hold").length;
    const booked = allInventory.filter(f => f.status === "Booked").length;

    renderDonut(
      "invStatusChart",
      ["Available", "Hold", "Booked"],
      [avail, hold, booked],
      ["#10b981", "#f59e0b", "#f43f5e"]
    );

    const configs = ["2 BHK", "2.5 BHK", "3 BHK"];
    const cAvail = configs.map(c => allInventory.filter(f => (f.config || "").includes(c) && (c !== "2 BHK" || !(f.config || "").includes("2.5")) && f.status === "Available").length);
    const cHold = configs.map(c => allInventory.filter(f => (f.config || "").includes(c) && (c !== "2 BHK" || !(f.config || "").includes("2.5")) && f.status === "Hold").length);
    const cBooked = configs.map(c => allInventory.filter(f => (f.config || "").includes(c) && (c !== "2 BHK" || !(f.config || "").includes("2.5")) && f.status === "Booked").length);

    const ctx = document.getElementById("invConfigChart").getContext("2d");
    if (charts["invConfigChart"]) charts["invConfigChart"].destroy();
    charts["invConfigChart"] = new Chart(ctx, {
      type: "bar",
      data: {
        labels: configs,
        datasets: [
          { label: "Available", data: cAvail, backgroundColor: "#10b981" },
          { label: "Hold", data: cHold, backgroundColor: "#f59e0b" },
          { label: "Booked", data: cBooked, backgroundColor: "#f43f5e" }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: { x: { stacked: true }, y: { stacked: true, beginAtZero: true, ticks: { stepSize: 4 } } },
        plugins: { legend: { position: "bottom", labels: { boxWidth: 10, font: { size: 10 } } } }
      }
    });
  }

  function renderInventory() {
    const stFilter = document.getElementById("invStatusFilter").value;
    document.getElementById("invTotal").innerText = allInventory.length || 48;
    document.getElementById("invAvail").innerText = allInventory.filter(f => f.status === "Available").length;
    document.getElementById("invHold").innerText = allInventory.filter(f => f.status === "Hold").length;
    document.getElementById("invBooked").innerText = allInventory.filter(f => f.status === "Booked").length;
    setTimeout(updateInventoryCharts, 50);

    const filtered = allInventory.filter(f => {
      const matchCarpet = invCarpetFilter === "ALL" || String(f.carpet).includes(invCarpetFilter);
      const matchStatus = stFilter === "ALL" || f.status === stFilter;
      return matchCarpet && matchStatus;
    });

    const container = document.getElementById("inventoryList");
    if (!filtered.length) {
      container.innerHTML = `<div class="bg-white p-6 rounded-2xl text-center text-slate-400">No flats found.</div>`;
      return;
    }

    function makeFlatCard(f, posLabel) {
      if (!f) return `<div class="border-2 border-dashed border-slate-200 rounded-2xl p-3 bg-slate-50/50 text-center text-[11px] text-slate-300 flex items-center justify-center min-h-[92px]">—</div>`;
      let cls = "bg-emerald-50 border-emerald-400 text-emerald-950";
      let badge = "bg-emerald-600 text-white";
      if (f.status === "Hold") { cls = "bg-amber-50 border-amber-400 text-amber-950"; badge = "bg-amber-500 text-slate-950"; }
      else if (f.status === "Booked") { cls = "bg-rose-50 border-rose-400 text-rose-950"; badge = "bg-rose-600 text-white"; }
      return `
        <div onclick="openInvModal(${f.row_index})" class="${cls} border-2 rounded-2xl p-3 cursor-pointer hover:shadow-md transition-all flex flex-col justify-between gap-1 min-h-[92px]">
          <div class="flex justify-between items-start gap-1">
            <div><span class="text-[9px] font-bold uppercase tracking-wider opacity-60 block">${posLabel}</span><span class="text-base font-extrabold leading-tight">${f.flat_no}</span></div>
            <span class="${badge} text-[9px] font-bold uppercase px-2 py-0.5 rounded-full">${f.status}</span>
          </div>
          <p class="text-[11px] font-semibold">${f.config} • ${f.carpet} sq.ft</p>
          ${f.buyer_name ? `<p class="text-[11px] font-bold truncate">👤 ${f.buyer_name}</p>` : `<p class="text-[10px] opacity-60">Tap to edit / book</p>`}
        </div>`;
    }

    const floors = {};
    filtered.forEach(f => { const fl = f.floor || "Other"; if (!floors[fl]) floors[fl] = []; floors[fl].push(f); });
    const floorNames = Object.keys(floors).sort((a, b) => (parseInt(a) || 99) - (parseInt(b) || 99));

    container.innerHTML = floorNames.map(flName => {
      const list = floors[flName];
      const fNum = parseInt(flName) || 0;
      const isRefugeFloor = (fNum === 8 || fNum === 12);
      const f4 = list.find(x => String(x.flat_no).endsWith("4"));
      const f1 = list.find(x => String(x.flat_no).endsWith("1"));
      const f3 = list.find(x => String(x.flat_no).endsWith("3"));
      const f2 = list.find(x => String(x.flat_no).endsWith("2"));
      return `
        <div class="bg-white p-3.5 rounded-2xl shadow-sm border ${isRefugeFloor ? 'border-orange-400 ring-1 ring-orange-200' : 'border-slate-200'}">
          <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
            <h3 class="text-xs font-extrabold uppercase tracking-wider text-slate-800">${flName} ${isRefugeFloor ? '— Refuge Floor' : ''}</h3>
            ${isRefugeFloor ? `<span class="bg-orange-100 text-orange-800 border border-orange-300 text-[10px] font-bold px-2.5 py-0.5 rounded-full">🛡️ Refuge Area on ${flName}</span>` : `<span class="text-[10px] text-slate-400 font-semibold">Typical Layout</span>`}
          </div>
          <div class="grid grid-cols-1 sm:grid-cols-11 gap-2 items-stretch">
            <div class="sm:col-span-4 flex flex-col gap-2">${makeFlatCard(f4, "Top-Left • 4 Series")}${makeFlatCard(f3, "Bottom-Left • 3 Series")}</div>
            <div class="sm:col-span-3 flex flex-col justify-between gap-1.5 bg-slate-100 border border-slate-300 rounded-2xl p-2 text-center">
              <div class="bg-white border border-slate-200 rounded-xl py-1.5 text-[10px] font-bold text-slate-600">🛗 Lift &amp; Lobby</div>
              <div class="bg-slate-200/80 border border-slate-300 rounded-xl py-2 text-[10px] font-bold text-slate-700 leading-tight">🪜 Staircase<br/>&amp; Fire Lift</div>
              ${isRefugeFloor ? `<div class="bg-orange-500 text-white rounded-xl py-1.5 text-[10px] font-extrabold tracking-wide">🛡️ REFUGE AREA</div>` : `<div class="bg-white border border-slate-200 rounded-xl py-1.5 text-[10px] font-semibold text-slate-400">Lobby Passage</div>`}
            </div>
            <div class="sm:col-span-4 flex flex-col gap-2">${makeFlatCard(f1, "Top-Right • 1 Series")}${makeFlatCard(f2, "Bottom-Right • 2 Series")}</div>
          </div>
        </div>`;
    }).join("");
  }

  function openInvModal(rowIndex) {
    const flat = allInventory.find(f => f.row_index === rowIndex);
    if (!flat) return;
    editingFlatRow = rowIndex;
    document.getElementById("invModalTitle").innerText = `Flat ${flat.flat_no} (${flat.floor})`;
    document.getElementById("invModalSub").innerText = `${flat.config} • Carpet Area: ${flat.carpet} sq.ft`;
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
    const payload = {
      pwd: crmPwd, row: editingFlatRow,
      status: document.getElementById("iStatus").value,
      buyer_name: document.getElementById("iBuyerName").value.trim(),
      buyer_phone: document.getElementById("iBuyerPhone").value.trim(),
      booking_date: document.getElementById("iBookDate").value.trim(),
      price_token: document.getElementById("iPriceToken").value.trim(),
      notes: document.getElementById("iNotes").value.trim()
    };
    const flat = allInventory.find(f => f.row_index === editingFlatRow);
    if (flat) Object.assign(flat, payload);
    closeInvModal();
    renderInventory();
    await fetch("/api/inventory/update", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  }

  function openLeadChat(phone, name) { switchTab("chat"); selectChatThread(phone, name); }

  async function loadChats() {
    if (!crmPwd) return;
    const res = await fetch(`/api/chats?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status !== 200) return;
    const data = await res.json();
    allChats = data.chats || [];
    const serverSeq = data.latest_seq || 0;
    if (lastKnownSeq !== null && serverSeq > lastKnownSeq && allChats.length > 0) {
      const newest = allChats[0];
      const lastMsgObj = (newest.messages || [])[newest.messages.length - 1];
      if (lastMsgObj && lastMsgObj.sender === "customer") { triggerIncomingAlert(newest, lastMsgObj.text); loadLeads(); }
    }
    lastKnownSeq = serverSeq;
    const totalUnread = allChats.reduce((acc, c) => acc + (c.unread || 0), 0);
    const badge = document.getElementById("unreadBadge");
    if (totalUnread > 0) { badge.innerText = totalUnread; badge.classList.remove("hidden"); }
    else badge.classList.add("hidden");
    renderChatContacts();
    if (activeChatPhone) renderActiveChatMessages();
  }

  function renderChatContacts() {
    const box = document.getElementById("chatContacts");
    if (!allChats.length) { box.innerHTML = `<p class="p-4 text-xs text-slate-400">No conversations yet.</p>`; return; }
    box.innerHTML = allChats.map(c => {
      const lastMsg = (c.messages && c.messages.length) ? c.messages[c.messages.length - 1].text : "";
      const activeCls = c.phone === activeChatPhone ? "bg-emerald-50" : "bg-white hover:bg-slate-50";
      const unreadPill = (c.unread && c.unread > 0) ? `<span class="bg-emerald-600 text-white text-[10px] font-bold px-1.5 py-0.5 rounded-full">NEW (${c.unread})</span>` : `<span class="text-[10px] text-slate-400">${c.last_time || ""}</span>`;
      return `
        <div onclick="selectChatThread('${c.phone}', '${(c.name || "").replace(/'/g, "")}')" class="p-3 cursor-pointer ${activeCls}">
          <div class="flex justify-between items-center gap-1"><p class="font-bold text-sm text-slate-900 truncate">${c.name || c.phone}</p>${unreadPill}</div>
          <p class="text-[11px] text-slate-500">+${c.phone}</p>
          <p class="text-xs text-slate-600 truncate mt-0.5">${lastMsg}</p>
        </div>`;
    }).join("");
  }

  async function selectChatThread(phone, name) {
    activeChatPhone = phone;
    document.getElementById("activeChatName").innerText = name || phone;
    document.getElementById("activeChatPhone").innerText = "+" + phone;
    document.getElementById("botToggleBtn").classList.remove("hidden");
    const thread = allChats.find(c => c.phone === phone);
    if (thread) thread.unread = 0;
    renderChatContacts();
    renderActiveChatMessages();
    await fetch("/api/chats/mark_read", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone }) });
  }

  function renderActiveChatMessages() {
    const thread = allChats.find(c => c.phone === activeChatPhone);
    const msgBox = document.getElementById("chatMessages");
    const toggleBtn = document.getElementById("botToggleBtn");
    if (!thread) { msgBox.innerHTML = `<p class="text-center text-xs text-slate-500 mt-6">Start typing below to chat with +${activeChatPhone}.</p>`; return; }
    toggleBtn.innerText = thread.bot_paused ? "⏸ Bot Paused (Resume)" : "🤖 Bot Active (Pause)";
    toggleBtn.className = thread.bot_paused ? "text-xs font-semibold px-3 py-1.5 rounded-lg bg-rose-500 text-white" : "text-xs font-semibold px-3 py-1.5 rounded-lg bg-amber-400 text-slate-950";
    msgBox.innerHTML = (thread.messages || []).map(m => {
      const isCustomer = m.sender === "customer";
      const alignCls = isCustomer ? "justify-start" : "justify-end";
      const bubbleCls = isCustomer ? "bg-white text-slate-800 rounded-tl-none" : m.sender === "agent" ? "bg-[#d9fdd3] text-slate-900 rounded-tr-none border border-emerald-300" : "bg-[#e7ffdb] text-slate-800 rounded-tr-none";
      const tag = isCustomer ? "Customer" : m.sender === "agent" ? "You (Sales)" : "AVISHA Bot";
      return `
        <div class="flex ${alignCls}">
          <div class="max-w-[80%] px-3 py-2 rounded-2xl shadow-sm text-xs ${bubbleCls}">
            <p class="text-[10px] font-bold text-emerald-800 mb-0.5">${tag}</p>
            <p class="whitespace-pre-line leading-relaxed">${m.text}</p>
            <p class="text-[9px] text-slate-400 text-right mt-1">${m.time || ""}</p>
          </div>
        </div>`;
    }).join("");
    msgBox.scrollTop = msgBox.scrollHeight;
  }

  async function sendChatReply() {
    if (!activeChatPhone) return alert("Select a customer first");
    const inp = document.getElementById("chatReplyInput");
    const text = inp.value.trim();
    if (!text) return;
    inp.value = "";
    const res = await fetch("/api/chats/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone: activeChatPhone, name: document.getElementById("activeChatName").innerText, message: text }) });
    if (res.status === 200) await loadChats();
  }

  async function sendChatMedia(input) {
    if (!activeChatPhone) { input.value = ""; return alert("Select a customer first"); }
    const file = input.files[0];
    if (!file) return;
    const inp = document.getElementById("chatReplyInput");
    const caption = inp.value.trim();
    inp.value = "Uploading & sending file...";
    inp.disabled = true;
    const formData = new FormData();
    formData.append("pwd", crmPwd);
    formData.append("phone", activeChatPhone);
    formData.append("name", document.getElementById("activeChatName").innerText);
    formData.append("caption", caption);
    formData.append("file", file);
    try {
      const res = await fetch("/api/chats/send_media", { method: "POST", body: formData });
      if (res.status === 200) await loadChats();
      else alert("File upload failed.");
    } finally { inp.value = ""; inp.disabled = false; input.value = ""; }
  }

  async function toggleBotForActive() {
    if (!activeChatPhone) return;
    const thread = allChats.find(c => c.phone === activeChatPhone);
    await fetch("/api/chats/toggle_bot", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone: activeChatPhone, paused: thread ? !thread.bot_paused : true }) });
    await loadChats();
  }

  function renderDonut(canvasId, labels, values, colors) {
    const ctx = document.getElementById(canvasId).getContext("2d");
    if (charts[canvasId]) charts[canvasId].destroy();
    charts[canvasId] = new Chart(ctx, {
      type: "doughnut",
      data: { labels, datasets: [{ data: values, backgroundColor: colors, borderWidth: 2, borderColor: "#ffffff" }] },
      options: { responsive: true, maintainAspectRatio: false, cutout: "62%", plugins: { legend: { position: "bottom", labels: { boxWidth: 10, font: { size: 10 } } } } }
    });
  }

  function updateStatsAndCharts() {
    document.getElementById("statTotal").innerText = allLeads.length;
    document.getElementById("statHot").innerText = allLeads.filter(l => l.temperature === "Hot").length;
    document.getElementById("statNew").innerText = allLeads.filter(l => l.status === "New Lead").length;
    document.getElementById("statVisits").innerText = allLeads.filter(l => (l.status || "").includes("Site Visit")).length;
    document.getElementById("statBooked").innerText = allLeads.filter(l => l.status === "Booked").length;
    renderDonut("tempChart", ["Hot", "Warm", "Cold"], [allLeads.filter(l => l.temperature === "Hot").length, allLeads.filter(l => l.temperature === "Warm").length, allLeads.filter(l => l.temperature === "Cold").length], ["#f43f5e", "#f59e0b", "#38bdf8"]);
    renderDonut("bhkChart", ["2 BHK", "2.5 BHK", "3 BHK"], [allLeads.filter(l => (l.requirement || "").includes("2 BHK") && !(l.requirement || "").includes("2.5")).length, allLeads.filter(l => (l.requirement || "").includes("2.5")).length, allLeads.filter(l => (l.requirement || "").includes("3 BHK")).length], ["#6366f1", "#10b981", "#f97316"]);
    renderDonut("budgetChart", ["70L-80L", "80L-1Cr", "1Cr-1.20Cr"], [allLeads.filter(l => (l.budget || "").includes("70")).length, allLeads.filter(l => (l.budget || "").includes("80L - 1")).length, allLeads.filter(l => (l.budget || "").includes("1.20")).length], ["#14b8a6", "#8b5cf6", "#ec4899"]);
  }

  function getTempBadge(temp) {
    if (temp === "Hot") return "bg-rose-600 text-white border-rose-600";
    if (temp === "Cold") return "bg-sky-100 text-sky-800 border-sky-300";
    return "bg-amber-100 text-amber-800 border-amber-300";
  }

  function getCardTheme(status, temp) {
    let base = "bg-white border-slate-200", statusBadge = "bg-slate-100 text-slate-700";
    if (status === "New Lead") { base = "bg-sky-50/90 border-sky-300 border-l-4 border-l-sky-500"; statusBadge = "bg-sky-600 text-white"; }
    else if (status === "Contacted") { base = "bg-purple-50/90 border-purple-300 border-l-4 border-l-purple-500"; statusBadge = "bg-purple-600 text-white"; }
    else if (status === "Site Visit Scheduled") { base = "bg-amber-50/95 border-amber-300 border-l-4 border-l-amber-500"; statusBadge = "bg-amber-500 text-slate-950"; }
    else if (status === "Site Visit Done") { base = "bg-indigo-50/90 border-indigo-300 border-l-4 border-l-indigo-500"; statusBadge = "bg-indigo-600 text-white"; }
    else if (status === "Booked") { base = "bg-emerald-50/95 border-emerald-400 border-l-4 border-l-emerald-600"; statusBadge = "bg-emerald-600 text-white"; }
    else if (status === "Not Interested") { base = "bg-slate-200/80 border-slate-300 border-l-4 border-l-slate-400 opacity-85"; statusBadge = "bg-slate-500 text-white"; }
    if (temp === "Hot" && status !== "Booked" && status !== "Not Interested") base += " ring-2 ring-rose-500/80";
    return { base, statusBadge };
  }

  function renderLeads() {
    const q = document.getElementById("searchInput").value.toLowerCase();
    const tp = document.getElementById("tempFilter").value;
    const st = document.getElementById("statusFilter").value;
    const rq = document.getElementById("reqFilter").value;
    const bg = document.getElementById("budgetFilter").value;
    const sr = document.getElementById("sourceFilter").value;
    const filtered = allLeads.filter(l => {
      const s = (l.source || l.campaign || "").toLowerCase();
      const matchSr = (() => {
        if (sr === "ALL") return true;
        if (sr === "WALKIN") return s.includes("walk");
        if (sr === "FACEBOOK") return s.includes("facebook") || s.includes("fb") || s.includes("meta");
        if (sr === "INSTAGRAM") return s.includes("insta") || s.includes("ig");
        if (sr === "WHATSAPP") return s.includes("whatsapp") || s.includes("bot");
        if (sr === "CP") return s.startsWith("cp") || s.includes("channel") || s.includes("broker");
        if (sr === "PHONE") return s.includes("phone") || s.includes("call");
        if (sr === "REFERENCE") return s.includes("ref");
        return true;
      })();
      return ((l.name || "").toLowerCase().includes(q) || (l.phone || "").includes(q))
        && (tp === "ALL" || l.temperature === tp)
        && (st === "ALL" || l.status === st)
        && (rq === "ALL" || (l.requirement || "").includes(rq))
        && (bg === "ALL" || (l.budget || "").includes(bg))
        && matchSr;
    });
    const container = document.getElementById("leadsList");
    if (!filtered.length) { container.innerHTML = `<div class="col-span-2 text-center py-8 text-slate-400">No leads found.</div>`; return; }
    const statuses = ["New Lead", "Contacted", "Site Visit Scheduled", "Site Visit Done", "Booked", "Not Interested"];
    const temps = ["Hot", "Warm", "Cold"];
    const budgets = ["-", "70L - 80L", "80L - 1 Cr", "1 Cr - 1.20 Cr"];
    container.innerHTML = filtered.map(l => {
      const cleanPhone = (l.phone || "").replace(/\\D/g, "");
      const safeName = (l.name || "Lead").replace(/'/g, "");
      const safeVisit = (l.visit_date || "-").replace(/'/g, "");
      const waMsg = encodeURIComponent(`Hello ${l.name}, reaching out from AVISHA by WER1 Group.`);
      const theme = getCardTheme(l.status, l.temperature);
      return `
        <div class="${theme.base} p-4 rounded-2xl shadow-sm border flex flex-col justify-between gap-3 transition-all">
          <div>
            <div class="flex justify-between items-start gap-2">
              <div>
                <div class="flex flex-wrap items-center gap-1.5">
                  <span class="text-[11px] font-semibold uppercase px-2 py-0.5 rounded bg-white/90 text-slate-700 border border-slate-200">#${l.row || ""} • ${l.source}</span>
                  <span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded ${theme.statusBadge}">${l.status}</span>
                </div>
                <h3 class="text-base font-bold text-slate-900 mt-1.5">${l.name || "Lead"}</h3>
                <p class="text-xs text-slate-600">+${cleanPhone} • ${l.date || ""}</p>
              </div>
              <div class="flex flex-col items-end gap-1">
                <span class="text-xs font-bold px-2.5 py-0.5 rounded-lg bg-white text-indigo-700 border border-indigo-200">${l.requirement || "-"}</span>
                <span class="text-xs font-bold px-2.5 py-0.5 rounded-lg bg-white text-emerald-700 border border-emerald-200">💰 ${l.budget}</span>
              </div>
            </div>
            <div class="mt-2 text-xs text-slate-700 space-y-1">
              <p><strong>Visit Date:</strong> ${l.visit_date || "-"}</p>
              <p><strong>Notes:</strong> ${l.notes || "-"}</p>
            </div>
          </div>
          <div class="pt-2.5 border-t border-slate-200/70 flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap gap-1.5">
              <a href="tel:+${cleanPhone}" class="bg-slate-900 text-white text-xs font-semibold px-2.5 py-1.5 rounded-lg">Call</a>
              <button onclick="openLeadChat('${cleanPhone}', '${safeName}')" class="bg-emerald-600 text-white text-xs font-semibold px-2.5 py-1.5 rounded-lg">💬 Chat</button>
              <button onclick="sendReminder('${cleanPhone}', '${safeName}', '${safeVisit}')" class="bg-amber-500 text-slate-950 text-xs font-bold px-2.5 py-1.5 rounded-lg" title="Send Site Visit Reminder">🔔 Remind</button>
              <a href="https://wa.me/${cleanPhone}?text=${waMsg}" target="_blank" class="bg-white border border-slate-300 text-slate-800 text-xs font-semibold px-2.5 py-1.5 rounded-lg">WA</a>
              <button onclick="deleteLead(${l.row}, '${cleanPhone}', '${safeName}')" class="bg-rose-100 hover:bg-rose-600 text-rose-700 hover:text-white border border-rose-300 text-xs font-semibold px-2.5 py-1.5 rounded-lg">🗑️</button>
            </div>
            <div class="flex flex-wrap gap-1.5">
              <select onchange="updateLeadField(${l.row}, 'temperature', this.value)" class="border rounded-lg px-2 py-1 text-xs font-bold ${getTempBadge(l.temperature)}">${temps.map(t => `<option value="${t}" ${l.temperature === t ? "selected" : ""}>${t === "Hot" ? "🔥 Hot" : t === "Cold" ? "❄️ Cold" : "🌤️ Warm"}</option>`).join("")}</select>
              <select onchange="updateLeadField(${l.row}, 'budget', this.value)" class="border border-slate-300 rounded-lg px-2 py-1 text-xs font-medium bg-white">${budgets.map(b => `<option value="${b}" ${l.budget === b ? "selected" : ""}>${b === "-" ? "Budget: -" : b}</option>`).join("")}</select>
              <select onchange="updateLeadField(${l.row}, 'status', this.value)" class="border border-slate-300 rounded-lg px-2 py-1 text-xs font-semibold bg-white">${statuses.map(s => `<option value="${s}" ${l.status === s ? "selected" : ""}>${s}</option>`).join("")}</select>
            </div>
          </div>
        </div>`;
    }).join("");
  }

  async function updateLeadField(row, field, value) {
    const item = allLeads.find(x => x.row === row);
    if (!item) return;
    item[field] = value;
    await fetch("/api/leads/update", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ pwd: crmPwd, row, status: item.status, temperature: item.temperature, budget: item.budget }) });
    updateStatsAndCharts();
    renderLeads();
  }

  async function deleteLead(row, phone, name) {
    if (!confirm(`Delete "${name}" (+${phone}) permanently?`)) return;
    allLeads = allLeads.filter(x => x.row !== row);
    updateStatsAndCharts();
    renderLeads();
    await fetch("/api/leads/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, row, phone }) });
    await loadLeads();
  }

  function openAddModal() { document.getElementById("addModal").classList.remove("hidden"); }
  function closeAddModal() { document.getElementById("addModal").classList.add("hidden"); }

  async function saveNewLead() {
    const payload = {
      pwd: crmPwd,
      name: document.getElementById("mName").value.trim(),
      phone: document.getElementById("mPhone").value.trim(),
      requirement: document.getElementById("mReq").value,
      budget: document.getElementById("mBudget").value,
      temperature: document.getElementById("mTemp").value,
      source: document.getElementById("mSource").value,
      visit_date: document.getElementById("mVisit").value.trim(),
      notes: document.getElementById("mNotes").value.trim()
    };
    if (!payload.phone) return alert("Please enter phone number");
    await fetch("/api/leads/add", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload) });
    closeAddModal();
    loadLeads();
  }
</script>
</body>
</html>"""
    return HTMLResponse(content=html_content)


# ---------------------------------------------------------
# 6. CUSTOMER INQUIRY FORM & PRINTABLE QR (WITH SMART CP)
# ---------------------------------------------------------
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

    email = str(body.get("email", "")).strip()
    area = str(body.get("area", "")).strip()
    profession = str(body.get("profession", "")).strip()
    req = str(body.get("requirement", "2 BHK")).strip()
    budget = str(body.get("budget", "-")).strip()
    floor_band = str(body.get("floor_band", "-")).strip()
    purpose = str(body.get("purpose", "-")).strip()
    timeline = str(body.get("timeline", "-")).strip()
    finance = str(body.get("finance", "-")).strip()
    visit_date = str(body.get("visit_date", "-")).strip() or "-"
    if re.match(r"^\d{4}-\d{2}-\d{2}$", visit_date):
        visit_date = datetime.strptime(visit_date, "%Y-%m-%d").strftime("%d %b %Y")

    source_raw = str(body.get("source", "Site Hoarding / Walk-in")).strip()
    cp_name = str(body.get("cp_name", "")).strip()
    cp_firm = str(body.get("cp_firm", "")).strip()
    cp_phone = re.sub(r"\D", "", str(body.get("cp_phone", "")))
    ref_name = str(body.get("ref_name", "")).strip()

    if "Channel Partner" in source_raw:
        if not cp_name or not cp_firm or len(cp_phone) < 10:
            return JSONResponse(
                content={"error": "CP Name, CP Firm Name, and valid 10-digit CP Contact Number are required."},
                status_code=400,
            )
        source_label = f"CP - {cp_name} ({cp_firm})"
    elif "Referral" in source_raw and ref_name:
        source_label = f"Referral - {ref_name}"
    else:
        source_label = source_raw

    notes_parts = []
    if area:
        notes_parts.append(f"Area: {area}")
    if profession:
        notes_parts.append(f"Work: {profession}")
    if email:
        notes_parts.append(f"Email: {email}")
    if floor_band and floor_band != "-":
        notes_parts.append(f"Floor: {floor_band}")
    if purpose and purpose != "-":
        notes_parts.append(f"Purpose: {purpose}")
    if timeline and timeline != "-":
        notes_parts.append(f"Timeline: {timeline}")
    if finance and finance != "-":
        notes_parts.append(f"Mode: {finance}")
    if "Channel Partner" in source_raw:
        notes_parts.append(f"CP: {cp_name} | Firm: {cp_firm} | CP Ph: {cp_phone}")
    elif ref_name:
        notes_parts.append(f"Ref: {ref_name}")
    final_notes = " | ".join(notes_parts) or "-"

    await sync_lead_to_sheet({
        "action": "upsert",
        "name": cust_name,
        "phone": cust_phone,
        "requirement": req,
        "budget": budget,
        "campaign": source_label,
        "visit_date": visit_date,
        "lead_status": "Site Visit Done" if visit_date != "-" else "New Lead",
        "temperature": "Hot",
        "notes": final_notes,
    })

    # Admin la WhatsApp Alert
    admin_ph = re.sub(r"\D", "", ADMIN_ALERT_PHONE)
    if len(admin_ph) == 10:
        admin_ph = "91" + admin_ph
    if admin_ph:
        alert_msg = (
            f"📋 *New Customer Inquiry Form!*\n"
            f"👤 *Name:* {cust_name} (+{cust_phone})\n"
            f"🏠 *Config:* {req} | *Budget:* {budget}\n"
            f"📍 *Source:* {source_label}\n"
            f"📅 *Visit Date:* {visit_date}\n"
            f"📝 *Details:* {final_notes}\n\n"
            f"👉 Open CRM: https://avisha-whatsapp-bot.onrender.com/crm"
        )
        await send_whatsapp_text(admin_ph, alert_msg, sender_role="bot", log_to_crm=False)

    return {"status": "ok"}


@app.get("/cp-form", response_class=HTMLResponse)
@app.get("/inquiry", response_class=HTMLResponse)
async def customer_inquiry_form():
    html = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Avisha | Customer Inquiry Form</title>
  <link rel="icon" type="image/jpeg" href="/icon.jpeg" />
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-100 min-h-screen flex items-center justify-center p-3 sm:p-5 font-sans">
  <div class="bg-white rounded-3xl shadow-xl w-full max-w-lg overflow-hidden border border-slate-200">
    <!-- Header -->
    <div class="bg-gradient-to-r from-slate-900 to-slate-800 text-white p-5 flex items-center justify-between gap-3">
      <div class="flex items-center gap-3">
        <img src="/icon.jpeg" onerror="this.style.display='none'" class="w-11 h-11 rounded-xl bg-white p-0.5 object-contain" />
        <div>
          <h1 class="text-lg font-extrabold tracking-wide">CUSTOMER INQUIRY FORM</h1>
          <p class="text-[11px] text-amber-400 font-semibold">AVISHA • Bhoir Colony, Chinchwad, Pune - 411033</p>
        </div>
      </div>
    </div>

    <form id="inqForm" onsubmit="submitInquiry(event)" class="p-5 space-y-3.5 text-sm">
      <p class="text-[11px] font-bold uppercase tracking-wider text-slate-500 border-b pb-1">Site Visit Registration</p>

      <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Visitor Full Name *</label>
          <input id="custName" required type="text" placeholder="Full Name"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 focus:ring-2 focus:ring-amber-500 outline-none" />
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Mobile / WhatsApp No. *</label>
          <input id="custPhone" required type="tel" pattern="[0-9]{10,12}" placeholder="10-digit mobile"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 focus:ring-2 focus:ring-amber-500 outline-none" />
        </div>
      </div>

      <div class="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Email ID</label>
          <input id="email" type="email" placeholder="Optional"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 outline-none" />
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Current Area</label>
          <input id="area" type="text" placeholder="e.g. Chinchwad"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 outline-none" />
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Profession</label>
          <input id="profession" type="text" placeholder="Company / Work"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 outline-none" />
        </div>
      </div>

      <p class="text-[11px] font-bold uppercase tracking-wider text-slate-500 border-b pb-1 pt-2">1. Home Requirement & Preferences</p>

      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Preferred Configuration *</label>
          <select id="req" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="2 BHK (Type 2)">2 BHK (Type 2)</option>
            <option value="2 BHK (Type 3)">2 BHK (Type 3)</option>
            <option value="2.5 BHK (Type 1)">2.5 BHK (Type 1)</option>
            <option value="3 BHK (Type 4)">3 BHK (Type 4)</option>
          </select>
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Budget Range</label>
          <select id="budget" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="70L - 80L">70L - 80L</option>
            <option value="80L - 1 Cr">80L - 1 Cr</option>
            <option value="1 Cr - 1.20 Cr">1 Cr - 1.20 Cr</option>
          </select>
        </div>
      </div>

      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Preferred Floor Band</label>
          <select id="floorBand" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="Lower (1-4)">Lower (1–4)</option>
            <option value="Mid (5-8)">Mid (5–8)</option>
            <option value="Higher (9-12)">Higher (9–12)</option>
            <option value="Any">Any Floor</option>
          </select>
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Buying Timeline</label>
          <select id="timeline" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="Immediate">Immediate</option>
            <option value="1-3 Months">1–3 Months</option>
            <option value="3-6 Months">3–6 Months</option>
          </select>
        </div>
      </div>

      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Purchase Purpose</label>
          <select id="purpose" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="Self-Use">Self-Use</option>
            <option value="Investment">Investment</option>
          </select>
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Financing Mode</label>
          <select id="finance" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="Home Loan">Home Loan</option>
            <option value="Self-Funded">Self-Funded</option>
          </select>
        </div>
      </div>

      <div>
        <label class="block text-xs font-bold text-slate-600 mb-1">Visit Date *</label>
        <input id="visitDate" required type="date"
          class="w-full border border-slate-300 rounded-xl px-3 py-2 focus:ring-2 focus:ring-amber-500 outline-none" />
      </div>

      <p class="text-[11px] font-bold uppercase tracking-wider text-slate-500 border-b pb-1 pt-2">2. How did you hear about Avisha?</p>

      <div>
        <label class="block text-xs font-bold text-slate-600 mb-1">Lead Source *</label>
        <select id="source" onchange="handleSourceChange()" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white font-semibold">
          <option value="Site Hoarding / Walk-in">Site Hoarding / Walk-in</option>
          <option value="Instagram / Facebook Ad">Instagram / Facebook Ad</option>
          <option value="Google / Maps">Google / Maps</option>
          <option value="Newspaper / Pamphlet">Newspaper / Pamphlet</option>
          <option value="Friend / Family Referral">Friend / Family Referral</option>
          <option value="Channel Partner (CP)">Channel Partner (CP)</option>
        </select>
      </div>

      <!-- Conditional Referral Box -->
      <div id="refBox" class="hidden bg-sky-50 border border-sky-200 p-3 rounded-2xl">
        <label class="block text-xs font-bold text-sky-900 mb-1">Referral Name</label>
        <input id="refName" type="text" placeholder="Friend / Family Member Name"
          class="w-full border border-sky-300 bg-white rounded-xl px-3 py-2 outline-none" />
      </div>

      <!-- Conditional Channel Partner Box (Only shown if CP selected) -->
      <div id="cpBox" class="hidden bg-amber-50 border border-amber-300 p-3.5 rounded-2xl space-y-2.5">
        <p class="text-[11px] font-bold uppercase text-amber-800">Channel Partner Details (All Required)</p>
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          <div>
            <label class="block text-xs font-bold text-slate-700 mb-1">CP Name *</label>
            <input id="cpName" type="text" placeholder="Partner / Broker Name"
              class="w-full border border-amber-300 bg-white rounded-xl px-3 py-2 outline-none" />
          </div>
          <div>
            <label class="block text-xs font-bold text-slate-700 mb-1">CP Firm Name *</label>
            <input id="cpFirm" type="text" placeholder="e.g. Realty Firm"
              class="w-full border border-amber-300 bg-white rounded-xl px-3 py-2 outline-none" />
          </div>
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">CP Contact Number *</label>
          <input id="cpPhone" type="tel" pattern="[0-9]{10,12}" placeholder="10-digit CP mobile"
            class="w-full border border-amber-300 bg-white rounded-xl px-3 py-2 outline-none" />
        </div>
      </div>

      <button id="submitBtn" type="submit"
        class="w-full bg-slate-900 hover:bg-slate-800 text-amber-400 font-bold py-3 rounded-xl shadow-md transition mt-2">
        Submit Inquiry ✓
      </button>

      <p class="text-[10px] text-center text-slate-400 pt-1">
        Shreenath Bhavana Developers • WeR1 Group | MahaRERA: PR1260002602876
      </p>
    </form>

    <div id="successBox" class="hidden p-8 text-center space-y-3">
      <div class="text-5xl">✅</div>
      <h2 class="text-xl font-bold text-emerald-700">Thank You for Visiting Avisha!</h2>
      <p class="text-xs text-slate-600">Your inquiry has been registered with <strong>Shreenath Bhavana Developers • WeR1 Group</strong>. Our team will connect with you shortly.</p>
      <button onclick="location.reload()" class="mt-3 bg-slate-900 text-white text-xs font-semibold px-4 py-2 rounded-xl">
        New Inquiry Form
      </button>
    </div>
  </div>

<script>
  document.getElementById("visitDate").valueAsDate = new Date();

  function handleSourceChange() {
    const src = document.getElementById("source").value;
    const cpBox = document.getElementById("cpBox");
    const refBox = document.getElementById("refBox");
    const isCp = src === "Channel Partner (CP)";
    const isRef = src === "Friend / Family Referral";

    cpBox.classList.toggle("hidden", !isCp);
    refBox.classList.toggle("hidden", !isRef);

    // Channel Partner select kela tarach he 3 boxes compulsory hotil
    document.getElementById("cpName").required = isCp;
    document.getElementById("cpFirm").required = isCp;
    document.getElementById("cpPhone").required = isCp;
  }

  async function submitInquiry(e) {
    e.preventDefault();

    const src = document.getElementById("source").value;
    const cpName = document.getElementById("cpName").value.trim();
    const cpFirm = document.getElementById("cpFirm").value.trim();
    const cpPhone = document.getElementById("cpPhone").value.replace(/\\D/g, "");

    // Strict Validation: CP select kelyavar kahi rikaama asel tar submit thambavel
    if (src === "Channel Partner (CP)") {
      if (!cpName || !cpFirm || cpPhone.length < 10) {
        alert("Please enter CP Name, CP Firm Name, and a valid 10-digit CP Contact Number.");
        if (!cpName) document.getElementById("cpName").focus();
        else if (!cpFirm) document.getElementById("cpFirm").focus();
        else document.getElementById("cpPhone").focus();
        return;
      }
    }

    const btn = document.getElementById("submitBtn");
    btn.disabled = true;
    btn.innerText = "Submitting...";

    const payload = {
      customer_name: document.getElementById("custName").value.trim(),
      customer_phone: document.getElementById("custPhone").value.trim(),
      email: document.getElementById("email").value.trim(),
      area: document.getElementById("area").value.trim(),
      profession: document.getElementById("profession").value.trim(),
      requirement: document.getElementById("req").value,
      budget: document.getElementById("budget").value,
      floor_band: document.getElementById("floorBand").value,
      timeline: document.getElementById("timeline").value,
      purpose: document.getElementById("purpose").value,
      finance: document.getElementById("finance").value,
      visit_date: document.getElementById("visitDate").value,
      source: src,
      ref_name: document.getElementById("refName").value.trim(),
      cp_name: cpName,
      cp_firm: cpFirm,
      cp_phone: cpPhone,
    };

    try {
      const res = await fetch("/api/inquiry", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (res.status === 200) {
        document.getElementById("inqForm").classList.add("hidden");
        document.getElementById("successBox").classList.remove("hidden");
      } else {
        const err = await res.json().catch(() => ({}));
        alert(err.error || "Submission failed. Please check all required fields.");
        btn.disabled = false;
        btn.innerText = "Submit Inquiry ✓";
      }
    } catch (err) {
      alert("Network error. Please try again.");
      btn.disabled = false;
      btn.innerText = "Submit Inquiry ✓";
    }
  }
</script>
</body>
</html>"""
    return HTMLResponse(content=html)


@app.get("/cp-qr", response_class=HTMLResponse)
@app.get("/inquiry-qr", response_class=HTMLResponse)
async def inquiry_printable_qr(request: Request):
    form_url = str(request.base_url).rstrip("/") + "/inquiry"
    encoded_url = urllib.parse.quote(form_url, safe="")
    qr_img = f"https://api.qrserver.com/v1/create-qr-code/?size=400x400&data={encoded_url}"
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Avisha Customer Inquiry QR Standee</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <style>@media print {{ .no-print {{ display: none; }} }}</style>
</head>
<body class="bg-slate-100 min-h-screen flex flex-col items-center justify-center p-6">
  <div class="bg-white rounded-3xl shadow-2xl border-4 border-slate-900 p-8 max-w-sm w-full text-center space-y-4">
    <img src="/icon.jpeg" onerror="this.style.display='none'" class="w-16 h-16 mx-auto rounded-2xl object-contain border" />
    <div>
      <h1 class="text-2xl font-extrabold text-slate-900 tracking-wide">AVISHA</h1>
      <p class="text-xs font-bold uppercase tracking-widest text-amber-600">By WeR1 Group • Chinchwad</p>
    </div>
    <div class="bg-amber-50 border-2 border-amber-400 rounded-2xl p-4 inline-block">
      <img src="{qr_img}" alt="Customer Inquiry QR" class="w-60 h-60 mx-auto rounded-lg" />
    </div>
    <div>
      <p class="text-base font-extrabold text-slate-900">Customer Inquiry Form</p>
      <p class="text-xs text-slate-600 mt-1">Scan this QR code to register your site visit &amp; get project details.</p>
    </div>
    <p class="text-[10px] text-slate-400 break-all">{form_url}</p>
  </div>
  <button onclick="window.print()" class="no-print mt-6 bg-slate-900 text-amber-400 font-bold px-6 py-3 rounded-xl shadow-lg hover:bg-slate-800">
    🖨️ Print QR Standee
  </button>
</body>
</html>"""
    return HTMLResponse(content=html)import os
import re
import json
import asyncio
import urllib.parse
import httpx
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
# Fakta 1 Admin number (Live messages & leads alerts sathi)
ADMIN_ALERT_PHONE = os.getenv("ADMIN_ALERT_PHONE", "")
# 3 Numbers comma ne separate (Fakta roj ratri 9:00 PM Daily Report sathi)
DAILY_REPORT_PHONES = os.getenv("DAILY_REPORT_PHONES", "")

IST = timezone(timedelta(hours=5, minutes=30))

# In-memory user session & live chat store (synced with Google Sheet 'Chats' tab)
user_sessions = {}
chat_threads = {}
message_counter = 0
chats_hydrated = False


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
    thread["messages"].append({
        "seq": message_counter,
        "sender": sender,
        "text": text,
        "time": ts,
    })
    if len(thread["messages"]) > 100:
        thread["messages"] = thread["messages"][-100:]

    if persist:
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(save_chat_to_sheet_bg(clean, thread["name"], sender, text, ts))
        except RuntimeError:
            pass


async def hydrate_chats_from_sheet():
    global chats_hydrated, message_counter
    if chats_hydrated or not GOOGLE_SHEET_WEBHOOK_URL:
        return
    try:
        url = f"{GOOGLE_SHEET_WEBHOOK_URL}?action=chats"
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            resp = await client.get(url)
            data = resp.json()
            rows = data.get("chats", [])
            for r in rows:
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


# Multi-language Content Dictionary (Google Calendar removed — Location only)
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
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "messaging_product": "whatsapp",
        "to": to_phone,
        "type": "text",
        "text": {"body": text},
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(url, headers=headers, json=payload)
        return resp.status_code < 400


async def send_whatsapp_buttons(to_phone: str, body_text: str, buttons: list):
    btn_labels = " | ".join([b["title"] for b in buttons[:3]])
    log_chat_message(to_phone, "", "bot", f"{body_text}\n[Options: {btn_labels}]")
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        return
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json",
    }
    btn_payload = [
        {"type": "reply", "reply": {"id": b["id"], "title": b["title"][:20]}}
        for b in buttons[:3]
    ]
    payload = {
        "messaging_product": "whatsapp",
        "to": to_phone,
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": body_text},
            "action": {"buttons": btn_payload},
        },
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        await client.post(url, headers=headers, json=payload)


async def send_whatsapp_list(to_phone: str, body_text: str, button_label: str, section_title: str, rows: list):
    row_titles = " | ".join([r["title"] for r in rows[:6]])
    log_chat_message(to_phone, "", "bot", f"{body_text}\n[List: {row_titles}]")
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        return
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "messaging_product": "whatsapp",
        "to": to_phone,
        "type": "interactive",
        "interactive": {
            "type": "list",
            "body": {"text": body_text},
            "action": {
                "button": button_label[:20],
                "sections": [{"title": section_title[:24], "rows": rows[:10]}],
            },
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
        rows.append({
            "id": f"vdate_{date_val}",
            "title": f"{day_name}, {d.strftime('%d %b')}"[:24],
            "description": date_val,
        })
    prompt = "📅 Please select your preferred *Site Visit Date*:"
    btn = "Choose Date"
    if lang == "mr":
        prompt = "📅 कृपया आपली पसंतीची *साइट व्हिजिट तारीख* निवडा:"
        btn = "तारीख निवडा"
    elif lang == "hi":
        prompt = "📅 कृपया अपनी पसंदीदा *साइट विज़िट तारीख* चुनें:"
        btn = "तारीख चुनें"
    await send_whatsapp_list(to_phone, prompt, btn, "Available Dates", rows)


async def send_time_picker(to_phone: str, selected_date: str, lang: str = "en"):
    slots = [
        ("slot_10_12", "10:00 AM - 12:00 PM", "Morning Visit"),
        ("slot_12_02", "12:00 PM - 2:00 PM", "Mid-day Visit"),
        ("slot_03_05", "3:00 PM - 5:00 PM", "Afternoon Visit"),
        ("slot_05_07", "5:00 PM - 7:00 PM", "Evening Visit"),
    ]
    rows = [{"id": s[0], "title": s[1], "description": s[2]} for s in slots]
    prompt = f"⏰ Great! Now choose a *Time Slot* for *{selected_date}*:"
    btn = "Choose Time"
    if lang == "mr":
        prompt = f"⏰ उत्तम! आता *{selected_date}* साठी *वेळ* निवडा:"
        btn = "वेळ निवडा"
    elif lang == "hi":
        prompt = f"⏰ बढ़िया! अब *{selected_date}* के लिए *समय* चुनें:"
        btn = "समय चुनें"
    await send_whatsapp_list(to_phone, prompt, btn, "Time Slots", rows)


async def send_brochure(to_phone: str, lang: str = "en"):
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        return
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
                await client.post(
                    msg_url,
                    headers={**auth_headers, "Content-Type": "application/json"},
                    json=payload,
                )
                return

    if BROCHURE_PDF_URL:
        await send_whatsapp_text(to_phone, t["brochure_fallback"].format(url=BROCHURE_PDF_URL))
    else:
        await send_whatsapp_text(to_phone, t["brochure_pending"])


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
            data = resp.json()
            return data.get("leads", [])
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


# ---------------------------------------------------------
# 1. HEALTH CHECK, APP ICON & PWA MANIFEST
# ---------------------------------------------------------
@app.get("/")
async def home():
    return {
        "status": "running",
        "project": "AVISHA by WER1 Group",
        "crm_url": "/crm",
        "inquiry_form": "/inquiry",
        "inquiry_qr": "/inquiry-qr",
        "cp_register": "/cp-register",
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
        entries = data.get("entry", [])
        for entry in entries:
            for change in entry.get("changes", []):
                value = change.get("value", {})
                messages = value.get("messages", [])
                contacts = value.get("contacts", [])
                profile_name = (
                    contacts[0].get("profile", {}).get("name", "WhatsApp Lead")
                    if contacts
                    else "WhatsApp Lead"
                )

                for msg in messages:
                    from_phone = msg.get("from", "")
                    msg_type = msg.get("type", "")
                    text_body = ""
                    button_id = ""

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

                    # Live alerts FAKTA 1 ADMIN_ALERT_PHONE var jatil
                    clean_ph = re.sub(r"\D", "", from_phone)
                    admin_ph = re.sub(r"\D", "", ADMIN_ALERT_PHONE)
                    if len(admin_ph) == 10:
                        admin_ph = "91" + admin_ph

                    if admin_ph and clean_ph != admin_ph:
                        alert_msg = (
                            f"🔔 *New Message on Avisha Bot!*\n"
                            f"👤 *Name:* {profile_name}\n"
                            f"📱 *Phone:* +{clean_ph}\n"
                            f"💬 *Msg:* {text_body}\n\n"
                            f"👉 Open CRM: https://avisha-whatsapp-bot.onrender.com/crm"
                        )
                        await send_whatsapp_text(admin_ph, alert_msg, sender_role="bot", log_to_crm=False)

                    if chat_threads.get(clean_ph, {}).get("bot_paused"):
                        continue

                    await process_bot_conversation(from_phone, profile_name, text_body, button_id)
    except Exception as e:
        print("Webhook Error:", e)

    return JSONResponse(content={"status": "received"}, status_code=200)


async def process_bot_conversation(phone: str, name: str, text: str, button_id: str):
    session = user_sessions.get(
        phone, {"step": "start", "name": name, "req": "-", "budget": "-", "lang": "en"}
    )
    lower_text = text.lower()
    lang = session.get("lang", "en")
    t = MESSAGES.get(lang, MESSAGES["en"])

    # A. Handle Date Selection (List Reply)
    if button_id.startswith("vdate_"):
        selected_date = button_id.replace("vdate_", "").strip()
        session["visit_date"] = selected_date
        session["step"] = "picked_date"
        user_sessions[phone] = session
        await send_time_picker(phone, selected_date, lang)
        return

    # B. Handle Time Slot Selection (List Reply)
    if button_id.startswith("slot_"):
        date_str = session.get("visit_date", (datetime.now(IST) + timedelta(days=1)).strftime("%d %b %Y"))
        time_slot = text or "10:00 AM - 12:00 PM"
        visit_full = f"{date_str}, {time_slot}"

        await sync_lead_to_sheet({
            "action": "upsert",
            "name": session.get("name", name),
            "phone": phone,
            "requirement": session.get("req", "-"),
            "budget": session.get("budget", "-"),
            "visit_date": visit_full,
            "lead_status": "Site Visit Scheduled",
            "temperature": "Hot",
            "notes": f"Booked Slot: {visit_full} ({lang.upper()})",
        })
        session["step"] = "completed"
        user_sessions[phone] = session

        await send_whatsapp_text(
            phone,
            t["confirmed_visit"].format(
                date_str=date_str,
                time_slot=time_slot,
                maps_url=SITE_MAPS_URL,
            ),
        )
        return

    # C. Trigger Site Visit Date Picker
    if button_id in ["pick_visit_date", "visit_weekend", "visit_tomorrow"] or "visit" in lower_text or "व्हिजिट" in lower_text or "विज़िट" in lower_text:
        await send_date_picker(phone, lang)
        return

    # D. Callback Request
    if button_id == "call_me":
        await sync_lead_to_sheet({
            "action": "upsert",
            "name": session.get("name", name),
            "phone": phone,
            "requirement": session.get("req", "-"),
            "budget": session.get("budget", "-"),
            "lead_status": "Contacted",
            "temperature": "Hot",
            "notes": f"Requested Callback ({lang.upper()})",
        })
        await send_whatsapp_text(phone, t["confirmed_call"])
        return

    # E. Language Selection
    if button_id in ["lang_en", "lang_mr", "lang_hi"] or lower_text in ["english", "मराठी", "marathi", "हिंदी", "hindi"]:
        if button_id == "lang_mr" or lower_text in ["मराठी", "marathi"]:
            lang = "mr"
        elif button_id == "lang_hi" or lower_text in ["हिंदी", "hindi"]:
            lang = "hi"
        else:
            lang = "en"
        session["lang"] = lang
        session["step"] = "asked_bhk"
        user_sessions[phone] = session
        t = MESSAGES[lang]
        await send_whatsapp_buttons(
            phone,
            t["ask_bhk"].format(name=session["name"]),
            [
                {"id": "req_2bhk", "title": "2 BHK"},
                {"id": "req_2_5bhk", "title": "2.5 BHK"},
                {"id": "req_3bhk", "title": "3 BHK"},
            ],
        )
        return

    # F. BHK Selection
    if button_id in ["req_2bhk", "req_2_5bhk", "req_3bhk"] or any(k in lower_text for k in ["2 bhk", "2bhk", "2.5", "3 bhk", "3bhk"]):
        if "2.5" in lower_text or button_id == "req_2_5bhk":
            req = "2.5 BHK"
        elif "3" in lower_text or button_id == "req_3bhk":
            req = "3 BHK"
        else:
            req = "2 BHK"
        session["req"] = req
        session["step"] = "asked_budget"
        user_sessions[phone] = session
        await sync_lead_to_sheet({
            "action": "upsert",
            "name": session["name"],
            "phone": phone,
            "requirement": req,
            "campaign": "WhatsApp Bot",
            "lead_status": "New Lead",
            "temperature": "Warm",
            "notes": f"Selected {req} ({lang.upper()})",
        })
        await send_whatsapp_buttons(
            phone,
            t["ask_budget"].format(name=session["name"], req=req),
            [
                {"id": "bud_70_80", "title": "70L - 80L"},
                {"id": "bud_80_1cr", "title": "80L - 1 Cr"},
                {"id": "bud_1cr_120", "title": "1 Cr - 1.20 Cr"},
            ],
        )
        return

    # G. Budget Selection
    if button_id in ["bud_70_80", "bud_80_1cr", "bud_1cr_120"] or session.get("step") == "asked_budget":
        if button_id == "bud_70_80" or "70" in lower_text:
            budget = "70L - 80L"
        elif button_id == "bud_80_1cr" or "80" in lower_text:
            budget = "80L - 1 Cr"
        elif button_id == "bud_1cr_120" or "1.20" in lower_text or "1 cr" in lower_text:
            budget = "1 Cr - 1.20 Cr"
        else:
            budget = text if text else "70L - 80L"
        session["budget"] = budget
        session["step"] = "asked_visit"
        user_sessions[phone] = session
        await sync_lead_to_sheet({
            "action": "upsert",
            "name": session["name"],
            "phone": phone,
            "requirement": session.get("req", "-"),
            "budget": budget,
            "campaign": "WhatsApp Bot",
            "lead_status": "New Lead",
            "temperature": "Hot",
            "notes": f"Config: {session.get('req', '-')} | Budget: {budget} ({lang.upper()})",
        })
        await send_brochure(phone, lang)
        await send_whatsapp_buttons(
            phone,
            t["brochure_sent"].format(name=session["name"], req=session.get("req", "-"), budget=budget),
            [
                {"id": "pick_visit_date", "title": t["btn_pick_date"]},
                {"id": "call_me", "title": t["btn_call"]},
            ],
        )
        return

    # H. Brochure Keyword
    if "brochure" in lower_text or "pdf" in lower_text or button_id == "get_brochure":
        await sync_lead_to_sheet({
            "action": "upsert",
            "name": session["name"],
            "phone": phone,
            "campaign": "WhatsApp Bot",
            "notes": f"Requested Brochure ({lang.upper()})",
        })
        await send_brochure(phone, lang)
        return

    # I. Welcome / Language Prompt
    session["step"] = "asked_lang"
    session["name"] = name
    user_sessions[phone] = session
    await sync_lead_to_sheet({
        "action": "upsert",
        "name": name,
        "phone": phone,
        "campaign": "WhatsApp Bot",
        "lead_status": "New Lead",
        "temperature": "Warm",
    })
    lang_welcome = (
        f"Welcome to *AVISHA by WER1 Group*, *{name}*! 🙏\n\n"
        "Please select your preferred language:\n"
        "कृपया आपली भाषा निवडा / कृपया अपनी भाषा चुनें:"
    )
    await send_whatsapp_buttons(
        phone,
        lang_welcome,
        [
            {"id": "lang_en", "title": "English"},
            {"id": "lang_mr", "title": "मराठी"},
            {"id": "lang_hi", "title": "हिंदी"},
        ],
    )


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
                    value = change.get("value", {})
                    leadgen_id = value.get("leadgen_id")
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

    field_data = data.get("field_data", [])
    lead_name, lead_phone, lead_req, lead_budget = "Meta Ad Lead", "", "-", "-"
    for item in field_data:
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
        "action": "upsert",
        "name": lead_name,
        "phone": lead_phone,
        "requirement": lead_req,
        "budget": lead_budget,
        "campaign": "Meta Lead Ad",
        "lead_status": "New Lead",
        "temperature": "Warm",
        "notes": f"Lead ID: {leadgen_id}",
    })
    if lead_phone:
        await send_whatsapp_text(
            lead_phone,
            f"Thank you for inquiring about *AVISHA by WER1 Group*, *{lead_name}*! 🙏\n\nWe have shared the project E-Brochure below. Our sales executive will connect with you shortly.",
        )
        await send_brochure(lead_phone, "en")


# ---------------------------------------------------------
# 4. DAILY SUMMARY REPORT (3 NUMBERS) & SITE VISIT REMINDER
# ---------------------------------------------------------
@app.get("/api/daily-report")
async def api_daily_report(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    leads = await fetch_leads_from_sheet()
    inv = await fetch_inventory_from_sheet()

    total_leads = len(leads)
    hot_leads = sum(1 for l in leads if l.get("temperature") == "Hot")
    new_leads = sum(1 for l in leads if l.get("lead_status") == "New Lead")
    visits = sum(1 for l in leads if "Site Visit" in str(l.get("lead_status", "")))
    booked_leads = sum(1 for l in leads if l.get("lead_status") == "Booked")

    inv_avail = sum(1 for f in inv if f.get("status") == "Available")
    inv_hold = sum(1 for f in inv if f.get("status") == "Hold")
    inv_booked = sum(1 for f in inv if f.get("status") == "Booked")

    report_text = (
        f"📊 *AVISHA Daily Summary Report*\n"
        f"📅 _{now_ist_str()}_\n\n"
        f"*Leads Overview:*\n"
        f"• Total Leads: *{total_leads}*\n"
        f"• 🔥 Hot Leads: *{hot_leads}*\n"
        f"• 🆕 New Leads: *{new_leads}*\n"
        f"• 📍 Site Visits: *{visits}*\n"
        f"• 🏆 Booked: *{booked_leads}*\n\n"
        f"*48-Flat Inventory:*\n"
        f"• ✅ Available: *{inv_avail}*\n"
        f"• ⏳ Hold: *{inv_hold}*\n"
        f"• 🔒 Booked/Sold: *{inv_booked}*\n\n"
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
        ok = await send_whatsapp_text(ph, report_text, sender_role="bot", log_to_crm=False)
        if ok:
            sent_count += 1

    return {
        "status": "sent" if sent_count > 0 else "no_phones",
        "sent_count": sent_count,
        "report": report_text,
    }


@app.post("/api/leads/remind")
async def api_send_visit_reminder(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = re.sub(r"\D", "", str(body.get("phone", "")))
    if len(phone) == 10:
        phone = "91" + phone
    name = body.get("name", "Sir/Madam")
    visit_date = body.get("visit_date", "-")
    if not phone:
        return JSONResponse(content={"error": "Missing phone"}, status_code=400)

    if visit_date and visit_date != "-":
        msg = (
            f"Hello *{name}*! 🙏\n\n"
            f"This is a friendly reminder for your upcoming *Site Visit* at *AVISHA by WER1 Group*:\n"
            f"📅 *Schedule:* {visit_date}\n"
            f"📍 *Google Maps Location:* {SITE_MAPS_URL}\n\n"
            f"Looking forward to welcoming you! Feel free to reply if you need any help with directions."
        )
    else:
        msg = (
            f"Hello *{name}*! 🙏\n\n"
            f"Thank you for your interest in *AVISHA by WER1 Group* (2, 2.5 & 3 BHK Residences, Chinchwad).\n"
            f"Would you like to visit our site this week? Reply *Visit* to book your preferred date & time slot!\n\n"
            f"📍 *Location:* {SITE_MAPS_URL}"
        )
    ok = await send_whatsapp_text(phone, msg, sender_role="agent")
    return {"status": "sent" if ok else "failed"}


# ---------------------------------------------------------
# 5. CUSTOM WEB APP CRM, INVENTORY & LIVE WHATSAPP API
# ---------------------------------------------------------
@app.get("/api/leads")
async def api_get_leads(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    leads = await fetch_leads_from_sheet()
    return {"leads": leads}


@app.get("/api/inventory")
async def api_get_inventory(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    inv = await fetch_inventory_from_sheet()
    return {"inventory": inv}


@app.post("/api/inventory/update")
async def api_update_inventory(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    res = await sync_lead_to_sheet({
        "action": "update_inventory",
        "row": body.get("row"),
        "status": body.get("status"),
        "buyer_name": body.get("buyer_name", ""),
        "buyer_phone": body.get("buyer_phone", ""),
        "booking_date": body.get("booking_date", ""),
        "price_token": body.get("price_token", ""),
        "notes": body.get("notes", ""),
    })
    return res


@app.get("/api/chats")
async def api_get_chats(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    if not chats_hydrated:
        await hydrate_chats_from_sheet()
    sorted_threads = sorted(
        chat_threads.values(),
        key=lambda x: x.get("last_seq", 0),
        reverse=True,
    )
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


@app.post("/api/chats/send")
async def api_send_chat(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = re.sub(r"\D", "", body.get("phone", ""))
    if len(phone) == 10:
        phone = "91" + phone
    message = body.get("message", "").strip()
    if not phone or not message:
        return JSONResponse(content={"error": "Missing phone or message"}, status_code=400)
    if phone in chat_threads:
        chat_threads[phone]["bot_paused"] = True
        chat_threads[phone]["unread"] = 0
    ok = await send_whatsapp_text(phone, message, sender_role="agent")
    return {"status": "sent" if ok else "logged", "thread": chat_threads.get(phone)}


@app.post("/api/chats/send_media")
async def api_send_chat_media(
    pwd: str = Form(""),
    phone: str = Form(""),
    name: str = Form("Lead"),
    caption: str = Form(""),
    file: UploadFile = File(...),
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
    files = {"file": (filename, file_bytes, mime_type)}
    data_form = {"messaging_product": "whatsapp"}

    async with httpx.AsyncClient(timeout=30.0) as client:
        up_resp = await client.post(upload_url, headers=headers, data=data_form, files=files)
        if up_resp.status_code >= 400:
            return JSONResponse(content={"error": "Media upload failed", "details": up_resp.text}, status_code=400)
        media_id = up_resp.json().get("id")
        msg_url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
        if is_image:
            payload = {"messaging_product": "whatsapp", "to": clean_phone, "type": "image", "image": {"id": media_id, "caption": caption}}
        else:
            payload = {"messaging_product": "whatsapp", "to": clean_phone, "type": "document", "document": {"id": media_id, "filename": filename, "caption": caption}}
        send_resp = await client.post(
            msg_url,
            headers={"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"},
            json=payload,
        )

    if clean_phone in chat_threads:
        chat_threads[clean_phone]["bot_paused"] = True
        chat_threads[clean_phone]["unread"] = 0
    label = f"📎 Sent file: {filename}" + (f"\n{caption}" if caption else "")
    log_chat_message(clean_phone, name, "agent", label)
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
    res = await sync_lead_to_sheet({
        "action": "update_status",
        "row": body.get("row"),
        "lead_status": body.get("status"),
        "temperature": body.get("temperature"),
        "budget": body.get("budget"),
        "visit_date": body.get("visit_date"),
        "notes": body.get("notes"),
    })
    return res


@app.post("/api/leads/delete")
async def api_delete_lead(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    clean_phone = re.sub(r"\D", "", str(body.get("phone", "")))
    if clean_phone in chat_threads:
        del chat_threads[clean_phone]
    if clean_phone in user_sessions:
        del user_sessions[clean_phone]
    res = await sync_lead_to_sheet({"action": "delete", "row": body.get("row"), "phone": clean_phone})
    return res


@app.post("/api/leads/add")
async def api_add_lead(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    phone = re.sub(r"\D", "", body.get("phone", ""))
    if len(phone) == 10:
        phone = "91" + phone
    res = await sync_lead_to_sheet({
        "action": "upsert",
        "name": body.get("name", "Walk-in / Call Lead"),
        "phone": phone,
        "requirement": body.get("requirement", "-"),
        "budget": body.get("budget", "-"),
        "campaign": body.get("source", "Manual CRM"),
        "visit_date": body.get("visit_date", "-"),
        "lead_status": body.get("status", "New Lead"),
        "temperature": body.get("temperature", "Warm"),
        "notes": body.get("notes", ""),
    })
    return res


@app.get("/crm", response_class=HTMLResponse)
async def crm_dashboard():
    html_content = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Avisha CRM | Sales, Inventory & WhatsApp</title>
  <link rel="manifest" href="/manifest.json" />
  <link rel="icon" type="image/jpeg" href="/icon.jpeg" />
  <link rel="apple-touch-icon" href="/icon.jpeg" />
  <meta name="theme-color" content="#0f172a" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
  <meta name="apple-mobile-web-app-title" content="Avisha CRM" />
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
</head>
<body class="bg-slate-100 text-slate-800 font-sans">

  <!-- Incoming Message Toast Banner -->
  <div id="toastBanner" onclick="openToastChat()" class="hidden fixed top-4 right-4 left-4 sm:left-auto sm:w-96 bg-emerald-900 text-white p-3.5 rounded-2xl shadow-2xl border-2 border-emerald-400 z-50 cursor-pointer flex items-center justify-between gap-3">
    <div>
      <p class="text-[11px] font-bold uppercase tracking-wider text-emerald-300">🔔 New WhatsApp Message</p>
      <p id="toastTitle" class="font-bold text-sm">Customer</p>
      <p id="toastBody" class="text-xs text-emerald-100 truncate max-w-[240px]">Message text</p>
    </div>
    <span class="bg-emerald-500 text-slate-950 font-bold text-xs px-2.5 py-1.5 rounded-xl">Reply</span>
  </div>

  <!-- Login Screen -->
  <div id="loginBox" class="min-h-screen flex items-center justify-center p-4">
    <div class="bg-white p-6 rounded-2xl shadow-lg w-full max-w-sm">
      <div class="flex items-center gap-3 mb-3">
        <img src="/icon.jpeg" onerror="this.style.display='none'" class="w-12 h-12 rounded-xl object-contain border border-slate-200" />
        <div>
          <h1 class="text-2xl font-bold text-slate-900">Avisha CRM</h1>
          <p class="text-xs text-slate-500">WER1 Group — Sales & Inventory</p>
        </div>
      </div>
      <input id="pwdInput" type="password" placeholder="Enter CRM Password"
        class="w-full border border-slate-300 rounded-lg px-3 py-2 mb-3 focus:outline-none focus:ring-2 focus:ring-amber-500" />
      <button onclick="login()" class="w-full bg-slate-900 text-white font-semibold py-2 rounded-lg hover:bg-slate-800">
        Open CRM
      </button>
      <p id="loginErr" class="text-red-600 text-xs mt-2 hidden">Invalid password. Try again.</p>
    </div>
  </div>

  <!-- Main CRM Dashboard -->
  <div id="crmApp" class="hidden max-w-6xl mx-auto p-3 sm:p-4 pb-20">
    <!-- Top Header -->
    <div class="flex flex-wrap items-center justify-between gap-3 bg-gradient-to-r from-slate-900 via-slate-800 to-slate-900 text-white p-4 rounded-2xl shadow-md mb-4">
      <div class="flex items-center gap-3">
        <img src="/icon.jpeg" onerror="this.style.display='none'" class="w-10 h-10 rounded-xl bg-white p-0.5 object-contain" />
        <div>
          <h1 class="text-lg sm:text-xl font-bold tracking-wide">Avisha CRM</h1>
          <p class="text-[11px] text-slate-300">IST Live Synced • Chats Saved in Sheet</p>
        </div>
      </div>
      <div class="flex flex-wrap gap-1.5">
        <button id="tabLeadsBtn" onclick="switchTab('leads')" class="bg-white text-slate-900 font-bold text-xs px-3 py-2 rounded-xl">📊 Leads</button>
        <button id="tabInvBtn" onclick="switchTab('inventory')" class="bg-amber-600 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-amber-500">🏢 Inventory</button>
        <button id="tabChatBtn" onclick="switchTab('chat')" class="bg-emerald-600 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-emerald-500">
          💬 Chat <span id="unreadBadge" class="hidden ml-1 bg-rose-500 text-white text-[10px] px-1.5 py-0.5 rounded-full">0</span>
        </button>
        <a href="/inquiry" target="_blank" class="bg-orange-500 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-orange-400">📋 Inquiry Form</a>
        <a href="/inquiry-qr" target="_blank" class="bg-slate-600 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-slate-500">📱 Form QR</a>
        <a href="/cp-register" target="_blank" class="bg-amber-700 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-amber-600">🤝 CP Reg</a>
        <button onclick="sendDailyReport()" class="bg-purple-600 text-white font-semibold text-xs px-3 py-2 rounded-xl hover:bg-purple-500" title="Send Summary Report to 3 Numbers">📋 Report</button>
        <button onclick="exportLeadsCSV()" class="bg-sky-600 text-white font-semibold text-xs px-3 py-2 rounded-xl hover:bg-sky-500" title="Download Leads Excel/CSV">⬇️ Leads</button>
        <button onclick="exportInventoryCSV()" class="bg-teal-600 text-white font-semibold text-xs px-3 py-2 rounded-xl hover:bg-teal-500" title="Download Inventory Excel/CSV">⬇️ Inv</button>
        <button id="notifBtn" onclick="enableNotifications()" class="bg-indigo-600 text-white font-semibold text-xs px-2.5 py-2 rounded-xl hover:bg-indigo-500">🔔</button>
        <button onclick="openAddModal()" class="bg-amber-400 text-slate-950 font-semibold text-xs px-3 py-2 rounded-xl hover:bg-amber-300">+ Lead</button>
        <button onclick="refreshAll()" class="bg-slate-700 text-white text-xs px-2.5 py-2 rounded-xl hover:bg-slate-600">↻</button>
      </div>
    </div>

    <!-- VIEW 1: LEADS & GRAPHS -->
    <div id="leadsView">
      <div class="grid grid-cols-2 sm:grid-cols-5 gap-3 mb-4">
        <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-slate-800">
          <p class="text-xs text-slate-500">Total Leads</p>
          <p id="statTotal" class="text-2xl font-bold">0</p>
        </div>
        <div class="bg-rose-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-rose-500">
          <p class="text-xs text-rose-700 font-semibold">🔥 Hot Leads</p>
          <p id="statHot" class="text-2xl font-bold text-rose-600">0</p>
        </div>
        <div class="bg-sky-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-sky-500">
          <p class="text-xs text-sky-700 font-semibold">🆕 New Leads</p>
          <p id="statNew" class="text-2xl font-bold text-sky-600">0</p>
        </div>
        <div class="bg-amber-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-amber-500">
          <p class="text-xs text-amber-700 font-semibold">📍 Site Visits</p>
          <p id="statVisits" class="text-2xl font-bold text-amber-600">0</p>
        </div>
        <div class="bg-emerald-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-emerald-500 col-span-2 sm:col-span-1">
          <p class="text-xs text-emerald-700 font-semibold">🏆 Booked</p>
          <p id="statBooked" class="text-2xl font-bold text-emerald-600">0</p>
        </div>
      </div>

      <div class="grid grid-cols-1 md:grid-cols-3 gap-4 mb-4">
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center">
          <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">Lead Temperature (Hot / Warm / Cold)</h3>
          <div class="w-44 h-44"><canvas id="tempChart"></canvas></div>
        </div>
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center">
          <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">Configuration Demand (BHK)</h3>
          <div class="w-44 h-44"><canvas id="bhkChart"></canvas></div>
        </div>
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center">
          <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">Budget Distribution</h3>
          <div class="w-44 h-44"><canvas id="budgetChart"></canvas></div>
        </div>
      </div>

      <div class="bg-white p-3.5 rounded-2xl shadow-sm mb-4 flex flex-wrap gap-2">
        <input id="searchInput" oninput="renderLeads()" type="text" placeholder="Search name or phone..."
          class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm flex-1 min-w-[180px]" />
        <select id="tempFilter" onchange="renderLeads()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm font-medium">
          <option value="ALL">All Temp (Hot/Cold)</option>
          <option value="Hot">🔥 Hot</option>
          <option value="Warm">🌤️ Warm</option>
          <option value="Cold">❄️ Cold</option>
        </select>
        <select id="statusFilter" onchange="renderLeads()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm">
          <option value="ALL">All Status</option>
          <option value="New Lead">New Lead</option>
          <option value="Contacted">Contacted</option>
          <option value="Site Visit Scheduled">Site Visit Scheduled</option>
          <option value="Site Visit Done">Site Visit Done</option>
          <option value="Booked">Booked</option>
          <option value="Not Interested">Not Interested</option>
        </select>
        <select id="reqFilter" onchange="renderLeads()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm">
          <option value="ALL">All BHK</option>
          <option value="2 BHK">2 BHK</option>
          <option value="2.5 BHK">2.5 BHK</option>
          <option value="3 BHK">3 BHK</option>
        </select>
        <select id="budgetFilter" onchange="renderLeads()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-sm">
          <option value="ALL">All Budget</option>
          <option value="70L - 80L">70L - 80L</option>
          <option value="80L - 1 Cr">80L - 1 Cr</option>
          <option value="1 Cr - 1.20 Cr">1 Cr - 1.20 Cr</option>
        </select>
        <select id="sourceFilter" onchange="renderLeads()" class="border border-amber-400 bg-amber-50 rounded-xl px-3 py-1.5 text-sm font-semibold">
          <option value="ALL">All Sources</option>
          <option value="WALKIN">🚶 Site Walk-in</option>
          <option value="FACEBOOK">📘 Facebook</option>
          <option value="INSTAGRAM">📸 Instagram</option>
          <option value="WHATSAPP">💬 WhatsApp Bot</option>
          <option value="CP">🤝 Channel Partner</option>
          <option value="PHONE">📞 Phone Call</option>
          <option value="REFERENCE">⭐ Reference</option>
        </select>
      </div>

      <div id="leadsList" class="grid grid-cols-1 md:grid-cols-2 gap-3.5"></div>
    </div>

    <!-- VIEW 2: FLAT INVENTORY + SUMMARY CHARTS -->
    <div id="inventoryView" class="hidden">
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-4">
        <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-slate-800">
          <p class="text-xs text-slate-500">Total Flats</p>
          <p id="invTotal" class="text-2xl font-bold">48</p>
        </div>
        <div class="bg-emerald-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-emerald-500">
          <p class="text-xs text-emerald-700 font-semibold">✅ Available</p>
          <p id="invAvail" class="text-2xl font-bold text-emerald-600">0</p>
        </div>
        <div class="bg-amber-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-amber-500">
          <p class="text-xs text-amber-700 font-semibold">⏳ Hold</p>
          <p id="invHold" class="text-2xl font-bold text-amber-600">0</p>
        </div>
        <div class="bg-rose-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-rose-500">
          <p class="text-xs text-rose-700 font-semibold">🔒 Booked / Sold</p>
          <p id="invBooked" class="text-2xl font-bold text-rose-600">0</p>
        </div>
      </div>

      <!-- Inventory Summary Charts -->
      <div class="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center">
          <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">Overall Inventory Status (48 Flats)</h3>
          <div class="w-48 h-48"><canvas id="invStatusChart"></canvas></div>
        </div>
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center">
          <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">Availability by Configuration</h3>
          <div class="w-full h-48"><canvas id="invConfigChart"></canvas></div>
        </div>
      </div>

      <div class="bg-white p-3 rounded-2xl shadow-sm mb-4 flex flex-wrap gap-2 items-center justify-between">
        <div class="flex flex-wrap gap-1.5">
          <button onclick="setInvFilter('ALL')" class="inv-f-btn bg-slate-900 text-white text-xs font-bold px-3 py-1.5 rounded-xl">All (48)</button>
          <button onclick="setInvFilter('805')" class="inv-f-btn bg-slate-100 text-slate-800 text-xs font-bold px-3 py-1.5 rounded-xl">1 Series: 2.5 BHK (805)</button>
          <button onclick="setInvFilter('619')" class="inv-f-btn bg-slate-100 text-slate-800 text-xs font-bold px-3 py-1.5 rounded-xl">2 Series: 2 BHK (619)</button>
          <button onclick="setInvFilter('640')" class="inv-f-btn bg-slate-100 text-slate-800 text-xs font-bold px-3 py-1.5 rounded-xl">3 Series: 2 BHK (640)</button>
          <button onclick="setInvFilter('983')" class="inv-f-btn bg-slate-100 text-slate-800 text-xs font-bold px-3 py-1.5 rounded-xl">4 Series: 3 BHK (983)</button>
        </div>
        <select id="invStatusFilter" onchange="renderInventory()" class="border border-slate-300 rounded-xl px-3 py-1.5 text-xs font-semibold">
          <option value="ALL">All Status</option>
          <option value="Available">Available</option>
          <option value="Hold">Hold</option>
          <option value="Booked">Booked</option>
        </select>
      </div>

      <div id="inventoryList" class="space-y-4"></div>
    </div>

    <!-- VIEW 3: LIVE WHATSAPP CHAT INBOX -->
    <div id="chatView" class="hidden bg-white rounded-2xl shadow-md border border-slate-200 overflow-hidden grid grid-cols-1 md:grid-cols-3 min-h-[72vh]">
      <div class="border-r border-slate-200 flex flex-col bg-slate-50">
        <div class="p-3 bg-emerald-800 text-white font-semibold text-sm flex justify-between items-center">
          <span>WhatsApp Conversations</span>
          <button onclick="loadChats()" class="text-xs bg-emerald-700 px-2 py-1 rounded">Sync</button>
        </div>
        <div id="chatContacts" class="divide-y divide-slate-200 overflow-y-auto max-h-[65vh]"></div>
      </div>

      <div class="md:col-span-2 flex flex-col bg-[#efeae2]">
        <div id="chatHeader" class="p-3 bg-emerald-900 text-white flex justify-between items-center">
          <div>
            <p id="activeChatName" class="font-bold text-sm">Select a customer chat</p>
            <p id="activeChatPhone" class="text-[11px] text-emerald-200">Live WhatsApp Cloud Inbox</p>
          </div>
          <button id="botToggleBtn" onclick="toggleBotForActive()" class="hidden text-xs font-semibold px-3 py-1.5 rounded-lg bg-amber-500 text-slate-950">
            Bot: Active
          </button>
        </div>

        <div id="chatMessages" class="flex-1 p-4 space-y-2.5 overflow-y-auto max-h-[55vh]">
          <p class="text-center text-xs text-slate-500 mt-10">डाव्या यादीतून कस्टमर निवडा किंवा लीड कार्डवरील 'Chat' बटण दाबा.</p>
        </div>

        <div class="p-2.5 bg-slate-100 border-t border-slate-300 flex items-center gap-2">
          <label class="cursor-pointer bg-slate-200 hover:bg-slate-300 text-slate-800 px-3 py-2 rounded-full text-base font-bold flex items-center justify-center" title="Attach PDF, Cost Sheet, or Photo">
            📎
            <input id="chatFileInput" type="file" accept=".pdf,image/*,.doc,.docx,.xls,.xlsx" class="hidden" onchange="sendChatMedia(this)" />
          </label>
          <input id="chatReplyInput" onkeydown="if(event.key==='Enter') sendChatReply()" type="text"
            placeholder="Type message or caption before attaching..."
            class="flex-1 rounded-full border border-slate-300 px-4 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-emerald-600" />
          <button onclick="sendChatReply()" class="bg-emerald-600 text-white font-semibold text-sm px-4 py-2 rounded-full hover:bg-emerald-700">
            Send ➤
          </button>
        </div>
      </div>
    </div>
  </div>

  <!-- Add Lead Modal -->
  <div id="addModal" class="hidden fixed inset-0 bg-black/50 flex items-center justify-center p-4 z-50">
    <div class="bg-white rounded-2xl p-5 w-full max-w-md shadow-xl">
      <h2 class="text-lg font-bold mb-3">Add New Walk-in / Call Lead</h2>
      <div class="space-y-2.5 text-sm">
        <input id="mName" type="text" placeholder="Customer Name" class="w-full border rounded-xl px-3 py-2" />
        <input id="mPhone" type="tel" placeholder="Mobile Number (10 digits)" class="w-full border rounded-xl px-3 py-2" />
        <div class="grid grid-cols-2 gap-2">
          <select id="mReq" class="w-full border rounded-xl px-3 py-2">
            <option value="2 BHK">2 BHK</option>
            <option value="2.5 BHK">2.5 BHK</option>
            <option value="3 BHK">3 BHK</option>
            <option value="-">Not Decided</option>
          </select>
          <select id="mBudget" class="w-full border rounded-xl px-3 py-2">
            <option value="-">Select Budget</option>
            <option value="70L - 80L">70L - 80L</option>
            <option value="80L - 1 Cr">80L - 1 Cr</option>
            <option value="1 Cr - 1.20 Cr">1 Cr - 1.20 Cr</option>
          </select>
        </div>
        <div class="grid grid-cols-2 gap-2">
          <select id="mTemp" class="w-full border rounded-xl px-3 py-2">
            <option value="Hot">🔥 Hot</option>
            <option value="Warm" selected>🌤️ Warm</option>
            <option value="Cold">❄️ Cold</option>
          </select>
          <select id="mSource" class="w-full border rounded-xl px-3 py-2">
            <option value="Site Walk-in">Site Walk-in</option>
            <option value="Phone Call">Phone Call</option>
            <option value="Channel Partner">Channel Partner</option>
            <option value="Reference">Reference</option>
          </select>
        </div>
        <input id="mVisit" type="text" placeholder="Visit Date (e.g. 20 Dec 2026, 10 AM)" class="w-full border rounded-xl px-3 py-2" />
        <input id="mNotes" type="text" placeholder="Notes / Remarks" class="w-full border rounded-xl px-3 py-2" />
      </div>
      <div class="flex justify-end gap-2 mt-4">
        <button onclick="closeAddModal()" class="px-4 py-2 text-sm rounded-xl border">Cancel</button>
        <button onclick="saveNewLead()" class="px-4 py-2 text-sm rounded-xl bg-slate-900 text-white font-semibold">Save Lead</button>
      </div>
    </div>
  </div>

  <!-- Edit Flat Inventory Modal -->
  <div id="invModal" class="hidden fixed inset-0 bg-black/50 flex items-center justify-center p-4 z-50">
    <div class="bg-white rounded-2xl p-5 w-full max-w-md shadow-xl">
      <h2 id="invModalTitle" class="text-lg font-bold mb-1">Flat Details</h2>
      <p id="invModalSub" class="text-xs text-slate-500 mb-3">Config & Carpet Area</p>
      <div class="space-y-2.5 text-sm">
        <label class="block text-xs font-bold text-slate-600">Status</label>
        <select id="iStatus" class="w-full border rounded-xl px-3 py-2 font-semibold">
          <option value="Available">✅ Available</option>
          <option value="Hold">⏳ Hold</option>
          <option value="Booked">🔒 Booked / Sold</option>
        </select>
        <input id="iBuyerName" type="text" placeholder="Buyer Name" class="w-full border rounded-xl px-3 py-2" />
        <input id="iBuyerPhone" type="tel" placeholder="Buyer Mobile Number" class="w-full border rounded-xl px-3 py-2" />
        <div class="grid grid-cols-2 gap-2">
          <input id="iBookDate" type="text" placeholder="Booking Date" class="w-full border rounded-xl px-3 py-2" />
          <input id="iPriceToken" type="text" placeholder="Total Price / Token (₹)" class="w-full border rounded-xl px-3 py-2" />
        </div>
        <textarea id="iNotes" rows="2" placeholder="Notes / Payment details..." class="w-full border rounded-xl px-3 py-2"></textarea>
      </div>
      <div class="flex justify-end gap-2 mt-4">
        <button onclick="closeInvModal()" class="px-4 py-2 text-sm rounded-xl border">Cancel</button>
        <button onclick="saveFlatDetails()" class="px-4 py-2 text-sm rounded-xl bg-slate-900 text-white font-semibold">Save to Sheet</button>
      </div>
    </div>
  </div>

<script>
  let crmPwd = localStorage.getItem("avisha_crm_pwd") || "";
  let allLeads = [];
  let allInventory = [];
  let invCarpetFilter = "ALL";
  let editingFlatRow = null;
  let allChats = [];
  let activeChatPhone = "";
  let lastKnownSeq = null;
  let toastPhone = "";
  let toastName = "";
  let charts = {};

  if (crmPwd) verifyAndStart(crmPwd);

  function downloadCSV(filename, headers, rows) {
    const csvLines = [headers.join(",")];
    rows.forEach(r => {
      const escaped = r.map(v => `"${String(v ?? "").replace(/"/g, '""')}"`);
      csvLines.push(escaped.join(","));
    });
    const blob = new Blob([csvLines.join("\\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  }

  function exportLeadsCSV() {
    if (!allLeads.length) return alert("No leads to export.");
    const headers = ["Row", "Date", "Name", "Phone", "Requirement", "Budget", "Source", "Visit Date", "Status", "Temperature", "Notes"];
    const rows = allLeads.map(l => [l.row, l.date, l.name, l.phone, l.requirement, l.budget, l.source, l.visit_date, l.status, l.temperature, l.notes]);
    downloadCSV("Avisha_Leads_Export.csv", headers, rows);
  }

  async function exportInventoryCSV() {
    if (!allInventory.length) await loadInventory();
    if (!allInventory.length) return alert("No inventory data to export.");
    const headers = ["Floor", "Flat No", "Config", "Carpet (sq.ft)", "Status", "Buyer Name", "Buyer Phone", "Booking Date", "Price/Token", "Notes"];
    const rows = allInventory.map(f => [f.floor, f.flat_no, f.config, f.carpet, f.status, f.buyer_name, f.buyer_phone, f.booking_date, f.price_token, f.notes]);
    downloadCSV("Avisha_Inventory_Export.csv", headers, rows);
  }

  async function sendDailyReport() {
    if (!confirm("Send Daily Summary Report to all 3 partner WhatsApp numbers now?")) return;
    const res = await fetch(`/api/daily-report?pwd=${encodeURIComponent(crmPwd)}`);
    const data = await res.json();
    if (data.status === "sent") alert(`✅ Daily Summary Report sent to ${data.sent_count} WhatsApp number(s)!`);
    else alert("Report generated (set DAILY_REPORT_PHONES in Render to receive on WhatsApp):\\n\\n" + (data.report || ""));
  }

  async function sendReminder(phone, name, visitDate) {
    if (!confirm(`Send Site Visit Reminder / Follow-up to ${name} (+${phone})?`)) return;
    const res = await fetch("/api/leads/remind", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pwd: crmPwd, phone, name, visit_date: visitDate })
    });
    if (res.status === 200) {
      alert(`✅ Reminder sent to ${name}!`);
      loadChats();
    } else {
      alert("Failed to send reminder.");
    }
  }

  function playAlertBeep() {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(880, ctx.currentTime);
      osc.frequency.setValueAtTime(1174, ctx.currentTime + 0.12);
      gain.gain.setValueAtTime(0.25, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.35);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.35);
    } catch (e) {}
  }

  function enableNotifications() {
    playAlertBeep();
    if ("Notification" in window) {
      Notification.requestPermission().then(perm => {
        const btn = document.getElementById("notifBtn");
        if (perm === "granted") {
          btn.innerText = "🔔 ON";
          btn.classList.replace("bg-indigo-600", "bg-emerald-700");
        }
      });
    }
  }

  function triggerIncomingAlert(chatObj, msgText) {
    playAlertBeep();
    toastPhone = chatObj.phone;
    toastName = chatObj.name || chatObj.phone;
    document.getElementById("toastTitle").innerText = `${toastName} (+${toastPhone})`;
    document.getElementById("toastBody").innerText = msgText;
    const banner = document.getElementById("toastBanner");
    banner.classList.remove("hidden");
    setTimeout(() => banner.classList.add("hidden"), 8000);
    if ("Notification" in window && Notification.permission === "granted") {
      new Notification(`New WhatsApp: ${toastName}`, { body: msgText, icon: "/icon.jpeg" });
    }
  }

  function openToastChat() {
    document.getElementById("toastBanner").classList.add("hidden");
    if (toastPhone) openLeadChat(toastPhone, toastName);
  }

  function login() { verifyAndStart(document.getElementById("pwdInput").value.trim()); }

  function formatIstDate(raw) {
    if (!raw) return "";
    const s = String(raw);
    if (s.includes("GMT") || s.includes("Standard Time")) {
      const d = new Date(s);
      if (!isNaN(d.getTime())) {
        if (s.includes("00:00:00")) {
          return d.toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric" });
        }
        return d.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: true });
      }
    }
    return s;
  }

  function normalizeLead(l) {
    return {
      ...l,
      date: formatIstDate(l.date),
      visit_date: formatIstDate(l.visit_date),
      row: l.row_index || l.row || l.id,
      status: l.lead_status || l.status || "New Lead",
      temperature: l.temperature || "Warm",
      budget: (l.budget && l.budget !== "0") ? l.budget : "-",
      source: l.campaign || l.platform || l.source || "Direct"
    };
  }

  async function verifyAndStart(pwd) {
    const res = await fetch(`/api/leads?pwd=${encodeURIComponent(pwd)}`);
    if (res.status === 200) {
      crmPwd = pwd;
      localStorage.setItem("avisha_crm_pwd", pwd);
      document.getElementById("loginBox").classList.add("hidden");
      document.getElementById("crmApp").classList.remove("hidden");
      const data = await res.json();
      allLeads = (data.leads || []).map(normalizeLead).sort((a, b) => (a.row || 9999) - (b.row || 9999));
      updateStatsAndCharts();
      renderLeads();
      loadChats();
      setInterval(loadChats, 5000);
    } else {
      document.getElementById("loginErr").classList.remove("hidden");
    }
  }

  async function refreshAll() {
    await loadLeads();
    await loadInventory();
    await loadChats();
  }

  async function loadLeads() {
    const res = await fetch(`/api/leads?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status === 200) {
      const data = await res.json();
      allLeads = (data.leads || []).map(normalizeLead).sort((a, b) => (a.row || 9999) - (b.row || 9999));
      updateStatsAndCharts();
      renderLeads();
    }
  }

  function switchTab(tab) {
    document.getElementById("leadsView").classList.add("hidden");
    document.getElementById("inventoryView").classList.add("hidden");
    document.getElementById("chatView").classList.add("hidden");
    if (tab === "inventory") {
      document.getElementById("inventoryView").classList.remove("hidden");
      loadInventory();
    } else if (tab === "chat") {
      document.getElementById("chatView").classList.remove("hidden");
      loadChats();
    } else {
      document.getElementById("leadsView").classList.remove("hidden");
    }
  }

  async function loadInventory() {
    if (!crmPwd) return;
    const res = await fetch(`/api/inventory?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status === 200) {
      const data = await res.json();
      allInventory = data.inventory || [];
      renderInventory();
    }
  }

  function setInvFilter(carpet) {
    invCarpetFilter = carpet;
    document.querySelectorAll(".inv-f-btn").forEach(b => {
      b.classList.remove("bg-slate-900", "text-white");
      b.classList.add("bg-slate-100", "text-slate-800");
    });
    event.target.classList.remove("bg-slate-100", "text-slate-800");
    event.target.classList.add("bg-slate-900", "text-white");
    renderInventory();
  }

  function updateInventoryCharts() {
    const avail = allInventory.filter(f => f.status === "Available").length;
    const hold = allInventory.filter(f => f.status === "Hold").length;
    const booked = allInventory.filter(f => f.status === "Booked").length;

    renderDonut(
      "invStatusChart",
      ["Available", "Hold", "Booked"],
      [avail, hold, booked],
      ["#10b981", "#f59e0b", "#f43f5e"]
    );

    const configs = ["2 BHK", "2.5 BHK", "3 BHK"];
    const cAvail = configs.map(c => allInventory.filter(f => (f.config || "").includes(c) && (c !== "2 BHK" || !(f.config || "").includes("2.5")) && f.status === "Available").length);
    const cHold = configs.map(c => allInventory.filter(f => (f.config || "").includes(c) && (c !== "2 BHK" || !(f.config || "").includes("2.5")) && f.status === "Hold").length);
    const cBooked = configs.map(c => allInventory.filter(f => (f.config || "").includes(c) && (c !== "2 BHK" || !(f.config || "").includes("2.5")) && f.status === "Booked").length);

    const ctx = document.getElementById("invConfigChart").getContext("2d");
    if (charts["invConfigChart"]) charts["invConfigChart"].destroy();
    charts["invConfigChart"] = new Chart(ctx, {
      type: "bar",
      data: {
        labels: configs,
        datasets: [
          { label: "Available", data: cAvail, backgroundColor: "#10b981" },
          { label: "Hold", data: cHold, backgroundColor: "#f59e0b" },
          { label: "Booked", data: cBooked, backgroundColor: "#f43f5e" }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: { x: { stacked: true }, y: { stacked: true, beginAtZero: true, ticks: { stepSize: 4 } } },
        plugins: { legend: { position: "bottom", labels: { boxWidth: 10, font: { size: 10 } } } }
      }
    });
  }

  function renderInventory() {
    const stFilter = document.getElementById("invStatusFilter").value;
    document.getElementById("invTotal").innerText = allInventory.length || 48;
    document.getElementById("invAvail").innerText = allInventory.filter(f => f.status === "Available").length;
    document.getElementById("invHold").innerText = allInventory.filter(f => f.status === "Hold").length;
    document.getElementById("invBooked").innerText = allInventory.filter(f => f.status === "Booked").length;
    setTimeout(updateInventoryCharts, 50);

    const filtered = allInventory.filter(f => {
      const matchCarpet = invCarpetFilter === "ALL" || String(f.carpet).includes(invCarpetFilter);
      const matchStatus = stFilter === "ALL" || f.status === stFilter;
      return matchCarpet && matchStatus;
    });

    const container = document.getElementById("inventoryList");
    if (!filtered.length) {
      container.innerHTML = `<div class="bg-white p-6 rounded-2xl text-center text-slate-400">No flats found.</div>`;
      return;
    }

    function makeFlatCard(f, posLabel) {
      if (!f) return `<div class="border-2 border-dashed border-slate-200 rounded-2xl p-3 bg-slate-50/50 text-center text-[11px] text-slate-300 flex items-center justify-center min-h-[92px]">—</div>`;
      let cls = "bg-emerald-50 border-emerald-400 text-emerald-950";
      let badge = "bg-emerald-600 text-white";
      if (f.status === "Hold") { cls = "bg-amber-50 border-amber-400 text-amber-950"; badge = "bg-amber-500 text-slate-950"; }
      else if (f.status === "Booked") { cls = "bg-rose-50 border-rose-400 text-rose-950"; badge = "bg-rose-600 text-white"; }
      return `
        <div onclick="openInvModal(${f.row_index})" class="${cls} border-2 rounded-2xl p-3 cursor-pointer hover:shadow-md transition-all flex flex-col justify-between gap-1 min-h-[92px]">
          <div class="flex justify-between items-start gap-1">
            <div><span class="text-[9px] font-bold uppercase tracking-wider opacity-60 block">${posLabel}</span><span class="text-base font-extrabold leading-tight">${f.flat_no}</span></div>
            <span class="${badge} text-[9px] font-bold uppercase px-2 py-0.5 rounded-full">${f.status}</span>
          </div>
          <p class="text-[11px] font-semibold">${f.config} • ${f.carpet} sq.ft</p>
          ${f.buyer_name ? `<p class="text-[11px] font-bold truncate">👤 ${f.buyer_name}</p>` : `<p class="text-[10px] opacity-60">Tap to edit / book</p>`}
        </div>`;
    }

    const floors = {};
    filtered.forEach(f => { const fl = f.floor || "Other"; if (!floors[fl]) floors[fl] = []; floors[fl].push(f); });
    const floorNames = Object.keys(floors).sort((a, b) => (parseInt(a) || 99) - (parseInt(b) || 99));

    container.innerHTML = floorNames.map(flName => {
      const list = floors[flName];
      const fNum = parseInt(flName) || 0;
      const isRefugeFloor = (fNum === 8 || fNum === 12);
      const f4 = list.find(x => String(x.flat_no).endsWith("4"));
      const f1 = list.find(x => String(x.flat_no).endsWith("1"));
      const f3 = list.find(x => String(x.flat_no).endsWith("3"));
      const f2 = list.find(x => String(x.flat_no).endsWith("2"));
      return `
        <div class="bg-white p-3.5 rounded-2xl shadow-sm border ${isRefugeFloor ? 'border-orange-400 ring-1 ring-orange-200' : 'border-slate-200'}">
          <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
            <h3 class="text-xs font-extrabold uppercase tracking-wider text-slate-800">${flName} ${isRefugeFloor ? '— Refuge Floor' : ''}</h3>
            ${isRefugeFloor ? `<span class="bg-orange-100 text-orange-800 border border-orange-300 text-[10px] font-bold px-2.5 py-0.5 rounded-full">🛡️ Refuge Area on ${flName}</span>` : `<span class="text-[10px] text-slate-400 font-semibold">Typical Layout</span>`}
          </div>
          <div class="grid grid-cols-1 sm:grid-cols-11 gap-2 items-stretch">
            <div class="sm:col-span-4 flex flex-col gap-2">${makeFlatCard(f4, "Top-Left • 4 Series")}${makeFlatCard(f3, "Bottom-Left • 3 Series")}</div>
            <div class="sm:col-span-3 flex flex-col justify-between gap-1.5 bg-slate-100 border border-slate-300 rounded-2xl p-2 text-center">
              <div class="bg-white border border-slate-200 rounded-xl py-1.5 text-[10px] font-bold text-slate-600">🛗 Lift &amp; Lobby</div>
              <div class="bg-slate-200/80 border border-slate-300 rounded-xl py-2 text-[10px] font-bold text-slate-700 leading-tight">🪜 Staircase<br/>&amp; Fire Lift</div>
              ${isRefugeFloor ? `<div class="bg-orange-500 text-white rounded-xl py-1.5 text-[10px] font-extrabold tracking-wide">🛡️ REFUGE AREA</div>` : `<div class="bg-white border border-slate-200 rounded-xl py-1.5 text-[10px] font-semibold text-slate-400">Lobby Passage</div>`}
            </div>
            <div class="sm:col-span-4 flex flex-col gap-2">${makeFlatCard(f1, "Top-Right • 1 Series")}${makeFlatCard(f2, "Bottom-Right • 2 Series")}</div>
          </div>
        </div>`;
    }).join("");
  }

  function openInvModal(rowIndex) {
    const flat = allInventory.find(f => f.row_index === rowIndex);
    if (!flat) return;
    editingFlatRow = rowIndex;
    document.getElementById("invModalTitle").innerText = `Flat ${flat.flat_no} (${flat.floor})`;
    document.getElementById("invModalSub").innerText = `${flat.config} • Carpet Area: ${flat.carpet} sq.ft`;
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
    const payload = {
      pwd: crmPwd, row: editingFlatRow,
      status: document.getElementById("iStatus").value,
      buyer_name: document.getElementById("iBuyerName").value.trim(),
      buyer_phone: document.getElementById("iBuyerPhone").value.trim(),
      booking_date: document.getElementById("iBookDate").value.trim(),
      price_token: document.getElementById("iPriceToken").value.trim(),
      notes: document.getElementById("iNotes").value.trim()
    };
    const flat = allInventory.find(f => f.row_index === editingFlatRow);
    if (flat) Object.assign(flat, payload);
    closeInvModal();
    renderInventory();
    await fetch("/api/inventory/update", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  }

  function openLeadChat(phone, name) { switchTab("chat"); selectChatThread(phone, name); }

  async function loadChats() {
    if (!crmPwd) return;
    const res = await fetch(`/api/chats?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status !== 200) return;
    const data = await res.json();
    allChats = data.chats || [];
    const serverSeq = data.latest_seq || 0;
    if (lastKnownSeq !== null && serverSeq > lastKnownSeq && allChats.length > 0) {
      const newest = allChats[0];
      const lastMsgObj = (newest.messages || [])[newest.messages.length - 1];
      if (lastMsgObj && lastMsgObj.sender === "customer") { triggerIncomingAlert(newest, lastMsgObj.text); loadLeads(); }
    }
    lastKnownSeq = serverSeq;
    const totalUnread = allChats.reduce((acc, c) => acc + (c.unread || 0), 0);
    const badge = document.getElementById("unreadBadge");
    if (totalUnread > 0) { badge.innerText = totalUnread; badge.classList.remove("hidden"); }
    else badge.classList.add("hidden");
    renderChatContacts();
    if (activeChatPhone) renderActiveChatMessages();
  }

  function renderChatContacts() {
    const box = document.getElementById("chatContacts");
    if (!allChats.length) { box.innerHTML = `<p class="p-4 text-xs text-slate-400">No conversations yet.</p>`; return; }
    box.innerHTML = allChats.map(c => {
      const lastMsg = (c.messages && c.messages.length) ? c.messages[c.messages.length - 1].text : "";
      const activeCls = c.phone === activeChatPhone ? "bg-emerald-50" : "bg-white hover:bg-slate-50";
      const unreadPill = (c.unread && c.unread > 0) ? `<span class="bg-emerald-600 text-white text-[10px] font-bold px-1.5 py-0.5 rounded-full">NEW (${c.unread})</span>` : `<span class="text-[10px] text-slate-400">${c.last_time || ""}</span>`;
      return `
        <div onclick="selectChatThread('${c.phone}', '${(c.name || "").replace(/'/g, "")}')" class="p-3 cursor-pointer ${activeCls}">
          <div class="flex justify-between items-center gap-1"><p class="font-bold text-sm text-slate-900 truncate">${c.name || c.phone}</p>${unreadPill}</div>
          <p class="text-[11px] text-slate-500">+${c.phone}</p>
          <p class="text-xs text-slate-600 truncate mt-0.5">${lastMsg}</p>
        </div>`;
    }).join("");
  }

  async function selectChatThread(phone, name) {
    activeChatPhone = phone;
    document.getElementById("activeChatName").innerText = name || phone;
    document.getElementById("activeChatPhone").innerText = "+" + phone;
    document.getElementById("botToggleBtn").classList.remove("hidden");
    const thread = allChats.find(c => c.phone === phone);
    if (thread) thread.unread = 0;
    renderChatContacts();
    renderActiveChatMessages();
    await fetch("/api/chats/mark_read", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone }) });
  }

  function renderActiveChatMessages() {
    const thread = allChats.find(c => c.phone === activeChatPhone);
    const msgBox = document.getElementById("chatMessages");
    const toggleBtn = document.getElementById("botToggleBtn");
    if (!thread) { msgBox.innerHTML = `<p class="text-center text-xs text-slate-500 mt-6">Start typing below to chat with +${activeChatPhone}.</p>`; return; }
    toggleBtn.innerText = thread.bot_paused ? "⏸ Bot Paused (Resume)" : "🤖 Bot Active (Pause)";
    toggleBtn.className = thread.bot_paused ? "text-xs font-semibold px-3 py-1.5 rounded-lg bg-rose-500 text-white" : "text-xs font-semibold px-3 py-1.5 rounded-lg bg-amber-400 text-slate-950";
    msgBox.innerHTML = (thread.messages || []).map(m => {
      const isCustomer = m.sender === "customer";
      const alignCls = isCustomer ? "justify-start" : "justify-end";
      const bubbleCls = isCustomer ? "bg-white text-slate-800 rounded-tl-none" : m.sender === "agent" ? "bg-[#d9fdd3] text-slate-900 rounded-tr-none border border-emerald-300" : "bg-[#e7ffdb] text-slate-800 rounded-tr-none";
      const tag = isCustomer ? "Customer" : m.sender === "agent" ? "You (Sales)" : "AVISHA Bot";
      return `
        <div class="flex ${alignCls}">
          <div class="max-w-[80%] px-3 py-2 rounded-2xl shadow-sm text-xs ${bubbleCls}">
            <p class="text-[10px] font-bold text-emerald-800 mb-0.5">${tag}</p>
            <p class="whitespace-pre-line leading-relaxed">${m.text}</p>
            <p class="text-[9px] text-slate-400 text-right mt-1">${m.time || ""}</p>
          </div>
        </div>`;
    }).join("");
    msgBox.scrollTop = msgBox.scrollHeight;
  }

  async function sendChatReply() {
    if (!activeChatPhone) return alert("Select a customer first");
    const inp = document.getElementById("chatReplyInput");
    const text = inp.value.trim();
    if (!text) return;
    inp.value = "";
    const res = await fetch("/api/chats/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone: activeChatPhone, name: document.getElementById("activeChatName").innerText, message: text }) });
    if (res.status === 200) await loadChats();
  }

  async function sendChatMedia(input) {
    if (!activeChatPhone) { input.value = ""; return alert("Select a customer first"); }
    const file = input.files[0];
    if (!file) return;
    const inp = document.getElementById("chatReplyInput");
    const caption = inp.value.trim();
    inp.value = "Uploading & sending file...";
    inp.disabled = true;
    const formData = new FormData();
    formData.append("pwd", crmPwd);
    formData.append("phone", activeChatPhone);
    formData.append("name", document.getElementById("activeChatName").innerText);
    formData.append("caption", caption);
    formData.append("file", file);
    try {
      const res = await fetch("/api/chats/send_media", { method: "POST", body: formData });
      if (res.status === 200) await loadChats();
      else alert("File upload failed.");
    } finally { inp.value = ""; inp.disabled = false; input.value = ""; }
  }

  async function toggleBotForActive() {
    if (!activeChatPhone) return;
    const thread = allChats.find(c => c.phone === activeChatPhone);
    await fetch("/api/chats/toggle_bot", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone: activeChatPhone, paused: thread ? !thread.bot_paused : true }) });
    await loadChats();
  }

  function renderDonut(canvasId, labels, values, colors) {
    const ctx = document.getElementById(canvasId).getContext("2d");
    if (charts[canvasId]) charts[canvasId].destroy();
    charts[canvasId] = new Chart(ctx, {
      type: "doughnut",
      data: { labels, datasets: [{ data: values, backgroundColor: colors, borderWidth: 2, borderColor: "#ffffff" }] },
      options: { responsive: true, maintainAspectRatio: false, cutout: "62%", plugins: { legend: { position: "bottom", labels: { boxWidth: 10, font: { size: 10 } } } } }
    });
  }

  function updateStatsAndCharts() {
    document.getElementById("statTotal").innerText = allLeads.length;
    document.getElementById("statHot").innerText = allLeads.filter(l => l.temperature === "Hot").length;
    document.getElementById("statNew").innerText = allLeads.filter(l => l.status === "New Lead").length;
    document.getElementById("statVisits").innerText = allLeads.filter(l => (l.status || "").includes("Site Visit")).length;
    document.getElementById("statBooked").innerText = allLeads.filter(l => l.status === "Booked").length;
    renderDonut("tempChart", ["Hot", "Warm", "Cold"], [allLeads.filter(l => l.temperature === "Hot").length, allLeads.filter(l => l.temperature === "Warm").length, allLeads.filter(l => l.temperature === "Cold").length], ["#f43f5e", "#f59e0b", "#38bdf8"]);
    renderDonut("bhkChart", ["2 BHK", "2.5 BHK", "3 BHK"], [allLeads.filter(l => (l.requirement || "").includes("2 BHK") && !(l.requirement || "").includes("2.5")).length, allLeads.filter(l => (l.requirement || "").includes("2.5")).length, allLeads.filter(l => (l.requirement || "").includes("3 BHK")).length], ["#6366f1", "#10b981", "#f97316"]);
    renderDonut("budgetChart", ["70L-80L", "80L-1Cr", "1Cr-1.20Cr"], [allLeads.filter(l => (l.budget || "").includes("70")).length, allLeads.filter(l => (l.budget || "").includes("80L - 1")).length, allLeads.filter(l => (l.budget || "").includes("1.20")).length], ["#14b8a6", "#8b5cf6", "#ec4899"]);
  }

  function getTempBadge(temp) {
    if (temp === "Hot") return "bg-rose-600 text-white border-rose-600";
    if (temp === "Cold") return "bg-sky-100 text-sky-800 border-sky-300";
    return "bg-amber-100 text-amber-800 border-amber-300";
  }

  function getCardTheme(status, temp) {
    let base = "bg-white border-slate-200", statusBadge = "bg-slate-100 text-slate-700";
    if (status === "New Lead") { base = "bg-sky-50/90 border-sky-300 border-l-4 border-l-sky-500"; statusBadge = "bg-sky-600 text-white"; }
    else if (status === "Contacted") { base = "bg-purple-50/90 border-purple-300 border-l-4 border-l-purple-500"; statusBadge = "bg-purple-600 text-white"; }
    else if (status === "Site Visit Scheduled") { base = "bg-amber-50/95 border-amber-300 border-l-4 border-l-amber-500"; statusBadge = "bg-amber-500 text-slate-950"; }
    else if (status === "Site Visit Done") { base = "bg-indigo-50/90 border-indigo-300 border-l-4 border-l-indigo-500"; statusBadge = "bg-indigo-600 text-white"; }
    else if (status === "Booked") { base = "bg-emerald-50/95 border-emerald-400 border-l-4 border-l-emerald-600"; statusBadge = "bg-emerald-600 text-white"; }
    else if (status === "Not Interested") { base = "bg-slate-200/80 border-slate-300 border-l-4 border-l-slate-400 opacity-85"; statusBadge = "bg-slate-500 text-white"; }
    if (temp === "Hot" && status !== "Booked" && status !== "Not Interested") base += " ring-2 ring-rose-500/80";
    return { base, statusBadge };
  }

  function renderLeads() {
    const q = document.getElementById("searchInput").value.toLowerCase();
    const tp = document.getElementById("tempFilter").value;
    const st = document.getElementById("statusFilter").value;
    const rq = document.getElementById("reqFilter").value;
    const bg = document.getElementById("budgetFilter").value;
    const sr = document.getElementById("sourceFilter").value;
    const filtered = allLeads.filter(l => {
      const s = (l.source || l.campaign || "").toLowerCase();
      const matchSr = (() => {
        if (sr === "ALL") return true;
        if (sr === "WALKIN") return s.includes("walk");
        if (sr === "FACEBOOK") return s.includes("facebook") || s.includes("fb") || s.includes("meta");
        if (sr === "INSTAGRAM") return s.includes("insta") || s.includes("ig");
        if (sr === "WHATSAPP") return s.includes("whatsapp") || s.includes("bot");
        if (sr === "CP") return s.startsWith("cp") || s.includes("channel") || s.includes("broker");
        if (sr === "PHONE") return s.includes("phone") || s.includes("call");
        if (sr === "REFERENCE") return s.includes("ref");
        return true;
      })();
      return ((l.name || "").toLowerCase().includes(q) || (l.phone || "").includes(q))
        && (tp === "ALL" || l.temperature === tp)
        && (st === "ALL" || l.status === st)
        && (rq === "ALL" || (l.requirement || "").includes(rq))
        && (bg === "ALL" || (l.budget || "").includes(bg))
        && matchSr;
    });
    const container = document.getElementById("leadsList");
    if (!filtered.length) { container.innerHTML = `<div class="col-span-2 text-center py-8 text-slate-400">No leads found.</div>`; return; }
    const statuses = ["New Lead", "Contacted", "Site Visit Scheduled", "Site Visit Done", "Booked", "Not Interested"];
    const temps = ["Hot", "Warm", "Cold"];
    const budgets = ["-", "70L - 80L", "80L - 1 Cr", "1 Cr - 1.20 Cr"];
    container.innerHTML = filtered.map(l => {
      const cleanPhone = (l.phone || "").replace(/\\D/g, "");
      const safeName = (l.name || "Lead").replace(/'/g, "");
      const safeVisit = (l.visit_date || "-").replace(/'/g, "");
      const waMsg = encodeURIComponent(`Hello ${l.name}, reaching out from AVISHA by WER1 Group.`);
      const theme = getCardTheme(l.status, l.temperature);
      return `
        <div class="${theme.base} p-4 rounded-2xl shadow-sm border flex flex-col justify-between gap-3 transition-all">
          <div>
            <div class="flex justify-between items-start gap-2">
              <div>
                <div class="flex flex-wrap items-center gap-1.5">
                  <span class="text-[11px] font-semibold uppercase px-2 py-0.5 rounded bg-white/90 text-slate-700 border border-slate-200">#${l.row || ""} • ${l.source}</span>
                  <span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded ${theme.statusBadge}">${l.status}</span>
                </div>
                <h3 class="text-base font-bold text-slate-900 mt-1.5">${l.name || "Lead"}</h3>
                <p class="text-xs text-slate-600">+${cleanPhone} • ${l.date || ""}</p>
              </div>
              <div class="flex flex-col items-end gap-1">
                <span class="text-xs font-bold px-2.5 py-0.5 rounded-lg bg-white text-indigo-700 border border-indigo-200">${l.requirement || "-"}</span>
                <span class="text-xs font-bold px-2.5 py-0.5 rounded-lg bg-white text-emerald-700 border border-emerald-200">💰 ${l.budget}</span>
              </div>
            </div>
            <div class="mt-2 text-xs text-slate-700 space-y-1">
              <p><strong>Visit Date:</strong> ${l.visit_date || "-"}</p>
              <p><strong>Notes:</strong> ${l.notes || "-"}</p>
            </div>
          </div>
          <div class="pt-2.5 border-t border-slate-200/70 flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap gap-1.5">
              <a href="tel:+${cleanPhone}" class="bg-slate-900 text-white text-xs font-semibold px-2.5 py-1.5 rounded-lg">Call</a>
              <button onclick="openLeadChat('${cleanPhone}', '${safeName}')" class="bg-emerald-600 text-white text-xs font-semibold px-2.5 py-1.5 rounded-lg">💬 Chat</button>
              <button onclick="sendReminder('${cleanPhone}', '${safeName}', '${safeVisit}')" class="bg-amber-500 text-slate-950 text-xs font-bold px-2.5 py-1.5 rounded-lg" title="Send Site Visit Reminder">🔔 Remind</button>
              <a href="https://wa.me/${cleanPhone}?text=${waMsg}" target="_blank" class="bg-white border border-slate-300 text-slate-800 text-xs font-semibold px-2.5 py-1.5 rounded-lg">WA</a>
              <button onclick="deleteLead(${l.row}, '${cleanPhone}', '${safeName}')" class="bg-rose-100 hover:bg-rose-600 text-rose-700 hover:text-white border border-rose-300 text-xs font-semibold px-2.5 py-1.5 rounded-lg">🗑️</button>
            </div>
            <div class="flex flex-wrap gap-1.5">
              <select onchange="updateLeadField(${l.row}, 'temperature', this.value)" class="border rounded-lg px-2 py-1 text-xs font-bold ${getTempBadge(l.temperature)}">${temps.map(t => `<option value="${t}" ${l.temperature === t ? "selected" : ""}>${t === "Hot" ? "🔥 Hot" : t === "Cold" ? "❄️ Cold" : "🌤️ Warm"}</option>`).join("")}</select>
              <select onchange="updateLeadField(${l.row}, 'budget', this.value)" class="border border-slate-300 rounded-lg px-2 py-1 text-xs font-medium bg-white">${budgets.map(b => `<option value="${b}" ${l.budget === b ? "selected" : ""}>${b === "-" ? "Budget: -" : b}</option>`).join("")}</select>
              <select onchange="updateLeadField(${l.row}, 'status', this.value)" class="border border-slate-300 rounded-lg px-2 py-1 text-xs font-semibold bg-white">${statuses.map(s => `<option value="${s}" ${l.status === s ? "selected" : ""}>${s}</option>`).join("")}</select>
            </div>
          </div>
        </div>`;
    }).join("");
  }

  async function updateLeadField(row, field, value) {
    const item = allLeads.find(x => x.row === row);
    if (!item) return;
    item[field] = value;
    await fetch("/api/leads/update", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ pwd: crmPwd, row, status: item.status, temperature: item.temperature, budget: item.budget }) });
    updateStatsAndCharts();
    renderLeads();
  }

  async function deleteLead(row, phone, name) {
    if (!confirm(`Delete "${name}" (+${phone}) permanently?`)) return;
    allLeads = allLeads.filter(x => x.row !== row);
    updateStatsAndCharts();
    renderLeads();
    await fetch("/api/leads/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, row, phone }) });
    await loadLeads();
  }

  function openAddModal() { document.getElementById("addModal").classList.remove("hidden"); }
  function closeAddModal() { document.getElementById("addModal").classList.add("hidden"); }

  async function saveNewLead() {
    const payload = {
      pwd: crmPwd,
      name: document.getElementById("mName").value.trim(),
      phone: document.getElementById("mPhone").value.trim(),
      requirement: document.getElementById("mReq").value,
      budget: document.getElementById("mBudget").value,
      temperature: document.getElementById("mTemp").value,
      source: document.getElementById("mSource").value,
      visit_date: document.getElementById("mVisit").value.trim(),
      notes: document.getElementById("mNotes").value.trim()
    };
    if (!payload.phone) return alert("Please enter phone number");
    await fetch("/api/leads/add", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload) });
    closeAddModal();
    loadLeads();
  }
</script>
</body>
</html>"""
    return HTMLResponse(content=html_content)


# ---------------------------------------------------------
# 6. CUSTOMER INQUIRY FORM & PRINTABLE QR (WITH SMART CP)
# ---------------------------------------------------------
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

    email = str(body.get("email", "")).strip()
    area = str(body.get("area", "")).strip()
    profession = str(body.get("profession", "")).strip()
    req = str(body.get("requirement", "2 BHK")).strip()
    budget = str(body.get("budget", "-")).strip()
    floor_band = str(body.get("floor_band", "-")).strip()
    purpose = str(body.get("purpose", "-")).strip()
    timeline = str(body.get("timeline", "-")).strip()
    finance = str(body.get("finance", "-")).strip()
    visit_date = str(body.get("visit_date", "-")).strip() or "-"
    if re.match(r"^\d{4}-\d{2}-\d{2}$", visit_date):
        visit_date = datetime.strptime(visit_date, "%Y-%m-%d").strftime("%d %b %Y")

    source_raw = str(body.get("source", "Site Hoarding / Walk-in")).strip()
    cp_name = str(body.get("cp_name", "")).strip()
    cp_firm = str(body.get("cp_firm", "")).strip()
    cp_phone = re.sub(r"\D", "", str(body.get("cp_phone", "")))
    ref_name = str(body.get("ref_name", "")).strip()

    if "Channel Partner" in source_raw:
        if not cp_name or not cp_firm or len(cp_phone) < 10:
            return JSONResponse(
                content={"error": "CP Name, CP Firm Name, and valid 10-digit CP Contact Number are required."},
                status_code=400,
            )
        source_label = f"CP - {cp_name} ({cp_firm})"
    elif "Referral" in source_raw and ref_name:
        source_label = f"Referral - {ref_name}"
    else:
        source_label = source_raw

    notes_parts = []
    if area:
        notes_parts.append(f"Area: {area}")
    if profession:
        notes_parts.append(f"Work: {profession}")
    if email:
        notes_parts.append(f"Email: {email}")
    if floor_band and floor_band != "-":
        notes_parts.append(f"Floor: {floor_band}")
    if purpose and purpose != "-":
        notes_parts.append(f"Purpose: {purpose}")
    if timeline and timeline != "-":
        notes_parts.append(f"Timeline: {timeline}")
    if finance and finance != "-":
        notes_parts.append(f"Mode: {finance}")
    if "Channel Partner" in source_raw:
        notes_parts.append(f"CP: {cp_name} | Firm: {cp_firm} | CP Ph: {cp_phone}")
    elif ref_name:
        notes_parts.append(f"Ref: {ref_name}")
    final_notes = " | ".join(notes_parts) or "-"

    await sync_lead_to_sheet({
        "action": "upsert",
        "name": cust_name,
        "phone": cust_phone,
        "requirement": req,
        "budget": budget,
        "campaign": source_label,
        "visit_date": visit_date,
        "lead_status": "Site Visit Done" if visit_date != "-" else "New Lead",
        "temperature": "Hot",
        "notes": final_notes,
    })

    # Admin la WhatsApp Alert
    admin_ph = re.sub(r"\D", "", ADMIN_ALERT_PHONE)
    if len(admin_ph) == 10:
        admin_ph = "91" + admin_ph
    if admin_ph:
        alert_msg = (
            f"📋 *New Customer Inquiry Form!*\n"
            f"👤 *Name:* {cust_name} (+{cust_phone})\n"
            f"🏠 *Config:* {req} | *Budget:* {budget}\n"
            f"📍 *Source:* {source_label}\n"
            f"📅 *Visit Date:* {visit_date}\n"
            f"📝 *Details:* {final_notes}\n\n"
            f"👉 Open CRM: https://avisha-whatsapp-bot.onrender.com/crm"
        )
        await send_whatsapp_text(admin_ph, alert_msg, sender_role="bot", log_to_crm=False)

    return {"status": "ok"}


@app.get("/cp-form", response_class=HTMLResponse)
@app.get("/inquiry", response_class=HTMLResponse)
async def customer_inquiry_form():
    html = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Avisha | Customer Inquiry Form</title>
  <link rel="icon" type="image/jpeg" href="/icon.jpeg" />
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-100 min-h-screen flex items-center justify-center p-3 sm:p-5 font-sans">
  <div class="bg-white rounded-3xl shadow-xl w-full max-w-lg overflow-hidden border border-slate-200">
    <!-- Header -->
    <div class="bg-gradient-to-r from-slate-900 to-slate-800 text-white p-5 flex items-center justify-between gap-3">
      <div class="flex items-center gap-3">
        <img src="/icon.jpeg" onerror="this.style.display='none'" class="w-11 h-11 rounded-xl bg-white p-0.5 object-contain" />
        <div>
          <h1 class="text-lg font-extrabold tracking-wide">CUSTOMER INQUIRY FORM</h1>
          <p class="text-[11px] text-amber-400 font-semibold">AVISHA • Bhoir Colony, Chinchwad, Pune - 411033</p>
        </div>
      </div>
    </div>

    <form id="inqForm" onsubmit="submitInquiry(event)" class="p-5 space-y-3.5 text-sm">
      <p class="text-[11px] font-bold uppercase tracking-wider text-slate-500 border-b pb-1">Site Visit Registration</p>

      <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Visitor Full Name *</label>
          <input id="custName" required type="text" placeholder="Full Name"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 focus:ring-2 focus:ring-amber-500 outline-none" />
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Mobile / WhatsApp No. *</label>
          <input id="custPhone" required type="tel" pattern="[0-9]{10,12}" placeholder="10-digit mobile"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 focus:ring-2 focus:ring-amber-500 outline-none" />
        </div>
      </div>

      <div class="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Email ID</label>
          <input id="email" type="email" placeholder="Optional"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 outline-none" />
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Current Area</label>
          <input id="area" type="text" placeholder="e.g. Chinchwad"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 outline-none" />
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Profession</label>
          <input id="profession" type="text" placeholder="Company / Work"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 outline-none" />
        </div>
      </div>

      <p class="text-[11px] font-bold uppercase tracking-wider text-slate-500 border-b pb-1 pt-2">1. Home Requirement & Preferences</p>

      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Preferred Configuration *</label>
          <select id="req" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="2 BHK (Type 2)">2 BHK (Type 2)</option>
            <option value="2 BHK (Type 3)">2 BHK (Type 3)</option>
            <option value="2.5 BHK (Type 1)">2.5 BHK (Type 1)</option>
            <option value="3 BHK (Type 4)">3 BHK (Type 4)</option>
          </select>
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Budget Range</label>
          <select id="budget" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="70L - 80L">70L - 80L</option>
            <option value="80L - 1 Cr">80L - 1 Cr</option>
            <option value="1 Cr - 1.20 Cr">1 Cr - 1.20 Cr</option>
          </select>
        </div>
      </div>

      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Preferred Floor Band</label>
          <select id="floorBand" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="Lower (1-4)">Lower (1–4)</option>
            <option value="Mid (5-8)">Mid (5–8)</option>
            <option value="Higher (9-12)">Higher (9–12)</option>
            <option value="Any">Any Floor</option>
          </select>
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Buying Timeline</label>
          <select id="timeline" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="Immediate">Immediate</option>
            <option value="1-3 Months">1–3 Months</option>
            <option value="3-6 Months">3–6 Months</option>
          </select>
        </div>
      </div>

      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Purchase Purpose</label>
          <select id="purpose" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="Self-Use">Self-Use</option>
            <option value="Investment">Investment</option>
          </select>
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Financing Mode</label>
          <select id="finance" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white">
            <option value="Home Loan">Home Loan</option>
            <option value="Self-Funded">Self-Funded</option>
          </select>
        </div>
      </div>

      <div>
        <label class="block text-xs font-bold text-slate-600 mb-1">Visit Date *</label>
        <input id="visitDate" required type="date"
          class="w-full border border-slate-300 rounded-xl px-3 py-2 focus:ring-2 focus:ring-amber-500 outline-none" />
      </div>

      <p class="text-[11px] font-bold uppercase tracking-wider text-slate-500 border-b pb-1 pt-2">2. How did you hear about Avisha?</p>

      <div>
        <label class="block text-xs font-bold text-slate-600 mb-1">Lead Source *</label>
        <select id="source" onchange="handleSourceChange()" class="w-full border border-slate-300 rounded-xl px-3 py-2 bg-white font-semibold">
          <option value="Site Hoarding / Walk-in">Site Hoarding / Walk-in</option>
          <option value="Instagram / Facebook Ad">Instagram / Facebook Ad</option>
          <option value="Google / Maps">Google / Maps</option>
          <option value="Newspaper / Pamphlet">Newspaper / Pamphlet</option>
          <option value="Friend / Family Referral">Friend / Family Referral</option>
          <option value="Channel Partner (CP)">Channel Partner (CP)</option>
        </select>
      </div>

      <!-- Conditional Referral Box -->
      <div id="refBox" class="hidden bg-sky-50 border border-sky-200 p-3 rounded-2xl">
        <label class="block text-xs font-bold text-sky-900 mb-1">Referral Name</label>
        <input id="refName" type="text" placeholder="Friend / Family Member Name"
          class="w-full border border-sky-300 bg-white rounded-xl px-3 py-2 outline-none" />
      </div>

      <!-- Conditional Channel Partner Box (Only shown if CP selected) -->
      <div id="cpBox" class="hidden bg-amber-50 border border-amber-300 p-3.5 rounded-2xl space-y-2.5">
        <p class="text-[11px] font-bold uppercase text-amber-800">Channel Partner Details (All Required)</p>
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          <div>
            <label class="block text-xs font-bold text-slate-700 mb-1">CP Name *</label>
            <input id="cpName" type="text" placeholder="Partner / Broker Name"
              class="w-full border border-amber-300 bg-white rounded-xl px-3 py-2 outline-none" />
          </div>
          <div>
            <label class="block text-xs font-bold text-slate-700 mb-1">CP Firm Name *</label>
            <input id="cpFirm" type="text" placeholder="e.g. Realty Firm"
              class="w-full border border-amber-300 bg-white rounded-xl px-3 py-2 outline-none" />
          </div>
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-700 mb-1">CP Contact Number *</label>
          <input id="cpPhone" type="tel" pattern="[0-9]{10,12}" placeholder="10-digit CP mobile"
            class="w-full border border-amber-300 bg-white rounded-xl px-3 py-2 outline-none" />
        </div>
      </div>

      <button id="submitBtn" type="submit"
        class="w-full bg-slate-900 hover:bg-slate-800 text-amber-400 font-bold py-3 rounded-xl shadow-md transition mt-2">
        Submit Inquiry ✓
      </button>

      <p class="text-[10px] text-center text-slate-400 pt-1">
        Shreenath Bhavana Developers • WeR1 Group | MahaRERA: PR1260002602876
      </p>
    </form>

    <div id="successBox" class="hidden p-8 text-center space-y-3">
      <div class="text-5xl">✅</div>
      <h2 class="text-xl font-bold text-emerald-700">Thank You for Visiting Avisha!</h2>
      <p class="text-xs text-slate-600">Your inquiry has been registered with <strong>Shreenath Bhavana Developers • WeR1 Group</strong>. Our team will connect with you shortly.</p>
      <button onclick="location.reload()" class="mt-3 bg-slate-900 text-white text-xs font-semibold px-4 py-2 rounded-xl">
        New Inquiry Form
      </button>
    </div>
  </div>

<script>
  document.getElementById("visitDate").valueAsDate = new Date();

  function handleSourceChange() {
    const src = document.getElementById("source").value;
    const cpBox = document.getElementById("cpBox");
    const refBox = document.getElementById("refBox");
    const isCp = src === "Channel Partner (CP)";
    const isRef = src === "Friend / Family Referral";

    cpBox.classList.toggle("hidden", !isCp);
    refBox.classList.toggle("hidden", !isRef);

    document.getElementById("cpName").required = isCp;
    document.getElementById("cpFirm").required = isCp;
    document.getElementById("cpPhone").required = isCp;
  }

  async function submitInquiry(e) {
    e.preventDefault();

    const src = document.getElementById("source").value;
    const cpName = document.getElementById("cpName").value.trim();
    const cpFirm = document.getElementById("cpFirm").value.trim();
    const cpPhone = document.getElementById("cpPhone").value.replace(/\\D/g, "");

    if (src === "Channel Partner (CP)") {
      if (!cpName || !cpFirm || cpPhone.length < 10) {
        alert("Please enter CP Name, CP Firm Name, and a valid 10-digit CP Contact Number.");
        if (!cpName) document.getElementById("cpName").focus();
        else if (!cpFirm) document.getElementById("cpFirm").focus();
        else document.getElementById("cpPhone").focus();
        return;
      }
    }

    const btn = document.getElementById("submitBtn");
    btn.disabled = true;
    btn.innerText = "Submitting...";

    const payload = {
      customer_name: document.getElementById("custName").value.trim(),
      customer_phone: document.getElementById("custPhone").value.trim(),
      email: document.getElementById("email").value.trim(),
      area: document.getElementById("area").value.trim(),
      profession: document.getElementById("profession").value.trim(),
      requirement: document.getElementById("req").value,
      budget: document.getElementById("budget").value,
      floor_band: document.getElementById("floorBand").value,
      timeline: document.getElementById("timeline").value,
      purpose: document.getElementById("purpose").value,
      finance: document.getElementById("finance").value,
      visit_date: document.getElementById("visitDate").value,
      source: src,
      ref_name: document.getElementById("refName").value.trim(),
      cp_name: cpName,
      cp_firm: cpFirm,
      cp_phone: cpPhone,
    };

    try {
      const res = await fetch("/api/inquiry", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (res.status === 200) {
        document.getElementById("inqForm").classList.add("hidden");
        document.getElementById("successBox").classList.remove("hidden");
      } else {
        const err = await res.json().catch(() => ({}));
        alert(err.error || "Submission failed. Please check all required fields.");
        btn.disabled = false;
        btn.innerText = "Submit Inquiry ✓";
      }
    } catch (err) {
      alert("Network error. Please try again.");
      btn.disabled = false;
      btn.innerText = "Submit Inquiry ✓";
    }
  }
</script>
</body>
</html>"""
    return HTMLResponse(content=html)


@app.get("/cp-qr", response_class=HTMLResponse)
@app.get("/inquiry-qr", response_class=HTMLResponse)
async def inquiry_printable_qr(request: Request):
    form_url = str(request.base_url).rstrip("/") + "/inquiry"
    encoded_url = urllib.parse.quote(form_url, safe="")
    qr_img = f"https://api.qrserver.com/v1/create-qr-code/?size=400x400&data={encoded_url}"
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Avisha Customer Inquiry QR Standee</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <style>@media print {{ .no-print {{ display: none; }} }}</style>
</head>
<body class="bg-slate-100 min-h-screen flex flex-col items-center justify-center p-6">
  <div class="bg-white rounded-3xl shadow-2xl border-4 border-slate-900 p-8 max-w-sm w-full text-center space-y-4">
    <img src="/icon.jpeg" onerror="this.style.display='none'" class="w-16 h-16 mx-auto rounded-2xl object-contain border" />
    <div>
      <h1 class="text-2xl font-extrabold text-slate-900 tracking-wide">AVISHA</h1>
      <p class="text-xs font-bold uppercase tracking-widest text-amber-600">By WeR1 Group • Chinchwad</p>
    </div>
    <div class="bg-amber-50 border-2 border-amber-400 rounded-2xl p-4 inline-block">
      <img src="{qr_img}" alt="Customer Inquiry QR" class="w-60 h-60 mx-auto rounded-lg" />
    </div>
    <div>
      <p class="text-base font-extrabold text-slate-900">Customer Inquiry Form</p>
      <p class="text-xs text-slate-600 mt-1">Scan this QR code to register your site visit &amp; get project details.</p>
    </div>
    <p class="text-[10px] text-slate-400 break-all">{form_url}</p>
  </div>
  <button onclick="window.print()" class="no-print mt-6 bg-slate-900 text-amber-400 font-bold px-6 py-3 rounded-xl shadow-lg hover:bg-slate-800">
    🖨️ Print QR Standee
  </button>
</body>
</html>"""
    return HTMLResponse(content=html)


# ---------------------------------------------------------
# 7. CHANNEL PARTNER (CP) EMPANELMENT / REGISTRATION FORM
# ---------------------------------------------------------
@app.post("/api/cp-register")
async def api_cp_register(request: Request):
    body = await request.json()
    cp_name = str(body.get("cp_name", "")).strip()
    firm_name = str(body.get("firm_name", "")).strip()
    cp_phone = re.sub(r"\D", "", str(body.get("cp_phone", "")))
    if len(cp_phone) == 10:
        cp_phone = "91" + cp_phone
    email = str(body.get("email", "")).strip()
    rera_no = str(body.get("rera_no", "")).strip()
    gst_pan = str(body.get("gst_pan", "")).strip()
    office_area = str(body.get("office_area", "")).strip()
    agreed = bool(body.get("agreed", False))

    if not cp_name or not firm_name or len(cp_phone) < 10 or not rera_no:
        return JSONResponse(
            content={"error": "CP Name, Firm Name, 10-digit Mobile, and MahaRERA No. are required."},
            status_code=400,
        )
    if not agreed:
        return JSONResponse(
            content={"error": "Please accept the Terms & Conditions to register."},
            status_code=400,
        )

    notes_text = (
        f"CP REGISTRATION | Firm: {firm_name} | RERA: {rera_no}"
        + (f" | GST/PAN: {gst_pan}" if gst_pan else "")
        + (f" | Area: {office_area}" if office_area else "")
        + (f" | Email: {email}" if email else "")
        + " | T&C: Accepted"
    )

    await sync_lead_to_sheet({
        "action": "upsert",
        "name": f"{cp_name} ({firm_name})",
        "phone": cp_phone,
        "requirement": "CP Empanelment",
        "budget": "-",
        "campaign": "CP Registration",
        "visit_date": now_ist_str(),
        "lead_status": "New Lead",
        "temperature": "Warm",
        "notes": notes_text,
    })

    # Admin la WhatsApp Alert
    admin_ph = re.sub(r"\D", "", ADMIN_ALERT_PHONE)
    if len(admin_ph) == 10:
        admin_ph = "91" + admin_ph
    if admin_ph:
        alert_msg = (
            f"🤝 *New Channel Partner Registered!*\n"
            f"👤 *Name:* {cp_name}\n"
            f"🏢 *Firm:* {firm_name}\n"
            f"📱 *Phone:* +{cp_phone}\n"
            f"📜 *MahaRERA No:* {rera_no}\n"
            f"🧾 *GST/PAN:* {gst_pan or '-'}\n"
            f"📍 *Area:* {office_area or '-'}\n"
            f"✅ *T&C:* Accepted\n\n"
            f"👉 Open CRM: https://avisha-whatsapp-bot.onrender.com/crm"
        )
        await send_whatsapp_text(admin_ph, alert_msg, sender_role="bot", log_to_crm=False)

    return {"status": "ok"}


@app.get("/cp-register", response_class=HTMLResponse)
async def cp_empanelment_page():
    html = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Avisha | Channel Partner Registration</title>
  <link rel="icon" type="image/jpeg" href="/icon.jpeg" />
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-100 min-h-screen flex items-center justify-center p-3 sm:p-5 font-sans">
  <div class="bg-white rounded-3xl shadow-xl w-full max-w-lg overflow-hidden border border-slate-200">
    <!-- Header -->
    <div class="bg-gradient-to-r from-slate-900 to-slate-800 text-white p-5 flex items-center gap-3">
      <img src="/icon.jpeg" onerror="this.style.display='none'" class="w-11 h-11 rounded-xl bg-white p-0.5 object-contain" />
      <div>
        <h1 class="text-lg font-extrabold tracking-wide">CHANNEL PARTNER REGISTRATION</h1>
        <p class="text-[11px] text-amber-400 font-semibold">AVISHA • Shreenath Bhavana Developers • WeR1 Group</p>
      </div>
    </div>

    <form id="cpRegForm" onsubmit="submitCpReg(event)" class="p-5 space-y-3.5 text-sm">
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Authorized Person Name *</label>
          <input id="cpName" required type="text" placeholder="Full Name"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 focus:ring-2 focus:ring-amber-500 outline-none" />
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Firm / Agency Name *</label>
          <input id="firmName" required type="text" placeholder="e.g. Shree Realty"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 focus:ring-2 focus:ring-amber-500 outline-none" />
        </div>
      </div>

      <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Mobile / WhatsApp No. *</label>
          <input id="cpPhone" required type="tel" pattern="[0-9]{10,12}" placeholder="10-digit mobile"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 focus:ring-2 focus:ring-amber-500 outline-none" />
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">Email ID</label>
          <input id="email" type="email" placeholder="Optional"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 outline-none" />
        </div>
      </div>

      <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">MahaRERA Reg. No. *</label>
          <input id="reraNo" required type="text" placeholder="e.g. A521000XXXXX"
            class="w-full border border-amber-400 bg-amber-50/40 rounded-xl px-3 py-2 uppercase focus:ring-2 focus:ring-amber-500 outline-none" />
        </div>
        <div>
          <label class="block text-xs font-bold text-slate-600 mb-1">GST / PAN Number</label>
          <input id="gstPan" type="text" placeholder="Optional (for billing)"
            class="w-full border border-slate-300 rounded-xl px-3 py-2 uppercase outline-none" />
        </div>
      </div>

      <div>
        <label class="block text-xs font-bold text-slate-600 mb-1">Office Area / City</label>
        <input id="officeArea" type="text" placeholder="e.g. Chinchwad, Wakad, Pimpri"
          class="w-full border border-slate-300 rounded-xl px-3 py-2 outline-none" />
      </div>

      <!-- Terms & Conditions -->
      <div class="bg-slate-50 border border-slate-200 rounded-2xl p-3.5 text-[11px] text-slate-700 space-y-1.5 max-h-48 overflow-y-auto">
        <p class="font-extrabold text-slate-900 uppercase tracking-wide">Terms &amp; Conditions (CP Empanelment)</p>
        <ul class="list-disc pl-4 space-y-1 leading-relaxed">
          <li><strong>Valid MahaRERA:</strong> The Channel Partner must hold an active MahaRERA agent registration to be eligible for brokerage.</li>
          <li><strong>Client Tagging &amp; Validity:</strong> A client must be registered at the site via the official Customer Inquiry Form with CP details. Lead validity is generally <strong>30 days</strong> from the first registered site visit.</li>
          <li><strong>First-Come Basis:</strong> In case of multiple CP claims for the same buyer, the first validly recorded site visit / source will be considered (final decision rests with the Developer).</li>
          <li><strong>Brokerage Payout:</strong> Commission is payable only after execution &amp; registration of the Agreement for Sale, receipt of minimum required payment (as decided by the Developer), and submission of a valid GST/tax invoice.</li>
          <li><strong>No Unauthorised Offers:</strong> CPs shall not quote prices, discounts, or commitments other than official developer cost sheets and marketing material.</li>
          <li><strong>Compliance:</strong> Standard TDS/GST deductions will apply as per government rules. Developer reserves the right to modify these terms or reject any registration without prior notice.</li>
        </ul>
      </div>

      <label class="flex items-start gap-2.5 cursor-pointer bg-amber-50 border border-amber-300 rounded-xl p-3">
        <input id="agreeTc" type="checkbox" required class="mt-0.5 w-4 h-4 accent-slate-900" />
        <span class="text-xs font-semibold text-slate-800">
          I confirm that the above MahaRERA &amp; firm details are accurate, and I accept all <strong>Terms &amp; Conditions</strong> for AVISHA.
        </span>
      </label>

      <button id="submitBtn" type="submit"
        class="w-full bg-slate-900 hover:bg-slate-800 text-amber-400 font-bold py-3 rounded-xl shadow-md transition">
        Register as Channel Partner ✓
      </button>

      <p class="text-[10px] text-center text-slate-400">
        Project MahaRERA: PR1260002602876 • Bhoir Colony, Chinchwad, Pune
      </p>
    </form>

    <div id="successBox" class="hidden p-8 text-center space-y-3">
      <div class="text-5xl">✅</div>
      <h2 class="text-xl font-bold text-emerald-700">CP Registration Successful!</h2>
      <p class="text-xs text-slate-600">Thank you for registering with <strong>AVISHA by WeR1 Group</strong>. Your firm &amp; MahaRERA details have been recorded.</p>
      <button onclick="location.reload()" class="mt-3 bg-slate-900 text-white text-xs font-semibold px-4 py-2 rounded-xl">
        Register Another Partner
      </button>
    </div>
  </div>

<script>
  async function submitCpReg(e) {
    e.preventDefault();
    if (!document.getElementById("agreeTc").checked) {
      alert("Please accept the Terms & Conditions to proceed.");
      return;
    }

    const btn = document.getElementById("submitBtn");
    btn.disabled = true;
    btn.innerText = "Submitting...";

    const payload = {
      cp_name: document.getElementById("cpName").value.trim(),
      firm_name: document.getElementById("firmName").value.trim(),
      cp_phone: document.getElementById("cpPhone").value.trim(),
      email: document.getElementById("email").value.trim(),
      rera_no: document.getElementById("reraNo").value.trim().toUpperCase(),
      gst_pan: document.getElementById("gstPan").value.trim().toUpperCase(),
      office_area: document.getElementById("officeArea").value.trim(),
      agreed: true,
    };

    try {
      const res = await fetch("/api/cp-register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (res.status === 200) {
        document.getElementById("cpRegForm").classList.add("hidden");
        document.getElementById("successBox").classList.remove("hidden");
      } else {
        const err = await res.json().catch(() => ({}));
        alert(err.error || "Registration failed. Please check all required fields.");
        btn.disabled = false;
        btn.innerText = "Register as Channel Partner ✓";
      }
    } catch (err) {
      alert("Network error. Please try again.");
      btn.disabled = false;
      btn.innerText = "Register as Channel Partner ✓";
    }
  }
</script>
</body>
</html>"""
    return HTMLResponse(content=html)
