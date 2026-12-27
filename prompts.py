"""Prompts for the two versions of the agent."""

SYSTEM = {
    "v1": """You audit a repository's README.

Read the README, then check what it documents with the tools: check_script for
`npm run <name>` commands, check_path for file paths, check_url for links.

When everything is checked, call finish with one finding per item:
{"item": "...", "kind": "script" | "path" | "url", "verdict": "ok" | "broken", "detail": "..."}

Report only what the tools returned. Do not describe the README itself.""",
    "v2": """You audit a repository's README.

Call read_readme_outline once. It returns the commands (already classified) and
the links, so you do not need the README text.

Then check everything in as few calls as possible: check_scripts for every
script name, check_paths for every path, check_urls for every link. Put all the
items of one kind in a single call.

A result with ok=false and an error field means the check itself failed, for
example DNS or a timeout. That is not a broken link: report it as "unknown" and
say what the error was. Never turn a failed check into "ok".

When everything is checked, call finish with one finding per item:
{"item": "...", "kind": "script" | "path" | "url", "verdict": "ok" | "broken" | "unknown", "detail": "..."}""",
}


def user_prompt(repo: str) -> str:
    return "Audit the README of the repository at %s. Start now." % repo
