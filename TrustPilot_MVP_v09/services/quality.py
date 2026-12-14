"""Static quality helpers and evidence-oriented failure triage."""
from difflib import unified_diff
import re


def classify_failure(output: str) -> dict:
    text = (output or "")
    low = text.lower()
    # Prioritise errors that happen before an application assertion can run.
    rules = [
        ("Syntax", ("syntaxerror", "indentationerror", "invalid syntax", "unexpected indent", "unterminated string", "taberror"),
         True, "Python could not parse or compile a source or test file."),
        ("Dependency", ("modulenotfounderror", "no module named", "importerror", "cannot import name", "distributionnotfound"),
         False, "An import/package could not be resolved. This is usually an environment or dependency issue, not proof of an application logic bug."),
        ("Configuration", ("connection refused", "connectionerror", "environment variable", "permissionerror", "filenotfounderror", "no such file or directory", "keyerror:"),
         False, "Runtime configuration, environment variables, filesystem access or an external service may be blocking the test."),
        ("Test / Fixture", ("fixture '", "fixturedef", "setup error", "teardown error", "error at setup", "error during collection"),
         False, "The test harness, fixture or collection failed before normal application behaviour was validated."),
        ("Timeout / Performance", ("timed out", "timeout", "deadline exceeded"),
         None, "The execution exceeded its time limit. This may be caused by application performance, external dependencies or a test timeout."),
        ("Logic", ("assertionerror", "assert ", "assert not", "expected:", "e       assert", "failed:"),
         True, "The application/test executed and an assertion did not match the observed result. Inspect the failing assertion and application traceback to confirm the root cause."),
    ]
    for category, markers, likely_bug, explanation in rules:
        if any(marker in low for marker in markers):
            # Include a compact evidence line from the failure output.
            evidence = []
            for line in text.splitlines():
                clean = line.strip()
                if clean and (any(m in clean.lower() for m in markers) or clean.startswith(("E ", ">", "File "))):
                    evidence.append(clean[:260])
                if len(evidence) >= 3:
                    break
            return {
                "category": category, "likely_bug": likely_bug,
                "bug_label": "Likely application bug" if likely_bug is True else (
                    "Not necessarily an application bug" if likely_bug is False else "Needs performance investigation"),
                "confidence": "Medium — signature and traceback" if category in ("Syntax", "Dependency", "Logic") else "Low — heuristic",
                "explanation": explanation, "evidence": evidence
            }
    return {
        "category": "Unknown / Environment", "likely_bug": None,
        "bug_label": "Needs manual triage", "confidence": "Low — insufficient evidence",
        "explanation": "No known failure signature matched. Review the first traceback, failing assertion, fixture setup and runtime configuration.",
        "evidence": [line.strip()[:260] for line in text.splitlines() if line.strip()][:3]
    }


def build_file_diffs(before: dict, after: dict) -> list[dict]:
    before, after = before or {}, after or {}
    rows = []
    for name in sorted(set(before) | set(after)):
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        status = 'Added' if old is None else ('Deleted' if new is None else 'Modified')
        diff = ''.join(unified_diff(str(old or '').splitlines(keepends=True),
                                    str(new or '').splitlines(keepends=True),
                                    fromfile=f'before/{name}', tofile=f'after/{name}'))
        rows.append({'file': name, 'status': status, 'diff': diff})
    return rows
