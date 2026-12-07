# ruff: noqa: S603, S607
"""Open/update one issue per watched upstream branch with commits not yet reviewed.

Uses only the gh CLI (GH_TOKEN) and the standard library.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys

UPSTREAM = "featherbear/presonus-studiolive-api"
# Forks and branches known to carry protocol fixes; any other fork that is ahead of upstream
# master is reported too.
WATCH: list[tuple[str, str]] = [
    (UPSTREAM, "master"),
    ("sandinak/presonus-studiolive-api", "fix/tcp-header-straddle"),
    ("BHMSD-bdailey/presonus-studiolive-api", "fix/close-stops-reconnect"),
    ("BHMSD-bdailey/presonus-studiolive-api", "fix/log-volume-taper"),
    ("JoelLogan/presonus-studiolive-api", "master"),
    ("duncte123/presonus-studiolive-api", "main"),
]
LABEL = "upstream-watch"
MARK = re.compile(r"<!-- last-seen: ([0-9a-f]{40}) -->")


def gh(*args: str, check: bool = True) -> str:
    res = subprocess.run(
        ["gh", *args], capture_output=True, text=True, encoding="utf-8", check=False
    )
    if check and res.returncode:
        raise RuntimeError(f"gh {' '.join(args)} failed: {res.stderr.strip()}")
    return res.stdout


def api(path: str) -> object:
    return json.loads(gh("api", path))


def discover_forks() -> list[tuple[str, str]]:
    extra: list[tuple[str, str]] = []
    forks = json.loads(gh("api", f"repos/{UPSTREAM}/forks?per_page=100"))
    for fork in forks:
        name, branch = fork["full_name"], fork["default_branch"]
        if any(name == w for w, _ in WATCH):
            continue
        try:
            cmp = api(f"repos/{UPSTREAM}/compare/master...{fork['owner']['login']}:{branch}")
        except RuntimeError:
            continue
        if isinstance(cmp, dict) and cmp.get("ahead_by", 0) > 0:
            extra.append((name, branch))
    return extra


def main() -> int:
    gh(
        "label",
        "create",
        LABEL,
        "--color",
        "0E8A16",
        "--description",
        "Upstream protocol changes to review",
        check=False,
    )
    issues = json.loads(
        gh(
            "issue",
            "list",
            "--label",
            LABEL,
            "--state",
            "all",
            "--limit",
            "200",
            "--json",
            "number,title,body,state",
        )
    )
    for repo, branch in WATCH + discover_forks():
        title = f"Upstream: {repo}@{branch}"
        head = api(f"repos/{repo}/commits/{branch}")
        assert isinstance(head, dict)
        head_sha = head["sha"]
        issue = next((i for i in issues if i["title"] == title), None)
        found = MARK.search(issue["body"] or "") if issue else None
        last = found.group(1) if found else None
        if last == head_sha:
            continue
        base_ref = last or "featherbear:master"
        if repo == UPSTREAM and not last:
            # first run: baseline on the most recent upstream commits
            recent = api(f"repos/{repo}/commits?sha={branch}&per_page=10")
            assert isinstance(recent, list)
            cmp = {"commits": list(reversed(recent)), "files": []}
        else:
            cmp = api(f"repos/{repo}/compare/{base_ref}...{head_sha}")
        assert isinstance(cmp, dict)
        commits = cmp.get("commits", [])
        if not commits:
            continue
        lines = [
            f"- [`{c['sha'][:7]}`]({c['html_url']}) {c['commit']['message'].splitlines()[0]}"
            for c in commits[-50:]
        ]
        files = [
            f"- `{f['filename']}` (+{f['additions']}/-{f['deletions']})"
            for f in cmp.get("files", [])[:60]
        ]
        body = "\n".join(
            [
                f"New commits on [{repo}@{branch}](https://github.com/{repo}/tree/{branch}) "
                f"since {'`' + last[:7] + '`' if last else 'upstream master'}:",
                "",
                *lines,
                "",
                "Files touched:",
                *files,
                "",
                "@copilot: review these TypeScript changes and port any protocol fixes or new "
                "capabilities that apply to aiostudiolive (src/aiostudiolive). Add tests against "
                "aiostudiolive.testing.FakeMixer. Follow .github/copilot-instructions.md. "
                "If nothing applies, say why and close this issue.",
                "",
                f"<!-- last-seen: {head_sha} -->",
            ]
        )
        if issue:
            gh("issue", "edit", str(issue["number"]), "--body", body)
            if issue["state"] == "CLOSED":
                gh("issue", "reopen", str(issue["number"]))
            number = str(issue["number"])
        else:
            url = gh("issue", "create", "--title", title, "--label", LABEL, "--body", body).strip()
            number = url.rsplit("/", 1)[-1]
        res = subprocess.run(
            [
                "gh",
                "api",
                "-X",
                "POST",
                f"repos/{{owner}}/{{repo}}/issues/{number}/assignees",
                "-f",
                "assignees[]=Copilot",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode or "opilot" not in res.stdout:
            print(f"::warning::Could not assign Copilot to #{number}; assign it by hand.")
        print(f"{title}: {len(commits)} new commit(s) -> #{number}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
