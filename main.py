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
ADMIN_ALERT_PHONE = os.getenv("ADMIN_ALERT_PHONE", "")
DAILY_REPORT_PHONES = os.getenv("DAILY_REPORT_PHONES", "")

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
    thread["messages"].append({"seq": message_counter, "sender": sender, "text": text, "time": ts})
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

                    if chat_threads.get(clean_ph, {}).get("bot_paused"):
                        continue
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
  <title>Avisha CRM | Sales, Calling, Inventory, Cost Sheet & Receipt</title>
  <link rel="manifest" href="/manifest.json" />
  <link rel="icon" type="image/jpeg" href="/icon.jpeg" />
  <link rel="apple-touch-icon" href="/icon.jpeg" />
  <meta name="theme-color" content="#0f172a" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <style>
    @media print {
      body * { visibility: hidden !important; }
      body.print-costsheet #costSheetPrintArea, body.print-costsheet #costSheetPrintArea * { visibility: visible !important; }
      body.print-costsheet #costSheetPrintArea { position: absolute; left: 0; top: 0; width: 100%; box-shadow: none !important; border: none !important; padding: 8px !important; }
      body.print-receipt #receiptPrintArea, body.print-receipt #receiptPrintArea * { visibility: visible !important; }
      body.print-receipt #receiptPrintArea { position: absolute; left: 0; top: 0; width: 100%; box-shadow: none !important; border: none !important; padding: 6px !important; }
      .no-print { display: none !important; }
      .page-break { page-break-before: always; }
    }
  </style>
</head>
<body class="bg-slate-100 text-slate-800 font-sans">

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
          <p class="text-xs text-slate-500">Shreenath Bhavana Developers • WER1 Group</p>
        </div>
      </div>
      <input id="pwdInput" type="password" placeholder="Enter CRM Password" class="w-full border border-slate-300 rounded-lg px-3 py-2 mb-3 focus:outline-none focus:ring-2 focus:ring-amber-500" />
      <button onclick="login()" class="w-full bg-slate-900 text-white font-semibold py-2 rounded-lg hover:bg-slate-800">Open CRM</button>
      <p id="loginErr" class="text-red-600 text-xs mt-2 hidden">Invalid password. Try again.</p>
    </div>
  </div>

  <!-- Main CRM Dashboard -->
  <div id="crmApp" class="hidden max-w-6xl mx-auto p-3 sm:p-4 pb-20">
    <div class="no-print flex flex-wrap items-center justify-between gap-3 bg-gradient-to-r from-slate-900 via-slate-800 to-slate-900 text-white p-4 rounded-2xl shadow-md mb-4">
      <div class="flex items-center gap-3">
        <img src="/icon.jpeg" onerror="this.style.display='none'" class="w-10 h-10 rounded-xl bg-white p-0.5 object-contain" />
        <div>
          <h1 class="text-lg sm:text-xl font-bold tracking-wide">Avisha CRM</h1>
          <p class="text-[11px] text-amber-300">Shreenath Bhavana Developers • WER1 Group</p>
        </div>
      </div>
      <div class="flex flex-wrap gap-1.5">
        <button onclick="switchTab('leads')" class="bg-white text-slate-900 font-bold text-xs px-3 py-2 rounded-xl">📊 Leads</button>
        <button onclick="switchTab('calling')" class="bg-blue-600 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-blue-500">📞 Calling</button>
        <button onclick="switchTab('inventory')" class="bg-amber-600 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-amber-500">🏢 Inventory</button>
        <button onclick="switchTab('costsheet')" class="bg-yellow-400 text-slate-950 font-bold text-xs px-3 py-2 rounded-xl hover:bg-yellow-300">💰 Cost Sheet</button>
        <button onclick="switchTab('receipt')" class="bg-rose-500 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-rose-400">🧾 Receipt</button>
        <button onclick="switchTab('chat')" class="bg-emerald-600 text-white font-bold text-xs px-3 py-2 rounded-xl hover:bg-emerald-500">
          💬 Chat <span id="unreadBadge" class="hidden ml-1 bg-rose-500 text-white text-[10px] px-1.5 py-0.5 rounded-full">0</span>
        </button>
        <a href="/inquiry" target="_blank" class="bg-orange-500 text-white font-bold text-xs px-2.5 py-2 rounded-xl">📋 Form</a>
        <a href="/cp-register" target="_blank" class="bg-amber-700 text-white font-bold text-xs px-2.5 py-2 rounded-xl">🤝 CP</a>
        <button onclick="sendDailyReport()" class="bg-purple-600 text-white font-semibold text-xs px-2.5 py-2 rounded-xl">📋 Report</button>
        <button onclick="openAddModal()" class="bg-amber-400 text-slate-950 font-semibold text-xs px-3 py-2 rounded-xl">+ Lead</button>
        <button onclick="refreshAll()" class="bg-slate-700 text-white text-xs px-2.5 py-2 rounded-xl">↻</button>
      </div>
    </div>

    <!-- VIEW 1: LEADS -->
    <div id="leadsView">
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
        <select id="sourceFilter" onchange="renderLeads()" class="border border-amber-400 bg-amber-50 rounded-xl px-3 py-1.5 text-sm font-semibold"><option value="ALL">All Sources</option><option value="WALKIN">🚶 Walk-in</option><option value="FACEBOOK">📘 Facebook</option><option value="INSTAGRAM">📸 Instagram</option><option value="WHATSAPP">💬 WhatsApp Bot</option><option value="CP">🤝 CP</option></select>
        <button onclick="exportLeadsCSV()" class="bg-sky-600 text-white font-semibold text-xs px-3 py-1.5 rounded-xl">⬇️ Export CSV</button>
      </div>
      <div id="leadsList" class="grid grid-cols-1 md:grid-cols-2 gap-3.5"></div>
    </div>

    <!-- VIEW 2: SEPARATE CALLING_LIST -->
    <div id="callingView" class="hidden space-y-4">
      <div class="grid grid-cols-3 gap-3">
        <div class="bg-blue-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-blue-600"><p class="text-xs text-blue-700 font-semibold">⏳ Pending Calls</p><p id="clPending" class="text-2xl font-bold text-blue-700">0</p></div>
        <div class="bg-emerald-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-emerald-600"><p class="text-xs text-emerald-700 font-semibold">✅ Called</p><p id="clCalled" class="text-2xl font-bold text-emerald-700">0</p></div>
        <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-slate-800"><p class="text-xs text-slate-500 font-semibold">📋 Total in Queue</p><p id="clTotal" class="text-2xl font-bold text-slate-900">0</p></div>
      </div>

      <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 space-y-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 class="text-sm font-extrabold text-slate-900">📋 Bulk Import to Separate <span class="text-blue-600">Calling_List</span></h2>
            <p class="text-[11px] text-slate-500">Original Meta/WhatsApp leads mix honar nahit. Paper/WhatsApp/Excel madhun numbers paste kara:</p>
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
    <div id="inventoryView" class="hidden">
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-4">
        <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-slate-800"><p class="text-xs text-slate-500">Total Flats</p><p id="invTotal" class="text-2xl font-bold">48</p></div>
        <div class="bg-emerald-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-emerald-500"><p class="text-xs text-emerald-700 font-semibold">✅ Available</p><p id="invAvail" class="text-2xl font-bold text-emerald-600">0</p></div>
        <div class="bg-amber-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-amber-500"><p class="text-xs text-amber-700 font-semibold">⏳ Hold</p><p id="invHold" class="text-2xl font-bold text-amber-600">0</p></div>
        <div class="bg-rose-50 p-3.5 rounded-2xl shadow-sm border-l-4 border-rose-500"><p class="text-xs text-rose-700 font-semibold">🔒 Booked / Sold</p><p id="invBooked" class="text-2xl font-bold text-rose-600">0</p></div>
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

    <!-- VIEW 4: OFFICIAL AVISHA FLAT COST SHEET & PAYMENT SCHEDULE -->
    <div id="costsheetView" class="hidden grid grid-cols-1 lg:grid-cols-12 gap-4">
      <!-- Input Controls -->
      <div class="no-print lg:col-span-5 bg-white p-5 rounded-2xl shadow-sm border border-slate-200 space-y-3 text-xs h-fit">
        <h2 class="text-base font-extrabold text-slate-900 border-b pb-2">💰 Official Flat Cost Sheet</h2>
        <div class="grid grid-cols-2 gap-2.5">
          <div>
            <label class="block font-bold text-slate-600 mb-1">Select Flat (Inventory)</label>
            <select id="csFlatSelect" onchange="onCsFlatChange()" class="w-full border rounded-xl px-2.5 py-2 bg-white font-semibold"><option value="">-- Custom / Choose Flat --</option></select>
          </div>
          <div>
            <label class="block font-bold text-slate-600 mb-1">Quick Preset Type</label>
            <select id="csPreset" onchange="applyCsPreset()" class="w-full border border-amber-400 bg-amber-50 rounded-xl px-2.5 py-2 font-bold">
              <option value="">-- Official Presets --</option>
              <option value="101|2.5 BHK|805">101–1201 • 2.5 BHK (805 sq.ft)</option>
              <option value="201|2 BHK|619">102–1202 • 2 BHK (619 sq.ft)</option>
              <option value="301|2 BHK|640">103–1203 • 2 BHK (640 sq.ft)</option>
              <option value="401|3 BHK|983">104–1204 • 3 BHK (983 sq.ft)</option>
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
        <div class="flex flex-wrap gap-2 pt-2 border-t">
          <button onclick="sendCostSheetWhatsApp()" class="flex-1 bg-emerald-600 hover:bg-emerald-700 text-white font-bold py-2.5 px-3 rounded-xl">💬 Send on WhatsApp</button>
          <button onclick="copyCostSheetText()" class="bg-slate-200 hover:bg-slate-300 text-slate-900 font-bold py-2.5 px-3 rounded-xl">📋 Copy</button>
          <button onclick="printSection('costsheet')" class="bg-slate-900 hover:bg-slate-800 text-amber-400 font-bold py-2.5 px-3 rounded-xl">🖨️ Print / PDF</button>
        </div>
      </div>

      <!-- Printable Official Cost Sheet + Payment Schedule -->
      <div id="costSheetPrintArea" class="lg:col-span-7 bg-white p-5 rounded-2xl shadow-sm border-2 border-slate-900 space-y-4">
        <!-- Header matching Avisha Cost Sheet PDF -->
        <div class="flex items-center justify-between border-b-2 border-amber-500 pb-3">
          <div class="flex items-center gap-3">
            <img src="/icon.jpeg" onerror="this.style.display='none'" class="w-12 h-12 rounded-xl object-contain border" />
            <div>
              <h3 class="text-xl font-extrabold text-slate-900 tracking-wide">AVISHA <span class="text-amber-600 font-semibold text-sm">| FLAT COST SHEET</span></h3>
              <p class="text-[10px] font-bold text-slate-600 uppercase">A Gift of Graceful Living • AVISHA - WER1 GROUP | CHINCHWAD, PUNE 411033</p>
              <p class="text-[10px] font-semibold text-slate-500">PROJECT BY: SHREENATH BHAVANA DEVELOPERS</p>
            </div>
          </div>
          <div class="text-right text-[10px]">
            <span class="bg-slate-900 text-amber-400 font-bold px-2.5 py-1 rounded-full">WER1 GROUP</span>
            <p class="font-bold text-slate-800 mt-1">ENQUIRY: 9130109252 / 8975462525</p>
            <p class="text-slate-500">MahaRERA: PR1260002602876</p>
          </div>
        </div>

        <div class="bg-amber-50/60 border border-amber-200 rounded-xl px-3 py-2 flex flex-wrap justify-between text-xs">
          <span><strong>Client Name:</strong> <span id="outClient">Valued Customer</span></span>
          <span><strong>Unit / Flat No.:</strong> <span id="outFlat" class="font-extrabold">103</span></span>
          <span><strong>Date:</strong> <span id="outCsDate"></span></span>
        </div>

        <!-- Flat-Wise Cost Details Table -->
        <div>
          <p class="text-[11px] font-extrabold uppercase tracking-wider text-slate-800 mb-1.5">FLAT-WISE COST DETAILS</p>
          <div class="overflow-x-auto">
            <table class="w-full text-[11px] border border-slate-300 border-collapse">
              <thead class="bg-slate-900 text-amber-300">
                <tr>
                  <th class="border border-slate-700 p-1.5 text-left">FLAT NO.</th>
                  <th class="border border-slate-700 p-1.5 text-left">TYPE</th>
                  <th class="border border-slate-700 p-1.5 text-right">CARPET (SQ.FT.)</th>
                  <th class="border border-slate-700 p-1.5 text-right">AGREEMENT VALUE (₹)</th>
                  <th class="border border-slate-700 p-1.5 text-right">STAMP DUTY <span id="outStampLbl">7</span>% (₹)</th>
                  <th class="border border-slate-700 p-1.5 text-right">REG. CHARGES (₹)</th>
                  <th class="border border-slate-700 p-1.5 text-right">GST <span id="outGstLbl">5</span>% (₹)</th>
                  <th class="border border-slate-700 p-1.5 text-right">LEGAL (₹)</th>
                  <th class="border border-slate-700 p-1.5 text-right bg-amber-500 text-slate-950">TOTAL COST (₹)</th>
                </tr>
              </thead>
              <tbody>
                <tr class="font-bold text-slate-900 bg-white">
                  <td id="tblFlat" class="border border-slate-300 p-2">103</td>
                  <td id="tblType" class="border border-slate-300 p-2">2 BHK</td>
                  <td id="tblCarpet" class="border border-slate-300 p-2 text-right">640</td>
                  <td id="tblAgVal" class="border border-slate-300 p-2 text-right">73,44,000</td>
                  <td id="tblStamp" class="border border-slate-300 p-2 text-right">5,14,080</td>
                  <td id="tblReg" class="border border-slate-300 p-2 text-right">30,000</td>
                  <td id="tblGst" class="border border-slate-300 p-2 text-right">3,67,200</td>
                  <td id="tblLegal" class="border border-slate-300 p-2 text-right">15,000</td>
                  <td id="tblTotal" class="border border-slate-300 p-2 text-right bg-amber-50 text-slate-950 font-extrabold">82,70,280</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- Stage-Wise Construction Linked Payment Schedule -->
        <div>
          <p class="text-[11px] font-extrabold uppercase tracking-wider text-slate-800 mb-1.5">STAGE-WISE CONSTRUCTION LINKED PAYMENT PLAN</p>
          <table class="w-full text-[11px] border border-slate-300 border-collapse">
            <thead class="bg-slate-800 text-white">
              <tr>
                <th class="border border-slate-600 p-1 text-center w-10">NO.</th>
                <th class="border border-slate-600 p-1 text-left">PAYMENT MILESTONE</th>
                <th class="border border-slate-600 p-1 text-center w-20">%</th>
                <th class="border border-slate-600 p-1 text-right w-28">AMOUNT (₹)</th>
              </tr>
            </thead>
            <tbody id="csScheduleBody" class="divide-y divide-slate-200"></tbody>
          </table>
        </div>

        <!-- Terms & Conditions matching PDF -->
        <div class="bg-slate-50 border border-slate-200 rounded-xl p-3 text-[10px] text-slate-700 space-y-0.5 leading-snug">
          <p class="font-extrabold text-slate-900 uppercase mb-1">TERMS &amp; CONDITIONS / NOTES</p>
          <p>1. Booking Amount: ₹1,00,000/- at the time of booking.</p>
          <p>2. Government charges &amp; taxes are subject to change and applicable as per Government notifications at the time of registration.</p>
          <p>3. TDS 1% on agreement value (applicable to agreement value ₹50 lakh &amp; above) to be paid by customer after agreement.</p>
          <p>4. Agreement should be done within 30 days from the date of booking.</p>
          <p>5. All Cheque / DD / RTGS / NEFT payments strictly in favour of <strong>"SHREENATH BHAVANA DEVELOPERS"</strong>.</p>
          <p>6. In case of booking cancellation, administration charges will be ₹25,000/-.</p>
          <p>7. Maintenance Charges: ₹50,000/- at the time of possession.</p>
          <p>8. Bank Facility Approved By: <strong>HDFC, AXIS, ICICI, SBI</strong>.</p>
          <p>9. Site: Survey No. 269/1, CTS No. 4440 &amp; 4441, Plot No. 49 &amp; 50, Bhoir Colony, Chinchwad, Pune - 411033 | Web: wer1group.in | Email: enquiry@wer1group.in | MahaRERA: PR1260002602876</p>
        </div>

        <div class="grid grid-cols-2 gap-6 pt-6 text-[11px] font-bold text-slate-700 text-center">
          <div class="border-t border-slate-400 pt-1">Customer Name &amp; Signature</div>
          <div class="border-t border-slate-400 pt-1">Sales Executive / Authorised Signatory</div>
        </div>
      </div>
    </div>

    <!-- VIEW 5: OFFICIAL PAYMENT RECEIPT (CUSTOMER COPY + OFFICE COPY) -->
    <div id="receiptView" class="hidden grid grid-cols-1 lg:grid-cols-12 gap-4">
      <!-- Receipt Input Form -->
      <div class="no-print lg:col-span-5 bg-white p-5 rounded-2xl shadow-sm border border-slate-200 space-y-3 text-xs h-fit">
        <h2 class="text-base font-extrabold text-slate-900 border-b pb-2">🧾 Payment Receipt Generator</h2>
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
          <button onclick="printSection('receipt')" class="bg-slate-900 hover:bg-slate-800 text-amber-400 font-bold py-2.5 px-3 rounded-xl">🖨️ Print Customer + Office Copy</button>
        </div>
      </div>

      <!-- Printable Dual Receipt Area (Customer Copy + Cut Line + Office Copy) -->
      <div id="receiptPrintArea" class="lg:col-span-7 bg-white p-4 rounded-2xl shadow-sm border border-slate-300 space-y-3">
        <div id="rcCustomerCopy"></div>
        <div class="border-t-2 border-dashed border-slate-500 my-2 relative text-center">
          <span class="bg-white px-3 text-[10px] font-extrabold text-slate-600 uppercase tracking-widest -top-2.5 relative">✂️ CUT HERE — OFFICE COPY BELOW</span>
        </div>
        <div id="rcOfficeCopy"></div>
      </div>
    </div>

    <!-- VIEW 6: LIVE WHATSAPP CHAT INBOX -->
    <div id="chatView" class="hidden bg-white rounded-2xl shadow-md border border-slate-200 overflow-hidden grid grid-cols-1 md:grid-cols-3 min-h-[72vh]">
      <div class="border-r border-slate-200 flex flex-col bg-slate-50">
        <div class="p-3 bg-emerald-800 text-white font-semibold text-sm flex justify-between items-center"><span>WhatsApp Chats</span><button onclick="loadChats()" class="text-xs bg-emerald-700 px-2 py-1 rounded">Sync</button></div>
        <div id="chatContacts" class="divide-y divide-slate-200 overflow-y-auto max-h-[65vh]"></div>
      </div>
      <div class="md:col-span-2 flex flex-col bg-[#efeae2]">
        <div class="p-3 bg-emerald-900 text-white flex justify-between items-center">
          <div><p id="activeChatName" class="font-bold text-sm">Select a customer chat</p><p id="activeChatPhone" class="text-[11px] text-emerald-200">Live WhatsApp Cloud Inbox</p></div>
          <button id="botToggleBtn" onclick="toggleBotForActive()" class="hidden text-xs font-semibold px-3 py-1.5 rounded-lg bg-amber-500 text-slate-950">Bot: Active</button>
        </div>
        <div id="chatMessages" class="flex-1 p-4 space-y-2.5 overflow-y-auto max-h-[50vh]"><p class="text-center text-xs text-slate-500 mt-10">डाव्या यादीतून कस्टमर निवडा.</p></div>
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

  <!-- Post-Call WhatsApp Popup Modal -->
  <div id="postCallModal" class="hidden fixed inset-0 bg-black/60 flex items-center justify-center p-4 z-50">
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
  <div id="addModal" class="hidden fixed inset-0 bg-black/50 flex items-center justify-center p-4 z-50">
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
  <div id="invModal" class="hidden fixed inset-0 bg-black/50 flex items-center justify-center p-4 z-50">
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
    document.body.classList.remove("print-costsheet", "print-receipt");
    document.body.classList.add(mode === "receipt" ? "print-receipt" : "print-costsheet");
    window.print();
  }

  function normalizeLead(l) {
    return { ...l, row: l.row_index || l.row || l.id, status: l.lead_status || l.status || "New Lead", temperature: l.temperature || "Warm", budget: (l.budget && l.budget !== "0") ? l.budget : "-", source: l.campaign || l.platform || l.source || "Direct" };
  }

  async function verifyAndStart(pwd) {
    const res = await fetch(`/api/leads?pwd=${encodeURIComponent(pwd)}`);
    if (res.status === 200) {
      crmPwd = pwd; localStorage.setItem("avisha_crm_pwd", pwd);
      document.getElementById("loginBox").classList.add("hidden");
      document.getElementById("crmApp").classList.remove("hidden");
      allLeads = ((await res.json()).leads || []).map(normalizeLead);
      updateStatsAndCharts(); renderLeads(); loadChats(); loadCallingList(); loadInventory(); calcCostSheet(); renderReceipt();
      setInterval(loadChats, 5000);
    } else document.getElementById("loginErr").classList.remove("hidden");
  }

  async function refreshAll() { await loadLeads(); await loadCallingList(); await loadInventory(); await loadChats(); }
  async function loadLeads() {
    const res = await fetch(`/api/leads?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status === 200) { allLeads = ((await res.json()).leads || []).map(normalizeLead); updateStatsAndCharts(); renderLeads(); }
  }

  function switchTab(tab) {
    ["leadsView", "callingView", "inventoryView", "costsheetView", "receiptView", "chatView"].forEach(id => document.getElementById(id).classList.add("hidden"));
    if (tab === "calling") { document.getElementById("callingView").classList.remove("hidden"); loadCallingList(); }
    else if (tab === "inventory") { document.getElementById("inventoryView").classList.remove("hidden"); loadInventory(); }
    else if (tab === "costsheet") { document.getElementById("costsheetView").classList.remove("hidden"); if (!allInventory.length) loadInventory(); calcCostSheet(); }
    else if (tab === "receipt") { document.getElementById("receiptView").classList.remove("hidden"); if (!allInventory.length) loadInventory(); renderReceipt(); }
    else if (tab === "chat") { document.getElementById("chatView").classList.remove("hidden"); loadChats(); }
    else document.getElementById("leadsView").classList.remove("hidden");
  }

  // --- COST SHEET (MATCHING AVISHA COST SHEET PDF) ---
  function populateFlatDropdowns() {
    const opts = `<option value="">-- Choose Flat --</option>` + allInventory.map(f => `<option value="${f.flat_no}">Flat ${f.flat_no} (${f.config} • ${f.carpet} sq.ft • ${f.status})</option>`).join("");
    ["csFlatSelect", "rcFlatSelect"].forEach(id => {
      const sel = document.getElementById(id);
      const cur = sel.value; sel.innerHTML = opts; if (cur) sel.value = cur;
    });
  }

  function applyCsPreset() {
    const v = document.getElementById("csPreset").value;
    if (!v) return;
    const [fno, cfg, area] = v.split("|");
    document.getElementById("csFlatNo").value = fno;
    document.getElementById("csConfig").value = cfg;
    document.getElementById("csCarpet").value = area;
    document.getElementById("csRate").value = 11475;
    document.getElementById("csFloorRise").value = 0;
    calcCostSheet();
  }

  function onCsFlatChange() {
    const flat = allInventory.find(f => String(f.flat_no) === String(document.getElementById("csFlatSelect").value));
    if (!flat) return;
    document.getElementById("csFlatNo").value = flat.flat_no;
    document.getElementById("csConfig").value = flat.config || "2 BHK";
    document.getElementById("csCarpet").value = parseInt(flat.carpet) || 640;
    if (flat.buyer_name) document.getElementById("csCustName").value = flat.buyer_name;
    if (flat.buyer_phone) document.getElementById("csCustPhone").value = flat.buyer_phone;
    calcCostSheet();
  }

  function openCostSheetForEditingFlat() {
    const flat = allInventory.find(f => f.row_index === editingFlatRow);
    closeInvModal(); switchTab("costsheet");
    if (flat) { document.getElementById("csFlatSelect").value = flat.flat_no; onCsFlatChange(); }
  }

  function calcCostSheet() {
    const client = document.getElementById("csCustName").value.trim() || "Valued Customer";
    const flatNo = document.getElementById("csFlatNo").value.trim() || "-";
    const cfg = document.getElementById("csConfig").value.trim() || "2 BHK";
    const carpet = Number(document.getElementById("csCarpet").value) || 0;
    const rate = Number(document.getElementById("csRate").value) || 11475;
    const fr = Number(document.getElementById("csFloorRise").value) || 0;
    const stampPct = Number(document.getElementById("csStampPct").value) || 0;
    const reg = Number(document.getElementById("csReg").value) || 0;
    const gstPct = Number(document.getElementById("csGstPct").value) || 0;
    const legal = Number(document.getElementById("csLegal").value) || 0;

    const agVal = Math.round(carpet * rate + fr);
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

    document.getElementById("csScheduleBody").innerHTML = PAYMENT_MILESTONES.map(([no, desc, pct]) => `
      <tr>
        <td class="border border-slate-300 p-1 text-center font-semibold">${no}</td>
        <td class="border border-slate-300 p-1">${desc}</td>
        <td class="border border-slate-300 p-1 text-center font-bold">${pct}%</td>
        <td class="border border-slate-300 p-1 text-right font-semibold">${fmtINR(agVal * pct / 100)}</td>
      </tr>`).join("") + `
      <tr class="bg-slate-900 text-amber-300 font-extrabold">
        <td colspan="2" class="border border-slate-700 p-1.5 text-right">TOTAL AGREEMENT VALUE</td>
        <td class="border border-slate-700 p-1.5 text-center">100%</td>
        <td class="border border-slate-700 p-1.5 text-right">${fmtINR(agVal)}</td>
      </tr>`;

    return `🏠 *AVISHA — FLAT COST SHEET*\\n_(Project by Shreenath Bhavana Developers • WER1 Group)_\\n\\n👤 *Client:* ${client}\\n🏢 *Flat No:* ${flatNo} | *Type:* ${cfg} | *Carpet:* ${carpet} sq.ft\\n\\n• Agreement Value: ${fmtINR(agVal)}\\n• Stamp Duty (${stampPct}%): ${fmtINR(stamp)}\\n• Registration Charges: ${fmtINR(reg)}\\n• GST (${gstPct}%): ${fmtINR(gst)}\\n• Legal Charges: ${fmtINR(legal)}\\n💰 *TOTAL COST: ${fmtINR(total)}*\\n\\n📌 *Terms:* Booking ₹1,00,000/- | Maintenance ₹50,000/- at possession | TDS 1% applicable above ₹50L | Approved Banks: HDFC, AXIS, ICICI, SBI.\\n📍 Bhoir Colony, Chinchwad, Pune - 411033 | MahaRERA: PR1260002602876\\n📞 Enquiry: 9130109252 / 8975462525`;
  }

  function copyCostSheetText() { navigator.clipboard.writeText(calcCostSheet()).then(() => alert("✅ Cost Sheet copied!")); }
  async function sendCostSheetWhatsApp() {
    const phone = document.getElementById("csCustPhone").value.replace(/\\D/g, "");
    if (phone.length < 10) return alert("Enter valid 10-digit Customer WhatsApp number.");
    await fetch("/api/chats/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone, name: document.getElementById("csCustName").value || "Client", message: calcCostSheet() }) });
    alert("✅ Official Cost Sheet sent on WhatsApp!");
  }

  // --- PAYMENT RECEIPT (MATCHING AVISHA PAYMENT RECEIPT PDF) ---
  function onRcFlatChange() {
    const flat = allInventory.find(f => String(f.flat_no) === String(document.getElementById("rcFlatSelect").value));
    if (!flat) return;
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
    const rcNo = document.getElementById("rcNo").value.trim() || "-";
    const rawDate = document.getElementById("rcDate").value;
    const rcDate = rawDate ? new Date(rawDate).toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" }) : "-";
    const flatNo = document.getElementById("rcFlatNo").value.trim() || "-";
    const cfg = document.getElementById("rcConfig").value.trim() || "-";
    const name = document.getElementById("rcName").value.trim() || "___________________________";
    const phone = document.getElementById("rcPhone").value.trim() || "-";
    const amt = Number(document.getElementById("rcAmount").value) || 0;
    const words = numberToIndianWords(amt);
    const mode = document.getElementById("rcMode").value;
    const ref = document.getElementById("rcRef").value.trim() || "-";
    const bank = document.getElementById("rcBank").value.trim() || "-";
    const milestone = document.getElementById("rcMilestone").value;
    const chk = m => (mode === m ? "☑" : "☐");

    return `
      <div class="border-2 border-slate-900 rounded-xl p-3.5 text-[11px] bg-white">
        <div class="flex items-center justify-between border-b-2 border-amber-500 pb-2 mb-2">
          <div class="flex items-center gap-2.5">
            <img src="/icon.jpeg" onerror="this.style.display='none'" class="w-10 h-10 rounded-lg object-contain border" />
            <div>
              <p class="text-base font-extrabold text-slate-900 leading-tight">AVISHA <span class="text-xs font-bold text-amber-600">— PAYMENT RECEIPT</span></p>
              <p class="text-[9px] font-bold text-slate-600">PROJECT BY: SHREENATH BHAVANA DEVELOPERS • WER1 GROUP</p>
              <p class="text-[9px] text-slate-500">ENQUIRY: 9130109252 / 8975462525 | GSTIN: 27AFQFS0784L1Z6</p>
            </div>
          </div>
          <span class="bg-slate-900 text-amber-400 text-[10px] font-extrabold px-2.5 py-1 rounded uppercase">${copyLabel}</span>
        </div>

        <div class="grid grid-cols-4 gap-2 bg-slate-50 border border-slate-200 rounded-lg p-2 mb-2 text-[10px]">
          <div><span class="text-slate-500 block">RECEIPT NO.</span><strong class="text-slate-900">${rcNo}</strong></div>
          <div><span class="text-slate-500 block">DATE</span><strong class="text-slate-900">${rcDate}</strong></div>
          <div><span class="text-slate-500 block">UNIT / FLAT NO.</span><strong class="text-slate-900">${flatNo}</strong></div>
          <div><span class="text-slate-500 block">TYPE / CONFIG</span><strong class="text-slate-900">${cfg}</strong></div>
        </div>

        <div class="space-y-1.5 text-[11px]">
          <div class="flex justify-between border-b border-slate-200 pb-1">
            <span><strong class="text-slate-600">RECEIVED WITH THANKS FROM:</strong> <span class="font-extrabold text-slate-900">${name}</span></span>
            <span><strong class="text-slate-600">MOBILE:</strong> <strong>${phone}</strong></span>
          </div>
          <div class="grid grid-cols-3 gap-2 border-b border-slate-200 pb-1">
            <div><strong class="text-slate-600">AMOUNT (₹):</strong> <span class="text-sm font-extrabold text-slate-900">${fmtINR(amt)}/-</span></div>
            <div class="col-span-2"><strong class="text-slate-600">IN WORDS:</strong> <span class="font-bold italic">${words}</span></div>
          </div>
          <div class="flex flex-wrap items-center justify-between border-b border-slate-200 pb-1 gap-2">
            <span><strong class="text-slate-600">PAYMENT MODE:</strong> &nbsp; ${chk("Cheque")} Cheque &nbsp; ${chk("DD")} DD &nbsp; ${chk("NEFT/RTGS")} NEFT/RTGS &nbsp; ${chk("UPI")} UPI</span>
          </div>
          <div class="grid grid-cols-2 gap-2 border-b border-slate-200 pb-1">
            <div><strong class="text-slate-600">CHEQUE / UTR NO. &amp; DATE:</strong> <strong>${ref}</strong></div>
            <div><strong class="text-slate-600">BANK &amp; BRANCH:</strong> <strong>${bank}</strong></div>
          </div>
          <div class="border-b border-slate-200 pb-1">
            <strong class="text-slate-600">TOWARDS / PAYMENT MILESTONE:</strong> <strong class="text-slate-900">${milestone}</strong>
          </div>
        </div>

        <p class="text-[9px] text-slate-500 mt-2 leading-tight">
          <strong>Note:</strong> Subject to realisation of Cheque/DD/Online Transfer. All payments strictly in favour of <strong>"SHREENATH BHAVANA DEVELOPERS"</strong>. Site: Survey No. 269/1, CTS No. 4440 &amp; 4441, Plot No. 49 &amp; 50, Bhoir Colony, Chinchwad, Pune - 411033. MahaRERA: PR1260002602876.
        </p>

        <div class="grid grid-cols-3 gap-3 mt-5 pt-2 text-[10px] text-center font-bold text-slate-700 items-end">
          <div class="border-t border-slate-400 pt-1">Payer / Customer Signature</div>
          <div class="border border-dashed border-slate-400 py-2 text-[9px] text-slate-400 rounded">Affix Revenue Stamp (If Req.)</div>
          <div class="border-t border-slate-400 pt-1">For SHREENATH BHAVANA DEVELOPERS</div>
        </div>
      </div>`;
  }

  function renderReceipt() {
    document.getElementById("rcCustomerCopy").innerHTML = buildReceiptCard("CUSTOMER COPY");
    document.getElementById("rcOfficeCopy").innerHTML = buildReceiptCard("OFFICE COPY");
  }

  async function sendReceiptWhatsApp() {
    const phone = document.getElementById("rcPhone").value.replace(/\\D/g, "");
    if (phone.length < 10) return alert("Enter valid 10-digit Customer Mobile Number.");
    const amt = Number(document.getElementById("rcAmount").value) || 0;
    const msg = `🧾 *AVISHA — OFFICIAL PAYMENT RECEIPT (CUSTOMER COPY)*\\n_Shreenath Bhavana Developers • WER1 Group_\\nGSTIN: 27AFQFS0784L1Z6\\n\\n• *Receipt No:* ${document.getElementById("rcNo").value}\\n• *Date:* ${document.getElementById("rcDate").value}\\n• *Flat No:* ${document.getElementById("rcFlatNo").value} (${document.getElementById("rcConfig").value})\\n• *Received From:* ${document.getElementById("rcName").value}\\n• *Amount:* *${fmtINR(amt)}/-* (${numberToIndianWords(amt)})\\n• *Mode:* ${document.getElementById("rcMode").value} | *Ref:* ${document.getElementById("rcRef").value || "-"}\\n• *Bank:* ${document.getElementById("rcBank").value || "-"}\\n• *Towards:* ${document.getElementById("rcMilestone").value}\\n\\n_Subject to realisation of Cheque/DD/Online Transfer. All payments strictly in favour of SHREENATH BHAVANA DEVELOPERS._\\n📍 Bhoir Colony, Chinchwad, Pune - 411033 | MahaRERA: PR1260002602876`;
    await fetch("/api/chats/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone, name: document.getElementById("rcName").value || "Client", message: msg }) });
    alert("✅ Payment Receipt sent on WhatsApp!");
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
    const m = { location: "📍 AVISHA Location: https://maps.google.com/?q=Avisha+Bhoir+Colony+Chinchwad+Pune", plans: "📐 AVISHA: 2 BHK (619/640), 2.5 BHK (805), 3 BHK (983 sq.ft).", visit: "📅 When would you like to schedule your Site Visit at AVISHA?" }[t];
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
  function renderLeads() {
    const q = document.getElementById("searchInput").value.toLowerCase(), tp = document.getElementById("tempFilter").value, st = document.getElementById("statusFilter").value, rq = document.getElementById("reqFilter").value, sr = document.getElementById("sourceFilter").value;
    const filtered = allLeads.filter(l => ((l.name || "").toLowerCase().includes(q) || (l.phone || "").includes(q)) && (tp === "ALL" || l.temperature === tp) && (st === "ALL" || l.status === st) && (rq === "ALL" || (l.requirement || "").includes(rq)) && (sr === "ALL" || (l.source || "").toLowerCase().includes(sr.toLowerCase())));
    document.getElementById("leadsList").innerHTML = filtered.map(l => {
      const ph = (l.phone || "").replace(/\\D/g, ""), sn = (l.name || "Lead").replace(/'/g, "");
      const isDup = String(l.notes || "").includes("DUPLICATE LEAD");
      return `<div class="bg-white p-4 rounded-2xl shadow-sm border space-y-2"><div class="flex justify-between"><div><span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded bg-slate-100">${l.source} • ${l.status}</span> ${isDup ? `<span class="text-[10px] font-bold px-2 py-0.5 rounded bg-rose-600 text-white">⚠️ 60-Day Dup</span>` : ""}<h3 class="font-bold text-slate-900 mt-1">${l.name}</h3><p class="text-xs text-slate-500">+${ph}</p></div><span class="text-xs font-bold text-indigo-700">${l.requirement || "-"}</span></div><p class="text-xs text-slate-600">${l.notes || "-"}</p><div class="flex gap-1.5 pt-2 border-t"><a href="tel:+${ph}" class="bg-slate-900 text-white text-xs font-semibold px-2.5 py-1.5 rounded-lg">Call</a><button onclick="openLeadChat('${ph}','${sn}')" class="bg-emerald-600 text-white text-xs font-semibold px-2.5 py-1.5 rounded-lg">💬 Chat</button><button onclick="deleteLead(${l.row},'${ph}','${sn}')" class="bg-rose-100 text-rose-700 text-xs px-2.5 py-1.5 rounded-lg">🗑️</button></div></div>`;
    }).join("") || `<div class="col-span-2 text-center py-8 text-slate-400">No leads found.</div>`;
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
  function openToastChat() { document.getElementById("toastBanner").classList.add("hidden"); if (toastPhone) openLeadChat(toastPhone, toastName); }
</script>
</body>
</html>"""
    return HTMLResponse(content=html_content)


# ---------------------------------------------------------
# 7. CUSTOMER INQUIRY FORM & QR (WITH 60-DAY DUPLICATE CHECK)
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

    source_raw = str(body.get("source", "Site Hoarding / Walk-in")).strip()
    cp_name, cp_firm = str(body.get("cp_name", "")).strip(), str(body.get("cp_firm", "")).strip()
    cp_phone = re.sub(r"\D", "", str(body.get("cp_phone", "")))
    if "Channel Partner" in source_raw and (not cp_name or not cp_firm or len(cp_phone) < 10):
        return JSONResponse(content={"error": "CP Name, Firm Name, and 10-digit CP Mobile are required."}, status_code=400)
    source_label = f"CP - {cp_name} ({cp_firm})" if "Channel Partner" in source_raw else source_raw

    dup_info = check_60day_duplicate(cust_phone, await fetch_leads_from_sheet())
    notes_parts = []
    if dup_info:
        notes_parts.append(f"⚠️ DUPLICATE LEAD (Existing: {dup_info['prev_source']} on {dup_info['prev_date']})")
    if body.get("area"):
        notes_parts.append(f"Area: {body['area']}")
    if body.get("floor_band"):
        notes_parts.append(f"Floor: {body['floor_band']}")
    if "Channel Partner" in source_raw:
        notes_parts.append(f"CP: {cp_name} | Firm: {cp_firm} | Ph: {cp_phone}")
    final_notes = " | ".join(notes_parts) or "-"

    await sync_lead_to_sheet({
        "action": "upsert", "name": cust_name, "phone": cust_phone,
        "requirement": body.get("requirement", "2 BHK"), "budget": body.get("budget", "-"),
        "campaign": source_label, "visit_date": body.get("visit_date", "-"),
        "lead_status": "Site Visit Done", "temperature": "Hot", "notes": final_notes,
    })

    admin_ph = re.sub(r"\D", "", ADMIN_ALERT_PHONE)
    if len(admin_ph) == 10:
        admin_ph = "91" + admin_ph
    if admin_ph:
        dup_banner = f"🚨 *60-DAY DUPLICATE ALERT!* Existing: *{dup_info['prev_source']}*\n\n" if dup_info else ""
        await send_whatsapp_text(admin_ph, f"{dup_banner}📋 *New Inquiry:* {cust_name} (+{cust_phone})\n🏠 {body.get('requirement')} | Source: {source_label}\n📝 {final_notes}", sender_role="bot", log_to_crm=False)

    return {"status": "ok", "duplicate": bool(dup_info)}


@app.get("/cp-form", response_class=HTMLResponse)
@app.get("/inquiry", response_class=HTMLResponse)
async def customer_inquiry_form():
    return HTMLResponse("""<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"/><meta name="viewport" content="width=device-width,initial-scale=1.0"/><title>Avisha | Customer Inquiry Form</title><script src="https://cdn.tailwindcss.com"></script></head>
<body class="bg-slate-100 min-h-screen flex items-center justify-center p-4"><div class="bg-white rounded-3xl shadow-xl w-full max-w-lg overflow-hidden">
<div class="bg-slate-900 text-white p-5"><h1 class="text-lg font-extrabold">CUSTOMER INQUIRY FORM</h1><p class="text-xs text-amber-400">AVISHA • Bhoir Colony, Chinchwad, Pune</p></div>
<form id="f" onsubmit="sub(event)" class="p-5 space-y-3 text-sm">
<input id="n" required placeholder="Visitor Full Name *" class="w-full border rounded-xl px-3 py-2"/>
<input id="p" required type="tel" pattern="[0-9]{10,12}" placeholder="10-digit Mobile / WhatsApp *" class="w-full border rounded-xl px-3 py-2"/>
<div class="grid grid-cols-2 gap-2"><select id="r" class="border rounded-xl px-3 py-2"><option>2 BHK (619)</option><option>2 BHK (640)</option><option>2.5 BHK (805)</option><option>3 BHK (983)</option></select>
<select id="b" class="border rounded-xl px-3 py-2"><option>70L - 80L</option><option>80L - 1 Cr</option><option>1 Cr - 1.20 Cr</option></select></div>
<select id="s" onchange="document.getElementById('cpb').classList.toggle('hidden',this.value!=='Channel Partner (CP)')" class="w-full border rounded-xl px-3 py-2 font-semibold"><option>Site Hoarding / Walk-in</option><option>Instagram / Facebook Ad</option><option>Friend / Family Referral</option><option>Channel Partner (CP)</option></select>
<div id="cpb" class="hidden bg-amber-50 p-3 rounded-xl space-y-2"><input id="cn" placeholder="CP Name *" class="w-full border rounded-lg px-3 py-1.5"/><input id="cf" placeholder="CP Firm Name *" class="w-full border rounded-lg px-3 py-1.5"/><input id="cp" placeholder="CP Mobile *" class="w-full border rounded-lg px-3 py-1.5"/></div>
<button type="submit" class="w-full bg-slate-900 text-amber-400 font-bold py-3 rounded-xl">Submit Inquiry ✓</button></form>
<div id="ok" class="hidden p-8 text-center"><div class="text-4xl">✅</div><h2 class="text-lg font-bold text-emerald-700 mt-2">Thank You for Visiting Avisha!</h2></div></div>
<script>async function sub(e){e.preventDefault();const res=await fetch('/api/inquiry',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({customer_name:n.value,customer_phone:p.value,requirement:r.value,budget:b.value,source:s.value,cp_name:cn.value,cp_firm:cf.value,cp_phone:cp.value})});if(res.status===200){f.classList.add('hidden');ok.classList.remove('hidden');}else alert((await res.json()).error||'Error');}</script></body></html>""")


@app.get("/cp-qr", response_class=HTMLResponse)
@app.get("/inquiry-qr", response_class=HTMLResponse)
async def inquiry_printable_qr(request: Request):
    qr_img = f"https://api.qrserver.com/v1/create-qr-code/?size=400x400&data={urllib.parse.quote(str(request.base_url).rstrip('/') + '/inquiry', safe='')}"
    return HTMLResponse(f"""<!DOCTYPE html><html><head><meta charset="UTF-8"/><script src="https://cdn.tailwindcss.com"></script></head><body class="bg-slate-100 min-h-screen flex flex-col items-center justify-center p-6"><div class="bg-white rounded-3xl border-4 border-slate-900 p-8 text-center space-y-3"><h1 class="text-2xl font-extrabold">AVISHA</h1><p class="text-xs font-bold text-amber-600">CUSTOMER INQUIRY QR</p><img src="{qr_img}" class="w-60 h-60 mx-auto"/></div></body></html>""")


@app.post("/api/cp-register")
async def api_cp_register(request: Request):
    body = await request.json()
    cp_name, firm_name, rera_no = str(body.get("cp_name", "")).strip(), str(body.get("firm_name", "")).strip(), str(body.get("rera_no", "")).strip()
    cp_phone = re.sub(r"\D", "", str(body.get("cp_phone", "")))
    if len(cp_phone) == 10:
        cp_phone = "91" + cp_phone
    if not cp_name or not firm_name or len(cp_phone) < 10 or not rera_no:
        return JSONResponse(content={"error": "All required fields must be filled."}, status_code=400)
    await sync_lead_to_sheet({"action": "upsert", "name": f"{cp_name} ({firm_name})", "phone": cp_phone, "requirement": "CP Empanelment", "campaign": "CP Registration", "visit_date": now_ist_str(), "lead_status": "New Lead", "temperature": "Warm", "notes": f"RERA: {rera_no} | Firm: {firm_name}"})
    return {"status": "ok"}


@app.get("/cp-register", response_class=HTMLResponse)
async def cp_empanelment_page():
    return HTMLResponse("""<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"/><meta name="viewport" content="width=device-width,initial-scale=1.0"/><title>Avisha | CP Registration</title><script src="https://cdn.tailwindcss.com"></script></head>
<body class="bg-slate-100 min-h-screen flex items-center justify-center p-4"><div class="bg-white rounded-3xl shadow-xl w-full max-w-lg overflow-hidden">
<div class="bg-slate-900 text-white p-5"><h1 class="text-lg font-extrabold">CHANNEL PARTNER REGISTRATION</h1><p class="text-xs text-amber-400">AVISHA • Shreenath Bhavana Developers • WER1 Group</p></div>
<form id="f" onsubmit="sub(event)" class="p-5 space-y-3 text-sm">
<input id="n" required placeholder="Authorized Person Name *" class="w-full border rounded-xl px-3 py-2"/>
<input id="fm" required placeholder="Firm / Agency Name *" class="w-full border rounded-xl px-3 py-2"/>
<input id="p" required type="tel" pattern="[0-9]{10,12}" placeholder="10-digit Mobile *" class="w-full border rounded-xl px-3 py-2"/>
<input id="rr" required placeholder="MahaRERA Reg. No. *" class="w-full border border-amber-400 rounded-xl px-3 py-2 uppercase"/>
<button type="submit" class="w-full bg-slate-900 text-amber-400 font-bold py-3 rounded-xl">Register as Channel Partner ✓</button></form>
<div id="ok" class="hidden p-8 text-center"><div class="text-4xl">✅</div><h2 class="text-lg font-bold text-emerald-700 mt-2">CP Registration Successful!</h2></div></div>
<script>async function sub(e){e.preventDefault();const res=await fetch('/api/cp-register',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({cp_name:n.value,firm_name:fm.value,cp_phone:p.value,rera_no:rr.value})});if(res.status===200){f.classList.add('hidden');ok.classList.remove('hidden');}else alert((await res.json()).error||'Error');}</script></body></html>""")


@app.get("/cp-register-qr", response_class=HTMLResponse)
async def cp_register_printable_qr(request: Request):
    qr_img = f"https://api.qrserver.com/v1/create-qr-code/?size=400x400&data={urllib.parse.quote(str(request.base_url).rstrip('/') + '/cp-register', safe='')}"
    return HTMLResponse(f"""<!DOCTYPE html><html><head><meta charset="UTF-8"/><script src="https://cdn.tailwindcss.com"></script></head><body class="bg-slate-100 min-h-screen flex flex-col items-center justify-center p-6"><div class="bg-white rounded-3xl border-4 border-slate-900 p-8 text-center space-y-3"><h1 class="text-2xl font-extrabold">AVISHA</h1><p class="text-xs font-bold text-amber-600">CP REGISTRATION QR</p><img src="{qr_img}" class="w-60 h-60 mx-auto"/></div></body></html>""")
