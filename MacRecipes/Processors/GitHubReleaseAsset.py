#!/usr/local/autopkg/python
"""Finds a release asset on GitHub, with the SHA-256 GitHub recorded for it.

Reads the newest published, non-prerelease release whose tag matches tag_regex,
and picks the one asset whose whole name matches asset_regex. Named groups in
either pattern become recipe variables, so a `version` group sets `version`.

Outputs `url` (the asset's download URL) and `asset_sha256`, the digest GitHub
computed when the asset was uploaded. Releases whose asset has no digest are
refused rather than downloaded unchecked. Without asset_regex it only reads the
tag.

Uses the GITHUB_TOKEN environment variable when set, sent in a header from
Python so it never appears in a process list.
"""

import json
import os
import re
import urllib.request

from autopkglib import Processor, ProcessorError

__all__ = ["GitHubReleaseAsset"]

_API = "https://api.github.com"
_TIMEOUT = 60


class GitHubReleaseAsset(Processor):
    """Finds a GitHub release asset and its GitHub-recorded SHA-256."""

    description = __doc__
    input_variables = {
        "github_repo": {"required": True, "description": "owner/name"},
        "tag_regex": {
            "required": False,
            "default": r"v?(?P<version>\d+(\.\d+)+)",
            "description": "Full-match pattern for the tag.",
        },
        "asset_regex": {
            "required": False,
            "description": "Full-match pattern for the asset name.",
        },
    }
    output_variables = {
        "url": {"description": "The asset's browser download URL."},
        "version": {"description": "The `version` group, where a pattern has one."},
        "asset_sha256": {"description": "The SHA-256 GitHub recorded for the asset."},
        "asset_name": {"description": "The asset's file name."},
    }

    def _get(self, path):
        request = urllib.request.Request(
            f"{_API}{path}",
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "autopkg",
            },
        )
        token = os.environ.get("GITHUB_TOKEN")
        if token:
            request.add_unredirected_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
                return json.load(response)
        except OSError as err:
            raise ProcessorError(f"GitHub API {path}: {err}") from err

    def main(self):
        repo = self.env["github_repo"]
        tag_re = re.compile(self.env["tag_regex"])
        asset_regex = self.env.get("asset_regex")
        asset_re = re.compile(asset_regex) if asset_regex else None

        # The latest release usually matches; listing is the fallback for repos
        # that publish several products. Pages stay small because some repos
        # attach hundreds of assets to each release.
        for page in range(6):
            if page == 0:
                candidates = [self._get(f"/repos/{repo}/releases/latest")]
            else:
                candidates = self._get(f"/repos/{repo}/releases?per_page=20&page={page}")
                if not candidates:
                    break
            for release in candidates:
                if release.get("draft") or release.get("prerelease"):
                    continue
                tag = tag_re.fullmatch(release.get("tag_name", ""))
                if tag:
                    self._use(release, tag, asset_re)
                    return
        raise ProcessorError(f"No release of {repo} has a tag matching {tag_re.pattern}")

    def _use(self, release, tag, asset_re):
        self.env.update({k: v for k, v in tag.groupdict().items() if v is not None})
        if asset_re is None:
            self.output(release["tag_name"])
            return
        matches = [
            (asset, m)
            for asset in release.get("assets", [])
            if (m := asset_re.fullmatch(asset["name"]))
        ]
        if len(matches) != 1:
            raise ProcessorError(
                f"{release['tag_name']} has {len(matches)} assets matching "
                f"{asset_re.pattern}, expected 1"
            )
        asset, match = matches[0]
        digest = asset.get("digest") or ""
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ProcessorError(f"{asset['name']} has no SHA-256 digest on GitHub")

        self.env.update({k: v for k, v in match.groupdict().items() if v is not None})
        self.env["url"] = asset["browser_download_url"]
        self.env["asset_name"] = asset["name"]
        self.env["asset_sha256"] = digest.split(":", 1)[1]
        self.output(f"{release['tag_name']}: {asset['name']}")


if __name__ == "__main__":
    PROCESSOR = GitHubReleaseAsset()
    PROCESSOR.execute_shell()
