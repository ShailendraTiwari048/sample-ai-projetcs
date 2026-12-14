import os
import re
import json
import time
import shutil
import sqlite3
import tempfile
import subprocess
import threading
import queue
from pathlib import Path, PurePosixPath
from datetime import datetime

import streamlit as st
from services.generator import generate_project, repair_project, generate_additional_tests, GenerationCancelled
from services.project_utils import build_zip, safe_name, save_project, tree
from services.config import settings
from services.repo_tools import clone_public_repo, scan_repository, build_repo_test_plan, generate_repo_pytest_files
from services.test_runner import execute_python_tests
from services.quality import build_file_diffs

st.set_page_config(page_title="TrustPilot v0.9 | AI Engineering Workspace", page_icon="⚡", layout="wide")

ROOT = Path(__file__).parent.resolve()
DB_PATH = ROOT / "ingenai_history.db"
cfg = settings()

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Space+Grotesk:wght@500;600;700&display=swap');
html,body,[class*="css"]{font-family:'DM Sans',sans-serif}
.stApp{background:radial-gradient(circle at 10% 0%,#172554 0,#0b1220 38%,#080d18 80%);color:#e5e7eb}
.block-container{max-width:1550px;padding-top:1.1rem}
section[data-testid="stSidebar"]{background:linear-gradient(180deg,#101b35,#0b1220);border-right:1px solid #263650}
.hero{padding:28px 30px;border:1px solid #334155;border-radius:20px;background:linear-gradient(115deg,rgba(30,64,175,.4),rgba(15,23,42,.92) 58%,rgba(13,148,136,.2));margin-bottom:20px}
.kicker{color:#67e8f9;font-size:11px;font-weight:700;letter-spacing:2px}
.hero h1{font-family:'Space Grotesk';font-size:36px;line-height:1.15;color:#f8fafc;margin:10px 0}
.hero p{color:#cbd5e1;max-width:900px}
.pill{display:inline-block;padding:6px 10px;margin:7px 5px 0 0;border:1px solid #155e75;border-radius:999px;color:#bae6fd;font-size:11px}
.section{font-family:'Space Grotesk';font-size:20px;font-weight:700;color:#f1f5f9;margin:10px 0 5px}
.subtle,.note{color:#94a3b8;font-size:13px}
div[data-testid="stMetric"]{background:#111c30;border:1px solid #334155;padding:13px;border-radius:13px;min-width:0}
div[data-testid="stMetric"] label{white-space:normal}
div[data-testid="stMetric"] [data-testid="stMetricValue"]{font-size:clamp(1.0rem,1.8vw,1.65rem);overflow-wrap:anywhere;word-break:break-word;white-space:normal;line-height:1.18}
div[data-testid="stMetric"] [data-testid="stMetricValue"] div{white-space:normal;overflow-wrap:anywhere;word-break:break-word}
.prompt-heading{font-family:'Space Grotesk';font-size:20px;font-weight:700;color:#f1f5f9;margin:10px 0 5px}
.stButton button[kind="primary"]{background:linear-gradient(90deg,#2563eb,#0891b2);border:0;color:white;font-weight:700;border-radius:10px;min-height:44px}
div[data-testid="stCode"]{border:1px solid #334155;border-radius:10px}
.history-item{padding:8px 10px;border:1px solid #263650;border-radius:8px;margin:5px 0;background:#111c30}
.status-green{padding:10px 12px;border:1px solid #166534;background:#052e1a;border-radius:9px;color:#bbf7d0}
.status-red{padding:10px 12px;border:1px solid #991b1b;background:#450a0a;border-radius:9px;color:#fecaca}
.small-muted{font-size:11px;color:#cbd5e1}.stApp p,.stApp label,.stApp li,.stApp [data-testid='stMarkdownContainer']{color:#e2e8f0}.stApp [data-testid='stCaptionContainer']{color:#cbd5e1}.stTextArea textarea,.stTextInput input,.stSelectbox div[data-baseweb='select']{color:#f8fafc!important;background:#111c30!important}.stCode pre,.stCode code{color:#e2e8f0!important}.stAlert p{color:inherit!important}
</style>
""", unsafe_allow_html=True)

def db():
    con = sqlite3.connect(DB_PATH, timeout=20)
    con.execute("PRAGMA busy_timeout=20000")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("""CREATE TABLE IF NOT EXISTS history(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL, name TEXT NOT NULL, created_at TEXT NOT NULL,
        payload TEXT NOT NULL, status TEXT DEFAULT 'Generated'
    )""")
    con.execute("CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    con.commit()
    return con


def migrate_project_history_versions():
    """One-time migration: group previous project generations into readable versions."""
    con = db()
    done = con.execute("SELECT value FROM app_meta WHERE key='project_history_version_migration_v1'").fetchone()
    if done:
        con.close()
        return
    rows = con.execute("SELECT id,name,payload FROM history WHERE kind='project' ORDER BY id ASC").fetchall()
    counters = {}
    for item_id, old_name, raw_payload in rows:
        try:
            payload = json.loads(raw_payload or '{}')
        except Exception:
            payload = {}
        is_repair = payload.get('_history_role') == 'repair' or '(repair' in (old_name or '').lower()
        base = (payload.get('_project_base_name') or payload.get('_display_name') or
                payload.get('project_name') or re.sub(r'\s*\(repair.*$', '', old_name or 'Project')).strip()
        key = safe_name(base)
        if is_repair:
            payload.setdefault('_project_base_name', base)
            con.execute('UPDATE history SET payload=? WHERE id=?', (json.dumps(payload, ensure_ascii=False), item_id))
            continue
        version = counters.get(key, 0)
        version_name = base if version == 0 else f"{base}.v{version:02d}"
        counters[key] = version + 1
        payload['_project_base_name'] = base
        payload['_history_name'] = version_name
        con.execute('UPDATE history SET name=?, payload=? WHERE id=?',
                    (version_name, json.dumps(payload, ensure_ascii=False), item_id))
    con.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES('project_history_version_migration_v1','done')")
    con.commit()
    con.close()


def next_project_history_name(base_name):
    """Return base name for first generation, then .v01, .v02, etc."""
    base = str(base_name or 'TrustPilot project').strip()
    key = safe_name(base)
    con = db()
    rows = con.execute("SELECT name,payload FROM history WHERE kind='project' ORDER BY id ASC").fetchall()
    con.close()
    count = 0
    for name, raw_payload in rows:
        try:
            payload = json.loads(raw_payload or '{}')
        except Exception:
            payload = {}
        if payload.get('_history_role') == 'repair' or '(repair' in (name or '').lower():
            continue
        candidate = payload.get('_project_base_name') or payload.get('_display_name') or payload.get('project_name') or name
        if safe_name(candidate) == key:
            count += 1
    from services.history_utils import versioned_project_name
    return versioned_project_name(base, count)

def save_history(kind, name, payload, status="Generated"):
    con = db()
    con.execute("INSERT INTO history(kind,name,created_at,payload,status) VALUES(?,?,?,?,?)",
                (kind, name, datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 json.dumps(payload, ensure_ascii=False), status))
    con.commit()
    con.close()

migrate_project_history_versions()


def get_history(limit=30):
    con = db()
    if limit is None:
        rows = con.execute("SELECT id,kind,name,created_at,status FROM history ORDER BY id DESC").fetchall()
    else:
        rows = con.execute("SELECT id,kind,name,created_at,status FROM history ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    con.close()
    return rows

def get_history_item(item_id):
    con = db()
    row = con.execute("SELECT payload FROM history WHERE id=?", (item_id,)).fetchone()
    con.close()
    return json.loads(row[0]) if row else None

def explicit_project_name(prompt):
    patterns = [
        r"(?im)^\s*project\s*name\s*[:\-]\s*(.+?)\s*$",
        r"(?im)^\s*application\s*name\s*[:\-]\s*(.+?)\s*$",
    ]
    for pattern in patterns:
        match = re.search(pattern, prompt or "")
        if match:
            return match.group(1).strip().strip('"\'')
    return None

def pretty_test_scenarios(result):
    analysis = result.get("analysis", {}) or {}
    scenarios = analysis.get("test_strategy", [])
    if isinstance(scenarios, str):
        scenarios = [scenarios]
    scenarios = [str(x).strip() for x in scenarios if str(x).strip()]
    if not scenarios:
        scenarios = [
            "Valid input should be accepted.",
            "Missing mandatory fields should fail validation.",
            "Invalid formats and boundary values should be rejected.",
            "Successful input should return the expected success response."
        ]
    return scenarios

def detect_requirement_language(prompt_text):
    """Detect only explicit language mentions; return a canonical selection or None."""
    text = (prompt_text or "").lower()
    patterns = [
        (r"\bpython\b", "Python"),
        (r"\bjavascript\b|\bnode\.js\b", "JavaScript"),
        (r"\btypescript\b", "TypeScript"),
        (r"\bjava\b", "Java"),
        (r"\bc#\b|\bc sharp\b|\bdotnet\b", "C#"),
        (r"\bgolang\b|\bgo language\b", "Go"),
    ]
    matches = [name for pattern, name in patterns if re.search(pattern, text)]
    # Ambiguous multi-language prompts are not blocked; ask the user to clarify manually.
    return matches[0] if len(set(matches)) == 1 else None


def _generation_worker(job, args):
    try:
        def report(pct, message):
            job["queue"].put(("progress", int(pct), str(message)))
        result = generate_project(*args, progress_callback=report, cancel_event=job["cancel"])
        if job["cancel"].is_set():
            raise GenerationCancelled("Generation stopped by user. No project files were saved.")
        job["queue"].put(("done", result))
    except Exception as exc:
        job["queue"].put(("error", str(exc)))


@st.fragment(run_every=1.0)
def generation_monitor():
    job = st.session_state.get("generation_job")
    if not job:
        return
    while True:
        try:
            item = job["queue"].get_nowait()
        except queue.Empty:
            break
        if item[0] == "progress":
            job["pct"], job["message"] = item[1], item[2]
        elif item[0] == "done":
            job["finished"] = True
            if job["cancel"].is_set():
                job["error"] = "Generation stopped by user. No project files were saved."
            else:
                job["result"] = item[1]
                job["error"] = None
        elif item[0] == "error":
            job["finished"] = True
            job["error"] = item[1]
    elapsed = round(time.perf_counter() - job["started"], 1)
    st.progress(min(job["pct"], 95), text=f"{min(job['pct'],95)}% • {job['message']}")
    st.caption(f"Elapsed time: {elapsed:.1f} seconds")
    if not job["finished"]:
        if st.button("⏹ Stop Generation", key="stop_generation", type="secondary"):
            job["cancel"].set()
            job["message"] = "Stopping generation; waiting for the model stream to close..."
            st.warning("Stop requested. No incomplete project will be saved.")
        return
    if job.get("error"):
        if "stopped by user" in job["error"].lower():
            st.info("Generation stopped. No project files were saved.")
        else:
            st.error(f"Generation failed: {job['error']}")
            st.caption("Check Ollama/API availability, model name and endpoint in .env.")
        st.session_state.generation_job = None
        return
    result = job["result"]
    prompt_text, language, app_type, framework, complexity, ui_style, include_readme, include_docker, include_ci = job["metadata"]
    suggested = explicit_project_name(prompt_text) or str(result.get("project_name", "TrustPilot project")).replace("_", " ").strip()
    history_name = next_project_history_name(suggested)
    project_name = safe_name(history_name)
    result["project_name"] = suggested
    result["_project_base_name"] = suggested
    result["_history_name"] = history_name
    folder = save_project(project_name, result)
    try:
        result["_post_test_analysis"] = scan_repository(folder)
        result["_analysis_scanned_at"] = datetime.now().isoformat(timespec="seconds")
    except Exception as scan_exc:
        result["_analysis_warning"] = str(scan_exc)
    result["_display_name"] = suggested
    result["_name"] = project_name
    result["_folder"] = str(folder)
    result["_language"] = language
    result["_framework"] = framework
    result["_prompt"] = prompt_text
    result["_app_type"] = app_type
    result["_complexity"] = complexity
    result["_ui_style"] = ui_style
    result["_include_readme"] = include_readme
    result["_include_docker"] = include_docker
    result["_include_ci"] = include_ci
    result["_elapsed_seconds"] = round(time.perf_counter() - job["started"], 2)
    result["_generated_at"] = datetime.now().isoformat(timespec="seconds")
    result["_status"] = "Generated - tests not executed"
    result["_baseline_files"] = dict(result.get("files", {}))
    result["_repair_log"] = []
    st.session_state.current_result = result
    st.session_state.active_repo = None
    st.session_state.test_execution = None
    st.session_state.repair_attempts = 0
    save_history("project", history_name, result, "Generated")
    st.progress(100, text=f"100% • Generation completed in {result['_elapsed_seconds']} seconds")
    st.success(f"Project generated successfully in {result['_elapsed_seconds']} seconds.")
    st.session_state.generation_job = None
    # generation_monitor is a Streamlit fragment. Force a full-app rerun so
    # the Generated Engineering Workspace below the prompt is rendered immediately.
    st.rerun()


def language_for_file(filename):
    ext = Path(filename).suffix.lower()
    return {".py":"python",".js":"javascript",".jsx":"javascript",".ts":"typescript",
            ".tsx":"typescript",".java":"java",".cs":"csharp",".go":"go",
            ".html":"html",".css":"css",".json":"json",".yml":"yaml",".yaml":"yaml",
            ".md":"markdown"}.get(ext, "text")

# ---------- Sidebar ----------
def load_history_entry(item_id, kind):
    payload = get_history_item(item_id) or {}
    if kind == "project":
        st.session_state.current_result = payload
        st.session_state.test_execution = None
        st.session_state.repair_attempts = int(payload.get("_repair_attempts", 0))
        st.session_state.active_repo = None
        st.session_state.workspace_nav = "Code Generation"
    else:
        report = payload.get("report", payload)
        st.session_state.active_repo = report
        st.session_state.repo_test_plan = payload.get("test_plan", [])
        st.session_state.repo_test_files = payload.get("test_files", {})
        st.session_state.current_result = None
        st.session_state.repo_url_input = report.get("repo_url", "")
        st.session_state.workspace_nav = "Repository Intelligence"


with st.sidebar:
    st.markdown("## ⚡ TrustPilot")
    st.caption("AI-powered engineering assistant")
    st.divider()
    st.markdown("### Workspace")
    st.radio("Select workspace", ["Code Generation", "Repository Intelligence"],
             key="workspace_nav", label_visibility="collapsed")
    st.divider()
    st.markdown("### Model connection")
    provider = cfg.get("provider", "ollama").upper()
    st.write(f"**Provider:** {provider}")
    st.write(f"**Model:** `{cfg.get('model','Not configured')}`")
    st.write(f"**Endpoint:** `{cfg.get('ollama_host') if cfg.get('provider') == 'ollama' else (cfg.get('api_base') or 'Not configured')}`")
    st.caption("Configure model connection in `.env`. Ollama keep-alive reduces repeat model-load delay.")
    st.divider()
    st.markdown("### Generation history")
    history = get_history(None)
    if not history:
        st.caption("Generated projects and repository scans will appear here.")
    for entry in history[:5]:
        item_id, kind, name, created_at, status = entry
        label = f"{'📦' if kind == 'project' else '🔎'} {name[:25]}"
        st.button(label, key=f"hist_{item_id}", use_container_width=True,
                  help=f"{kind} • {created_at} • {status}",
                  on_click=load_history_entry, args=(item_id, kind))
    if len(history) > 5:
        with st.expander(f"View all history ({len(history) - 5} older records)"):
            for entry in history[5:]:
                item_id, kind, name, created_at, status = entry
                label = f"{'📦' if kind == 'project' else '🔎'} {name[:25]}"
                st.button(label, key=f"hist_{item_id}", use_container_width=True,
                          help=f"{kind} • {created_at} • {status}",
                          on_click=load_history_entry, args=(item_id, kind))

# ---------- Shared session state ----------
if "current_result" not in st.session_state:
    st.session_state.current_result = None
if "active_repo" not in st.session_state:
    st.session_state.active_repo = None
if "test_execution" not in st.session_state:
    st.session_state.test_execution = None
if "repair_attempts" not in st.session_state:
    st.session_state.repair_attempts = 0
if "test_run_count" not in st.session_state:
    st.session_state.test_run_count = 0
if "deployment_provider" not in st.session_state:
    st.session_state.deployment_provider = None
if "repo_test_plan" not in st.session_state:
    st.session_state.repo_test_plan = None
if "repo_test_files" not in st.session_state:
    st.session_state.repo_test_files = {}
if "repo_test_execution" not in st.session_state:
    st.session_state.repo_test_execution = None
if "awaiting_test_approval" not in st.session_state:
    st.session_state.awaiting_test_approval = False
if "awaiting_repo_test_approval" not in st.session_state:
    st.session_state.awaiting_repo_test_approval = False

if "workspace_nav" not in st.session_state:
    st.session_state.workspace_nav = "Code Generation"
if "repo_url_input" not in st.session_state:
    st.session_state.repo_url_input = ""

active_workspace = st.session_state.get("workspace_nav", "Code Generation")

if active_workspace == "Code Generation":
    # ---------- Hero ----------
    st.markdown("""
    <div class="hero">
    <div class="kicker">AI ENGINEERING WORKSPACE</div>
    <h1>Welcome to <span style="color:#67e8f9">TrustPilot</span><br>Where Ideas Meet AI-Powered Engineering</h1>
    <p>Transform ideas into intelligent solutions. Generate code, create test cases, analyze quality, and self-heal application code — all in one place.</p>
    <span class="pill">⚡ AI Code Generation</span><span class="pill">✓ Automated Test Cases</span><span class="pill">↻ Self-Healing Workflow</span><span class="pill">⌘ Repository Health</span>
    </div>
    """, unsafe_allow_html=True)

    # ---------- Build project ----------
    prompt_col, options_col = st.columns([1.35, 1], gap="large")
    with prompt_col:
        st.markdown('<div class="prompt-heading">Prompt Workspace</div>', unsafe_allow_html=True)
        st.caption("Describe what you want TrustPilot to build.")
        prompt = st.text_area(
            "Requirement",
            placeholder="Please Enter the description of your requirement here. \n\nFor example: 'Project name: MyApp. Build a REST API in Python using FastAPI that manages a to-do list with CRUD operations and includes unit tests.'",
            height=190,
            key="requirement_prompt"
        )
        generate = st.button("⚡ Generate Project with TrustPilot", type="primary", use_container_width=True)
        st.caption("Generation progress is an estimated stage indicator unless your model endpoint exposes token-level progress. Total elapsed time is measured accurately.")
    with options_col:
        st.markdown('<div class="prompt-heading">Development Options</div>', unsafe_allow_html=True)
        language = st.selectbox("Programming language / platform", ["Python", "JavaScript", "TypeScript", "Java", "C#", "Go", "Siebel (eScript / Open UI)", "Pega (Platform / PegaRULES)"], key="lang")
        app_type = st.selectbox("Project type", ["Web Application", "REST API", "CLI Application", "Library / Package", "Automation Script", "Enterprise CRM customization"])
        framework_map = {
            "Python":["Auto-select","FastAPI","Flask","Django","Streamlit","Python package"],
            "JavaScript":["Auto-select","Node.js + Express","React","Next.js"],
            "TypeScript":["Auto-select","Node.js + Express","React","Next.js"],
            "Java":["Auto-select","Spring Boot","Maven project"],
            "C#":["Auto-select","ASP.NET Core Web API",".NET console"],
            "Go":["Auto-select","Gin","Standard Go project"],
            "Siebel (eScript / Open UI)":["Siebel CRM","Siebel eScript","Siebel Open UI","Siebel REST / SOAP integration"],
            "Pega (Platform / PegaRULES)":["Pega Platform","Pega case management","Pega decisioning","Pega integrations"]
        }
        framework = st.selectbox("Framework / technology", framework_map[language])
        complexity = st.select_slider("Target complexity", ["Simple","Moderate","Advanced"], value="Moderate")
        ui_style = st.selectbox("UI preference", ["Modern dashboard","Minimal and clean","Professional business","Developer-focused","No UI / backend only"])
        include_tests = st.checkbox("Generate unit test cases", True)
        include_readme = st.checkbox("Generate README and setup instructions", True)
        include_docker = st.checkbox("Include Dockerfile", False)
        include_ci = st.checkbox("Include Azure Pipelines template", False)

    if generate:
        actual_prompt = prompt.strip()
        if not actual_prompt:
            st.warning("Enter a requirement first.")
        elif st.session_state.get("generation_job"):
            st.warning("A generation job is already running.")
        else:
            required_language = detect_requirement_language(actual_prompt)
            if required_language and required_language != language:
                st.error(
                    f"Language mismatch: your requirement explicitly mentions {required_language}, "
                    f"but the selected programming language is {language}. Choose {required_language} "
                    "in Development Options and generate again. No code was generated."
                )
            else:
                st.session_state.active_repo = None
                st.session_state.repo_test_plan = None
                st.session_state.repo_test_files = {}
                st.session_state.repo_test_execution = None
                job = {
                    "queue": queue.Queue(), "cancel": threading.Event(), "started": time.perf_counter(),
                    "pct": 8, "message": "Preparing requirement and selected technology...",
                    "finished": False, "result": None, "error": None,
                    "metadata": (actual_prompt, language, app_type, framework, complexity, ui_style,
                                 include_readme, include_docker, include_ci)
                }
                args = (actual_prompt, language, app_type, framework, complexity, ui_style,
                        include_tests, include_readme, include_docker, include_ci)
                st.session_state.generation_job = job
                thread = threading.Thread(target=_generation_worker, args=(job, args), daemon=True)
                thread.start()

    if st.session_state.get("generation_job"):
        generation_monitor()

    # ---------- Project workspace ----------
    result = st.session_state.current_result
    if result:
        st.divider()
        st.markdown('<div class="section">Generated Engineering Workspace</div>', unsafe_allow_html=True)
        sources = result.get("files", {}) or {}
        tests = result.get("test_files", {}) or {}
        combined = {**sources, **tests}
        analysis = result.get("analysis", {}) or {}
        metrics = st.columns(4)
        with metrics[0]:
            st.markdown("<div style='background:#111c30;border:1px solid #334155;padding:13px;border-radius:13px;min-height:91px'><div style='font-size:13px;color:#cbd5e1'>Suggested Project name</div><div style='font-size:clamp(16px,1.7vw,24px);line-height:1.2;overflow-wrap:anywhere;word-break:break-word;white-space:normal;margin-top:8px'>" + str(result.get("_display_name", result.get("project_name", "TrustPilot project"))).replace("<", "&lt;").replace(">", "&gt;") + "</div></div>", unsafe_allow_html=True)
        metrics[1].metric("Source files", len(sources))
        metrics[2].metric("Test files", len(tests))
        metrics[3].metric("Complexity", analysis.get("complexity", "Not assessed"))
        st.caption(f"Generated in {result.get('_elapsed_seconds','N/A')} seconds • {result.get('_generated_at','')}")

        tabs = st.tabs(["📁 Project Explorer","💻 Generated Code","🧪 Test Cases","📊 Code Analysis","🧬 Code Diff Viewer","🐙 GitHub Integration","🚀 Run & Deploy"])
        with tabs[0]:
            left, right = st.columns([1,1.3])
            with left:
                st.markdown("#### Project structure")
                st.code(tree(combined), language="text")
            with right:
                st.markdown("#### Generated files")
                for filename in sorted(combined):
                    st.write(f"📄 `{filename}`")
                st.download_button("⬇ Download complete project ZIP", build_zip(result),
                                   file_name=f"{result['_name']}.zip", mime="application/zip", type="primary")
                st.caption("Generated source is not executed automatically. Review it before running.")
            st.divider()
            st.caption("GitHub publishing is available in the dedicated GitHub Integration tab. Generation history is available in the left panel.")

        with tabs[1]:
            if sources:
                selected = st.selectbox("Select source file", sorted(sources), key="src_pick")
                edit_source = st.checkbox("✏️ Edit generated source manually", key=f"edit_source_{selected}")
                if edit_source:
                    edited_source = st.text_area("Source editor", value=sources[selected], height=420, key=f"source_editor_{selected}_{abs(hash(sources[selected]))}")
                    if st.button("💾 Save source changes", key=f"save_source_{selected}", type="primary"):
                        result["files"][selected] = edited_source
                        result["_manual_edits"] = result.get("_manual_edits", []) + [{"file": selected, "at": datetime.now().isoformat(timespec="seconds"), "kind": "source"}]
                        save_project(result["_name"], result)
                        st.session_state.current_result = result
                        st.session_state.test_execution = None
                        st.success(f"Saved changes to {selected}. Run tests again to validate the manual edit.")
                        st.rerun()
                else:
                    st.code(sources[selected], language=language_for_file(selected))
                st.download_button("Download selected source", sources[selected], file_name=Path(selected).name)
            else:
                st.info("No source files generated.")

        with tabs[2]:
            st.markdown("#### Test scenarios")
            scenarios = pretty_test_scenarios(result)
            for idx, scenario in enumerate(scenarios, 1):
                st.write(f"{idx}. {scenario}")
            st.caption("The scenarios describe intended behaviour. Test execution below runs the generated test files against the generated project.")
            preview_col, download_col = st.columns(2)
            with preview_col:
                if st.button("Preview the code", use_container_width=True):
                    st.session_state.test_preview_open = not st.session_state.get("test_preview_open", False)
            with download_col:
                st.download_button("Download the code", build_zip({"files":{}, "test_files":tests}),
                                   file_name=f"{result['_name']}_test_cases.zip", mime="application/zip", use_container_width=True)
            if st.session_state.get("test_preview_open"):
                for filename, content in tests.items():
                    st.markdown(f"**{filename}**")
                    edit_test = st.checkbox(f"Edit {filename}", key=f"edit_test_{filename}")
                    if edit_test:
                        edited_test = st.text_area("Test code editor", value=content, height=360, key=f"test_editor_{filename}_{abs(hash(content))}")
                        if st.button("💾 Save test changes", key=f"save_test_{filename}", type="primary"):
                            result["test_files"][filename] = edited_test
                            save_project(result["_name"], result)
                            st.session_state.current_result = result
                            st.session_state.test_execution = None
                            st.success(f"Saved changes to {filename}. Re-run tests to validate the edited test suite.")
                            st.rerun()
                    else:
                        st.code(content, language=language_for_file(filename))
            if result.get("_language") == "Python":
                st.warning("Generated code is untrusted. Review it first. Perform the test runs to see if it matches the requested functionality. Tests run in a temporary directory with a timeout; this is not a full security sandbox.")
                consent = st.checkbox("I reviewed the generated Python source and test files and approve local execution.", key="approve_run")
                run_col, run_note = st.columns([1, 2.5])
                with run_col:
                    run_clicked = st.button("▶ Execute Test Cases", type="primary", disabled=not (consent and bool(tests)), key="confirm_generated_tests")
                with run_note:
                    st.caption("Runs the complete generated test suite against the current source files.")
                if run_clicked:
                    with st.spinner("Executing pytest suite..."):
                        run_result = execute_python_tests(sources, tests, scenarios=scenarios)
                    st.session_state.test_execution = run_result
                    st.session_state.repair_attempts = 0
                    st.session_state.test_run_count += 1
                    st.rerun()
            else:
                st.info("Automated execution is currently enabled for Python/Pytest projects. Other selected languages can still have their test artifacts generated and downloaded.")
            execution = st.session_state.test_execution
            if execution:
                if execution.get("success"):
                    st.markdown('<div class="status-green">🟢 All generated tests passed. Project status: GREEN</div>', unsafe_allow_html=True)
                else:
                    st.markdown('<div class="status-red">🔴 One or more tests failed. Project status: NEEDS REPAIR</div>', unsafe_allow_html=True)
                st.write(f"Tests passed: **{execution.get('passed',0)}** • Failed: **{execution.get('failed',0)}** • Skipped: **{execution.get('skipped',0)}** • Test runs: **{st.session_state.test_run_count}** • Repair attempts: **{st.session_state.repair_attempts}**")
                st.markdown("#### Test execution results")
                result_rows = execution.get("test_results", [])
                if result_rows:
                    st.dataframe([{
                        "Target File": row.get("target_file", ""),
                        "Test Cases": row.get("test_case", ""),
                        "Status": "✅ PASS" if row.get("status") == "PASSED" else ("⏭ SKIPPED" if row.get("status") == "SKIPPED" else "❌ FAIL")
                    } for row in result_rows], use_container_width=True, hide_index=True)
                else:
                    st.warning("Pytest did not report individual test outcomes. Review collection/import errors in execution output.")
                cov = execution.get("coverage_percent")
                if cov is not None:
                    st.metric("Measured Python line coverage", f"{cov}%")
                    if execution.get("coverage_files"):
                        st.dataframe([{"File": x["file"], "Coverage": f"{x['coverage_percent']}%", "Covered lines": x["covered_lines"], "Total statements": x["total_lines"]} for x in execution["coverage_files"]], use_container_width=True, hide_index=True)
                else:
                    st.info("Code coverage percentage is unavailable. Install requirements.txt (including pytest-cov) and rerun tests.")
                st.markdown("#### Functionality coverage")
                coverage_rows = execution.get("functionality_coverage", [])
                if coverage_rows:
                    for item in coverage_rows:
                        st.write(f"{'🟢' if item['status'] == 'Mapped to test name' else '🟠'} **{item['status']}** — {item['functionality']}")
                        if item.get("tests"):
                            st.caption("Mapped tests: " + ", ".join(item["tests"]))
                else:
                    st.caption("No requirement scenarios were mapped to this test run.")
                if execution.get("repair_completed"):
                    st.success("Code repair completed and new code has been updated to the project files.")
                    if result.get("_last_repair_diagnosis"):
                        st.info("Repair diagnosis: " + result["_last_repair_diagnosis"])
                    if result.get("_last_repair_notes"):
                        st.write("Repair changes: " + "; ".join(result["_last_repair_notes"]))
                if execution.get("regression_run"):
                    st.info("Regression testing performed: the complete retained test suite and any newly generated additive tests were rerun against the repaired code.")
                    if result.get("_added_test_files"):
                        st.caption("Additional test files: " + ", ".join(result["_added_test_files"]))
                    if result.get("_additional_test_warning"):
                        st.warning(result["_additional_test_warning"])
                repair_changes = result.get("_repair_changes", [])
                if repair_changes:
                    st.markdown("#### Code repair summary — updated files")
                    for change in repair_changes:
                        st.write(f"**{change['status']}** · `{change['file']}`")
                st.markdown("#### Functionality validation (based on generated test names)")
                for item in execution.get("test_names", []):
                    st.write(f"{'✅' if item.get('passed') else '❌'} {item.get('name')}")
                with st.expander("Test execution output"):
                    st.code(execution.get("output",""), language="text")
                failure = execution.get("failure_classification")
                if failure:
                    st.markdown("#### Failure classification")
                    fc1, fc2, fc3 = st.columns(3)
                    fc1.metric("Category", failure.get("category", "Unknown"))
                    fc2.metric("Bug assessment", failure.get("bug_label", "Needs triage"))
                    fc3.metric("Confidence", failure.get("confidence", "Heuristic"))
                    st.caption(failure.get("explanation", ""))
                    evidence = failure.get("evidence", [])
                    if evidence:
                        st.markdown("**Evidence from execution output**")
                        for evidence_line in evidence:
                            st.code(evidence_line, language="text")
                    st.caption("Classification is evidence-assisted heuristic triage, not a definitive root-cause diagnosis.")
                if not execution.get("success") and st.button("🛠 Regenerate code and rerun tests", type="primary", disabled=st.session_state.repair_attempts >= 3):
                    st.session_state.repair_attempts += 1
                    repair_status = st.status(f"Self-healing attempt {st.session_state.repair_attempts}/3", expanded=True)
                    try:
                        repair_status.write("Analysing failed test output and current source files...")
                        repair_output = repair_project(result, execution.get("output", ""), result["_language"],
                                                       result.get("_app_type", app_type), result["_framework"],
                                                       result.get("_complexity", complexity), result.get("_ui_style", ui_style))
                        changed_files = repair_output.get("files", {})
                        if not changed_files:
                            raise RuntimeError("The repair model returned no source changes. Original project remains unchanged.")
                        previous_files = dict(sources)
                        merged_files = dict(sources)
                        merged_files.update(changed_files)
                        # Preserve existing tests; only source files are patched before additive tests are considered.
                        repaired = dict(result)
                        repaired["files"] = merged_files
                        repaired["test_files"] = dict(tests)
                        changed = build_file_diffs(previous_files, merged_files)
                        if not changed:
                            raise RuntimeError("The model response did not change any source content. Original project remains unchanged.")
                        repaired["_previous_files"] = previous_files
                        repaired["_repair_changes"] = changed
                        repaired["_last_repair_diagnosis"] = repair_output.get("diagnosis", "")
                        repaired["_last_repair_notes"] = repair_output.get("changes", [])
                        repair_status.write("Source code updated. Generating additive tests for changed or newly implemented behaviour...")
                        added_tests, added_test_error = generate_additional_tests(repaired, list(changed_files))
                        if added_tests:
                            repaired["test_files"].update(added_tests)
                            repaired["_added_test_files"] = list(added_tests)
                        if added_test_error:
                            repaired["_additional_test_warning"] = added_test_error
                        tests = repaired["test_files"]
                        log = list(repaired.get("_repair_log", []))
                        log.append({"attempt": st.session_state.repair_attempts, "timestamp": datetime.now().isoformat(timespec="seconds"),
                                    "diagnosis": repaired["_last_repair_diagnosis"],
                                    "changed_files": [{"file": x["file"], "status": x["status"]} for x in changed]})
                        repaired["_repair_log"] = log
                        repaired["_repair_attempts"] = st.session_state.repair_attempts
                        repaired["_generated_at"] = datetime.now().isoformat(timespec="seconds")
                        folder = save_project(result["_name"], repaired)
                        repaired["_folder"] = str(folder)
                        st.session_state.current_result = repaired
                        repair_status.write("Targeted source repair saved. Running the full regression suite, including any newly generated additive tests...")
                        rerun_result = execute_python_tests(repaired["files"], tests, scenarios=pretty_test_scenarios(repaired))
                        rerun_result["regression_run"] = True
                        rerun_result["repair_completed"] = True
                        st.session_state.test_run_count += 1
                        st.session_state.test_execution = rerun_result
                        repaired["_status"] = "Tests passed" if rerun_result["success"] else "Tests failed after repair"
                        save_history("project", result["_display_name"] + f" (repair {st.session_state.repair_attempts})", repaired, repaired["_status"])
                        repair_status.update(label="Code repair completed — regression tests " + ("passed" if rerun_result["success"] else "still failing"), state="complete" if rerun_result["success"] else "error")
                    except Exception as exc:
                        repair_status.update(label="Self-healing failed", state="error")
                        st.error(f"Self-healing could not complete: {exc}")
                    st.rerun()
                elif not execution.get("success") and st.session_state.repair_attempts >= 3:
                    st.error("Maximum 3 repair attempts reached. Review the failure manually.")

        with tabs[3]:
            if st.button("🔍 Re-scan Code & Project Health", key="rerun_generated_analysis", type="primary"):
                with st.spinner("Recalculating complexity, risks and security indicators..."):
                    with tempfile.TemporaryDirectory(prefix="ingenai_analysis_") as tmpdir:
                        root = Path(tmpdir)
                        for rel, body in sources.items():
                            target = root.joinpath(*PurePosixPath(rel).parts)
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_text(str(body), encoding="utf-8")
                        refreshed = scan_repository(root)
                    result["_post_test_analysis"] = refreshed
                    result["_analysis_scanned_at"] = datetime.now().isoformat(timespec="seconds")
                    st.session_state.current_result = result
                st.success("Code and project health re-scan completed.")
            post_analysis = result.get("_post_test_analysis")
            if post_analysis:
                st.markdown("#### Re-scan results")
                st.caption("Last scan: " + str(result.get("_analysis_scanned_at", "")))
                st.metric("Static health score", f"{post_analysis.get('health_score', 0)}%")
                st.markdown("#### Complexity hotspots")
                rows = post_analysis.get("complexity_hotspots", [])
                if rows:
                    st.dataframe([{"File": x["file"], "Complexity": x["complexity"], "Share": f"{x['share_percent']}%"} for x in rows], use_container_width=True, hide_index=True)
                else:
                    st.info("No complexity hotspots detected in supported files.")
                st.markdown("#### Security / risk findings")
                findings = post_analysis.get("issues", [])
                if findings:
                    st.dataframe([{"Severity": x["severity"], "Finding": x["title"], "File": x["file"], "Line": x["line"], "Recommendation": x["detail"]} for x in findings], use_container_width=True, hide_index=True)
                else:
                    st.success("No patterns from the current static checks were detected. This is not a security certification.")
            a, b = st.columns(2)
            with a:
                st.markdown("#### Architecture")
                st.write(analysis.get("architecture", "Not provided"))
                st.markdown("#### Complexity")
                st.write(analysis.get("complexity", "Not assessed"))
                st.write(analysis.get("complexity_reason", ""))
                st.markdown("#### Components")
                components = analysis.get("components", [])
                if isinstance(components, str): components = [components]
                for item in components: st.write(f"• {item}")
            with b:
                st.markdown("#### Dependencies")
                deps = result.get("dependencies", [])
                if isinstance(deps, str): deps = [deps]
                for dep in deps: st.write(f"• {dep}")
                st.markdown("#### Risks")
                risks = analysis.get("risks", [])
                if isinstance(risks, str): risks = [risks]
                for item in risks: st.warning(str(item))
                st.markdown("#### Suggested improvements")
                improvements = analysis.get("improvements", [])
                if isinstance(improvements, str): improvements = [improvements]
                for item in improvements: st.write(f"• {item}")

        with tabs[4]:
            st.markdown("#### Code Diff Viewer")
            st.caption("Compare the original generated source with the latest repaired source. A diff becomes available after a repair/regeneration changes files.")
            baseline = result.get("_baseline_files", {}) or {}
            previous_version = result.get("_previous_files", {}) or {}
            has_repair = bool(result.get("_repair_changes"))
            comparison = st.radio("Compare versions", ["Original generated code → Current code", "Previous repair → Latest repaired code"] if has_repair else ["Original generated code → Current code"], horizontal=True, key="diff_comparison")
            if comparison.startswith("Previous") and has_repair:
                current_diff = result.get("_repair_changes", [])
            else:
                current_diff = build_file_diffs(baseline, sources)
            if current_diff:
                summary_cols = st.columns(3)
                summary_cols[0].metric("Changed files", len(current_diff))
                summary_cols[1].metric("Added", sum(1 for x in current_diff if x["status"] == "Added"))
                summary_cols[2].metric("Modified / deleted", sum(1 for x in current_diff if x["status"] != "Added"))
                for change in current_diff:
                    with st.expander(f"{change['status']} · {change['file']}", expanded=True):
                        if change.get("diff"):
                            st.code(change["diff"], language=language_for_file(change["file"]))
                        else:
                            st.info("No textual diff available for this file.")
            else:
                st.info("No code changes to compare yet. The first version is the baseline. After a failed test, use 'Regenerate code and rerun tests'; the before/after changes will appear here.")
            repair_log = result.get("_repair_log", []) or []
            if repair_log:
                st.markdown("#### Repair history")
                for item in repair_log:
                    st.write(f"Attempt {item.get('attempt')} · {item.get('timestamp')} · " + (", ".join(x['file'] for x in item.get('changed_files', [])) or "No source changes detected"))

        with tabs[5]:
            st.markdown("#### 🐙 GitHub Integration")
            st.caption("Push the generated project to a feature branch. Review the changes and approve the Pull Request before merging.")
            st.divider()
            github_repo_url = st.text_input("GitHub Repository URL", placeholder="https://github.com/owner/repository", key="github_repo_url")
            gh_col1, gh_col2 = st.columns(2)
            with gh_col1:
                github_base_branch = st.text_input("Target branch", value="main", key="github_base_branch")
            with gh_col2:
                github_feature_branch = st.text_input("Feature branch", value="feature/trustpilot-generated-code", key="github_feature_branch")
                create_feature_branch = st.checkbox(
                    "Create feature branch if it doesn't exist",
                    value=True,
                    key="github_create_feature_branch"
                )
            github_commit_message = st.text_input("Commit message", value="TrustPilot: generated project update", key="github_commit_message")
            github_token = st.text_input("GitHub Personal Access Token", type="password", placeholder="Paste token for this push only", key="github_token_input")
            create_github_pr = st.checkbox("Create or reuse an open draft Pull Request", value=True, key="github_create_pr")
            st.caption("Token is used in memory for the push action; it is not saved in the project history or .env file.")
            st.markdown("##### Files to publish")
            if sources:
                st.write(f"{len(sources)} generated source files will be published. Test files are included when present.")
                with st.expander("Review file list"):
                    for filename in sorted({**sources, **tests}):
                        st.write(f"📄 `{filename}`")
            else:
                st.warning("No generated source files are available to publish.")
            if st.button("🔐 Authenticate & Push to GitHub", type="primary", use_container_width=True, key="github_push_button"):
                if not github_repo_url.strip():
                    st.error("Enter a GitHub repository URL.")
                elif not github_token.strip():
                    st.error("Enter a GitHub Personal Access Token.")
                elif not github_base_branch.strip() or not github_feature_branch.strip():
                    st.error("Both target and feature branch names are required.")
                elif github_base_branch.strip() == github_feature_branch.strip():
                    st.error("Feature branch must differ from target branch. TrustPilot will not push directly to the target branch.")
                elif not sources:
                    st.error("There are no generated source files to push.")
                else:
                    try:
                        from services.github_service import GitHubService
                        with st.spinner("Validating GitHub token and publishing files..."):
                            gh = GitHubService(github_token.strip())
                            authenticated_user = gh.validate_token()
                            response = gh.push_code(
                                repo_url=github_repo_url.strip(),
                                base_branch=github_base_branch.strip(),
                                feature_branch=github_feature_branch.strip(),
                                files={**sources, **tests},
                                commit_message=github_commit_message.strip() or "TrustPilot generated project update",
                                create_pr=create_github_pr,
                                create_branch_if_missing=create_feature_branch,
                            )
                        st.success(f"Code pushed successfully by @{authenticated_user}.")
                        st.write(f"**Branch:** `{response['branch']}`")
                        st.write(f"**Commit:** `{response['commit']}`")
                        if response.get("pr_url"):
                            st.success("Draft Pull Request is available.")
                            st.link_button("Open GitHub Pull Request", response["pr_url"])
                    except Exception as error:
                        st.error(f"GitHub operation failed: {error}")

        with tabs[6]:
            st.markdown("#### Project dependencies and libraries")
            deps = result.get("dependencies", [])
            if isinstance(deps, str): deps = [deps]
            st.write(", ".join(map(str,deps)) if deps else "No external dependencies declared.")
            manifests = {k:v for k,v in sources.items() if Path(k).name.lower() in ("requirements.txt","pyproject.toml","package.json","pom.xml","go.mod")}
            for name, content in manifests.items():
                st.caption(name); st.code(content, language="text")
            st.markdown("#### Local execution")
            st.write("Download and inspect the project, install dependencies from its manifest, then run the entry point documented in README. Generated code is not executed automatically.")
            st.divider()
            st.markdown("#### Cloud deployment")
            st.caption("Select a cloud provider logo to reveal a deployment checklist.")
            az, aws = st.columns(2)
            with az:
                if st.button("🟦  Microsoft Azure", use_container_width=True):
                    st.session_state.deployment_provider = "Azure" if st.session_state.deployment_provider != "Azure" else None
            with aws:
                if st.button("🟧  AWS", use_container_width=True):
                    st.session_state.deployment_provider = "AWS" if st.session_state.deployment_provider != "AWS" else None
            provider = st.session_state.deployment_provider
            if provider == "Azure":
                st.markdown("##### Azure App Service / Container Apps")
                for step in [
                    "Create a Resource Group and choose App Service Plan or Azure Container Apps environment; review pricing first.",
                    "Create a Web App with the runtime matching this project's language, or build/push the included Docker image.",
                    "Configure startup command and environment variables in App Service Configuration; store secrets in Key Vault where appropriate.",
                    "Deploy ZIP/container using Azure Portal, Azure CLI or an Azure DevOps pipeline.",
                    "Configure managed identity, networking, TLS, health checks and Application Insights as required.",
                    "Validate the deployed URL, logs and core user journeys."
                ]: st.write(f"• {step}")
            elif provider == "AWS":
                st.markdown("##### AWS Elastic Beanstalk / App Runner")
                for step in [
                    "Choose AWS region and review expected service costs and IAM permissions.",
                    "Create an Elastic Beanstalk application/environment or App Runner service matching this project's runtime.",
                    "Prepare source bundle or container image and configure startup command and environment variables.",
                    "Deploy from the AWS Console, CLI or CI/CD pipeline.",
                    "Configure IAM role, secrets, VPC/network access, HTTPS and health checks.",
                    "Validate application URL, logs, metrics and core user journeys."
                ]: st.write(f"• {step}")

    st.markdown("<hr><div class='small-muted' style='text-align:center'>TrustPilot • AI-powered Development Workspace • MVP v0.1 © 2026 Accenture. All Rights Reserved.</div>", unsafe_allow_html=True)
elif active_workspace == "Repository Intelligence":
    # ---------- Existing repository analysis ----------
    st.divider()
    st.markdown('<div class="section">Repository Intelligence</div>', unsafe_allow_html=True)
    st.write("Provide a repository URL. TrustPilot scans source files, estimates code health and identifies potential issues.")
    repo_url = st.text_input("Enter Repository URL", placeholder="https://github.com/owner/repository", key="repo_url_input")
    repo_col1, repo_col2 = st.columns([1,3])
    with repo_col1:
        scan_repo = st.button("🔍 Scan Repository", use_container_width=True)
    with repo_col2:
        st.caption("Repository setup scripts are not executed during scanning.")

    if scan_repo:
        if not repo_url.strip():
            st.warning("Enter a GitHub repository URL.")
        else:
            try:
                with st.spinner("Cloning and scanning repository..."):
                    repo_path, repo_name = clone_public_repo(repo_url.strip(), ROOT / "repo_workspaces")
                    report = scan_repository(repo_path)
                    report["repo_url"] = repo_url.strip()
                    report["repo_name"] = repo_name
                    report["repo_path"] = str(repo_path)
                    st.session_state.active_repo = report
                    st.session_state.current_result = None
                    st.session_state.repo_test_execution = None
                    st.session_state.repo_test_plan = None
                    st.session_state.repo_test_files = {}
                    st.session_state.repo_test_error = None
                    save_history("repo", repo_name, {"report": report}, "Scanned")
                st.success(f"Repository scan completed: {repo_name}")
            except Exception as exc:
                st.error(f"Repository scan failed: {exc}")

    repo_report = st.session_state.active_repo
    if repo_report:
        st.markdown("#### Scan result for repository")
        st.code(repo_report.get("repo_url", "Repository URL not recorded"), language="text")
        st.caption("This is the repository URL associated with the displayed scan and history record.")
        st.markdown("#### Repository health overview")
        m = st.columns(4)
        m[0].metric("Files scanned", repo_report.get("files_scanned", 0))
        m[1].metric("Functions / methods", repo_report.get("functions", 0))
        m[2].metric("Test files found", repo_report.get("test_files", 0))
        m[3].metric("Health score", f"{repo_report.get('health_score', 0)}%")
        st.caption(repo_report.get("health_note", "Health score is an indicative static-analysis estimate."))
        st.markdown("#### Complexity hotspots (maximum estimated complexity per file)")
        st.caption(repo_report.get("complexity_note", "Complexity is an estimate; validate with language-specific static-analysis tools."))
        hotspots = repo_report.get("complexity_hotspots", [])
        if hotspots:
            st.bar_chart({x["file"]: x["complexity"] for x in hotspots[:15]})
            st.dataframe([{"File":x["file"],"Max complexity":x["complexity"],"Estimated complexity share":f"{x['share_percent']}%"} for x in hotspots], use_container_width=True, hide_index=True)
        else:
            st.info("No supported source files or functions were found for complexity scoring.")

        st.markdown("#### Bugs and potential issues")
        issues = repo_report.get("issues", [])
        if issues:
            st.dataframe([{"Severity":x["severity"],"Issue":x["title"],"File":x["file"],"Line":x["line"],"Details":x["detail"]} for x in issues], use_container_width=True, hide_index=True)
        else:
            st.success("No issues from TrustPilot's current static checks were detected. This is not proof that the repository is bug-free.")

        st.markdown("#### Repository test cases")
        if st.button("🧪 Generate test cases for this repo", type="primary", key="generate_repo_cases"):
            with st.spinner("Generating test scenarios and executable tests from repository source..."):
                st.session_state.repo_test_plan = build_repo_test_plan(repo_report)
                st.session_state.repo_test_files, repo_test_error = generate_repo_pytest_files(repo_report)
                st.session_state.repo_test_error = repo_test_error
                st.session_state.repo_test_execution = None
                save_history("repo", repo_report.get("repo_name", "repository"),
                             {"report": repo_report, "test_plan": st.session_state.repo_test_plan,
                              "test_files": st.session_state.repo_test_files}, "Test cases generated")
            st.rerun()

        plan = st.session_state.repo_test_plan
        repo_tests = st.session_state.repo_test_files or {}
        if plan is not None:
            for idx, scenario in enumerate(plan, 1):
                st.write(f"{idx}. {scenario}")
            st.caption("Scenarios are inferred from the scanned code scope. Executable test generation currently supports Python repositories.")
            if repo_tests:
                for test_name, test_content in repo_tests.items():
                    with st.expander(f"Preview {test_name}"):
                        st.code(test_content, language="python")
                st.download_button("Download generated repo tests", build_zip({"files":{}, "test_files":repo_tests}),
                                   file_name=f"{repo_report['repo_name']}_repo_tests.zip", mime="application/zip")
            elif st.session_state.get("repo_test_error"):
                st.info(st.session_state.repo_test_error)
            st.caption("Repository mode currently generates and downloads test scenarios only. Test execution is disabled for uploaded/scanned repositories in this release.")

