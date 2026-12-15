import hashlib
import hmac
import os
import re
from collections import defaultdict, deque
from pathlib import Path
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from google import genai
from google.genai import types
import httpx

load_dotenv()
app = FastAPI()

WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
PHONE_NUMBER_ID = os.getenv("PHONE_NUMBER_ID", "")
APP_SECRET = os.getenv("APP_SECRET", "")
VERIFY_TOKEN = os.getenv("VERIFY_TOKEN", "avisha_bot_2026")
BROCHURE_URL = os.getenv("BROCHURE_URL", "")
GOOGLE_SHEET_URL = os.getenv("GOOGLE_SHEET_WEBHOOK_URL", "")
GRAPH_URL = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"

gemini_client = genai.Client()

CONTEXT_FILE = Path(__file__).parent / "project_info.md"
PROJECT_CONTEXT = CONTEXT_FILE.read_text(encoding="utf-8") if CONTEXT_FILE.exists() else (
    "You are a helpful sales assistant for AVISHA (WER1 Group / Shreenath Bhavana Developers), Chinchwad, Pune."
)

PROCESSED_IDS: deque[str] = deque(maxlen=1000)
USER_STATE: dict[str, dict] = defaultdict(dict)
USER_HISTORY: dict[str, deque[types.Content]] = defaultdict(lambda: deque(maxlen=6))

MARATHI_KEYWORDS = {
    "marathi", "namaskar", "mahiti", "kimmat", "bhav", "kitti", "kiti",
    "kuthe", "kuthay", "pahije", "sang", "sanga", "bol", "bola", "flat",
    "bhet", "kadhi", "sakali", "sandhyakali", "udya", "aaj", "ravivar", "shanivar"
}


def detect_marathi(text: str) -> bool:
    if re.search(r"[\u0900-\u097F]", text):
        return True
    words = set(re.findall(r"[a-zA-Z]+", text.lower()))
    return bool(words & MARATHI_KEYWORDS)


def verify_signature(raw_body: bytes, signature: str | None) -> bool:
    if not signature or not signature.startswith("sha256="):
        return False
    expected = hmac.new(APP_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.removeprefix("sha256="))


async def send_wa(payload: dict) -> None:
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(GRAPH_URL, headers=headers, json=payload)
        if res.status_code >= 400:
            print("Meta Error:", res.text)


async def send_text(to: str, body: str) -> None:
    await send_wa({"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": body[:4000]}})


async def send_brochure(to: str, is_mr: bool = False, filename: str = "Avisha_WER1_Group_Brochure.pdf") -> None:
    caption = (
        "📄 *AVISHA – WER1 Group* अधिकृत प्रोजेक्ट ब्रोशर (2, 2.5 आणि 3 BHK घरे, चिंचवड)."
        if is_mr else
        "📄 *AVISHA – WER1 Group* Official Project Brochure (2, 2.5 & 3 BHK Residences, Chinchwad)."
    )
    await send_wa({
        "messaging_product": "whatsapp",
        "to": to,
        "type": "document",
        "document": {
            "link": BROCHURE_URL,
            "filename": filename,
            "caption": caption,
        }
    })


async def send_buttons(to: str, body_text: str, buttons: list[tuple[str, str]]) -> None:
    await send_wa({
        "messaging_product": "whatsapp",
        "to": to,
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": body_text},
            "action": {
                "buttons": [
                    {"type": "reply", "reply": {"id": btn_id, "title": title[:20]}}
                    for btn_id, title in buttons[:3]
                ]
            }
        }
    })


async def save_lead_to_sheet(
    phone: str,
    name: str = "WhatsApp Lead",
    requirement: str = "-",
    visit_date: str = "-",
    lead_status: str = "New Lead",
    temperature: str = "Warm",
    notes: str = "",
) -> None:
    if not GOOGLE_SHEET_URL:
        return
    payload = {
        "phone": phone,
        "name": name,
        "requirement": requirement,
        "visit_date": visit_date,
        "lead_status": lead_status,
        "temperature": temperature,
        "notes": notes,
    }
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            await client.post(GOOGLE_SHEET_URL, json=payload)
    except Exception as exc:
        print(f"Google Sheet Sync Error: {exc}")


async def ask_gemini_smart(sender: str, question: str, is_mr: bool) -> tuple[str, bool]:
    history = USER_HISTORY[sender]
    history.append(types.Content(role="user", parts=[types.Part.from_text(text=question)]))

    lang_instruction = (
        "Reply in polite, clear Marathi (Devanagari script if the user used Devanagari, or natural Marathi)."
        if is_mr else
        "Reply in professional, polite English by default. Switch to Marathi ONLY if the user's message is clearly in Marathi."
    )

    system_rules = f"""
    {PROJECT_CONTEXT}

    Rules:
1. {lang_instruction}
2. Keep replies concise (3-4 lines max) and use WhatsApp *bold* formatting. Never use # headings.
3. Answer ONLY using the project details provided above.
4. If asked about exact flat pricing/cost sheet, final discount, negotiation, custom payment plans, or anything NOT listed above, reply politely that our Senior Sales Manager will share the best deal and exact cost sheet, and append [HANDOFF] at the very end.
    """

    try:
        res = await gemini_client.aio.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=list(history),
            config=types.GenerateContentConfig(
                system_instruction=system_rules,
                temperature=0.2,
                max_output_tokens=300,
            ),
        )
        raw_reply = (res.text or "").strip()
        needs_handoff = "[HANDOFF]" in raw_reply
        clean_reply = raw_reply.replace("[HANDOFF]", "").strip()

        history.append(types.Content(role="model", parts=[types.Part.from_text(text=clean_reply)]))
        return clean_reply, needs_handoff
    except Exception:
        fallback = (
            "याबाबत आमचे सेल्स एक्झिक्युटिव्ह (7350004455 / 8975462525) तुम्हाला लवकरच सविस्तर माहिती देतील."
            if is_mr else
            "Our Sales Executive (7350004455 / 8975462525) will connect with you shortly with complete details."
        )
        return fallback, True


async def handle_message(msg: dict, profile_name: str) -> None:
    msg_id = msg.get("id", "")
    if msg_id in PROCESSED_IDS:
        return
    PROCESSED_IDS.append(msg_id)

    sender = msg.get("from")
    if not sender:
        return

    msg_type = msg.get("type")
    state = USER_STATE[sender]

    if msg_type == "text":
        text = msg["text"]["body"].strip()
        lower = text.lower()

        if detect_marathi(text):
            state["lang"] = "mr"
        elif "lang" not in state:
            state["lang"] = "en"

        is_mr = state.get("lang") == "mr"

        if lower in {"hi", "hello", "menu", "start", "info", "namaste", "namaskar", "brochure", "नमस्कार", "माहिती"}:
            saved_lang = "mr" if detect_marathi(text) else "en"
            state.clear()
            state["lang"] = saved_lang
            USER_HISTORY[sender].clear()
            is_mr = saved_lang == "mr"

            if is_mr:
                await send_buttons(
                    sender,
                    "नमस्कार! 🙏 *AVISHA – WER1 Group* (भोईर कॉलनी, चिंचवड) मध्ये आपले स्वागत आहे.\n\n"
                    "आपण कोणती कॉन्फिगरेशन पाहत आहात? (तुम्ही मराठी किंवा इंग्लिशमध्ये काहीही विचारू शकता)",
                    [
                        ("req_2bhk", "2 BHK (619/640)"),
                        ("req_25bhk", "2.5 BHK (805)"),
                        ("req_3bhk", "3 BHK (983)"),
                    ],
                )
            else:
                await send_buttons(
                    sender,
                    "Welcome! 🙏 Thank you for connecting with *AVISHA – WER1 Group* (Bhoir Colony, Chinchwad).\n\n"
                    "Which configuration are you looking for? (Feel free to ask any questions in English or Marathi)",
                    [
                        ("req_2bhk", "2 BHK (619/640)"),
                        ("req_25bhk", "2.5 BHK (805)"),
                        ("req_3bhk", "3 BHK (983)"),
                    ],
                )
        elif state.get("step") == "awaiting_visit_date":
            state["visit_date"] = text
            state["step"] = "done"
            await save_lead_to_sheet(
                phone=sender,
                name=profile_name,
                requirement=state.get("req", "-"),
                visit_date=text,
                lead_status="Interested",
                temperature="Hot",
                notes="Site Visit Booked via WhatsApp Bot",
            )
            if is_mr:
                await send_text(
                    sender,
                    f"✅ *साइट व्हिजिट कन्फर्म झाली आहे!*\n"
                    f"• प्रोजेक्ट: *AVISHA – WER1 Group (चिंचवड)*\n"
                    f"• कॉन्फिगरेशन: *{state.get('req', 'Residence')}*\n"
                    f"• निवडलेली वेळ: *{text}*\n"
                    f"• लोकेशन पिन: https://maps.app.goo.gl/Q247Rur1a5rikeUA6\n\n"
                    f"आमचे सेल्स एक्झिक्युटिव्ह (7350004455 / 8975462525) तुम्हाला लवकरच कॉल करतील. अजून काही प्रश्न असल्यास नक्की विचारा!"
                )
            else:
                await send_text(
                    sender,
                    f"✅ *Site Visit Confirmed!*\n"
                    f"• Project: *AVISHA – WER1 Group (Chinchwad)*\n"
                    f"• Configuration: *{state.get('req', 'Residence')}*\n"
                    f"• Preferred Slot: *{text}*\n"
                    f"• Location Pin: https://maps.app.goo.gl/Q247Rur1a5rikeUA6\n\n"
                    f"Our Sales Executive (7350004455 / 8975462525) will call you shortly to coordinate. Please feel free to ask if you have any other questions!"
                )
        else:
            reply, needs_handoff = await ask_gemini_smart(sender, text, is_mr)
            if needs_handoff:
                btns = (
                    [("talk_sales", "कॉल बॅक विनंती"), ("book_visit", "साइट व्हिजिट बुक करा")]
                    if is_mr else
                    [("talk_sales", "Request Call Back"), ("book_visit", "Book Site Visit")]
                )
                await send_buttons(sender, reply, btns)
            else:
                await send_text(sender, reply)

    elif msg_type == "interactive":
        btn_id = msg.get("interactive", {}).get("button_reply", {}).get("id", "")
        is_mr = state.get("lang") == "mr"

        if btn_id.startswith("req_"):
            choice = {
                "req_2bhk": "2 BHK (619 / 640 sq.ft)",
                "req_25bhk": "2.5 BHK (805 sq.ft)",
                "req_3bhk": "3 BHK (983 sq.ft)",
            }[btn_id]
            state["req"] = choice
            await save_lead_to_sheet(
                phone=sender,
                name=profile_name,
                requirement=choice,
                lead_status="New Lead",
                temperature="Warm",
                notes="Brochure Requested via WhatsApp Bot",
            )
            if is_mr:
                await send_text(sender, f"उत्तम! *{choice}* साठी अधिकृत ब्रोशर पाठवत आहोत...")
                if BROCHURE_URL:
                    await send_brochure(sender, is_mr=True)
                await send_buttons(
                    sender,
                    "ब्रोशर पाहिल्यानंतर तुम्हाला साइट व्हिजिट बुक करायची आहे का?",
                    [
                        ("book_visit", "साइट व्हिजिट बुक करा"),
                        ("ask_location", "लोकेशन आणि RERA"),
                        ("talk_sales", "कॉस्ट शीट / कॉल"),
                    ],
                )
            else:
                await send_text(sender, f"Great choice! Sharing the official brochure for *{choice}*...")
                if BROCHURE_URL:
                    await send_brochure(sender, is_mr=False)
                await send_buttons(
                    sender,
                    "After reviewing the brochure, would you like to schedule a site visit?",
                    [
                        ("book_visit", "Book Site Visit"),
                        ("ask_location", "Location & RERA"),
                        ("talk_sales", "Cost Sheet / Call"),
                    ],
                )
        elif btn_id == "book_visit":
            state["step"] = "awaiting_visit_date"
            prompt_msg = (
                "📅 कृपया तुमची सोयीस्कर *तारीख आणि वेळ* रिप्लाय करा (उदा. *रविवार सकाळी ११ वाजता*):"
                if is_mr else
                "📅 Please reply with your preferred *Date and Time* for the site visit (e.g., *Sunday at 11:00 AM*):"
            )
            await send_text(sender, prompt_msg)
        elif btn_id == "ask_location":
            query = (
                "Avisha प्रोजेक्टचे अचूक लोकेशन, कनेक्टिव्हिटी आणि MahaRERA तपशील सांगा."
                if is_mr else
                "Share exact location, connectivity, and MahaRERA details of Avisha."
            )
            reply, _ = await ask_gemini_smart(sender, query, is_mr)
            await send_text(sender, reply)
        elif btn_id == "talk_sales":
            await save_lead_to_sheet(
                phone=sender,
                name=profile_name,
                requirement=state.get("req", "-"),
                lead_status="Interested",
                temperature="Hot",
                notes="Requested Cost Sheet / Sales Callback via WhatsApp Bot",
            )
            if is_mr:
                await send_text(
                    sender,
                    "📞 *कॉलबॅक विनंती नोंदवली गेली आहे!*\n"
                    "आमचे सीनियर सेल्स एक्झिक्युटिव्ह तुमच्या नंबरवर लवकरच संपर्क साधतील.\n"
                    "डायरेक्ट सेल्स चौकशी: *7350004455* / *8975462525*"
                )
            else:
                await send_text(
                    sender,
                    "📞 *Callback Request Registered!*\n"
                    "Our Senior Sales Executive will reach out to you shortly with the cost sheet and details.\n"
                    "Direct Sales Enquiry: *7350004455* / *8975462525*"
                )


@app.get("/")
async def health_check():
    return {"status": "running", "project": "AVISHA WhatsApp Bot"}


@app.get("/webhook")
async def verify_webhook(
    hub_mode: str = Query(default="", alias="hub.mode"),
    hub_verify_token: str = Query(default="", alias="hub.verify_token"),
    hub_challenge: str = Query(default="", alias="hub.challenge"),
):
    if hub_mode == "subscribe" and hmac.compare_digest(hub_verify_token, VERIFY_TOKEN):
        return PlainTextResponse(content=hub_challenge, status_code=200)
    raise HTTPException(status_code=403, detail="Invalid token")


@app.post("/webhook")
async def webhook(request: Request, background_tasks: BackgroundTasks):
    raw = await request.body()
    if not verify_signature(raw, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(status_code=401, detail="Invalid signature")

    data = await request.json()
    for entry in data.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            contacts = value.get("contacts", [])
            profile_name = contacts[0].get("profile", {}).get("name", "WhatsApp Lead") if contacts else "WhatsApp Lead"

            for msg in value.get("messages", []):
                background_tasks.add_task(handle_message, msg, profile_name)
    return {"status": "ok"}
