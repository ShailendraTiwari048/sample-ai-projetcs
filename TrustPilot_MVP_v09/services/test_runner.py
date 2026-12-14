"""Isolated pytest execution and test-level result extraction."""
import ast
import json
import os
import re
import sys
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from services.quality import classify_failure


def _safe_write(base, files):
    for name, content in (files or {}).items():
        rel = PurePosixPath(str(name).replace('\\', '/'))
        if rel.is_absolute() or '..' in rel.parts:
            raise ValueError(f'Unsafe path: {name}')
        target = base.joinpath(*rel.parts).resolve()
        if base not in target.parents:
            raise ValueError(f'Unsafe path: {name}')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content), encoding='utf-8')


def _test_descriptions(test_files):
    descriptions = {}
    for filename, source in (test_files or {}).items():
        try:
            tree = ast.parse(source)
        except (SyntaxError, TypeError):
            continue
        lines = source.splitlines()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                doc = ast.get_docstring(node)
                if not doc:
                    # Support the user's requested comment immediately above a test.
                    comments = []
                    index = node.lineno - 2
                    while index >= 0 and lines[index].lstrip().startswith("#"):
                        comments.insert(0, lines[index].lstrip()[1:].strip())
                        index -= 1
                    doc = " ".join(comments)
                descriptions[f"{filename}::{node.name}"] = doc or node.name.replace("_", " ").strip()
    return descriptions


def _functionality_map(test_names, scenarios):
    rows = []
    scenarios = [str(x).strip() for x in (scenarios or []) if str(x).strip()]
    for scenario in scenarios:
        words = {w for w in re.findall(r'[a-zA-Z]{4,}', scenario.lower())
                 if w not in {'should','must','with','from','that','this','when','then','into','have','does','check','validate'}}
        matched = []
        for item in test_names:
            test_text = (item.get('name', '') + " " + item.get('description', '')).lower().replace('_', ' ')
            tokens = set(re.findall(r'[a-zA-Z]{4,}', test_text))
            overlap = len(words & tokens)
            if overlap >= 1:
                matched.append(item)
        rows.append({'functionality': scenario,
                     'status': 'Mapped to executed test' if matched else 'No matching executed test',
                     'tests': [x['name'] for x in matched]})
    return rows


def _parse_test_results(output, test_files):
    descriptions = _test_descriptions(test_files)
    rows = []
    # pytest -v emits one test node per line; parse only explicit outcomes.
    for line in output.splitlines():
        match = re.search(r'(?P<node>[^\s]+::[^\s]+)\s+(?P<status>PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)', line)
        if not match:
            continue
        node = match.group("node")
        file_part, test_part = node.split("::", 1)
        rows.append({
            "target_file": file_part,
            "test_case": descriptions.get(node, test_part.replace("_", " ")),
            "test_name": node,
            "status": match.group("status"),
            "passed": match.group("status") in ("PASSED", "XPASS"),
        })
    return rows


def _summary_counts(output):
    summary = re.search(r'(?m)(?P<summary>(?:\d+\s+)?(?:passed|failed|error|errors|skipped|xfailed|xpassed)(?:,\s*\d+\s+(?:passed|failed|error|errors|skipped|xfailed|xpassed))*)\s+in\s+[0-9.]+s', output)
    if summary:
        counts = {k: 0 for k in ("passed", "failed", "errors", "skipped")}
        for number, word in re.findall(r'(\d+)\s+(passed|failed|errors?|skipped)', summary.group("summary")):
            key = "errors" if word.startswith("error") else word
            counts[key] += int(number)
        return counts
    # Fallback to pytest node outcomes.
    return {"passed": len(re.findall(r'(?m)^.*::.*\sPASSED\s*$', output)),
            "failed": len(re.findall(r'(?m)^.*::.*\sFAILED\s*$', output)),
            "errors": len(re.findall(r'(?m)^.*::.*\sERROR\s*$', output)),
            "skipped": len(re.findall(r'(?m)^.*::.*\sSKIPPED\s*$', output))}


def execute_python_tests(source_files, test_files, timeout=90, scenarios=None):
    if not test_files:
        return {'success': False, 'passed': 0, 'failed': 0, 'output': 'No test files provided.',
                'test_names': [], 'test_results': [],
                'failure_classification': classify_failure('No test files provided.'),
                'coverage_percent': None, 'functionality_coverage': _functionality_map([], scenarios)}
    with tempfile.TemporaryDirectory(prefix='ingenai_tests_') as tmp:
        base = Path(tmp).resolve()
        try:
            _safe_write(base, source_files)
            _safe_write(base, test_files)
        except Exception as exc:
            return {'success': False, 'passed': 0, 'failed': 1, 'output': str(exc),
                    'test_names': [], 'test_results': [],
                    'failure_classification': classify_failure(str(exc)),
                    'coverage_percent': None, 'functionality_coverage': _functionality_map([], scenarios)}
        env = os.environ.copy()
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        env['PYTHONPATH'] = str(base)
        coverage_json = base / 'coverage.json'
        (base / '.coveragerc').write_text('[run]\nsource = .\nomit = */test_*.py, */tests/*\n', encoding='utf-8')
        command = [sys.executable, '-m', 'pytest', '-v', '--no-header', '--disable-warnings', '--tb=short']
        try:
            import pytest_cov  # noqa: F401
            command += [f'--cov={base}', '--cov-config=.coveragerc',
                        f'--cov-report=json:{coverage_json}', '--cov-report=term-missing:skip-covered']
            coverage_enabled = True
        except ImportError:
            coverage_enabled = False
        try:
            proc = subprocess.run(command, cwd=base, env=env, capture_output=True, text=True,
                                  timeout=timeout, shell=False)
            output = (proc.stdout or '') + '\n' + (proc.stderr or '')
            clean_output = re.sub(r"\x1b\[[0-9;]*m", "", output)
            counts = _summary_counts(clean_output)
            passed = counts["passed"]
            failed = counts["failed"] + counts["errors"]
            test_results = _parse_test_results(clean_output, test_files)
            # When collection/import fails, pytest may have no per-test outcome lines.
            if proc.returncode and passed == 0 and failed == 0:
                failed = 1
            names = [{"name": row["test_name"], "description": row["test_case"],
                      "passed": row["passed"], "status": row["status"]} for row in test_results]
            coverage_percent, coverage_files = None, []
            if coverage_enabled and coverage_json.exists():
                try:
                    report = json.loads(coverage_json.read_text(encoding='utf-8'))
                    coverage_percent = round(float(report.get('totals', {}).get('percent_covered', 0)), 1)
                    for name, detail in report.get('files', {}).items():
                        if name.endswith('.py') and 'test_' not in Path(name).name:
                            summary = detail.get('summary', {})
                            file_name = str(Path(name).relative_to(base)) if Path(name).is_absolute() and base in Path(name).parents else name
                            coverage_files.append({'file': file_name,
                                'coverage_percent': round(float(summary.get('percent_covered', 0)), 1),
                                'covered_lines': summary.get('covered_lines', 0),
                                'total_lines': summary.get('num_statements', 0)})
                    coverage_files.sort(key=lambda x: x['coverage_percent'])
                except Exception:
                    pass
            failure = None
            if proc.returncode:
                # Prefer the first failing test section over unrelated summary text.
                failure_text = clean_output
                marker = re.search(r'(?m)^_{3,} .*? _{3,}\s*$', clean_output)
                if marker:
                    failure_text = clean_output[marker.start():]
                failure = classify_failure(failure_text)
            return {'success': proc.returncode == 0, 'passed': passed, 'failed': failed,
                    'skipped': counts["skipped"], 'output': output[-16000:],
                    'test_names': names, 'test_results': test_results, 'returncode': proc.returncode,
                    'coverage_percent': coverage_percent, 'coverage_files': coverage_files,
                    'coverage_available': coverage_percent is not None,
                    'functionality_coverage': _functionality_map(names, scenarios),
                    'failure_classification': failure}
        except subprocess.TimeoutExpired:
            message = f'Test execution timed out after {timeout}s.'
            return {'success': False, 'passed': 0, 'failed': 1, 'output': message,
                    'test_names': [], 'test_results': [],
                    'failure_classification': classify_failure(message), 'coverage_percent': None,
                    'functionality_coverage': _functionality_map([], scenarios)}
        except Exception as exc:
            return {'success': False, 'passed': 0, 'failed': 1, 'output': str(exc),
                    'test_names': [], 'test_results': [],
                    'failure_classification': classify_failure(str(exc)), 'coverage_percent': None,
                    'functionality_coverage': _functionality_map([], scenarios)}
