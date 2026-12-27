#!/usr/bin/env python3
"""readme-doctor: an agent that audits a repository README.

Pick a version with --version:

  v1  the first attempt: one item per tool call, and a URL checker that reports
      a failed request as fine.
  v2  the version the traces pushed me to write: one outline call, batched
      checks, and failed requests reported as failed.

Every run prints and writes a JSON summary (model calls, tokens, latency, tool
calls, findings). With SENTRY_DSN set, the same run is traced in Sentry:
an invoke_agent span, one span per model call (from the Google Gen AI
integration, with token usage) and one span per tool call.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import sentry_sdk
from google import genai
from google.genai import types
from sentry_sdk.consts import OP, SPANDATA
from sentry_sdk.integrations.google_genai import GoogleGenAIIntegration

import prompts
import tools as toolset

MODEL = os.environ.get("README_DOCTOR_MODEL", "gemini-3.5-flash-lite")
MAX_STEPS = int(os.environ.get("README_DOCTOR_MAX_STEPS", "30"))
RETRIES = int(os.environ.get("README_DOCTOR_RETRIES", "3"))
ORIGIN = "auto.ai.readme_doctor"


# ---------------------------------------------------------------- sentry


def init_sentry() -> bool:
    dsn = (os.environ.get("SENTRY_DSN") or "").strip()
    sentry_sdk.init(
        dsn=dsn or None,
        traces_sample_rate=1.0,
        environment=os.environ.get("SENTRY_ENVIRONMENT", "local"),
        release=os.environ.get("GITHUB_SHA") or None,
        data_collection={"gen_ai": {"inputs": True, "outputs": True}},
        integrations=[GoogleGenAIIntegration()],
    )
    return bool(dsn)


# ---------------------------------------------------------------- schemas


def _schema(type_name: str, description: str = "", items: str = "") -> types.Schema:
    if type_name == "ARRAY":
        return types.Schema(
            type="ARRAY",
            description=description,
            items=types.Schema(type=items),
        )
    return types.Schema(type=type_name, description=description)


def _finding_schema() -> types.Schema:
    return types.Schema(
        type="ARRAY",
        description="One finding per checked item.",
        items=types.Schema(
            type="OBJECT",
            properties={
                "item": types.Schema(type="STRING"),
                "kind": types.Schema(type="STRING"),
                "verdict": types.Schema(type="STRING"),
                "detail": types.Schema(type="STRING"),
            },
            required=["item", "kind", "verdict"],
        ),
    )


V1_DECLARATIONS = [
    types.FunctionDeclaration(
        name="read_readme",
        description="Read the README file and return its full text.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "repo": _schema("STRING", "Path to the repository root."),
                "path": _schema("STRING", "README path, defaults to README.md."),
            },
            required=["repo"],
        ),
    ),
    types.FunctionDeclaration(
        name="find_commands",
        description="Extract the shell commands from fenced code blocks in a README text.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"text": _schema("STRING", "README text.")},
            required=["text"],
        ),
    ),
    types.FunctionDeclaration(
        name="check_script",
        description="Check whether one npm script exists in package.json.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "repo": _schema("STRING", "Repository root."),
                "name": _schema("STRING", "Script name, without 'npm run'."),
            },
            required=["repo", "name"],
        ),
    ),
    types.FunctionDeclaration(
        name="check_path",
        description="Check whether one path exists in the repository.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "repo": _schema("STRING", "Repository root."),
                "path": _schema("STRING", "Path relative to the repository root."),
            },
            required=["repo", "path"],
        ),
    ),
    types.FunctionDeclaration(
        name="check_url",
        description="Request one URL and report its HTTP status.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"url": _schema("STRING", "Absolute http(s) URL.")},
            required=["url"],
        ),
    ),
    types.FunctionDeclaration(
        name="finish",
        description="Finish the audit with one finding per checked item.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"findings": _finding_schema()},
            required=["findings"],
        ),
    ),
]

V2_DECLARATIONS = [
    types.FunctionDeclaration(
        name="read_readme_outline",
        description="Read the README once and return its classified commands and its links.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "repo": _schema("STRING", "Path to the repository root."),
                "path": _schema("STRING", "README path, defaults to README.md."),
            },
            required=["repo"],
        ),
    ),
    types.FunctionDeclaration(
        name="check_scripts",
        description="Check many npm scripts in one call.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "repo": _schema("STRING", "Repository root."),
                "names": _schema("ARRAY", "Script names.", "STRING"),
            },
            required=["repo", "names"],
        ),
    ),
    types.FunctionDeclaration(
        name="check_paths",
        description="Check many repository paths in one call.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "repo": _schema("STRING", "Repository root."),
                "paths": _schema("ARRAY", "Paths relative to the root.", "STRING"),
            },
            required=["repo", "paths"],
        ),
    ),
    types.FunctionDeclaration(
        name="check_urls",
        description="Request many URLs concurrently and report each status.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"urls": _schema("ARRAY", "Absolute http(s) URLs.", "STRING")},
            required=["urls"],
        ),
    ),
    types.FunctionDeclaration(
        name="finish",
        description="Finish the audit with one finding per checked item.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"findings": _finding_schema()},
            required=["findings"],
        ),
    ),
]

FUNCTIONS = {
    "v1": {
        "read_readme": toolset.read_readme,
        "find_commands": toolset.find_commands,
        "check_script": toolset.check_script,
        "check_path": toolset.check_path,
        "check_url": toolset.check_url,
        "finish": toolset.finish,
    },
    "v2": {
        "read_readme_outline": toolset.read_readme_outline,
        "check_scripts": toolset.check_scripts,
        "check_paths": toolset.check_paths,
        "check_urls": toolset.check_urls,
        "finish": toolset.finish,
    },
}

DECLARATIONS = {"v1": V1_DECLARATIONS, "v2": V2_DECLARATIONS}


# ---------------------------------------------------------------- run


def _failed_result(result) -> bool:
    """A tool result that means the check itself failed, not a broken item."""
    if not isinstance(result, dict):
        return False
    if result.get("error"):
        return True
    return result.get("status") == "unknown"


def execute_tool(name: str, args: dict, version: str, log: list) -> dict:
    function = FUNCTIONS[version].get(name)
    started = time.time()
    attributes = {
        "sentry.op": OP.GEN_AI_EXECUTE_TOOL,
        "sentry.origin": ORIGIN,
        SPANDATA.GEN_AI_OPERATION_NAME: "execute_tool",
        SPANDATA.GEN_AI_TOOL_NAME: name,
        SPANDATA.GEN_AI_TOOL_CALL_ARGUMENTS: json.dumps(args, ensure_ascii=False)[:4000],
    }
    with sentry_sdk.start_span(name="execute_tool %s" % name, attributes=attributes) as span:
        if function is None:
            result = {"error": "unknown tool: %s" % name}
        else:
            try:
                result = function(**args)
            except Exception as exc:  # noqa: BLE001 - the agent must see the failure
                result = {"error": "%s: %s" % (type(exc).__name__, exc)}
        if "error" in result:
            span.status = "internal_error"
            span.set_attribute("error.type", "tool_error")
        elif _failed_result(result):
            span.status = "internal_error"
            span.set_attribute("error.type", "check_failed")
        else:
            span.set_attribute(
                SPANDATA.GEN_AI_TOOL_CALL_RESULT,
                json.dumps(result, ensure_ascii=False)[:4000],
            )
        elapsed = time.time() - started

    log.append(
        {
            "tool": name,
            "ms": round(elapsed * 1000),
            "failed": "error" in result or _failed_result(result),
        }
    )
    return result


def generate(client, contents, system, declarations, retries_log):
    """One model call, retried on the free tier's 429/503 answers.

    Each wait is its own span, so a slow run can be told apart from a run that
    spent its time waiting for a quota or a busy model.
    """
    from google.genai import errors as genai_errors

    config = types.GenerateContentConfig(
        system_instruction=system,
        temperature=0,
        tools=[types.Tool(function_declarations=declarations)],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    attempt = 0
    while True:
        try:
            return client.models.generate_content(model=MODEL, contents=contents, config=config)
        except (genai_errors.ServerError, genai_errors.ClientError) as exc:
            code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
            retryable = code in (429, 500, 502, 503, 504)
            attempt += 1
            if not retryable or attempt > RETRIES:
                raise
            delay = 2 ** attempt
            with sentry_sdk.start_span(
                name="retry.backoff",
                attributes={
                    "sentry.op": "retry.backoff",
                    "sentry.origin": ORIGIN,
                    "http.response.status_code": code or 0,
                    "retry.attempt": attempt,
                    "retry.delay_seconds": delay,
                },
            ) as span:
                span.set_attribute("retry.reason", str(exc)[:200])
                time.sleep(delay)
            retries_log.append({"attempt": attempt, "code": code, "delay": delay})


def run(repo: str, version: str) -> dict:
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise SystemExit("GEMINI_API_KEY is not set")

    client = genai.Client(api_key=api_key)
    system = prompts.SYSTEM[version]
    declarations = DECLARATIONS[version]
    contents = [
        types.Content(role="user", parts=[types.Part(text=prompts.user_prompt(repo))])
    ]

    conversation_id = "readme-doctor-%s-%s" % (version, uuid.uuid4().hex[:10])
    sentry_sdk.get_current_scope().set_conversation_id(conversation_id)

    model_calls = []
    tool_log = []
    retries = []
    findings = None
    stopped = "max_steps"

    started = time.time()
    agent_attributes = {
        "sentry.op": OP.GEN_AI_INVOKE_AGENT,
        "sentry.origin": ORIGIN,
        SPANDATA.GEN_AI_OPERATION_NAME: "invoke_agent",
        "gen_ai.agent.name": "readme-doctor %s" % version,
        "gen_ai.request.model": MODEL,
        SPANDATA.GEN_AI_CONVERSATION_ID: conversation_id,
        "readme_doctor.repo": repo,
    }
    with sentry_sdk.start_span(
        name="invoke_agent readme-doctor %s" % version, attributes=agent_attributes
    ) as agent_span:
        agent_span.set_attribute(SPANDATA.GEN_AI_CONVERSATION_ID, conversation_id)
        for step in range(MAX_STEPS):
            call_started = time.time()
            response = generate(client, contents, system, declarations, retries)
            elapsed = time.time() - call_started

            usage = response.usage_metadata
            model_calls.append(
                {
                    "step": step + 1,
                    "ms": round(elapsed * 1000),
                    "input_tokens": getattr(usage, "prompt_token_count", None),
                    "output_tokens": getattr(usage, "candidates_token_count", None),
                    "total_tokens": getattr(usage, "total_token_count", None),
                    "tool_calls": [call.name for call in (response.function_calls or [])],
                }
            )

            if not response.candidates:
                stopped = "no_candidates"
                break

            contents.append(response.candidates[0].content)
            calls = response.function_calls or []
            if not calls:
                stopped = "answered_without_finish"
                break

            responses = []
            for call in calls:
                args = dict(call.args or {})
                result = execute_tool(call.name, args, version, tool_log)
                if call.name == "finish":
                    findings = result.get("findings")
                    stopped = "finished"
                responses.append(
                    types.Part.from_function_response(
                        name=call.name, response={"result": result}
                    )
                )
            contents.append(types.Content(role="user", parts=responses))
            if stopped == "finished":
                break

        wall = time.time() - started
        agent_span.set_attribute("readme_doctor.model_calls", len(model_calls))
        agent_span.set_attribute("readme_doctor.tool_calls", len(tool_log))

    total_input = sum(call["input_tokens"] or 0 for call in model_calls)
    total_output = sum(call["output_tokens"] or 0 for call in model_calls)
    return {
        "version": version,
        "model": MODEL,
        "repo": repo,
        "conversation_id": conversation_id,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "wall_ms": round(wall * 1000),
        "model_calls": len(model_calls),
        "tool_calls": len(tool_log),
        "failed_tool_calls": sum(1 for entry in tool_log if entry["failed"]),
        "retries": retries,
        "input_tokens": total_input,
        "output_tokens": total_output,
        "stopped": stopped,
        "calls": model_calls,
        "tools": tool_log,
        "findings": findings or [],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit a repository README with an agent.")
    parser.add_argument("--repo", default="fixtures/sample-repo", help="repository root to audit")
    parser.add_argument("--version", default="v2", choices=["v1", "v2"])
    parser.add_argument("--out", default="", help="write the JSON summary here")
    args = parser.parse_args()

    traced = init_sentry()
    if not traced:
        print("note: SENTRY_DSN is not set, so this run is not traced", file=sys.stderr)

    summary = run(args.repo, args.version)
    summary["traced"] = traced

    out = args.out or os.path.join(
        "runs", "%s-%s.json" % (args.version, datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    )
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(
        "%s: %d model calls, %d tool calls (%d failed), %d in / %d out tokens, %.1fs -> %s"
        % (
            args.version,
            summary["model_calls"],
            summary["tool_calls"],
            summary["failed_tool_calls"],
            summary["input_tokens"],
            summary["output_tokens"],
            summary["wall_ms"] / 1000.0,
            out,
        )
    )
    sentry_sdk.flush(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
