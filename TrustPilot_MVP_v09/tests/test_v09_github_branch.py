import pytest
from services.github_service import GitHubService


class FakeGitHubService(GitHubService):
    def __init__(self):
        super().__init__("fake-token")
        self.calls = []

    def parse_repo(self, repo_url):
        return "owner", "repo"

    def get_ref(self, owner, repo, branch):
        if branch == "main":
            return {"object": {"sha": "base-sha"}}
        return None

    def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if method == "GET" and "/git/commits/" in path:
            return {"tree": {"sha": "tree-sha"}}
        if method == "POST" and path.endswith("/git/trees"):
            return {"sha": "new-tree-sha"}
        if method == "POST" and path.endswith("/git/commits"):
            return {"sha": "new-commit-sha"}
        if method == "POST" and path.endswith("/git/refs"):
            return {"ref": "refs/heads/feature/new"}
        if method == "PATCH" and "/git/refs/heads/" in path:
            return {"ref": "refs/heads/feature/new"}
        raise AssertionError(f"Unexpected API call: {method} {path}")


def test_missing_feature_branch_is_not_created_when_checkbox_disabled():
    service = FakeGitHubService()
    with pytest.raises(ValueError, match="does not exist"):
        service.push_code(
            repo_url="https://github.com/owner/repo",
            base_branch="main",
            feature_branch="feature/new",
            files={"app.py": "print('hello')"},
            commit_message="test",
            create_pr=False,
            create_branch_if_missing=False,
        )
    assert service.calls == []


def test_missing_feature_branch_is_created_when_checkbox_enabled():
    service = FakeGitHubService()
    result = service.push_code(
        repo_url="https://github.com/owner/repo",
        base_branch="main",
        feature_branch="feature/new",
        files={"app.py": "print('hello')"},
        commit_message="test",
        create_pr=False,
        create_branch_if_missing=True,
    )
    assert result["branch"] == "feature/new"
    assert result["commit"] == "new-commit-sha"
    assert any(method == "POST" and path.endswith("/git/refs") for method, path, _ in service.calls)


def test_existing_feature_branch_is_updated_even_when_create_checkbox_disabled():
    service = FakeGitHubService()
    service.get_ref = lambda owner, repo, branch: (
        {"object": {"sha": "base-sha"}} if branch == "main"
        else {"object": {"sha": "existing-feature-sha"}}
    )
    result = service.push_code(
        repo_url="https://github.com/owner/repo",
        base_branch="main",
        feature_branch="feature/new",
        files={"app.py": "print('hello')"},
        commit_message="test",
        create_pr=False,
        create_branch_if_missing=False,
    )
    assert result["branch"] == "feature/new"
    assert any(method == "PATCH" and "/git/refs/heads/" in path for method, path, _ in service.calls)
