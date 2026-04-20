"""
Contract API interaction module (API3).
Handles contract creation with Coupa.
"""

import mimetypes
import os
import requests
from typing import Any, Dict, Optional, Union

from auth_handler import CoupaAuthHandler


class ContractAPI:
    """Manages contract creation with Coupa API."""

    def __init__(self, auth_handler: CoupaAuthHandler):
        """
        Initialize Contract API handler.
        
        Args:
            auth_handler (CoupaAuthHandler): Authentication handler instance
        """
        self.auth_handler = auth_handler
        self.base_url = "https://delekus-test.coupahost.com/api"
        self.contracts_endpoint = f"{self.base_url}/contracts"

    def create_contract(self, contract_payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new contract in Coupa.
        
        Args:
            contract_payload (Dict[str, Any]): Complete contract data in Coupa format
            
        Returns:
            Dict[str, Any]: API response containing created contract details
            
        Raises:
            Exception: If contract creation fails
        """
        token = self.auth_handler.get_contract_token()
        
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        try:
            response = requests.post(
                self.contracts_endpoint,
                json=contract_payload,
                headers=headers,
                timeout=30,
            )
            response.raise_for_status()
            return response.json()
            
        except requests.exceptions.RequestException as e:
            error_details = ""
            try:
                error_details = response.json()
            except Exception:
                error_details = response.text

            raise Exception(
                f"Contract creation failed: {str(e)}. Details: {error_details}"
            ) from e

    def upload_contract_attachment(
        self,
        contract_id: Union[int, str],
        file_path: str,
        *,
        description: str,
        upload_filename: Optional[str] = None,
        classification: Optional[str] = None,
        timeout: int = 120,
    ) -> Dict[str, Any]:
        """
        POST multipart attachment to Coupa contract (same shape as curl attachment[file], etc.).
        upload_filename: original client filename for the multipart part (not the temp path on disk).
        """
        if classification is None:
            classification = os.getenv("COUPA_ATTACHMENT_CLASSIFICATION", "Others")

        token = self.auth_handler.get_contract_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        url = f"{self.base_url}/contracts/{contract_id}/attachments"

        if upload_filename and str(upload_filename).strip():
            multipart_name = os.path.basename(str(upload_filename).strip())
        else:
            multipart_name = os.path.basename(file_path)

        mime_type, _ = mimetypes.guess_type(multipart_name)
        if not mime_type:
            mime_type, _ = mimetypes.guess_type(file_path)
        if not mime_type:
            mime_type = "application/octet-stream"

        try:
            with open(file_path, "rb") as fp:
                files = {
                    "attachment[file]": (multipart_name, fp, mime_type),
                }
                data = {
                    "attachment[classification]": classification,
                    "attachment[description]": description,
                }
                response = requests.post(
                    url,
                    headers=headers,
                    files=files,
                    data=data,
                    timeout=timeout,
                )
                response.raise_for_status()
                try:
                    return response.json()
                except ValueError:
                    return {"raw": response.text}
        except requests.exceptions.RequestException as e:
            error_details = ""
            try:
                error_details = e.response.json() if e.response is not None else ""
            except Exception:
                error_details = (
                    e.response.text if e.response is not None else str(e)
                )
            raise Exception(
                f"Contract attachment upload failed: {str(e)}. Details: {error_details}"
            ) from e

    # Runtime cache: populated once per process lifetime
    # Maps contract-type name (lowercase) → Coupa integer id
    _contract_type_cache: Dict[str, int] = {}

    def _load_contract_type_cache(self) -> Dict[str, int]:
        """
        Build a name→id cache for Coupa contract types.

        Sources (tried in order):
        1. COUPA_CONTRACT_TYPE_IDS env var — "Name1:id1,Name2:id2,..." — instant, no API call
        2. Harvest from existing Coupa contracts (tries draft/active/approved/published)

        Result is cached for the process lifetime.
        """
        import logging as _logging
        _log_ct = _logging.getLogger(__name__)

        if ContractAPI._contract_type_cache:
            return ContractAPI._contract_type_cache

        # --- Source 1: env var seed (set once, always works) ---
        env_ids = os.getenv("COUPA_CONTRACT_TYPE_IDS", "")
        if env_ids.strip():
            for pair in env_ids.split(","):
                pair = pair.strip()
                if ":" not in pair:
                    continue
                name, _, raw_id = pair.rpartition(":")
                name = name.strip()
                raw_id = raw_id.strip()
                if name and raw_id.isdigit():
                    ContractAPI._contract_type_cache[name.lower()] = int(raw_id)
                    _log_ct.info(f"  [contract-type env-seed] {name!r} → id={raw_id}")

        if ContractAPI._contract_type_cache:
            _log_ct.info(
                f"[contract-types] loaded {len(ContractAPI._contract_type_cache)} types from env"
            )
            return ContractAPI._contract_type_cache

        # --- Source 2: harvest from existing Coupa contracts ---
        token = self.auth_handler.get_contract_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }

        try:
            # Coupa GET /api/contracts requires at least one filter param.
            # Try multiple status values to find any existing contract and
            # harvest its contract-type id+name.
            fetched = False
            for status in ("draft", "active", "approved", "published"):
                try:
                    resp = requests.get(
                        f"{self.base_url}/contracts",
                        headers=headers,
                        params={"q[status_eq]": status, "per_page": 10},
                        timeout=15,
                    )
                    if resp.status_code != 200:
                        continue
                    contracts = resp.json()
                    if isinstance(contracts, dict):
                        contracts = contracts.get("contracts", [])
                    if not contracts:
                        continue
                    for contract in contracts:
                        ct = contract.get("contract-type")
                        if isinstance(ct, dict):
                            name = str(ct.get("name") or "").strip()
                            cid = ct.get("id")
                            if name and cid:
                                ContractAPI._contract_type_cache[name.lower()] = cid
                                _log_ct.info(f"  [contract-type cached] {name!r} → id={cid}")
                    if ContractAPI._contract_type_cache:
                        fetched = True
                        break
                except Exception:
                    continue

            if fetched:
                _log_ct.info(
                    f"[contract-types] cache built: "
                    f"{list(ContractAPI._contract_type_cache.keys())}"
                )
            else:
                _log_ct.warning(
                    "[contract-types] could not harvest types from existing contracts "
                    "(no contracts found or all requests failed)"
                )
        except Exception as exc:
            _log_ct.warning(f"[contract-types] cache build failed: {exc}")

        return ContractAPI._contract_type_cache

    def get_contract_type_id(self, contract_type_name: str) -> Optional[int]:
        """
        Resolve a contract-type name to its Coupa integer id (dynamic, no hardcoding).

        Coupa requires ``"contract-type": {"id": <int>}`` — sending only
        ``{"name": ...}`` causes ``NoMethodError: active_for_flavor? for nil``.

        Matching order:
        1. Exact case-insensitive
        2. Cache key contains search term
        3. Search term contains cache key
        """
        import logging as _logging
        _log_ct = _logging.getLogger(__name__)

        cache = self._load_contract_type_cache()
        name_lower = contract_type_name.strip().lower()

        _log_ct.info(f"[contract-type lookup] searching: {contract_type_name!r}")

        if name_lower in cache:
            _log_ct.info(f"[contract-type lookup] exact match → id={cache[name_lower]}")
            return cache[name_lower]

        for key, cid in cache.items():
            if name_lower in key:
                _log_ct.info(f"[contract-type lookup] partial match {key!r} → id={cid}")
                return cid

        for key, cid in cache.items():
            if key in name_lower:
                _log_ct.info(f"[contract-type lookup] reverse partial {key!r} → id={cid}")
                return cid

        _log_ct.warning(
            f"[contract-type lookup] NO MATCH for {contract_type_name!r}. "
            f"Cache: {list(cache.keys())}"
        )
        return None

    def validate_payload(self, payload: Dict[str, Any]) -> bool:
        """
        Validate contract payload has required fields.
        
        Args:
            payload (Dict[str, Any]): Contract payload to validate
            
        Returns:
            bool: True if valid, raises exception otherwise
        """
        required_fields = [
            "name",
            "number",
            "type",
            "supplier",
            "contract-type",
        ]

        for field in required_fields:
            if field not in payload or payload[field] is None:
                raise ValueError(f"Missing required field: {field}")

        return True
