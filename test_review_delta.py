"""Two local brief snapshots, with optional parent evidence from the snapshot producer."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pr_checks as cli
from test_brief import REF, response, reviews
from test_checks import SHA, URL, invoke, job


NEW = "c" * 40


def brief(head=SHA, checks=True, **meta):
    page = response(job(), head=head, meta=meta, state="SUCCESS" if checks else None)
    with patch.object(cli, "graphql", return_value=page):
        return invoke("brief", REF)[1]


def new_commit():
    return brief(), dict(brief(NEW), head_commit={"oid": NEW, "parents": [SHA]})


def possible_rebase():
    return brief(), dict(brief(NEW), head_commit={"oid": NEW, "parents": ["d" * 40]})


def old_green_only():
    return brief(), brief(NEW, checks=False)


class ReviewDeltaTests(unittest.TestCase):
    def compare(self, first, second, text=False):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / name for name in ("before.json", "after.json")]
            for path, data in zip(paths, (first, second)):
                path.write_text(json.dumps(data), encoding="utf-8")
            args = ["review-delta", *map(str, paths)]
            with patch.object(cli, "graphql", side_effect=AssertionError("network")), \
                    patch.object(cli.subprocess, "run", side_effect=AssertionError("subprocess")):
                if not text:
                    return invoke(*args)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = cli.main(args)
                return code, output.getvalue()

    def test_direct_parent_links_only_the_supplied_pair(self):
        code, data = self.compare(*new_commit())
        self.assertEqual(code, 2)
        self.assertEqual(data["baseline"]["head"], SHA)
        self.assertEqual(data["current"]["head"], NEW)
        self.assertEqual(data["compare_url"], f"https://github.com/example/widgets/compare/{SHA}...{NEW}")
        self.assertEqual(data["current"]["review"], "APPROVED")
        self.assertIn("Review", data["recommendation"])
        _, text = self.compare(*new_commit(), text=True)
        self.assertIn("Approval commit unknown", text)
        self.assertNotIn("safe to merge", text.lower())

    def test_unverified_history_never_guesses_a_rebase_or_uses_a_supplied_url(self):
        first, second = possible_rebase()
        for proof in (None, second["head_commit"], {"oid": SHA, "parents": [SHA]},
                      {"oid": NEW, "parents": [SHA, "d" * 40]}):
            current = dict(second, head_commit=proof, compare_url="https://example.org/SECRET")
            code, text = self.compare(first, current, text=True)
            self.assertEqual(code, 2)
            self.assertIn(URL, text)
            self.assertIn("ancestry unknown", text)
            self.assertNotIn("rebase", text.lower())
            self.assertNotIn("/compare/", text)
            self.assertNotIn("SECRET", text)

    def test_only_old_checks_passed(self):
        before, after = old_green_only()
        code, data = self.compare(before, after)
        self.assertEqual(code, 2)
        self.assertEqual(data["baseline"]["ci"], "PASS")
        self.assertEqual(data["current"]["ci"], "UNKNOWN")
        _, text = self.compare(before, after, text=True)
        self.assertIn("Current CI   UNKNOWN", text)
        self.assertIn("no checks reported", text)
        self.assertIn(URL, text)

    def test_base_and_target_change_without_a_new_head(self):
        before = brief()
        after = dict(before, base="release", base_sha="e" * 40, target_sha="f" * 40)
        code, text = self.compare(before, after, text=True)
        self.assertEqual(code, 2)
        self.assertIn("main", text)
        self.assertIn("release", text)
        self.assertIn("eeeeeee", text)
        self.assertIn("fffffff", text)
        self.assertNotIn("/compare/", text)

    def test_change_request_commit_is_independent_of_baseline(self):
        other = "d" * 40
        current = brief(NEW, reviewDecision="CHANGES_REQUESTED", latestReviews=reviews(other))
        _, text = self.compare(brief(), current, text=True)
        self.assertIn("CHANGES_REQUESTED", text)
        self.assertIn(other, text)
        self.assertNotIn("Approval commit", text)

    def test_partial_snapshot_holds_comparison(self):
        before, after = new_commit()
        after.update(unresolved_threads=None, unresolved_thread_ids=None, outdated_thread_ids=None)
        code, data = self.compare(before, after)
        self.assertEqual(code, 2)
        self.assertIsNone(data["compare_url"])
        self.assertIn("incomplete review threads", str(data["limits"]))
        self.assertEqual(data["url"], URL)

    def test_same_head_uses_current_review_and_ci(self):
        original = brief()
        self.assertEqual(self.compare(original, original)[0], 0)
        code, data = self.compare(original, brief(checks=False, reviewDecision=None))
        self.assertEqual(code, 2)
        self.assertIsNone(data["current"]["review"])
        self.assertIsNone(data["compare_url"])

    def test_plain_briefs_and_stdin_cannot_establish_parentage(self):
        old, new = brief(), brief(NEW)
        with tempfile.TemporaryDirectory() as folder:
            first = Path(folder) / "baseline.json"
            first.write_text(json.dumps(old), encoding="utf-8")
            stream = io.TextIOWrapper(io.BytesIO(json.dumps(new).encode()))
            with stream, patch.object(cli.sys, "stdin", stream):
                code, data = invoke("review-delta", str(first), "-")
        self.assertEqual(code, 2)
        self.assertTrue(data["limited"])
        self.assertIn("ancestry unknown", data["limits"]["after"])
        self.assertIsNone(data["compare_url"])
        self.assertIn("Files changed", data["recommendation"])

    def test_partial_tip_and_retargeting_prevent_a_narrow_comparison(self):
        before, after = new_commit()
        for current in (dict(after, target_sha=None), dict(after, base="release"),
                        dict(after, target_sha="d" * 40)):
            code, data = self.compare(before, current)
            self.assertEqual(code, 2)
            self.assertIsNone(data["compare_url"])
            self.assertIn("Files changed", data["recommendation"])

    def test_unknown_target_is_not_an_unchanged_base(self):
        before, after = new_commit()
        _, data = self.compare(before, dict(after, target_sha=None))
        self.assertIsNone(data["base_changed"])
        self.assertIn("target tip unknown", data["limits"]["after"])

    def test_conflict_advice_follows_the_current_snapshot(self):
        clean = brief(baseRefName="release")
        conflict = brief(baseRefName="release", mergeable="CONFLICTING", mergeStateStatus="DIRTY")
        for before, expected in ((conflict, 0), (clean, 2)):
            with self.subTest(exit_code=expected):
                code, data = self.compare(before, conflict)
                self.assertEqual(code, expected)
                self.assertEqual(data["recommendation"],
                                 "Resolve conflicts with release before resuming review.")
        for before, expected in ((conflict, 2), (clean, 0)):
            code, data = self.compare(before, clean)
            self.assertEqual(code, expected)
            self.assertIn("PR conversation", data["recommendation"])

    def test_conflict_advice_preserves_ci_verdict(self):
        meta = dict(mergeable="CONFLICTING", mergeStateStatus="DIRTY")
        for check, rollup, verdict in ((job("lint", "FAILURE"), "FAILURE", "FAIL"),
                                       (job("lint", None, status="IN_PROGRESS"), "PENDING", "WAIT")):
            with self.subTest(ci=verdict):
                page = response(check, meta=meta, state=rollup)
                with patch.object(cli, "graphql", return_value=page):
                    current = invoke("brief", REF)[1]
                code, data = self.compare(current, current)
                self.assertEqual(code, 0)
                self.assertEqual(data["current"]["ci"], verdict)
                self.assertIn("Resolve conflicts with main", data["recommendation"])

    def test_conflict_does_not_override_review_scope_or_final_state(self):
        conflict = brief(mergeable="CONFLICTING", mergeStateStatus="DIRTY")
        moved = dict(conflict, head=NEW)
        code, data = self.compare(conflict, moved)
        self.assertEqual(code, 2)
        self.assertIn("Files changed", data["recommendation"])
        self.assertIsNone(data["compare_url"])
        _, data = self.compare(conflict, dict(conflict, partial=["checks"]))
        self.assertIn("Verify the incomplete signals", data["recommendation"])
        direct = dict(moved, head_commit={"oid": NEW, "parents": [SHA]})
        _, data = self.compare(conflict, direct)
        self.assertIn("new commit", data["recommendation"])
        self.assertIsNotNone(data["compare_url"])
        for state in ("CLOSED", "MERGED"):
            final = dict(conflict, state=state, actions=[state])
            code, data = self.compare(final, final)
            self.assertEqual(code, 0)
            self.assertIn("final disposition", data["recommendation"])

    def test_inconsistent_green_cannot_be_reported(self):
        before, after = old_green_only()
        code, error = self.compare(before, dict(after, ci="PASS"))
        self.assertEqual((code, error["error"]), (1, "INVALID_REPORT"))

    def test_replaced_thread_is_visible_even_when_the_count_is_equal(self):
        old = dict(brief(), unresolved_threads=1, unresolved_thread_ids=["private-old"])
        new = dict(old, unresolved_thread_ids=["private-new"])
        code, data = self.compare(old, new)
        self.assertEqual(code, 2)
        self.assertEqual(data.get("threads"), {"added": 1, "removed": 1})
        _, text = self.compare(old, new, text=True)
        self.assertIn("unresolved threads +1 / -1", text)
        self.assertNotIn("private-", text + json.dumps(data))

    def test_outdated_thread_on_unchanged_head(self):
        old = dict(brief(), unresolved_threads=1, unresolved_thread_ids=["private-thread"])
        new = dict(old, outdated_thread_ids=["private-thread"])
        _, text = self.compare(old, new, text=True)
        self.assertIn("1 open thread became outdated", text)
        self.assertNotIn("private-thread", text)

    def test_unchanged_conflict_is_visible_once_with_passing_checks(self):
        current = brief(mergeable="CONFLICTING", mergeStateStatus="DIRTY")
        code, text = self.compare(current, current, text=True)
        self.assertEqual(code, 0)
        self.assertEqual(text.count("Merge        Conflict at capture"), 1)
        self.assertNotIn("Changed", text)

    def test_either_conflict_signal_is_enough(self):
        for meta in (dict(mergeable="CONFLICTING", mergeStateStatus="UNKNOWN"),
                     dict(mergeable="UNKNOWN", mergeStateStatus="DIRTY")):
            with self.subTest(meta=meta):
                current = brief(**meta)
                _, text = self.compare(current, current, text=True)
                self.assertIn("Merge        Conflict at capture", text)

    def test_conflict_transitions_need_no_extra_status_line(self):
        clean = brief()
        conflict = brief(mergeable="CONFLICTING", mergeStateStatus="DIRTY")
        for before, after, transition in ((clean, conflict, "mergeable → conflicting"),
                                          (conflict, clean, "conflicting → mergeable")):
            with self.subTest(transition=transition):
                code, text = self.compare(before, after, text=True)
                self.assertEqual(code, 2)
                self.assertIn(transition, text)
                self.assertNotIn("Conflict at capture", text)

    def test_merge_block_is_visible_without_guessing_a_cause(self):
        old = brief()
        new = dict(old, merge_state="BLOCKED", actions=["MERGE_BLOCKED"])
        code, text = self.compare(old, new, text=True)
        self.assertEqual(code, 2)
        self.assertIn("merge CLEAN → BLOCKED", text)
        self.assertIn("merge requirements", text)
        self.assertEqual(self.compare(old, new)[1]["current"].get("merge_state"), "BLOCKED")

    def test_unreadable_input_names_only_its_side(self):
        """#20: a read or parse failure says whether `before` or `after` failed, nothing more."""
        marker = "PRIVATE-MARKER-7f3c"
        good = brief()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        good_path, bad_path = (str(Path(tmp.name) / n) for n in ("good.json", "bad.json"))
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
                        code = cli.main((["--json"] if as_json else []) + ['review-delta', *args])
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

    def test_contradictory_ci_signals_are_rejected_on_either_side(self):
        good = brief()
        for bad in (dict(good, first_failure="SECRET"), dict(good, ci="FAIL"),
                    dict(good, ci="WAIT"), dict(good, rollup="FAILURE")):
            for pair in ((good, bad), (bad, good)):
                with self.subTest(pair=pair):
                    code, data = self.compare(*pair)
                    self.assertEqual((code, data.get("error")), (1, "INVALID_REPORT"))
                    self.assertNotIn("SECRET", json.dumps(data))

    def test_disappearing_workflow_is_not_reported_as_a_success(self):
        current = brief()
        run = dict(url="https://github.com/example/widgets/actions/runs/23", attempt=1)
        old = dict(current, workflow_actions=[run], actions=["CHECK_WORKFLOW"])
        code, text = self.compare(old, current, text=True)
        self.assertEqual(code, 2)
        self.assertIn("Earlier workflow action no longer observed", text)
        self.assertNotIn("workflow passed", text.lower())

    def test_workflow_change_names_new_attempts_or_different_runs(self):
        current = brief()

        def waiting(*pairs):
            runs = [dict(url=f"https://github.com/example/widgets/actions/runs/{uid}", attempt=n)
                    for uid, n in pairs]
            return dict(current, workflow_actions=runs, actions=["CHECK_WORKFLOW"])

        generic = "workflow runs or attempts"
        cases = [
            ("repeated ID, new attempt", [(23, 1)], [(23, 2)], "new workflow attempt"),
            ("two retried runs", [(23, 1), (24, 1)], [(23, 2), (24, 3)], "new workflow attempts"),
            ("replacement ID", [(23, 1)], [(31, 1)], "different workflow run now requires action"),
            ("different run at attempt 2", [(23, 1)], [(31, 2)],
             "different workflow run now requires action"),
            ("several different runs", [(23, 1)], [(31, 1), (32, 1)],
             "different workflow runs now require action"),
            ("retried and different mixed", [(23, 1)], [(23, 2), (31, 1)], generic),
            ("one run dropped", [(23, 1), (24, 1)], [(23, 1)], generic),
            ("lower attempt", [(23, 2)], [(23, 1)], generic),
        ]
        for name, before, after, wording in cases:
            with self.subTest(name):
                old, new = waiting(*before), waiting(*after)
                code, text = self.compare(old, new, text=True)
                self.assertEqual(code, 2)
                changed = next(line for line in text.splitlines() if line.startswith("Changed"))
                self.assertIn(wording, changed)
                if wording != generic:
                    self.assertNotIn(generic, changed)
                self.assertNotIn("actions/runs", text)
                for uid, _ in before + after:
                    self.assertNotIn(str(uid), changed)
                # The JSON contract is untouched: same keys, no run IDs, same exit code.
                json_code, data = self.compare(old, new)
                self.assertEqual(json_code, code)
                self.assertEqual(data["changed_fields"], ["workflow_actions"])
                for side in ("baseline", "current"):
                    self.assertNotIn("workflow_actions", data[side])
                    self.assertIs(data[side]["workflow_action_required"], True)
                self.assertNotIn("actions/runs", json.dumps(data))
                self.assertNotIn("attempt", json.dumps(data))

    def test_missing_workflow_evidence_keeps_the_generic_wording(self):
        self.assertIsNone(cli.workflow_change(dict(brief(), workflow_actions=None), brief()))

    def test_rollup_change_visible_with_unchanged_failure_count(self):
        def failed_report(state):
            status = dict(__typename="StatusContext", id="s1", context="coverage",
                          state=state, targetUrl=None)
            with patch.object(cli, "graphql", return_value=response(status, state=state)):
                return invoke("brief", REF)[1]

        before, after = failed_report("ERROR"), failed_report("FAILURE")
        code, report = self.compare(before, after)
        self.assertEqual((code, report["changed_fields"]), (2, ["rollup"]))
        code, text = self.compare(before, after, text=True)
        self.assertEqual(code, 2)
        self.assertIn("Earlier CI   FAIL · 0/1 passed · rollup ERROR", text)
        self.assertIn("Current CI   FAIL · 0/1 passed · rollup FAILURE", text)
        self.assertNotIn("rollup", self.compare(after, after, text=True)[1])

    def test_failing_rollup_can_have_no_failed_jobs(self):
        good = brief()
        failed = dict(good, ci="FAIL", rollup="FAILURE", actions=["CHECK_FAILURE"])
        code, text = self.compare(good, failed, text=True)
        self.assertEqual(code, 2)
        self.assertIn("rollup FAILURE", text)

    def test_unknown_merge_signals_limit_review_even_with_a_direct_parent(self):
        for meta in (dict(mergeable="UNKNOWN"), dict(mergeStateStatus="UNKNOWN")):
            with self.subTest(meta=meta):
                old = brief(**meta)
                _, text = self.compare(old, old, text=True)
                self.assertNotIn("Conflict at capture", text)
                code, report = self.compare(old, old)
                self.assertEqual(code, 2)
                self.assertTrue(report["limited"])
                self.assertIn("unknown", str(report["limits"]["before"]))
                self.assertIn("Verify the incomplete signals", report["recommendation"])
                current = dict(brief(NEW, **meta), head_commit={"oid": NEW, "parents": [SHA]})
                _, report = self.compare(brief(), current)
                self.assertTrue(report["limited"])
                self.assertIsNone(report["compare_url"])
                self.assertIn("Files changed", report["recommendation"])

    def test_second_failure_visible_when_passed_and_total_are_unchanged(self):
        def failed_report(second):
            data = response(job("a", "FAILURE", "1"), second, state="FAILURE")
            with patch.object(cli, "graphql", return_value=data):
                return invoke("brief", REF)[1]

        before = failed_report(job("b", None, "2", status="IN_PROGRESS"))
        after = failed_report(job("b", "FAILURE", "2"))
        code, text = self.compare(before, after, text=True)
        self.assertEqual(code, 2)
        self.assertIn("fail 1 → 2", text)
        self.assertIn("wait 1 → 0", text)
        self.assertNotIn("Changed      ", self.compare(after, after, text=True)[1])

    def test_demo_brief_has_workflow_evidence_and_a_conflict(self):
        status, sample = invoke("brief", "--demo")
        self.assertEqual(status, 2)
        code, data = self.compare(sample, sample)
        self.assertEqual(code, 0)
        self.assertFalse(data["limited"])
        self.assertIn("Resolve conflicts with main", data["recommendation"])
        for side in ("baseline", "current"):
            self.assertIs(data[side]["workflow_action_required"], False)

        missing = dict(sample)
        del missing["workflow_actions"]
        code, data = self.compare(missing, missing)
        self.assertEqual(code, 2)
        for side in ("before", "after"):
            self.assertIn("workflow evidence unavailable", data["limits"][side])

    def test_queue_and_inbox_demos_have_no_pending_workflow_actions(self):
        queue = cli.demo_queue(4)
        inbox = cli.inbox_report(4, demo=True)
        for items in (queue["items"], [item for group in inbox["groups"].values() for item in group]):
            self.assertEqual(len(items), 4)
            for item in items:
                self.assertEqual(item["workflow_actions"], [])

    def test_demo_matches_documented_example(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["review-delta", "--demo"]), 2)
        self.assertIn(output.getvalue(), Path(__file__).with_name("USAGE.md").read_text(encoding="utf-8"))
        self.assertIn("[DEMO]", output.getvalue())
        self.assertLessEqual(len(output.getvalue().splitlines()), 12)

    def test_reject_unrelated_inputs(self):
        before, after = new_commit()
        for url in (URL[:-1] + "8", URL.replace("example", "elsewhere")):
            code, error = self.compare(before, dict(after, url=url))
            self.assertEqual((code, error["error"]), (1, "INCOMPATIBLE_REPORTS"))
        queue = cli.demo_queue(1)
        self.assertEqual(self.compare(queue, queue)[0], 1)
        self.assertEqual(self.compare(before, dict(after, head="bad"))[0], 1)
        self.assertEqual(invoke("review-delta", "-", "-")[0], 1)
