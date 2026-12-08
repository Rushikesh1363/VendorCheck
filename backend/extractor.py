from __future__ import annotations

import io
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Optional

import pdfplumber
from dotenv import load_dotenv

from backend.schemas import (
    BankDocExtraction,
    ComplianceDocExtraction,
    DocumentClassificationResult,
    ExtractionResult,
    ForeignTaxPolicyResult,
    TaxDocExtraction,
    VendorFormInput,
)

# Load .env from project root if present
load_dotenv(override=True)

logger = logging.getLogger(__name__)

GEMINI_MODEL = (os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()

# Characters considered valid alphanumeric / standard punctuation for digital text sanity check
_SANITY_CHAR_RE = re.compile(r"[A-Za-z0-9.,:/\-()&@#%₹$£€+'\"_;\[\]!?*+=<>|~`]")


@dataclass
class PdfGatekeeperInfo:
    readable: bool
    page_count: int
    text: str
    is_digital: bool
    min_non_ws_per_page: int
    max_raster_ratio: float
    min_sanity_ratio: float
    reason: str


def _get_gemini_client():
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        return None
    try:
        from google import genai
        from google.genai import types

        return genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=30_000),
        )
    except Exception as exc:
        logger.exception("Failed to initialize google-genai Client: %s", exc)
        return None


def inspect_pdf_gatekeeper(pdf_bytes: bytes) -> PdfGatekeeperInfo:
    """
    Inspect a PDF via pdfplumber using io.BytesIO(pdf_bytes) to determine whether
    it qualifies as clean born-digital text (Route A) or requires multimodal vision (Route B).

    A PDF is digital iff EVERY page has:
      - >= 60 non-whitespace characters
      - real `page.chars` text objects AND no single raster image covering >80% of page area
      - >= 0.75 alphanumeric/punctuation sanity ratio
    """
    if not pdf_bytes or len(pdf_bytes) < 64:
        return PdfGatekeeperInfo(
            readable=False,
            page_count=0,
            text="",
            is_digital=False,
            min_non_ws_per_page=0,
            max_raster_ratio=0.0,
            min_sanity_ratio=0.0,
            reason="Empty or too-small PDF payload (<64 bytes).",
        )

    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            page_count = len(pdf.pages)
            if page_count == 0:
                return PdfGatekeeperInfo(
                    readable=False,
                    page_count=0,
                    text="",
                    is_digital=False,
                    min_non_ws_per_page=0,
                    max_raster_ratio=0.0,
                    min_sanity_ratio=0.0,
                    reason="PDF contains 0 pages.",
                )

            texts: list[str] = []
            all_pages_digital = True
            min_non_ws = 10**9
            max_raster = 0.0
            min_sanity = 1.0
            reasons: list[str] = []

            for idx, page in enumerate(pdf.pages, start=1):
                page_text = page.extract_text() or ""
                texts.append(page_text)

                non_ws = re.sub(r"\s+", "", page_text)
                non_ws_len = len(non_ws)
                min_non_ws = min(min_non_ws, non_ws_len)

                has_chars = len(getattr(page, "chars", None) or []) > 0

                page_w = float(getattr(page, "width", 0) or 0)
                page_h = float(getattr(page, "height", 0) or 0)
                page_area = page_w * page_h
                page_raster_ratio = 0.0
                if page_area > 0:
                    for img in getattr(page, "images", None) or []:
                        iw = float(img.get("width", 0) or 0)
                        ih = float(img.get("height", 0) or 0)
                        if iw <= 0 and "x1" in img and "x0" in img:
                            iw = abs(float(img["x1"]) - float(img["x0"]))
                        if ih <= 0 and "bottom" in img and "top" in img:
                            ih = abs(float(img["bottom"]) - float(img["top"]))
                        ratio = min(1.0, (iw * ih) / page_area)
                        if ratio > page_raster_ratio:
                            page_raster_ratio = ratio
                max_raster = max(max_raster, page_raster_ratio)

                if non_ws_len > 0:
                    sane_count = len(_SANITY_CHAR_RE.findall(non_ws))
                    sanity_ratio = sane_count / non_ws_len
                else:
                    sanity_ratio = 0.0
                min_sanity = min(min_sanity, sanity_ratio)

                if non_ws_len < 60:
                    all_pages_digital = False
                    reasons.append(f"p{idx}: only {non_ws_len} non-ws chars (<60)")
                if not has_chars:
                    all_pages_digital = False
                    reasons.append(f"p{idx}: no pdfplumber text chars")
                if page_raster_ratio > 0.80:
                    all_pages_digital = False
                    reasons.append(f"p{idx}: full-page raster image ({page_raster_ratio:.0%} > 80%)")
                if sanity_ratio < 0.75:
                    all_pages_digital = False
                    reasons.append(f"p{idx}: low text sanity ratio ({sanity_ratio:.2f} < 0.75)")

            combined = "\n".join(texts).strip()
            return PdfGatekeeperInfo(
                readable=True,
                page_count=page_count,
                text=combined,
                is_digital=all_pages_digital,
                min_non_ws_per_page=0 if min_non_ws == 10**9 else min_non_ws,
                max_raster_ratio=round(max_raster, 3),
                min_sanity_ratio=round(min_sanity, 3),
                reason="Clean born-digital PDF" if all_pages_digital else "; ".join(reasons),
            )
    except Exception as exc:
        logger.warning("pdfplumber failed to parse PDF (%s); will route to multimodal if non-empty.", exc)
        # Keep readable=False for pdfplumber, but non-empty PDFs can still be tried via Route B multimodal
        return PdfGatekeeperInfo(
            readable=False,
            page_count=0,
            text="",
            is_digital=False,
            min_non_ws_per_page=0,
            max_raster_ratio=0.0,
            min_sanity_ratio=0.0,
            reason=f"pdfplumber parse error: {exc}",
        )


def inspect_and_read_pdf(pdf_bytes: bytes) -> tuple[bool, int, str]:
    """Backward-compatible wrapper returning (readable, page_count, text)."""
    info = inspect_pdf_gatekeeper(pdf_bytes)
    return info.readable, info.page_count, info.text


def _build_packet_prompt(
    form: VendorFormInput,
    present_slots: list[str],
    filenames: dict[str, str],
    route: str,
    extracted_texts: Optional[dict[str, str]] = None,
) -> str:
    form_summary = json.dumps(
        {
            "legal_entity_name": form.legal_entity_name,
            "dba_trade_name": form.dba_trade_name,
            "entity_constitution": form.entity_constitution,
            "country_code": form.country_code,
            "billing_state": form.billing_state,
            "tax_id": form.tax_id,
            "secondary_tax_id": form.secondary_tax_id,
            "bank_account_holder": form.bank_account_holder,
            "account_number": form.account_number,
            "account_type": form.account_type,
            "routing_code": form.routing_code,
        },
        indent=2,
    )

    slot_list_desc = "\n".join(
        f"- {slot}: filename='{filenames.get(slot, '')}'" for slot in present_slots
    )

    instructions = f"""You are a senior vendor onboarding & KYC document verification AI.
Analyze the uploaded vendor onboarding documents alongside the submitted vendor form below and return strict JSON matching the response schema.

Submitted Vendor Form Context:
{form_summary}

Uploaded Document Slots Present:
{slot_list_desc}

STRICT CLASSIFICATION RULES (Stage 1 — Document Integrity):
1. Only populate classification & extraction fields for slots that were actually uploaded ({', '.join(present_slots)}). Leave absent slots null.
2. For each uploaded slot, classify `slot_status` into EXACTLY ONE of:
   - `CORRECT_DOC`: The uploaded PDF genuinely belongs in this slot AND all key identifiers are clearly legible.
   - `WRONG_DOC`: A readable document was uploaded, but it is the wrong type for this slot (e.g., a commercial/hosting invoice or utility bill uploaded in `bank_document`, or a bank letter uploaded in `tax_document`).
   - `BLANK_DOC`: The file is blank, empty, corrupt, or contains no meaningful compliance document content.
   - `CROPPED_OR_SMUDGED`: The document is the right type, BUT critical digits or fields (such as smudged `0`/`O` or `4`/`6` digits, cropped GSTIN/PAN/VAT digits, cut-off account number or IFSC/routing code, obscured beneficiary name, or blurry scan text) cannot be read with 100% certainty. NEVER guess smudged or cropped characters—set `slot_status = "CROPPED_OR_SMUDGED"`, leave the unreadable field `null`, and write a clear, specific `readability_issue_note` telling the vendor exactly which field/digits need a clearer re-upload.
3. Also set `document_type`:
   - `TAX_REGISTRATION`: Official tax registration certificates (Indian GST REG-06, PAN card/record, US W-9/EIN letter, UK HMRC VAT certificate, EU/German USt-IdNr/VAT registration, UAE TRN, Australia ABN).
   - `BANK_PROOF`: Official bank verification letter, bank account confirmation letter, cancelled cheque, or bank statement header confirming account holder, account number, and routing code.
   - `COMPLIANCE_CERT`: ALWAYS classify ALL of the following as `slot_status = "CORRECT_DOC"` and `document_type = "COMPLIANCE_CERT"` (`readable = true`), REGARDLESS of expiry date or whether a UDIN is present:
       * Chartered Accountant (CA) Turnover Certificates (with or without UDIN)
       * CA Net Worth Certificates (with or without UDIN)
       * MSME / Udyam Registration Certificates
       * Shop & Establishment Certificates / Gumasta Licenses
       * ISO Certificates (e.g., ISO 9001, ISO 27001)
       * Certificate of Incorporation / Certificate of Good Standing
       Even if a CA Turnover Certificate is expired (e.g., FY 2023-24 / 2024-25), it is STILL `CORRECT_DOC` (`COMPLIANCE_CERT`, `readable = true`) — extract `expiry_date` verbatim!
   - `WRONG_DOCUMENT`: Use when `slot_status` is `WRONG_DOC` or `BLANK_DOC`.

STRICT EXTRACTION RULES (Stage 2):
- Never copy form values blindly; extract ONLY what is genuinely present in each respective document.
- For `tax_doc`:
  * `extracted_legal_name`: Legal entity name printed on tax certificate.
  * `extracted_dba_name`: Trade Name / Trading As / DBA printed on tax certificate (null if none).
  * `extracted_tax_id`: Primary tax ID (e.g., 10-char Indian PAN, UK VAT GB..., US EIN, UAE TRN, AU ABN, DE VAT). For Indian GST-only certificates where PAN is not separately printed, leave `extracted_tax_id` null and put the 15-char GSTIN in `extracted_secondary_tax_id`.
  * `extracted_secondary_tax_id`: 15-char Indian GSTIN if present (or secondary state tax ID).
  * `extracted_state`: State / region jurisdiction shown on the tax certificate.
  * `registration_status`: ACTIVE, SUSPENDED, EXPIRED, or CANCELLED.
  * `expiry_date`: Expiry / valid-till date normalized to YYYY-MM-DD (or null if not shown).
- For `bank_doc`:
  * `extracted_account_holder`: Exact account holder / beneficiary name printed on bank proof.
  * `extracted_account_number`: Exact account number / IBAN printed on bank proof.
  * `extracted_routing_code`: IFSC / Sort Code / ABA / SWIFT / BSB printed on bank proof.
  * `extracted_account_type`: Normalize to 'Current / Commercial' or 'Savings / Personal' when stated.
  * `name_printed_on_proof`: true if beneficiary name is printed on the bank proof/cheque.
- For `compliance_doc`:
  * `cert_type`: e.g., 'CA Turnover Certificate', 'CA Net Worth Certificate', 'MSME Udyam Certificate', 'Shop & Establishment Certificate', 'ISO Certificate', 'Certificate of Incorporation'.
  * `expiry_date`: Certificate expiry / valid-till date verbatim normalized to YYYY-MM-DD (e.g., '31 March 2025' -> '2025-03-31'). Copy the exact same value into `cert_expiry_date`.
  * `cert_expiry_date`: Same YYYY-MM-DD expiry date as `expiry_date`.
  * `cert_entity_name`: Entity name named on the certificate.
  * `cert_status`: ACTIVE, EXPIRED, SUSPENDED, or REVOKED.

SEMANTIC NAME RESOLUTION (Stage 2):
Classify BOTH `legal_entity_name_match` (Form `legal_entity_name`/`dba_trade_name` vs. Tax Certificate legal/DBA name) AND `bank_beneficiary_name_match` (Bank Proof `extracted_account_holder` & Form `bank_account_holder` vs. Form `legal_entity_name` / Tax Certificate legal & DBA names) into EXACTLY ONE of:
- `EXACT_OR_SUFFIX_MATCH`: Identical legal name or standard corporate suffix/punctuation variant (`Pvt Ltd` <-> `Private Limited`, `Ltd` <-> `Limited`, `Inc.` <-> `Inc`, `LLP` <-> `Limited Liability Partnership`).
- `BENIGN_TYPO_OR_VARIANT`: Same real-world business entity with only a minor 1–2 letter human spelling typo or spacing difference on the form (e.g., 'Kiran Precison Components' vs 'Kiran Precision Components').
- `DBA_ALIAS_MATCH`: Different trading/brand name officially bridged on the Tax Certificate (`Legal Name` + `Trading As / DBA`, e.g., `Meridian Freight Holdings Ltd` trading as `NovaPay Logistics`).
- `DIFFERENT_ENTITY`: Unrelated company, subsidiary, individual, or third-party entity (e.g., `Mehta Industrial Engineering Pvt Ltd` vs `Mehta Global Trading Co.`).
Provide a concise 1-sentence explanation in `name_match_reasoning`.
"""

    if route == "A_TEXT_GEMINI" and extracted_texts is not None:
        text_sections: list[str] = []
        for slot in present_slots:
            txt = extracted_texts.get(slot, "")
            # Cap extremely long documents safely while keeping full compliance content
            trimmed = txt[:18000]
            text_sections.append(
                f"=== BEGIN {slot.upper()} ({filenames.get(slot, '')}) ===\n"
                f"{trimmed}\n"
                f"=== END {slot.upper()} ==="
            )
        instructions += "\nEXTRACTED UNICODE DOCUMENT TEXTS:\n\n" + "\n\n".join(text_sections)

    return instructions


def _sync_compliance_expiry(comp: Optional[ComplianceDocExtraction]) -> Optional[ComplianceDocExtraction]:
    if comp is None:
        return None
    val = comp.expiry_date or comp.cert_expiry_date
    if val:
        comp.expiry_date = val
        comp.cert_expiry_date = val
    return comp


def analyze_packet_with_gemini(
    form: VendorFormInput,
    raw_bytes_map: dict[str, bytes],
    filenames: dict[str, str],
    gatekeeper_map: dict[str, PdfGatekeeperInfo],
) -> tuple[Optional[ExtractionResult], str, str, Optional[str]]:
    """
    2-Route Packet Gatekeeper + Always-Gemini Classification & Extraction.

    - Route A (`all_digital == True`): passes extracted Unicode texts + form inputs to Gemini (`engine="pdfplumber+gemini"`).
    - Route B (`any_messy == True`): passes raw PDF bytes with explicit `mime_type="application/pdf"` + form inputs to Gemini (`engine="gemini-multimodal"`).

    Returns: (ExtractionResult | None, engine_label, route_label, fallback_reason | None)
    """
    present_slots = [
        slot
        for slot in ("tax_document", "bank_document", "compliance_document")
        if slot in raw_bytes_map and len(raw_bytes_map[slot]) > 0
    ]
    if not present_slots:
        return None, "pdfplumber-deterministic", "NO_DOCUMENTS", "No non-empty PDF documents uploaded."

    all_digital = all(
        gatekeeper_map.get(slot) is not None and gatekeeper_map[slot].is_digital
        for slot in present_slots
    )
    route = "A_TEXT_GEMINI" if all_digital else "B_MULTIMODAL_GEMINI"
    engine_label = "pdfplumber+gemini" if all_digital else "gemini-multimodal"

    client = _get_gemini_client()
    if client is None:
        reason = "GEMINI_API_KEY is missing or Gemini client initialization failed."
        logger.warning("Skipping Gemini (%s): %s", route, reason)
        return None, "pdfplumber-deterministic", route, reason

    try:
        from google.genai import types

        if all_digital:
            extracted_texts = {slot: gatekeeper_map[slot].text for slot in present_slots}
            prompt = _build_packet_prompt(
                form=form,
                present_slots=present_slots,
                filenames=filenames,
                route=route,
                extracted_texts=extracted_texts,
            )
            contents = [prompt]
        else:
            prompt = _build_packet_prompt(
                form=form,
                present_slots=present_slots,
                filenames=filenames,
                route=route,
                extracted_texts=None,
            )
            contents = [prompt]
            for slot in present_slots:
                pdf_bytes = raw_bytes_map[slot]
                if not pdf_bytes:
                    continue
                contents.append(
                    f"Attached PDF for slot '{slot}' (filename: '{filenames.get(slot, '')}'):"
                )
                # Always hardcode mime_type="application/pdf" (never rely on file.content_type)
                contents.append(
                    types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf")
                )

        last_exc: Optional[Exception] = None
        response = None
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                response = client.models.generate_content(
                    model=GEMINI_MODEL,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=ExtractionResult,
                        temperature=0.0,
                    ),
                )
                break
            except Exception as exc:
                last_exc = exc
                err_str = str(exc)
                is_transient = (
                    "503" in err_str
                    or "UNAVAILABLE" in err_str
                    or "429" in err_str
                    or "RESOURCE_EXHAUSTED" in err_str
                )
                if is_transient and attempt < max_attempts:
                    backoff = 1.5 * attempt
                    logger.warning(
                        "Transient Gemini error on %s (attempt %d/%d, route=%s): %s. Retrying in %.1fs...",
                        GEMINI_MODEL,
                        attempt,
                        max_attempts,
                        route,
                        err_str,
                        backoff,
                    )
                    time.sleep(backoff)
                    continue
                raise

        if response is None and last_exc is not None:
            raise last_exc

        parsed: Optional[ExtractionResult] = None
        if getattr(response, "parsed", None) is not None:
            parsed = response.parsed
        elif getattr(response, "text", None):
            parsed = ExtractionResult.model_validate_json(response.text)

        if parsed is None:
            reason = "Gemini returned an empty response payload."
            logger.error("Gemini packet analysis returned empty response (route=%s)", route)
            return None, "pdfplumber-deterministic", route, reason

        parsed.compliance_doc = _sync_compliance_expiry(parsed.compliance_doc)
        return parsed, engine_label, route, None

    except Exception as exc:
        logger.exception(
            "Gemini API call failed in analyze_packet_with_gemini (model=%s, route=%s): %s",
            GEMINI_MODEL,
            route,
            exc,
        )
        return None, "pdfplumber-deterministic", route, str(exc)


# =============================================================================
# DETERMINISTIC PDFPLUMBER FALLBACKS (Used ONLY when Gemini is unavailable/errors)
# =============================================================================


def _extract_field(text: str, labels: list[str]) -> Optional[str]:
    for label in labels:
        pattern = rf"(?im)^\s*{re.escape(label)}\s*[:\-]\s*(.+?)\s*$"
        m = re.search(pattern, text)
        if m:
            val = m.group(1).strip()
            if val and val.lower() not in {"n/a", "none", "-", "null"}:
                return val
    return None


def classify_document_fallback(
    text: str, filename: str, expected_slot: Optional[str] = None
) -> DocumentClassificationResult:
    """Deterministic pdfplumber classifier used only as fallback if Gemini fails."""
    upper = (text or "").upper()
    if not upper or len(upper) < 25:
        return DocumentClassificationResult(
            slot_status="BLANK_DOC",
            document_type="WRONG_DOCUMENT",
            readable=False,
            confidence=0.95,
            detected_title="Blank or Unreadable Document",
            summary=f"Uploaded file '{filename}' contains no extractable compliance text.",
            readability_issue_note=f"Uploaded file '{filename}' appears blank or unreadable.",
        )

    # Check explicit invoice / wrong document markers FIRST
    if (
        "COMMERCIAL INVOICE" in upper
        or "COMMERCIAL_INVOICE" in upper
        or "NOT VALID AS BANK PROOF" in upper
        or ("INVOICE NUMBER" in upper and "TOTAL AMOUNT DUE" in upper)
    ):
        title = _extract_field(text, ["Document Title"]) or "Commercial Invoice"
        inv_match = re.search(r"INVOICE\s*#?([A-Z0-9\-]+)", upper)
        inv_ref = f" ({inv_match.group(1)})" if inv_match else ""
        return DocumentClassificationResult(
            slot_status="WRONG_DOC",
            document_type="WRONG_DOCUMENT",
            readable=True,
            confidence=0.98,
            detected_title=f"{title}{inv_ref}",
            summary=f"Detected commercial billing invoice{inv_ref} instead of an onboarding compliance proof.",
            readability_issue_note=f"Uploaded '{title}{inv_ref}' instead of the required verification proof.",
        )

    expected_type_map = {
        "tax_document": "TAX_REGISTRATION",
        "bank_document": "BANK_PROOF",
        "compliance_document": "COMPLIANCE_CERT",
    }

    def _slot_status_for(detected_type: str) -> str:
        exp = expected_type_map.get(expected_slot or "")
        if exp and detected_type != exp:
            return "WRONG_DOC"
        return "CORRECT_DOC"

    cat_field = (_extract_field(text, ["Document Category"]) or "").upper()
    if cat_field in {"TAX_REGISTRATION", "BANK_PROOF", "COMPLIANCE_CERT"}:
        titles = {
            "TAX_REGISTRATION": "Tax Registration Certificate",
            "BANK_PROOF": "Bank Verification Letter",
            "COMPLIANCE_CERT": "Compliance / CA Certificate",
        }
        return DocumentClassificationResult(
            slot_status=_slot_status_for(cat_field),  # type: ignore[arg-type]
            document_type=cat_field,  # type: ignore[arg-type]
            readable=True,
            confidence=0.97,
            detected_title=titles[cat_field],
            summary=f"Classified as {cat_field} via structured document header & field markers.",
        )

    # Explicit compliance certificate markers (CA Turnover / Net Worth with or without UDIN, MSME, Shop & Est, ISO, Incorporation)
    comp_hits = sum(
        1
        for kw in [
            "TURNOVER CERTIFICATE",
            "NET WORTH CERTIFICATE",
            "CHARTERED ACCOUNTANT",
            "UDYAM",
            "MSME",
            "SHOP AND ESTABLISHMENT",
            "SHOP & ESTABLISHMENT",
            "GUMASTA",
            "ISO 9001",
            "ISO 27001",
            "ISO CERTIFICATE",
            "CERTIFICATE OF INCORPORATION",
            "GOOD STANDING",
            "COMPLIANCE CERTIFICATE",
            "ICAI",
            "UDIN",
        ]
        if kw in upper
    )
    bank_hits = sum(
        1
        for kw in [
            "BANK ACCOUNT VERIFICATION",
            "BANK VERIFICATION LETTER",
            "ACCOUNT HOLDER NAME",
            "ACCOUNT NUMBER",
            "IFSC",
            "SORT CODE",
            "CANCELLED CHEQUE",
            "BUSINESS BANK ACCOUNT CONFIRMATION",
        ]
        if kw in upper
    )
    tax_hits = sum(
        1
        for kw in [
            "GST REG-06",
            "CERTIFICATE OF REGISTRATION",
            "PERMANENT ACCOUNT NUMBER",
            "VALUE ADDED TAX",
            "VAT REGISTRATION",
            "TAX REGISTRATION",
            "W-9",
            "EIN",
            "GSTIN",
        ]
        if kw in upper
    )

    if comp_hits >= 1 and (
        "TURNOVER" in upper
        or "NET WORTH" in upper
        or "CHARTERED ACCOUNTANT" in upper
        or "UDYAM" in upper
        or "MSME" in upper
        or "INCORPORATION" in upper
        or "SHOP & ESTABLISHMENT" in upper
        or "SHOP AND ESTABLISHMENT" in upper
        or "ISO 9001" in upper
        or "ISO 27001" in upper
    ):
        return DocumentClassificationResult(
            slot_status=_slot_status_for("COMPLIANCE_CERT"),  # type: ignore[arg-type]
            document_type="COMPLIANCE_CERT",
            readable=True,
            confidence=0.94,
            detected_title="Compliance / CA Certificate",
            summary="Identified compliance / Chartered Accountant / statutory certificate markers.",
        )

    best_score = max(bank_hits, tax_hits, comp_hits)
    if best_score < 2:
        return DocumentClassificationResult(
            slot_status="WRONG_DOC",
            document_type="WRONG_DOCUMENT",
            readable=True,
            confidence=0.85,
            detected_title="Unrecognized Document",
            summary="Document lacks recognizable tax registration, bank proof, or compliance certificate markers.",
            readability_issue_note=f"'{filename}' could not be recognized as a valid tax, bank, or compliance document.",
        )

    if comp_hits >= bank_hits and comp_hits >= tax_hits:
        return DocumentClassificationResult(
            slot_status=_slot_status_for("COMPLIANCE_CERT"),  # type: ignore[arg-type]
            document_type="COMPLIANCE_CERT",
            readable=True,
            confidence=0.93,
            detected_title="Compliance / CA Certificate",
            summary="Identified compliance / Chartered Accountant certification markers.",
        )
    if bank_hits >= tax_hits:
        return DocumentClassificationResult(
            slot_status=_slot_status_for("BANK_PROOF"),  # type: ignore[arg-type]
            document_type="BANK_PROOF",
            readable=True,
            confidence=0.94,
            detected_title="Bank Verification Proof",
            summary="Identified bank account verification letter / beneficiary banking markers.",
        )
    return DocumentClassificationResult(
        slot_status=_slot_status_for("TAX_REGISTRATION"),  # type: ignore[arg-type]
        document_type="TAX_REGISTRATION",
        readable=True,
        confidence=0.94,
        detected_title="Tax Registration Document",
        summary="Identified tax authority registration certificate markers.",
    )


def extract_tax_fallback(text: str) -> TaxDocExtraction:
    legal_name = _extract_field(
        text, ["Legal Name", "Entity Name", "Registered Legal Name", "Taxpayer Name"]
    )
    dba_name = _extract_field(
        text, ["Trading As / DBA", "Trade Name / DBA", "Trading As", "Trade Name", "DBA"]
    )
    primary_tax = _extract_field(
        text,
        [
            "Permanent Account Number (PAN)",
            "VAT Registration Number",
            "Tax Identification Number",
            "Employer Identification Number (EIN)",
            "Tax ID",
            "PAN",
            "VAT Number",
            "TRN",
            "ABN",
        ],
    )
    secondary_tax = _extract_field(
        text, ["GSTIN / Secondary Tax ID", "GSTIN", "Secondary Tax ID"]
    )
    state = _extract_field(
        text, ["State Jurisdiction", "Region / State", "State / Region", "State"]
    )
    status = _extract_field(text, ["Registration Status", "Status"]) or "ACTIVE"
    expiry = _extract_field(text, ["Expiry Date", "Valid Till", "Valid Until"])

    if not secondary_tax:
        m = re.search(r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b", text)
        if m:
            secondary_tax = m.group(1)
    if not primary_tax:
        for pat in [
            r"\b(GB\d{9})\b",
            r"\b(DE\d{9})\b",
            r"\b([A-Z]{5}[0-9]{4}[A-Z])\b",
            r"\b(\d{2}-\d{7})\b",
            r"\b(100\d{12})\b",
        ]:
            m = re.search(pat, text)
            if m:
                primary_tax = m.group(1)
                break

    if expiry:
        dm = re.search(r"(\d{4}-\d{2}-\d{2})", expiry)
        expiry = dm.group(1) if dm else expiry

    return TaxDocExtraction(
        extracted_legal_name=legal_name,
        extracted_dba_name=dba_name,
        extracted_tax_id=primary_tax,
        extracted_secondary_tax_id=secondary_tax,
        extracted_state=state,
        registration_status=status.upper() if status else None,
        expiry_date=expiry,
    )


def extract_bank_fallback(text: str) -> BankDocExtraction:
    holder = _extract_field(
        text,
        ["Account Holder Name", "Beneficiary Name", "Account Title", "Account Holder"],
    )
    acct_num = _extract_field(
        text, ["Account Number", "Bank Account Number", "Account No", "IBAN"]
    )
    routing = _extract_field(
        text,
        [
            "IFSC / Routing Code",
            "Sort Code / Routing Code",
            "Routing Code",
            "IFSC Code",
            "IFSC",
            "Sort Code",
            "ABA Routing",
            "SWIFT / BIC",
            "BSB",
        ],
    )
    acct_type = _extract_field(text, ["Account Type", "Type of Account"])
    printed_raw = _extract_field(
        text, ["Name Printed on Cheque/Proof", "Name Printed on Proof"]
    )

    if not routing:
        for pat in [
            r"\b([A-Z]{4}0[A-Z0-9]{6})\b",
            r"\b(\d{2}-\d{2}-\d{2})\b",
        ]:
            m = re.search(pat, text)
            if m:
                routing = m.group(1)
                break

    if acct_type:
        low = acct_type.lower()
        if "saving" in low or "personal" in low:
            acct_type = "Savings / Personal"
        elif "current" in low or "commercial" in low or "business" in low:
            acct_type = "Current / Commercial"

    name_printed = bool(holder)
    if printed_raw:
        name_printed = printed_raw.strip().lower() in {"yes", "true", "verified", "1"}

    return BankDocExtraction(
        extracted_account_holder=holder,
        extracted_account_number=acct_num,
        extracted_routing_code=routing,
        extracted_account_type=acct_type,
        name_printed_on_proof=name_printed,
    )


def extract_compliance_fallback(text: str) -> ComplianceDocExtraction:
    cert_type = _extract_field(text, ["Certificate Type", "Document Title"]) or "Compliance Certificate"
    entity_name = _extract_field(text, ["Entity Name", "Legal Name", "Company Name"])
    expiry = _extract_field(text, ["Expiry Date", "Valid Till", "Valid Until", "Valid Up To"])
    status = _extract_field(text, ["Compliance Status", "Certificate Status", "Status"]) or "ACTIVE"

    if expiry:
        dm = re.search(r"(\d{4}-\d{2}-\d{2})", expiry)
        expiry = dm.group(1) if dm else expiry

    return _sync_compliance_expiry(
        ComplianceDocExtraction(
            cert_type=cert_type,
            expiry_date=expiry,
            cert_expiry_date=expiry,
            cert_entity_name=entity_name,
            cert_status=status.upper() if status else None,
        )
    )


def evaluate_foreign_tax_policy(
    country_code: str, tax_id: str
) -> tuple[ForeignTaxPolicyResult, str]:
    """Policy evaluator for OTHER / unlisted cross-border jurisdictions (e.g., DE, FR, SG)."""
    raw_code = (country_code or "OTHER").strip().upper()
    name_to_iso = {
        "GERMANY": "DE",
        "DEUTSCHLAND": "DE",
        "FRANCE": "FR",
        "SINGAPORE": "SG",
        "NETHERLANDS": "NL",
        "HOLLAND": "NL",
        "CANADA": "CA",
    }
    code = name_to_iso.get(raw_code, raw_code)
    clean_tax = (tax_id or "").strip().upper()

    client = _get_gemini_client()
    if client is not None:
        try:
            from google.genai import types

            prompt = (
                f"You are a global tax compliance validator. Validate whether tax ID '{clean_tax}' "
                f"conforms to the official corporate tax/VAT registration ID format for jurisdiction '{code}'. "
                "For Germany (DE), the USt-IdNr VAT ID must match ^DE\\d{9}$ (DE followed by 9 digits). "
                "Flag if the submitted tax ID belongs to a different country's format (such as a US EIN XX-XXXXXXX). "
                "Return strict JSON."
            )
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ForeignTaxPolicyResult,
                    temperature=0.0,
                ),
            )
            if getattr(response, "parsed", None) is not None:
                return response.parsed, f"{GEMINI_MODEL}-policy"
            if response.text:
                return (
                    ForeignTaxPolicyResult.model_validate_json(response.text),
                    f"{GEMINI_MODEL}-policy",
                )
        except Exception as exc:
            logger.exception(
                "Gemini foreign tax policy evaluator failed (country=%s): %s",
                code,
                exc,
            )

    # Deterministic fallback policy registry for common cross-border jurisdictions
    registry = {
        "DE": (
            r"^DE\d{9}$",
            "German VAT ID (USt-IdNr): 'DE' followed by 9 digits (e.g., DE123456789)",
        ),
        "FR": (
            r"^FR[A-HJ-NP-Z0-9]{2}\d{9}$",
            "French TVA Number: 'FR' + 2 characters + 9 digits",
        ),
        "SG": (
            r"^(\d{8,9}[A-Z]|[TS]\d{2}[A-Z]{2}\d{4}[A-Z])$",
            "Singapore UEN / GST ID (9–10 alphanumeric characters ending with a letter)",
        ),
        "NL": (
            r"^NL\d{9}B\d{2}$",
            "Dutch BTW VAT Number: 'NL' + 9 digits + 'B' + 2 digits",
        ),
        "CA": (
            r"^\d{9}(RT\d{4})?$",
            "Canadian Business Number (BN): 9 digits (optionally + RT0001)",
        ),
    }

    if code in registry:
        pattern, desc = registry[code]
        valid = bool(re.match(pattern, clean_tax))
        extra = ""
        if not valid and re.match(r"^\d{2}-\d{7}$", clean_tax):
            extra = (
                f" Submitted value '{clean_tax}' matches a US EIN (XX-XXXXXXX) format "
                f"rather than a {code} tax registration identifier."
            )
        reasoning = (
            f"Tax ID '{clean_tax}' matches {desc}."
            if valid
            else f"Tax ID '{clean_tax}' does not match {desc}.{extra}"
        )
        return (
            ForeignTaxPolicyResult(
                is_valid=valid,
                expected_format_description=desc,
                expected_regex=pattern,
                reasoning=reasoning,
            ),
            "deterministic-policy-fallback",
        )

    # Generic OTHER validation
    valid = bool(re.match(r"^[A-Z0-9\-]{6,20}$", clean_tax))
    return (
        ForeignTaxPolicyResult(
            is_valid=valid,
            expected_format_description="6–20 alphanumeric national tax/VAT identifier",
            expected_regex=r"^[A-Z0-9\-]{6,20}$",
            reasoning=(
                f"Tax ID '{clean_tax}' passes baseline cross-border format check for '{code}'."
                if valid
                else f"Tax ID '{clean_tax}' is missing or malformed for jurisdiction '{code}'."
            ),
        ),
        "deterministic-policy-fallback",
    )
