# services/salesforce_api.py
"""
Salesforce OAuth2 token and AI Task Creation API.
"""
import requests

from config import (
    SALESFORCE_TOKEN_URL,
    SALESFORCE_CLIENT_ID,
    SALESFORCE_CLIENT_SECRET,
    SALESFORCE_USERNAME,
    SALESFORCE_PASSWORD,
    SALESFORCE_TASK_API_URL,
)
from typing import Optional


def obtain_salesforce_token() -> Optional[str]:
    """
    Obtain an access token from Salesforce using the password grant.
    Returns the access_token string or None on failure.
    """
    if not all(
        [
            SALESFORCE_CLIENT_ID,
            SALESFORCE_CLIENT_SECRET,
            SALESFORCE_USERNAME,
            SALESFORCE_PASSWORD,
        ]
    ):
        print("[Salesforce] Missing credentials; skipping token request.")
        return None

    payload = {
        "grant_type": "password",
        "client_id": SALESFORCE_CLIENT_ID,
        "client_secret": SALESFORCE_CLIENT_SECRET,
        "username": SALESFORCE_USERNAME,
        "password": SALESFORCE_PASSWORD,
    }

    try:
        resp = requests.post(
            SALESFORCE_TOKEN_URL,
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict) and data.get("error"):
            print(
                "[Salesforce] Token response error:",
                data.get("error"),
                data.get("error_description", ""),
            )
            return None
        token = data.get("access_token") if isinstance(data, dict) else None
        if not token:
            print("[Salesforce] No access_token in response. Full response:", data)
        return token
    except requests.RequestException as e:
        print("[Salesforce] Token request failed:", e)
        if hasattr(e, "response") and e.response is not None:
            try:
                print("[Salesforce] Response:", e.response.text)
            except Exception:
                pass
        return None
    except Exception as e:
        print("[Salesforce] Token error:", e)
        return None


def create_salesforce_task(payload: dict) -> dict:
    """
    Create an AI task in Salesforce using the apexrest API.
    payload should include: company_id, phone, type, target_type, company_name, tech_team_id, snippet.
    Returns a result dict for logging: success (bool), response_status_code (int|None),
    response_body (str|None), error_message (str|None).
    """
    result = {
        "success": False,
        "response_status_code": None,
        "response_body": None,
        "error_message": None,
    }
    token = obtain_salesforce_token()
    if not token:
        result["error_message"] = "Failed to obtain Salesforce token"
        return result

    try:
        resp = requests.post(
            SALESFORCE_TASK_API_URL,
            json=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            timeout=30,
        )
        result["response_status_code"] = resp.status_code
        result["response_body"] = resp.text[:65535] if resp.text else ""
        resp.raise_for_status()
        result["success"] = True
        print("[Salesforce] Task created successfully for", payload.get("phone"))
        return result
    except requests.RequestException as e:
        result["error_message"] = str(e)
        print("[Salesforce] Task creation failed:", e)
        if hasattr(e, "response") and e.response is not None:
            try:
                result["response_body"] = (e.response.text or "")[:65535]
                print("[Salesforce] Response:", e.response.text)
            except Exception:
                pass
        return result
    except Exception as e:
        result["error_message"] = str(e)
        print("[Salesforce] Task error:", e)
        return result
