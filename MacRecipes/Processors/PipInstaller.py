#!/usr/local/autopkg/python
"""Installs Python packages from PyPI into a standalone Python, wheels only.

When pins_url is set, every name==version line in that file is installed
first without dependencies, so the publisher's own pins win. pip then installs
`requirements` and resolves whatever the pins leave out. Only wheels are
accepted, so no package's build code runs here.

pip runs isolated (-I) with the environment's PIP_* settings and any pip
configuration file ignored.
"""

import os
import re
import subprocess
import tempfile
import urllib.request

from autopkglib import Processor, ProcessorError

__all__ = ["PipInstaller"]

_PIN = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*([^\s;#]+)")


class PipInstaller(Processor):
    """Installs Python packages from PyPI into a standalone Python, wheels only."""

    description = __doc__
    input_variables = {
        "python": {"required": True, "description": "The python3 to install into."},
        "requirements": {
            "required": True,
            "description": "Requirement specifiers to install, e.g. ['azure-cli==2.94.1'].",
        },
        "pins_url": {
            "required": False,
            "description": "A requirements file of name==version pins to install first.",
        },
    }
    output_variables = {}

    def _pip(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PIP_")}
        env["PIP_CONFIG_FILE"] = os.devnull
        cmd = [
            self.env["python"], "-I", "-m", "pip", "install",
            "--disable-pip-version-check", "--no-cache-dir", "--no-input",
            "--only-binary", ":all:", *args,
        ]
        result = subprocess.run(cmd, env=env, capture_output=True, text=True)
        if result.returncode:
            raise ProcessorError(f"pip failed:\n{result.stdout}\n{result.stderr}")

    def main(self):
        pins_url = self.env.get("pins_url")
        if pins_url:
            with urllib.request.urlopen(pins_url, timeout=60) as response:
                text = response.read().decode()
            pins = [f"{m[1]}=={m[2]}" for line in text.splitlines() if (m := _PIN.match(line))]
            if not pins:
                raise ProcessorError(f"No name==version pins in {pins_url}")
            with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
                f.write("\n".join(pins) + "\n")
            try:
                self._pip("--no-deps", "-r", f.name)
            finally:
                os.unlink(f.name)
            self.output(f"Installed {len(pins)} pinned packages from {pins_url}")

        self._pip(*self.env["requirements"])
        self.output(f"Installed {', '.join(self.env['requirements'])}")


if __name__ == "__main__":
    PROCESSOR = PipInstaller()
    PROCESSOR.execute_shell()
