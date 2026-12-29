# oss-triage

**Two PRs. Five minutes. Which one would you open first?**

[See how four contributors used the inspector](#decisions-on-real-pull-requests), including one who chose a quick rebase before investigating four failing checks.

Pick two public PRs in the same repo. Choose one first, then paste both links into the [inspector](https://larryhu0217.github.io/LarryHu0217/oss-triage/). No install needed. [Tell us in #77](https://github.com/LarryHu0217/oss-triage/issues/77) where you disagreed or what helped. One sentence is enough.

> My PRs were `___` and `___`. I picked `___`, the queue picked `___`, and I ended up starting with `___` because `___`.

**Only have one PR?** Note what you plan to do. Paste the URL of an open public PR into the [inspector](https://larryhu0217.github.io/LarryHu0217/oss-triage/) and select **Inspect**. Compare the first suggestion under **Next steps** with GitHub on the same commit.

Want to share? Under **What did you decide?**, select **Copy feedback template**, then paste it into a [comment on #1](https://github.com/LarryHu0217/oss-triage/issues/1) and fill in the blanks. Or write it yourself. What was your plan? What did the inspector suggest? What did you decide, and why? Include the public PR link if safe. Back another day with a different PR? Link your earlier report if you can.

**28 checks passed. Why is the PR stuck?** [Pick your next move](https://larryhu0217.github.io/LarryHu0217/oss-triage/challenge.html), then try your own public PR.

[Try the browser demo](https://larryhu0217.github.io/LarryHu0217/oss-triage/) · [Run the CLI offline](#try-it-offline) · [Use it on your next PR](#use-it-again) · [Help improve it](#help-improve-it)

[![Fictional demo queue. example/factories #81 has 28 passing checks and a merge conflict.](triage-queue.png)](https://larryhu0217.github.io/LarryHu0217/oss-triage/)

| Before · checks alone | After · open example/factories #81 in the demo |
| --- | --- |
| 28/28 passed. Should I rerun CI? | **Merge conflict.** The first step is **Resolve merge conflicts** with `main`. Rerunning CI won’t fix this. |

[See three real PR reviews](CASES.md) · Prometheus, HTTPie and Black

| What you want to do | Where to start |
| --- | --- |
| Check a public PR or issue without signing in | [Browser inspector](https://larryhu0217.github.io/LarryHu0217/oss-triage/) · up to five links |
| See which review threads changed since yesterday | [Compare two saved reports](#what-changed-since-the-last-check) |
| Find a CI failure shared by several PRs | [Scan a repository](#triage-a-repository) |

**Tried the inspector on a public PR?** What were you planning to do? What did oss-triage suggest? What did you do next, and why? [Reply in issue #1](https://github.com/LarryHu0217/oss-triage/issues/1) with the PR link, commit SHA and check time if safe to share.

Both tools are read-only. The browser starts with fictional examples. For live CLI checks, use your existing GitHub CLI login.

**MCP beta for public PRs.** Connect a Streamable HTTP MCP client to `https://oss-triage-mcp-pilot.onrender.com/mcp`. If the beta is busy, [finish checking the same PR in the browser or CLI](USAGE.md#when-the-mcp-beta-is-busy).

## Decisions on real pull requests

These are individual contributors’ reports. The project links open their original feedback.

| Project | Question | What happened |
| --- | --- | --- |
| [Astro Docs](https://github.com/LarryHu0217/oss-triage/issues/77#issuecomment-8006066475) | Which green PR goes first? | The queue caught a missed review suggestion. After the fix, both PRs passed. A translated link still had to wait for the middleware change. That led to the new Check merge order button. |
| [CommBank-Server](https://github.com/LarryHu0217/oss-triage/issues/63#issuecomment-7880995580) | Is the description complete? | CI passed, but the contributor found changes missing from the description by reading the diff. Their feedback led to the Open Files changed shortcut. |
| [oem](https://github.com/LarryHu0217/oss-triage/pull/70#issuecomment-7892495574) | Should I change the patch? | On a local replay, the contributor saw three workflows waiting for maintainer action and left the patch alone. |
| [Stoa](https://github.com/LarryHu0217/oss-triage/issues/77#issuecomment-7998320880) | Should failures always come first? | The queue flagged four failures. The contributor chose a quick rebase first, then investigated the failing CI job. |

The Stoa comparison also raised questions about [review counts](https://github.com/LarryHu0217/oss-triage/issues/92) and [skipped checks](https://github.com/LarryHu0217/oss-triage/issues/93).

## Try it offline

[Download the source ZIP](https://github.com/LarryHu0217/oss-triage/archive/refs/heads/main.zip), unzip it and open a terminal in the extracted folder. You only need Python 3.9 or newer. The demo works without a GitHub account or extra packages.

```sh
python3 -IB pr_checks.py --demo
```

```text
[DEMO] example/widgets#7 @1111111 | CI 4/4 passed | Resolve conflicts with main · Review already requested
```

The demo exits **2** on purpose. Resolve the conflict first. Someone has already requested a review.

If this helped you decide what to do next, [star oss-triage on GitHub](https://github.com/LarryHu0217/oss-triage) so you can find it again.

### Install the CLI in one line

From the extracted folder on macOS or Linux, run

```sh
python3 -IB install.py
```

This writes a standalone `~/.local/bin/oss-triage` without downloading packages or replacing an existing command. Try `~/.local/bin/oss-triage --demo` from any folder. [Choose a different directory or use the older command](USAGE.md#run-anywhere).

## Use it again

For a one-off check, bookmark the [browser inspector](https://larryhu0217.github.io/LarryHu0217/oss-triage/) and paste a public PR link. If you check PRs regularly, [install the CLI](#install-the-cli-in-one-line) once, then run this from any folder:

```sh
~/.local/bin/oss-triage 'owner/repo#123'
```

Replace the example with your own PR link or shorthand. Live CLI checks use your existing GitHub CLI login. Checking the same repository on different days? [Save and compare two reports](#what-changed-since-the-last-check) so you can see what changed instead of rereading the queue.

## A real PR with green checks

On December 13, 2026, [CPython #163314](https://github.com/python/cpython/pull/163314) had approval and 59 passing checks. GitHub still reported a block.

```text
python/cpython#163314 @e5f3517 | CI 59/59 passed | Check 1 unresolved thread · Merge blocked on GitHub
```

The open thread was worth reading. The available data couldn’t establish what blocked the merge. To see the current state, run `./oss-triage 'python/cpython#163314'`.

## What changed since the last check?

Try `./oss-triage diff --demo` offline. Only two of the four example PRs changed.

```text
[DEMO] example/widgets | 4/4 open | 2 changed · 2 unchanged
#10 @aaaaaaa | CI FAIL → PASS · 4/4 passed
#7 @7777777 | mergeability conflicting → mergeable
```

Save a report once, then pipe in a later check. Run the two commands at different times. Use a fresh filename for each saved report.

```sh
./oss-triage repo litestar-org/polyfactory --json > morning.json
./oss-triage repo litestar-org/polyfactory --json | ./oss-triage diff morning.json -
```

Already have two reports? Run `./oss-triage diff morning.json afternoon.json`. The comparison stays offline. It also works with two summaries of the same PR, or two `pr --json` reports for job-level changes. Compare like with like.

If the PR had one unresolved conversation this morning and still has one now, check for `unresolved threads +1 / -1`. It means a different conversation needs attention. Open the review link in the latest summary to read it, even if nobody pushed a commit.

If you see `1 open thread became outdated`, the same conversation is still open. Compare the comment with the latest code before editing. GitHub can also mark an older thread current again. The diff counts both directions separately.

A PR that leaves a scan might have merged, closed or simply slipped past the limit. Check its link. Exit 2 means something changed or coverage was limited. A quiet comparison can still contain unchanged failures. [See the comparison rules](USAGE.md#compare-two-reports).

## Triage a repository

```sh
./oss-triage repo --demo
./oss-triage repo litestar-org/polyfactory --limit 50
```

The offline example starts with the two comparisons worth making first.

```text
[DEMO] example/widgets | 4/4 open | 2 fail · 0 wait · 0 unknown · 2 pass
  Matching failure annotation · #10 #9
  Compare #10 #8 · https://github.com/example/widgets/issues/5
```

Check the shared CI failure once, then compare the two fixes linked to issue #5. Each PR also has its own head, status and suggested next step. Use `--json` for job links and the full list of signals. The scan covers the newest 50 open PRs by default, up to 100. Groups only describe the scanned PRs.

## Check your PR

For live reads, use an existing [GitHub CLI](https://cli.github.com/) login for github.com. Pass a PR link or a quoted `owner/repo#number`.

```sh
./oss-triage doctor
./oss-triage https://github.com/litestar-org/polyfactory/pull/945
```

Use `python3 -IB pr_checks.py` in place of `./oss-triage` if your shell cannot run the launcher. The earlier `oss-triage-checks` command still works.

### Find the failed job in a large matrix

Look for `1 failed, 3 cancelled`. Follow the link beside **Check** to open the failed job, even when a cancelled job has the same name. The summary shows one job. To see every failure and cancellation, run `./oss-triage pr 'owner/repo#123'` with your PR number.

If a job has no visible GitHub link, the summary keeps its name. When all the unsuccessful jobs were cancelled, check why the workflow stopped before changing code.

### Find the comment that needs attention

When you see `Check 1 unresolved thread`, follow the link beside it. For a PR with several open threads, the terminal prefers a comment on a current line. An `Outdated link` points to a line that changed. Check whether the change addressed the feedback before editing. Add `--json` and look at `unresolved_thread_urls` for the rest. If GitHub hides a comment, the thread still counts. Open the PR's **Files changed** tab to check it.

### No checks showing up?

Look for a run link in the summary. When a workflow on the same commit reports **action required** with zero jobs, a maintainer can inspect it before the author spends time debugging a test that never started. The CLI keeps CI unknown and shows draft and review status separately.

If no matching run is visible, check which workflows apply. After the next run, [verify the jobs your project expects](USAGE.md#when-no-checks-appear).

When the reported base and live branch tip differ, the summary shows both. For example, `base 4106c8e · main now 3bb1453` identifies which revisions to compare. Use `target_sha` in JSON for the current tip. A difference alone can't tell you how many commits a branch is behind.

## Use it in a script

Pin the full head SHA to avoid acting on a different revision. A new push produces `HEAD_MOVED` and stops the check.

```sh
./oss-triage 'python/cpython#163314' --json \
  --sha e5f35174a183b38a9fb2655e6c1ef1f9beb6b895
```

| Exit | What to do with a PR summary |
| --- | --- |
| 0 | No issues detected in the returned signals. Confirm repository rules on GitHub. |
| 1 | Check the error. The input, connection or returned data needs attention. |
| 2 | Read `actions`. The PR may need work, be waiting on someone else, or be closed. |
| 3 | The head changed. Decide whether to inspect the new commit. |

A summary cannot authorize a merge. GitHub may enforce additional rules or test a different merge commit. If there are more than 100 review threads, the unresolved count is unknown. The separate `pr` command checks **CI only**.

## What leaves your machine

Live checks send read-only GraphQL queries to GitHub through `gh`. The CLI never posts comments, reruns jobs, pushes code or sends telemetry. Repository scans compare failure annotations in memory and omit the raw messages from output. Treat private PR titles, check names and links as sensitive.

## Help improve it

- **Tried it?** [Share one line of feedback](https://github.com/LarryHu0217/oss-triage/issues/1) about the view you used, what you expected, and what happened. Successful runs are useful too. Leave out private links, logs, and credentials.
- **Found a mismatch?** [Open a report](https://github.com/LarryHu0217/oss-triage/issues/new?template=incorrect-result.md) with what you expected and what the tool showed.
- **Want to make a change?** Follow the [first PR guide](CONTRIBUTING.md#your-first-pr). Comment on the issue with your plan and wait for a maintainer to assign it to you or confirm in the thread before starting.

[Command reference](USAGE.md) · [Contributing and tests](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Agent integration](integrations/oss-triage-checks/SKILL.md)

Maintained by [Liang Hu](https://github.com/LarryHu0217). [MIT](LICENSE). The [browser tool](https://larryhu0217.github.io/LarryHu0217/oss-triage/) is a separate release.
