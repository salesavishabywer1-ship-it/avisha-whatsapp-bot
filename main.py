import os
import re
import json
import httpx
from datetime import datetime
from fastapi import FastAPI, Request, Query
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

app = FastAPI(title="AVISHA WhatsApp Bot & CRM")

# Environment Variables
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
PHONE_NUMBER_ID = os.getenv("PHONE_NUMBER_ID", "")
VERIFY_TOKEN = os.getenv("VERIFY_TOKEN", "avisha_verify_2026")
GOOGLE_SHEET_WEBHOOK_URL = os.getenv("GOOGLE_SHEET_WEBHOOK_URL", "")
BROCHURE_PDF_URL = os.getenv("BROCHURE_PDF_URL", "")
CRM_PASSWORD = os.getenv("CRM_PASSWORD", "avisha7121")

# In-memory user session store
user_sessions = {}

# Multi-language Content Dictionary
MESSAGES = {
    "en": {
        "ask_bhk": "Welcome to *AVISHA by WER1 Group*, *{name}*! 🙏\n\nWhich flat configuration are you looking for? Please select an option below:",
        "ask_budget": "Great choice (*{req}*), *{name}*! 👍\n\nWhat is your preferred budget range? Please select below:",
        "brochure_sent": "Thank you, *{name}*! 🙏\nYour inquiry for *{req}* (Budget: *{budget}*) has been noted, and we have sent the *AVISHA* E-Brochure above.\n\nWhen would you like to schedule a Site Visit?",
        "btn_weekend": "This Weekend",
        "btn_tomorrow": "Tomorrow",
        "btn_call": "Call Me",
        "confirmed": "✅ Your request has been registered (*{visit_note}*).\n\nOur sales executive will contact you shortly.\n📍 *AVISHA by WER1 Group*",
        "brochure_fallback": "📄 *AVISHA Project E-Brochure:*\n{url}\n\nFeel free to message here anytime for pricing or site visit details.",
        "brochure_pending": "📄 The E-Brochure for *AVISHA by WER1 Group* will be shared on this number shortly. Our sales team will get in touch with you soon."
    },
    "mr": {
        "ask_bhk": "नमस्कार *{name}*! 🙏\n*AVISHA by WER1 Group* मध्ये आपले स्वागत आहे.\n\nआपण कोणत्या फ्लॅट कॉन्फिगरेशनसाठी पाहत आहात? खालीलपैकी एक पर्याय निवडा:",
        "ask_budget": "उत्तम निवड (*{req}*), *{name}*! 👍\n\nआपले बजेट रेंज काय आहे? खालीलपैकी एक पर्याय निवडा:",
        "brochure_sent": "धन्यवाद *{name}*! 🙏\nआपली *{req}* (बजेट: *{budget}*) ची नोंद झाली आहे आणि वर *AVISHA* चे E-Brochure पाठवले आहे.\n\nतुम्हाला साइट व्हिजिट (Site Visit) कधी करायला आवडेल?",
        "btn_weekend": "या वीकेंडला",
        "btn_tomorrow": "उद्या",
        "btn_call": "कॉल करा",
        "confirmed": "✅ आपली नोंद पूर्ण झाली आहे (*{visit_note}*).\n\nआमचे सेल्स एक्झिक्युटिव्ह लवकरच आपल्याशी संपर्क साधतील.\n📍 *AVISHA by WER1 Group*",
        "brochure_fallback": "📄 *AVISHA Project E-Brochure:*\n{url}\n\nकधीही साइट व्हिजिट किंवा किंमतीच्या माहितीसाठी मला येथे मेसेज करा.",
        "brochure_pending": "📄 *AVISHA by WER1 Group* चे E-Brochure लवकरच आपल्या या नंबरवर शेअर केले जाईल. अधिक माहितीसाठी आमची सेल्स टीम आपल्याशी संपर्क साधेल."
    },
    "hi": {
        "ask_bhk": "नमस्ते *{name}*! 🙏\n*AVISHA by WER1 Group* में आपका स्वागत है।\n\nआप किस फ्लैट कॉन्फ़िगरेशन की तलाश में हैं? कृपया नीचे दिए गए विकल्पों में से चुनें:",
        "ask_budget": "बढ़िया विकल्प (*{req}*), *{name}*! 👍\n\nआपका पसंदीदा बजट रेंज क्या है? कृपया नीचे चुनें:",
        "brochure_sent": "धन्यवाद *{name}*! 🙏\nआपकी *{req}* (बजेट: *{budget}*) की जानकारी दर्ज कर ली गई है और ऊपर *AVISHA* का E-Brochure भेज दिया गया है।\n\nआप साइट विज़िट (Site Visit) कब करना चाहेंगे?",
        "btn_weekend": "इस वीकेंड",
        "btn_tomorrow": "कल (Tomorrow)",
        "btn_call": "कॉल करें",
        "confirmed": "✅ आपका अनुरोध दर्ज कर लिया गया है (*{visit_note}*)।\n\nहमारे सेल्स एग्जीक्यूटिव जल्द ही आपसे संपर्क करेंगे।\n📍 *AVISHA by WER1 Group*",
        "brochure_fallback": "📄 *AVISHA Project E-Brochure:*\n{url}\n\nकीमत या साइट विज़िट की जानकारी के लिए कभी भी यहाँ मैसेज करें।",
        "brochure_pending": "📄 *AVISHA by WER1 Group* का E-Brochure जल्द ही आपके इस नंबर पर शेयर किया जाएगा। हमारी सेल्स टीम आपसे जल्द संपर्क करेगी।"
    }
}


# ---------------------------------------------------------
# HELPER FUNCTIONS: WHATSAPP & GOOGLE SHEET SYNC
# ---------------------------------------------------------
async def send_whatsapp_text(to_phone: str, text: str):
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
        "type": "text",
        "text": {"body": text},
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        await client.post(url, headers=headers, json=payload)


async def send_whatsapp_buttons(to_phone: str, body_text: str, buttons: list):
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


async def send_brochure(to_phone: str, lang: str = "en"):
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        return
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json",
    }
    t = MESSAGES.get(lang, MESSAGES["en"])

    if BROCHURE_PDF_URL and BROCHURE_PDF_URL.startswith("http"):
        payload = {
            "messaging_product": "whatsapp",
            "to": to_phone,
            "type": "document",
            "document": {
                "link": BROCHURE_PDF_URL,
                "caption": "AVISHA by WER1 Group - Official E-Brochure & Floor Plans",
                "filename": "AVISHA_Project_Brochure.pdf",
            },
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                await send_whatsapp_text(
                    to_phone,
                    t["brochure_fallback"].format(url=BROCHURE_PDF_URL),
                )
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


# ---------------------------------------------------------
# 1. HEALTH CHECK
# ---------------------------------------------------------
@app.get("/")
async def home():
    return {
        "status": "running",
        "project": "AVISHA by WER1 Group",
        "crm_url": "/crm",
        "meta_webhook": "/meta-leads",
        "whatsapp_webhook": "/webhook",
    }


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

                    await process_bot_conversation(from_phone, profile_name, text_body, button_id)
    except Exception as e:
        print("Webhook Error:", e)

    return JSONResponse(content={"status": "received"}, status_code=200)


async def process_bot_conversation(phone: str, name: str, text: str, button_id: str):
    session = user_sessions.get(
        phone, {"step": "start", "name": name, "req": "-", "budget": "-", "lang": "en"}
    )
    lower_text = text.lower()

    # Step A: Handle Language Selection Button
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

    lang = session.get("lang", "en")
    t = MESSAGES.get(lang, MESSAGES["en"])

    # Step B: Check BHK selection -> Ask Budget Range (3 options)
    if button_id in ["req_2bhk", "req_2_5bhk", "req_3bhk"] or any(
        k in lower_text for k in ["2 bhk", "2bhk", "2.5", "3 bhk", "3bhk"]
    ):
        if "2.5" in lower_text or button_id == "req_2_5bhk":
            req = "2.5 BHK"
        elif "3" in lower_text or button_id == "req_3bhk":
            req = "3 BHK"
        else:
            req = "2 BHK"

        session["req"] = req
        session["step"] = "asked_budget"
        user_sessions[phone] = session

        await sync_lead_to_sheet(
            {
                "action": "upsert",
                "name": session["name"],
                "phone": phone,
                "requirement": req,
                "campaign": "WhatsApp Bot",
                "lead_status": "New Lead",
                "temperature": "Warm",
                "notes": f"Selected {req} ({lang.upper()})",
            }
        )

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

    # Step C: Check Budget selection -> Send Brochure & Ask Site Visit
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

        await sync_lead_to_sheet(
            {
                "action": "upsert",
                "name": session["name"],
                "phone": phone,
                "requirement": session.get("req", "-"),
                "budget": budget,
                "campaign": "WhatsApp Bot",
                "lead_status": "New Lead",
                "temperature": "Hot",
                "notes": f"Config: {session.get('req', '-')} | Budget: {budget} ({lang.upper()})",
            }
        )

        await send_brochure(phone, lang)
        await send_whatsapp_buttons(
            phone,
            t["brochure_sent"].format(name=session["name"], req=session.get("req", "-"), budget=budget),
            [
                {"id": "visit_weekend", "title": t["btn_weekend"]},
                {"id": "visit_tomorrow", "title": t["btn_tomorrow"]},
                {"id": "call_me", "title": t["btn_call"]},
            ],
        )
        return

    # Step D: Check Brochure request
    if "brochure" in lower_text or "pdf" in lower_text or button_id == "get_brochure":
        await sync_lead_to_sheet(
            {
                "action": "upsert",
                "name": session["name"],
                "phone": phone,
                "campaign": "WhatsApp Bot",
                "notes": f"Requested Brochure ({lang.upper()})",
            }
        )
        await send_brochure(phone, lang)
        return

    # Step E: Check Site Visit / Callback response
    if button_id in ["visit_weekend", "visit_tomorrow", "call_me"] or session.get("step") == "asked_visit":
        visit_note = text if text else "Requested Callback"
        is_visit = "visit" in button_id or any(
            k in lower_text for k in ["उद्या", "वीकेंड", "tomorrow", "weekend", "कल", "वीकेंड"]
        )
        status = "Site Visit Scheduled" if is_visit else "Contacted"

        await sync_lead_to_sheet(
            {
                "action": "upsert",
                "name": session["name"],
                "phone": phone,
                "requirement": session.get("req", "-"),
                "budget": session.get("budget", "-"),
                "visit_date": visit_note,
                "lead_status": status,
                "temperature": "Hot",
                "notes": f"Budget: {session.get('budget', '-')} | Reply ({lang.upper()}): {visit_note}",
            }
        )
        session["step"] = "completed"
        user_sessions[phone] = session

        await send_whatsapp_text(
            phone,
            t["confirmed"].format(visit_note=visit_note),
        )
        return

    # Default First Welcome Message: Language Selection Buttons
    session["step"] = "asked_lang"
    session["name"] = name
    user_sessions[phone] = session

    await sync_lead_to_sheet(
        {
            "action": "upsert",
            "name": name,
            "phone": phone,
            "campaign": "WhatsApp Bot",
            "lead_status": "New Lead",
            "temperature": "Warm",
        }
    )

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
    lead_name = "Meta Ad Lead"
    lead_phone = ""
    lead_req = "-"
    lead_budget = "-"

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

    await sync_lead_to_sheet(
        {
            "action": "upsert",
            "name": lead_name,
            "phone": lead_phone,
            "requirement": lead_req,
            "budget": lead_budget,
            "campaign": "Meta Lead Ad",
            "lead_status": "New Lead",
            "temperature": "Warm",
            "notes": f"Lead ID: {leadgen_id}",
        }
    )

    if lead_phone:
        await send_whatsapp_text(
            lead_phone,
            f"Thank you for inquiring about *AVISHA by WER1 Group*, *{lead_name}*! 🙏\n\nWe have shared the project E-Brochure below. Our sales executive will connect with you shortly.",
        )
        await send_brochure(lead_phone, "en")


# ---------------------------------------------------------
# 4. CUSTOM WEB APP CRM API & UI (/crm)
# ---------------------------------------------------------
@app.get("/api/leads")
async def api_get_leads(pwd: str = Query("")):
    if pwd != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    leads = await fetch_leads_from_sheet()
    return {"leads": leads}


@app.post("/api/leads/update")
async def api_update_lead(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)

    res = await sync_lead_to_sheet(
        {
            "action": "update_status",
            "row": body.get("row"),
            "lead_status": body.get("status"),
            "temperature": body.get("temperature"),
            "budget": body.get("budget"),
            "visit_date": body.get("visit_date"),
            "notes": body.get("notes"),
        }
    )
    return res


@app.post("/api/leads/add")
async def api_add_lead(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)

    phone = re.sub(r"\D", "", body.get("phone", ""))
    if len(phone) == 10:
        phone = "91" + phone

    res = await sync_lead_to_sheet(
        {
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
        }
    )
    return res


@app.get("/crm", response_class=HTMLResponse)
async def crm_dashboard():
    html_content = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>AVISHA CRM | Sales & Analytics</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
</head>
<body class="bg-slate-100 text-slate-800 font-sans">

  <!-- Login Screen -->
  <div id="loginBox" class="min-h-screen flex items-center justify-center p-4">
    <div class="bg-white p-6 rounded-2xl shadow-lg w-full max-w-sm">
      <h1 class="text-2xl font-bold text-slate-900">AVISHA CRM</h1>
      <p class="text-sm text-slate-500 mb-4">WER1 Group — Sales Dashboard</p>
      <input id="pwdInput" type="password" placeholder="Enter CRM Password"
        class="w-full border border-slate-300 rounded-lg px-3 py-2 mb-3 focus:outline-none focus:ring-2 focus:ring-amber-500" />
      <button onclick="login()" class="w-full bg-slate-900 text-white font-semibold py-2 rounded-lg hover:bg-slate-800">
        Open CRM
      </button>
      <p id="loginErr" class="text-red-600 text-xs mt-2 hidden">Invalid password. Try again.</p>
    </div>
  </div>

  <!-- Main CRM Dashboard -->
  <div id="crmApp" class="hidden max-w-6xl mx-auto p-4 pb-20">
    <!-- Top Header -->
    <div class="flex flex-wrap items-center justify-between gap-3 bg-gradient-to-r from-slate-900 via-slate-800 to-slate-900 text-white p-5 rounded-2xl shadow-md mb-5">
      <div>
        <h1 class="text-xl font-bold tracking-wide">AVISHA — Sales CRM & Analytics</h1>
        <p class="text-xs text-slate-300">Live Synced with Google Sheets, Meta Ads & WhatsApp Bot</p>
      </div>
      <div class="flex gap-2">
        <button onclick="openAddModal()" class="bg-amber-500 text-slate-950 font-semibold text-sm px-3.5 py-2 rounded-xl hover:bg-amber-400 shadow-sm">
          + Add Lead
        </button>
        <button onclick="loadLeads()" class="bg-slate-700 text-white text-sm px-3.5 py-2 rounded-xl hover:bg-slate-600">
          Refresh
        </button>
      </div>
    </div>

    <!-- Stats Cards -->
    <div class="grid grid-cols-2 sm:grid-cols-5 gap-3 mb-5">
      <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-slate-800">
        <p class="text-xs text-slate-500">Total Leads</p>
        <p id="statTotal" class="text-2xl font-bold">0</p>
      </div>
      <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-rose-500">
        <p class="text-xs text-slate-500">🔥 Hot Leads</p>
        <p id="statHot" class="text-2xl font-bold text-rose-600">0</p>
      </div>
      <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-blue-500">
        <p class="text-xs text-slate-500">New Leads</p>
        <p id="statNew" class="text-2xl font-bold text-blue-600">0</p>
      </div>
      <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-amber-500">
        <p class="text-xs text-slate-500">Site Visits</p>
        <p id="statVisits" class="text-2xl font-bold text-amber-600">0</p>
      </div>
      <div class="bg-white p-3.5 rounded-2xl shadow-sm border-l-4 border-emerald-500 col-span-2 sm:col-span-1">
        <p class="text-xs text-slate-500">Booked</p>
        <p id="statBooked" class="text-2xl font-bold text-emerald-600">0</p>
      </div>
    </div>

    <!-- Round Donut Charts Section -->
    <div class="grid grid-cols-1 md:grid-cols-3 gap-4 mb-5">
      <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center">
        <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">Lead Temperature (Hot / Warm / Cold)</h3>
        <div class="w-44 h-44">
          <canvas id="tempChart"></canvas>
        </div>
      </div>
      <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center">
        <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">Configuration Demand (BHK)</h3>
        <div class="w-44 h-44">
          <canvas id="bhkChart"></canvas>
        </div>
      </div>
      <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col items-center">
        <h3 class="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">Budget Distribution</h3>
        <div class="w-44 h-44">
          <canvas id="budgetChart"></canvas>
        </div>
      </div>
    </div>

    <!-- Filters -->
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
    </div>

    <!-- Leads Container -->
    <div id="leadsList" class="grid grid-cols-1 md:grid-cols-2 gap-3.5"></div>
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
        <input id="mVisit" type="text" placeholder="Visit Date (e.g. 20-Dec-2026)" class="w-full border rounded-xl px-3 py-2" />
        <input id="mNotes" type="text" placeholder="Notes / Remarks" class="w-full border rounded-xl px-3 py-2" />
      </div>
      <div class="flex justify-end gap-2 mt-4">
        <button onclick="closeAddModal()" class="px-4 py-2 text-sm rounded-xl border">Cancel</button>
        <button onclick="saveNewLead()" class="px-4 py-2 text-sm rounded-xl bg-slate-900 text-white font-semibold">Save Lead</button>
      </div>
    </div>
  </div>

<script>
  let crmPwd = localStorage.getItem("avisha_crm_pwd") || "";
  let allLeads = [];
  let charts = {};

  if (crmPwd) {
    verifyAndStart(crmPwd);
  }

  function login() {
    const val = document.getElementById("pwdInput").value.trim();
    verifyAndStart(val);
  }

  function normalizeLead(l) {
    return {
      ...l,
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
      allLeads = (data.leads || []).map(normalizeLead);
      updateStatsAndCharts();
      renderLeads();
    } else {
      document.getElementById("loginErr").classList.remove("hidden");
    }
  }

  async function loadLeads() {
    const res = await fetch(`/api/leads?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status === 200) {
      const data = await res.json();
      allLeads = (data.leads || []).map(normalizeLead);
      updateStatsAndCharts();
      renderLeads();
    }
  }

  function renderDonut(canvasId, labels, values, colors) {
    const ctx = document.getElementById(canvasId).getContext("2d");
    if (charts[canvasId]) charts[canvasId].destroy();
    charts[canvasId] = new Chart(ctx, {
      type: "doughnut",
      data: {
        labels: labels,
        datasets: [{
          data: values,
          backgroundColor: colors,
          borderWidth: 2,
          borderColor: "#ffffff"
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: "62%",
        plugins: {
          legend: {
            position: "bottom",
            labels: { boxWidth: 10, font: { size: 10 } }
          }
        }
      }
    });
  }

  function updateStatsAndCharts() {
    document.getElementById("statTotal").innerText = allLeads.length;
    document.getElementById("statHot").innerText = allLeads.filter(l => l.temperature === "Hot").length;
    document.getElementById("statNew").innerText = allLeads.filter(l => l.status === "New Lead").length;
    document.getElementById("statVisits").innerText = allLeads.filter(l => (l.status || "").includes("Site Visit")).length;
    document.getElementById("statBooked").innerText = allLeads.filter(l => l.status === "Booked").length;

    // 1. Temperature Chart
    const hotCnt = allLeads.filter(l => l.temperature === "Hot").length;
    const warmCnt = allLeads.filter(l => l.temperature === "Warm").length;
    const coldCnt = allLeads.filter(l => l.temperature === "Cold").length;
    renderDonut("tempChart", ["Hot", "Warm", "Cold"], [hotCnt, warmCnt, coldCnt], ["#f43f5e", "#f59e0b", "#38bdf8"]);

    // 2. BHK Chart
    const b2 = allLeads.filter(l => (l.requirement || "").includes("2 BHK") && !(l.requirement || "").includes("2.5")).length;
    const b25 = allLeads.filter(l => (l.requirement || "").includes("2.5")).length;
    const b3 = allLeads.filter(l => (l.requirement || "").includes("3 BHK")).length;
    renderDonut("bhkChart", ["2 BHK", "2.5 BHK", "3 BHK"], [b2, b25, b3], ["#6366f1", "#10b981", "#f97316"]);

    // 3. Budget Chart
    const bud1 = allLeads.filter(l => (l.budget || "").includes("70")).length;
    const bud2 = allLeads.filter(l => (l.budget || "").includes("80L - 1")).length;
    const bud3 = allLeads.filter(l => (l.budget || "").includes("1.20")).length;
    renderDonut("budgetChart", ["70L-80L", "80L-1Cr", "1Cr-1.20Cr"], [bud1, bud2, bud3], ["#14b8a6", "#8b5cf6", "#ec4899"]);
  }

  function getTempBadge(temp) {
    if (temp === "Hot") return "bg-rose-100 text-rose-700 border-rose-200";
    if (temp === "Cold") return "bg-sky-100 text-sky-700 border-sky-200";
    return "bg-amber-100 text-amber-700 border-amber-200";
  }

  function renderLeads() {
    const q = document.getElementById("searchInput").value.toLowerCase();
    const tp = document.getElementById("tempFilter").value;
    const st = document.getElementById("statusFilter").value;
    const rq = document.getElementById("reqFilter").value;
    const bg = document.getElementById("budgetFilter").value;

    const filtered = allLeads.filter(l => {
      const matchText = (l.name || "").toLowerCase().includes(q) || (l.phone || "").includes(q);
      const matchTp = tp === "ALL" || l.temperature === tp;
      const matchSt = st === "ALL" || l.status === st;
      const matchRq = rq === "ALL" || (l.requirement || "").includes(rq);
      const matchBg = bg === "ALL" || (l.budget || "").includes(bg);
      return matchText && matchTp && matchSt && matchRq && matchBg;
    });

    const container = document.getElementById("leadsList");
    if (!filtered.length) {
      container.innerHTML = `<div class="col-span-2 text-center py-8 text-slate-400">No leads found.</div>`;
      return;
    }

    const statuses = ["New Lead", "Contacted", "Site Visit Scheduled", "Site Visit Done", "Booked", "Not Interested"];
    const temps = ["Hot", "Warm", "Cold"];
    const budgets = ["-", "70L - 80L", "80L - 1 Cr", "1 Cr - 1.20 Cr"];

    container.innerHTML = filtered.map(l => {
      const cleanPhone = (l.phone || "").replace(/\\D/g, "");
      const waMsg = encodeURIComponent(`Hello ${l.name}, reaching out from AVISHA by WER1 Group.`);
      const statusOpts = statuses.map(s => `<option value="${s}" ${l.status === s ? "selected" : ""}>${s}</option>`).join("");
      const tempOpts = temps.map(t => `<option value="${t}" ${l.temperature === t ? "selected" : ""}>${t === "Hot" ? "🔥 Hot" : t === "Cold" ? "❄️ Cold" : "🌤️ Warm"}</option>`).join("");
      const budgetOpts = budgets.map(b => `<option value="${b}" ${l.budget === b ? "selected" : ""}>${b === "-" ? "Budget: -" : b}</option>`).join("");

      return `
        <div class="bg-white p-4 rounded-2xl shadow-sm border border-slate-200 flex flex-col justify-between gap-3">
          <div>
            <div class="flex justify-between items-start gap-2">
              <div>
                <span class="text-[11px] font-semibold uppercase px-2 py-0.5 rounded bg-slate-100 text-slate-600">#${l.row || ""} • ${l.source}</span>
                <h3 class="text-base font-bold text-slate-900 mt-1">${l.name || "Lead"}</h3>
                <p class="text-xs text-slate-500">+${cleanPhone} • ${l.date || ""}</p>
              </div>
              <div class="flex flex-col items-end gap-1">
                <span class="text-xs font-bold px-2.5 py-0.5 rounded-lg bg-indigo-50 text-indigo-700 border border-indigo-100">${l.requirement || "-"}</span>
                <span class="text-xs font-bold px-2.5 py-0.5 rounded-lg bg-emerald-50 text-emerald-700 border border-emerald-100">💰 ${l.budget}</span>
              </div>
            </div>

            <div class="mt-2 text-xs text-slate-600 space-y-1">
              <p><strong>Visit Date:</strong> ${l.visit_date || "-"}</p>
              <p><strong>Notes:</strong> ${l.notes || "-"}</p>
            </div>
          </div>

          <div class="pt-2.5 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2">
            <div class="flex gap-1.5">
              <a href="tel:+${cleanPhone}" class="bg-slate-900 text-white text-xs font-semibold px-3 py-1.5 rounded-lg">Call</a>
              <a href="https://wa.me/${cleanPhone}?text=${waMsg}" target="_blank" class="bg-emerald-600 text-white text-xs font-semibold px-3 py-1.5 rounded-lg">WhatsApp</a>
            </div>
            <div class="flex flex-wrap gap-1.5">
              <select onchange="updateLeadField(${l.row}, 'temperature', this.value)" class="border rounded-lg px-2 py-1 text-xs font-semibold ${getTempBadge(l.temperature)}">
                ${tempOpts}
              </select>
              <select onchange="updateLeadField(${l.row}, 'budget', this.value)" class="border border-slate-300 rounded-lg px-2 py-1 text-xs font-medium bg-slate-50">
                ${budgetOpts}
              </select>
              <select onchange="updateLeadField(${l.row}, 'status', this.value)" class="border border-slate-300 rounded-lg px-2 py-1 text-xs font-medium bg-slate-50">
                ${statusOpts}
              </select>
            </div>
          </div>
        </div>
      `;
    }).join("");
  }

  async function updateLeadField(row, field, value) {
    const item = allLeads.find(x => x.row === row);
    if (!item) return;
    item[field] = value;

    await fetch("/api/leads/update", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        pwd: crmPwd,
        row: row,
        status: item.status,
        temperature: item.temperature,
        budget: item.budget
      })
    });
    updateStatsAndCharts();
    renderLeads();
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
    await fetch("/api/leads/add", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload)
    });
    closeAddModal();
    loadLeads();
  }
</script>
</body>
</html>"""
    return HTMLResponse(content=html_content)
