#!/usr/local/autopkg/python
"""IntuneAppUploader, authenticated with GitHub Actions workload identity federation.

Subclasses IntuneAppUploader from almenscorner/intune-uploader and replaces only
obtain_accesstoken. Instead of a client secret or certificate, it asks GitHub
Actions for an OIDC token and exchanges it with Microsoft Entra ID for a Microsoft
Graph token. Every other input and behaviour is the upstream processor's.

INTUNE_UPLOADER_DIR must name the upstream IntuneUploader folder (the one that
holds IntuneAppUploader.py). The job needs `permissions: id-token: write`, and the
Entra app registration needs a federated credential whose subject matches the job.
CLIENT_SECRET and CLIENT_CERTIFICATE_PATH are ignored.
"""

import os
import sys

import requests
from autopkglib import ProcessorError

_UPSTREAM = os.environ.get("INTUNE_UPLOADER_DIR")
if not _UPSTREAM or not os.path.isfile(os.path.join(_UPSTREAM, "IntuneAppUploader.py")):
    raise ImportError(
        "INTUNE_UPLOADER_DIR must point at intune-uploader's IntuneUploader folder"
    )
if _UPSTREAM not in sys.path:
    sys.path.insert(0, _UPSTREAM)

from IntuneAppUploader import IntuneAppUploader  # noqa: E402

__all__ = ["IntuneAppUploaderWIF"]

_AUDIENCE = "api://AzureADTokenExchange"
_TIMEOUT = 30


class IntuneAppUploaderWIF(IntuneAppUploader):
    """Uploads an app to Intune, signing in with GitHub Actions OIDC instead of a secret."""

    description = __doc__

    def obtain_accesstoken(
        self, client_id, client_secret, tenant_id, cert_path=None, cert_password=None
    ) -> dict:
        request_url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
        request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
        if not request_url or not request_token:
            raise ProcessorError(
                "No GitHub Actions OIDC endpoint. Run in a GitHub Actions job "
                "with 'permissions: id-token: write'."
            )

        # A fresh OIDC token per call: it is short-lived, and each recipe run
        # signs in again, so a long AutoPkg run never reuses an expired one.
        response = requests.get(
            request_url,
            params={"audience": _AUDIENCE},
            headers={"Authorization": f"Bearer {request_token}"},
            timeout=_TIMEOUT,
        )
        if response.status_code != 200:
            raise ProcessorError(
                f"GitHub OIDC token request failed: HTTP {response.status_code}"
            )
        id_token = response.json().get("value")
        if not id_token:
            raise ProcessorError("GitHub OIDC token response had no 'value'")

        response = requests.post(
            f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token",
            data={
                "client_id": client_id,
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
                "client_assertion_type": (
                    "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
                ),
                "client_assertion": id_token,
            },
            timeout=_TIMEOUT,
        )
        if response.status_code != 200:
            try:
                detail = response.json().get("error_description", "")
            except ValueError:
                detail = ""
            raise ProcessorError(
                f"Entra token exchange failed: HTTP {response.status_code} {detail}".strip()
            )
        return response.json()


if __name__ == "__main__":
    PROCESSOR = IntuneAppUploaderWIF()
    PROCESSOR.execute_shell()
