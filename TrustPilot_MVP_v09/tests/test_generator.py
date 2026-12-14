from services.generator import _ensure_pipeline


def test_azure_pipeline_is_generated_for_python():
    data = {'files': {}}
    _ensure_pipeline(data, 'Python', 'FastAPI')
    pipeline = data['files']['azure-pipelines.yml']
    assert 'UsePythonVersion@0' in pipeline
    assert 'python -m pytest' in pipeline


def test_azure_pipeline_is_generated_for_node():
    data = {'files': {}}
    _ensure_pipeline(data, 'JavaScript', 'Node.js + Express')
    assert 'NodeTool@0' in data['files']['azure-pipelines.yml']


def test_demo_project_includes_pipeline_when_requested():
    from services.generator import _demo_project
    data = _demo_project('create a small app', 'Python', 'FastAPI', 'Simple', True, True, False, True)
    assert 'azure-pipelines.yml' in data['files']


def test_targeted_repair_returns_only_existing_source(monkeypatch):
    import services.generator as generator
    monkeypatch.setattr(generator, '_call_model_json', lambda *args, **kwargs: '{"changed_files":{"app.py":"def run():\\n    return 2\\n"},"diagnosis":"Wrong return value","changes":["Corrected return value"]}')
    project = {'_prompt':'Requirement: return 2', 'files':{'app.py':'def run(): return 1'}, 'test_files':{'test_app.py':'def test_run(): assert True'}}
    result = generator.repair_project(project, 'AssertionError expected 2 got 1', 'Python', 'Library', 'Auto-select', 'Simple', 'Minimal')
    assert result['files']['app.py'].endswith('return 2\n')
    assert result['diagnosis'] == 'Wrong return value'


def test_targeted_repair_rejects_test_file_changes(monkeypatch):
    import pytest
    import services.generator as generator
    monkeypatch.setattr(generator, '_call_model_json', lambda *args, **kwargs: '{"changed_files":{"test_app.py":"def test_run(): pass"},"diagnosis":"bad","changes":[]}')
    project = {'_prompt':'requirement', 'files':{'app.py':'x=1'}, 'test_files':{'test_app.py':'def test_run(): assert True'}}
    with pytest.raises(ValueError, match='test file'):
        generator.repair_project(project, 'AssertionError', 'Python', 'Library', 'Auto-select', 'Simple', 'Minimal')



def test_generated_test_functions_receive_descriptive_comments():
    from services.generator import _ensure_test_comments
    result = _ensure_test_comments({
        "tests/test_app.py": "def test_register_success():\n    assert True\n"
    })
    assert "# Test case: Verify register success." in result["tests/test_app.py"]
