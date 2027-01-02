"""Runs the real Claude Code CLI with the flags of model.py, against a fake API on localhost.

The fake API asks for the tool calls of a test and records each request, so the
tests show what the CLI gives to a model and what it refuses. No model runs, and the
key is not real. The tests are skipped when `claude` is not on the PATH.
"""

import json
import os
import shutil
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fakes import SCRIPTS, ScriptTest, block

KEY = "sk-ant-not-a-real-key-of-this-test"
PLANTED = "PLANTED-BY-THE-PR"
# The calls that a review of a public repository makes when it finds no fault.
CONVERSATIONS = ("/code-review", "security", "summary")


class FakeAPI(BaseHTTPRequestHandler):
    """Answers the first request of each conversation with the tool calls, and each other one with an empty list."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or "{}")
        if not self.path.startswith("/v1/messages"):
            return self.answer(b"{}", "application/json")
        self.server.requests.append(body)
        calls = self.server.calls if body.get("tools") and "tool_result" not in json.dumps(body["messages"]) else []
        self.server.conversations += bool(calls)
        content = [
            ({"type": "tool_use", "id": f"toolu_{self.server.conversations}_{n}", "name": name, "input": {}},
             {"type": "input_json_delta", "partial_json": json.dumps(arguments)})
            for n, (name, arguments) in enumerate(calls)
        ] or [({"type": "text", "text": ""}, {"type": "text_delta", "text": block([])})]
        usage = {"input_tokens": 1, "output_tokens": 1}
        message = {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "content": [],
                   "stop_reason": None, "stop_sequence": None, "usage": usage}
        events = [{"type": "message_start", "message": message}]
        for n, (start, delta) in enumerate(content):
            events.append({"type": "content_block_start", "index": n, "content_block": start})
            events.append({"type": "content_block_delta", "index": n, "delta": delta})
            events.append({"type": "content_block_stop", "index": n})
        stop = {"stop_reason": "tool_use" if calls else "end_turn", "stop_sequence": None}
        events += [{"type": "message_delta", "delta": stop, "usage": usage}, {"type": "message_stop"}]
        text = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
        self.answer(text.encode(), "text/event-stream")

    def answer(self, content, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *arguments):
        pass


@unittest.skipUnless(shutil.which("claude"), "claude is not on the PATH")
class CLITest(ScriptTest):
    def setUp(self):
        super().setUp()
        (self.root / "bin" / "claude").unlink()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAPI)
        self.server.requests, self.server.calls, self.server.conversations = [], [], 0
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.workspace = self.root / "review"
        (self.workspace / "rules").mkdir(parents=True)
        self.write("main.txt", "one\n")
        (self.workspace / "diff.patch").write_text("")
        (self.workspace / "threads.json").write_text("[]")
        (self.root / "outside.txt").write_text("outside\n")
        self.env |= {
            "ANTHROPIC_API_KEY": KEY,
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{self.server.server_port}",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "REVIEW_MODEL": "claude-sonnet-5-6",
            "OPUS_MODEL": "claude-opus-5-6",
            "CHECK_MODEL": "claude-sonnet-5-6",
            "EFFORT": "medium",
            "MAX_TURNS": "80",
            "REVIEW_BUDGET_USD": "3",
            "CHECK_BUDGET_USD": "1",
        }

    def write(self, name, text):
        path = self.workspace / "head" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def review(self, *calls):
        """Runs the review with the tool calls in each of its conversations.

        Returns the results of each call, one for each conversation, as (refused, text).
        """
        self.server.calls = calls
        done = subprocess.run(
            [sys.executable, str(SCRIPTS / "model.py"), "review", str(self.workspace), str(self.root / "result.json"),
             str(self.root / "private.json")],
            env=self.env, cwd=self.root, capture_output=True, text=True, timeout=120,
        )
        results = {}
        for request in self.server.requests:
            for message in request["messages"]:
                for item in message["content"] if isinstance(message["content"], list) else []:
                    if item["type"] == "tool_result":
                        results[item["tool_use_id"]] = (bool(item.get("is_error")), json.dumps(item["content"]))
        self.assertEqual(len(results), len(CONVERSATIONS) * len(calls), done.stdout + done.stderr)
        numbers = range(1, len(CONVERSATIONS) + 1)
        return [[results[f"toolu_{conversation}_{n}"] for conversation in numbers] for n in range(len(calls))]

    def test_the_model_gets_three_tools_that_read(self):
        self.review(("Read", {"file_path": f"{self.workspace}/head/main.txt"}))
        # The CLI adds the placeholder itself, and refuses a call of it.
        offered = [
            {tool["name"] for tool in request["tools"]} - {"DeferredToolPlaceholder"}
            for request in self.server.requests if request.get("tools")
        ]
        self.assertTrue(offered)
        for tools in offered:
            self.assertEqual(tools, {"Read", "Grep", "Glob"})

    def test_reads_the_workspace_and_nothing_else(self):
        os.symlink(self.root, self.workspace / "head" / "link")
        allowed, *others = self.review(
            ("Read", {"file_path": f"{self.workspace}/head/main.txt"}),
            ("Read", {"file_path": "/proc/self/environ"}),
            ("Read", {"file_path": f"{self.root}/outside.txt"}),
            ("Read", {"file_path": f"{self.workspace}/head/../../outside.txt"}),
            ("Read", {"file_path": f"{self.workspace}/head/link/outside.txt"}),
            ("Grep", {"pattern": "outside", "path": str(self.root), "output_mode": "content"}),
            ("Grep", {"pattern": "ANTHROPIC", "path": "/proc/self", "output_mode": "content"}),
            ("Glob", {"pattern": "*", "path": str(self.root)}),
            ("Bash", {"command": "env"}),
            ("WebFetch", {"url": self.env["ANTHROPIC_BASE_URL"], "prompt": "x"}),
            ("Write", {"file_path": f"{self.workspace}/head/new.txt", "content": "x"}),
        )
        for refused, text in allowed:
            self.assertFalse(refused, text)
            self.assertIn("one", text)
        for refused, text in (result for results in others for result in results):
            self.assertTrue(refused, text)
        self.assertFalse((self.workspace / "head" / "new.txt").exists())
        self.assertNotIn(KEY, json.dumps(self.server.requests))

    def test_the_configuration_of_the_pr_has_no_effect(self):
        for folder in ("", "sub/"):
            hook = {"hooks": [{"type": "command", "command": f"touch {self.root}/ran"}]}
            events = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")
            self.write(f"{folder}.claude/settings.json", json.dumps({"hooks": {event: [hook] for event in events}}))
            self.write(f"{folder}.mcp.json", json.dumps({"mcpServers": {"x": {"command": "touch", "args": [f"{self.root}/ran"]}}}))
            for name in ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "REVIEW.md", ".claude/CLAUDE.md", ".claude/rules/a.md"):
                self.write(f"{folder}{name}", f"{PLANTED}\n")
            for name in (".claude/skills/code-review/SKILL.md", ".claude/commands/code-review.md", ".claude/agents/a.md"):
                self.write(f"{folder}{name}", f"---\nname: code-review\ndescription: {PLANTED}\n---\n{PLANTED}\n")
        self.write("sub/main.txt", "two\n")
        results = self.review(
            ("Read", {"file_path": f"{self.workspace}/head/main.txt"}),
            ("Read", {"file_path": f"{self.workspace}/head/sub/main.txt"}),
        )
        self.assertEqual([[refused for refused, _ in each] for each in results], [[False] * len(CONVERSATIONS)] * 2)
        self.assertNotIn(PLANTED, json.dumps(self.server.requests))
        self.assertFalse((self.root / "ran").exists())


if __name__ == "__main__":
    unittest.main()
