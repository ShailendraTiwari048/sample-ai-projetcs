# TrustPilot MVP v0.9

Python + Streamlit AI-powered engineering workspace. Uses local Ollama by default or an OpenAI-compatible endpoint. This remains an MVP, not a production-grade autonomous coding platform.

## What's improved in v0.8

- **Separate workspaces:** Code Generation and Repository Intelligence are separate left-sidebar destinations. Scanning results replace the main workspace while the repository URL remains visible. Starting a new code generation clears the previous repository report from the active state.
- **Versioned project history:** repeated generations of the same named application are recorded as `ProjectName`, `ProjectName.v01`, `ProjectName.v02`, and so on; generated folders are versioned too, preventing later generations from overwriting earlier project folders. Existing project history is migrated once on first v0.8 launch.
- **GitHub publishing:** generated files can be pushed to a feature branch using a user-provided token, with optional draft Pull Request creation. Existing open PRs for the same branch are reused. Token is not written to the project database or configuration file.
- **Performance:** SQLite uses WAL and a busy timeout; generation progress refresh is less frequent; repository test generation uses configured Ollama context and bounded output.



- **Streamed generation progress:** Ollama and OpenAI-compatible streaming responses update progress as output arrives. The displayed percentage is an estimated output-progress indicator, not an exact token completion percentage.
- **Stop Generation:** generation runs in a background worker and can be cancelled from the UI. Project files are written only after the complete model response has been received and validated. Cancellation is observed at the next streamed response chunk.
- **Language mismatch guard:** if a single explicit programming language is named in the requirement and differs from the selected language, generation is blocked before calling the model.
- **More meaningful test intent:** the generation instructions require positive, negative, missing-field, boundary and error-path assertions based on the original requirement and the actual generated source. Every generated pytest function receives a descriptive comment if the model omitted one.
- **Test execution results table:** actual pytest outcomes are displayed as Target File, Test Case and Status. Test descriptions are extracted from comments/docstrings in the test file.
- **Improved failure triage:** the first failure output is inspected and likely syntax, dependency, configuration, fixture, logic and timeout failures are distinguished. Evidence lines are displayed. Classification remains heuristic, not a definitive root-cause analysis.
- **Additive tests after repair:** existing tests are retained unchanged. After source repair, TrustPilot can ask the model to add tests for changed/new behaviour, then reruns the complete retained + additive test suite as regression testing.
- **Performance:** model responses are streamed so progress is visible earlier; model keep-alive remains enabled to reduce repeated cold starts. Test output parsing is streamlined and execution results are extracted per test.

## Setup (Windows PowerShell)

1. Install Python 3.11+ and Git. Install Ollama separately and pull a model.
2. Open this folder in VS Code.
3. Create a virtual environment and install packages:

   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install --upgrade pip
   pip install -r requirements.txt
   ```

4. Copy `.env.example` to `.env`, configure the model and start Ollama.
5. Run:

   ```powershell
   streamlit run app.py
   ```

## Ollama configuration and speed

The supplied `.env.example` is configured for `qwen2.5-coder:14b` with a conservative 4096-token context. On a CPU-only laptop, 14B can still be slow and memory-intensive; if RAM pressure becomes high, switch to `qwen2.5-coder:7b` or `qwen2.5-coder:3b`. For faster responses, try:

```env
OLLAMA_MODEL=qwen2.5-coder:3b
OLLAMA_KEEP_ALIVE=10m
OLLAMA_NUM_CTX=4096
OLLAMA_NUM_PREDICT=4096
OLLAMA_NUM_PREDICT_REPAIR=4096
```

The 3B model is faster but may produce weaker code and repairs than 7B/14B. A larger model is not guaranteed to be faster or more accurate for every prompt. Streaming makes progress visible, but does not make inference itself faster. A first request can still be slower while Ollama loads the model. Actual latency depends on CPU, RAM bandwidth, quantization, context size and output length.

## GitHub integration

1. Open a generated project and select the **GitHub Integration** tab.
2. Enter the HTTPS repository URL, target branch, feature branch and commit message.
3. Paste a fine-grained GitHub Personal Access Token with repository Contents read/write permission and Pull Requests read/write permission if draft PR creation is selected.
4. Review the file list, then explicitly click **Authenticate & Push to GitHub**.

The token is used in memory for that action and is not stored in the SQLite history. Do not paste tokens into prompts or generated source files. GitHub publishing writes the generated paths onto the target feature branch; review the diff and PR before merging.

## Tests for TrustPilot itself

```powershell
python -m pytest tests -q
```

## Important limitations and safety

- Generated project test execution is currently implemented for Python/Pytest only. Other selected languages can have code/test artifacts generated, but native execution is not enabled here.
- Test cases are LLM-generated. TrustPilot executes them and reports actual pytest outcomes, but passing tests do not prove all requirements are fully implemented. Review test assertions and the requirement-to-test mapping.
- Requirement-to-test mapping and line coverage are traceability signals, not proof of functional completeness. Line coverage measures executed statements, not correctness.
- Self-healing changes source files only. Existing test files are not modified or weakened. Newly generated tests are additive; review them before trusting the updated suite.
- Regression testing reruns the complete retained suite plus accepted additive tests. It cannot guarantee that untested behaviour has no regressions.
- Failure classification and static security checks are heuristic. They do not replace SAST, dependency auditing or human review.
- Test execution uses a temporary directory and timeout, but this is not a hardened sandbox. Generated code is untrusted. Review it first; for untrusted repositories use a disposable VM/container with restricted network, filesystem and credentials.
- Repository scanning is static. Repository test generation/execution capabilities remain limited to the features shown in the UI; do not treat a scan or generated test plan as proof that a repository is healthy.
- GitHub publishing is available for generated project files. It is not a replacement for branch protection, code-owner review, secret scanning or CI policy. Azure DevOps publishing is not included in this release. Azure Pipelines YAML generation remains available.

## Data and secrets

- History: `ingenai_history.db (kept for v0.8 history compatibility)`
- Generated projects: `generated_projects/`
- Repository workspaces: `repo_workspaces/`
- Keep `.env`, tokens and credentials private. Do not commit them.


## v0.9 changes

- Fixed the post-generation rendering issue: after the background generation job completes, the app performs a full Streamlit rerun so the Generated Engineering Workspace appears below the prompt.
- Added the GitHub option **Create feature branch if it doesn't exist**. When enabled (default), TrustPilot creates the feature branch from the selected target branch if it is missing; if the feature branch already exists, it updates that branch. When disabled, a missing feature branch is rejected without pushing.
- Updated the product branding from IngenAI to TrustPilot across the UI, defaults, generated demo metadata and documentation.
- Existing `ingenai_history.db` filename is intentionally retained so prior v0.8 history is not lost.
