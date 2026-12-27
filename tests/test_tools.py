"""Tests for the tool layer. No model, no API key, no network beyond localhost."""

import http.server
import json
import threading
import unittest
from pathlib import Path

import tools

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "sample-repo"


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - stdlib naming
        code = 404 if self.path.endswith("missing") else 200
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


class LocalServer:
    def __enter__(self):
        self.server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return "http://127.0.0.1:%d" % self.server.server_port

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        self.text = (FIXTURE / "README.md").read_text(encoding="utf-8")

    def test_commands_come_from_fenced_blocks_only(self):
        commands = tools.extract_commands(self.text)
        self.assertIn("npm run dev", commands)
        self.assertIn("python3 scripts/seed.py", commands)
        # prose is not a command
        self.assertNotIn("The script builds the image, tags it with the short commit hash and pushes it to", commands)

    def test_commands_are_deduplicated_and_ordered(self):
        commands = tools.extract_commands(self.text)
        self.assertEqual(len(commands), len(set(commands)))
        self.assertEqual(commands[0], "cp .env.example .env")

    def test_dollar_prefix_is_stripped(self):
        self.assertEqual(tools.extract_commands("```bash\n$ npm run build\n```"), ["npm run build"])

    def test_links_are_found_once(self):
        links = tools.find_links(self.text)
        self.assertEqual(len(links), len(set(links)))
        self.assertIn("https://docs.python.org/3/", links)
        self.assertIn("https://old-docs.souq-api.example/", links)

    def test_localhost_is_not_a_link_to_check(self):
        self.assertNotIn("http://localhost:8080", tools.find_links(self.text))
        self.assertEqual(
            tools.find_links("see http://localhost:3000 and https://example.com/"),
            ["https://example.com/"],
        )

    def test_classification(self):
        self.assertEqual(tools.classify_command("npm run test:e2e"), "script")
        self.assertEqual(tools.classify_command("./scripts/deploy.sh"), "path")
        self.assertEqual(tools.classify_command("python3 scripts/seed.py"), "path")
        self.assertEqual(tools.classify_command("docker compose up -d"), "ignore")
        self.assertEqual(tools.target_of("npm run test:e2e"), "test:e2e")
        self.assertEqual(tools.target_of("node scripts/migrate.mjs"), "scripts/migrate.mjs")


class RepositoryTests(unittest.TestCase):
    def test_script_that_exists(self):
        self.assertTrue(tools.check_script(str(FIXTURE), "build")["exists"])

    def test_script_that_does_not_exist(self):
        self.assertFalse(tools.check_script(str(FIXTURE), "lint")["exists"])

    def test_batched_scripts(self):
        result = tools.check_scripts(str(FIXTURE), ["dev", "lint", "test:e2e"])
        found = {entry["script"]: entry["exists"] for entry in result["results"]}
        self.assertEqual(found, {"dev": True, "lint": False, "test:e2e": False})

    def test_paths(self):
        result = tools.check_paths(str(FIXTURE), ["scripts/deploy.sh", "scripts/seed.py"])
        found = {entry["path"]: entry["exists"] for entry in result["results"]}
        self.assertEqual(found, {"scripts/deploy.sh": True, "scripts/seed.py": False})

    def test_path_cannot_escape_the_repository(self):
        with self.assertRaises(ValueError):
            tools.check_path(str(FIXTURE), "../../etc/passwd")

    def test_outline_returns_commands_and_links_in_one_call(self):
        outline = tools.read_readme_outline(str(FIXTURE))
        self.assertTrue(outline["commands"])
        self.assertTrue(outline["links"])
        self.assertNotIn("text", outline)


class UrlTests(unittest.TestCase):
    def test_v2_reports_a_404_as_broken(self):
        with LocalServer() as base:
            result = tools.check_urls([base + "/ok", base + "/missing"])
        found = {entry["url"].split("/")[-1]: entry["ok"] for entry in result["results"]}
        self.assertEqual(found, {"ok": True, "missing": False})

    def test_v2_reports_an_unreachable_host_as_an_error_not_ok(self):
        result = tools.check_urls(["http://127.0.0.1:1/nothing"])
        entry = result["results"][0]
        self.assertFalse(entry["ok"])
        self.assertIn("error", entry)

    def test_v1_calls_an_unreachable_host_ok(self):
        """The bug v1 shipped with, kept here so the comparison stays honest."""
        entry = tools.check_url("http://127.0.0.1:1/nothing")
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["status"], "unknown")


class SummaryTests(unittest.TestCase):
    def test_finish_counts_findings(self):
        result = tools.finish([{"item": "npm run lint", "kind": "script", "verdict": "broken"}])
        self.assertEqual(result["count"], 1)


if __name__ == "__main__":
    unittest.main()
