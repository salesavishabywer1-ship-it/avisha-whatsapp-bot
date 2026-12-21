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
