#!/usr/local/autopkg/python
"""Stops the recipe before it downloads anything if Intune already has this version.

Give it the version the recipe will upload, in the form IntuneAppUploader
stores it (bundleVersion), either as intune_version or as version_url and
version_regex. version_url is requested with a HEAD request, following
redirects; version_regex is searched in the final URL and the
Content-Disposition header, and its `version` group (or its first group) is the
version.

The gate signs in like IntuneAppUploader and looks for a macOS PKG app with
this display name. If that app's version matches, comparing only the numbers in
each, the recipe stops. Anything else lets it carry on: a different version, no
such app, or a version written another way, which costs a download but uploads
nothing. With INTUNE_DRY_RUN or INTUNE_FORCE set it never stops the recipe.

Given a description, the gate also updates that app's description in Intune
when it stops the recipe, as IntuneAppUploader's sync_metadata does for an app
that reaches it.
"""

import json
import os
import re
import sys

import requests
from autopkglib import ProcessorError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from IntuneUploaderLib.IntuneUploaderBase import IntuneUploaderBase, version_key  # noqa: E402

__all__ = ["IntuneVersionGate"]

_ODATA_TYPE = "#microsoft.graph.macOSPkgApp"
_TIMEOUT = 30


class IntuneVersionGate(IntuneUploaderBase):
    """Stops the recipe before it downloads anything if Intune already has this version."""

    description = __doc__
    input_variables = {
        "displayname": {"required": True, "description": "The app's Intune display name."},
        "intune_version": {
            "required": False,
            "description": "The bundleVersion the recipe will upload.",
        },
        "description": {
            "required": False,
            "description": "The app's Intune description, kept in sync when the recipe stops.",
        },
        "version_url": {
            "required": False,
            "description": "A URL whose redirect target or file name holds the version.",
        },
        "version_regex": {
            "required": False,
            "description": "Pattern for the version in version_url's final URL or file name.",
        },
    }
    output_variables = {}

    def _version_from_url(self):
        url, pattern = self.env.get("version_url"), self.env.get("version_regex")
        if not url or not pattern:
            raise ProcessorError("Set intune_version, or version_url and version_regex")
        response = requests.head(url, allow_redirects=True, timeout=_TIMEOUT)
        text = f"{response.url}\n{response.headers.get('Content-Disposition', '')}"
        match = re.search(pattern, text)
        if not match:
            raise ProcessorError(f"No match for {pattern} in {text!r}")
        return match.group("version") if "version" in match.re.groupindex else match.group(1)

    def main(self):
        displayname = self.env["displayname"]
        version = self.env.get("intune_version") or self._version_from_url()
        if not version_key(version):
            raise ProcessorError(f"Version '{version}' has no numbers to compare")

        if os.environ.get("INTUNE_DRY_RUN") or os.environ.get("INTUNE_FORCE"):
            self.output(f"Not checking Intune; building '{displayname}' {version}")
            return

        self.BASE_ENDPOINT = (
            "https://graph.microsoft.com/beta/deviceAppManagement/mobileApps"
        )
        self.token = self.obtain_accesstoken(self.env["CLIENT_ID"], self.env["TENANT_ID"])
        apps = [
            item
            for item in self.get_matching_apps(displayname)
            if item["displayName"] == displayname and item["@odata.type"] == _ODATA_TYPE
        ]
        stored = [item.get("primaryBundleVersion") or item.get("buildNumber") for item in apps]
        current = [
            item for item, s in zip(apps, stored) if version_key(s) == version_key(version)
        ]
        if current:
            self.output(f"Intune already has '{displayname}' {version}; stopping")
            self._sync_description(current)
            self.env["stop_processing_recipe"] = True
            return
        self.output(
            f"Intune has '{displayname}' {', '.join(map(str, stored)) or 'nowhere'}; "
            f"building {version}"
        )

    def _sync_description(self, apps):
        description = self.env.get("description")
        if not description:
            return
        for app in apps:
            if (app.get("description") or "") == description:
                continue
            self.output(f"Updating the description of '{app['displayName']}'")
            self.makeapirequestPatch(
                f"{self.BASE_ENDPOINT}/{app['id']}",
                self.token,
                "",
                json.dumps({"@odata.type": app["@odata.type"], "description": description}),
                204,
            )


if __name__ == "__main__":
    PROCESSOR = IntuneVersionGate()
    PROCESSOR.execute_shell()
