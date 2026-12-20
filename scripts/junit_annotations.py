"""Print GitHub Actions error annotations for failed tests in JUnit XML files.

Usage: python scripts/junit_annotations.py junit-*.xml

Annotations appear on the workflow run summary, so a failure can be read
without opening (or having permission to download) the full job log.
Uses only the standard library; the XML is produced by our own pytest run.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET  # noqa: S405 - trusted input: our own pytest output

MAX_ANNOTATIONS = 10  # GitHub shows at most 10 error annotations per step
MAX_MESSAGE = 3000


def escape(text: str) -> str:
    # Workflow-command escaping for the message part.
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def escape_property(text: str) -> str:
    return escape(text).replace(":", "%3A").replace(",", "%2C")


def main(paths: list[str]) -> int:
    emitted = 0
    for path in paths:
        try:
            root = ET.parse(path).getroot()
        except (OSError, ET.ParseError) as exc:
            print(f"::warning::could not read {path}: {exc}")
            continue
        for case in root.iter("testcase"):
            for problem in list(case.findall("failure")) + list(case.findall("error")):
                if emitted >= MAX_ANNOTATIONS:
                    return 0
                name = f"{case.get('classname')}::{case.get('name')}"
                body = (problem.get("message") or "") + "\n" + (problem.text or "")
                if len(body) > MAX_MESSAGE:
                    body = body[:MAX_MESSAGE] + "\n... (truncated)"
                print(f"::error title={escape_property(name)}::{escape(body)}")
                emitted += 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
