from services.quality import build_file_diffs, classify_failure


def test_classifies_syntax_failure():
    assert classify_failure("SyntaxError: invalid syntax")["category"] == "Syntax"


def test_classifies_dependency_failure():
    assert classify_failure("ModuleNotFoundError: No module named 'flask'")["category"] == "Dependency"


def test_classifies_logic_failure_as_likely_bug():
    result = classify_failure("AssertionError: expected 10, got 8")
    assert result["category"] == "Logic"
    assert result["likely_bug"] is True


def test_classifies_configuration_failure():
    assert classify_failure("Connection refused")["category"] == "Configuration"


def test_builds_added_and_modified_file_diffs():
    rows = build_file_diffs(
        {"app.py": "value = 1\n"},
        {"app.py": "value = 2\n", "new.py": "print('new')\n"},
    )
    assert [row["status"] for row in rows] == ["Modified", "Added"]
    assert "-value = 1" in rows[0]["diff"]
    assert "+value = 2" in rows[0]["diff"]


def test_classifies_test_fixture_failure_separately():
    assert classify_failure("fixture 'client' not found")['category'] == 'Test / Fixture'


def test_classifies_timeout_separately():
    assert classify_failure("Test execution timed out after 90s")['category'] == 'Timeout / Performance'
