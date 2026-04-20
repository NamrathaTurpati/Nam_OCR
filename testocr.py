import base64
import json
import mimetypes
import os
from typing import Any, Dict, List, Optional, Tuple, Union

from dotenv import load_dotenv
from openai import AzureOpenAI
import fitz  # PyMuPDF

# Load env from both repo root (cwd) and package folder (if present).
try:
    from pathlib import Path

    load_dotenv(dotenv_path=Path(__file__).resolve().parent / ".env", override=False)
except Exception:
    pass
load_dotenv(override=False)


def _env_get(name: str) -> Optional[str]:
    val = os.getenv(name)
    if val is None:
        return None
    val = val.strip()
    return val or None


def _get_azure_client() -> AzureOpenAI:
    endpoint = _env_get("AZURE_OPENAI_ENDPOINT")
    api_key = _env_get("OPENAI_API_KEY")
    api_version = _env_get("OPENAI_API_VERSION")

    missing = [k for k, v in {
        "AZURE_OPENAI_ENDPOINT": endpoint,
        "OPENAI_API_KEY": api_key,
        "OPENAI_API_VERSION": api_version,
    }.items() if not v]
    if missing:
        raise ValueError(f"Missing required env vars: {', '.join(missing)}")

    endpoint = _normalize_azure_endpoint(endpoint)

    return AzureOpenAI(
        azure_endpoint=endpoint,
        api_key=api_key,
        api_version=api_version,
    )


def _normalize_azure_endpoint(endpoint: str) -> str:
    """
    The AzureOpenAI SDK expects the resource endpoint:
      https://{resource}.openai.azure.com
    Users often paste endpoints like:
      https://{resource}.openai.azure.com/openai/v1/
    Normalize to the resource root to avoid 404s.
    """
    e = endpoint.strip().strip('"').strip("'").strip()
    # Remove common suffixes people copy from portals / examples
    for suffix in ("/openai/v1", "/openai/v1/", "/openai", "/openai/"):
        if e.lower().endswith(suffix):
            e = e[: -len(suffix)]
            break
    return e.rstrip("/")


def _get_azure_deployment_name() -> str:
    name = _env_get("AZURE_MODEL_NAME")
    if not name:
        raise ValueError("Missing required env var: AZURE_MODEL_NAME")
    return name


def _encode_image_bytes(image_bytes: bytes, mime_type: str) -> Dict[str, Any]:
    b64 = base64.b64encode(image_bytes).decode("utf-8")
    return {
        # Azure/OpenAI Chat Completions expects "image_url" parts (not "input_image").
        "type": "image_url",
        "image_url": {"url": f"data:{mime_type};base64,{b64}", "detail": "high"},
    }


def file_to_vision_parts(file_path: str) -> List[Dict[str, Any]]:
    """
    Convert an image/PDF into a list of Chat Completions vision parts.
    - Images -> single part
    - PDFs   -> one part per page (rendered to PNG)
    """
    mime_type, _ = mimetypes.guess_type(file_path)
    if not mime_type:
        raise ValueError(f"Could not infer MIME type for: {file_path}")

    if mime_type.startswith("image/"):
        with open(file_path, "rb") as f:
            return [_encode_image_bytes(f.read(), mime_type)]

    if mime_type == "application/pdf":
        doc = fitz.open(file_path)
        if doc.page_count <= 0:
            raise ValueError("PDF has no pages.")

        # Render pages to PNG bytes. 200 DPI equivalent via scaling.
        # 72 DPI is the PDF default; scale = 200/72.
        scale = 200.0 / 72.0
        mat = fitz.Matrix(scale, scale)

        parts: List[Dict[str, Any]] = []
        for i in range(doc.page_count):
            page = doc.load_page(i)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            png_bytes = pix.tobytes("png")
            parts.append(_encode_image_bytes(png_bytes, "image/png"))

        doc.close()
        return parts

    raise ValueError(f"Unsupported file type: {mime_type}")


def _normalize_chat_parts(parts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Defensive normalization for Chat Completions content parts.
    Some code/examples use "input_image" (Responses API style). Chat Completions expects "image_url".
    """
    out: List[Dict[str, Any]] = []
    for p in parts:
        if p.get("type") == "input_image" and isinstance(p.get("image_url"), dict):
            out.append({"type": "image_url", "image_url": p["image_url"]})
        else:
            out.append(p)
    return out


def _json_only_system_prompt() -> str:
    return (
        "You are an expert OCR and information extraction engine.\n"
        "Rules:\n"
        "- Read the document from the provided images.\n"
        "- Return a single valid JSON object only.\n"
        "- Do not wrap in markdown.\n"
        "- Do not include any extra keys unless explicitly asked.\n"
    )


def suggest_extraction_schema(
    *,
    file_path: str,
    user_goal: str,
    model: Optional[str] = None,  # Azure deployment name override
) -> Dict[str, Any]:
    """
    Uses the document + user's goal to propose a schema the extractor should output.
    Returns a JSON object (dict) describing the target output shape.
    """
    client = _get_azure_client()
    model = model or _get_azure_deployment_name()
    parts = _normalize_chat_parts(file_to_vision_parts(file_path))

    content: List[Dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                "Propose a JSON schema (as an example JSON object) for extracting the user's requested information.\n"
                "The schema should be concise but complete for the goal.\n"
                "Use nulls/empty arrays as defaults.\n"
                "User goal:\n"
                f"{user_goal}\n"
                "\n"
                "Return ONLY the schema JSON object (an example output object), no explanation."
            ),
        }
    ]
    content.extend(parts)

    resp = client.chat.completions.create(
        model=model,
        temperature=0.0,
        messages=[
            {"role": "system", "content": _json_only_system_prompt()},
            {"role": "user", "content": content},
        ],
    )

    raw = (resp.choices[0].message.content or "").strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"Schema suggestion returned non-JSON.\n\n{raw}") from e


def extract_with_schema(
    *,
    file_path: str,
    schema: Dict[str, Any],
    user_goal: str,
    model: Optional[str] = None,  # Azure deployment name override
) -> Dict[str, Any]:
    """
    Extract structured information according to a caller-provided schema dict.
    The schema is treated as an example JSON object (shape + keys).
    """
    client = _get_azure_client()
    model = model or _get_azure_deployment_name()
    parts = _normalize_chat_parts(file_to_vision_parts(file_path))

    system_prompt = (
        _json_only_system_prompt()
        + "\nTarget output schema (example JSON object; match keys and nesting exactly):\n"
        + json.dumps(schema, indent=2)
        + "\n\nIf a value is missing/unclear, use null (or [] for arrays).\n"
        + "Prefer ISO dates (YYYY-MM-DD) when possible.\n"
        + "Numbers should be plain numbers (no currency symbols).\n"
    )

    content: List[Dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                "Extract the requested information from the document and output JSON matching the schema.\n"
                "User goal:\n"
                f"{user_goal}"
            ),
        }
    ]
    content.extend(parts)

    resp = client.chat.completions.create(
        model=model,
        temperature=0.0,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": content},
        ],
    )

    raw = (resp.choices[0].message.content or "").strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"Extraction returned non-JSON.\n\n{raw}") from e


def extract_dynamic(
    *,
    file_path: str,
    user_goal: str,
    schema: Optional[Union[str, Dict[str, Any]]] = None,
    auto_schema: bool = True,
    model: Optional[str] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Dynamic extraction:
    - If schema is provided -> use it
    - Else if auto_schema -> ask model to suggest one from the document + goal
    Returns: (extracted_data, schema_used)
    """
    schema_obj: Optional[Dict[str, Any]] = None

    if isinstance(schema, str) and schema.strip():
        try:
            schema_obj = json.loads(schema)
        except json.JSONDecodeError as e:
            raise ValueError("Provided schema string is not valid JSON.") from e
    elif isinstance(schema, dict):
        schema_obj = schema

    if schema_obj is None:
        if not auto_schema:
            raise ValueError("No schema provided and auto_schema=False.")
        schema_obj = suggest_extraction_schema(
            file_path=file_path, user_goal=user_goal, model=model
        )

    data = extract_with_schema(
        file_path=file_path, schema=schema_obj, user_goal=user_goal, model=model
    )
    return data, schema_obj


if __name__ == "__main__":
    # Minimal CLI usage for quick sanity checks.
    # Example:
    #   python testocr.py "path\\to\\po.pdf" "Extract PO number, date, ship to/from, and line items"
    import sys

    if len(sys.argv) < 3:
        print(
            "Usage: python testocr.py <file_path> <user_goal> [schema_json_string(optional)]"
        )
        raise SystemExit(2)

    fp = sys.argv[1]
    goal = sys.argv[2]
    schema_arg = sys.argv[3] if len(sys.argv) >= 4 else None

    extracted, used_schema = extract_dynamic(
        file_path=fp, user_goal=goal, schema=schema_arg, auto_schema=(schema_arg is None)
    )
    print(json.dumps({"schema": used_schema, "data": extracted}, indent=2, ensure_ascii=False))
