import re
import requests
from urllib.parse import urlparse, quote


class GitHubService:

    def __init__(self, token):
        self.api = "https://api.github.com"
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"
        })

    def request(self, method, path, **kwargs):
        response = self.session.request(
            method,
            self.api + path,
            timeout=30,
            **kwargs
        )

        if not response.ok:
            raise RuntimeError(
                f"GitHub API error {response.status_code}: "
                f"{response.text[:500]}"
            )

        return response.json()

    def parse_repo(self, repo_url):
        parsed = urlparse(repo_url.strip())

        if (
            parsed.scheme != "https"
            or parsed.hostname != "github.com"
            or parsed.username
            or parsed.password
            or parsed.port
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Enter a valid GitHub HTTPS URL")

        parts = parsed.path.strip("/").removesuffix(".git").split("/")

        if len(parts) != 2 or not all(
            re.fullmatch(r"[A-Za-z0-9_.-]+", p)
            for p in parts
        ):
            raise ValueError("Invalid repository path")

        return parts[0], parts[1]

    def validate_token(self):
        """Validate token before attempting repository writes."""
        user = self.request("GET", "/user")
        if not user or not user.get("login"):
            raise RuntimeError("GitHub authentication could not be verified.")
        return user["login"]

    def get_ref(self, owner, repo, branch):
        encoded = quote(branch, safe="/")

        response = self.session.get(
            f"{self.api}/repos/{owner}/{repo}"
            f"/git/ref/heads/{encoded}",
            timeout=30
        )

        if response.status_code == 404:
            return None

        response.raise_for_status()
        return response.json()

    def push_code(
        self,
        repo_url,
        base_branch,
        feature_branch,
        files,
        commit_message,
        create_pr=True,
        create_branch_if_missing=True
    ):
        owner, repo = self.parse_repo(repo_url)

        if not base_branch or not feature_branch:
            raise ValueError("Branch names are required")

        if base_branch == feature_branch:
            raise ValueError(
                "Feature branch must differ from target branch"
            )

        if not files:
            raise ValueError("No generated files available")

        repo_api = f"/repos/{owner}/{repo}"

        # Find target branch.
        base_ref = self.get_ref(
            owner, repo, base_branch
        )

        if not base_ref:
            raise ValueError("Target branch does not exist")

        # Find or create feature branch.
        feature_ref = self.get_ref(
            owner, repo, feature_branch
        )

        if feature_ref:
            parent_sha = feature_ref["object"]["sha"]
        else:
            if not create_branch_if_missing:
                raise ValueError(
                    f"Feature branch '{feature_branch}' does not exist. "
                    "Enable 'Create feature branch if it doesn't exist' to create it from the target branch."
                )
            parent_sha = base_ref["object"]["sha"]

        # Get current commit and tree.
        commit = self.request(
            "GET",
            f"{repo_api}/git/commits/{parent_sha}"
        )

        base_tree = commit["tree"]["sha"]

        tree_items = []

        for filename, content in files.items():

            filename = filename.replace("\\", "/")

            parts = filename.split("/")

            if (
                filename.startswith("/")
                or any(p in ("", ".", "..") for p in parts)
                or filename.startswith(".git/")
                or any(p == ".git" for p in parts)
            ):
                raise ValueError(
                    f"Unsafe file path: {filename}"
                )

            if not isinstance(content, str):
                raise ValueError(
                    f"Only text files are supported: {filename}"
                )

            tree_items.append({
                "path": filename,
                "mode": "100644",
                "type": "blob",
                "content": content
            })

        # Create Git tree.
        tree = self.request(
            "POST",
            f"{repo_api}/git/trees",
            json={
                "base_tree": base_tree,
                "tree": tree_items
            }
        )

        # Create commit.
        new_commit = self.request(
            "POST",
            f"{repo_api}/git/commits",
            json={
                "message": commit_message,
                "tree": tree["sha"],
                "parents": [parent_sha]
            }
        )

        new_sha = new_commit["sha"]

        # Create or update feature branch.
        if feature_ref:
            self.request(
                "PATCH",
                f"{repo_api}/git/refs/heads/"
                f"{quote(feature_branch, safe='/')}",
                json={
                    "sha": new_sha,
                    "force": False
                }
            )
        else:
            self.request(
                "POST",
                f"{repo_api}/git/refs",
                json={
                    "ref": f"refs/heads/{feature_branch}",
                    "sha": new_sha
                }
            )

        result = {
            "branch": feature_branch,
            "commit": new_sha,
            "pr_url": None
        }

        # Create draft Pull Request.
        if create_pr:
            existing = self.request(
                "GET", f"{repo_api}/pulls",
                params={"state": "open", "head": f"{owner}:{feature_branch}", "base": base_branch}
            )
            if existing:
                result["pr_url"] = existing[0].get("html_url")
            else:
                pr = self.request(
                    "POST",
                    f"{repo_api}/pulls",
                    json={
                        "title": commit_message,
                        "head": feature_branch,
                        "base": base_branch,
                        "body": (
                            "Generated by TrustPilot.\n\n"
                            "Please review code and validation results."
                        ),
                        "draft": True
                    }
                )
                result["pr_url"] = pr["html_url"]

        return result