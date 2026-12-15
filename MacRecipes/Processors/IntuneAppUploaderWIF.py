#!/usr/local/autopkg/python
"""IntuneAppUploader, authenticated with GitHub Actions workload identity federation.

Subclasses IntuneAppUploader from almenscorner/intune-uploader. Differences from
upstream:

- Sign-in: instead of a client secret or certificate, it asks GitHub Actions for
  an OIDC token and exchanges it with Microsoft Entra ID for a Microsoft Graph
  token. CLIENT_SECRET and CLIENT_CERTIFICATE_PATH are ignored.
- Versions compare numerically. Upstream compares them as strings, so 1.10.0
  counts as older than 1.9.0 and never replaces it.
- Categories match existing Intune categories ignoring case, and a missing one
  fails the run instead of being created.
- A missing icon file is skipped with a warning instead of failing the upload.
- The package upload stops at the first piece Azure storage refuses, and its
  errors give storage's status and error code and how long the upload had run.
- With INTUNE_DRY_RUN set in the environment, it reports what it would upload
  and stops before signing in. With INTUNE_FORCE set, it uploads the package
  even when Intune already has that version.

INTUNE_UPLOADER_DIR must name the upstream IntuneUploader folder (the one that
holds IntuneAppUploader.py). The job needs `permissions: id-token: write`, and the
Entra app registration needs a federated credential whose subject matches the job.
"""

import base64
import os
import re
import sys
import time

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


def _version_key(version):
    return [int(part) for part in re.findall(r"\d+", str(version))]


class IntuneAppUploaderWIF(IntuneAppUploader):
    """Uploads an app to Intune, signing in with GitHub Actions OIDC instead of a secret."""

    description = __doc__

    def main(self):
        icon = self.env.get("icon")
        if icon and not os.path.isfile(icon):
            self.output(f"WARNING: no icon at {icon}; uploading without one")
            self.env["icon"] = None

        if os.environ.get("INTUNE_DRY_RUN"):
            self.output(
                f"Dry run: would upload {self.env['app_file']} as "
                f"'{self.env['displayname']}' {self.env['bundleVersion']} "
                f"(detected by {self.env['bundleId']})"
            )
            self.env["intune_app_changed"] = False
            return

        super().main()

    def get_app_categories(self) -> list:
        existing = super().get_app_categories()
        by_folded = {name.casefold(): name for name in existing}
        wanted = self.env.get("categories") or []
        missing = [c for c in wanted if c.casefold() not in by_folded]
        if missing:
            raise ProcessorError(
                f"No Intune app category named {', '.join(missing)}; create it first"
            )
        # main() holds this same list object, so fixing the case in place
        # carries through to the category assignment.
        wanted[:] = [by_folded[c.casefold()] for c in wanted]
        return existing

    def create_app_categories(self, categories: list) -> list:
        raise ProcessorError(f"Refusing to create Intune categories {categories}")

    def get_current_app(self, displayname, version, odata_type) -> tuple:
        result, data = None, {}
        for item in self.get_matching_apps(displayname):
            if item["displayName"] != displayname or item["@odata.type"] != odata_type:
                continue
            item_version = item.get("primaryBundleVersion") or item.get("buildNumber")
            item["primaryBundleVersion"] = item_version
            older = _version_key(item_version) < _version_key(version)
            forced = bool(os.environ.get("INTUNE_FORCE"))
            result, data = ("update" if older or forced else "current"), item
        return result, data

    def create_blocklist(self, file_path: str, azure_storage_uri: str) -> None:
        started = time.monotonic()

        def fail(what, response):
            # Never log the URI or the response body: both can carry the SAS signature.
            raise ProcessorError(
                f"{what}: HTTP {response.status_code} "
                f"{response.headers.get('x-ms-error-code', '')} "
                f"after {time.monotonic() - started:.0f}s".replace("  ", " ")
            )

        block_ids = []
        with requests.Session() as session, open(file_path, "rb") as f:
            while chunk := f.read(6 * 1024 * 1024):
                block_id = base64.b64encode(f"block-{len(block_ids):04}".encode()).decode()
                response = session.put(
                    f"{azure_storage_uri}&comp=block&blockid={block_id}",
                    headers={"x-ms-blob-type": "BlockBlob"},
                    data=chunk,
                    timeout=300,
                )
                if response.status_code != 201:
                    fail(f"Azure storage refused block {len(block_ids)}", response)
                block_ids.append(block_id)

            block_list = "".join(f"<Latest>{b}</Latest>" for b in block_ids)
            response = session.put(
                f"{azure_storage_uri}&comp=blocklist",
                headers={"Content-Type": "application/xml"},
                data=f"<BlockList>{block_list}</BlockList>",
                timeout=_TIMEOUT,
            )
            if response.status_code != 201:
                fail(f"Azure storage refused the list of {len(block_ids)} blocks", response)
        self.output(
            f"Uploaded {len(block_ids)} blocks in {time.monotonic() - started:.0f}s",
            verbose_level=2,
        )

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
