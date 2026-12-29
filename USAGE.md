# Command reference

## PR summary

Pass a GitHub pull request URL or a quoted `owner/repo#number` reference. A PR link copied from a conversation comment, ending in `#issuecomment-ID`, also works; only the PR number is read. The `brief` subcommand is optional.

```sh
./oss-triage-checks 'litestar-org/polyfactory#945' --json
./oss-triage-checks brief --demo
```

The CLI returns its own JSON object. A PR summary includes `url`, `head`, `base`, `base_sha`, `target_sha`, `state`, `draft`, `mergeable`, `merge_state`, `review`, `review_requests`, `change_request_commits`, `workflow_actions`, `unresolved_threads`, `unresolved_thread_ids`, `unresolved_thread_urls`, `outdated_thread_ids`, `ci`, `counts`, `skipped`, `neutral`, `rollup`, `first_failure`, `demo` and an ordered `actions` list. The first failure follows the sorted report, giving non-cancelled failures priority. Skip and neutral counts are subsets of `counts.UNKNOWN`. Avoid double-counting them.

`base_sha` keeps the PR's `baseRefOid`. The current branch tip comes from `baseRef.target.oid` in `target_sha`. A missing base ref returns a null target. Use the live tip for a current branch comparison. Neither value alone establishes a merge base, commit count or conflict.

| Action | What to check |
| --- | --- |
| `RESOLVE_CONFLICT` | GitHub detected a conflict with the base branch. |
| `CHECK_FAILURE` / `WAIT_CI` / `VERIFY_CI` | Inspect a failed, running or inconclusive check. |
| `CHECK_WORKFLOW` | Ask a maintainer to inspect an action-required workflow on this head. GitHub reported zero jobs for that suite. |
| `VERIFY_WORKFLOWS` | Checks are visible but workflow coverage is incomplete. Inspect the runs on GitHub. |
| `DRAFT` | The PR is still a draft. |
| `ADDRESS_CHANGES` | Check the requested changes against the current head. |
| `GET_REVIEW` / `REVIEW_REQUESTED` | A review is required. The second value means a request is already outstanding. |
| `CHECK_THREADS` | Read unresolved review discussions. These may include outdated lines. |
| `VERIFY_THREADS` | The thread list is partial. The unresolved count is null. |
| `MERGE_BLOCKED` | GitHub reported a block. Inspect the merge box for the reason. |
| `CHECK_BASE` | The PR branch is behind its base. Check project policy before updating it. |
| `VERIFY_BASE` | The live target ref is missing for an open PR. Verify the branch before comparing. |
| `VERIFY_REVIEWS` / `VERIFY_CONFLICTS` / `VERIFY_MERGE_STATE` | Recheck inconclusive review, conflict or merge information. |
| `CLOSED` / `MERGED` | Stop following up on this PR. |

A null review decision can occur when reviews are optional. A pending review request does not prove anyone has started reviewing. An unresolved thread does not identify the cause of a block.

### Failed and cancelled jobs

In `brief` and `repo`, `counts.FAIL` still includes cancellations. Subtract `cancelled` to get the other failures, including timeouts. For example, with four unsuccessful jobs and three cancellations, the terminal shows `1 failed, 3 cancelled`. The CI verdict and exit code stay the same.

`first_failure` gives the full job name. The terminal shortens long names and keeps the matrix suffix beside a link. `first_failure_url` comes from that exact CheckRun. It accepts GitHub Actions job links and legacy GitHub check links in the PR repository. A workflow overview, a classic status, a link with a query string or an absent job yields `null`. The CLI never substitutes another job's URL. If all failures are cancellations, the link can point to a cancelled job.

### Review threads

The summary reads up to 100 review threads, requesting each thread’s ID, resolution flag and first visible comment URL. Each page of checks must agree on the head, base, rollup, count and summarized review and merge signals. GitHub may change between requests. See the [GitHub PR field definitions](https://docs.github.com/en/graphql/reference/pulls) and [exit codes](README.md#use-it-in-a-script).

`unresolved_thread_ids` lists the opaque GitHub IDs of unresolved threads in sorted order. An empty list means none were open. A partial list makes both the count and IDs null. If the set or its verified links change between pages of checks, the summary stops with `INCOMPLETE`. No review text is requested.

In both PR summaries and repository scans, `unresolved_thread_urls` maps unresolved thread IDs to comment links on the same PR. Only links ending in `#discussion_r` followed by a positive integer are included. A thread can have an ID but no visible link. An empty object means no links were available. A partial thread list makes the map null.

In `brief` and `repo`, `outdated_thread_ids` is the sorted subset of open threads that GitHub marks as outdated. A partial thread list makes this field null. A change in outdated status across check pages stops the summary. Outdated threads still count as unresolved. The terminal prefers a link on a current line and labels a fallback link to an outdated one. Check the newer code before acting on that feedback. The saved-report diff tracks changes in this status for threads that remain open.

The terminal shows one available link in thread ID order. Use JSON to find all the links. Offline diffs compare thread membership and omit the URLs. An older report without links remains comparable.

### When the reviewer saw a different commit

On an open PR with `CHANGES_REQUESTED`, check what changed since the review before editing. For example, if the PR is at `aaaaaaa` and the report names `bbbbbbb`, compare those revisions and read the feedback on GitHub. A new commit alone cannot tell you which comments it addresses. Even zero unresolved threads can coexist with a change request.

In `brief`, a change request comes before inconclusive CI. Conflicts, a missing target branch, a workflow requiring action and failed or pending checks keep their priority. A request for review is a separate signal.

The summary and repository scan read up to ten latest reviews in the existing query, using only the state and commit ID. In JSON, `change_request_commits` contains the distinct sorted commit IDs of visible change requests. It is empty when there is no active change decision on an open PR. Under `CHANGES_REQUESTED`, a partial page, missing commit or lack of matching reviews yields `null`. The request stays visible. The offline diff marks coverage as limited when the relevant IDs are unavailable, including in earlier summaries.

### When no checks appear

For each open PR, the summary and repository scan inspect up to ten check suites on the head commit in the same GraphQL read. For each workflow, the highest visible pull request run number and attempt take precedence. A completed `pull_request` run with `ACTION_REQUIRED` and zero check runs adds a link. The CLI does not infer why GitHub requested action or whether anyone should approve a run.

For example, the docs check passed but the test workflow needs action before any jobs start. The summary shows `1/1 passed` and `CHECK_WORKFLOW` together and exits 2. The queue points to the run. The CI-only `pr` command still measures just the reported checks and rollup.

When checks are visible, a run needs a direct match to this PR to trigger `CHECK_WORKFLOW`. A newer attempt without a PR link can still suppress an older alert. If no checks appear, the CLI also shows runs without a direct PR link because GitHub can omit that association for forks. Verify the target if several PRs share the commit. A run linked only to another PR is excluded.

If the suite list is incomplete or the association is ambiguous, the CLI withholds the link. With visible checks, the summary reports `VERIFY_WORKFLOWS` and exits 2. The queue flags `workflows` in `partial`.

The JSON field `workflow_actions` lists the matching runs as objects with `url` and `attempt`. Text shows the first link and the count of any others. An empty list means there is no recommendation. A null value means the evidence is incomplete. CI with no rollup stays `UNKNOWN` and the summary exits 2. In the queue, a run that needs attention takes priority over finishing a draft. Review feedback remains actionable alongside the run.

The brief, queue and inbox demos use `"workflow_actions": []`. Save two copies of `brief --demo --json` as `before.json` and `after.json`. Then `review-delta before.json after.json` exits 0 because the snapshots are unchanged and have no coverage limits. The sample PR still has a merge conflict, so the brief itself exits 2.

Two outcomes can look similar at a glance, so treat them differently (`test_empty_panel_and_unavailable_evidence_are_distinct` in `test_workflows.py` verifies both with synthetic PRs):

| Case | What the report shows | Next step |
| --- | --- | --- |
| Workflow information is available and no workflow needs action | `workflow_actions` is `[]` and `workflows` is not listed in `partial`. | Continue the other review checks. |
| Workflow information is unavailable | `repo` exits 2 with `"partial": ["workflows"]`, and `review-delta` sets `"limited": true`. | Verify the workflow status on GitHub before deciding; do not interpret missing evidence as a clean result. |

After someone acts, use the CI-only command to verify the **current** head and the jobs expected by that project. For example, these two projects used different job names in the December 13, 2026 snapshot. Replace the example PR and SHA with the ones you want to check. Review the current matrix before reusing these requirements.

```sh
./oss-triage pr 'akhenry/openmct-yamcs#563' --sha 6e8268cafa194558a0de18c5f46415d48831b045 --expect-prefix 'build (' 1 --require lint
./oss-triage pr 'litestar-org/polyfactory#952' --sha 7c86f53ab07e4392ea10baeb600f1d9013641dea --expect-prefix 'test (3.9,' 3 --require test_success
```

## When the MCP beta is busy

The beta accepts public GitHub pull requests only. Use `https://oss-triage-mcp-pilot.onrender.com/mcp` in a Streamable HTTP MCP client. In a web browser, open the [inspector](https://larryhu0217.github.io/LarryHu0217/oss-triage/) and paste the same PR URL.

Each network gets one PR inspection per minute and three per rolling hour. People on the same Wi-Fi or VPN may share that limit. All networks also share a service-wide allowance.

| What you see | What to do next |
| --- | --- |
| HTTP `429` with `Retry-After` | The value is in seconds. With `Retry-After: 60`, wait at least one minute before trying MCP again, or use the inspector now. |
| The tool returns `RATE_LIMITED` | GitHub has temporarily limited the service’s anonymous requests. There’s no countdown. Try the same PR with your existing GitHub CLI login instead of retrying automatically. |

For a local check, run this from the extracted source directory, replacing the example URL with your PR link.

```sh
./oss-triage 'https://github.com/LarryHu0217/oss-triage/pull/78'
```

The inspector and live CLI checks also depend on GitHub. If GitHub is unavailable, [try the offline demo](README.md#try-it-offline). It uses a fictional PR and cannot tell you the current state of your PR.

## Your pull requests across repositories

Use `inbox` when you have open pull requests in several projects and want to decide which to revisit first.

```sh
./oss-triage inbox --demo
./oss-triage inbox
./oss-triage inbox --limit 20 --json
```

The demo is offline. Live mode reads the open PRs **authored by your current GitHub CLI account**, including accessible private repositories. It excludes requests for you to review someone else's code.

**Before sharing an inbox**

Run `./oss-triage doctor --demo --json` to see the offline format. Its
`endpoint` is `offline` and `auth` is `not_required`. It cannot confirm
which account will run a live scan.

With screen sharing off, run `./oss-triage doctor --json`. Check that `login` matches
your intended account (for example, `octo-reviewer`), `endpoint` is
`github.com` and `authenticated` is `true`.
Stop before running `inbox` if the check fails or the account or host differs.
Review the inbox privately and redact the login, private repository names,
PR titles, links and job labels before sharing.

The inbox scans the 50 most recently updated PRs by default. Set `--limit` from 1 to 100. The limit applies before grouping, so older PRs may need attention too. Each PR appears once. Read the evidence under the suggested step for other signals, including review threads, failed jobs and workflows that need attention. When a PR's base branch has moved since GitHub recorded it, its status line ends with the same `base <old> · <branch> now <new>` hint as the repository view.

| Group in JSON | Where to start |
| --- | --- |
| `author` | Resolve conflicts, check feedback, request a review or inspect base updates. |
| `investigate` | Inspect failures or incomplete signals. Skipped jobs alone cannot establish a failure. |
| `maintainer` | Check a workflow or repository merge rules. A suggestion does not establish who has permission. |
| `waiting` | Follow checks in progress or a review already requested. |
| `draft` | Finish drafts. A workflow needing attention can take priority over draft status. |

For example, an open PR with passing checks and a conflict appears under **Your turn**. A different repository's PR with the same number and a pending review can appear under **Waiting for review or CI**.

The CLI reads up to eight PRs per page and rechecks the account, ordered PR identities, update times, heads and bases before reporting. A change invalidates the scan. These checks cannot freeze CI or reviews. The per-PR coverage limits below apply. The inbox skips annotations and cross-project failure grouping. Use `repo` for shared failures in one project.

JSON includes `viewer`, `demo`, `total`, `scanned`, `truncated` and `groups`. Each group is an array in scan order. Entries include the repository, PR URL, full head, summary signals, title, linked issues, partial coverage and suggested next actor and step. Keep private results local. Use `repo` or `brief` for saved reports you want to compare with `diff`.

Exit 2 means an action, incomplete coverage or a limited scan. Exit 1 means no usable report. Exit 0 means no action was detected in a complete scan, including an empty inbox, which prints `No open authored PRs found for @<login>.` under the header. Always confirm merge requirements on GitHub.

## Repository scan

```sh
./oss-triage repo --demo
./oss-triage repo litestar-org/polyfactory --limit 50 --json
```

Use `OWNER/REPO` or `--demo`. The scan walks the newest open PRs by creation time, eight per page. `--limit` accepts 1–100 and defaults to 50. The result has `repository`, `demo`, `total`, `scanned`, `truncated`, `annotations_partial`, CI `counts` by PR, `items`, `shared_issues` and `shared_failures`. A truncated scan covers only the reported prefix. A second read checks the open total, ordered numbers, heads, base revisions and live targets. A changed queue yields an error without items. CI and reviews can still change during a scan.

- Each item includes the PR summary plus `number`, `title`, `issues`, `failures`, `partial`, `next_actor` and `next_step`. The suggested actor is the author, reviewer, maintainer, an investigator or CI. No role is assigned. A conflict, draft or open review thread can take priority over a shared failure. See `actions` for all detected signals.
- Each PR covers up to 100 checks, 100 review threads and ten closing issue references. Look for `checks`, `threads`, `issues`, `reviews` or `workflows` in `partial`. The `reviews` flag marks incomplete change request evidence. The `workflows` flag marks incomplete workflow evidence. A partial set of successful checks never returns PASS. Use the single PR command to page through up to 1,000 checks.
- `shared_issues` groups distinct PRs that GitHub links to the same issue for closure. A mention in prose can be missed. Compare implementations before treating them as duplicates.
- `failures` lists CheckRuns with the FAILURE conclusion. Counts also include cancelled jobs, timeouts and classic statuses. For grouping, the CLI compares up to three annotations on each of the first 100 distinct failed runs in batches of 20. Missing run nodes or results beyond those limits set `annotations_partial`. Exact matching failure messages after trimming yield a group with a safe `label`, PR numbers and one job example per PR. Plain process exit codes are ignored. Confirm the cause using the linked jobs. An empty group list does not rule out shared causes.

For example, the demo includes `{"url":"https://github.com/example/widgets/issues/5","prs":[10,8]}` in `shared_issues`. A limit of one leaves that list empty.

Exit 2 indicates an action or partial coverage. Exit 0 includes an empty queue. Exit 1 indicates invalid input, a failed read or inconsistent data. For example, `./oss-triage repo owner --json` returns `{"error":"INVALID_REPO","message":"Use OWNER/REPO."}` without a live call.

## Review Delta

Use `./oss-triage review-delta before.json after.json` with two saved `brief --json` snapshots of the same PR, in that order. Choose the snapshot you saved at review time first. The command reads local data only. It accepts `-` for one input and `--json` for a structured report.

Try this fictional example without GitHub access.

```sh
./oss-triage review-delta --demo
```

Expected output (exit 2)

```text
[DEMO] Review Delta · https://github.com/example/widgets/pull/7
Baseline     1111111111111111111111111111111111111111
Current      3333333333333333333333333333333333333333
Base         main @2222222 (tip 2222222)
Scope        Snapshot lists the baseline as the sole parent
Earlier CI   PASS · 4/4 passed
Current CI   PASS · 4/4 passed
Review       APPROVED at capture
             Approval commit unknown
Next         Review the new commit in the comparison below.
https://github.com/example/widgets/compare/1111111111111111111111111111111111111111...3333333333333333333333333333333333333333
```

- The first head is your chosen baseline. The report cannot establish when you reviewed it. GitHub's observed decision and each head's CI results are separate. A saved approval has no commit ID in a brief. Only explicit `change_request_commits` identify commits with change requests.
- The report shows changes in merge status and open review threads, including replacements that leave the count unchanged. When a workflow stops asking for action, its outcome is still unconfirmed. When a workflow still asks for action on both sides, the Changed line says "new workflow attempt" if only the attempt numbers of the same runs went up, and "different workflow run now requires action" if no run ID is shared (the briefs list only blocking runs, so that run may already have existed at the baseline); otherwise it keeps "workflow runs or attempts". This wording is terminal-only: run IDs, URLs, the JSON and exit codes are unchanged. A failing GitHub rollup can coexist with passing visible jobs.
- In JSON, `changed_fields` names the changed summary fields. `threads` and `thread_status` use the saved diff’s counts and omit raw thread IDs. A null `base_changed` means the target tip could not be compared.
- Ordinary briefs contain no ancestry. When the head changes, expect a link to the PR and a recommendation to review the full change. A different SHA alone cannot distinguish a new commit from rewritten history.
- The demo has extra evidence. An offline producer that already knows the current commit's parents may include `"head_commit": {"oid": "<current full SHA>", "parents": ["<baseline full SHA>"]}` in the second brief. Only an exact match with one parent, unchanged base and complete signals gives a comparison link. The CLI trusts the supplied metadata and never looks up commits, computes file changes or checks link availability.
- Exit 0 means no tracked change or coverage limit, 2 means changed or limited, and 1 means invalid or incompatible reports. No exit code certifies merge readiness.

### Try it with summaries that lack ancestry

Saved briefs normally have no parent evidence. This offline exercise shows the result in that case. Run it from the project root. It writes two fictional briefs for the same PR to a temporary directory, compares them and removes the directory. Only the head differs. No GitHub access or extra packages are needed.

```sh
python3 -B - <<'EOF'
import json, os, subprocess, sys, tempfile

pr = "https://github.com/example/widgets/pull/7"
earlier = {
    "url": pr, "demo": False, "state": "OPEN", "draft": False,
    "head": "1" * 40, "base": "main", "base_sha": "2" * 40, "target_sha": "2" * 40,
    "ci": "PASS", "rollup": "SUCCESS", "counts": {"PASS": 4, "FAIL": 0, "WAIT": 0, "UNKNOWN": 0},
    "cancelled": 0, "skipped": 0, "neutral": 0, "first_failure": None,
    "review": "APPROVED", "review_requests": 0, "change_request_commits": [],
    "unresolved_threads": 0, "unresolved_thread_ids": [], "outdated_thread_ids": [],
    "mergeable": "MERGEABLE", "merge_state": "CLEAN", "actions": [], "workflow_actions": [],
}
later = dict(earlier, head="3" * 40)  # no head_commit, so no parent evidence

with tempfile.TemporaryDirectory() as tmp:
    paths = [os.path.join(tmp, name) for name in ("before.json", "after.json")]
    for path, brief in zip(paths, (earlier, later)):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(brief, f)
    cli = [sys.executable, "-IB", "pr_checks.py", "review-delta", *paths]
    subprocess.run(cli)
    run = subprocess.run([*cli, "--json"], capture_output=True, text=True)

report = json.loads(run.stdout)
assert run.returncode == 2, run.returncode
assert "ancestry unknown" in report["limits"]["after"]
assert report["url"] == pr and report["compare_url"] is None
print("Checked: exit 2, ancestry unknown, PR link, no comparison link")
EOF
```

Expected output

```text
Review Delta · https://github.com/example/widgets/pull/7
Baseline     1111111111111111111111111111111111111111
Current      3333333333333333333333333333333333333333
Base         main @2222222 (tip 2222222)
Scope        Head changed · changed files unknown
Earlier CI   PASS · 4/4 passed
Current CI   PASS · 4/4 passed
Review       APPROVED at capture
             Approval commit unknown
Limited after · ancestry unknown
Next         Re-review the full Files changed tab on the PR against the current base.
Checked: exit 2, ancestry unknown, PR link, no comparison link
```

Compare this with the demo above. There, the second snapshot names the baseline as the sole parent, so you get a comparison link and can review only the new commit. Here, nothing links the two heads. The new head could add a commit, or it could come from a rebase or force-push that rewrote the reviewed code. The report links back to the PR and asks you to review the full change.

The earlier approval does not help. A brief saves GitHub's review decision for the PR, not the commit that was approved. Both briefs say `APPROVED`, but neither input can tie that approval to `1111111` or `3333333`.

## Compare two reports

For PR summaries and repository scans, `diff` compares cancellation counts when both inputs contain `cancelled`. It omits job links. Older reports still compare on their shared fields and can miss a failure changing to a cancellation.

For PR summaries and queues, `diff` compares `workflow_actions` as pairs of run ID and attempt number. Missing coverage, including older summaries without this evidence, limits the comparison. Older reports can contain an empty list whenever checks were visible, so a newly reported link can reflect better detection. A disappearing link alone cannot confirm a successful run.

Use `diff BEFORE AFTER` to compare saved CLI JSON. The first report is the baseline. The command never calls GitHub or writes a file. The shell redirection in this example creates the files. Choose unused names in a private directory. Saving a report can return 2 with useful JSON when a PR needs attention.

```sh
./oss-triage 'litestar-org/polyfactory#945' --json > before.json
# Run the second check later.
./oss-triage 'litestar-org/polyfactory#945' --json > after.json
./oss-triage diff before.json after.json
./oss-triage diff before.json after.json --json
```

One argument can be `-` for standard input. With two saved files, even a machine without `gh` can compare them. Try `./oss-triage diff --demo` for a built-in example.

| Inputs | What changes are reported |
| --- | --- |
| Two PR summaries | Head, base, branch tip, PR and draft state, CI verdict and counts, skipped and neutral totals, first failure, review decision, reviewed commits for change requests, request count, unresolved thread count, membership and outdated status, and GitHub merge signals |
| Two `repo` scans | Summary fields per PR plus closing issue references, failed CheckRun changes, partial fields and entries entering or leaving the scan |
| Two `pr` reports | Head, CI and rollup, counts, requested checks, expected groups and individual job results or IDs |

If either saved `pr` report claims `PASS`, `diff` checks that the rollup succeeded, at least one job was reported, every job passed and all requested checks and prefix counts were met. A contradictory `PASS` returns `INVALID_REPORT` and exit code 1, even when comparing a file with itself. When a saved report can't be read (missing, not a regular file, over 8 MiB, or not valid JSON), `diff` and `review-delta` return `INVALID_REPORT` and exit code 1 with a message that names only the side, `before` or `after`, never the path or contents. If both are unreadable, `before` is named.

Both reports must use the same command mode and repository, and the same PR for individual reports. Demo data is separate from live data. PR numbers, job types and exact job names identify rows. Titles, PR ordering, provider URLs, annotations, suggested roles and derived group labels are outside the comparison. A summary can miss a job swap when the counts and first failure stay the same. Save CI-only reports when job identity matters.

A changed job ID is a clue. Confirm reruns in GitHub Actions. In a repository scan only failed CheckRuns have individual IDs. A job missing from the failure list could be pending, cancelled or absent. In CI-only mode, duplicate names preserve the complete list of results. Human output shows up to eight changed job groups per PR and omits ID-only churn on a new head. JSON retains every tracked change.

When the set of unresolved threads changes, the PR's diff entry includes `threads` with `added` and `removed` counts. For example, `unresolved threads +1 / -1` means one thread entered the set and one left. Check GitHub for context. A thread could have reopened or become hidden. The comparison omits IDs and cannot detect new replies within an unchanged thread.

For threads open in both reports, `thread_status` appears when at least one thread changes between current and outdated. Its `became_outdated` and `became_current` counts can both be positive, even when the total number of outdated threads stays the same. Newly added and removed threads only count toward membership changes. Neither transition establishes that the reviewer accepted a fix.

Reports from before 0.11 with known open thread IDs but no `outdated_thread_ids` give limited coverage and exit 2. The comparison skips status changes for that PR and still compares membership. When present, the outdated IDs must be unique and belong to the open set. A partial thread list requires a null status list.

Older reports with a positive thread count and no IDs give limited coverage and exit 2. A zero count still identifies the empty set. If either set is unknown, the comparison omits `threads` and still shows any change in the reported count.

**Reading the result**

- Exit 0 means the tracked values are unchanged with no reported coverage limits. An unchanged PR may still be blocked.
- Exit 2 means at least one change or a limit in either report. Truncated scans, partial lists, incomplete annotations and unavailable thread counts are flagged. Version 0.3 summaries lack `target_sha`. The tool flags this gap and compares the other fields.
- Exit 1 means the reports are incompatible, invalid or unreadable. Each input must be a local UTF-8 JSON report up to 8 MiB. Error reports are rejected. The tool cannot authenticate saved data or verify when it was collected.

The JSON result contains `mode`, `repository`, `number` (null for a repository), `demo`, before and after counts, `limited`, `limits`, `unchanged` and `changes`. Each change has a PR number, URL, head and status. A `changed` item gives `fields` with before/after values and `jobs` with result lists, `ids_changed` and `results_reassigned`. The latter identifies different results across the same IDs when the totals stayed equal. For `entered_scan` and `left_scan`, the head comes from the side where that PR was visible. Visibility changes alone cannot establish that a PR was opened, closed or merged.

Keep inputs and output private when names, check labels or references are sensitive. The tool omits raw PR titles and job URLs from comparisons.

## CI-only mode

Verify one pull request's CI at a specific commit. Pass a GitHub PR link or use `owner/repo#number`. Each invocation reads one
snapshot and exits. There is no background watcher.

### Quick start

Run from this directory with Python 3.9 or newer. The demo works offline.

```sh
./oss-triage-checks --help
./oss-triage-checks --demo doctor
./oss-triage-checks --demo pr --require test_success
```

For live checks, use the GitHub CLI (`gh`) with an existing github.com login.
Use the full 40-character SHA for a strict pin. Short prefixes compare only
the supplied characters.

```sh
./oss-triage-checks doctor
./oss-triage-checks pr 'litestar-org/polyfactory#945' --sha 316d9957e957bd0681c091ff8743014acefdfcd6 \
  --require 'test (3.9, 1.10, 2)' --require 'test (3.9, 2.0, 1.4)' \
  --require 'test (3.9, 2.0, 2)' --require test_success
```

## Verify a group of jobs

When the question is "Did all three Python 3.9 jobs and test_success pass?",
you can specify the expected matrix size. Quote the prefix so the shell
preserves its spaces and punctuation.

```sh
./oss-triage-checks pr 'litestar-org/polyfactory#945' --sha 316d995 \
  --expect-prefix 'test (3.9,' 3 --require test_success
```

- `--require NAME` matches an exact, case-sensitive label. Repeat for multiple jobs.
- `--expect-prefix PREFIX COUNT` requires precisely that many matches with distinct
  names. A renamed variant may still match the prefix. For a fixed list use
  the exact labels instead. Repeated names remain separate rows. In text
  output a group that misses ends with `MISMATCH:` and says why, for example
  `4 matched, 4 distinct, 3 expected  MISMATCH: 1 more than expected`.
- By default you see all problems and the jobs you asked about. Use `--all`
  to discover successful jobs. Any failing check still affects the verdict.
- `--sha` accepts 7–40 hex characters. A mismatch stops the read with the actual
  head and no job verdict. Omit it to read the current head.

## Interpret the CI-only result

| Exit | Result | Meaning |
| --- | --- | --- |
| 0 | PASS | GitHub's rollup and every reported check succeeded. All requested names and counts matched. |
| 2 | FAIL | A failure, cancellation, timeout or other failed check needs attention. |
| 2 | WAIT | Checks are queued, pending or running. |
| 2 | UNKNOWN | Missing, skipped, neutral or unrecognized results, or a group mismatch, prevent confirmation. |
| 3 | HEAD_MOVED | The head differs from the supplied SHA. |
| 1 | Error | Invalid input, network or permission error, changing pages, or incomplete response. |

The `--demo pr` example includes a failure and deliberately exits 2. When multiple problems
coexist, the summary gives priority to FAIL, then WAIT, then UNKNOWN. Read
the individual rows and missing names too. A successful `doctor` or `query`
also exits 0.

The read covers GitHub's current head rollup, including check runs and classic
commit statuses. Pagination stops after ten pages of 100 contexts. Each page
must agree on PR URL, head, commit, count and rollup. Duplicate IDs and partial
responses abort the check. GitHub can change between requests. A snapshot
doesn't prove a rerun occurred, show the reason for an absent job, identify
branch protection rules, or establish merge readiness.

## Script output and privacy

```sh
./oss-triage-checks --json doctor
./oss-triage-checks --json query 'litestar-org/polyfactory#945'
./oss-triage-checks --json pr 'litestar-org/polyfactory#945' --require test_success
```

Each command emits one JSON object on stdout with `--json`. Handle nonzero
exit codes before consuming fields. `doctor` reports version, Python, mode,
auth source and viewer when available. `query` prints the fixed CI-only GraphQL query
and variables offline. `pr` includes `url`, `head`, `demo`, `rollup`, `decision`,
`counts`, `missing`, `groups` and all `jobs`. Each job has its ID, kind, label
(`name`), result, decision, user-requested flag (`required`) and optional link.
The flag only records what you requested. Errors carry `error` and `message`,
plus the expected and current heads on a mismatch.

For example, `./oss-triage 'owner/repo#0' --json` exits 1 without contacting GitHub.

```json
{"error": "INVALID_PR", "message": "Use a github.com pull request URL or OWNER/REPO#NUMBER."}
```

The only live calls are fixed GraphQL reads to github.com, with a 20-second
timeout per request. The tool inherits the GitHub CLI environment or saved
login. It never asks for a token, prints raw API errors, reads logs or follows
job links. Only recognized GitHub action URLs are shown. Output can still
contain private repository names, PR titles, issue links and job labels.

### Keep an actionable report under `set -e`

Capture the status immediately. A brief can return 2 with a usable report.
This offline example prints that report and propagates errors.

```sh
set -e
triage_rc=0
report=$(./oss-triage brief --demo --json) || triage_rc=$?
case "$triage_rc" in
  0|2) printf '%s\n' "$report" ;;
  *)   printf '%s\n' "$report" >&2
       exit "$triage_rc" ;;
esac
```

The demo returns 2. The script prints the JSON and exits 0. To test
the error path, replace `--demo` with
`'owner/repo#0'`. The CLI rejects the target offline and the script exits 1.

## Run anywhere

For a temporary setup, keep the launchers and `pr_checks.py` together and run
`export PATH="$PWD:$PATH"` from the extracted directory.

On macOS and Linux, `python3 -IB install.py` copies the CLI to
`~/.local/bin/oss-triage`. The command uses `python3` on your PATH. Add
`~/.local/bin` to PATH or call the command by its full path. For the older
`oss-triage-checks` name, use `make install-local`.

Both methods refuse to replace existing files or symlinks. To try a newer
version alongside yours, use `python3 -IB install.py --bin-dir "$HOME/triage-preview"`
and run `"$HOME/triage-preview/oss-triage" --version`. The destination must support
hard links. You can always run `python3 -IB pr_checks.py` from the extracted folder.
The demo and unit tests require only Python. Live queries also need `gh`.

```sh
python3 -B -m unittest discover -v
```
