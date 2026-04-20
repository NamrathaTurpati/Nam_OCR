"""
Azure Functions v2 version of unified contract processing flow.

This is a fresh file and does not modify the existing FastAPI app.
"""

import base64
import json
import logging
import mimetypes
import os
import re
import tempfile
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime

import azure.functions as func
from testocr import extract_dynamic
from auth_handler import CoupaAuthHandler
from contract_api import ContractAPI
from supplier_api import SupplierAPI
from contract_naming_convention import build_contract_name, build_contract_number


# Configure module-level logger
logger = logging.getLogger("genocr_function_app")
if not logger.handlers:
    # Basic configuration; in Azure Functions this will flow to the host logs
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    )
logger.setLevel(logging.INFO)


app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)


def _create_api_responses_folder() -> str:
    """Create 'api_responses' folder in the project directory."""
    base_dir = os.path.dirname(__file__)
    responses_dir = os.path.join(base_dir, "api_responses")
    os.makedirs(responses_dir, exist_ok=True)
    return responses_dir


def _save_api_response(response_type: str, data: Dict[str, Any], request_id: str) -> None:
    """
    Save API response to a JSON file.
    
    Args:
        response_type: "api1_extraction", "api2_supplier", or "final_payload"
        data: The response data to save
        request_id: Unique request identifier (timestamp-based)
    """
    try:
        responses_dir = _create_api_responses_folder()
        filename = f"{request_id}_{response_type}.json"
        filepath = os.path.join(responses_dir, filename)

        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        logger.info(
            "Saved API response",
            extra={"response_type": response_type, "request_id": request_id, "path": filepath},
        )
    except Exception:
        logger.exception("Could not save API response", extra={"response_type": response_type, "request_id": request_id})


def _json_response(payload: Dict[str, Any], status_code: int = 200) -> func.HttpResponse:
    return func.HttpResponse(
        json.dumps(payload, ensure_ascii=False),
        status_code=status_code,
        mimetype="application/json",
    )


def _parse_bool(value: Optional[str], default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _parse_bool_json(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return _parse_bool(str(value), default)


def _guess_ext_from_content_type(ct: Optional[str]) -> str:
    if not ct or not isinstance(ct, str):
        return ".bin"
    main = ct.split(";")[0].strip().lower()
    ext = mimetypes.guess_extension(main, strict=False)
    return ext or ".bin"


def _decode_base64_payload(raw: str) -> bytes:
    s = raw.strip()
    if s.startswith("data:"):
        comma = s.find(",")
        if comma != -1:
            meta, rest = s[:comma], s[comma + 1 :]
            if "base64" in meta.lower():
                s = rest
    s = re.sub(r"\s+", "", s)
    pad = (-len(s)) % 4
    if pad:
        s += "=" * pad
    return base64.b64decode(s, validate=False)


def _file_from_power_automate_blob(
    blob: Any,
) -> Optional[Tuple[bytes, Optional[str]]]:
    """Parse Logic Apps / Power Automate file object: $content (base64), $content-type."""
    if not isinstance(blob, dict):
        return None
    content = blob.get("$content") or blob.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    try:
        data = _decode_base64_payload(content)
    except Exception:
        return None
    ct = (
        blob.get("$content-type")
        or blob.get("$content_type")
        or blob.get("contentType")
    )
    fn = blob.get("filename") or blob.get("fileName") or blob.get("name")
    if not isinstance(fn, str) or not fn.strip():
        fn = None
    if not fn and isinstance(ct, str) and ct.strip():
        fn = f"upload{_guess_ext_from_content_type(ct)}"
    return data, fn


def _file_bytes_from_json_dict(body: Dict[str, Any]) -> Optional[Tuple[bytes, Optional[str]]]:
    """Extract file bytes and optional filename from a JSON object (Power Automate / flat base64)."""
    for wrapper_key in ("Body", "body", "attachment", "Attachment"):
        inner = body.get(wrapper_key)
        if isinstance(inner, dict):
            got = _file_from_power_automate_blob(inner)
            if got:
                return got

    got = _file_from_power_automate_blob(body)
    if got:
        return got

    f = body.get("file")
    if isinstance(f, dict):
        got = _file_from_power_automate_blob(f)
        if got:
            outer_name = (
                body.get("filename")
                or body.get("fileName")
                or body.get("file_name")
            )
            if isinstance(outer_name, str) and outer_name.strip():
                return got[0], outer_name.strip()
            return got

    for key in ("fileContent", "file_base64", "fileBase64", "base64"):
        val = body.get(key)
        if isinstance(val, str) and val.strip():
            try:
                data = _decode_base64_payload(val)
            except Exception:
                continue
            fn = (
                body.get("filename")
                or body.get("fileName")
                or body.get("file_name")
                or body.get("name")
            )
            if isinstance(fn, str) and fn.strip():
                return data, fn.strip()
            return data, None

    return None


def _try_get_json_body(req: func.HttpRequest) -> Optional[Dict[str, Any]]:
    ct = (req.headers.get("Content-Type") or "").lower()
    if "application/json" in ct:
        try:
            j = req.get_json()
            return j if isinstance(j, dict) else None
        except ValueError:
            logger.exception("Failed to parse JSON body via req.get_json()")
    try:
        raw = req.get_body()
        if not raw or not raw.strip():
            return None
        if raw.strip()[:1] not in (b"{", b"["):
            return None
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        logger.exception("Failed to parse JSON body from raw bytes")
        return None


def _extract_file_from_request(
    req: func.HttpRequest,
) -> Tuple[Optional[bytes], Optional[str], Optional[Dict[str, Any]]]:
    """
    Multipart field 'file', or JSON with Power Automate file blob / base64 fields.
    Returns (file_bytes, filename, json_body_if_parsed).
    """
    file_obj = req.files.get("file") if req.files else None
    if file_obj:
        return file_obj.read(), file_obj.filename, None

    body = _try_get_json_body(req)
    if not body:
        return None, None, None
    parsed = _file_bytes_from_json_dict(body)
    if not parsed:
        return None, None, body
    fb, fn = parsed
    return fb, fn, body


def _build_default_prompt_if_needed(user_goal: Optional[str]) -> str:
    if user_goal:
        return user_goal
    prompt_path = os.path.join(os.path.dirname(__file__), "prompt4.txt")
    with open(prompt_path, "r", encoding="utf-8") as pf:
        return pf.read()


def _run_unified_flow(
    file_bytes: bytes,
    filename: Optional[str],
    user_goal: Optional[str],
    skip_contract_creation: bool,
    request_id: Optional[str] = None,
) -> Dict[str, Any]:
    if not request_id:
        request_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    
    response: Dict[str, Any] = {
        "status": "in-progress",
        "message": "Processing contract...",
        "steps": {},
        "final_contract_id": None,
        "errors": [],
        "logs": [],
        "request_id": request_id,
    }
    tmp_paths: List[str] = []

    def _log(msg: str, level: int = logging.INFO) -> None:
        # Keep accumulating logs in the response while also emitting to the logger
        response["logs"].append(msg)
        if level == logging.ERROR:
            logger.error(msg)
        elif level == logging.WARNING:
            logger.warning(msg)
        else:
            logger.info(msg)

    try:
        # STEP 1: EXTRACT CONTRACT DATA (same messages as flow.py)
        _log("=" * 70)
        _log("STEP 1: EXTRACTING CONTRACT DATA")
        _log("=" * 70)

        extraction_data = None
        extracted_supplier_name = None

        try:
            logger.info(
                "STEP 1: Starting extraction",
                extra={"request_id": request_id, "uploaded_filename": filename},
            )
            user_goal_text = _build_default_prompt_if_needed(user_goal)

            suffix = os.path.splitext(filename or "")[1] or ".bin"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp_path = tmp.name
                tmp.write(file_bytes)
            tmp_paths.append(tmp_path)

            data, _schema_used = extract_dynamic(
                file_path=tmp_path,
                user_goal=user_goal_text,
                schema=None,
                auto_schema=True,
            )
            extraction_data = data

            if not extraction_data:
                raise ValueError("No data extracted from documents")

            supplier_data = extraction_data.get("supplier", {})
            extracted_supplier_name = (
                supplier_data.get("name")
                if isinstance(supplier_data, dict)
                else supplier_data
            )
            if not extracted_supplier_name:
                raise ValueError("No supplier name found in extracted data")

            response["steps"]["extraction"] = {
                "status": "success",
                "supplier_name": extracted_supplier_name,
                "extraction_keys": list(extraction_data.keys()),
            }
            _log("[OK] Extraction successful")
            _log(f"  Extracted supplier: {extracted_supplier_name}")
            _log(f"  Extracted fields: {len(extraction_data)} keys")
            _log(f"  [DEBUG] Extracted term-type: '{extraction_data.get('term-type')}' (type: {type(extraction_data.get('term-type')).__name__})")
            
            # Save API1 response (extraction data)
            # _save_api_response("api1_extraction", extraction_data, request_id)
            # _log(f"  [INFO] API1 extraction response saved to api_responses/{request_id}_api1_extraction.json")

        except Exception as e:
            logger.exception("STEP 1: Extraction failed", extra={"request_id": request_id})
            error_msg = f"Extraction failed: {str(e)}"
            _log(f"[X] {error_msg}", level=logging.ERROR)
            response["steps"]["extraction"] = {
                "status": "failed",
                "error": error_msg,
            }
            response["errors"].append(error_msg)
            response["status"] = "failed"
            response["message"] = error_msg
            return response

        # STEP 1b: APPLY CONTRACT NAMING CONVENTION
        # Build contract_name and contract_number from the raw components extracted
        # by the LLM, following the Delek naming convention rules from the PDF.
        _log("\n" + "=" * 70)
        _log("STEP 1b: APPLYING CONTRACT NAMING CONVENTION")
        _log("=" * 70)
        try:
            # Log every raw component so it is visible in terminal for debugging
            _log("  [RAW COMPONENTS FROM LLM EXTRACTION]")
            _log(f"    vendor_entity_name      = {extraction_data.get('vendor_entity_name')!r}")
            _log(f"    contract_type_raw       = {extraction_data.get('contract_type_raw')!r}")
            _log(f"    delek_business_unit_raw = {extraction_data.get('delek_business_unit_raw')!r}")
            _log(f"    effective_date_raw      = {extraction_data.get('effective_date_raw')!r}")
            _log(f"    amendment_sequence_id   = {extraction_data.get('amendment_sequence_id')!r}")

            # ----------------------------------------------------------------
            # VENDOR ENTITY
            # Priority: vendor_entity_name (raw) → supplier.name → supplier (str)
            # ----------------------------------------------------------------
            vendor_entity = extraction_data.get("vendor_entity_name") or ""
            if not vendor_entity:
                supplier_field = extraction_data.get("supplier")
                if isinstance(supplier_field, dict):
                    vendor_entity = supplier_field.get("name") or ""
                elif isinstance(supplier_field, str):
                    vendor_entity = supplier_field
            if not vendor_entity:
                vendor_entity = extracted_supplier_name or ""

            # ----------------------------------------------------------------
            # CONTRACT TYPE
            # Priority: contract_type_raw (raw) → contract-type.name → contract-type (str)
            # ----------------------------------------------------------------
            contract_type_raw = extraction_data.get("contract_type_raw") or ""
            if not contract_type_raw:
                ct_field = extraction_data.get("contract-type")
                if isinstance(ct_field, dict):
                    contract_type_raw = ct_field.get("name") or ""
                elif isinstance(ct_field, str):
                    contract_type_raw = ct_field

            # ----------------------------------------------------------------
            # BUSINESS UNIT
            # Priority: delek_business_unit_raw (raw) →
            #           contract-detail.custom-fields.business-unit.external-ref-code
            # ----------------------------------------------------------------
            bu_raw = extraction_data.get("delek_business_unit_raw") or ""
            if not bu_raw:
                cd = extraction_data.get("contract-detail") or {}
                cf = cd.get("custom-fields") or {} if isinstance(cd, dict) else {}
                bu_field = cf.get("business-unit") if isinstance(cf, dict) else None
                if isinstance(bu_field, dict):
                    bu_raw = bu_field.get("external-ref-code") or bu_field.get("name") or ""
                elif isinstance(bu_field, str):
                    bu_raw = bu_field

            # ----------------------------------------------------------------
            # EFFECTIVE DATE
            # Priority: effective_date_raw → start-date → starts →
            #           amendment-start-date → end-date → today (fallback)
            # ----------------------------------------------------------------
            effective_date_raw = (
                extraction_data.get("effective_date_raw")
                or extraction_data.get("start-date")
                or extraction_data.get("starts")
                or (
                    (extraction_data.get("contract-terms-and-renewal") or {})
                    .get("custom-fields", {})
                    .get("amendment-start-date")
                    if isinstance(extraction_data.get("contract-terms-and-renewal"), dict)
                    else None
                )
                or extraction_data.get("end-date")
                or ""
            )
            effective_date_raw = str(effective_date_raw).strip() if effective_date_raw else ""
            # Strip time/timezone portion if present (e.g. "2026-05-08T00:00:00+00:00" → "2026-05-08")
            if effective_date_raw and "T" in effective_date_raw:
                effective_date_raw = effective_date_raw.split("T")[0]
            # Last resort: use today's date so naming never fails
            if not effective_date_raw:
                effective_date_raw = datetime.now().strftime("%Y-%m-%d")
                _log(f"  [WARNING] No effective date found in document — defaulting to today: {effective_date_raw}", level=logging.WARNING)

            # ----------------------------------------------------------------
            # AMENDMENT / SEQUENCE ID
            # ----------------------------------------------------------------
            amendment_id = extraction_data.get("amendment_sequence_id") or None

            _log("  [RESOLVED]")
            _log(f"    vendor_entity      → {vendor_entity!r}")
            _log(f"    contract_type_raw  → {contract_type_raw!r}")
            _log(f"    bu_raw             → {bu_raw!r}")
            _log(f"    effective_date_raw → {effective_date_raw!r}")
            _log(f"    amendment_id       → {amendment_id!r}")

            if not vendor_entity:
                raise ValueError("vendor_entity_name is missing — cannot build contract name/number")
            if not contract_type_raw:
                raise ValueError("contract_type_raw is missing — cannot build contract name/number")
            if not effective_date_raw:
                raise ValueError("effective_date_raw is missing — cannot build contract name/number")

            # If BU was not resolved, default to "Corporate" and log a warning
            if not bu_raw:
                bu_raw = "Corporate"
                _log("  [WARNING] delek_business_unit_raw was missing — defaulting to 'Corporate'", level=logging.WARNING)

            # Map the raw contract_type string to its Coupa dropdown value for code lookup.
            _CONTRACT_TYPE_ALIAS_MAP: dict[str, str] = {
                "master services agreement": "Services Agreement",
                "master service agreement":  "Services Agreement",
                "service agreement":         "Services Agreement",
                "msa":                       "Services Agreement",
                "statement of work":         "Statement of Work",
                "sow":                       "Statement of Work",
                "non-disclosure agreement":  "NDA/CDA",
                "nda":                       "NDA/CDA",
                "cda":                       "NDA/CDA",
                "confidential disclosure agreement": "NDA/CDA",
                "professional services agreement":   "PSA",
                "master equipment agreement":        "MEA",
                "software services agreement":       "SSA",
                "master supply agreement":           "Supply Agreement",
                "master consulting agreement":       "Consulting Agreement",
                "purchase order terms and conditions": "PO T&Cs",
                "general terms and conditions":      "General T&Cs",
                "general t&cs":                      "General T&Cs",
                "carrier agreement":                 "Transportation Agreement",
                "letter of intent":                  "Letter of Intent",
                "loi":                               "Letter of Intent",
                "master goods and services agreement": "Goods and Services Agreement",
            }
            coupa_contract_type = _CONTRACT_TYPE_ALIAS_MAP.get(
                contract_type_raw.strip().lower(), contract_type_raw
            )

            generated_name   = build_contract_name(
                vendor_entity, coupa_contract_type, bu_raw,
                effective_date_raw, amendment_id
            )
            generated_number = build_contract_number(
                vendor_entity, coupa_contract_type, bu_raw,
                effective_date_raw, amendment_id
            )

            # Override whatever the LLM put in name/number with the rule-based values
            extraction_data["name"]   = generated_name
            extraction_data["number"] = generated_number

            _log("[OK] Contract naming convention applied")
            _log(f"  Contract type      : {contract_type_raw!r}  →  {coupa_contract_type!r}")
            _log(f"  Business unit      : {bu_raw!r}")
            _log(f"  Effective date     : {effective_date_raw!r}")
            _log(f"  Amendment ID       : {amendment_id!r}")
            _log(f"  Generated name     : {generated_name!r}")
            _log(f"  Generated number   : {generated_number!r}")

            response["steps"]["naming_convention"] = {
                "status": "success",
                "vendor_entity": vendor_entity,
                "contract_type_mapped": coupa_contract_type,
                "business_unit": bu_raw,
                "effective_date": effective_date_raw,
                "amendment_id": amendment_id,
                "generated_name": generated_name,
                "generated_number": generated_number,
            }

        except Exception as e:
            logger.exception("STEP 1b: Naming convention failed", extra={"request_id": request_id})
            error_msg = f"Contract naming convention failed: {str(e)}"
            _log(f"[X] {error_msg}", level=logging.WARNING)
            response["steps"]["naming_convention"] = {
                "status": "failed",
                "error": error_msg,
            }
            # Non-fatal: log the warning but continue processing.
            # The LLM-extracted name/number will remain as fallback.
            response["errors"].append(error_msg)

        # STEP 2: SUPPLIER LOOKUP
        _log("\n" + "=" * 70)
        _log("STEP 2: LOOKING UP AND VALIDATING SUPPLIER")
        _log("=" * 70)

        validated_supplier = None

        try:
            logger.info(
                "STEP 2: Starting supplier lookup",
                extra={"request_id": request_id, "extracted_supplier_name": extracted_supplier_name},
            )
            auth_handler = CoupaAuthHandler()
            supplier_api = SupplierAPI(auth_handler)

            _log(f"  Searching for supplier: {extracted_supplier_name}")
            validated_supplier = supplier_api.validate_and_get_supplier(
                extracted_supplier_name
            )

            if not validated_supplier:
                raise ValueError(
                    f"Could not find or validate supplier: {extracted_supplier_name}"
                )

            response["steps"]["supplier_lookup"] = {
                "status": "success",
                "original_name": extracted_supplier_name,
                "validated_name": validated_supplier["name"],
                "supplier_id": validated_supplier.get("id"),
            }

            _log("[OK] Supplier validation successful")
            _log(f"  Original: {extracted_supplier_name}")
            _log(f"  Validated: {validated_supplier['name']}")
            _log(f"  Supplier ID: {validated_supplier.get('id')}")
            
            # Save API2 response (supplier lookup data)
            # _save_api_response("api2_supplier", validated_supplier, request_id)
            # _log(f"  [INFO] API2 supplier response saved to api_responses/{request_id}_api2_supplier.json")

        except Exception as e:
            logger.exception("STEP 2: Supplier lookup failed", extra={"request_id": request_id})
            error_msg = f"Supplier lookup failed: {str(e)}"
            _log(f"[X] {error_msg}", level=logging.ERROR)
            response["steps"]["supplier_lookup"] = {
                "status": "failed",
                "error": error_msg,
            }
            response["errors"].append(error_msg)
            response["status"] = "failed"
            response["message"] = error_msg
            return response

        # STEP 3: ENRICH DATA
        _log("\n" + "=" * 70)
        _log("STEP 3: ENRICHING DATA WITH VALIDATED SUPPLIER")
        _log("=" * 70)

        try:
            logger.info("STEP 3: Starting data enrichment", extra={"request_id": request_id})

            # supplier may be a plain string (just the name) or a dict — normalise to dict
            existing_supplier = extraction_data.get("supplier")
            if isinstance(existing_supplier, str):
                extraction_data["supplier"] = {"name": existing_supplier}
            elif not isinstance(existing_supplier, dict):
                extraction_data["supplier"] = {}

            extraction_data["supplier"]["name"] = validated_supplier["name"]
            if validated_supplier.get("id"):
                extraction_data["supplier"]["id"] = validated_supplier["id"]

            # owner may also be a plain string — normalise to dict
            existing_owner = extraction_data.get("owner")
            if isinstance(existing_owner, str):
                extraction_data["owner"] = {"name": existing_owner}
            elif not isinstance(existing_owner, dict):
                extraction_data["owner"] = {}
            if validated_supplier.get("id"):
                extraction_data["owner"]["id"] = validated_supplier["id"]
                _log(f"  Set owner ID: {validated_supplier['id']}")

            if "contract-parties" in extraction_data and isinstance(
                extraction_data["contract-parties"], list
            ):
                for party in extraction_data["contract-parties"]:
                    if party.get("party-directionality") == "our_party":
                        entity_name = party.get("entity-name", "").upper()
                        if "DELEK" in entity_name:
                            if "legal-entity" not in party:
                                party["legal-entity"] = {}
                            party["legal-entity"]["id"] = 28
                            _log(
                                f"  Set legal-entity ID to 28 for Delek entity: {party.get('entity-name')}"
                            )

            allowed_term_types = ["fixed", "auto_renew", "perpetual"]
            current_term_type = extraction_data.get("term-type")

            if current_term_type not in allowed_term_types and current_term_type is not None and current_term_type != "":
                _log(
                    f"  [WARNING] Invalid term-type '{current_term_type}' (not in allowed values). "
                    f"Allowed: {allowed_term_types}. Setting to None."
                )
                extraction_data["term-type"] = None
            elif current_term_type in allowed_term_types:
                _log(f"  [OK] term-type is valid: '{current_term_type}'")

            # Resolve contract-type id from Coupa so the payload has {"id": <int>}
            # Sending only {"name": "..."} causes Coupa to return a nil object
            # server-side → NoMethodError: undefined method `active_for_flavor?' for nil
            ct_field = extraction_data.get("contract-type")
            if isinstance(ct_field, dict):
                ct_name = ct_field.get("name") or ""
            elif isinstance(ct_field, str):
                ct_name = ct_field.strip()
                extraction_data["contract-type"] = {"name": ct_name}
            else:
                ct_name = ""

            if not ct_name:
                _log("  [WARNING] contract-type name is empty — defaulting to 'Other'")
                ct_name = "Other"
                extraction_data["contract-type"] = {"name": ct_name}

            _log(f"  Looking up contract-type ID for: {ct_name!r}")
            _ct_api = ContractAPI(auth_handler)
            ct_id = _ct_api.get_contract_type_id(ct_name)

            if ct_id:
                extraction_data["contract-type"] = {"id": ct_id, "name": ct_name}
                _log(f"  [OK] contract-type resolved: name={ct_name!r} id={ct_id}")
            else:
                # ID not found — log all available types for debugging.
                # Do NOT raise here — let Coupa return the error so the logs
                # show exactly which name it couldn't match.
                available = list(_ct_api._contract_type_cache.keys())
                _log(f"  [WARNING] contract-type ID not found for {ct_name!r}")
                _log(f"  [WARNING] Available types fetched from Coupa: {available}")
                _log(f"  [WARNING] Sending name-only — this may cause a 400 error.")
                # Keep the dict shape so Coupa at least receives a valid object type
                extraction_data["contract-type"] = {"name": ct_name}

            # currency: "USD" → {"code": "USD"}
            cur = extraction_data.get("currency")
            if isinstance(cur, str) and cur.strip():
                extraction_data["currency"] = {"code": cur.strip()}
                _log(f"  [SANITIZE] currency string → object: {extraction_data['currency']}")
            elif not isinstance(cur, dict) or not cur:
                extraction_data["currency"] = {"code": "USD"}
                _log("  [SANITIZE] currency missing/invalid → defaulted to USD")

            # payment-term: "Net30" → {"code": "Net30"}
            pt = extraction_data.get("payment-term")
            if isinstance(pt, str) and pt.strip():
                extraction_data["payment-term"] = {"code": pt.strip()}
                _log(f"  [SANITIZE] payment-term string → object: {extraction_data['payment-term']}")
            elif isinstance(pt, dict) and not pt.get("code"):
                extraction_data["payment-term"] = None
                _log("  [SANITIZE] payment-term empty dict → None")

            # contract-type: already handled above; double-check it's a dict
            ct = extraction_data.get("contract-type")
            if isinstance(ct, str) and ct.strip():
                extraction_data["contract-type"] = {"name": ct.strip()}
                _log(f"  [SANITIZE] contract-type string → object: {extraction_data['contract-type']}")

            # business-unit inside contract-detail.custom-fields:
            # "Corporate" → {"external-ref-code": "Corporate"}
            cd = extraction_data.get("contract-detail")
            if isinstance(cd, dict):
                cf = cd.get("custom-fields")
                if isinstance(cf, dict):
                    bu = cf.get("business-unit")
                    if isinstance(bu, str) and bu.strip():
                        cf["business-unit"] = {"external-ref-code": bu.strip()}
                        _log(f"  [SANITIZE] business-unit string → object: {cf['business-unit']}")
                    elif bu is None:
                        cf["business-unit"] = {"external-ref-code": "Corporate"}
                        _log("  [SANITIZE] business-unit None → defaulted to Corporate")

            # sc-counterparts: "value" → {"external-ref-code": "value"}
            crr = extraction_data.get("contract-relationship-and-reporting")
            if isinstance(crr, dict):
                crr_cf = crr.get("custom-fields")
                if isinstance(crr_cf, dict):
                    sc = crr_cf.get("sc-counterparts")
                    if isinstance(sc, str) and sc.strip():
                        crr_cf["sc-counterparts"] = {"external-ref-code": sc.strip()}
                        _log(f"  [SANITIZE] sc-counterparts string → object")
                    # stakeholders: "value" → [{"external-ref-code": "value"}]
                    sh = crr_cf.get("stakeholders")
                    if isinstance(sh, str) and sh.strip():
                        crr_cf["stakeholders"] = [{"external-ref-code": sh.strip()}]
                        _log(f"  [SANITIZE] stakeholders string → array of objects")

            # contract-parties: ensure each legal-entity is a dict with id
            cp_list = extraction_data.get("contract-parties")
            if isinstance(cp_list, list):
                for party in cp_list:
                    if not isinstance(party, dict):
                        continue
                    le = party.get("legal-entity")
                    if isinstance(le, str):
                        party["legal-entity"] = {"id": 28}
                        _log(f"  [SANITIZE] legal-entity string → default id 28")
                    elif not isinstance(le, dict) or not le.get("id"):
                        party["legal-entity"] = {"id": 28}
                        _log(f"  [SANITIZE] legal-entity missing/no id → default id 28")

            # term-type: Coupa requires exactly "fixed", "auto_renew", "perpetual"
            # prompt says "Fixed"/"Auto Renew"/"Perpetual" — normalize to API values
            _TERM_TYPE_MAP = {
                "fixed": "fixed",
                "auto renew": "auto_renew",
                "auto_renew": "auto_renew",
                "auto-renew": "auto_renew",
                "perpetual": "perpetual",
            }
            tt = extraction_data.get("term-type")
            if isinstance(tt, str):
                normalized_tt = _TERM_TYPE_MAP.get(tt.strip().lower())
                if normalized_tt:
                    extraction_data["term-type"] = normalized_tt
                    _log(f"  [SANITIZE] term-type '{tt}' → '{normalized_tt}'")
                else:
                    extraction_data["term-type"] = None
                    _log(f"  [SANITIZE] term-type '{tt}' unrecognized → None")

            _log("[OK] Data enriched with validated supplier")
            _log(f"  Updated supplier name: {validated_supplier['name']}")

        except Exception as e:
            logger.exception("STEP 3: Data enrichment failed", extra={"request_id": request_id})
            error_msg = f"Data enrichment failed: {str(e)}"
            _log(f"[X] {error_msg}", level=logging.ERROR)
            response["errors"].append(error_msg)

        # STEP 4: CONTRACT CREATION (optional)
        if skip_contract_creation:
            _log("\n" + "=" * 70)
            _log("STEP 4: SKIPPED (skip_contract_creation=True)")
            _log("=" * 70)
            response["steps"]["contract_creation"] = {
                "status": "skipped",
                "message": "Contract creation skipped by user",
            }
        else:
            _log("\n" + "=" * 70)
            _log("STEP 4: CREATING CONTRACT IN COUPA")
            _log("=" * 70)

            try:
                logger.info("STEP 4: Starting contract creation", extra={"request_id": request_id})
                contract_api = ContractAPI(auth_handler)

                contract_api.validate_payload(extraction_data)

                _log(f"  Creating contract: {extraction_data.get('number')}")
                _log(f"  Contract name: {extraction_data.get('name')}")
                _log(f"  [DEBUG] term-type value: '{extraction_data.get('term-type')}' (type: {type(extraction_data.get('term-type')).__name__})")
                
                # Ensure term-type key exists and has a valid value
                # Check both "term-type" and "term_type" keys (in case extraction uses underscore)
                term_type_value = extraction_data.get("term-type") or extraction_data.get("term_type")
                _log(f"  [DEBUG] term_type_value found: '{term_type_value}'")
                
                allowed_term_types = ["fixed", "auto_renew", "perpetual"]
                if term_type_value not in allowed_term_types and term_type_value is not None and term_type_value != "":
                    _log(f"  [CRITICAL] term-type '{term_type_value}' is invalid! Forcing to None.")
                    extraction_data["term-type"] = None
                else:
                    # Ensure the key is "term-type" (with hyphen, not underscore)
                    if "term_type" in extraction_data and "term-type" not in extraction_data:
                        extraction_data["term-type"] = extraction_data.pop("term_type")
                        _log(f"  [INFO] Renamed term_type to term-type")
                    
                    if term_type_value:
                        _log(f"  [OK] term-type is valid: '{term_type_value}'")

                # Log the final payload for debugging
                _log(f"  [DEBUG] Final payload keys: {list(extraction_data.keys())}")
                _log(f"  [DEBUG] Final term-type in payload: '{extraction_data.get('term-type')}'")
                _log(f"  [DEBUG] contract-type in payload: {extraction_data.get('contract-type')}")
                _log(f"  [DEBUG] supplier in payload: {extraction_data.get('supplier')}")
                _log(f"  [DEBUG] currency in payload: {extraction_data.get('currency')}")
                _log(f"  [DEBUG] payment-term in payload: {extraction_data.get('payment-term')}")

                creation_response = contract_api.create_contract(extraction_data)

                contract_id = creation_response.get("id") or creation_response.get(
                    "contract_id"
                )
                contract_number = extraction_data.get("number")

                response["steps"]["contract_creation"] = {
                    "status": "success",
                    "contract_id": contract_id,
                    "contract_number": contract_number,
                    "response_keys": list(creation_response.keys()),
                }
                response["final_contract_id"] = contract_id

                _log("[OK] Contract created successfully")
                _log(f"  Contract ID: {contract_id}")
                _log(f"  Contract Number: {contract_number}")

                # STEP 5: Upload original file as Coupa contract attachment (multipart: attachment[file], etc.)
                _log("\n" + "=" * 70)
                _log("STEP 5: UPLOADING CONTRACT ATTACHMENT")
                _log("=" * 70)
                try:
                    if not contract_id:
                        raise ValueError("No contract id returned; cannot upload attachment")
                    if not tmp_paths:
                        raise ValueError("No temp file available for attachment upload")
                    source_path = tmp_paths[0]
                    real_filename = (
                        (filename and str(filename).strip())
                        or os.path.basename(source_path)
                        or "contract_document"
                    )
                    logger.info(
                        "STEP 5: Uploading contract attachment",
                        extra={
                            "request_id": request_id,
                            "contract_id": contract_id,
                            "description": real_filename,
                            "upload_filename": real_filename,
                        },
                    )
                    attach_resp = contract_api.upload_contract_attachment(
                        contract_id,
                        source_path,
                        description=real_filename,
                        upload_filename=real_filename,
                    )
                    response["steps"]["attachment_upload"] = {
                        "status": "success",
                        "filename": real_filename,
                        "description": real_filename,
                        "response_keys": list(attach_resp.keys())
                        if isinstance(attach_resp, dict)
                        else [],
                    }
                    _log("[OK] Contract attachment uploaded")
                    _log(f"  File name: {real_filename}")
                    # if isinstance(attach_resp, dict):
                    #     _save_api_response(
                    #         "api3b_attachment", attach_resp, request_id
                    #     )
                    #     _log(
                    #         f"  [INFO] Attachment response saved to api_responses/{request_id}_api3b_attachment.json"
                    #     )
                except Exception as att_e:
                    logger.exception(
                        "STEP 5: Attachment upload failed",
                        extra={"request_id": request_id},
                    )
                    error_msg = f"Attachment upload failed: {str(att_e)}"
                    _log(f"[X] {error_msg}", level=logging.ERROR)
                    response["steps"]["attachment_upload"] = {
                        "status": "failed",
                        "error": error_msg,
                    }
                    response["errors"].append(error_msg)

            except Exception as e:
                logger.exception("STEP 4: Contract creation failed", extra={"request_id": request_id})
                error_msg = f"Contract creation failed: {str(e)}"
                _log(f"[X] {error_msg}", level=logging.ERROR)
                response["steps"]["contract_creation"] = {
                    "status": "failed",
                    "error": error_msg,
                }
                response["errors"].append(error_msg)
                response["status"] = "partial-success"

        # FINAL
        if response["errors"]:
            response["status"] = (
                "partial-success" if response["final_contract_id"] else "failed"
            )
            response["message"] = (
                f"Process completed with {len(response['errors'])} error(s)"
            )
        else:
            response["status"] = "success"
            response["message"] = "Contract processed successfully"

        _log("\n" + "=" * 70)
        _log("PROCESS COMPLETE")
        _log("=" * 70)
        _log(f"Status: {response['status']}")
        _log(f"Errors: {len(response['errors'])}")
        return response

    except Exception as e:
        logger.exception("Unexpected error in unified flow", extra={"request_id": request_id})
        error_msg = f"Unexpected error: {str(e)}"
        _log(f"[X] {error_msg}", level=logging.ERROR)
        response["status"] = "failed"
        response["message"] = error_msg
        response["errors"].append(error_msg)
        return response

    finally:
        for p in tmp_paths:
            try:
                os.remove(p)
            except OSError:
                pass


@app.route(route="health", methods=["GET"])
def health(req: func.HttpRequest) -> func.HttpResponse:
    logger.info("Health check called")
    return _json_response(
        {"status": "ok", "service": "Unified Contract Processing Function App v2"}
    )


@app.route(route="process-contract", methods=["POST"])
def process_contract(req: func.HttpRequest) -> func.HttpResponse:
    request_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    logger.info("process-contract called", extra={"request_id": request_id})
    try:
        file_bytes, filename, body_json = _extract_file_from_request(req)
        if not file_bytes:
            logger.warning(
                "process-contract missing file",
                extra={"request_id": request_id},
            )
            return _json_response(
                {
                    "error": "Missing file: use multipart form field 'file', or JSON with "
                    "Power Automate format ($content + $content-type), nested 'file' object, "
                    "or flat base64 fields fileContent / fileBase64 / file_base64.",
                },
                400,
            )

        if req.files and req.files.get("file"):
            user_goal = req.form.get("user_goal") if req.form else None
            skip_contract_creation = _parse_bool(
                req.form.get("skip_contract_creation") if req.form else None,
                default=False,
            )
        else:
            user_goal = body_json.get("user_goal") if body_json else None
            skip_contract_creation = _parse_bool_json(
                body_json.get("skip_contract_creation") if body_json else None,
                default=False,
            )

        logger.info(
            "process-contract starting unified flow",
            extra={
                "request_id": request_id,
                "uploaded_filename": filename,
                "skip_contract_creation": skip_contract_creation,
            },
        )
        result = _run_unified_flow(
            file_bytes=file_bytes,
            filename=filename,
            user_goal=user_goal,
            skip_contract_creation=skip_contract_creation,
            request_id=request_id,
        )
        status_code = 200 if result.get("status") != "failed" else 400
        logger.info(
            "process-contract completed",
            extra={"request_id": request_id, "result_status": result.get("status")},
        )
        return _json_response(result, status_code)
    except Exception as e:
        logger.exception("process-contract failed", extra={"request_id": request_id})
        return _json_response({"status": "failed", "message": str(e), "request_id": request_id}, 400)


@app.route(route="extract-only", methods=["POST"])
def extract_only(req: func.HttpRequest) -> func.HttpResponse:
    request_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    logger.info("extract-only called", extra={"request_id": request_id})
    tmp_paths: List[str] = []
    try:
        file_bytes, filename, body_json = _extract_file_from_request(req)
        if not file_bytes:
            logger.warning(
                "extract-only missing file",
                extra={"request_id": request_id},
            )
            return _json_response(
                {
                    "error": "Missing file: use multipart form field 'file', or JSON with "
                    "Power Automate format ($content + $content-type), nested 'file' object, "
                    "or flat base64 fields fileContent / fileBase64 / file_base64.",
                },
                400,
            )

        if req.files and req.files.get("file"):
            user_goal = req.form.get("user_goal") if req.form else None
        else:
            user_goal = body_json.get("user_goal") if body_json else None
        if not user_goal:
            logger.warning(
                "extract-only missing user_goal",
                extra={"request_id": request_id},
            )
            return _json_response({"error": "Missing required form field: user_goal"}, 400)

        suffix = os.path.splitext(filename or "")[1] or ".bin"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp_path = tmp.name
            tmp.write(file_bytes)
        tmp_paths.append(tmp_path)

        logger.info(
            "extract-only starting extraction",
            extra={"request_id": request_id, "uploaded_filename": filename},
        )
        data, schema_used = extract_dynamic(
            file_path=tmp_path,
            user_goal=user_goal,
            schema=None,
            auto_schema=True,
        )
        logger.info(
            "extract-only completed",
            extra={"request_id": request_id},
        )
        return _json_response(
            {"status": "success", "data": data, "schema_used": schema_used}
        )
    except Exception as e:
        logger.exception("extract-only failed", extra={"request_id": request_id})
        return _json_response({"status": "failed", "message": str(e), "request_id": request_id}, 400)
    finally:
        for p in tmp_paths:
            try:
                os.remove(p)
            except OSError:
                logger.warning(
                    "Failed to remove temporary file in extract-only",
                    extra={"request_id": request_id, "path": p},
                )


@app.route(route="supplier-lookup", methods=["GET"])
def supplier_lookup(req: func.HttpRequest) -> func.HttpResponse:
    request_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    logger.info("supplier-lookup called", extra={"request_id": request_id})
    try:
        supplier_name = req.params.get("supplier_name")
        if not supplier_name:
            logger.warning(
                "supplier-lookup missing supplier_name",
                extra={"request_id": request_id},
            )
            return _json_response(
                {"error": "Missing required query param: supplier_name"}, 400
            )

        auth_handler = CoupaAuthHandler()
        supplier_api = SupplierAPI(auth_handler)
        validated_supplier = supplier_api.validate_and_get_supplier(supplier_name)
        if not validated_supplier:
            logger.info(
                "supplier-lookup supplier not found",
                extra={"request_id": request_id, "supplier_name": supplier_name},
            )
            return _json_response({"error": f"Supplier not found: {supplier_name}"}, 404)

        logger.info(
            "supplier-lookup successful",
            extra={
                "request_id": request_id,
                "supplier_name": supplier_name,
                "validated_supplier_id": validated_supplier.get("id"),
            },
        )
        return _json_response(
            {
                "status": "success",
                "original_name": supplier_name,
                "validated_supplier": validated_supplier,
            }
        )
    except Exception as e:
        logger.exception("supplier-lookup failed", extra={"request_id": request_id})
        return _json_response({"status": "failed", "message": str(e), "request_id": request_id}, 400)
