import json
import unittest

from fakes import CALLOUT, ScriptTest, block, finding, reply
from model import UNCHECKED

PATCH = """ main.txt | 1 +
 1 file changed, 1 insertion(+)

diff --git a/main.txt b/main.txt
index 1..2 100644
--- a/main.txt
+++ b/main.txt
@@ -1 +1,2 @@
 one
+two
"""
TOKEN = "ghs_" + "a1B2" * 9


class ModelScriptTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.workspace = self.root / "review"
        (self.workspace / "head").mkdir(parents=True)
        (self.workspace / "rules").mkdir()
        (self.workspace / "head" / "main.txt").write_text("one\ntwo\n")
        (self.workspace / "diff.patch").write_text(PATCH)
        self.write_threads([])
        self.replies = {"/code-review": reply(block([finding()])), "Write the summary": reply(CALLOUT)}
        self.replies["Find the older faults"] = reply(block([]))
        self.env |= {
            "ANTHROPIC_API_KEY": "key-for-the-test",
            "REVIEW_MODEL": "big",
            "OPUS_MODEL": "biggest",
            "CHECK_MODEL": "small",
            "EFFORT": "medium",
            "MAX_TURNS": "80",
            "REVIEW_BUDGET_USD": "3",
            "CHECK_BUDGET_USD": "1",
        }

    def write_threads(self, threads):
        (self.workspace / "threads.json").write_text(json.dumps(threads))

    def run_model(self, mode="review"):
        private = [self.root / "private.json"] if mode == "review" else []
        done = self.run_script("model.py", mode, self.workspace, self.root / "result.json", *private)
        return done, json.loads((self.root / "result.json").read_text())

    def assert_incomplete(self, reason):
        done, result = self.run_model()
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertFalse(result["complete"])
        self.assertIn(reason, result["reason"])
        self.assertIn(f"::error::{result['reason'][:20]}", done.stdout)
        self.assertEqual(self.outputs()["written"], "true")
        return done, result


class ModelTest(ModelScriptTest):
    def test_reviews_and_summarizes(self):
        done, result = self.run_model()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(result["findings"], [finding(in_diff=True, changed_file="main.txt")])
        self.assertEqual(result["summary"], CALLOUT)
        self.assertEqual((result["complete"], result["hold"]), (True, False))

    def test_gives_the_model_only_read_tools(self):
        self.run_model()
        calls = self.log("claude")
        self.assertEqual(len(calls), 3)
        for call in calls:
            options = call["arguments"]
            self.assertEqual(options[options.index("--tools") + 1], "Read,Grep,Glob")
            self.assertEqual(options[options.index("--permission-mode") + 1], "dontAsk")
            self.assertEqual(options[options.index("--setting-sources") + 1], "")
            self.assertIn("--restricted", options)
            self.assertIn("--strict-mcp-config", options)
            self.assertNotIn("--json-schema", options)
            self.assertEqual(call["cwd"], str(self.workspace))
        self.assertEqual([call["arguments"][call["arguments"].index("--model") + 1] for call in calls],
                         ["big", "small", "small"])

    def test_a_comment_selects_the_model_of_the_full_review(self):
        cases = {
            "/review opus": "biggest",
            "/review opus\r\nplease": "biggest",
            "/review opus \n": "biggest",
            "/review": "big",
            "/review Opus": "big",
            "/review opus please": "big",
            "/review opus-5": "big",
            "/review  opus": "big",
            "/review\nopus": "big",
            "/review claude-opus-5-6": "big",
            "": "big",
        }
        for body, model in cases.items():
            with self.subTest(body=body):
                self.set_event({"comment": {"body": body}})
                (self.root / "claude.log").unlink(missing_ok=True)
                (self.root / "job-summary").unlink(missing_ok=True)
                done, _ = self.run_model()
                options = self.log("claude")[0]["arguments"]
                self.assertEqual(options[options.index("--model") + 1], model)
                self.assertIn(f"Model of the full review: {model}\n", done.stdout)
                self.assertIn(f"`{model}`", (self.root / "job-summary").read_text())
                self.assertEqual({c["arguments"][c["arguments"].index("--model") + 1]
                                  for c in self.log("claude")[1:]}, {"small"})

    def test_a_run_without_a_comment_uses_the_default_model(self):
        for event in ({}, {"comment": None}, "not JSON"):
            with self.subTest(event=event):
                self.set_event(event)
                (self.root / "claude.log").unlink(missing_ok=True)
                self.run_model()
                options = self.log("claude")[0]["arguments"]
                self.assertEqual(options[options.index("--model") + 1], "big")

    def test_names_the_rules_that_exist(self):
        (self.workspace / "rules" / "REVIEW.md").write_text("rules")
        self.run_model()
        prompt = self.log("claude")[0]["arguments"][1]
        self.assertTrue(prompt.startswith("/code-review medium --include-nits --include-pre-existing diff.patch\n"))
        self.assertIn("`rules/REVIEW.md`", prompt)
        self.assertNotIn("CLAUDE.md", prompt)

    def test_names_the_shared_files_that_are_missing(self):
        _, result = self.run_model()
        self.assertEqual(result["missing"], "")
        self.assertNotIn("is not complete", self.log("claude")[0]["arguments"][1])
        (self.workspace / "missing.txt").write_text("The review cannot see `v4`.\n")
        _, result = self.run_model()
        self.assertEqual(result["missing"], "The review cannot see `v4`.")
        self.assertTrue(self.log("claude")[3]["arguments"][1].endswith("The review cannot see `v4`."))

    def test_fails_without_the_key(self):
        del self.env["ANTHROPIC_API_KEY"]
        self.assert_incomplete("The secret ANTHROPIC_API_KEY is empty.")
        self.assertEqual(self.log("claude"), [])

    def test_a_reply_without_a_json_block_is_not_complete(self):
        self.replies["/code-review"] = reply("I found no faults.")
        _, result = self.assert_incomplete("no valid JSON block")
        self.assertEqual(len(self.log("claude")), 1)
        self.assertEqual(result["findings"], [])

    def test_a_malformed_finding_is_not_complete(self):
        for bad in ({"findings": []}, [1], [finding(severity="huge")], [finding(summary="")], [finding(file=None)]):
            with self.subTest(bad=bad):
                self.replies["/code-review"] = reply(block(bad))
                self.assert_incomplete("no valid JSON block")

    def test_broken_json_is_not_complete(self):
        self.replies["/code-review"] = reply('```json\n[{"file": \n```')
        self.assert_incomplete("no valid JSON block")

    def test_an_empty_list_is_a_clean_review(self):
        self.replies["/code-review"] = reply(block([]))
        done, result = self.run_model()
        self.assertEqual((done.returncode, result["findings"]), (0, []))

    def test_a_limit_is_not_complete(self):
        self.replies["/code-review"] = reply(None, subtype="error_max_turns", is_error=True)
        self.assert_incomplete("error_max_turns")

    def test_names_an_api_error(self):
        answer = reply("Credit balance is too low", is_error=True, terminal_reason="api_error")
        self.replies["/code-review"] = answer
        self.assert_incomplete("Credit balance is too low")

    def test_a_crash_is_not_complete(self):
        self.replies["/code-review"] = "no JSON"
        self.assert_incomplete("no result")

    def test_keeps_the_findings_when_the_summary_fails(self):
        for text in ("No callout.", "> [!NOTE]\n>\n> A summary with no risk level."):
            with self.subTest(text=text):
                self.replies["Write the summary"] = reply(text)
                _, result = self.assert_incomplete("The summary call gave no")
                self.assertEqual(len(result["findings"]), 1)

    def test_keeps_only_the_callout_of_the_summary(self):
        self.replies["Write the summary"] = reply(f"Here it is:\n\n{CALLOUT}\n\nAnything else?")
        self.assertEqual(self.run_model()[1]["summary"], CALLOUT)

    def test_discards_output_with_a_credential(self):
        escaped = TOKEN.replace("g", "\\u0067", 1)
        raw = block([finding(summary="SECRET")])
        cases = {
            "token": raw.replace("SECRET", TOKEN),
            "escaped token": raw.replace("SECRET", escaped),
            "the key itself": raw.replace("SECRET", "key-for-the-test"),
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.replies["/code-review"] = reply(text)
                done, result = self.assert_incomplete("credential pattern")
                self.assertEqual((result["findings"], result["summary"]), ([], ""))
                for secret in (TOKEN, "key-for-the-test"):
                    self.assertNotIn(secret, done.stdout + done.stderr + json.dumps(result))

    def test_discards_a_summary_with_a_credential(self):
        self.replies["Write the summary"] = reply(f"{CALLOUT} {TOKEN}")
        _, result = self.assert_incomplete("credential pattern")
        self.assertEqual(result["findings"], [])

    def test_prints_no_model_text(self):
        self.replies["/code-review"] = reply("::set-output name=x::y and some model text")
        done, _ = self.run_model()
        self.assertNotIn("model text", done.stdout + done.stderr)

    def test_changes_paths_and_marks_lines_outside_the_diff(self):
        found = [
            finding(file="head/main.txt"),
            finding(file=f"{self.workspace}/head/main.txt"),
            finding(line=40),
            finding(line=None),
            finding(file="other.txt", line=1),
        ]
        self.replies["/code-review"] = reply(block(found))
        findings = self.run_model()[1]["findings"]
        self.assertEqual([f["file"] for f in findings], ["main.txt"] * 4 + ["other.txt"])
        self.assertEqual([f["in_diff"] for f in findings], [True, True, False, False, False])
        self.assertEqual({f["changed_file"] for f in findings}, {"main.txt"})

    def test_names_the_changed_file_that_gets_the_comment(self):
        """Only a file of the diff can get a comment, so the script checks the reply of the model."""
        more = "".join(f"diff --git a/{name} b/{name}\nold mode 100644\nnew mode 100755\n" for name in ("b.txt", "c.txt"))
        (self.workspace / "diff.patch").write_text(PATCH + more)
        cases = {
            "the file itself": ({"file": "c.txt", "line": 9, "changed_file": "b.txt"}, "c.txt"),
            "the cause": ({"file": "other.txt", "changed_file": "head/b.txt"}, "b.txt"),
            "no cause": ({"file": "other.txt"}, "main.txt"),
            "a cause that the PR does not change": ({"file": "other.txt", "changed_file": "../x"}, "main.txt"),
            "a wrong type": ({"file": "other.txt", "changed_file": ["b.txt"]}, "main.txt"),
        }
        self.replies["/code-review"] = reply(block([finding(**changes) for changes, _ in cases.values()]))
        found = self.run_model()[1]["findings"]
        self.assertEqual([f["changed_file"] for f in found], [expected for _, expected in cases.values()])
        (self.workspace / "diff.patch").write_text("")
        self.assertEqual(self.run_model()[1]["findings"][0]["changed_file"], None)

    def test_the_summary_call_gets_no_older_bug(self):
        """It writes the PR body, which must not have the text of one."""
        for private in (False, True):
            with self.subTest(private=private):
                self.set_event({"repository": {"private": private}})
                older = finding(severity="pre_existing", summary="An old bug.")
                self.replies["/code-review"] = reply(block([older, finding()]))
                _, result = self.run_model()
                self.assertEqual(len(result["findings"]), 2)
                (row,) = json.loads((self.workspace / "findings.json").read_text())
                self.assertEqual((row["number"], row["summary"]), (1, "The new line is wrong."))

    def test_a_carriage_return_does_not_end_a_line(self):
        patch = PATCH.replace("+1,2 @@\n one\n", "+1,3 @@\n one\n+10%\r20%\r30%\n")
        (self.workspace / "diff.patch").write_bytes(patch.encode())
        self.replies["/code-review"] = reply(block([finding(line=3), finding(line=4)]))
        self.assertEqual([f["in_diff"] for f in self.run_model()[1]["findings"]], [True, False])

    def test_drops_a_finding_that_repeats_a_thread(self):
        self.write_threads([{"id": "PRRT_1", "path": "main.txt", "line": 1, "body": "Old fault."}])
        self.replies["/code-review"] = reply(block([finding(), finding(summary="Another fault.")]))
        self.replies["Find the new"] = reply(block([1]))
        done, result = self.run_model()
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual([f["summary"] for f in result["findings"]], ["Another fault."])
        self.assertNotIn("PRRT_1", (self.workspace / "earlier.json").read_text())
        rated = json.loads((self.workspace / "findings.json").read_text())
        self.assertEqual([f["summary"] for f in rated], ["The new line is wrong.", "Another fault."])

    def test_holds_the_findings_when_the_check_for_repeats_fails(self):
        self.write_threads([{"id": "PRRT_1", "path": "main.txt", "line": 1, "body": "Old fault."}])
        for text in ("None.", block([2]), block([True]), block({"1": 1})):
            with self.subTest(text=text):
                self.replies["Find the new"] = reply(text)
                _, result = self.assert_incomplete("The repeats call gave")
                self.assertEqual((len(result["findings"]), result["hold"]), (1, True))

    def test_names_the_repaired_threads(self):
        threads = [{"id": f"PRRT_{n}", "path": "main.txt", "line": n, "body": "Fault."} for n in (1, 2)]
        self.write_threads(threads)
        self.replies["Find the review comments"] = reply(block([2]))
        done, ids = self.run_model("threads")
        self.assertEqual((done.returncode, ids), (0, ["PRRT_2"]))

    def test_a_failed_thread_check_resolves_nothing(self):
        self.write_threads([{"id": "PRRT_1", "path": "main.txt", "line": 1, "body": "Fault."}])
        self.replies["Find the review comments"] = reply("All are repaired.")
        done, ids = self.run_model("threads")
        self.assertEqual((done.returncode, ids), (1, []))

    def test_summarizes_a_push_with_the_open_threads(self):
        self.write_threads([{"id": "PRRT_1", "path": "main.txt", "line": 1, "body": "Fault."}])
        done, result = self.run_model("summary")
        self.assertEqual((done.returncode, result), (0, {"summary": CALLOUT}))
        (call,) = self.log("claude")
        prompt, options = call["arguments"][1], call["arguments"]
        self.assertIn("Do not write what a review found", prompt)
        self.assertEqual(options[options.index("--model") + 1], "small")
        self.assertEqual(options[options.index("--tools") + 1], "Read,Grep,Glob")
        known = json.loads((self.workspace / "findings.json").read_text())
        self.assertEqual(known, [{"number": 1, "path": "main.txt", "line": 1, "body": "Fault."}])

    def test_summarizes_a_push_after_the_thread_check(self):
        self.write_threads([{"id": "PRRT_1", "path": "main.txt", "line": 1, "body": "Fault."}])
        self.replies["Find the review comments"] = reply("No block.")
        self.assertEqual(self.run_model("threads")[0].returncode, 1)
        self.assertEqual(self.run_model("summary")[0].returncode, 0)

    def test_a_failed_summary_of_a_push_gives_the_reason(self):
        for text, reason in (
            ("No callout.", "gave no summary"),
            (f"{CALLOUT} {TOKEN}", "credential pattern"),
            (f"{CALLOUT} key-for-the-test", "credential pattern"),
        ):
            with self.subTest(reason):
                self.replies["Write the summary"] = reply(text)
                done, result = self.run_model("summary")
                self.assertEqual((done.returncode, result), (1, {"summary": ""}))
                self.assertIn("::error::", done.stdout)
                self.assertIn(reason, done.stdout)
                self.assertNotIn(TOKEN, done.stdout + done.stderr)
        del self.env["ANTHROPIC_API_KEY"]
        self.assertIn("The secret ANTHROPIC_API_KEY is empty.", self.run_model("summary")[0].stdout)

    def test_describes_a_pr_that_no_review_reads(self):
        done, result = self.run_model("description")
        self.assertEqual((done.returncode, result), (0, {"summary": CALLOUT}))
        (call,) = self.log("claude")
        self.assertIn("No review reads this pull request", call["arguments"][1])
        self.assertEqual(json.loads((self.workspace / "findings.json").read_text()), [])


class OlderSecurityTest(ModelScriptTest):
    """A security fault that is older than the PR goes only to the file for alerts.py in a public repository."""

    def setUp(self):
        super().setUp()
        self.fault = finding(severity="pre_existing", summary="An old fault.")
        self.secret = finding(severity="pre_existing", summary="HIDDEN-1", failure_scenario="HIDDEN-2", security=True)
        self.added = finding(summary="The PR adds it.", security=True)

    def review(self, *findings, missed=()):
        self.replies["/code-review"] = reply(block(list(findings)))
        self.replies["Find the older faults"] = reply(block(list(missed)))
        return self.run_model()

    def summaries(self, result):
        return [f["summary"] for f in result["findings"]]

    def private(self):
        return [f["summary"] for f in json.loads((self.root / "private.json").read_text())]

    def assert_hidden(self, done, result):
        """Looks also at the workspace, because the later calls can read it."""
        seen = [done.stdout, done.stderr, json.dumps(result)]
        seen += [path.read_text() for path in self.workspace.rglob("*") if path.is_file()]
        seen += [json.dumps(self.log("claude")), json.dumps(self.outputs()), (self.root / "job-summary").read_text()]
        self.assertNotIn("HIDDEN", "".join(seen))

    def test_splits_off_a_marked_fault_and_keeps_the_others(self):
        done, result = self.review(self.secret, self.fault, self.added)
        self.assertEqual(self.summaries(result), ["An old fault.", "The PR adds it."])
        self.assertEqual((done.returncode, result["complete"], result["missing"]), (0, True, ""))
        self.assertEqual([f["security"] for f in result["findings"]], [False, True])
        self.assertEqual(self.private(), ["HIDDEN-1"])
        self.assert_hidden(done, result)

    def test_a_fault_without_a_valid_mark_is_a_security_fault(self):
        for mark in (None, "false", 0):
            with self.subTest(mark=mark):
                done, result = self.review(self.secret | {"security": mark})
                self.assertEqual((result["findings"], self.private()), ([], ["HIDDEN-1"]))
                self.assert_hidden(done, result)
        by_category = self.secret | {"security": False, "category": "security"}
        self.assertEqual(self.review(by_category)[1]["findings"], [])
        del self.secret["security"]
        self.assertEqual(self.review(self.secret)[1]["findings"], [])

    def test_splits_off_a_fault_that_the_check_finds(self):
        done, result = self.review(self.added, self.fault, self.secret | {"security": False}, missed=[2])
        self.assertEqual(self.summaries(result), ["The PR adds it.", "An old fault."])
        self.assertEqual(self.private(), ["HIDDEN-1"])
        self.assertFalse(json.loads((self.root / "private.json").read_text())[0]["unclear"])
        self.assert_hidden(done, result)

    def test_the_check_gets_only_the_older_faults_without_a_mark(self):
        script = self.root / "bin" / "claude"
        script.write_text(script.read_text().replace("prompt = sys.argv[2]", """prompt = sys.argv[2]
if prompt.startswith("Find the older faults"):
    (root / "older.json").write_text(pathlib.Path("older.json").read_text())"""))
        self.review(self.added, self.secret, self.fault)
        (row,) = json.loads((self.root / "older.json").read_text())
        self.assertEqual((row["number"], row["summary"]), (1, "An old fault."))
        self.assertFalse((self.workspace / "older.json").exists())

    def test_a_failed_check_makes_each_older_fault_private(self):
        unmarked = self.secret | {"security": False}
        (self.workspace / "missing.txt").write_text("The review cannot see `v4`.\n")
        failures = {
            "no block": reply("HIDDEN"),
            "a wrong number": reply(block([3])),
            "a limit": reply(None, subtype="error_max_turns", is_error=True),
            "an API error": reply("HIDDEN", is_error=True, terminal_reason="api_error"),
            "a crash": "HIDDEN",
        }
        for name, answer in failures.items():
            with self.subTest(name):
                self.replies["/code-review"] = reply(block([unmarked, unmarked, self.secret, self.added]))
                self.replies["Find the older faults"] = answer
                done, result = self.assert_incomplete(UNCHECKED)
                self.assertEqual(self.summaries(result), ["The PR adds it."])
                self.assertEqual(self.private(), ["HIDDEN-1", "HIDDEN-1", "HIDDEN-1"])
                private = json.loads((self.root / "private.json").read_text())
                self.assertEqual([f["unclear"] for f in private], [True, True, False])
                self.assertEqual((result["hold"], result["missing"]), (False, "The review cannot see `v4`."))
                self.assert_hidden(done, result)

    def test_the_summary_of_a_public_repository_does_not_say_that_there_is_no_fault(self):
        text = "Do not write that the review found no fault."
        for found in ([], [self.secret], [self.added]):
            self.review(*found)
            self.assertIn(text, self.log("claude")[-1]["arguments"][1])
        self.set_event({"repository": {"private": True}})
        self.review()
        self.assertNotIn(text, self.log("claude")[-1]["arguments"][1])

    def test_the_output_does_not_show_a_private_fault(self):
        """The cost of the call can differ with the number of faults."""
        for check in (reply(block([])), reply("No block.")):
            outputs = set()
            for n, found in enumerate(([], [self.secret], [self.secret] * 3, [self.secret | {"security": False}])):
                with self.subTest(n):
                    self.replies["/code-review"] = reply(block(found))
                    self.replies["Find the older faults"] = check | {"total_cost_usd": n + 1, "duration_ms": n * 9000}
                    if len(found) == 1 and not found[0]["security"] and "[]" in check["result"]:
                        self.replies["Find the older faults"]["result"] = block([1])
                    done, result = self.run_model()
                    outputs.add((done.returncode, done.stdout, done.stderr, json.dumps(result)))
            self.assertEqual(len(outputs), 1)

    def test_hides_the_fault_when_a_later_call_fails(self):
        self.write_threads([{"id": "PRRT_1", "path": "main.txt", "line": 1, "body": "Old fault."}])
        self.replies["Find the new"] = reply("No block.")
        done, result = self.review(self.secret, self.fault)
        self.assertEqual((self.summaries(result), result["hold"]), (["An old fault."], True))
        self.assertEqual(self.private(), ["HIDDEN-1"])
        self.assert_hidden(done, result)
        self.write_threads([])
        self.replies["Write the summary"] = reply("No callout.")
        done, result = self.review(self.secret, self.fault)
        self.assertEqual((self.summaries(result), result["complete"]), (["An old fault."], False))
        self.assertEqual(self.private(), ["HIDDEN-1"])
        self.assert_hidden(done, result)

    def test_hides_a_credential_in_a_private_fault(self):
        for secret in (TOKEN, "key-for-the-test"):
            with self.subTest(secret):
                fault = self.secret | {"summary": f"HIDDEN {secret}", "failure_scenario": secret, "file": secret}
                done, result = self.review(fault, self.fault)
                self.assertEqual((done.returncode, self.summaries(result)), (0, ["An old fault."]))
                self.assertEqual(self.private(), ["HIDDEN [credential]"])
                self.assertNotIn(secret, (self.root / "private.json").read_text())
                self.assert_hidden(done, result)

    def test_a_review_without_a_result_has_an_empty_private_file(self):
        self.replies["/code-review"] = reply("HIDDEN")
        done, result = self.assert_incomplete("no valid JSON block")
        self.assertEqual(self.private(), [])
        self.assert_hidden(done, result)

    def test_a_private_repository_keeps_each_fault(self):
        self.set_event({"repository": {"private": True}})
        _, result = self.review(self.secret, self.fault)
        self.assertEqual((self.summaries(result), self.private()), (["HIDDEN-1", "An old fault."], []))
        self.assertEqual(len(self.log("claude")), 2)

    def test_an_unknown_repository_is_public(self):
        for event in ({"repository": {"private": False}}, {"repository": {"private": "true"}}, {"repository": {}},
                      {"repository": None}, {}, [], "{"):
            with self.subTest(event=event):
                self.set_event(event)
                self.assertEqual(self.review(self.secret)[1]["findings"], [])
        self.env["GITHUB_EVENT_PATH"] = str(self.root / "none.json")
        self.assertEqual(self.review(self.secret)[1]["findings"], [])


if __name__ == "__main__":
    unittest.main()
