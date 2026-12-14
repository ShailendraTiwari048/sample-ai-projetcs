import importlib.util
from pathlib import Path
import pytest

# Import the GitHub service without making network requests.
from services.github_service import GitHubService
from services.history_utils import versioned_project_name

def test_github_service_accepts_standard_https_repo_url():
    service = GitHubService("not-a-real-token")
    assert service.parse_repo("https://github.com/example/project") == ("example", "project")
    assert service.parse_repo("https://github.com/example/project.git") == ("example", "project")

@pytest.mark.parametrize("url", [
    "http://github.com/example/project",
    "https://evil.example/example/project",
    "https://user:pass@github.com/example/project",
    "https://github.com/example/project?tab=readme",
    "https://github.com/example/project/tree/main",
])
def test_github_service_rejects_unsafe_or_non_repo_urls(url):
    service = GitHubService("not-a-real-token")
    with pytest.raises(ValueError):
        service.parse_repo(url)


def test_project_history_names_increment_without_overwriting_base():
    assert versioned_project_name("CustomerRegistrationApp", 0) == "CustomerRegistrationApp"
    assert versioned_project_name("CustomerRegistrationApp", 1) == "CustomerRegistrationApp.v01"
    assert versioned_project_name("CustomerRegistrationApp", 2) == "CustomerRegistrationApp.v02"
