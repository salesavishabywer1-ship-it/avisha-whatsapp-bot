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
        <a href="/cp-form" target="_blank" class="bg-orange-500 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-orange-400">🤝 CP Form</a>
        <a href="/cp-qr" target="_blank" class="bg-slate-600 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-slate-500">📱 CP QR</a>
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
            <p id="activeChatPhone" class="text-[11px] text-emerald-200
