import json
import os
import re
from pathlib import Path
from services.config import settings

SYSTEM_PROMPT = """You are TrustPilot, a senior software architect and coding agent.
Return ONLY valid JSON with keys: project_name, summary, files, test_files, dependencies, analysis.
files/test_files are objects mapping safe relative paths to complete file contents. Never use absolute paths or ../. Never include secrets.
Generate a complete coherent project, not snippets. Implement every explicit requirement and acceptance behaviour. Derive tests from the original requirement, then bind each test to the actual generated public function, route, CLI or UI behaviour. Tests must assert observable results, not merely call functions or assert that no exception occurred. Include positive, negative, missing-field, malformed-input, boundary, date/time and error-path cases where relevant. Add a short descriptive comment immediately above every test function explaining exactly what behaviour it validates. Avoid tests that assert invented response text or status codes: inspect the generated source and use its actual contract while still checking the original requested behaviour. Never use unconditional pytest.skip, xfail, pass-only tests or tautological assertions. Respect selected language and framework exactly.
JavaScript => .js/.jsx and Jest/Vitest; TypeScript => .ts/.tsx; Java => .java; C# => .cs; Go => .go; Python => .py. Never substitute Python for another language. Siebel/Pega selections must produce platform-specific design artifacts, not Python.
analysis arrays (components, test_strategy, risks, improvements) must contain complete strings, not individual characters. Output JSON only, no markdown fences."""

LANGUAGE_EXTENSIONS = {
    "Python": {".py"}, "JavaScript": {".js", ".jsx", ".mjs", ".cjs"},
    "TypeScript": {".ts", ".tsx"}, "Java": {".java"}, "C#": {".cs"}, "Go": {".go"},
    "Siebel (eScript / Open UI)": set(), "Pega (Platform / PegaRULES)": set(),
}


def parse_json(raw):
    raw = (raw or "").strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start >= 0 and end > start:
            return json.loads(raw[start:end + 1])
        raise ValueError("Model did not return valid JSON. Try a shorter requirement or retry.")


def _normalize_analysis(analysis):
    if not isinstance(analysis, dict):
        return {}
    for key in ("components", "test_strategy", "risks", "improvements"):
        value = analysis.get(key, [])
        if isinstance(value, str):
            analysis[key] = [value]
        elif not isinstance(value, list):
            analysis[key] = [str(value)]
        else:
            analysis[key] = [str(x) for x in value if str(x).strip()]
    return analysis


class GenerationCancelled(Exception):
    """Raised when the user cancels an in-flight streamed generation."""


def _ensure_test_comments(test_files):
    """Ensure generated pytest functions explain their intent without changing assertions."""
    import ast
    normalized = {}
    for filename, content in (test_files or {}).items():
        if not str(filename).endswith(".py") or not isinstance(content, str):
            normalized[filename] = content
            continue
        try:
            parsed = ast.parse(content)
        except SyntaxError:
            normalized[filename] = content
            continue
        lines = content.splitlines()
        insertions = []
        for node in ast.walk(parsed):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or not node.name.startswith("test_"):
                continue
            if ast.get_docstring(node):
                continue
            previous = node.lineno - 2
            if previous >= 0 and lines[previous].lstrip().startswith("#"):
                continue
            description = node.name.removeprefix("test_").replace("_", " ").strip()
            comment = f"# Test case: Verify {description}."
            insertions.append((node.lineno - 1, comment))
        for index, comment in sorted(insertions, reverse=True):
            lines.insert(index, comment)
        normalized[filename] = "\n".join(lines) + ("\n" if content.endswith("\n") else "")
    return normalized


def _call_model_json(system_prompt, user_prompt, *, repair=False, progress_callback=None, cancel_event=None):
    """Shared, latency-tuned JSON call. Keep model resident to avoid repeated cold starts."""
    cfg = settings()
    num_ctx = int(os.getenv("OLLAMA_NUM_CTX", "8192" if repair else "6144"))
    num_predict = int(os.getenv("OLLAMA_NUM_PREDICT_REPAIR", "4096") if repair else os.getenv("OLLAMA_NUM_PREDICT", "6144"))
    pieces = []
    total_chars = [0]
    def emit_progress():
        if progress_callback:
            # This is a real streamed-output indicator, not a token-exact completion percentage.
            chars = total_chars[0]
            pct = min(90, 18 + int(chars / 12000 * 72))
            progress_callback(pct, f"Receiving model output ({chars:,} characters)...")
    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise GenerationCancelled("Generation stopped by user. No project files were saved.")
    if cfg["provider"] == "ollama":
        from ollama import Client
        stream = Client(host=cfg["ollama_host"]).chat(
            model=cfg["model"],
            messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
            format="json", stream=True, keep_alive=os.getenv("OLLAMA_KEEP_ALIVE", "10m"),
            options={"temperature": 0.1, "top_p": 0.9, "num_ctx": num_ctx, "num_predict": num_predict},
        )
        for chunk in stream:
            check_cancel()
            part = chunk.get("message", {}).get("content", "")
            if part:
                pieces.append(part)
                total_chars[0] += len(part)
                emit_progress()
        check_cancel()
        return "".join(pieces)
    if cfg["provider"] == "openai_compatible":
        from openai import OpenAI
        stream = OpenAI(base_url=cfg["api_base"], api_key=cfg["api_key"] or "not-needed").chat.completions.create(
            model=cfg["model"], messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
            temperature=0.1, response_format={"type": "json_object"}, max_tokens=num_predict, stream=True,
        )
        for chunk in stream:
            check_cancel()
            if chunk.choices and chunk.choices[0].delta.content:
                pieces.append(chunk.choices[0].delta.content)
                total_chars[0] += len(chunk.choices[0].delta.content)
                emit_progress()
        check_cancel()
        return "".join(pieces)
    raise ValueError("LLM_PROVIDER must be ollama or openai_compatible.")


def _ensure_pipeline(data, language, framework):
    """Create a useful Azure Pipelines YAML deterministically when requested."""
    if language == "Python":
        body = """trigger:\n  - main\n\npool:\n  vmImage: ubuntu-latest\n\nsteps:\n  - task: UsePythonVersion@0\n    inputs:\n      versionSpec: '3.11'\n    displayName: 'Use Python 3.11'\n\n  - script: |\n      python -m pip install --upgrade pip\n      if [ -f requirements.txt ]; then pip install -r requirements.txt; fi\n      pip install pytest\n    displayName: 'Install dependencies'\n\n  - script: python -m pytest -q\n    displayName: 'Run unit tests'\n"""
    elif language in ("JavaScript", "TypeScript"):
        body = """trigger:\n  - main\n\npool:\n  vmImage: ubuntu-latest\n\nsteps:\n  - task: NodeTool@0\n    inputs:\n      versionSpec: '20.x'\n  - script: npm ci\n    displayName: 'Install dependencies'\n  - script: npm test -- --runInBand\n    displayName: 'Run unit tests'\n"""
    elif language == "Java":
        body = """trigger:\n  - main\n\npool:\n  vmImage: ubuntu-latest\n\nsteps:\n  - task: Maven@4\n    inputs:\n      mavenPomFile: 'pom.xml'\n      goals: 'test package'\n"""
    elif language == "C#":
        body = """trigger:\n  - main\n\npool:\n  vmImage: ubuntu-latest\n\nsteps:\n  - task: UseDotNet@2\n    inputs:\n      packageType: sdk\n      version: '8.x'\n  - script: dotnet restore\n  - script: dotnet build --no-restore\n  - script: dotnet test --no-build\n"""
    elif language == "Go":
        body = """trigger:\n  - main\n\npool:\n  vmImage: ubuntu-latest\n\nsteps:\n  - task: GoTool@0\n    inputs:\n      version: '1.22'\n  - script: go test ./...\n    displayName: 'Run Go tests'\n"""
    else:
        body = """trigger:\n  - main\n\npool:\n  vmImage: ubuntu-latest\n\nsteps:\n  - script: echo 'Add platform-specific build and test steps after validating this pipeline.'\n    displayName: 'Placeholder validation step'\n"""
    data.setdefault("files", {})["azure-pipelines.yml"] = body


def _demo_project(prompt, language, framework, complexity, tests, readme, docker, ci):
    files, test_files = {}, {}
    if language == "Python":
        files["main.py"] = 'def greet(name):\n    if not name.strip():\n        raise ValueError("Name is required")\n    return f"Hello, {name}!"\n'
        files["requirements.txt"] = ""
        if tests:
            test_files["tests/test_main.py"] = 'import pytest\nfrom main import greet\n\ndef test_greet():\n    assert greet("TrustPilot") == "Hello, TrustPilot!"\n\ndef test_blank_name():\n    with pytest.raises(ValueError):\n        greet(" ")\n'
    elif language == "JavaScript":
        files["src/index.js"] = 'function greet(name) {\n  if (!name || !name.trim()) throw new Error("Name is required");\n  return `Hello, ${name}!`;\n}\nmodule.exports = { greet };\n'
        files["package.json"] = json.dumps({"name":"trustpilot-generated-project","version":"1.0.0","main":"src/index.js","scripts":{"test":"jest"},"devDependencies":{"jest":"^29.7.0"}}, indent=2)
        if tests: test_files["tests/index.test.js"] = "const { greet } = require('../src/index');\ntest('greets a name', () => { expect(greet('TrustPilot')).toBe('Hello, TrustPilot!'); });\ntest('rejects blank names', () => { expect(() => greet(' ')).toThrow('Name is required'); });\n"
    elif language == "TypeScript":
        files["src/index.ts"] = 'export function greet(name: string): string {\n  if (!name.trim()) throw new Error("Name is required");\n  return `Hello, ${name}!`;\n}\n'
        files["package.json"] = json.dumps({"name":"trustpilot-generated-project","version":"1.0.0","scripts":{"test":"jest"},"devDependencies":{"typescript":"^5.0.0","jest":"^29.7.0"}}, indent=2)
        if tests: test_files["tests/index.test.ts"] = "import { greet } from '../src/index';\ntest('greets a name', () => { expect(greet('TrustPilot')).toBe('Hello, TrustPilot!'); });\n"
    elif language == "Java":
        files["src/main/java/App.java"] = 'public class App {\n    public static String greet(String name) {\n        if (name == null || name.isBlank()) throw new IllegalArgumentException("Name is required");\n        return "Hello, " + name + "!";\n    }\n}\n'
        files["pom.xml"] = "<project><modelVersion>4.0.0</modelVersion><groupId>demo</groupId><artifactId>trustpilot</artifactId><version>1.0</version></project>\n"
        if tests: test_files["src/test/java/AppTest.java"] = 'import static org.junit.jupiter.api.Assertions.*;\nimport org.junit.jupiter.api.Test;\nclass AppTest { @Test void greetingWorks() { assertEquals("Hello, TrustPilot!", App.greet("TrustPilot")); } }\n'
    elif language == "C#":
        files["Program.cs"] = 'static string Greet(string name) { if (string.IsNullOrWhiteSpace(name)) throw new ArgumentException("Name is required"); return $"Hello, {name}!"; }\nConsole.WriteLine(Greet("TrustPilot"));\n'
        files["TrustPilot.csproj"] = '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>\n'
        if tests: test_files["tests/TrustPilotTests.cs"] = "// Add xUnit tests for Greet here.\n"
    elif language == "Go":
        files["main.go"] = 'package main\n\nimport "fmt"\n\nfunc Greet(name string) string { return fmt.Sprintf("Hello, %s!", name) }\nfunc main() { fmt.Println(Greet("TrustPilot")) }\n'
        files["go.mod"] = "module trustpilot-generated-project\n\ngo 1.22\n"
        if tests: test_files["main_test.go"] = 'package main\n\nimport "testing"\n\nfunc TestGreet(t *testing.T) { if Greet("TrustPilot") != "Hello, TrustPilot!" { t.Fatal("unexpected greeting") } }\n'
    elif language == "Siebel (eScript / Open UI)":
        files["design/README.md"] = "# Siebel implementation blueprint\n\nValidate Siebel objects and APIs against your installed version before import.\n"
        files["design/implementation_checklist.md"] = "# Siebel implementation checklist\n\n- Identify business components and applets\n- Define business services and workflows\n- Implement eScript/Open UI extensions\n- Define REST/SOAP contracts\n"
    elif language == "Pega (Platform / PegaRULES)":
        files["design/README.md"] = "# Pega implementation blueprint\n\nValidate rule names and implementation details against your Pega version.\n"
        files["design/implementation_checklist.md"] = "# Pega implementation checklist\n\n- Define case types and lifecycle stages\n- Define data objects and data pages\n- Configure views and decision rules\n- Define integrations\n"
    if readme: files["README.md"] = f"# TrustPilot generated {language} project\n\nReview the generated source and dependencies before running.\n"
    if docker: files["Dockerfile"] = "FROM python:3.11-slim\nWORKDIR /app\nCOPY . .\n"
    data = {"project_name":"trustpilot_demo_project", "summary":f"Language-specific {language} demo scaffold. Set DEMO_MODE=false for prompt-driven generation.",
            "files":files, "test_files":test_files, "dependencies":["pytest"] if language == "Python" and tests else [],
            "analysis":{"architecture":f"Starter {language} project using {framework}.","complexity":complexity,
            "complexity_reason":"Demo scaffold analysis; use DEMO_MODE=false for requirement-specific output.",
            "components":["Application entry point","Business logic","Test suite"],
            "test_strategy":["Valid input behaviour","Invalid input behaviour","Boundary conditions"],
            "risks":["Demo mode creates a starter scaffold rather than implementing the full prompt."],
            "improvements":["Use a configured model with DEMO_MODE=false for prompt-specific generation."],
            "deployment_notes":"Review runtime and dependencies before deployment."}}
    if ci: _ensure_pipeline(data, language, framework)
    return data


def generate_project(prompt, language, app_type, framework, complexity, ui_style,
                     include_tests=True, include_readme=True, include_docker=False, include_ci=False,
                     progress_callback=None, cancel_event=None):
    cfg = settings()
    if cancel_event is not None and cancel_event.is_set():
        raise GenerationCancelled("Generation stopped by user. No project files were saved.")
    if cfg["demo"]:
        return _demo_project(prompt, language, framework, complexity, include_tests, include_readme, include_docker, include_ci)
    user_prompt = f"""Build a complete, runnable {language} project for this requirement. Be concise but implement the requested behaviour fully.
REQUIREMENT:\n{prompt}\n\nOPTIONS: language={language}; project_type={app_type}; framework={framework}; complexity={complexity}; UI={ui_style}; tests={include_tests}; README={include_readme}; Docker={include_docker}; Azure_Pipeline={include_ci}.
Return JSON with project_name, summary, files, test_files, dependencies, analysis. Keep files focused; avoid unnecessary boilerplate. Tests must be independently derived from requirements and include positive, negative and boundary cases. Include only files needed to run the project."""
    if progress_callback:
        progress_callback(12, "Requirement and technology instructions prepared...")
        progress_callback(18, "Waiting for streamed model generation...")
    raw = _call_model_json(SYSTEM_PROMPT, user_prompt, progress_callback=progress_callback, cancel_event=cancel_event)
    if cancel_event is not None and cancel_event.is_set():
        raise GenerationCancelled("Generation stopped by user. No project files were saved.")
    if progress_callback:
        progress_callback(92, "Parsing and validating generated project artifacts...")
    data = parse_json(raw)
    defaults = {"project_name":"trustpilot_project","summary":"","files":{},"test_files":{},"dependencies":[],"analysis":{}}
    for key, default in defaults.items(): data.setdefault(key, default)
    if not isinstance(data["files"], dict) or not isinstance(data["test_files"], dict):
        raise ValueError("Invalid model output: files and test_files must be JSON objects.")
    if not isinstance(data["dependencies"], list):
        data["dependencies"] = [data["dependencies"]] if isinstance(data["dependencies"], str) else []
    data["analysis"] = _normalize_analysis(data["analysis"])
    if not include_tests:
        data["test_files"] = {}
    else:
        data["test_files"] = _ensure_test_comments(data["test_files"])
    expected = LANGUAGE_EXTENSIONS.get(language)
    if expected:
        actual = {Path(name).suffix.lower() for name in data["files"] if Path(name).suffix.lower() in {".py",".js",".jsx",".mjs",".cjs",".ts",".tsx",".java",".cs",".go"}}
        if actual and not (actual & expected):
            raise ValueError(f"The model returned files for a different language than {language}. No files were saved.")
        if language in ("Python", "JavaScript", "TypeScript", "Java", "C#", "Go") and not actual:
            raise ValueError(f"No {language} source files were returned. No project files were saved.")
    if include_ci:
        _ensure_pipeline(data, language, framework)
    return data



def generate_additional_tests(current_result, changed_files=None):
    """Generate additive tests for changed/new behaviour without rewriting the existing suite."""
    cfg = settings()
    if cfg["demo"]:
        return {}, "Additional AI test generation requires DEMO_MODE=false."
    language = current_result.get("_language", "Python")
    if language != "Python":
        return {}, f"Executable additive test generation currently supports Python/Pytest only, not {language}."
    sources = current_result.get("files", {}) or {}
    existing = current_result.get("test_files", {}) or {}
    source_context = "\\n\\n".join(
        f"FILE: {name}\\n```python\\n{body[:7000]}\\n```"
        for name, body in list(sources.items())[:10] if str(name).endswith(".py")
    )
    existing_context = "\\n\\n".join(
        f"EXISTING TEST FILE: {name}\\n```python\\n{body[:3500]}\\n```"
        for name, body in list(existing.items())[:5]
    )
    changed_list = ", ".join(changed_files or []) or "No explicit changed-file list."
    prompt = f"""Create ADDITIONAL pytest tests after a source-code repair.
Original user requirement (must remain the acceptance source of truth):
{current_result.get('_prompt','')}

Files changed during repair: {changed_list}
Repair diagnosis: {current_result.get('_last_repair_diagnosis','')}

CURRENT SOURCE:
{source_context}

EXISTING TESTS (read-only; do not duplicate or weaken them):
{existing_context}

Return JSON only: {{"test_files": {{"tests/test_additional_behaviour.py": "complete Python pytest source"}}}}.
Rules:
- Add tests only for newly implemented, changed, or previously untested requirements.
- Do not rewrite, delete, rename, weaken, skip, xfail, or change any existing test.
- Every test function must have a preceding comment describing the scenario and an informative test name.
- Assertions must check observable outcomes and expected behaviour using the actual current application interface.
- Do not invent success strings, routes, status codes, fixtures or module imports; inspect the source.
- No placeholder tests, no `assert True`, no unconditional skips, no tests that only call a function without asserting its result.
- If no genuinely new test is justified, return an empty test_files object.
"""
    try:
        raw = _call_model_json(
            "You are a meticulous QA automation engineer. Return only valid JSON. Existing tests are immutable.",
            prompt, repair=True
        )
        data = parse_json(raw)
        proposed = data.get("test_files", {})
        if not isinstance(proposed, dict):
            return {}, "The model returned an invalid test_files object."
        accepted = {}
        for name, body in proposed.items():
            rel = Path(str(name).replace("\\", "/"))
            if rel.is_absolute() or ".." in rel.parts or not rel.parts:
                continue
            if not (str(name).startswith("tests/") or Path(name).name.startswith("test_")):
                continue
            if name in existing or not str(name).endswith(".py") or not isinstance(body, str) or not body.strip():
                continue
            # Syntax-check before accepting an additive test file.
            import ast
            ast.parse(body)
            accepted[name] = body
        return _ensure_test_comments(accepted), None
    except Exception as exc:
        return {}, f"Additional test generation could not complete: {exc}"


def repair_project(current_result, failure_output, language, app_type, framework, complexity, ui_style):
    """Targeted repair: requirement + failing assertions + current code; return changed source files only."""
    cfg = settings()
    if cfg["demo"]:
        raise RuntimeError("Self-healing needs DEMO_MODE=false and a reachable configured LLM. Demo mode uses fixed sample scaffolds.")
    files = current_result.get("files", {}) or {}
    tests = current_result.get("test_files", {}) or {}
    # Focus context on the likely failing module(s), while retaining the complete project map for awareness.
    failure = (failure_output or "")[-6500:]
    file_names = list(files)
    relevant = []
    for name in file_names:
        stem = Path(name).stem.lower()
        if stem and stem in failure.lower(): relevant.append(name)
    if not relevant: relevant = [n for n in file_names if Path(n).suffix.lower() in LANGUAGE_EXTENSIONS.get(language, set())][:5]
    source_context = "\n\n".join(f"FILE: {name}\n```\n{files[name]}\n```" for name in relevant)
    test_context = "\n\n".join(f"TEST FILE: {name}\n```\n{body}\n```" for name, body in list(tests.items())[:4])
    requirement = current_result.get("_prompt", "")
    repair_system = """You are a senior debugging engineer. Diagnose the actual root cause before editing. Return ONLY JSON: {\"changed_files\": {\"relative/path\": \"complete corrected file content\"}, \"diagnosis\": \"root cause\", \"changes\": [\"specific change\"]}. Return only source files that truly need modification. Never return tests. Never weaken, delete, skip, xfail, mock away, or alter test expectations. Never hardcode test outputs. Preserve public interfaces and unrelated behaviour. Keep paths unchanged. If a dependency is truly missing, explain in diagnosis and update the correct manifest only when required."""
    repair_user = f"""REPAIR TASK
Original requirement (source of truth):\n{requirement}\n
Selected stack: {language} / {app_type} / {framework}. Complexity: {complexity}. UI: {ui_style}.

Observed test failures and traceback:\n{failure}

Existing tests (read-only; do not change):\n{test_context[:9000]}

Relevant current source files:\n{source_context[:16000]}

Project files: {file_names}

Work in this order: (1) map failed test to requirement/acceptance behaviour, (2) identify why current implementation violates it, (3) make the smallest correct source change, (4) preserve all other behaviour. Return complete contents for each changed source file only. Do not regenerate the whole application."""
    raw = _call_model_json(repair_system, repair_user, repair=True)
    data = parse_json(raw)
    changed = data.get("changed_files", {})
    if not isinstance(changed, dict) or not changed:
        raise ValueError("The repair model did not return any changed_files. Original project was not modified.")
    # Strictly validate paths and prevent tests or arbitrary paths from being replaced.
    safe_changed = {}
    for name, content in changed.items():
        rel = Path(str(name).replace("\\", "/"))
        if rel.is_absolute() or ".." in rel.parts or not rel.parts:
            raise ValueError(f"Unsafe path returned by repair model: {name}")
        if name in tests or "test" in rel.name.lower():
            raise ValueError("Repair attempted to modify a test file. Tests are immutable during self-healing.")
        if name not in files:
            raise ValueError(f"Repair attempted to add or rename {name}; only existing source files may be edited in this repair pass.")
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f"Repair returned empty content for {name}.")
        safe_changed[name] = content
    return {"files": safe_changed, "diagnosis": str(data.get("diagnosis", "Root cause analysis not supplied.")),
            "changes": data.get("changes", []) if isinstance(data.get("changes", []), list) else []}
