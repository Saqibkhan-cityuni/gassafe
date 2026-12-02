"""
AI certificate reader.

Give it a gas safety certificate (PDF or photo) and it returns the address,
postcode, inspection date, expiry date, engineer and Gas Safe number.

  * With ANTHROPIC_API_KEY set, the file is sent to Claude, which reads
    scanned and photographed certificates as well as digital ones.
  * Without a key, it falls back to pulling text out of the PDF and using
    regular expressions. Fine for typed PDFs, useless for photos.

Anything the reader isn't sure about is flagged `needs_review`.
"""
from __future__ import annotations

import base64
import json
import logging
import mimetypes
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta

from django.conf import settings

from ..utils import add_months, normalise_postcode

log = logging.getLogger("core.extractor")

POSTCODE_RE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})\b", re.I)
DATE_RE = r"(\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{4}-\d{2}-\d{2})"
GAS_SAFE_RE = re.compile(r"gas\s*safe\s*(?:reg(?:istration|istered)?\.?\s*)?(?:no\.?|number|id)?\s*[:#]?\s*(\d{6,7})", re.I)


@dataclass
class Extracted:
    cert_type: str = "gas"
    address_line1: str = ""
    postcode: str = ""
    issue_date: date | None = None
    expiry_date: date | None = None
    engineer_name: str = ""
    gas_safe_number: str = ""
    confidence: float = 0.0
    method: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def needs_review(self):
        return self.confidence < 0.8 or not self.expiry_date or not self.postcode

    def as_dict(self):
        d = asdict(self)
        d["issue_date"] = self.issue_date.isoformat() if self.issue_date else None
        d["expiry_date"] = self.expiry_date.isoformat() if self.expiry_date else None
        return d


def parse_date(text: str | None) -> date | None:
    if not text:
        return None
    text = text.strip().replace(".", "/")
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%d-%m-%y",
                "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def extract(file_bytes: bytes, filename: str) -> Extracted:
    mime = mimetypes.guess_type(filename)[0] or "application/pdf"
    if settings.ANTHROPIC_API_KEY:
        try:
            return _extract_with_claude(file_bytes, mime)
        except Exception as exc:  # never let the AI failing block an upload
            log.warning("Claude extraction failed, using fallback: %s", exc)
    if mime == "application/pdf":
        return _extract_with_regex(_pdf_text(file_bytes))
    return Extracted(method="none", warnings=["Photo uploads need ANTHROPIC_API_KEY set."])


# ---------------------------------------------------------------- Claude

PROMPT = """You are reading a UK landlord compliance certificate.
Return ONLY a JSON object with these keys:
  cert_type: "gas" | "eicr" | "epc"
  address_line1: first line of the inspected property's address (NOT the landlord's or engineer's address)
  postcode: the inspected property's postcode
  issue_date: date of inspection, YYYY-MM-DD
  expiry_date: date the next check is due / certificate expires, YYYY-MM-DD, or null if not printed
  engineer_name: name of the engineer or company
  gas_safe_number: Gas Safe registration number, digits only, or ""
  confidence: 0 to 1, how sure you are of the dates and address
  warnings: list of short strings for anything unclear
"""


def _extract_with_claude(file_bytes: bytes, mime: str) -> Extracted:
    import anthropic

    client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
    data = base64.standard_b64encode(file_bytes).decode()
    block = (
        {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}}
        if mime == "application/pdf"
        else {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
    )
    msg = client.messages.create(
        model=settings.ANTHROPIC_MODEL,
        max_tokens=600,
        messages=[{"role": "user", "content": [block, {"type": "text", "text": PROMPT}]}],
    )
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"No JSON in model reply: {text[:200]}")
    d = json.loads(m.group(0))
    out = Extracted(
        cert_type=d.get("cert_type") or "gas",
        address_line1=d.get("address_line1") or "",
        postcode=normalise_postcode(d.get("postcode") or ""),
        issue_date=parse_date(d.get("issue_date")),
        expiry_date=parse_date(d.get("expiry_date")),
        engineer_name=d.get("engineer_name") or "",
        gas_safe_number=re.sub(r"\D", "", d.get("gas_safe_number") or ""),
        confidence=float(d.get("confidence") or 0.5),
        method="claude",
        warnings=list(d.get("warnings") or []),
    )
    _fill_missing_expiry(out)
    return out


# ---------------------------------------------------------------- fallback

def _pdf_text(file_bytes: bytes) -> str:
    import io

    import pdfplumber

    with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
        return "\n".join((page.extract_text() or "") for page in pdf.pages[:4])


def _find_date_after(text: str, labels: list[str]) -> date | None:
    for label in labels:
        m = re.search(label + r"[^\n\d]{0,40}" + DATE_RE, text, re.I)
        if m:
            d = parse_date(m.group(1))
            if d:
                return d
    return None


def _extract_with_regex(text: str) -> Extracted:
    out = Extracted(method="regex")
    if not text.strip():
        out.warnings.append("No text in PDF – probably a scan. Set ANTHROPIC_API_KEY to read scans.")
        return out

    low = text.lower()
    if "electrical installation condition" in low or "eicr" in low:
        out.cert_type = "eicr"
    elif "energy performance" in low:
        out.cert_type = "epc"

    out.expiry_date = _find_date_after(
        text, [r"next\s+(?:safety\s+)?(?:check|inspection)\s+due", r"expiry\s+date", r"expires",
               r"valid\s+until", r"due\s+(?:date|by)"])
    out.issue_date = _find_date_after(
        text, [r"date\s+of\s+(?:inspection|check|issue)", r"inspection\s+date", r"issue\s+date",
               r"date\s+issued"])

    # Prefer the postcode on the line after "installation address"/"property address"
    m = re.search(r"(?:installation|property|site)\s+address[:\s]*\n?(.{0,160})", text, re.I | re.S)
    scope = m.group(1) if m else text
    pcm = POSTCODE_RE.search(scope) or POSTCODE_RE.search(text)
    if pcm:
        out.postcode = normalise_postcode(pcm.group(1) + pcm.group(2))
    if m:
        first = m.group(1).strip().splitlines()[0] if m.group(1).strip() else ""
        out.address_line1 = first.split(",")[0].strip()[:200]

    gs = GAS_SAFE_RE.search(text)
    if gs:
        out.gas_safe_number = gs.group(1)
    em = re.search(r"engineer(?:'s)?\s+name[:\s]+([A-Za-z .'-]{3,60})", text, re.I)
    if em:
        out.engineer_name = em.group(1).strip()

    _fill_missing_expiry(out)
    score = 0.3
    score += 0.35 if out.expiry_date else 0
    score += 0.2 if out.postcode else 0
    score += 0.15 if out.address_line1 else 0
    out.confidence = round(min(score, 0.95), 2)
    return out


def _fill_missing_expiry(out: Extracted):
    if not out.expiry_date and out.issue_date:
        months = {"gas": 12, "eicr": 60, "epc": 120}.get(out.cert_type, 12)
        out.expiry_date = add_months(out.issue_date, months)
        out.warnings.append("Expiry not printed – worked out from inspection date.")
        out.confidence = min(out.confidence, 0.75)
    if out.expiry_date and out.issue_date and out.expiry_date < out.issue_date:
        out.warnings.append("Expiry is before inspection date – check this certificate.")
        out.confidence = min(out.confidence, 0.4)
