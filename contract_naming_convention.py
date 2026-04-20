"""
Contract Naming Convention
==========================
Source: "Contract Naming Convention" PDF (Delek US / Coupa)

This module stores all lookup tables from the client PDF and exposes
two public helpers:

    build_contract_name(...)   →  "Vendor Entity_Contract Type_BU_MM.DD.YYYY[_AMEND]"
    build_contract_number(...) →  "VENCTYBUMMDDYYYY[AMEND]"  (all caps, no spaces)

Convention rules (from PDF)
----------------------------
Contract #  (abbreviations, ALL CAPS, NO spaces):
    <VendorPrefix3chars><ContractTypeCode><BUCode><MMDDYYYY>[<AmendmentID>]

Contract Name (spelled out, underscores between segments):
    <Vendor Entity>_<Contract Type Full Name>_<BU Label>_<MM.DD.YYYY>[_<AmendmentID>]

Where:
  - Vendor Entity  : first 3 letters of vendor/supplier name (uppercased) for #,
                     full vendor name (as-is) for the Name
  - Contract Type  : code from CONTRACT_TYPE_CODES for #,
                     full display name from CONTRACT_TYPE_DISPLAY for Name
  - BU             : code from BUSINESS_UNIT_CODES for #,
                     label from BUSINESS_UNIT_LABELS for Name
  - Effective Date : MMDDYYYY (no separators) for #, MM.DD.YYYY for Name
  - Amendment/Seq  : appended as-is if provided (e.g. AMD1, TRM, A, B)

Examples from PDF:
  Apache Industrial_Master Services Agreement_Big Spring_12.15.2023
  APAMSABSR12152023
  MetTel_SOW_Corporate_01.10.2024_A
  METSOWCRP01102024A
  Smith Tank and Steel_MSA_Logistics_11.20.2023_AMD1
  SMIMSADKL11202023AMD1
"""

from __future__ import annotations

import re
from typing import Optional


# ---------------------------------------------------------------------------
# TABLE 1 — Contract Type  (Image 4 from PDF)
# Key   = Coupa contract_type dropdown value (exact match)
# Value = abbreviation code used in contract number / contract name
# ---------------------------------------------------------------------------
CONTRACT_TYPE_CODES: dict[str, str] = {
    "Asset Sale/ Purchase Agreement":   "AST",
    "Consulting Agreement":             "CSA",
    "Employment Agreement":             "EMA",
    "Facilities Agreement":             "FCA",
    "Formal Correspondence":            "FCR",
    "General T&Cs":                     "GTC",
    "Goods Agreement":                  "MGA",
    "Goods and Services Agreement":     "MGS",
    "Guaranty":                         "GTY",
    "IT/OT Hardware & Software":        "ITA",
    "Lease Agreement":                  "LSA",
    "Letter of Intent":                 "LOI",
    "MEA":                              "MEA",
    "NDA/CDA":                          "NDA",
    "Order Form":                       "ORF",
    "Other":                            "OTR",
    "Pricing Agreement":                "PRC",
    "PSA":                              "PSA",
    "Real Estate Agreement":            "REA",
    "Rebate Agreement":                 "RBT",
    "Rental Agreement":                 "RNT",
    "Services Agreement":               "MSA",
    "SSA":                              "SSA",
    "Statement of Work":                "SOW",
    "Subscription":                     "SUB",
    "Supply Agreement":                 "SPL",
    "Transportation Agreement":         "TSA",
    # Legacy / alternative names kept for robustness
    "Subscription Renewal (No Signature)": "SUB",
    "PO T&Cs":                          "GTC",
    "Multi-Entity Agreement":           "MEA",
}

# Human-readable label used in the Contract Name (spelled-out segment).
# For most types this matches the PDF's full name; a few types use their
# short-form because that is what the examples show (e.g. SOW, MSA).
CONTRACT_TYPE_DISPLAY: dict[str, str] = {
    "Asset Sale/ Purchase Agreement":      "Asset Sale Purchase Agreement",
    "Consulting Agreement":                "Consulting Agreement",
    "Employment Agreement":                "Employment Agreement",
    "Facilities Agreement":                "Facilities Agreement",
    "Formal Correspondence":               "Formal Correspondence",
    "General T&Cs":                        "General T&Cs",
    "Goods Agreement":                     "Goods Agreement",
    "Goods and Services Agreement":        "Goods and Services Agreement",
    "Guaranty":                            "Guaranty",
    "IT/OT Hardware & Software":           "IT OT Hardware and Software",
    "Lease Agreement":                     "Lease Agreement",
    "Letter of Intent":                    "Letter of Intent",
    "MEA":                                 "MEA",
    "NDA/CDA":                             "NDA",
    "Order Form":                          "Order Form",
    "Other":                               "Other",
    "Pricing Agreement":                   "Pricing Agreement",
    "PSA":                                 "PSA",
    "Real Estate Agreement":               "Real Estate Agreement",
    "Rebate Agreement":                    "Rebate Agreement",
    "Rental Agreement":                    "Rental Agreement",
    "Services Agreement":                  "Master Services Agreement",
    "SSA":                                 "SSA",
    "Statement of Work":                   "SOW",
    "Subscription":                        "Subscription",
    "Supply Agreement":                    "Supply Agreement",
    "Transportation Agreement":            "Transportation Agreement",
    "Subscription Renewal (No Signature)": "Subscription",
    "PO T&Cs":                             "PO T&Cs",
    "Multi-Entity Agreement":              "MEA",
}


# ---------------------------------------------------------------------------
# TABLE 2 — Delek Business Unit  (Image 3 from PDF)
# Key   = business unit / sub-business unit name (lower-cased for matching)
# Value = (code, display_label)
#   code          → used in Contract #
#   display_label → used in Contract Name
# ---------------------------------------------------------------------------
_BU_TABLE: list[tuple[str, str, str]] = [
    # (lookup_name_lower,         code,  display_label)
    ("commercial",                "COM", "Commercial"),
    ("corporate",                 "CRP", "Corporate"),
    ("corp",                      "CRP", "Corporate"),
    ("dk innovation",             "DKI", "DK Innovation"),
    ("logistics",                 "DKL", "Logistics"),
    ("transportation",            "TRT", "Transportation"),
    ("refinery - all",            "REF", "Refinery ALL"),
    ("refinery-all",              "REF", "Refinery ALL"),
    ("refinery all",              "REF", "Refinery ALL"),
    ("refining",                  "REF", "Refinery ALL"),
    ("refineries",                "REF", "Refinery ALL"),
    ("refinery - big spring",     "BSR", "Big Spring"),
    ("refinery-big spring",       "BSR", "Big Spring"),
    ("big spring",                "BSR", "Big Spring"),
    ("big spring refinery",       "BSR", "Big Spring"),
    ("refinery - el dorado",      "EDR", "El Dorado"),
    ("refinery-el dorado",        "EDR", "El Dorado"),
    ("el dorado",                 "EDR", "El Dorado"),
    ("refinery - krotz springs",  "KSR", "Krotz Springs"),
    ("refinery-krotz springs",    "KSR", "Krotz Springs"),
    ("krotz springs",             "KSR", "Krotz Springs"),
    ("refinery - tyler",          "TYR", "Tyler"),
    ("refinery-tyler",            "TYR", "Tyler"),
    ("tyler",                     "TYR", "Tyler"),
    ("renewables - all",          "RWA", "Renewables"),
    ("renewables-all",            "RWA", "Renewables"),
    ("renewables all",            "RWA", "Renewables"),
    ("renewables",                "RWA", "Renewables"),
    ("renewables cleburne",       "RCL", "Renewables Cleburne"),
    ("cleburne",                  "RCL", "Renewables Cleburne"),
    ("renewables crossett",       "RCR", "Renewables Crossett"),
    ("crossett",                  "RCR", "Renewables Crossett"),
    ("renewables new albany",     "RNA", "Renewables New Albany"),
    ("new albany",                "RNA", "Renewables New Albany"),
    ("retail all",                "RTA", "Retail All"),
    ("retail",                    "RTA", "Retail All"),
]

# Build fast lookup dicts from the table above
BUSINESS_UNIT_CODES: dict[str, str] = {row[0]: row[1] for row in _BU_TABLE}
BUSINESS_UNIT_LABELS: dict[str, str] = {row[0]: row[2] for row in _BU_TABLE}


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _normalise(text: str) -> str:
    """Lower-case and strip a string for fuzzy matching."""
    return text.strip().lower()


def _vendor_prefix(vendor_name: str) -> str:
    """Return first 3 uppercase letters of vendor name (letters only)."""
    letters = re.sub(r"[^A-Za-z]", "", vendor_name)
    return letters[:3].upper() if len(letters) >= 3 else letters.upper().ljust(3, "X")


def _lookup_bu(bu_raw: str) -> tuple[str, str]:
    """
    Return (bu_code, bu_display_label) for a raw BU string.
    Tries exact match first, then substring match on the lookup table.
    Falls back to (bu_raw_uppercased, bu_raw) if nothing matches.
    """
    key = _normalise(bu_raw)

    # 1. Exact match
    if key in BUSINESS_UNIT_CODES:
        return BUSINESS_UNIT_CODES[key], BUSINESS_UNIT_LABELS[key]

    # 2. Substring match — check if any known key is contained in the input
    for lookup_key in sorted(BUSINESS_UNIT_CODES.keys(), key=len, reverse=True):
        if lookup_key in key:
            return BUSINESS_UNIT_CODES[lookup_key], BUSINESS_UNIT_LABELS[lookup_key]

    # 3. Reverse — check if the input is contained in any known key
    for lookup_key in sorted(BUSINESS_UNIT_CODES.keys(), key=len, reverse=True):
        if key in lookup_key:
            return BUSINESS_UNIT_CODES[lookup_key], BUSINESS_UNIT_LABELS[lookup_key]

    # Fallback: return raw values
    return bu_raw.upper()[:6], bu_raw.title()


def _lookup_contract_type(contract_type_coupa: str) -> tuple[str, str]:
    """
    Return (type_code, type_display) for a Coupa contract_type value.
    Falls back to (contract_type_coupa[:3].upper(), contract_type_coupa).
    """
    if contract_type_coupa in CONTRACT_TYPE_CODES:
        code = CONTRACT_TYPE_CODES[contract_type_coupa]
        display = CONTRACT_TYPE_DISPLAY.get(contract_type_coupa, contract_type_coupa)
        return code, display

    # Fallback
    return contract_type_coupa[:3].upper(), contract_type_coupa


def _format_date_for_name(date_str: str) -> str:
    """
    Convert a date string to MM.DD.YYYY format for Contract Name.
    Accepts:
      - YYYY-MM-DD                    e.g. 2023-12-15
      - YYYY-MM-DDTHH:MM:SS+00:00     e.g. 2026-05-08T00:00:00+00:00
      - MM/DD/YYYY or MM-DD-YYYY      e.g. 12/15/2023
      - MMDDYYYY                      e.g. 12152023
      - MM.DD.YYYY                    e.g. 12.15.2023
      - Written: "December 15, 2023" / "March 31st, 2026" / "31 March 2026"
    """
    date_str = date_str.strip()

    _MONTHS = {
        "january": "01", "february": "02", "march": "03", "april": "04",
        "may": "05", "june": "06", "july": "07", "august": "08",
        "september": "09", "october": "10", "november": "11", "december": "12",
        "jan": "01", "feb": "02", "mar": "03", "apr": "04",
        "jun": "06", "jul": "07", "aug": "08",
        "sep": "09", "oct": "10", "nov": "11", "dec": "12",
    }

    # Already MM.DD.YYYY
    if re.match(r"^\d{2}\.\d{2}\.\d{4}$", date_str):
        return date_str

    # ISO datetime: YYYY-MM-DDTHH:MM:SS...
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})T", date_str)
    if m:
        return f"{m.group(2)}.{m.group(3)}.{m.group(1)}"

    # YYYY-MM-DD
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", date_str)
    if m:
        return f"{m.group(2)}.{m.group(3)}.{m.group(1)}"

    # MM/DD/YYYY or MM-DD-YYYY
    m = re.match(r"^(\d{1,2})[/\-](\d{1,2})[/\-](\d{4})$", date_str)
    if m:
        return f"{m.group(1).zfill(2)}.{m.group(2).zfill(2)}.{m.group(3)}"

    # MMDDYYYY (8 digits)
    m = re.match(r"^(\d{2})(\d{2})(\d{4})$", date_str)
    if m:
        return f"{m.group(1)}.{m.group(2)}.{m.group(3)}"

    # Written-out: "December 15, 2023" / "March 31st, 2026" / "Dec 15 2023"
    # Strip ordinal suffixes: 1st 2nd 3rd 4th ... 31st
    cleaned = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", date_str, flags=re.IGNORECASE)
    # "Month DD, YYYY"  or  "Month DD YYYY"
    m = re.match(
        r"^([A-Za-z]+)\s+(\d{1,2})[,\s]+(\d{4})$", cleaned.strip()
    )
    if m:
        month_name = m.group(1).lower()
        month_num = _MONTHS.get(month_name)
        if month_num:
            return f"{month_num}.{m.group(2).zfill(2)}.{m.group(3)}"

    # Written-out: "DD Month YYYY"  e.g. "31 March 2026"
    m = re.match(r"^(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})$", cleaned.strip())
    if m:
        month_name = m.group(2).lower()
        month_num = _MONTHS.get(month_name)
        if month_num:
            return f"{month_num}.{m.group(1).zfill(2)}.{m.group(3)}"

    # Fallback — return as-is
    return date_str


def _format_date_for_number(date_str: str) -> str:
    """
    Convert a date string to MMDDYYYY (no separators) for Contract #.
    Always routes through _format_date_for_name first to normalise,
    then strips all non-digit characters.
    """
    normalised = _format_date_for_name(date_str)   # → MM.DD.YYYY
    digits_only = re.sub(r"\D", "", normalised)     # strip everything except digits
    return digits_only


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_contract_name(
    vendor_entity: str,
    contract_type_coupa: str,
    delek_business_unit: str,
    effective_date: str,
    amendment_sequence_id: Optional[str] = None,
) -> str:
    """
    Build the human-readable Contract Name per Delek naming convention.

    Format:
        <Vendor Entity>_<Contract Type>_<BU Label>_<MM.DD.YYYY>[_<AmendmentID>]

    Args:
        vendor_entity        : Full vendor / supplier name (e.g. "Apache Industrial")
        contract_type_coupa  : Coupa contract_type dropdown value
                               (e.g. "Services Agreement")
        delek_business_unit  : BU or sub-BU name (e.g. "Big Spring", "Corporate")
        effective_date       : Date in any common format (YYYY-MM-DD, MM/DD/YYYY, etc.)
        amendment_sequence_id: Optional amendment tag (e.g. "AMD1", "TRM", "A")

    Returns:
        Formatted contract name string, max 100 chars (Coupa limit).

    Examples:
        >>> build_contract_name("Apache Industrial", "Services Agreement",
        ...                     "Big Spring", "2023-12-15")
        'Apache Industrial_Master Services Agreement_Big Spring_12.15.2023'

        >>> build_contract_name("MetTel", "Statement of Work",
        ...                     "Corporate", "2024-01-10", "A")
        'MetTel_SOW_Corporate_01.10.2024_A'
    """
    _, type_display = _lookup_contract_type(contract_type_coupa)
    _, bu_label = _lookup_bu(delek_business_unit)
    date_part = _format_date_for_name(effective_date)

    parts = [
        vendor_entity.strip(),
        type_display,
        bu_label,
        date_part,
    ]
    if amendment_sequence_id and str(amendment_sequence_id).strip():
        parts.append(str(amendment_sequence_id).strip())

    name = "_".join(parts)
    return name[:100]   # Coupa hard limit


def build_contract_number(
    vendor_entity: str,
    contract_type_coupa: str,
    delek_business_unit: str,
    effective_date: str,
    amendment_sequence_id: Optional[str] = None,
) -> str:
    """
    Build the abbreviated Contract # per Delek naming convention.

    Format (all caps, no spaces or separators):
        <VEN><TYPE_CODE><BU_CODE><MMDDYYYY>[<AmendmentID>]

    Where <VEN> = first 3 letters of vendor name (uppercase).

    Args:
        vendor_entity        : Full vendor / supplier name (e.g. "Apache Industrial")
        contract_type_coupa  : Coupa contract_type dropdown value
        delek_business_unit  : BU or sub-BU name
        effective_date       : Date in any common format
        amendment_sequence_id: Optional amendment tag (e.g. "AMD1", "TRM", "A")

    Returns:
        Formatted contract number string, max 50 chars (Coupa limit).

    Examples:
        >>> build_contract_number("Apache Industrial", "Services Agreement",
        ...                       "Big Spring", "2023-12-15")
        'APAMSABSR12152023'

        >>> build_contract_number("MetTel", "Statement of Work",
        ...                       "Corporate", "2024-01-10", "A")
        'METSOWCRP01102024A'
    """
    vendor_prefix = _vendor_prefix(vendor_entity)
    type_code, _ = _lookup_contract_type(contract_type_coupa)
    bu_code, _ = _lookup_bu(delek_business_unit)
    date_part = _format_date_for_number(effective_date)

    number = f"{vendor_prefix}{type_code}{bu_code}{date_part}"
    if amendment_sequence_id and str(amendment_sequence_id).strip():
        number += str(amendment_sequence_id).strip().upper()

    return number[:50]   # Coupa hard limit
