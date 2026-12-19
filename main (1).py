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
        <button onclick="switchTab('costsheet')" class="bg-yellow-400 text-slate-950 font-bold text-xs px-2.5 py-2 rounded-xl hover:bg-yellow-300">💰 Cost Sheet</button>
        <button onclick="switchTab('receipt')" class="bg-rose-500 text-white font-bold text-xs px-2.5 py-2 rounded-xl hover:bg-rose-400">🧾 Receipt</button>
        <button onclick="switchTab('chat')" class="bg-emerald-600 text-white font-bold text-xs px-2.5 py-2 rounded-xl hover:bg-emerald-500">
          💬 Chat <span id="unreadBadge" class="hidden ml-1 bg-rose-500 text-white text-[10px] px-1.5 py-0.5 rounded-full">0</span>
        </button>
        <a href="/inquiry" target="_blank" class="bg-orange-500 text-white font-bold text-xs px-2.5 py-2 rounded-xl">📋 Form</a>
        <a href="/inquiry-qr" target="_blank" class="bg-orange-700 text-white font-bold text-xs px-2 py-2 rounded-xl">QR</a>
        <a href="/cp-register" target="_blank" class="bg-amber-700 text-white font-bold text-xs px-2.5 py-2 rounded-xl">🤝 CP</a>
        <a href="/cp-register-qr" target="_blank" class="bg-amber-900 text-white font-bold text-xs px-2 py-2 rounded-xl">QR</a>
        <button onclick="sendDailyReport()" class="bg-purple-600 text-white font-semibold text-xs px-2.5 py-2 rounded-xl">📋 Report</button>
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
        <select id="sourceFilter" onchange="renderLeads()" class="border border-amber-400 bg-amber-50 rounded-xl px-3 py-1.5 text-sm font-semibold"><option value="ALL">All Sources</option><option value="WALKIN">🚶 Walk-in</option><option value="FACEBOOK">📘 Facebook</option><option value="INSTAGRAM">📸 Instagram</option><option value="WHATSAPP">💬 WhatsApp Bot</option><option value="CP">🤝 CP</option></select>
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
    <div id="inventoryView" class="no-print hidden">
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
            <p>7. Maintenance Charges: ₹50,000/- at the time of possession.</p>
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
    const oldTitle = document.title;
    document.title = mode === "receipt" ? "Avisha_Payment_Receipt" : "Avisha_Cost_Sheet";
    document.body.classList.remove("print-costsheet", "print-receipt");
    document.body.classList.add(mode === "receipt" ? "print-receipt" : "print-costsheet");
    window.print();
    setTimeout(() => { document.title = oldTitle; }, 500);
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

  // --- COST SHEET ---
  function populateFlatDropdowns() {
    const opts = `<option value="">-- Choose Flat --</option>` + allInventory.map(f => `<option value="${f.flat_no}">Flat ${f.flat_no} (${f.config} • ${f.carpet} sq.ft • ${f.status})</option>`).join("");
    ["csFlatSelect", "rcFlatSelect"].forEach(id => {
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
    calcCostSheet();
  }
  function onCsFlatChange() {
    const flat = allInventory.find(f => String(f.flat_no) === String(document.getElementById("csFlatSelect").value)); if (!flat) return;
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

    return `🏠 *AVISHA — FLAT COST SHEET*\\n_(Project by Shreenath Bhavana Developers • WER1 Group)_\\n\\n👤 *Client:* ${client}\\n🏢 *Flat No:* ${flatNo} | *Type:* ${cfg} | *Carpet:* ${carpet} sq.ft\\n\\n• Agreement Value: ${fmtINR(agVal)}\\n• Stamp Duty (${stampPct}%): ${fmtINR(stamp)}\\n• Registration Charges: ${fmtINR(reg)}\\n• GST (${gstPct}%): ${fmtINR(gst)}\\n• Legal Charges: ${fmtINR(legal)}\\n💰 *TOTAL COST: ${fmtINR(total)}*\\n\\n📌 *Terms:* Booking ₹1,00,000/- | Maintenance ₹50,000/- at possession | TDS 1% applicable above ₹50L | Approved Banks: HDFC, AXIS, ICICI, SBI.\\n📍 Bhoir Colony, Chinchwad, Pune - 411033 | MahaRERA: PR1260002602876\\n📞 Enquiry: 9130109252 / 8975462525`;
  }
  function copyCostSheetText() { navigator.clipboard.writeText(calcCostSheet()).then(() => alert("✅ Cost Sheet copied!")); }
  async function sendCostSheetWhatsApp() {
    const phone = document.getElementById("csCustPhone").value.replace(/\\D/g, "");
    if (phone.length < 10) return alert("Enter valid 10-digit Customer WhatsApp number.");
    await fetch("/api/chats/send", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pwd: crmPwd, phone, name: document.getElementById("csCustName").value || "Client", message: calcCostSheet() }) });
    alert("✅ Official Cost Sheet sent on WhatsApp!");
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
# 7. FULL CUSTOMER INQUIRY FORM & PRINTABLE QR (60-DAY DUP CHECK)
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
    if body.get("notes"):
        notes_parts.append(str(body["notes"]).strip())
    final_notes = " | ".join(notes_parts) or "-"

    await sync_lead_to_sheet({
        "action": "upsert", "name": cust_name, "phone": cust_phone,
        "requirement": body.get("requirement", "2 BHK"), "budget": body.get("budget", "-"),
        "campaign": source_label, "visit_date": body.get("visit_date", now_ist_str()),
        "lead_status": "Site Visit Done", "temperature": "Hot", "notes": final_notes,
    })

    admin_ph = re.sub(r"\D", "", ADMIN_ALERT_PHONE)
    if len(admin_ph) == 10:
        admin_ph = "91" + admin_ph
    if admin_ph:
        dup_banner = f"🚨 *60-DAY DUPLICATE ALERT!* Existing: *{dup_info['prev_source']}*\n\n" if dup_info else ""
        await send_whatsapp_text(admin_ph, f"{dup_banner}📋 *New Site Inquiry:* {cust_name} (+{cust_phone})\n🏠 {body.get('requirement')} | Budget: {body.get('budget', '-')}\n📣 Source: {source_label}\n📝 {final_notes}", sender_role="bot", log_to_crm=False)

    return {"status": "ok", "duplicate": bool(dup_info), "prev_source": dup_info["prev_source"] if dup_info else ""}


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
