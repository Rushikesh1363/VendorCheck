from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Optional

from backend import database
from backend.extractor import (
    PdfGatekeeperInfo,
    analyze_packet_with_gemini,
    classify_document_fallback,
    extract_bank_fallback,
    extract_compliance_fallback,
    extract_tax_fallback,
    inspect_pdf_gatekeeper,
)
from backend.rules_engine import (
    normalize_entity_name,
    route_decision_and_draft_email,
    run_deterministic_rules,
)
from backend.schemas import (
    DocumentClassificationResult,
    ExtractedBundle,
    OnboardingResult,
    StageResult,
    UploadedDocInfo,
    VendorFormInput,
)

SLOT_ORDER = ("tax_document", "bank_document", "compliance_document")


def execute_pipeline_events(
    form: VendorFormInput,
    files: dict[str, Optional[tuple[str, bytes]]],
) -> list[dict[str, Any]]:
    """
    Synchronous execution of the 4-stage verification pipeline using the 2-route
    Packet Gatekeeper (Route A: pdfplumber+gemini | Route B: gemini-multimodal),
    returning ordered stage telemetry events plus the final OnboardingResult.
    """
    events: list[dict[str, Any]] = []
    stages: list[StageResult] = []
    pipeline_start = time.perf_counter()

    submission_id = f"VG-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
    created_at = datetime.now(timezone.utc).isoformat()

    # =========================================================================
    # STAGE 1: INTAKE, 2-ROUTE PACKET GATEKEEPER & ALWAYS-GEMINI CLASSIFICATION
    # =========================================================================
    events.append(
        {
            "event": "stage_start",
            "stage_number": 1,
            "stage_key": "intake_classification",
            "stage_name": "Intake & Document Classification",
        }
    )
    t1 = time.perf_counter()

    raw_bytes: dict[str, bytes] = {}
    filenames: dict[str, str] = {}
    gatekeeper_map: dict[str, PdfGatekeeperInfo] = {}

    for slot in SLOT_ORDER:
        item = files.get(slot)
        if not item:
            continue
        filename, content = item
        if not content:
            continue
        filenames[slot] = filename
        raw_bytes[slot] = content
        gatekeeper_map[slot] = inspect_pdf_gatekeeper(content)

    # Execute 2-Route Always-Gemini Classification + Extraction
    packet_result, engine_label, route_label, fallback_reason = analyze_packet_with_gemini(
        form=form,
        raw_bytes_map=raw_bytes,
        filenames=filenames,
        gatekeeper_map=gatekeeper_map,
    )

    cls_by_slot: dict[str, Optional[DocumentClassificationResult]] = {}
    if packet_result is not None:
        cls_by_slot = {
            "tax_document": packet_result.tax_classification,
            "bank_document": packet_result.bank_classification,
            "compliance_document": packet_result.compliance_classification,
        }

    doc_infos: list[UploadedDocInfo] = []
    for slot in SLOT_ORDER:
        if slot not in raw_bytes:
            continue
        filename = filenames[slot]
        gk = gatekeeper_map[slot]

        if packet_result is not None and cls_by_slot.get(slot) is not None:
            cls_res = cls_by_slot[slot]
            assert cls_res is not None
            slot_status = cls_res.slot_status
            is_cropped_or_smudged = slot_status == "CROPPED_OR_SMUDGED"
            is_blank = slot_status == "BLANK_DOC"
            # In Route B multimodal, Gemini can read scanned/photo PDFs even if pdfplumber couldn't extract text
            is_readable = False if is_blank else bool(cls_res.readable)
            page_cnt = gk.page_count if gk.page_count > 0 else (1 if is_readable else 0)
            doc_infos.append(
                UploadedDocInfo(
                    slot=slot,  # type: ignore[arg-type]
                    filename=filename,
                    readable=is_readable,
                    page_count=page_cnt,
                    slot_status=slot_status,
                    classification=cls_res.document_type,
                    confidence=cls_res.confidence,
                    detected_title=cls_res.detected_title,
                    summary=cls_res.summary,
                    engine=engine_label,
                    is_digital=gk.is_digital,
                    scan_quality_issue=is_cropped_or_smudged,
                    scan_issue_details=cls_res.readability_issue_note,
                    readability_issue_note=cls_res.readability_issue_note,
                )
            )
        else:
            # Deterministic pdfplumber fallback (only if Gemini errored or API key missing)
            if not gk.readable:
                doc_infos.append(
                    UploadedDocInfo(
                        slot=slot,  # type: ignore[arg-type]
                        filename=filename,
                        readable=False,
                        page_count=0,
                        slot_status="BLANK_DOC",
                        classification="WRONG_DOCUMENT",
                        confidence=1.0,
                        detected_title="Unreadable / Corrupt File",
                        summary=f"Could not parse '{filename}' as a valid PDF document.",
                        engine="pdfplumber-deterministic",
                        is_digital=False,
                        readability_issue_note=f"Could not parse '{filename}' as a readable PDF document.",
                    )
                )
                continue

            cls_res = classify_document_fallback(gk.text, filename, expected_slot=slot)
            is_cropped_or_smudged = cls_res.slot_status == "CROPPED_OR_SMUDGED"
            doc_infos.append(
                UploadedDocInfo(
                    slot=slot,  # type: ignore[arg-type]
                    filename=filename,
                    readable=cls_res.readable,
                    page_count=gk.page_count,
                    slot_status=cls_res.slot_status,
                    classification=cls_res.document_type,
                    confidence=cls_res.confidence,
                    detected_title=cls_res.detected_title,
                    summary=cls_res.summary,
                    engine="pdfplumber-deterministic",
                    is_digital=gk.is_digital,
                    scan_quality_issue=is_cropped_or_smudged,
                    scan_issue_details=cls_res.readability_issue_note,
                    readability_issue_note=cls_res.readability_issue_note,
                )
            )

    s1_ms = max(1, int((time.perf_counter() - t1) * 1000))
    wrong_or_blurry = [
        d
        for d in doc_infos
        if d.slot_status != "CORRECT_DOC" or d.classification == "WRONG_DOCUMENT" or not d.readable
    ]
    s1_status = "warning" if wrong_or_blurry else "completed"
    s1_summary = (
        f"Route {route_label} · Processed {len(doc_infos)} PDF(s): "
        + ", ".join(
            f"{d.slot.replace('_document', '')}={d.classification}" for d in doc_infos
        )
        if doc_infos
        else "No supporting PDF attachments provided."
    )

    s1_details: dict[str, Any] = {
        "route": route_label,
        "all_digital": all(gk.is_digital for gk in gatekeeper_map.values())
        if gatekeeper_map
        else False,
        "gatekeeper": {
            slot: {
                "is_digital": gk.is_digital,
                "page_count": gk.page_count,
                "min_non_ws_per_page": gk.min_non_ws_per_page,
                "max_raster_ratio": gk.max_raster_ratio,
                "min_sanity_ratio": gk.min_sanity_ratio,
                "reason": gk.reason,
            }
            for slot, gk in gatekeeper_map.items()
        },
        "documents": [d.model_dump() for d in doc_infos],
    }
    if fallback_reason:
        s1_details["fallback_reason"] = fallback_reason

    stage1 = StageResult(
        stage_number=1,
        stage_key="intake_classification",
        stage_name="Intake & Document Classification",
        status=s1_status,  # type: ignore[arg-type]
        latency_ms=s1_ms,
        engine=engine_label,
        summary=s1_summary,
        details=s1_details,
    )
    stages.append(stage1)
    events.append({"event": "stage_complete", "stage": stage1.model_dump()})

    # =========================================================================
    # STAGE 2: STRUCTURED ENTITY & FIELD EXTRACTION
    # =========================================================================
    events.append(
        {
            "event": "stage_start",
            "stage_number": 2,
            "stage_key": "structured_extraction",
            "stage_name": "Multimodal Field Extraction",
        }
    )
    t2 = time.perf_counter()

    docs_by_slot = {d.slot: d for d in doc_infos}
    tax_ext = None
    bank_ext = None
    comp_ext = None

    if "tax_document" in docs_by_slot and docs_by_slot["tax_document"].classification == "TAX_REGISTRATION":
        if packet_result is not None and packet_result.tax_doc is not None:
            tax_ext = packet_result.tax_doc
        else:
            tax_ext = extract_tax_fallback(gatekeeper_map["tax_document"].text)

    if "bank_document" in docs_by_slot and docs_by_slot["bank_document"].classification == "BANK_PROOF":
        if packet_result is not None and packet_result.bank_doc is not None:
            bank_ext = packet_result.bank_doc
        else:
            bank_ext = extract_bank_fallback(gatekeeper_map["bank_document"].text)

    if "compliance_document" in docs_by_slot and docs_by_slot["compliance_document"].classification == "COMPLIANCE_CERT":
        if packet_result is not None and packet_result.compliance_doc is not None:
            comp_ext = packet_result.compliance_doc
            exp = comp_ext.expiry_date or comp_ext.cert_expiry_date
            if exp:
                comp_ext.expiry_date = exp
                comp_ext.cert_expiry_date = exp
        else:
            comp_ext = extract_compliance_fallback(
                gatekeeper_map["compliance_document"].text
            )

    extracted = ExtractedBundle(
        tax_doc=tax_ext,
        bank_doc=bank_ext,
        compliance_doc=comp_ext,
        legal_entity_name_match=(
            packet_result.legal_entity_name_match if packet_result is not None else None
        ),
        bank_beneficiary_name_match=(
            packet_result.bank_beneficiary_name_match if packet_result is not None else None
        ),
        name_match_reasoning=(
            packet_result.name_match_reasoning if packet_result is not None else None
        ),
        engine_used=engine_label,
        route=route_label,
        fallback_reason=fallback_reason,
    )
    s2_ms = max(1, int((time.perf_counter() - t2) * 1000))
    extracted_parts = []
    if tax_ext:
        extracted_parts.append("Tax Registration")
    if bank_ext:
        extracted_parts.append("Bank Proof")
    if comp_ext:
        extracted_parts.append("Compliance Cert")

    s2_details = extracted.model_dump()
    if fallback_reason:
        s2_details["fallback_reason"] = fallback_reason

    stage2 = StageResult(
        stage_number=2,
        stage_key="structured_extraction",
        stage_name="Multimodal Field Extraction",
        status="completed" if extracted_parts else "warning",
        latency_ms=s2_ms,
        engine=engine_label,
        summary=(
            f"Extracted structured JSON schemas ({engine_label}) from: {', '.join(extracted_parts)}."
            if extracted_parts
            else "No valid documents available for structured schema extraction."
        ),
        details=s2_details,
    )
    stages.append(stage2)
    events.append({"event": "stage_complete", "stage": stage2.model_dump()})

    # =========================================================================
    # STAGE 3: DETERMINISTIC CROSS-FIELD & JURISDICTION RULE ENGINE
    # =========================================================================
    events.append(
        {
            "event": "stage_start",
            "stage_number": 3,
            "stage_key": "rule_engine",
            "stage_name": "Cross-Field & Jurisdiction Rules",
        }
    )
    t3 = time.perf_counter()

    rule_checks, audit_notes, s3_engine = run_deterministic_rules(
        form=form,
        documents=doc_infos,
        extracted=extracted,
    )
    s3_ms = max(1, int((time.perf_counter() - t3) * 1000))

    pass_cnt = sum(1 for c in rule_checks if c.status == "PASS")
    warn_cnt = sum(1 for c in rule_checks if c.status == "WARN")
    fail_cnt = sum(1 for c in rule_checks if c.status == "FAIL")
    crit_cnt = sum(1 for c in rule_checks if c.status == "FAIL" and c.severity == "CRITICAL")

    s3_status = "failed" if crit_cnt else ("warning" if fail_cnt or warn_cnt else "completed")
    stage3 = StageResult(
        stage_number=3,
        stage_key="rule_engine",
        stage_name="Cross-Field & Jurisdiction Rules",
        status=s3_status,  # type: ignore[arg-type]
        latency_ms=s3_ms,
        engine=s3_engine,
        summary=f"Evaluated {len(rule_checks)} rules: {pass_cnt} PASS, {warn_cnt} WARN, {fail_cnt} FAIL ({crit_cnt} CRITICAL).",
        details={
            "pass_count": pass_cnt,
            "warn_count": warn_cnt,
            "fail_count": fail_cnt,
            "critical_count": crit_cnt,
        },
    )
    stages.append(stage3)
    events.append({"event": "stage_complete", "stage": stage3.model_dump()})

    # =========================================================================
    # STAGE 4: DECISION ROUTING & OUTBOUND REMEDIATION
    # =========================================================================
    events.append(
        {
            "event": "stage_start",
            "stage_number": 4,
            "stage_key": "decision_remediation",
            "stage_name": "Decision & Remediation",
        }
    )
    t4 = time.perf_counter()

    decision, executive_summary, outbound_email = route_decision_and_draft_email(
        submission_id=submission_id,
        form=form,
        checks=rule_checks,
        audit_notes=audit_notes,
    )
    s4_ms = max(1, int((time.perf_counter() - t4) * 1000))

    s4_status = (
        "completed"
        if decision == "APPROVED"
        else ("failed" if decision == "REJECTED" else "warning")
    )
    stage4 = StageResult(
        stage_number=4,
        stage_key="decision_remediation",
        stage_name="Decision & Remediation",
        status=s4_status,  # type: ignore[arg-type]
        latency_ms=s4_ms,
        engine="deterministic-routing-engine",
        summary=(
            f"Final Decision: {decision}"
            + (" · Itemized vendor notice drafted." if outbound_email else " · Ready for ERP activation.")
        ),
        details={"decision": decision, "email_drafted": outbound_email is not None},
    )
    stages.append(stage4)
    events.append({"event": "stage_complete", "stage": stage4.model_dump()})

    total_ms = max(1, int((time.perf_counter() - pipeline_start) * 1000))

    result = OnboardingResult(
        submission_id=submission_id,
        created_at=created_at,
        decision=decision,  # type: ignore[arg-type]
        executive_summary=executive_summary,
        audit_notes=audit_notes,
        form_data=form,
        documents=doc_infos,
        extracted=extracted,
        rule_checks=rule_checks,
        stages=stages,
        outbound_email=outbound_email,
        total_latency_ms=total_ms,
    )

    # Persist to SQLite / PostgreSQL audit trail
    norm_legal = normalize_entity_name(
        (tax_ext.extracted_legal_name if tax_ext and tax_ext.extracted_legal_name else None)
        or form.legal_entity_name
    )
    norm_dba = normalize_entity_name(
        (tax_ext.extracted_dba_name if tax_ext and tax_ext.extracted_dba_name else None)
        or form.dba_trade_name
        or form.legal_entity_name
    )
    database.save_submission(
        result.model_dump(),
        normalized_entity_name=norm_legal,
        normalized_dba_name=norm_dba,
    )

    events.append({"event": "complete", "result": result.model_dump()})
    return events


async def stream_pipeline_events(
    form: VendorFormInput,
    files: dict[str, Optional[tuple[str, bytes]]],
) -> AsyncGenerator[dict[str, Any], None]:
    """Async SSE generator emitting each pipeline stage sequentially for live UI updates."""
    events = await asyncio.to_thread(execute_pipeline_events, form, files)
    for ev in events:
        yield ev
        # Gentle visual pacing for SSE animation without distorting authentic compute latency
        if ev.get("event") == "stage_start":
            await asyncio.sleep(0.14)
        elif ev.get("event") == "stage_complete":
            await asyncio.sleep(0.10)
