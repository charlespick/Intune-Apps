#!/usr/local/autopkg/python
"""Fails the recipe unless the download's hash matches the publisher's.

It checks %pathname%, the last download. It takes no path argument because
AutoPkg keeps every step's arguments, so another step's input_path would
otherwise be checked in its place.

expected_hash may be a bare hex digest or a line from a checksum file
("<hex>  <name>"); the first run of hex of the algorithm's length is used.
"""

import hashlib
import re

from autopkglib import Processor, ProcessorError

__all__ = ["ChecksumVerifier"]

_LENGTHS = {"sha256": 64, "sha512": 128}


class ChecksumVerifier(Processor):
    """Fails the recipe unless the download's hash matches the publisher's."""

    description = __doc__
    input_variables = {
        "expected_hash": {"required": True, "description": "The publisher's hash."},
        "algorithm": {
            "required": False,
            "default": "sha256",
            "description": "sha256 or sha512.",
        },
    }
    output_variables = {}

    def main(self):
        algorithm = self.env["algorithm"].lower()
        if algorithm not in _LENGTHS:
            raise ProcessorError(f"Unsupported algorithm {algorithm}")
        found = re.search(
            rf"(?<![0-9a-fA-F])[0-9a-fA-F]{{{_LENGTHS[algorithm]}}}(?![0-9a-fA-F])",
            str(self.env["expected_hash"]),
        )
        if not found:
            raise ProcessorError(f"expected_hash holds no {algorithm} digest")
        expected = found.group(0).lower()

        digest = hashlib.new(algorithm)
        path = self.env["pathname"]
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                digest.update(chunk)
        actual = digest.hexdigest()
        if actual != expected:
            raise ProcessorError(
                f"{path}: {algorithm} {actual}, expected {expected}"
            )
        self.output(f"{algorithm} matches {expected}")


if __name__ == "__main__":
    PROCESSOR = ChecksumVerifier()
    PROCESSOR.execute_shell()
