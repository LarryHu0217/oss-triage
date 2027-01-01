"""Offline report comparisons. Inputs are saved JSON, never API calls."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pr_checks as cli
from test_brief import threads
from test_checks import SHA, URL, invoke, job
from test_queue import pull


class ChangeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths = [str(Path(tmp.name) / name) for name in ("first.json", "second.json")]
        self.network = patch.object(cli, "graphql", side_effect=AssertionError("must stay offline"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def compare(self, first, second):
        for path, value in zip(self.paths, (first, second)):
            Path(path).write_text(json.dumps(value), encoding="utf-8")
        return invoke("diff", *self.paths)

    def test_thread_links_stay_out_of_saved_report_comparisons(self):
        base = cli.demo_queue(4)
        item = base["items"][0]
        item.update(unresolved_threads=1, unresolved_thread_ids=["thread"],
                    actions=item["actions"] + ["CHECK_THREADS"])
        item.pop("unresolved_thread_urls", None)
        linked = dict(item, unresolved_thread_urls={"thread": item["url"] + "#discussion_r42"})
        newer = dict(base, items=[linked, *base["items"][1:]])
        code, result = self.compare(base, newer)
        self.assertEqual((code, result["changes"]), (0, []))
        newer["items"][0]["head"] = "b" * 40
        code, result = self.compare(base, newer)
        self.assertEqual(code, 2)
        self.assertNotIn("#discussion", json.dumps(result))

    def test_cancellation_replacing_a_failure_is_visible_without_job_links(self):
        first = cli.queue_item(pull(7, job("lint", "FAILURE"), state="FAILURE"))
        second = cli.queue_item(pull(7, job("lint", "CANCELLED"), state="FAILURE"))
        code, data = self.compare(first, second)
        self.assertEqual(code, 2)
        self.assertEqual(data["changes"][0]["fields"], {"cancelled": {"before": 0, "after": 1}})
        self.assertNotIn("/actions/runs/", json.dumps(data))
        self.assertEqual(self.compare(first, dict(first, first_failure_url=None))[0], 0)
        legacy = dict(first)
        del legacy["cancelled"], legacy["first_failure_url"]
        self.assertEqual(self.compare(legacy, first)[0], 0)
        for invalid in (-1, 2, True, None):
            with self.subTest(cancelled=invalid):
                self.assertEqual(self.compare(first, dict(second, cancelled=invalid))[0], 1)

    def test_repository_cannot_count_a_failed_check_as_cancelled_too(self):
        scan = cli.demo_queue(4)
        item = scan["items"][0]
        both = dict(scan, items=[dict(item, cancelled=1), *scan["items"][1:]])
        self.assertEqual(self.compare(scan, both)[0], 1)

    def test_demo_only_shows_the_two_changes(self):
        code, data = invoke("diff", "--demo")
        self.assertEqual(code, 2)
        self.assertTrue(data["demo"])
        self.assertEqual(data["unchanged"], 2)
        self.assertEqual({item["number"] for item in data["changes"]}, {10, 7})

    def test_same_head_review_and_conflict_changes(self):
        _, old = invoke("--demo")
        new = dict(old, review="APPROVED", review_requests=0, mergeable="MERGEABLE",
                   merge_state="CLEAN", actions=[])
        code, data = self.compare(old, new)
        self.assertEqual(code, 2)
        item, = data["changes"]
        self.assertEqual(item["number"], 7)
        self.assertEqual(item["fields"]["review"], {"before": "REVIEW_REQUIRED", "after": "APPROVED"})
        self.assertEqual(item["fields"]["review_requests"]["after"], 0)
        self.assertNotIn("head", item["fields"])
        self.assertNotIn("ci", item["fields"])

    def test_equal_summaries_with_existing_conflict_are_quiet(self):
        _, old = invoke("--demo")
        code, data = self.compare(old, old)
        self.assertEqual(code, 0)
        self.assertEqual(data["changes"], [])
        self.assertEqual(data["unchanged"], 1)

    def test_pull_changes_when_checks_change_but_head_does_not(self):
        _, old = invoke("--demo")
        new = dict(old, counts=dict(old["counts"], PASS=5))
        code, data = self.compare(old, new)
        self.assertEqual(code, 2)
        self.assertEqual(data["changes"][0]["fields"]["counts"]["after"]["PASS"], 5)

    def test_shas_that_share_a_prefix_are_distinct(self):
        _, old = invoke("--demo")
        new = dict(old, head="1" * 39 + "b")
        code, data = self.compare(old, new)
        self.assertEqual(code, 2)
        self.assertEqual(data["changes"][0]["fields"]["head"]["after"], new["head"])
        text = io.StringIO()
        with patch("sys.stdout", text):
            self.assertEqual(cli.main(["diff", *self.paths]), 2)
        self.assertIn(new["head"], text.getvalue())

    def test_queue_order_titles_and_raw_data_are_ignored(self):
        a, b = cli.demo_queue(4), cli.demo_queue(4)
        b["items"].reverse()
        b["items"][0]["title"] = "sensitive title"
        b["items"][0]["extra"] = "SECRET"
        code, data = self.compare(a, b)
        self.assertEqual(code, 0)
        self.assertEqual(data["unchanged"], 4)
        self.assertNotIn("SECRET", str(data))
        self.assertNotIn("title", str(data))

    def test_partial_scan_never_guesses_a_merge(self):
        a, b = cli.demo_queue(4), cli.demo_queue(3)
        code, data = self.compare(a, b)
        self.assertEqual(code, 2)
        self.assertTrue(data["limited"])
        change, = data["changes"]
        self.assertEqual((change["number"], change["status"]), (7, "left_scan"))
        self.assertNotIn("merged", str(data).lower())
        self.assertEqual(self.compare(b, a)[1]["changes"][0]["status"], "entered_scan")
        self.assertEqual(self.compare(b, b)[0], 2)

    def test_unknown_thread_count_never_turns_into_zero(self):
        _, a = invoke("--demo")
        b = dict(a, unresolved_threads=None, unresolved_thread_ids=None,
                 outdated_thread_ids=None, actions=a["actions"] + ["VERIFY_THREADS"])
        code, data = self.compare(a, b)
        self.assertEqual(code, 2)
        self.assertTrue(data["limited"])
        self.assertEqual(data["changes"][0]["fields"]["unresolved_threads"],
                         {"before": 0, "after": None})
        self.assertNotIn("threads", data["changes"][0])

    def test_outdated_change_with_same_head_and_same_open_thread(self):
        item = cli.queue_item(pull(7, job(), reviewThreads=threads(False)))
        item["unresolved_thread_ids"] = ["PRIVATE"]
        item["unresolved_thread_urls"] = {"PRIVATE": item["url"] + "#discussion_r42"}
        later = dict(item, outdated_thread_ids=["PRIVATE"])

        def queue(row):
            return cli.group_queue("example/widgets", 1, [row], {}, False)

        for a, b in [(item, later), (queue(item), queue(later))]:
            with self.subTest(queue="items" in a):
                code, data = self.compare(a, b)
                self.assertEqual((code, data["limited"], data["unchanged"]), (2, False, 0))
                change, = data["changes"]
                self.assertEqual(change["thread_status"], {"became_outdated": 1, "became_current": 0})
                self.assertNotIn("threads", change)
                self.assertEqual(change["fields"], {})
                text = io.StringIO()
                with patch("sys.stdout", text):
                    cli.render(data)
                self.assertIn("1 open thread became outdated", text.getvalue())
                for private in ("PRIVATE", "#discussion_r42"):
                    self.assertNotIn(private, json.dumps(data) + text.getvalue())
                reverse = self.compare(b, a)[1]["changes"][0]
                self.assertEqual(reverse["thread_status"], {"became_outdated": 0, "became_current": 1})
                self.assertIn("1 open thread became current", cli.describe_delta(reverse, data["mode"])[0])

    def test_only_retained_threads_can_change_status(self):
        before = cli.queue_item(pull(7, job(), reviewThreads=threads(False, False, False)))
        before["outdated_thread_ids"] = ["0", "1"]
        reordered = dict(before, outdated_thread_ids=["1", "0"])
        self.assertEqual(self.compare(before, reordered)[0], 0)
        after = dict(before, unresolved_thread_ids=["1", "2", "3"], outdated_thread_ids=["2", "3"])
        change, = self.compare(before, after)[1]["changes"]
        self.assertEqual(change["threads"], {"added": 1, "removed": 1})
        self.assertEqual(change["thread_status"], {"became_outdated": 1, "became_current": 1})
        after["outdated_thread_ids"] = ["1", "3"]
        self.assertNotIn("thread_status", self.compare(before, after)[1]["changes"][0])

    def test_missing_outdated_status_never_implies_current(self):
        before = cli.queue_item(pull(7, job(), reviewThreads=threads(False)))
        del before["outdated_thread_ids"]
        after = dict(before, outdated_thread_ids=["0"])
        for a, b, side in [(before, after, "before"), (after, before, "after")]:
            code, data = self.compare(a, b)
            self.assertEqual((code, data["changes"]), (2, []))
            self.assertEqual(data["limits"][side], ["outdated thread status unavailable"])
        empty = cli.queue_item(pull(7, job()))
        legacy = dict(empty)
        del legacy["outdated_thread_ids"]
        self.assertEqual(self.compare(legacy, empty)[0], 0)

    def test_outdated_status_needs_a_known_set_of_open_threads(self):
        item = cli.queue_item(pull(7, job(), reviewThreads=threads(False)))
        incomplete = dict(item)
        del incomplete["unresolved_thread_ids"]
        later = dict(item, outdated_thread_ids=["0"])
        code, data = self.compare(incomplete, later)
        self.assertEqual(code, 1)
        self.assertEqual(data["error"], "INVALID_REPORT")

    def test_invalid_outdated_subset_is_rejected(self):
        before = cli.queue_item(pull(7, job(), reviewThreads=threads(False, False)))
        for invalid in (["missing"], ["0", "0"], [1], [[]], "0", None):
            with self.subTest(invalid=invalid):
                code, data = self.compare(before, dict(before, outdated_thread_ids=invalid))
                self.assertEqual((code, data["error"]), (1, "INVALID_REPORT"))

    def test_thread_replacement_on_same_head_in_summary_and_repo(self):
        def reports(flags):
            item = cli.queue_item(pull(7, job(), reviewThreads=threads(*flags)))
            return item, cli.group_queue("example/widgets", 1, [item], {}, False)

        for a, b in zip(reports([True, False, False]), reports([False, True, False])):
            with self.subTest(queue="items" in a):
                code, data = self.compare(a, b)
                self.assertEqual(code, 2)
                self.assertFalse(data["limited"])
                change, = data["changes"]
                self.assertEqual(change["fields"], {})
                self.assertEqual(change["threads"], {"added": 1, "removed": 1})
                text = io.StringIO()
                with patch("sys.stdout", text):
                    cli.render(data)
                self.assertIn("unresolved threads +1 / -1", text.getvalue())
                self.assertNotIn("Check results changed", text.getvalue())

    def test_thread_diff_counts_membership_without_echoing_identifiers(self):
        _, base = invoke("--demo")
        a = dict(base, unresolved_threads=2, unresolved_thread_ids=["SECRET", "retained"])
        b = dict(base, unresolved_threads=3, unresolved_thread_ids=["new1", "new2", "retained"])
        self.assertEqual(self.compare(a, dict(a, unresolved_thread_ids=["retained", "SECRET"]))[0], 0)
        code, data = self.compare(a, b)
        self.assertEqual(code, 2)
        self.assertNotIn("SECRET", json.dumps(data))
        self.assertEqual(data["changes"][0]["threads"], {"added": 2, "removed": 1})
        self.assertEqual(data["changes"][0]["fields"]["unresolved_threads"], {"before": 2, "after": 3})

    def test_legacy_counts_limit_comparisons_only_when_ids_are_needed(self):
        _, base = invoke("--demo")
        old = dict(base)
        old.pop("unresolved_thread_ids", None)
        old.pop("outdated_thread_ids", None)
        self.assertEqual(self.compare(old, base)[0], 0)
        old["unresolved_threads"] = 1
        code, data = self.compare(old, dict(old, unresolved_thread_ids=["one"], outdated_thread_ids=[]))
        self.assertEqual(code, 2)
        self.assertEqual(data["changes"], [])
        self.assertEqual(data["limits"]["before"], ["unresolved thread IDs unavailable"])
        self.assertEqual(data["limits"]["after"], [])

    def test_legacy_empty_set_can_be_compared_to_a_full_page(self):
        _, old = invoke("--demo")
        old.pop("unresolved_thread_ids")
        full = dict(old, unresolved_threads=100, unresolved_thread_ids=[str(i) for i in range(100)])
        for a, b, added, removed in [(old, full, 100, 0), (full, old, 0, 100)]:
            code, data = self.compare(a, b)
            self.assertEqual(code, 2)
            self.assertFalse(data["limited"])
            self.assertEqual(data["changes"][0]["threads"], {"added": added, "removed": removed})

    def test_invalid_thread_lists_do_not_produce_a_verdict(self):
        _, base = invoke("--demo")
        for count, ids in [(1, []), (2, ["x", "x"]), (1, "x"), (1, [True]), (1, None),
                           (None, []), (1, ["bad\nvalue"]), (101, [str(i) for i in range(101)])]:
            with self.subTest(count=count, ids=ids):
                code, data = self.compare(base, dict(base, unresolved_threads=count, unresolved_thread_ids=ids))
                self.assertEqual(code, 1)
                self.assertEqual(data["error"], "INVALID_REPORT")

    def test_switching_to_an_older_report_does_not_invent_a_deleted_branch(self):
        _, a = invoke("--demo")
        b = dict(a)
        del b["target_sha"]  # 0.3 did not capture the live target.
        code, data = self.compare(a, b)
        self.assertEqual(code, 2)
        self.assertTrue(data["limited"])
        self.assertEqual(data["changes"], [])
        self.assertIn("target_sha", str(data["limits"]))

    def test_ci_job_replaced_on_same_head_is_visible(self):
        _, a = invoke("pr", "--demo")
        _, b = invoke("pr", "--demo")
        b["jobs"][0].update(id="new-id", url="https://example.invalid/SECRET")
        b["jobs"].reverse()
        code, data = self.compare(a, b)
        self.assertEqual(code, 2)
        job, = data["changes"][0]["jobs"]
        self.assertTrue(job["ids_changed"])
        self.assertEqual(job["before"], ["FAILURE"])
        self.assertEqual(job["after"], ["FAILURE"])
        self.assertNotIn("SECRET", str(data))

    def test_duplicate_job_names_keep_counts_and_results(self):
        _, a = invoke("pr", "--demo")
        _, b = invoke("pr", "--demo")
        for source in (a, b):
            source["jobs"][1]["name"] = source["jobs"][0]["name"]
        b["jobs"][1]["result"] = "TIMED_OUT"
        code, data = self.compare(a, b)
        self.assertEqual(code, 2)
        job, = data["changes"][0]["jobs"]
        self.assertEqual(job["before"], ["CANCELLED", "FAILURE"])
        self.assertEqual(job["after"], ["FAILURE", "TIMED_OUT"])

    def test_unreadable_input_names_only_its_side(self):
        """#20: a read or parse failure says whether `before` or `after` failed, nothing more."""
        marker = "PRIVATE-MARKER-7f3c"
        good = invoke("--demo")[1]
        good_path, bad_path = self.paths
        Path(good_path).write_text(json.dumps(good), encoding="utf-8")
        Path(bad_path).write_text('{"note": "' + marker + '", ', encoding="utf-8")
        cases = [((bad_path, good_path), "before", None),
                 ((good_path, bad_path), "after", None),
                 ((good_path, "-"), "after", '{"note": "' + marker + '"')]
        for args, side, piped in cases:
            for as_json in (True, False):
                with self.subTest(args=args, json=as_json):
                    stdin = io.TextIOWrapper(io.BytesIO((piped or "").encode()))
                    out = io.StringIO()
                    with patch("sys.stdin", stdin), contextlib.redirect_stdout(out):
                        code = cli.main((["--json"] if as_json else []) + ['diff', *args])
                    text = out.getvalue()
                    self.assertEqual(code, 1)
                    if as_json:
                        data = json.loads(text)
                        self.assertEqual(sorted(data), ["error", "message"])
                        self.assertEqual(data["error"], "INVALID_REPORT")
                        message = data["message"]
                    else:
                        self.assertTrue(text.startswith("INVALID_REPORT "))
                        message = text
                    self.assertIn(f"Could not read the {side} report.", message)
                    other = "after" if side == "before" else "before"
                    self.assertNotIn(f"the {other} report", message)
                    for secret in (marker, bad_path, good_path, "Expecting", "JSONDecodeError"):
                        self.assertNotIn(secret, text)

    def test_stdin_and_file_work_in_both_orders(self):
        _, a = invoke("--demo")
        Path(self.paths[0]).write_text(json.dumps(a), encoding="utf-8")
        for args in (("-", self.paths[0]), (self.paths[0], "-")):
            with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps(a).encode()))):
                self.assertEqual(invoke("diff", *args)[0], 0)
        for args in (("-", "-"), ("--demo", "bad.json"), (), ("--demo", *self.paths)):
            self.assertEqual(invoke("diff", *args)[0], 1)

    def test_different_identity_mode_or_sample_is_rejected(self):
        _, old = invoke("--demo")
        for other in (dict(old, demo=False), dict(old, url=old["url"][:-1] + "8"),
                      dict(old, url=old["url"].replace("widgets", "other")),
                      cli.demo_queue(4), invoke("pr", "--demo")[1]):
            code, data = self.compare(old, other)
            self.assertEqual(code, 1)
            self.assertEqual(data["error"], "INCOMPATIBLE_REPORTS")

    def test_invalid_inputs_are_quiet_and_safe(self):
        _, old = invoke("--demo")
        for malformed in ({}, {"error": "SECRET"}, [], dict(old, base="SECRET\x1b[2J"),
                          dict(old, head="deadbeef"), dict(old, review_requests=True),
                          dict(old, counts=dict(old["counts"], PASS=-1)),
                          dict(old, url=old["url"]+"?token=SECRET")):
            code, data = self.compare(old, malformed)
            self.assertEqual(code, 1)
            self.assertEqual(data["error"], "INVALID_REPORT")
            self.assertNotIn("SECRET", str(data))
        code, data = invoke("diff", "missing-SECRET.json", self.paths[0])
        self.assertEqual(code, 1)
        self.assertNotIn("SECRET", str(data))

    def test_queue_duplicates_counts_and_cross_repo_rows_rejected(self):
        a = cli.demo_queue(4)
        for mutate in ("duplicate", "other", "count", "partial"):
            b = cli.demo_queue(4)
            if mutate == "duplicate":
                b["items"][1] = b["items"][0]
            elif mutate == "other":
                b["items"][0]["url"] = "https://github.com/example/other/pull/10"
            elif mutate == "count":
                b["scanned"] = 3
            else:
                b["truncated"] = True
            self.assertEqual(self.compare(a, b)[0], 1)

    def test_failed_job_replaced_in_queue_even_if_counts_stay_flat(self):
        a, b = cli.demo_queue(4), cli.demo_queue(4)
        b["items"][0]["failures"][0]["id"] = "new-check"
        code, data = self.compare(a, b)
        self.assertEqual(code, 2)
        change, = data["changes"]
        self.assertEqual(change["number"], 10)
        self.assertTrue(change["jobs"][0]["ids_changed"])

    def test_related_issue_changes_in_queue(self):
        a, b = cli.demo_queue(4), cli.demo_queue(4)
        b["items"][0]["issues"] = ["https://github.com/example/widgets/issues/88"]
        code, data = self.compare(a, b)
        self.assertEqual(code, 2)
        change, = data["changes"]
        self.assertEqual(change["fields"]["issues"]["after"], b["items"][0]["issues"])
        b["items"][0]["issues"] = ["https://example.invalid/SECRET"]
        code, data = self.compare(a, b)
        self.assertEqual(code, 1)
        self.assertNotIn("SECRET", str(data))

    def test_unchanged_summary_names_the_target(self):
        _, a = invoke("--demo")
        self.compare(a, a)
        text = io.StringIO()
        with patch("sys.stdout", text):
            self.assertEqual(cli.main(["diff", *self.paths]), 0)
        self.assertIn("example/widgets#7", text.getvalue())

    def test_empty_repository(self):
        empty = cli.group_queue("example/widgets", 0, [], {}, False)
        code, data = self.compare(empty, empty)
        self.assertEqual((code, data["unchanged"], data["limited"]), (0, 0, False))

    def test_partial_nested_results_warn_even_if_totals_match(self):
        a = cli.demo_queue(4)
        a["items"][1]["partial"] = ["issues"]
        a["annotations_partial"] = True
        code, data = self.compare(a, a)
        self.assertEqual(code, 2)
        self.assertTrue(data["limited"])
        self.assertEqual(data["changes"], [])
        self.assertIn("incomplete issues", data["limits"]["after"])

    def test_unavailable_target_is_unknown_in_either_direction(self):
        _, brief = invoke("--demo")
        known = brief["target_sha"]
        for before, after, expected in (
                (known, None, "target SHA 2222222 → unknown"),
                (None, known, "target SHA unknown → 2222222"),
                (known, "22222223" + "2" * 32, "target SHA 22222222 → 22222223")):
            with self.subTest(expected=expected):
                code, data = self.compare(dict(brief, target_sha=before), dict(brief, target_sha=after))
                self.assertEqual(code, 2)
                self.assertFalse(data["limited"])
                change, = data["changes"]
                self.assertEqual(change["fields"], {"target_sha": {"before": before, "after": after}})
                self.assertIn(expected, cli.describe_delta(change, data["mode"])[0])

    def test_changed_live_target_and_stable_pr_base(self):
        _, a = invoke("--demo")
        code, data = self.compare(a, dict(a, target_sha="e" * 40))
        self.assertEqual(code, 2)
        self.assertEqual(list(data["changes"][0]["fields"]), ["target_sha"])

    def test_check_status_context_does_not_hide_same_name_check_run(self):
        _, a = invoke("pr", "--demo")
        _, b = invoke("pr", "--demo")
        for report in (a, b):
            report["jobs"][1].update(kind="StatusContext", name=report["jobs"][0]["name"])
        b["jobs"][1]["id"] = "changed-id"
        code, data = self.compare(a, b)
        self.assertEqual(code, 2)
        job, = data["changes"][0]["jobs"]
        self.assertEqual(job["kind"], "StatusContext")
        self.assertTrue(job["ids_changed"])

    def test_false_pass_is_invalid_on_either_side_without_job_details(self):
        _, demo = invoke("pr", "--demo")
        self.assertEqual(self.compare(demo, demo)[0], 0)
        forged = dict(demo, decision="PASS")
        for before, after in ((forged, demo), (demo, forged), (forged, forged)):
            with self.subTest(before=before["decision"], after=after["decision"]):
                code, data = self.compare(before, after)
                self.assertEqual((code, data.get("error")), (1, "INVALID_REPORT"))
                for check in demo["jobs"]:
                    self.assertNotIn(check["name"], json.dumps(data))

    def test_pass_requires_successful_rollup_jobs_and_requirements(self):
        def report(*jobs, rollup="SUCCESS", required=(), groups=()):
            return cli.report((URL, SHA, rollup, jobs), set(required), False, groups)

        green = report(job(), required=["test_success"], groups=[("test", 1)])
        self.assertEqual(green["decision"], "PASS")
        self.assertEqual(self.compare(green, green)[0], 0)
        for reason, original in (
            ("rollup", report(job(), rollup="PENDING")),
            ("absent rollup", report(job(), rollup=None)),
            ("no jobs", report()),
            ("failed job", report(job(result="FAILURE"))),
            ("pending job", report(job(status="IN_PROGRESS"))),
            ("skipped job", report(job(result="SKIPPED"))),
            ("missing check", report(job(), required=["lint"])),
            ("wrong group size", report(job(), groups=[("test", 2)])),
            ("duplicate names", report(job(), job(uid="second"), groups=[("test", 2)])),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(self.compare(original, original)[0], 0)
                forged = dict(original, decision="PASS")
                code, data = self.compare(green, forged)
                self.assertEqual((code, data.get("error")), (1, "INVALID_REPORT"))

    def test_pass_checks_raw_results_and_legacy_groups(self):
        green = cli.report((URL, SHA, "SUCCESS", [job()]), set(), False, [("test", 1)])
        legacy = dict(green, groups=[dict(prefix="test", expected=1)])
        self.assertEqual(self.compare(legacy, legacy)[0], 0)
        for bad in (dict(green, jobs=[dict(green["jobs"][0], result="FAILURE")]),
                    dict(green, groups=[dict(prefix="test", expected=2)])):
            code, data = self.compare(bad, green)
            self.assertEqual((code, data.get("error")), (1, "INVALID_REPORT"))

    def test_inconsistent_counts_or_duplicate_job_ids_are_rejected(self):
        _, a = invoke("pr", "--demo")
        for attribute, value in (("id", a["jobs"][0]["id"]), ("decision", "PASS")):
            _, b = invoke("pr", "--demo")
            b["jobs"][1][attribute] = value
            self.assertEqual(self.compare(a, b)[0], 1)

    def test_report_files_are_read_only_and_bounded(self):
        a = cli.demo_queue(4)
        path = Path(self.paths[0])
        for raw in (b'{"head":1,"head":2}', b'\xff', b'{}', json.dumps(a).encode()):
            path.write_bytes(raw)
            with patch.object(cli, "MAX_REPORT_BYTES", 64):
                code, data = invoke("diff", str(path), str(path))
            self.assertEqual(code, 1)
            self.assertEqual(data["error"], "INVALID_REPORT")
            self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(invoke("diff", str(path.parent), str(path))[0], 1)

    def test_error_reports_and_ill_formed_summary_inputs_are_rejected(self):
        _, a = invoke("--demo")
        for b in (dict(a, error="HEAD_MOVED"), dict(a, actions="invalid"),
                  dict(a, demo="true"), dict(a, counts=dict(a["counts"], PASS=True)),
                  dict(a, head="1" * 41)):
            self.assertEqual(self.compare(a, b)[0], 1)

    def test_duplicate_names_swapping_results_are_not_silently_unchanged(self):
        _, a = invoke("pr", "--demo")
        _, b = invoke("pr", "--demo")
        for report in (a, b):
            report["jobs"][1]["name"] = report["jobs"][0]["name"]
        x, y = b["jobs"][:2]
        x["result"], y["result"] = y["result"], x["result"]
        code, data = self.compare(a, b)
        self.assertEqual(code, 2)
        job, = data["changes"][0]["jobs"]
        self.assertTrue(job["results_reassigned"])

    def test_changed_queue_head_does_not_turn_replacement_ids_into_failures(self):
        a, b = cli.demo_queue(4), cli.demo_queue(4)
        b["items"][0]["head"] = "0" * 40
        b["items"][0]["failures"][0]["id"] = "new-check"
        code, data = self.compare(a, b)
        self.assertEqual(code, 2)
        change, = data["changes"]
        self.assertTrue(change["jobs"][0]["ids_changed"])
        text = io.StringIO()
        with patch("sys.stdout", text):
            cli.render(data)
        self.assertIn("head aaaaaaa → 0000000", text.getvalue())
        self.assertNotIn("different IDs", text.getvalue())

    def test_job_display_is_bounded_without_truncating_json(self):
        _, a = invoke("pr", "--demo")
        _, b = invoke("pr", "--demo")
        passing = next(j for j in b["jobs"] if j["decision"] == "PASS")
        for i in range(12):
            b["jobs"].append(dict(passing, name=f"extra-{i}", id=f"id-{i}"))
        b["counts"]["PASS"] += 12
        code, data = self.compare(a, b)
        self.assertEqual(code, 2)
        self.assertEqual(len(data["changes"][0]["jobs"]), 12)
        text = io.StringIO()
        with patch("sys.stdout", text):
            cli.render(data)
        self.assertIn("4 more job changes", text.getvalue())
        self.assertEqual(text.getvalue().count("CheckRun extra-"), 8)

    def test_matrix_group_counts_match_actual_jobs_on_either_side(self):
        _, report = invoke("pr", "--demo", "--expect-prefix", "test", "3")
        group, = report["groups"]
        self.assertEqual((group["matched"], group["distinct"]), (4, 4))
        # Four real matches for a request of three is valid evidence.
        self.assertEqual(self.compare(report, report)[0], 0)
        legacy = dict(prefix="test", expected=3)
        for counts in ({}, {"matched": 4}, {"distinct": 4}):
            older = dict(report, groups=[dict(legacy, **counts)])
            self.assertEqual(self.compare(older, report)[0], 0)
        for counts in ({"matched": 77, "distinct": 77}, {"matched": 3}, {"distinct": 3},
                       {"matched": 4.0}, {"distinct": None}):
            bad = dict(report, groups=[dict(legacy, **counts)])
            for before, after in ((bad, report), (report, bad), (bad, bad)):
                with self.subTest(counts=counts, bad_before=before is bad, bad_after=after is bad):
                    code, data = self.compare(before, after)
                    self.assertEqual((code, data.get("error")), (1, "INVALID_REPORT"))

    def test_matrix_counts_include_duplicate_jobs_but_only_distinct_matching_names(self):
        _, report = invoke("pr", "--demo", "--expect-prefix", "test (", "3",
                           "--expect-prefix", "Test (", "1")
        first, second = report["jobs"][:2]
        second["name"] = first["name"]
        group, empty = report["groups"]
        group["distinct"] = 2
        self.assertEqual((group["matched"], empty["matched"], empty["distinct"]), (3, 0, 0))
        self.assertEqual(self.compare(report, report)[0], 0)
        for counts in ({"matched": 2}, {"distinct": 3}):
            bad = dict(report, groups=[dict(group, **counts), empty])
            self.assertEqual(self.compare(report, bad)[0], 1)
        bad = dict(report, groups=[group, dict(empty, matched=False)])
        self.assertEqual(self.compare(bad, report)[0], 1)

    def test_job_flags_and_expected_prefix_count_are_compared(self):
        _, a = invoke("pr", "--demo")
        _, b = invoke("pr", "--demo", "--expect-prefix", "test (3.9,", "3", "--require", "test_success")
        code, data = self.compare(a, b)
        self.assertEqual(code, 2)
        change, = data["changes"]
        self.assertEqual(change["fields"]["expected_groups"]["after"], [["test (3.9,", 3]])
        self.assertIn("test_success", change["fields"]["required"]["after"])


if __name__ == "__main__":
    unittest.main()
