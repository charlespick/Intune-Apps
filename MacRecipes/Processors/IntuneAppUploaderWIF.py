#!/usr/local/autopkg/python
"""IntuneAppUploader, authenticated with GitHub Actions workload identity federation.

Subclasses IntuneAppUploader from almenscorner/intune-uploader and replaces only
obtain_accesstoken. Instead of a client secret or certificate, it asks GitHub
Actions for an OIDC token and exchanges it with Microsoft Entra ID for a Microsoft
Graph token. Every other input and behaviour is the upstream processor's.

intune-uploader must be added with `autopkg repo-add almenscorner/intune-uploader`.
The job needs `permissions: id-token: write`, and the Entra app registration needs a
federated credential whose subject matches the job. CLIENT_SECRET and
CLIENT_CERTIFICATE_PATH are ignored.
"""

import hashlib
import os
import sys

import requests
from autopkglib import ProcessorError, find_recipe_by_identifier, get_search_dirs

# AutoPkg's trust info hashes this file, but not the upstream modules it imports,
# so pin those here. When intune-uploader changes upstream, review the diff, then
# update these hashes (sha256 of each file) and run `autopkg update-trust-info`.
_UPSTREAM_PROCESSORS_ID = "com.github.almenscorner.intune-upload.processors"
_UPSTREAM_SHA256 = {
    "IntuneAppUploader.py": "989b4a266f47633cce8864edb27a0b1076902395e1dd614f78171ab5b78aefe6",
    "IntuneUploaderLib/IntuneUploaderBase.py": "2e3f4779771af2c9b452791d3965da3c13e3f34fd047c04da54c9382359d568c",
}


def _load_upstream():
    stub = find_recipe_by_identifier(_UPSTREAM_PROCESSORS_ID, get_search_dirs())
    if not stub:
        raise ImportError(
            f"{_UPSTREAM_PROCESSORS_ID} not found; run "
            "'autopkg repo-add almenscorner/intune-uploader'"
        )
    upstream_dir = os.path.dirname(stub)
    for rel_path, expected in _UPSTREAM_SHA256.items():
        with open(os.path.join(upstream_dir, rel_path), "rb") as f:
            actual = hashlib.sha256(f.read()).hexdigest()
        if actual != expected:
            raise ImportError(
                f"intune-uploader's {rel_path} has changed (sha256 {actual}). "
                "Review the change, then update _UPSTREAM_SHA256 in "
                "IntuneAppUploaderWIF.py and run 'autopkg update-trust-info'."
            )
    if upstream_dir not in sys.path:
        sys.path.insert(0, upstream_dir)
    from IntuneAppUploader import IntuneAppUploader  # pylint: disable=import-outside-toplevel

    return IntuneAppUploader


IntuneAppUploader = _load_upstream()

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
