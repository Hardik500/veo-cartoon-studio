"""
Authentication helpers for Google Cloud APIs.

Loads service account credentials from:
  1. config.yaml → google.service_account_path
  2. GOOGLE_APPLICATION_CREDENTIALS environment variable
  3. Application Default Credentials (gcloud auth)

Never hardcodes credential paths.
"""

import logging
import os
from typing import Optional

import google.auth
import google.auth.transport.requests
from google.oauth2 import service_account

logger = logging.getLogger(__name__)

# Scopes required for Vertex AI (Veo) and GCS
VEO_SCOPES = [
    "https://www.googleapis.com/auth/cloud-platform",
]


def get_credentials(
    service_account_path: Optional[str] = None,
    scopes: Optional[list] = None,
) -> google.auth.credentials.Credentials:
    """
    Load and return Google Cloud credentials.

    Priority order:
      1. Explicit service_account_path argument
      2. GOOGLE_APPLICATION_CREDENTIALS env var
      3. Application Default Credentials

    Args:
        service_account_path: Path to service account JSON key file.
        scopes: List of OAuth2 scopes. Defaults to cloud-platform scope.

    Returns:
        Authenticated Google credentials object.

    Raises:
        FileNotFoundError: If service account file does not exist.
        google.auth.exceptions.DefaultCredentialsError: If no credentials found.
    """
    if scopes is None:
        scopes = VEO_SCOPES

    # 1. Explicit path passed (from config.yaml)
    if service_account_path:
        resolved = os.path.expanduser(service_account_path)
        if not os.path.isfile(resolved):
            raise FileNotFoundError(
                f"Service account file not found: {resolved}\n"
                "Update google.service_account_path in config.yaml"
            )
        logger.debug("Loading SA credentials from: %s", resolved)
        creds = service_account.Credentials.from_service_account_file(
            resolved, scopes=scopes
        )
        return creds

    # 2. Environment variable
    env_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if env_path:
        resolved = os.path.expanduser(env_path)
        if not os.path.isfile(resolved):
            raise FileNotFoundError(
                f"GOOGLE_APPLICATION_CREDENTIALS points to missing file: {resolved}"
            )
        logger.debug("Loading SA credentials from GOOGLE_APPLICATION_CREDENTIALS: %s", resolved)
        creds = service_account.Credentials.from_service_account_file(
            resolved, scopes=scopes
        )
        return creds

    # 3. Application Default Credentials
    logger.debug("No explicit SA path — falling back to Application Default Credentials")
    creds, project = google.auth.default(scopes=scopes)
    return creds


def get_access_token(credentials: google.auth.credentials.Credentials) -> str:
    """
    Refresh credentials if needed and return a valid Bearer token.

    Args:
        credentials: Google credentials object.

    Returns:
        Valid OAuth2 access token string.
    """
    request = google.auth.transport.requests.Request()
    if not credentials.valid:
        logger.debug("Refreshing credentials...")
        credentials.refresh(request)
    return credentials.token
