import os
import ast
import re
import shutil
import subprocess
from pathlib import Path

SOURCE_EXTS = {'.py', '.js', '.jsx', '.ts', '.tsx', '.java', '.cs', '.go'}
IGNORE_DIRS = {'.git', 'node_modules', '.venv', 'venv', '__pycache__', 'dist', 'build'}


def clone_public_repo(url, workspace):
    if not re.match(r'^https://github\.com/[\w.-]+/[\w.-]+(?:\.git)?/?$', url):
        raise ValueError('Please provide a public GitHub HTTPS repository URL.')
    workspace = Path(workspace).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    name = url.rstrip('/').split('/')[-1].removesuffix('.git')
    dest = workspace / re.sub(r'[^A-Za-z0-9_.-]', '_', name)
    if dest.exists():
        shutil.rmtree(dest)
    result = subprocess.run(['git', 'clone', '--depth', '1', url, str(dest)], capture_output=True, text=True, timeout=180)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout)[-4000:])
    return dest, name


def _python_complexity(content):
    try:
        parsed = ast.parse(content)
    except SyntaxError:
        return []
    rows = []
    class Visitor(ast.NodeVisitor):
        def visit_FunctionDef(self, node):
            score = 1
            for child in ast.walk(node):
                if isinstance(child, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.With, ast.Assert, ast.comprehension)):
                    score += 1
                elif isinstance(child, ast.BoolOp):
                    score += max(0, len(child.values) - 1)
                elif isinstance(child, ast.IfExp):
                    score += 1
            rows.append({'function': node.name, 'complexity': score})
            self.generic_visit(node)
        visit_AsyncFunctionDef = visit_FunctionDef
    Visitor().visit(parsed)
    return rows


def _inspect_issues(rel, content):
    issues = []
    for line_no, line in enumerate(content.splitlines(), 1):
        stripped = line.strip()
        patterns = [
            (r'\bTODO\b|\bFIXME\b|\bXXX\b', 'Info', 'Unresolved marker', 'TODO/FIXME marker should be reviewed.'),
            (r'\beval\s*\(', 'High', 'Dynamic eval usage', 'Dynamic evaluation can execute untrusted input.'),
            (r'\bexec\s*\(', 'High', 'Dynamic exec usage', 'Dynamic code execution should be avoided or tightly controlled.'),
            (r'\bexcept\s*:\s*$', 'Medium', 'Bare exception handler', 'Bare except can hide unexpected failures.'),
            (r'(password|secret|api[_-]?key)\s*=\s*[\'\"][^\'\"]{6,}[\'\"]', 'High', 'Possible hard-coded secret', 'Review this value and move secrets to a secure configuration store.'),
        ]
        for pattern, severity, title, detail in patterns:
            if re.search(pattern, stripped, re.IGNORECASE):
                issues.append({'file': rel, 'line': line_no, 'severity': severity, 'title': title, 'detail': detail})
    return issues


def scan_repository(repo_path):
    repo = Path(repo_path)
    files, snippets, hotspots, source_contents, issues = [], [], [], {}, []
    functions = test_files = 0
    total_source_bytes = 0
    for path in repo.rglob('*'):
        if not path.is_file() or any(part in IGNORE_DIRS for part in path.parts):
            continue
        if path.name.lower().startswith('test_') or '.test.' in path.name or '.spec.' in path.name:
            test_files += 1
        if path.suffix.lower() not in SOURCE_EXTS:
            continue
        try:
            size = path.stat().st_size
            if size > 350000 or total_source_bytes > 4_000_000:
                continue
            content = path.read_text(encoding='utf-8', errors='ignore')
        except OSError:
            continue
        rel = path.relative_to(repo).as_posix()
        files.append(rel)
        total_source_bytes += len(content.encode('utf-8', errors='ignore'))
        if len(snippets) < 12:
            snippets.append({'file': rel, 'content': content[:7000]})
        source_contents[rel] = content
        issues.extend(_inspect_issues(rel, content))
        if path.suffix.lower() == '.py':
            rows = _python_complexity(content)
            functions += len(rows)
            maximum = max([x['complexity'] for x in rows], default=0)
        else:
            maximum = 1 + len(re.findall(r'\b(if|else\s+if|for|while|case|catch|&&|\|\|)\b', content))
            functions += len(re.findall(r'\bfunction\s+\w+|\bdef\s+\w+|\bfunc\s+\w+', content))
        hotspots.append({'file': rel, 'complexity': maximum})
    hotspots.sort(key=lambda x: x['complexity'], reverse=True)
    total = sum(x['complexity'] for x in hotspots) or 1
    for item in hotspots:
        item['share_percent'] = round(item['complexity'] / total * 100, 1)
    high_medium = sum(1 for x in issues if x['severity'] in ('High', 'Medium'))
    score = max(0, min(100, 100 - high_medium * 8 - sum(x['complexity'] for x in hotspots if x['complexity'] > 10) * 2))
    return {'files_scanned': len(files), 'functions': functions, 'test_files': test_files,
            'complexity_hotspots': hotspots[:30], 'health_score': score, 'source_files': files,
            'source_snippets': snippets, 'source_contents': source_contents, 'issues': issues[:150],
            'complexity_note': 'Python uses AST-based cyclomatic estimates. Other languages use lightweight token heuristics, not compiler-grade analysis.',
            'health_note': 'Indicative static heuristic based on detected patterns and complexity; not a security certification.'}


def build_repo_test_plan(report):
    plan = []
    for item in report.get('source_snippets', []):
        name, content = item['file'], item['content']
        funcs = re.findall(r'(?m)^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(', content)
        funcs += re.findall(r'(?m)^\s*(?:export\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(', content)
        routes = re.findall(r"(?i)(?:route|app\.(?:get|post|put|delete|patch))\s*\(\s*['\"]([^'\"]+)", content)
        for fn in funcs[:5]:
            plan.extend([f'Validate expected behaviour and return type of `{fn}` in `{name}`.',
                         f'Test invalid, empty and boundary inputs for `{fn}` in `{name}`.'])
        for route in routes[:4]:
            plan.extend([f'Verify route `{route}` handles a valid request and returns the expected response.',
                         f'Verify route `{route}` rejects malformed or missing request data.'])
    if not plan:
        plan = ['Verify the application starts with documented configuration.',
                'Exercise main public functions with valid input and expected outputs.',
                'Test invalid, missing and boundary inputs and safe error handling.',
                'Verify dependency and configuration failures are handled predictably.']
    return list(dict.fromkeys(plan))[:30]


def generate_repo_pytest_files(report):
    from services.config import settings
    import json
    cfg = settings()
    python_sources = [x for x in report.get('source_snippets', []) if x['file'].endswith('.py')]
    if not python_sources:
        return {}, 'Executable test generation currently requires Python source files; inferred scenarios remain available for other languages.'
    context = '\n\n'.join('FILE: ' + x['file'] + '\n' + x['content'][:3500] for x in python_sources[:4])
    prompt = '''Generate pytest tests for the repository source below. Return JSON only with this schema: {"test_files":{"tests/test_generated_repo.py":"complete pytest source"}}.
Use imports matching visible module paths. Do not alter application code. Do not invent expected business values. Prefer smoke, input validation, boundary and error-path tests. Use pytest.skip for uncertain expectations.
SOURCE:\n''' + context
    try:
        if cfg['provider'] == 'ollama':
            from ollama import Client
            response = Client(host=cfg['ollama_host']).chat(model=cfg['model'], messages=[
                {'role': 'system', 'content': 'You are a careful Python QA engineer. Return valid JSON only.'},
                {'role': 'user', 'content': prompt}], format='json', keep_alive=os.getenv('OLLAMA_KEEP_ALIVE', '10m'), options={'temperature': 0.1, 'num_ctx': int(os.getenv('OLLAMA_NUM_CTX', '4096')), 'num_predict': 2048})
            raw = response['message']['content']
        elif cfg['provider'] == 'openai_compatible':
            from openai import OpenAI
            response = OpenAI(base_url=cfg['api_base'], api_key=cfg['api_key'] or 'not-needed').chat.completions.create(
                model=cfg['model'], messages=[{'role': 'system', 'content': 'Return valid JSON only.'},
                {'role': 'user', 'content': prompt}], temperature=0.1, response_format={'type': 'json_object'})
            raw = response.choices[0].message.content
        else:
            return {}, 'Unsupported model provider.'
        tests = json.loads(raw).get('test_files', {})
        return (tests, None) if isinstance(tests, dict) else ({}, 'Model returned an invalid test_files object.')
    except Exception as exc:
        return {}, f'Executable repository test generation failed: {exc}'
