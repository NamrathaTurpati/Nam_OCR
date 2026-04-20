"""
Supplier API interaction module (API2).
Handles supplier lookup and validation with Coupa.
"""

import requests
import re
from typing import Dict, List, Optional, Any, Tuple
from auth_handler import CoupaAuthHandler

try:
    from fuzzywuzzy import fuzz
except ImportError:
    fuzz = None


class SupplierAPI:
    """Manages supplier lookups and validation with Coupa API."""

    def __init__(self, auth_handler: CoupaAuthHandler):
        """
        Initialize Supplier API handler.
        
        Args:
            auth_handler (CoupaAuthHandler): Authentication handler instance
        """
        self.auth_handler = auth_handler
        self.base_url = "https://delekus-test.coupahost.com/api"
        self.suppliers_endpoint = f"{self.base_url}/suppliers"

    def _clean_supplier_name(self, name: str) -> str:
        """
        Clean supplier name by removing extra punctuation.
        
        Removes: commas, periods, brackets (round, square, curly)
        
        Args:
            name (str): Supplier name to clean
            
        Returns:
            str: Cleaned supplier name
        """
        # Remove commas, periods, and brackets
        cleaned = re.sub(r'[,.\(\)\[\]\{\}]', '', name)
        # Normalize multiple spaces to single space
        cleaned = " ".join(cleaned.split())
        return cleaned

    def search_suppliers(self, supplier_name: str) -> List[Dict[str, Any]]:
        """
        Search for suppliers by display name.
        
        Args:
            supplier_name (str): Supplier name or first word to search for
            
        Returns:
            List[Dict[str, Any]]: List of matching suppliers
            
        Raises:
            Exception: If API call fails
        """
        token = self.auth_handler.get_supplier_token()
        
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        params = {
            "display-name[contains]": supplier_name,
        }

        try:
            response = requests.get(
                self.suppliers_endpoint,
                headers=headers,
                params=params,
                timeout=10,
            )
            response.raise_for_status()
            data = response.json()
            
            # Handle different response formats
            if isinstance(data, dict) and "suppliers" in data:
                return data.get("suppliers", [])
            elif isinstance(data, list):
                return data
            else:
                return [data] if data else []
                
        except requests.exceptions.RequestException as e:
            raise Exception(f"Supplier search failed: {str(e)}")


    def validate_and_get_supplier(
        self,
        extracted_supplier_name: str,
    ) -> Optional[Dict[str, Any]]:
        """
        Search for supplier and validate against extracted name using fuzzy matching with retry.

        Args:
            extracted_supplier_name (str): Full supplier name from extraction

        Returns:
            Optional[Dict[str, Any]]: Matched supplier with ID and formatted name, or None
        """
        # Use only the FIRST word for search (e.g., "INDUSTRIAL" from "INDUSTRIAL EMERGENCY SERVICES LLC")
        words = extracted_supplier_name.split()
        search_term = words[0].replace(",", "") if words else extracted_supplier_name
        print(f"  Searching with term: '{search_term}'")

        try:
            suppliers = self.search_suppliers(search_term)
        except Exception as e:
            print(f"Warning: Supplier search failed: {str(e)}")
            return None

        # Retry with cleaned search term if initial search returned no results
        if not suppliers:
            cleaned_search_term = self._clean_supplier_name(search_term)
            
            if cleaned_search_term != search_term:
                print(f"  No suppliers found, retrying with cleaned term: '{cleaned_search_term}'")
                try:
                    suppliers = self.search_suppliers(cleaned_search_term)
                except Exception as e:
                    print(f"Warning: Retry supplier search failed: {str(e)}")
                    return None
            else:
                print(f"  No suppliers found for: '{search_term}'")

        if not suppliers:
            print(f"  No suppliers found after retry")
            return None

        # Check if fuzzywuzzy is available
        if fuzz is None:
            print("FuzzyWuzzy not installed - returning first supplier")
            supplier = suppliers[0]
            supplier_name = supplier.get("name", "")
            return {
                "id": supplier.get("id"),
                "name": supplier_name,
                "display_name": supplier.get("display-name", supplier_name),
            }

        print(f"Found {len(suppliers)} supplier(s), matching with fuzzy logic")

        # First attempt: Direct fuzzy match on original name
        match_result = self._perform_fuzzy_match(extracted_supplier_name, suppliers)
        
        if match_result:
            return {
                "id": match_result["supplier"].get("id"),
                "name": match_result["supplier"].get("name", ""),
                "display_name": match_result["supplier"].get("display-name", match_result["supplier"].get("name", "")),
            }

        # Retry: Clean punctuation and match again
        cleaned_name = self._clean_supplier_name(extracted_supplier_name)
        if cleaned_name != extracted_supplier_name:
            print(f"  Retrying fuzzy match with cleaned name: '{cleaned_name}'")
            match_result = self._perform_fuzzy_match(cleaned_name, suppliers)
            
            if match_result:
                return {
                    "id": match_result["supplier"].get("id"),
                    "name": match_result["supplier"].get("name", ""),
                    "display_name": match_result["supplier"].get("display-name", match_result["supplier"].get("name", "")),
                }

        print(f"No match found for '{extracted_supplier_name}'")
        return None

    def _perform_fuzzy_match(
        self,
        search_name: str,
        suppliers: List[Dict[str, Any]],
        threshold: int = 60,
    ) -> Optional[Dict[str, Any]]:
        """
        Perform fuzzy matching against a list of suppliers.
        
        Args:
            search_name (str): Cleaned/formatted name to search for
            suppliers (List[Dict[str, Any]]): List of supplier dictionaries from API
            threshold (int): Minimum fuzzy match score to accept (0-100)
            
        Returns:
            Optional[Dict[str, Any]]: Best matching supplier with score, or None if below threshold
        """
        best_match = None
        best_score = 0
        best_supplier = None

        for supplier in suppliers:
            supplier_name = supplier.get("name", "")
            
            # Remove ID prefix if present (e.g., "134723-SMITH TANK & STEEL INC" → "SMITH TANK & STEEL INC")
            if "-" in supplier_name:
                name_without_id = supplier_name.split("-", 1)[1].strip()
            else:
                name_without_id = supplier_name

            # Normalize for comparison (lowercase, single spaces)
            name_normalized = " ".join(name_without_id.lower().split())
            search_normalized = " ".join(search_name.lower().split())

            # Use token_set_ratio for fuzzy matching (handles partial matches better)
            score = fuzz.token_set_ratio(search_normalized, name_normalized)
            
            print(f"    '{name_without_id}' score: {score}%")
            
            if score > best_score:
                best_score = score
                best_match = name_without_id
                best_supplier = supplier

        # Return the best matched supplier if score meets threshold
        if best_supplier and best_score >= threshold:
            return {
                "name": best_match,
                "score": best_score,
                "supplier": best_supplier,
            }
        
        return None