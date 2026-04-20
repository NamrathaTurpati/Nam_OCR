"""
Authentication handler for Coupa API calls.
Manages token generation and refresh for API2 (suppliers) and API3 (contracts).
"""

import os
import requests
from typing import Optional
from dotenv import load_dotenv

load_dotenv()


class CoupaAuthHandler:
    """Handles authentication for Coupa API endpoints."""

    def __init__(self):
        """Initialize auth handler with credentials from environment variables."""
        self.client_id = os.getenv("COUPA_CLIENT_ID")
        self.client_secret = os.getenv("COUPA_CLIENT_SECRET")
        self.token_url = os.getenv("COUPA_TOKEN_URL", "https://delekus-test.coupahost.com/oauth2/token")
        
        # Combine both scopes for a single token that works for both API2 and API3
        scopes = os.getenv("COUPA_SCOPE", "core.contract.read core.contract.write core.supplier.read")
        
        # Combine scopes (space-separated)
        self.combined_scope = f"{scopes}"
        
        # Single token for both operations
        self._access_token: Optional[str] = None

    def get_token(self) -> str:
        """
        Get access token for both supplier API (API2) and contract API (API3).
        Uses combined scopes so the same token works for both operations.
        
        Returns:
            str: Access token for both supplier and contract operations
            
        Raises:
            Exception: If token generation fails
        """
        if not self._access_token:
            self._access_token = self._generate_token(self.combined_scope)
        return self._access_token
    
    # Convenience methods for backwards compatibility
    def get_supplier_token(self) -> str:
        """Get token for supplier API (calls get_token with combined scopes)."""
        return self.get_token()

    def get_contract_token(self) -> str:
        """Get token for contract API (calls get_token with combined scopes)."""
        return self.get_token()

    def _generate_token(self, scope: str) -> str:
        """
        Generate OAuth2 token from Coupa using client credentials flow.
        
        Args:
            scope (str): OAuth scope(s) for the token (can be multiple scopes separated by space)
            
        Returns:
            str: Access token
            
        Raises:
            Exception: If token generation fails
        """
        if not self.client_id or not self.client_secret:
            raise ValueError("COUPA_CLIENT_ID and COUPA_CLIENT_SECRET must be set in environment variables")

        # Prepare the payload with grant type and scope(s)
        payload = {
            "grant_type": "client_credentials",
            "scope": scope,
        }

        try:
            # Use Basic Auth with client_id and client_secret
            response = requests.post(
                self.token_url,
                data=payload,
                auth=(self.client_id, self.client_secret),  # Basic Authentication
                timeout=30,
            )
            response.raise_for_status()
            data = response.json()
            token = data.get("access_token")
            
            if not token:
                raise ValueError("No access_token in response")
            
            return token
        except requests.exceptions.RequestException as e:
            error_detail = ""
            try:
                error_detail = str(e.response.json()) if hasattr(e, 'response') else ""
            except:
                pass
            raise Exception(f"Failed to generate Coupa token: {str(e)}. {error_detail}")

    def refresh_token(self):
        """Refresh the access token (will regenerate on next get_token call)."""
        self._access_token = None
