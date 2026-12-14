from services.test_runner import execute_python_tests


def test_runner_reports_test_and_code_coverage():
    sources = {'calc.py': 'def add(a, b):\n    return a + b\n'}
    tests = {'test_calc.py': 'from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n'}
    result = execute_python_tests(sources, tests, scenarios=['Adding two numbers returns their sum.'])
    assert result['success'] is True
    assert result['passed'] == 1
    assert result['test_names']
    assert result['functionality_coverage']
    assert result['coverage_percent'] is not None



def test_runner_returns_target_file_description_and_status():
    sources = {"calc.py": "def add(a, b):\n    return a + b\n"}
    tests = {"tests/test_calc.py": (
        "from calc import add\n"
        "# Test case 1 - Verify addition returns the expected arithmetic sum.\n"
        "def test_add():\n"
        "    assert add(2, 3) == 5\n"
    )}
    result = execute_python_tests(sources, tests)
    assert result["success"] is True
    assert result["test_results"][0]["target_file"] == "tests/test_calc.py"
    assert "expected arithmetic sum" in result["test_results"][0]["test_case"]
    assert result["test_results"][0]["status"] == "PASSED"


def test_runner_reports_logic_failure_with_evidence():
    sources = {"calc.py": "def add(a, b):\n    return a - b\n"}
    tests = {"test_calc.py": "from calc import add\ndef test_add():\n    assert add(2, 3) == 5\n"}
    result = execute_python_tests(sources, tests)
    assert result["success"] is False
    assert result["test_results"][0]["status"] == "FAILED"
    assert result["failure_classification"]["category"] == "Logic"
    assert result["failure_classification"]["evidence"]
