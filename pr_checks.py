"""Read-only GitHub PR and repository triage. Python 3.9+, standard library."""
import argparse
import json
import os
import re
import stat
import subprocess
import sys
import unicodedata
from collections import Counter, defaultdict

VERSION = "0.14.1"
PROGRAM = "oss-triage-checks" if os.path.basename(sys.argv[0]) == "oss-triage-checks" else "oss-triage"
MAX_PAGES = 10
QUERY = """query PRChecks($owner: String!, $repo: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      url
      headRefOid
      commits(last: 1) {
        nodes {
          commit {
            oid
            statusCheckRollup {
              state
              contexts(first: 100, after: $cursor) {
                totalCount
                pageInfo { hasNextPage endCursor }
                nodes {
                  __typename
                  ... on CheckRun { id name status conclusion detailsUrl }
                  ... on StatusContext { id context state targetUrl }
                }
              }
            }
          }
        }
      }
    }
  }
}"""
BASE_FIELDS = "headRefOid baseRefName baseRefOid baseRef { target { oid } }"
BRIEF_FIELDS = BASE_FIELDS + """ state isDraft
      mergeable mergeStateStatus reviewDecision
      latestReviews(first: 10) { totalCount nodes { state commit { oid } } }
      reviewRequests(first: 1) { totalCount }
      reviewThreads(first: 100) {
        totalCount
        pageInfo { hasNextPage }
        nodes { id isResolved isOutdated comments(first: 1) { nodes { url } } }
      }"""
SUITE_FIELDS = """checkSuites(first: 10) {
    totalCount nodes {
      status conclusion checkRuns(first: 1) { totalCount }
      matchingPullRequests(first: 1) { totalCount nodes { url } }
      workflowRun { event runNumber runAttempt url workflow { id } }
    }
  }"""
BRIEF_QUERY = QUERY.replace("headRefOid", BRIEF_FIELDS, 1).replace(
    "statusCheckRollup", SUITE_FIELDS + " statusCheckRollup", 1)
QUEUE_PAGE = 8
QUEUE_QUERY = """query OpenPRs($owner: String!, $repo: String!, $size: Int!, $cursor: String) {
  repository(owner: $owner, name: $repo) {
    nameWithOwner
    pullRequests(states: OPEN, first: $size, after: $cursor,
                 orderBy: {field: CREATED_AT, direction: DESC}) {
      totalCount pageInfo { hasNextPage endCursor }
      nodes { number url FIELDS }
    }
  }
}"""
PINS_QUERY = QUEUE_QUERY.replace("FIELDS", BASE_FIELDS)
QUEUE_FIELDS = BRIEF_FIELDS + """
    title
    closingIssuesReferences(first: 10) { totalCount nodes { url } }
    commits(last: 1) { nodes { commit { oid """ + SUITE_FIELDS + """ statusCheckRollup {
      state contexts(first: 100) {
        totalCount pageInfo { hasNextPage }
        nodes {
          __typename
          ... on CheckRun { id name status conclusion detailsUrl }
          ... on StatusContext { id context state targetUrl }
        }
      }
    } } } }
"""
QUEUE_QUERY = QUEUE_QUERY.replace("FIELDS", QUEUE_FIELDS)
INBOX_QUERY = """query MyPRs($size: Int!, $cursor: String) {
  viewer {
    login
    pullRequests(states: OPEN, first: $size, after: $cursor,
                 orderBy: {field: UPDATED_AT, direction: DESC}) {
      totalCount pageInfo { hasNextPage endCursor }
      nodes { repository { nameWithOwner } author { login } number url updatedAt FIELDS }
    }
  }
}"""
INBOX_PINS = INBOX_QUERY.replace("FIELDS", BASE_FIELDS)
INBOX_QUERY = INBOX_QUERY.replace("FIELDS", QUEUE_FIELDS)
ANNOTATIONS_QUERY = """query Failures($ids: [ID!]!) {
  nodes(ids: $ids) { ... on CheckRun {
    id annotations(first: 3) { totalCount nodes { annotationLevel message } }
  } }
}"""
VIEWER = "query Viewer { viewer { login } }"
REPO = r"([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)"
NUMBER = r"([1-9][0-9]{0,9})"
JOB_URL = re.compile(
    r"https://github\.com/" + REPO + r"/(?:actions/runs/[0-9]+(?:/job/[0-9]+)?|runs/[0-9]+)"
)
IN_FLIGHT = {"IN_PROGRESS", "PENDING", "QUEUED", "REQUESTED", "WAITING", "EXPECTED"}
FAILURES = {"ERROR", "FAILURE", "ACTION_REQUIRED", "CANCELLED",
            "TIMED_OUT", "STARTUP_FAILURE", "STALE"}
ORDER = ("FAIL", "WAIT", "UNKNOWN", "PASS")


class Problem(Exception):
    """Only include messages and metadata safe for terminal and JSON output."""

    def __init__(self, code, message, **details):
        super().__init__(message)
        self.report = dict(error=code, message=message, **details)


class Parser(argparse.ArgumentParser):
    # Fixed text such as "oss-triage inbox", never built from the arguments.
    hint = None

    def error(self, message):
        raise Problem("USAGE", f"Check command arguments with {self.hint or PROGRAM} --help.")


def printable(value):
    return (isinstance(value, str) and value.strip() and
            all(unicodedata.category(c) not in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in value))


def resolve(target):
    # A copied conversation link may end in #issuecomment-ID. Only the PR number is used.
    match = (re.fullmatch(r"https://github\.com/" + REPO + "/pull/" + NUMBER
                          + r"(?:/(?:checks|files|commits))?/?", target)
             or re.fullmatch(r"https://github\.com/" + REPO + "/pull/" + NUMBER
                             + r"/?#issuecomment-[1-9][0-9]{0,19}", target)
             or re.fullmatch(REPO + "#" + NUMBER, target))
    if not match or match[1].split("/")[1] in (".", "..") or int(match[2]) > 2147483647:
        raise Problem("INVALID_PR", "Use a github.com pull request URL or OWNER/REPO#NUMBER.")
    owner, repo = match[1].split("/")
    return dict(owner=owner, repo=repo, number=int(match[2]))


def graphql(query, variables):
    cmd = ["gh", "api", "graphql", "--hostname", "github.com"]
    if "ids" in variables:
        # Pass a real JSON array. Repeating raw -f fields loses the array type.
        cmd.extend(["--input", "-"])
        request = {"input": json.dumps(dict(query=query, variables=variables)).encode()}
    else:
        request = {"stdin": subprocess.DEVNULL}
        cmd.extend(["-f", "query=" + query])
        for key, value in variables.items():
            cmd.extend(["-F" if key in ("number", "size") else "-f", f"{key}={value}"])
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1",
               GH_NO_EXTENSION_UPDATE_NOTIFIER="1", GH_PAGER="cat")
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=20, env=env, **request)
    except subprocess.TimeoutExpired:
        raise Problem("TIMEOUT", "GitHub request timed out.") from None
    except OSError:
        raise Problem("GH_UNAVAILABLE", "Check that gh is available on PATH.") from None
    if proc.returncode:
        raise Problem("GH_FAILED", "Check gh auth status, network access and repository permissions.")
    try:
        body = json.loads(proc.stdout)
    except (ValueError, UnicodeError):
        raise Problem("INVALID_RESPONSE", "Expected JSON from GitHub.") from None
    if not isinstance(body, dict) or body.get("errors") or not isinstance(body.get("data"), dict):
        raise Problem("API_ERROR", "GitHub returned incomplete data or an API error.")
    return body["data"]


def doctor(demo):
    info = dict(version=VERSION, python=sys.version.split()[0], demo=demo)
    if demo:
        return dict(info, auth="not_required", fixture="built-in", endpoint="offline")
    source = "env" if os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN") else "gh"
    try:
        viewer = graphql(VIEWER, {}).get("viewer")
        login = viewer.get("login") if isinstance(viewer, dict) else None
        if not printable(login):
            raise Problem("NO_VIEWER", "Check gh auth status.")
    except Problem as exc:
        exc.report.update(info, auth=source, authenticated=None)
        raise
    return dict(info, auth=source, authenticated=True, login=login, endpoint="github.com")


def validate(condition):
    if not condition:
        raise Problem("INCOMPLETE", "Check data changed or was incomplete. No verdict issued.")


def unresolved_reviews(connection, pr_url):
    """Pin open threads and their visible links independently of API order."""
    total, nodes = connection["totalCount"], connection["nodes"]
    more = connection["pageInfo"]["hasNextPage"]
    validate(type(total) is int and total >= 0 and type(more) is bool)
    validate(isinstance(nodes, list) and len(nodes) <= 100 and len(nodes) <= total)
    validate(more == (len(nodes) < total))
    validate(all(printable(n["id"]) and type(n["isResolved"]) is bool
                 and type(n["isOutdated"]) is bool for n in nodes))
    validate(len({n["id"] for n in nodes}) == len(nodes))
    if more:
        return None, None, None
    ids = []
    outdated = []
    links = {}
    for thread in sorted(nodes, key=lambda n: n["id"]):
        if thread["isResolved"]:
            continue
        uid = thread["id"]
        ids.append(uid)
        if thread["isOutdated"]:
            outdated.append(uid)
        # The comment can disappear or be hidden. Keep the thread either way.
        comments = (thread.get("comments") or {}).get("nodes")
        if not isinstance(comments, list) or len(comments) != 1 or not isinstance(comments[0], dict):
            continue
        url = comments[0].get("url")
        if isinstance(url, str) and re.fullmatch(re.escape(pr_url) + r"#discussion_r[1-9][0-9]*", url):
            links[uid] = url
    return ids, links, outdated


def base_info(pr):
    """Keep GitHub's PR base value separate from the live branch tip."""
    base, oid, ref = pr["baseRefName"], pr["baseRefOid"], pr["baseRef"]
    target = None if ref is None else ref["target"]["oid"]
    validate(printable(base) and re.fullmatch("[0-9a-f]{40}", oid))
    validate(ref is None or re.fullmatch("[0-9a-f]{40}", target))
    return dict(base=base, base_sha=oid, target_sha=target)


def run_url(pr_url, url):
    prefix = pr_url.rsplit("/pull/", 1)[0] + "/actions/runs/"
    return re.fullmatch(re.escape(prefix) + r"([1-9][0-9]{0,19})", url, re.IGNORECASE | re.ASCII)


def workflow_actions(pr):
    """Find workflow evidence on this commit. Fork runs can lack a direct PR link."""
    commit = pr["commits"]["nodes"][0]["commit"]
    rollup = commit["statusCheckRollup"]
    if pr["state"] != "OPEN":
        return []
    has_checks = rollup is not None and rollup["contexts"]["totalCount"] > 0
    suites = commit.get("checkSuites")
    if suites is None:
        return None
    total, nodes = suites["totalCount"], suites["nodes"]
    validate(natural(total) and isinstance(nodes, list) and len(nodes) == min(total, 10))
    if total > len(nodes):
        return None  # A newer attempt could be outside this page.
    latest, seen = {}, set()
    for suite in nodes:
        run = suite["workflowRun"]
        if run is None or run["event"] != "pull_request":
            continue
        refs = suite["matchingPullRequests"]
        count, links = refs["totalCount"], refs["nodes"]
        validate(natural(count) and isinstance(links, list) and len(links) == min(1, count))
        if count > 1:
            return None
        if count and links[0]["url"].lower() != pr["url"].lower():
            continue
        workflow = run["workflow"]["id"]
        number, attempt = run["runNumber"], run["runAttempt"]
        validate(printable(workflow) and natural(number) and number > 0 and natural(attempt) and attempt > 0)
        rank = (number, attempt)
        if (workflow, rank) in seen:
            return None
        seen.add((workflow, rank))
        if workflow not in latest or rank > latest[workflow][0]:
            latest[workflow] = (rank, suite)
    actions = []
    for (_, attempt), suite in latest.values():
        # Other checks can be green while this workflow has no jobs. In a
        # mixed panel require a direct PR match, but rank unlinked attempts
        # first so a newer rerun can still suppress a stale recommendation.
        if has_checks and not suite["matchingPullRequests"]["totalCount"]:
            continue
        jobs = suite["checkRuns"]["totalCount"]
        validate(natural(jobs))
        if (suite["status"] == "COMPLETED" and suite["conclusion"] == "ACTION_REQUIRED"
                and jobs == 0):
            url = suite["workflowRun"]["url"]
            validate(run_url(pr["url"], url))
            actions.append(dict(url=url, attempt=attempt))
    validate(len({a["url"].lower() for a in actions}) == len(actions))
    return sorted(actions, key=lambda a: a["url"])


def change_request_commits(pr):
    """Only a complete set of visible change requests can identify reviewed commits."""
    if pr["state"] != "OPEN" or pr["reviewDecision"] != "CHANGES_REQUESTED":
        return []
    reviews = pr.get("latestReviews")
    if reviews is None:
        return None
    total, nodes = reviews["totalCount"], reviews["nodes"]
    validate(natural(total) and isinstance(nodes, list) and len(nodes) == min(total, 10))
    if total > len(nodes):
        return None
    commits = set()
    for review in nodes:
        validate(printable(review["state"]))
        if review["state"] != "CHANGES_REQUESTED":
            continue
        commit = review["commit"]
        if commit is None:
            return None
        validate(valid_sha(commit["oid"]))
        commits.add(commit["oid"])
    return sorted(commits) or None


def pr_context(pr):
    """The context is pinned alongside the head and checked across every page."""
    state, draft = pr["state"], pr["isDraft"]
    merge, review = pr["mergeable"], pr["reviewDecision"]
    merge_state = pr["mergeStateStatus"]
    requested = pr["reviewRequests"]["totalCount"]
    validate(printable(merge_state) and type(requested) is int and requested >= 0)
    validate(state in ("OPEN", "CLOSED", "MERGED") and type(draft) is bool)
    validate(merge in ("MERGEABLE", "CONFLICTING", "UNKNOWN"))
    validate(review in (None, "APPROVED", "CHANGES_REQUESTED", "REVIEW_REQUIRED"))
    threads, links, outdated = unresolved_reviews(pr["reviewThreads"], pr["url"])
    return dict(base_info(pr), state=state, draft=draft, mergeable=merge,
                merge_state=merge_state, review=review, review_requests=requested,
                unresolved_threads=None if threads is None else len(threads),
                unresolved_thread_ids=threads, unresolved_thread_urls=links,
                outdated_thread_ids=outdated,
                change_request_commits=change_request_commits(pr),
                workflow_actions=workflow_actions(pr))


def failure_url(pr_url, job):
    """A run overview or a different job can send the reader to the wrong log."""
    if not job or job["kind"] != "CheckRun" or not job["url"]:
        return None
    repo = pr_url.rsplit("/pull/", 1)[0]
    path = r"/(?:actions/runs/[1-9][0-9]*/job|runs)/[1-9][0-9]*"
    if re.fullmatch(re.escape(repo) + path, job["url"], re.ASCII | re.IGNORECASE):
        return job["url"]
    return None


def brief_report(ci, context):
    """CI and review signals are independent. Neither determines branch rules."""
    actions = []
    if context["state"] != "OPEN":
        actions.append(context["state"])
    else:
        merge = context["mergeable"]
        if merge == "CONFLICTING":
            actions.append("RESOLVE_CONFLICT")
        if context["target_sha"] is None:
            actions.append("VERIFY_BASE")
        if context.get("workflow_actions"):
            actions.append("CHECK_WORKFLOW")
        elif ci["jobs"] and context.get("workflow_actions", []) is None:
            actions.append("VERIFY_WORKFLOWS")
        if ci["decision"] in ("WAIT", "FAIL"):
            actions.append("WAIT_CI" if ci["decision"] == "WAIT" else "CHECK_FAILURE")
        # An explicit change request gives the author something to check even if CI is silent.
        review = context["review"]
        if review == "CHANGES_REQUESTED":
            actions.append("ADDRESS_CHANGES")
        if ci["decision"] == "UNKNOWN" and (ci["jobs"] or not context.get("workflow_actions")):
            actions.append("VERIFY_CI")
        if context["draft"]:
            actions.append("DRAFT")
        if context["unresolved_threads"] is None:
            actions.append("VERIFY_THREADS")
        elif context["unresolved_threads"]:
            actions.append("CHECK_THREADS")
        if not context["draft"] and review == "REVIEW_REQUIRED":
            actions.append("REVIEW_REQUESTED" if context["review_requests"] else "GET_REVIEW")
        elif not context["draft"] and review is None:
            actions.append("VERIFY_REVIEWS")
        if merge == "UNKNOWN":
            actions.append("VERIFY_CONFLICTS")
        # Conflict detection and GitHub's merge gate are independent. Never
        # attribute a block to a thread or reviewer based on coincidence.
        gate = context["merge_state"]
        if gate == "BLOCKED":
            actions.append("MERGE_BLOCKED")
        elif gate == "BEHIND":
            actions.append("CHECK_BASE")
        elif gate != "CLEAN" and not (
            (gate == "DIRTY" and merge == "CONFLICTING")
            or (gate == "DRAFT" and context["draft"])
            or (gate == "UNKNOWN" and merge == "UNKNOWN")
        ):
            actions.append("VERIFY_MERGE_STATE")
    # Fail-fast can cancel a job that sorts ahead of the one that actually failed.
    failures = [j for j in ci["jobs"] if j["decision"] == "FAIL"]
    failed = next((j for j in failures if j["result"] != "CANCELLED"),
                  failures[0] if failures else None)
    results = Counter(j["result"] for j in ci["jobs"])
    return dict(context, url=ci["url"], head=ci["head"], demo=ci["demo"], ci=ci["decision"],
                rollup=ci["rollup"], skipped=results["SKIPPED"], neutral=results["NEUTRAL"],
                cancelled=sum(j["result"] == "CANCELLED" for j in failures), counts=ci["counts"],
                first_failure=failed["name"] if failed else None,
                first_failure_url=failure_url(ci["url"], failed), actions=actions)


def prefix_width(commits):
    """Keep abbreviated commit IDs distinguishable within one comparison."""
    distinct = set(commits)
    return next(n for n in range(7, 41) if len({s[:n] for s in distinct}) == len(distinct))


def base_label(data):
    base, target = data["base_sha"], data["target_sha"]
    if target is None or target == base:
        return ""
    width = prefix_width((base, target))
    return f" | base {base[:width]} · {short(data['base'])} now {target[:width]}"


def workflow_label(item):
    runs = item.get("workflow_actions")
    if not runs:
        return ""
    first = runs[0]
    more = f" (+{len(runs) - 1} more)" if len(runs) > 1 else ""
    return (f"Action required on this head · 0 jobs · attempt {first['attempt']} · "
            f"{first['url']}{more}")


def change_request_label(item):
    commits = item.get("change_request_commits")
    if not commits:
        return "Check requested changes against this head"
    if len(commits) > 1:
        return f"Check requested changes on {len(commits)} commits"
    reviewed, head = commits[0], item["head"]
    if reviewed == head:
        return "Address requested changes on this head"
    width = prefix_width((reviewed, head))
    return f"Compare requested changes on {reviewed[:width]} with this head"


def thread_label(data):
    count = data["unresolved_threads"]
    label = f"Check {count} unresolved thread" + ("" if count == 1 else "s")
    outdated = set(data.get("outdated_thread_ids") or [])
    if outdated:
        label += f" ({len(outdated)} outdated)"
    links = data.get("unresolved_thread_urls") or {}
    for uid, url in links.items():
        if uid not in outdated:
            return label + " · " + url
    if links:
        return label + " · Outdated link · " + next(iter(links.values()))
    return label


def short(value):
    return value if len(value) <= 40 else value[:39] + "…"


def failure_counts(data):
    cancelled = data["cancelled"]
    failed = data["counts"]["FAIL"] - cancelled
    return ", ".join(f"{count} {kind}" for count, kind in
                     ((failed, "failed"), (cancelled, "cancelled")) if count)


def job_label(data):
    if not data["first_failure"]:
        return "Inspect failed CI"
    name = data["first_failure"]
    link = data["first_failure_url"]
    if not link:
        # Keep the end too: matrix variants such as "(3.12)" differ there.
        return "Check " + (name if len(name) <= 40 else name[:23] + "…" + name[-16:])
    # Matrix variants often differ only at the end of the name.
    if len(name) > 32:
        name = name[:15] + "…" + name[-16:]
    return f"Check {name} · {link}"


def brief_line(data):
    labels = {
        "RESOLVE_CONFLICT": "Resolve conflicts with " + short(data["base"]),
        "CHECK_FAILURE": job_label(data),
        "WAIT_CI": "Wait for CI",
        "VERIFY_CI": "Verify incomplete checks",
        "VERIFY_WORKFLOWS": "Check remaining workflows on GitHub",
        "CHECK_WORKFLOW": "Maintainer to inspect workflow · " + workflow_label(data),
        "DRAFT": "Draft PR",
        "GET_REVIEW": "Get a review",
        "REVIEW_REQUESTED": "Review already requested",
        "CHECK_THREADS": thread_label(data),
        "VERIFY_THREADS": "Check remaining review threads on GitHub",
        "MERGE_BLOCKED": "Merge blocked on GitHub",
        "CHECK_BASE": "Check updates on " + short(data["base"]),
        "VERIFY_MERGE_STATE": "Verify merge state on GitHub",
        "VERIFY_BASE": "Verify the missing target branch",
        "VERIFY_REVIEWS": "Verify review status",
        "ADDRESS_CHANGES": change_request_label(data),
        "VERIFY_CONFLICTS": "Recheck merge status",
        "MERGED": "Already merged",
        "CLOSED": "PR closed",
    }
    owner, repo, _, number = data["url"].split("/")[-4:]
    ref = f"{owner}/{repo}#{number}"
    counts = data["counts"]
    total = sum(counts.values())
    jobs = f"{counts['PASS']}/{total} passed" if total else "no checks reported"
    failures = failure_counts(data)
    if failures:
        jobs += ", " + failures
    if not total and data.get("workflow_actions", []) is None:
        jobs += ", incomplete workflow evidence"
    for kind in ("skipped", "neutral"):
        if data[kind]:
            jobs += f", {data[kind]} {kind}"
    if (data["rollup"] == "SUCCESS" and counts["UNKNOWN"] > 0
            and counts["UNKNOWN"] == data["skipped"] + data["neutral"]):
        labels["VERIFY_CI"] = "Check which jobs are required"
    if total and counts["PASS"] == total and data["ci"] != "PASS":
        status = {"FAIL": "failed", "WAIT": "pending", "UNKNOWN": "unknown"}[data["ci"]]
        jobs += f" (rollup {status})"
    steps = " · ".join(labels[key] for key in data["actions"]) or "Verify branch rules on GitHub"
    return f"{ref} @{data['head'][:7]} | CI {jobs} | {steps}{base_label(data)}"


def snapshot(variables, expected, brief=False):
    """Pin every page to the same PR, head, rollup and count. Never mix snapshots."""
    cursor = None
    cursors = set()
    by_id = {}
    expected_url = "https://github.com/{owner}/{repo}/pull/{number}".format(**variables)
    for page in range(MAX_PAGES):
        params = dict(variables, cursor=cursor) if cursor else variables
        pr = graphql(BRIEF_QUERY if brief else QUERY, params)["repository"]["pullRequest"]
        head = pr["headRefOid"]
        validate(pr["url"].lower() == expected_url.lower() and re.fullmatch("[0-9a-f]{40}", head))
        if expected and not head.startswith(expected):
            raise Problem("HEAD_MOVED", "The current head differs from the requested SHA.",
                          head=head, expected=expected, url=pr["url"])
        context = pr_context(pr) if brief else None
        commits = pr["commits"]["nodes"]
        validate(len(commits) == 1 and commits[0]["commit"]["oid"] == head)
        rollup = commits[0]["commit"]["statusCheckRollup"]
        if rollup is None:
            validate(page == 0)
            return (pr["url"], head, None, []), context
        contexts = rollup["contexts"]
        total = contexts["totalCount"]
        validate(type(total) is int and 0 <= total <= MAX_PAGES * 100 and printable(rollup["state"]))
        info = (pr["url"], head, rollup["state"], total, context)
        if page == 0:
            first = info
        validate(first == info)
        nodes = contexts["nodes"]
        validate(isinstance(nodes, list) and len(nodes) <= 100)
        for node in nodes:
            uid = node["id"]
            validate(printable(uid) and uid not in by_id)
            by_id[uid] = node
        paging = contexts["pageInfo"]
        if paging["hasNextPage"] is False:
            validate(len(by_id) == total)
            return (pr["url"], head, rollup["state"], list(by_id.values())), context
        cursor = paging["endCursor"]
        validate(paging["hasNextPage"] is True and nodes and len(by_id) < total and
                 printable(cursor) and cursor not in cursors)
        cursors.add(cursor)
    raise Problem("PAGE_LIMIT", "Exceeded the ten-page limit. No verdict issued.")


def demo_snapshot(brief=False):
    names = ["test (3.9, 1.10, 2)", "test (3.9, 2.0, 1.4)", "test (3.9, 2.0, 2)", "test_success"]
    results = ["SUCCESS", "FAILURE", "CANCELLED", "SKIPPED"]
    nodes = [dict(__typename="CheckRun", id=f"example-{i}", name=name,
                  status="COMPLETED", conclusion=result, detailsUrl=None)
             for i, (name, result) in enumerate(zip(names, results))]
    context = None
    if brief:
        for node in nodes:
            node["conclusion"] = "SUCCESS"
        context = dict(base="main", base_sha="2" * 40, target_sha="2" * 40, state="OPEN", draft=False,
                       mergeable="CONFLICTING", merge_state="DIRTY", review="REVIEW_REQUIRED",
                       review_requests=1, unresolved_threads=0, unresolved_thread_ids=[],
                       unresolved_thread_urls={}, outdated_thread_ids=[], change_request_commits=[],
                       workflow_actions=[])
    return ("https://github.com/example/widgets/pull/7", "1" * 40,
            "SUCCESS" if brief else "FAILURE", nodes), context


def verdict(result):
    if result == "SUCCESS":
        return "PASS"
    if result in FAILURES:
        return "FAIL"
    if result in IN_FLIGHT:
        return "WAIT"
    return "UNKNOWN"


def normalize(node, required):
    kind = node["__typename"]
    if kind == "CheckRun":
        name, url = node["name"], node["detailsUrl"]
        status, conclusion = node["status"], node["conclusion"]
        validate(printable(status) and (conclusion is None or printable(conclusion)))
        if status == "COMPLETED":
            result = conclusion or "UNKNOWN"
            decision = verdict(result)
        else:
            result = status
            decision = "WAIT" if status in IN_FLIGHT else "UNKNOWN"
    elif kind == "StatusContext":
        name, url, result = node["context"], node["targetUrl"], node["state"]
        decision = verdict(result)
    else:
        raise Problem("UNKNOWN_TYPE", "Unrecognized check type. No verdict issued.")
    validate(printable(name) and printable(result))
    # External providers can include credentials in their target URLs.
    link = JOB_URL.fullmatch(url) if isinstance(url, str) else None
    safe_url = url if link and link[1].split("/")[1] not in (".", "..") else None
    return dict(id=node["id"], kind=kind, name=name, result=result, decision=decision,
                required=name in required, url=safe_url)


def report(snapshot_data, required, demo, expectations):
    url, head, rollup, nodes = snapshot_data
    jobs = [normalize(node, required) for node in nodes]
    jobs.sort(key=lambda j: (ORDER.index(j["decision"]), j["name"], j["id"]))
    missing = sorted(required - {j["name"] for j in jobs})
    counts = Counter(j["decision"] for j in jobs)
    states = set(counts) | {verdict(rollup)}
    groups = []
    for prefix, expected in expectations:
        matches = [j for j in jobs if j["name"].startswith(prefix)]
        distinct = len({j["name"] for j in matches})
        for job in matches:
            job["required"] = True
        groups.append(dict(prefix=prefix, expected=expected, matched=len(matches), distinct=distinct))
        if not (len(matches) == distinct == expected):
            states.add("UNKNOWN")
    if missing or not jobs:
        states.add("UNKNOWN")
    decision = next(state for state in ORDER if state in states)
    return dict(url=url, head=head, demo=demo, rollup=rollup, decision=decision,
                counts={k: counts[k] for k in ORDER}, missing=missing, groups=groups, jobs=jobs)


def queue_pages(repo, limit, query):
    """Read a bounded prefix for a repository or the signed-in author's inbox."""
    if repo:
        owner, name = repo.split("/")
    rows, cursors = {}, set()
    total, viewer, cursor = None, None, None
    while len(rows) < limit:
        size = min(QUEUE_PAGE, limit - len(rows))
        params = dict(owner=owner, repo=name, size=size) if repo else dict(size=size)
        if cursor:
            params["cursor"] = cursor
        data = graphql(query, params)
        if repo:
            result = data["repository"]
            validate(result["nameWithOwner"].lower() == repo.lower())
        else:
            result = data["viewer"]
            login = result["login"]
            validate(printable(login) and (viewer is None or login == viewer))
            viewer = login
        page = result["pullRequests"]
        if total is None:
            total = page["totalCount"]
        validate(natural(page["totalCount"]) and page["totalCount"] == total)
        validate(isinstance(page["nodes"], list) and len(page["nodes"]) == min(size, total - len(rows)))
        for pr in page["nodes"]:
            n = pr["number"]
            project = repo or pr["repository"]["nameWithOwner"]
            if not repo:
                validate(pr["author"]["login"] == viewer and printable(pr["updatedAt"]))
                validate(re.fullmatch(REPO, project) and project.split("/")[1] not in (".", ".."))
            key = (project.lower(), n)
            validate(type(n) is int and n > 0 and key not in rows)
            validate(pr["url"].lower() == f"https://github.com/{project}/pull/{n}".lower())
            validate(re.fullmatch("[0-9a-f]{40}", pr["headRefOid"]))
            rows[key] = pr
        info = page["pageInfo"]
        validate(info["hasNextPage"] is (len(rows) < total))
        if not info["hasNextPage"]:
            break
        cursor = info["endCursor"]
        validate(printable(cursor) and cursor not in cursors)
        cursors.add(cursor)
    return viewer, total, list(rows.values())


def queue_pins(prs):
    targets, pins = {}, []
    for pr in prs:
        base = base_info(pr)
        project = pr["url"].rsplit("/pull/", 1)[0].lower()
        key = (project, base["base"])
        target = targets.setdefault(key, base["target_sha"])
        validate(target == base["target_sha"])
        pins.append((pr["url"], pr["headRefOid"], base, pr.get("updatedAt")))
    return pins


def next_step(item):
    """Route evidence to someone who can check it, without guessing permissions."""
    actions = item["actions"]
    if item["draft"] and "CHECK_WORKFLOW" not in actions:
        return "author", "Finish draft"
    if "VERIFY_BASE" in actions:
        return "maintainer", "Verify target branch"
    if "RESOLVE_CONFLICT" in actions:
        return "author", "Resolve conflicts"
    if "ADDRESS_CHANGES" in actions or "CHECK_THREADS" in actions:
        return "author", "Check review feedback"
    if "CHECK_WORKFLOW" in actions:
        return "maintainer", "Inspect workflow on this head"
    if item["ci"] == "FAIL":
        return "investigator", "Inspect failed checks"
    if item["ci"] == "WAIT":
        return "ci", "Wait for checks"
    if item["ci"] == "UNKNOWN":
        return "investigator", "Verify CI coverage"
    if any(action.startswith("VERIFY_") for action in actions):
        return "maintainer", "Verify incomplete signals"
    if "REVIEW_REQUESTED" in actions:
        return "reviewer", "Review already requested"
    if "GET_REVIEW" in actions:
        return "author", "Request review"
    if "CHECK_BASE" in actions:
        return "author", "Check target updates"
    return "maintainer", "Check merge rules"


def validate_issues(issues):
    validate(isinstance(issues, list) and len(issues) <= 10)
    validate(len(set(issues)) == len(issues))
    for link in issues:
        match = re.fullmatch(r"https://github\.com/" + REPO + "/issues/" + NUMBER, link)
        validate(match and match[1].split("/")[1] not in (".", ".."))


def queue_item(pr):
    commit, = pr["commits"]["nodes"]
    head, rollup = commit["commit"]["oid"], commit["commit"]["statusCheckRollup"]
    validate(head == pr["headRefOid"] and pr["state"] == "OPEN")
    state, nodes, gaps = None, [], []
    if rollup is not None:
        state, checks = rollup["state"], rollup["contexts"]
        nodes, total = checks["nodes"], checks["totalCount"]
        validate(printable(state) and type(total) is int and len(nodes) == min(total, 100))
        validate(checks["pageInfo"]["hasNextPage"] is (total > 100))
        validate(all(printable(node["id"]) for node in nodes))
        validate(len({node["id"] for node in nodes}) == len(nodes))
        if total > 100:
            gaps.append("checks")
    ci = report((pr["url"], head, state, nodes), set(), False, [])
    if gaps and ci["decision"] == "PASS":
        ci["decision"] = "UNKNOWN"
    item = brief_report(ci, pr_context(pr))
    if item["workflow_actions"] is None:
        gaps.append("workflows")
    if item["unresolved_threads"] is None:
        gaps.append("threads")
    if item["change_request_commits"] is None:
        gaps.append("reviews")
    refs = pr["closingIssuesReferences"]
    validate(type(refs["totalCount"]) is int and len(refs["nodes"]) == min(10, refs["totalCount"]))
    issues = [node["url"] for node in refs["nodes"]]
    validate_issues(issues)
    if refs["totalCount"] > 10:
        gaps.append("issues")
    # Titles come from contributors. Strip control and direction override characters.
    validate(isinstance(pr["title"], str))
    title = "".join(c if printable(c) else " " for c in pr["title"])
    failed = [j for j in ci["jobs"] if j["kind"] == "CheckRun" and j["result"] == "FAILURE"]
    actor, step = next_step(item)
    item.update(number=pr["number"], title=title, issues=issues, partial=gaps,
                next_actor=actor, next_step=step, failures=failed)
    return item


def failure_signatures(ids):
    """Use exact failure annotations in memory only. Never print the source text."""
    messages = {}
    partial = len(ids) > 100
    for start in range(0, min(len(ids), 100), 20):
        batch = ids[start:start+20]
        nodes = graphql(ANNOTATIONS_QUERY, {"ids": batch})["nodes"]
        validate(len(nodes) == len(batch))
        for uid, node in zip(batch, nodes):
            if node is None:
                partial = True
                continue
            validate(node["id"] == uid)
            annotations = node["annotations"]
            count = annotations["totalCount"]
            validate(type(count) is int and len(annotations["nodes"]) == min(count, 3))
            partial |= count > 3
            messages[uid] = set()
            for note in annotations["nodes"]:
                msg = note["message"].strip()
                if (note["annotationLevel"] == "FAILURE" and msg and
                        not re.fullmatch(r"Process completed with exit code \d+\.?", msg)):
                    messages[uid].add(msg)
    return messages, partial


def failure_label(message):
    # Only interpolate restricted numeric fields. Other annotations may contain secrets.
    match = re.match(r"The version '([0-9.]{1,12})' with architecture 'x64' was not found "
                     r"for Ubuntu ([0-9.]{1,12})\.", message)
    if match and "githubusercontent.com/actions/python-versions/" in message:
        return f"Python {match[1]} unavailable on Ubuntu {match[2]} x64"
    return "Matching failure annotation"


def group_queue(repo, total, items, messages, partial, demo=False):
    by_issue, by_error = defaultdict(list), defaultdict(dict)
    for item in items:
        for url in item["issues"]:
            by_issue[url].append(item["number"])
        for job in item["failures"]:
            for message in sorted(messages.get(job["id"], ())):
                by_error[message].setdefault(item["number"], job)
    issues = [dict(url=url, prs=prs) for url, prs in sorted(by_issue.items()) if len(prs) > 1]
    groups = []
    for msg, matches in by_error.items():
        if len(matches) > 1:
            groups.append(dict(label=failure_label(msg), prs=list(matches),
                               examples=[dict(pr=n, name=j["name"], url=j["url"])
                                         for n, j in matches.items()]))
    groups.sort(key=lambda g: -len(g["prs"]))
    repeated = {n for group in groups for n in group["prs"]}
    for item in items:
        if item["number"] in repeated and item["next_actor"] == "investigator":
            item.update(next_actor="maintainer", next_step="Compare shared CI failure")
    counts = Counter(item["ci"] for item in items)
    return dict(repository=repo, demo=demo, total=total, scanned=len(items),
                truncated=total > len(items), annotations_partial=partial,
                counts={k: counts[k] for k in ORDER}, items=items,
                shared_issues=issues, shared_failures=groups)


def repo_report(repo, limit):
    _, total, prs = queue_pages(repo, limit, QUEUE_QUERY)
    pins = queue_pins(prs)
    items = [queue_item(pr) for pr in prs]
    ids = list(dict.fromkeys(job["id"] for item in items for job in item["failures"]))
    messages, partial = failure_signatures(ids)
    _, final_total, current = queue_pages(repo, limit, PINS_QUERY)
    if final_total != total or pins != queue_pins(current):
        raise Problem("QUEUE_MOVED", "Open PRs, heads or targets changed. Run a fresh scan.")
    return group_queue(repo, total, items, messages, partial)


def demo_queue(limit):
    items, messages = [], {}
    issue = "https://github.com/example/widgets/issues/5"
    for n in (10, 9, 8, 7):
        source, context = demo_snapshot(True)
        url = f"https://github.com/example/widgets/pull/{n}"
        context.update(mergeable="MERGEABLE", merge_state="CLEAN")
        nodes = source[3]
        if n in (10, 9):
            uid = f"example-failure-{n}"
            nodes[0].update(id=uid, conclusion="FAILURE")
            messages[uid] = {"Build environment unavailable"}
        if n == 7:
            context.update(mergeable="CONFLICTING", merge_state="DIRTY", target_sha="3"*40)
        ci = report((url, f"{n:x}"*40, "FAILURE" if n >= 9 else "SUCCESS", nodes), set(), True, [])
        item = brief_report(ci, context)
        actor, step = next_step(item)
        titles = {10: "Handle blank input", 9: "Check file size",
                  8: "Reject empty text", 7: "Fix nested widgets"}
        item.update(number=n, title=titles[n],
                    next_actor=actor, next_step=step, issues=[issue] if n in (10, 8) else [],
                    failures=[j for j in ci["jobs"] if j["decision"] == "FAIL"], partial=[])
        items.append(item)
    return group_queue("example/widgets", len(items), items[:limit], messages, False, demo=True)


INBOX_GROUPS = {
    "author": "Your turn",
    "investigate": "Investigate",
    "maintainer": "Maintainer check",
    "waiting": "Waiting for review or CI",
    "draft": "Drafts",
}


def inbox_group(item):
    actor = item["next_actor"]
    if actor == "author":
        return "draft" if item["draft"] else "author"
    if actor == "maintainer" and "CHECK_WORKFLOW" in item["actions"]:
        return "maintainer"
    if actor == "investigator" or item["partial"] or any(a.startswith("VERIFY_") for a in item["actions"]):
        return "investigate"
    if actor in ("reviewer", "ci"):
        return "waiting"
    return "maintainer"


def inbox_report(limit, demo=False):
    if demo:
        sample = demo_queue(4)
        viewer, total, items = "example", sample["total"], sample["items"][:limit]
        for item in items:
            if item["number"] in (10, 9):
                item["url"] = item["url"].replace("example/widgets", "example/tools")
                item["issues"] = []
                # The repository demo grouped failures using annotations.
                # The inbox never reads or compares them across projects.
                item["next_actor"], item["next_step"] = next_step(item)
    else:
        viewer, total, prs = queue_pages(None, limit, INBOX_QUERY)
        pins = queue_pins(prs)
        items = [queue_item(pr) for pr in prs]
        login, count, current = queue_pages(None, limit, INBOX_PINS)
        if login != viewer or total != count or pins != queue_pins(current):
            raise Problem("QUEUE_MOVED", "Account or open PRs changed. Run a fresh scan.")
    groups = {name: [] for name in INBOX_GROUPS}
    for item in items:
        ref = resolve(item["url"])
        item["repository"] = f"{ref['owner']}/{ref['repo']}"
        item.pop("failures")  # Per-job data is only needed for repo annotation grouping.
        groups[inbox_group(item)].append(item)
    return dict(viewer=viewer, demo=demo, total=total, scanned=len(items),
                truncated=len(items) < total, groups=groups)


def display_title(title):
    return title if len(title) <= 80 else title[:79] + "…"


def render_inbox(data):
    prefix = "[DEMO] " if data["demo"] else ""
    pull_requests = "PR" if data["total"] == 1 else "PRs"
    print(f"{prefix}@{data['viewer']} | {data['scanned']}/{data['total']} open {pull_requests}")
    if data["truncated"]:
        omitted = data["total"] - data["scanned"]
        omitted_pull_requests = "PR" if omitted == 1 else "PRs"
        print(f"Limited scan. {omitted} open {omitted_pull_requests} outside this scan.")
    elif data["total"] == 0:
        # Only a complete scan reaches here; errors raise before rendering.
        print(f"No open authored PRs found for @{data['viewer']}.")
    for key, label in INBOX_GROUPS.items():
        group = data["groups"][key]
        if not group:
            continue
        print(f"\n{label} ({len(group)})")
        for item in group:
            print(f"  {item['repository']}#{item['number']} @{item['head'][:7]} · {display_title(item['title'])}")
            gaps = " · partial " + ", ".join(item["partial"]) if item["partial"] else ""
            ci = item["ci"]
            if ci == "UNKNOWN":
                if not sum(item["counts"].values()):
                    ci += " (no checks)"
                elif item["skipped"] or item["neutral"]:
                    ci += f" ({item['skipped']} skipped, {item['neutral']} neutral)"
            elif ci == "FAIL" and failure_counts(item):
                ci += f" ({failure_counts(item)})"
            # Same hint as the repository view: only when the live base tip is known and moved.
            print(f"    {item['next_step']} · CI {ci} · {item['merge_state']}{base_label(item)}{gaps}")
            print(f"    {item['url']}")
            render_evidence(item, "    ")


def render_evidence(item, indent):
    if item["first_failure"]:
        print(indent + job_label(item))
    if "ADDRESS_CHANGES" in item["actions"]:
        print(indent + change_request_label(item))
    if item["unresolved_threads"]:
        print(indent + thread_label(item))
    if item.get("workflow_actions"):
        print(indent + workflow_label(item))


def render_queue(data):
    def numbers(group):
        return " ".join(f"#{n}" for n in group["prs"])

    prefix = "[DEMO] " if data["demo"] else ""
    counts = " · ".join(f"{data['counts'][k]} {k.lower()}" for k in ORDER)
    print(f"{prefix}{data['repository']} | {data['scanned']}/{data['total']} open | {counts}")
    if data["truncated"]:
        omitted = data["total"] - data["scanned"]
        pull_requests = "PR" if omitted == 1 else "PRs"
        print(f"Limited scan. {omitted} {pull_requests} outside this scan. "
              "Groups cover only the PRs shown.")
    if data["annotations_partial"]:
        print("Failure annotations incomplete. Check the individual jobs.")
    for group in data["shared_failures"]:
        print(f"  {group['label']} · {numbers(group)}")
        # Job URLs were validated when the checks were read; take the first usable one.
        link = next((e["url"] for e in group["examples"] if e["url"]), None)
        if link:
            print("    " + link)
    for issue in data["shared_issues"]:
        print(f"  Compare {numbers(issue)} · {issue['url']}")
    for item in data["items"]:
        gaps = " | partial " + ", ".join(item["partial"]) if item["partial"] else ""
        print(f"#{item['number']} @{item['head'][:7]} | {display_title(item['title'])}")
        failures = failure_counts(item)
        detail = f" · {failures}" if failures else ""
        print(f"  CI {item['ci']}{detail} · {item['merge_state']} | {item['next_actor']} · "
              f"{item['next_step']}{base_label(item)}{gaps}")
        render_evidence(item, "  ")


# Diff two saved reports locally. Restrict output to the fields below, never copy
# whole input objects, titles, command lines, annotations or provider URLs.
MAX_REPORT_BYTES = 8 * 1024 * 1024
SUMMARY_FIELDS = ("state", "draft", "base", "base_sha", "target_sha", "ci", "rollup",
                  "counts", "skipped", "neutral", "first_failure", "review", "review_requests",
                  "unresolved_threads", "mergeable", "merge_state")


def read_report(path, side):
    """Load one saved report. `side` ("before" or "after") is the only detail an error names."""
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate key")
        return result

    try:
        if path == "-":
            raw = sys.stdin.buffer.read(MAX_REPORT_BYTES + 1)
        else:
            info = os.stat(path)
            if (not stat.S_ISREG(info.st_mode) or info.st_size > MAX_REPORT_BYTES or
                    getattr(info, "st_flags", 0) & getattr(stat, "SF_DATALESS", 0x40000000)):
                raise ValueError("expected a local regular file")
            with open(path, "rb") as stream:
                raw = stream.read(MAX_REPORT_BYTES + 1)
        if len(raw) > MAX_REPORT_BYTES:
            raise ValueError("report too large")
        return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
    except (OSError, ValueError, RecursionError):
        raise Problem("INVALID_REPORT", f"Could not read the {side} report. "
                      "Use readable local JSON reports up to 8 MiB each.") from None


def natural(n):
    return type(n) is int and n >= 0


def valid_sha(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value)


def job_map(jobs, failed_only=False):
    """Keep duplicate names separate by ID and classic statuses separate from checks."""
    validate(isinstance(jobs, list) and len(jobs) <= (100 if failed_only else 1000))
    by_name, ids = defaultdict(dict), set()
    for job in jobs:
        uid, kind, name = job["id"], job["kind"], job["name"]
        validate(printable(uid) and uid not in ids and kind in ("CheckRun", "StatusContext"))
        validate(printable(name) and printable(job["result"]) and type(job["required"]) is bool)
        validate(job["decision"] in ORDER)
        if failed_only:
            validate(kind == "CheckRun" and job["result"] == "FAILURE" and job["decision"] == "FAIL")
        ids.add(uid)
        by_name[kind, name][uid] = job["result"]
    return by_name


def job_signals(item):
    jobs = item["jobs"]
    by_name = job_map(jobs)
    validate(isinstance(item["missing"], list) and all(printable(n) for n in item["missing"]))
    passing = item["decision"] == "PASS"
    if passing:
        validate(jobs and not item["missing"] and verdict(item["rollup"]) == "PASS")
        validate(all(job["decision"] == verdict(job["result"]) == "PASS" for job in jobs))
    required = set(item["missing"]) | {job["name"] for job in jobs if job["required"]}
    validate(Counter(job["decision"] for job in jobs) ==
             Counter({k: v for k, v in item["counts"].items() if v}))
    validate(isinstance(item["groups"], list))
    groups = []
    for group in item["groups"]:
        prefix, expected = group["prefix"], group["expected"]
        validate(printable(prefix) and natural(expected) and 1 <= expected <= 1000)
        # Even older reports without derived counts must satisfy each group to pass.
        if passing or "matched" in group or "distinct" in group:
            names = [job["name"] for job in jobs if job["name"].startswith(prefix)]
            distinct = len(set(names))
            if passing:
                validate(len(names) == distinct == expected)
            if "matched" in group:
                validate(natural(group["matched"]) and group["matched"] == len(names))
            if "distinct" in group:
                validate(natural(group["distinct"]) and group["distinct"] == distinct)
        groups.append([prefix, expected])
    fields = dict(ci=item["decision"], rollup=item["rollup"], counts=item["counts"],
                  required=sorted(required), expected_groups=sorted(groups))
    return fields, by_name


def summary_signals(item, limits):
    validate(isinstance(item["actions"], list) and all(printable(s) for s in item["actions"]))
    validate(item["state"] in ("OPEN", "CLOSED", "MERGED") and type(item["draft"]) is bool)
    validate(printable(item["base"]) and valid_sha(item["base_sha"]))
    validate(item.get("target_sha") is None or valid_sha(item["target_sha"]))
    if "target_sha" not in item:
        limits.add("target_sha unavailable in older report")
    validate(item["mergeable"] in ("MERGEABLE", "CONFLICTING", "UNKNOWN"))
    validate(printable(item["merge_state"]) and natural(item["review_requests"]))
    validate(item["review"] in (None, "APPROVED", "CHANGES_REQUESTED", "REVIEW_REQUIRED"))
    validate(item["first_failure"] is None or printable(item["first_failure"]))
    validate(natural(item["skipped"]) and natural(item["neutral"]) and
             item["skipped"] + item["neutral"] <= item["counts"]["UNKNOWN"])
    fields = {k: item[k] for k in SUMMARY_FIELDS if k != "target_sha" or k in item}
    if "cancelled" in item:
        validate(natural(item["cancelled"]) and item["cancelled"] <= item["counts"]["FAIL"])
        fields["cancelled"] = item["cancelled"]
    count = item["unresolved_threads"]
    validate(count is None or (natural(count) and count <= 100))
    # A zero count in a legacy report still identifies the empty set.
    ids = item.get("unresolved_thread_ids", [] if count == 0 else None)
    if count is None:
        validate(ids is None)
        limits.add("incomplete review threads")
    elif ids is None and "unresolved_thread_ids" not in item:
        limits.add("unresolved thread IDs unavailable")
    else:
        validate(isinstance(ids, list) and len(ids) == count and all(printable(uid) for uid in ids))
        fields["unresolved_thread_ids"] = set(ids)
        validate(len(fields["unresolved_thread_ids"]) == count)
    if "outdated_thread_ids" in item:
        outdated = item["outdated_thread_ids"]
        if count is None:
            validate(outdated is None)
        else:
            validate(ids is not None and isinstance(outdated, list) and len(outdated) <= count and
                     all(printable(uid) for uid in outdated))
            subset = set(outdated)
            validate(len(subset) == len(outdated) and subset <= fields["unresolved_thread_ids"])
            fields["outdated_thread_ids"] = subset
    elif count and ids is not None:
        limits.add("outdated thread status unavailable")
    active = item["state"] == "OPEN" and item["review"] == "CHANGES_REQUESTED"
    commits = item.get("change_request_commits")
    if commits is None:
        if active:
            limits.add("incomplete reviews")
    else:
        validate(isinstance(commits, list) and len(commits) <= 10 and
                 bool(commits) == active and all(valid_sha(oid) for oid in commits))
        validate(commits == sorted(set(commits)))
        fields["change_request_commits"] = commits
    runs = item.get("workflow_actions")
    if runs is None:
        if item["state"] == "OPEN" and ("workflow_actions" in item or not sum(item["counts"].values())):
            limits.add("workflow evidence unavailable")
    else:
        validate(isinstance(runs, list) and len(runs) <= 10)
        validate(not runs or (item["state"] == "OPEN" and "CHECK_WORKFLOW" in item["actions"]))
        pairs = {}
        for run in runs:
            match = run_url(item["url"], run["url"])
            validate(match and natural(run["attempt"]) and run["attempt"] > 0)
            uid = int(match[1])
            validate(uid not in pairs)
            pairs[uid] = run["attempt"]
        fields["workflow_actions"] = [[uid, pairs[uid]] for uid in sorted(pairs)]
    return fields


def report_side(data):
    """Validate a single saved CLI result, including the identity of every queue entry."""
    validate(isinstance(data, dict) and "error" not in data and type(data["demo"]) is bool)
    mode = "repo" if "items" in data else "pr" if "jobs" in data else "brief"
    repo, limits, rows = None, set(), {}
    if mode == "repo":
        repo, items, total = data["repository"], data["items"], data["total"]
        validate(re.fullmatch(REPO, repo) and repo.split("/")[1] not in (".", ".."))
        validate(isinstance(items, list) and natural(data["scanned"]) and natural(total))
        validate(data["scanned"] == len(items) <= min(total, 100) and (items or total == 0))
        validate(data["truncated"] is (len(items) < total))
        validate(type(data["annotations_partial"]) is bool)
        if data["truncated"]:
            limits.add("limited PR scan")
        if data["annotations_partial"]:
            limits.add("incomplete failure annotations")
    else:
        items, total = [data], 1
    for item in items:
        ref = resolve(item["url"])
        project = ref["owner"] + "/" + ref["repo"]
        n = ref["number"]
        repo = repo or project
        validate(repo.lower() == project.lower() and n not in rows)
        validate(item["url"] == f"https://github.com/{project}/pull/{n}")
        validate(item["demo"] is data["demo"] and valid_sha(item["head"]))
        validate(item["rollup"] is None or printable(item["rollup"]))
        counts = item["counts"]
        validate(isinstance(counts, dict) and set(counts) == set(ORDER))
        validate(all(natural(x) for x in counts.values()) and sum(counts.values()) <= 1000)
        if mode == "pr":
            fields, jobs = job_signals(item)
        else:
            fields, jobs = summary_signals(item, limits), {}
        validate(fields["ci"] in ORDER)
        if mode == "repo":
            validate(type(item["number"]) is int and item["number"] == n and item["state"] == "OPEN")
            validate(isinstance(item["partial"], list))
            validate(all(gap in ("checks", "issues", "threads", "workflows", "reviews") for gap in item["partial"]))
            validate_issues(item["issues"])
            fields["issues"] = sorted(item["issues"])
            jobs = job_map(item["failures"], failed_only=True)
            validate(len(item["failures"]) <= counts["FAIL"] - item.get("cancelled", 0))
            fields["partial"] = sorted(item["partial"])
            limits.update("incomplete " + gap for gap in item["partial"])
        rows[n] = (dict(head=item["head"], **fields), jobs)
    return mode, repo, rows, total, sorted(limits)


def changed_jobs(before, after):
    updates = []
    for kind, name in sorted(before.keys() | after.keys()):
        previous = before.get((kind, name), {})
        current = after.get((kind, name), {})
        if previous != current:
            same_ids = previous.keys() == current.keys()
            old, new = sorted(previous.values()), sorted(current.values())
            updates.append(dict(kind=kind, name=name, before=old, after=new,
                                ids_changed=not same_ids, results_reassigned=same_ids and old == new))
    return updates


def report_diff(first, second):
    try:
        mode, repo, old, old_total, old_limits = report_side(first)
        new_mode, new_repo, new, new_total, new_limits = report_side(second)
    except (Problem, TypeError, ValueError, KeyError, IndexError, AttributeError):
        raise Problem("INVALID_REPORT", "Expected two valid oss-triage reports.") from None
    if (mode != new_mode or repo.lower() != new_repo.lower() or first["demo"] != second["demo"]
            or (mode != "repo" and old.keys() != new.keys())):
        raise Problem("INCOMPATIBLE_REPORTS", "Match the report type, repository, PR and demo mode.")
    changes = []
    for number in sorted(old.keys() | new.keys(), reverse=True):
        entry = dict(number=number, url=f"https://github.com/{new_repo}/pull/{number}")
        if number not in old or number not in new:
            # Even a full scan cannot distinguish a closure, a merge or a visibility change.
            status = "entered_scan" if number in new else "left_scan"
            fields, _ = new[number] if number in new else old[number]
            changes.append(dict(entry, status=status, head=fields["head"]))
            continue
        a, old_jobs = old[number]
        b, new_jobs = new[number]
        fields = {key: dict(before=a[key], after=b[key]) for key in a if key in b and a[key] != b[key]}
        jobs = changed_jobs(old_jobs, new_jobs)
        if fields or jobs:
            # Compare identities locally, but only expose counts in a shared diff.
            threads = fields.pop("unresolved_thread_ids", None)
            if threads:
                previous, current = threads["before"], threads["after"]
                entry["threads"] = dict(added=len(current - previous), removed=len(previous - current))
            outdated = fields.pop("outdated_thread_ids", None)
            if outdated:
                # A newly visible or resolved thread has no comparable prior or later line.
                retained = a["unresolved_thread_ids"] & b["unresolved_thread_ids"]
                was = outdated["before"] & retained
                now = outdated["after"] & retained
                if was != now:
                    entry["thread_status"] = dict(became_outdated=len(now - was), became_current=len(was - now))
            changes.append(dict(entry, status="changed", head=b["head"], fields=fields, jobs=jobs))
    return dict(mode=mode, repository=new_repo, number=None if mode == "repo" else next(iter(new)),
                demo=second["demo"], changes=changes,
                unchanged=len(old.keys() | new.keys()) - len(changes),
                before=dict(scanned=len(old), total=old_total), after=dict(scanned=len(new), total=new_total),
                limited=bool(old_limits or new_limits), limits=dict(before=old_limits, after=new_limits))


def review_delta(before, after):
    """Compare saved briefs. Only a snapshot producer can supply parent evidence."""
    diff = report_diff(before, after)
    if diff["mode"] != "brief":
        raise Problem("INCOMPATIBLE_REPORTS", "Review Delta needs two saved brief reports.")

    def snapshot_fields(item, side):
        limits = diff["limits"][side]
        if item.get("target_sha") is None and "target_sha" in item:
            limits.append("target tip unknown")
        if item.get("partial"):
            limits.append("partial snapshot")
        if "workflow_actions" not in item and item["state"] == "OPEN" and sum(item["counts"].values()):
            limits.append("workflow evidence unavailable")
        if item["state"] == "OPEN":
            if item["mergeable"] == "UNKNOWN":
                limits.append("mergeability unknown")
            if item["merge_state"] == "UNKNOWN" or "VERIFY_MERGE_STATE" in item["actions"]:
                limits.append("merge state unknown")
        if item["ci"] == "UNKNOWN":
            limits.append("CI unknown")
        if item["review"] is None:
            limits.append("review decision unknown")
        # Brief has no user-specified job requirements. The rollup can still
        # fail or be pending even when every visible job has passed.
        states = {name for name, count in item["counts"].items() if count} or {"UNKNOWN"}
        states.add(verdict(item["rollup"]))
        expected = next(name for name in ORDER if name in states)
        if ((item["ci"] != expected and item["ci"] != "UNKNOWN") or
                (item["first_failure"] and not item["counts"]["FAIL"])):
            raise Problem("INVALID_REPORT", "CI disagrees with the saved counts or rollup.")
        keys = ("head", "base", "base_sha", "target_sha", "ci", "counts", "rollup", "review",
                "change_request_commits", "unresolved_threads", "state", "draft",
                "mergeable", "merge_state", "review_requests")
        summary = {k: item.get(k) for k in keys}
        runs = item.get("workflow_actions")
        summary["workflow_action_required"] = None if runs is None else bool(runs)
        return summary

    old = snapshot_fields(before, "before")
    new = snapshot_fields(after, "after")
    moved = old["head"] != new["head"]
    base_changed = old["base"] != new["base"] or old["base_sha"] != new["base_sha"]
    if not base_changed:
        tips = old["target_sha"], new["target_sha"]
        base_changed = None if None in tips else tips[0] != tips[1]
    commit = after.get("head_commit")
    direct = (isinstance(commit, dict) and commit.get("oid") == new["head"]
              and commit.get("parents") == [old["head"]])
    compare = None
    if moved and not direct:
        diff["limits"]["after"].append("ancestry unknown")
    limited = any(diff["limits"].values())
    if moved and direct and not limited and not base_changed:
        compare = f"https://github.com/{diff['repository']}/compare/{old['head']}...{new['head']}"

    if new["state"] != "OPEN":
        action = "Check the PR timeline for its final disposition."
    elif base_changed or (moved and limited):
        action = "Re-review the full Files changed tab on the PR against the current base."
    elif limited:
        action = "Verify the incomplete signals on the PR before resuming review."
    elif compare:
        action = "Review the new commit in the comparison below."
    elif new["workflow_action_required"]:
        action = "Inspect the workflow requiring attention on the current head."
    elif new["unresolved_threads"]:
        action = "Revisit unresolved review threads on the PR."
    elif new["mergeable"] == "CONFLICTING":
        action = f"Resolve conflicts with {short(new['base'])} before resuming review."
    elif new["ci"] in ("WAIT", "FAIL"):
        action = "Inspect the current head’s checks on the PR."
    elif new["merge_state"] == "BLOCKED":
        action = "Check GitHub’s merge requirements on the PR."
    else:
        action = "Check the PR conversation for replies since the baseline."
    # report_diff has already removed raw thread IDs. Keep membership and
    # position changes even when the total number of open threads is stable.
    delta = diff["changes"][0] if diff["changes"] else {}
    return dict(mode="review-delta", demo=diff["demo"], url=after["url"], baseline=old, current=new,
                changed=bool(delta), changed_fields=sorted(delta.get("fields", {})),
                threads=delta.get("threads"), thread_status=delta.get("thread_status"),
                limited=limited, limits=diff["limits"],
                head_changed=moved, base_changed=base_changed, compare_url=compare, recommendation=action)


def render_review_delta(data, workflow=None):
    """Print a Review Delta. `workflow` is terminal-only wording from workflow_change()."""
    old, new = data["baseline"], data["current"]
    width = prefix_width([s[k] for s in (old, new) for k in ("base_sha", "target_sha") if s[k]])

    def base(s):
        tip = s["target_sha"]
        branch = s["base"] if old["base"] != new["base"] else short(s["base"])
        return f"{branch} @{s['base_sha'][:width]} (tip {tip[:width] if tip else 'unknown'})"

    def checks(s):
        total = sum(s["counts"].values())
        summary = f"{s['counts']['PASS']}/{total} passed" if total else "no checks reported"
        # Distinct rollups such as ERROR and FAILURE can share one CI verdict.
        hidden_change = old["ci"] == new["ci"] and "rollup" in data["changed_fields"]
        if hidden_change or (s["ci"] != "PASS" and total and s["counts"]["PASS"] == total):
            summary += " · rollup " + short(s["rollup"] or "unknown")
        return f"{s['ci']} · {summary}"

    print(("[DEMO] " if data["demo"] else "") + "Review Delta · " + data["url"])
    if new["state"] != "OPEN" or new["draft"]:
        print("Status       " + ("Draft" if new["state"] == "OPEN" else new["state"]))
    print("Baseline     " + old["head"])
    print("Current      " + new["head"])
    base_update = " → " + base(new) if data["base_changed"] or base(old) != base(new) else ""
    print("Base         " + base(old) + base_update)
    if not data["head_changed"]:
        print("Scope        Same head")
    elif data["compare_url"]:
        print("Scope        Snapshot lists the baseline as the sole parent")
    else:
        print("Scope        Head changed · changed files unknown")
    print("Earlier CI   " + checks(old))
    print("Current CI   " + checks(new))
    if new["workflow_action_required"]:
        print("             Workflow action required on the current head")
    elif old["workflow_action_required"] and new["workflow_action_required"] is False:
        print("             Earlier workflow action no longer observed")
    decision = new["review"] or "unknown"
    previous = (old["review"] or "unknown") + " → " if old["review"] != new["review"] else ""
    print(f"Review       {previous}{decision} at capture")
    if decision == "APPROVED":
        print("             Approval commit unknown")
    elif decision == "CHANGES_REQUESTED":
        commits = new["change_request_commits"]
        if commits and len(commits) > 1:
            width = prefix_width(commits + [old["head"], new["head"]])
            commits = [oid[:width] for oid in commits]
        print("             Changes requested on " + (", ".join(commits) if commits else "unknown commit"))
    # Reuse the diff's wording for changes that the head and CI lines omit.
    fields = {k: dict(before=old[k], after=new[k]) for k in data["changed_fields"]
              if k in ("mergeable", "merge_state", "review_requests", "unresolved_threads", "draft", "state")}
    details = dict(fields=fields, jobs=[], threads=data["threads"])
    if data["thread_status"]:
        details["thread_status"] = data["thread_status"]
    changes = []
    if fields or data["threads"] or data["thread_status"]:
        changes.append(describe_delta(details, "brief")[0])
    # Highlight changes that can leave the visible totals unchanged.
    if ("counts" in data["changed_fields"] and old["counts"]["PASS"] == new["counts"]["PASS"]
            and sum(old["counts"].values()) == sum(new["counts"].values())):
        changes.append(format_change("counts", dict(before=old["counts"], after=new["counts"])))
    for key in ("first_failure", "cancelled", "skipped", "neutral", "change_request_commits"):
        if key in data["changed_fields"]:
            changes.append(key.replace("_", " "))
    if "workflow_actions" in data["changed_fields"] and all(
            s["workflow_action_required"] for s in (old, new)):
        changes.append(workflow or "workflow runs or attempts")
    if changes:
        print("Changed      " + " · ".join(changes))
    # A transition to either conflict signal is already visible on the Changed line.
    conflict = {"mergeable": "CONFLICTING", "merge_state": "DIRTY"}
    signals = {key for key, value in conflict.items() if new[key] == value}
    if signals and signals.isdisjoint(fields):
        print("Merge        Conflict at capture")
    if new["unresolved_threads"] and "unresolved_threads" not in fields and not data["threads"]:
        print(f"Threads      {new['unresolved_threads']} unresolved")
    for side, limits in data["limits"].items():
        if limits:
            print(f"Limited {side} · " + ", ".join(limits))
    print("Next         " + data["recommendation"])
    if data["compare_url"]:
        print(data["compare_url"])


def workflow_pairs(item):
    """[run ID, attempt] pairs of a brief that report_side has already validated, or None."""
    runs = item.get("workflow_actions")
    if runs is None:
        return None
    return {int(run_url(item["url"], run["url"])[1]): run["attempt"] for run in runs}


def workflow_change(before, after):
    """Terminal wording for workflows that require action in both saved briefs.

    The briefs list only the runs that block the PR, not its whole run history, so a run ID
    missing from the baseline may still have existed then. Same runs with only higher attempts
    read as new attempts, and no shared run ID as a different run requiring action; any mix,
    a lower attempt or missing evidence keeps the generic wording.
    """
    old, new = workflow_pairs(before), workflow_pairs(after)
    if not old or not new:
        return None
    if old.keys() == new.keys() and all(new[uid] >= old[uid] for uid in old):
        retried = sum(new[uid] > old[uid] for uid in old)
        if retried:
            return "new workflow attempt" + ("s" if retried > 1 else "")
    elif old.keys().isdisjoint(new):
        if len(new) > 1:
            return "different workflow runs now require action"
        return "different workflow run now requires action"
    return None


def example_review_delta():
    source, context = demo_snapshot(brief=True)
    context.update(mergeable="MERGEABLE", merge_state="CLEAN", review="APPROVED",
                   review_requests=0)
    first = brief_report(report(source, set(), True, []), context)
    head = "3" * 40
    second = dict(first, head=head, head_commit=dict(oid=head, parents=[first["head"]]))
    return review_delta(first, second)


def example_diff():
    before, after = demo_queue(4), demo_queue(4)
    fixed = after["items"][0]
    fixed.update(ci="PASS", rollup="SUCCESS", first_failure=None, failures=[],
                 counts=dict(PASS=4, FAIL=0, UNKNOWN=0, WAIT=0), actions=["REVIEW_REQUESTED"])
    after["items"][-1].update(mergeable="MERGEABLE", merge_state="CLEAN", actions=["REVIEW_REQUESTED"])
    for row in after["items"]:
        row["next_actor"], row["next_step"] = next_step(row)
    return report_diff(before, group_queue("example/widgets", 4, after["items"], {}, False, demo=True))


def format_change(key, values):
    before, after = values["before"], values["after"]
    if key == "counts":
        return ", ".join(f"{k.lower()} {before[k]} → {after[k]}" for k in ORDER if before[k] != after[k])
    if key == "change_request_commits":
        width = prefix_width(before + after)

        def revisions(commits):
            return ", ".join(s[:width] for s in commits) or "none"
        return f"requested changes on {revisions(before)} → {revisions(after)}"
    if key == "workflow_actions":
        def runs(values):
            return ", ".join(f"run {uid} attempt {n}" for uid, n in values) or "none observed"
        return f"action required on head {runs(before)} → {runs(after)}"
    label = {"base_sha": "base SHA", "target_sha": "target SHA", "ci": "CI",
             "merge_state": "merge", "mergeable": "mergeability", "review_requests": "requests",
             "unresolved_threads": "open threads"}.get(key, key.replace("_", " "))
    if key in ("head", "base_sha", "target_sha"):
        width = next(n for n in range(7, 41) if (before or "")[:n] != (after or "")[:n])
        before, after = (before or "")[:width], (after or "")[:width]

    def describe(value):
        if value is None or value == "":
            return "unknown" if key in ("unresolved_threads", "target_sha") else "none"
        if key in ("mergeable", "review"):
            return value.lower().replace("_", " ")
        if isinstance(value, list):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    return f"{label} {describe(before)} → {describe(after)}"


def describe_delta(item, mode):
    fields = item["fields"]
    # Avoid repeating the rollup, first failure and removed failed jobs after CI recovers.
    redundant = {"rollup"} if "ci" in fields else set()
    recovered = fields.get("ci", {}).get("after") == "PASS"
    if recovered:
        redundant.update(("first_failure", "counts"))
    if "mergeable" in fields and fields.get("merge_state", {}).get("after") == "CLEAN":
        redundant.add("merge_state")
    parts = [format_change(k, v) for k, v in fields.items() if k not in redundant]
    threads = item.get("threads")
    if threads and threads["added"] and threads["removed"]:
        parts.append(f"unresolved threads +{threads['added']} / -{threads['removed']}")
    if "thread_status" in item:
        for status in ("outdated", "current"):
            count = item["thread_status"]["became_" + status]
            if count:
                noun = "thread" if count == 1 else "threads"
                parts.append(f"{count} open {noun} became {status}")
    if recovered and "counts" in fields:
        counts = fields["counts"]["after"]
        parts.append(f"{counts['PASS']}/{sum(counts.values())} passed")
    # A new revision often replaces every job. Keep pure ID churn in JSON in that case.
    jobs = [job for job in item["jobs"]
            if not (recovered and mode == "repo")
            and not ("head" in fields and job["ids_changed"] and job["before"] == job["after"])]
    return " · ".join(parts) or "Check results changed", jobs


def render_diff(data):
    prefix = "[DEMO] " if data["demo"] else ""
    counts = Counter(item["status"] for item in data["changes"])
    summary = [f"{counts['changed']} changed", f"{data['unchanged']} unchanged"]
    for key in ("entered_scan", "left_scan"):
        if counts[key]:
            summary.append(f"{counts[key]} {key.replace('_', ' ')}")
    subject = data["repository"]
    if data["mode"] == "repo":
        scans = [f"{s['scanned']}/{s['total']}" for s in (data["before"], data["after"])]
        subject += " | " + " → ".join(dict.fromkeys(scans)) + " open"
    else:
        subject += f"#{data['number']}"
    print(prefix + subject + " | " + " · ".join(summary))
    for side, limits in data["limits"].items():
        if limits:
            print(f"  Limited {side} · " + ", ".join(limits))
    for item in data["changes"]:
        fields = item.get("fields", {})
        ref = f"#{item['number']}"
        if "head" not in fields:
            ref += " @" + item["head"][:7]
        if item["status"] != "changed":
            print(f"{ref} | " + item["status"].replace("_", " "))
            continue
        summary, jobs = describe_delta(item, data["mode"])
        print(f"{ref} | {summary}")
        for job in jobs[:8]:
            absent = "not in failures" if data["mode"] == "repo" else "absent"
            old, new = (", ".join(job[side]) or absent for side in ("before", "after"))
            change = f"{old} → {new}"
            if job["results_reassigned"]:
                change = "results changed across jobs with the same name"
            elif job["ids_changed"] and job["before"] and job["after"]:
                change += " · different IDs"
            print(f"  {job['kind']} {job['name']} | {change}")
        if len(jobs) > 8:
            print(f"  {len(jobs) - 8} more job changes · use --json for the full list")


def parse(argv):
    json_only = Parser(add_help=False, allow_abbrev=False)
    json_only.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                           help="write a machine-readable report")
    common = Parser(add_help=False, allow_abbrev=False, parents=[json_only])
    common.add_argument("--demo", action="store_true", default=argparse.SUPPRESS,
                        help="use the built-in offline example")
    parser = Parser(prog=PROGRAM, parents=[common], allow_abbrev=False,
                    description=f"Read GitHub PRs. Try {PROGRAM} 'owner/repo#123' or repo --demo.",
                    epilog="Exit 0 no detected issue, 1 error, 2 attention or diff changes/limits, 3 head mismatch.")
    parser.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    commands = parser.add_subparsers(required=True, dest="command")

    def command(name, description, parent=common):
        sub = commands.add_parser(name, parents=[parent], allow_abbrev=False,
                                  help=description, description=description)
        sub.hint = f"{PROGRAM} {name}"
        return sub

    command("doctor", "Check the runtime and gh login, or try --demo offline.")
    inbox = command("inbox", "Triage your open PRs across repositories, grouped by next step.")
    inbox.add_argument("--limit", type=int, default=50, help="recently updated PRs, 1–100 (default 50)")
    repo = command("repo", "Group open PRs by shared issues and CI failures, with next steps.")
    repo.add_argument("target", nargs="?", help="OWNER/REPO. Omit for --demo.")
    repo.add_argument("--limit", type=int, default=50, help="newest open PRs, 1–100 (default 50)")
    for name, help_text in (
        ("diff", "Compare two saved JSON reports offline. Use - for one piped input."),
        ("review-delta", "Revisit a PR offline using two saved brief reports. Use - for one piped input."),
    ):
        diff = command(name, help_text)
        diff.epilog = "Exit 0 unchanged, 1 invalid input, 2 changes or incomplete coverage."
        diff.add_argument("before", nargs="?", help="earlier report")
        diff.add_argument("after", nargs="?", help="later report")
    query = command("query", "Print the fixed read-only GraphQL query and variables offline.",
                    parent=json_only)
    # Recognize --demo only to reject it with the same query help hint in either position.
    query.add_argument("--demo", action="store_true", default=argparse.SUPPRESS,
                       help=argparse.SUPPRESS)
    query.add_argument("target", help="PR URL or OWNER/REPO#NUMBER")
    brief = command("brief", "One-line PR triage. The command name is optional.")
    pr = command("pr", "Read CI only. Use --sha and repeat --require NAME.")
    for mode in (brief, pr):
        mode.add_argument("target", nargs="?", help="PR URL or OWNER/REPO#NUMBER. Omit for --demo.")
        mode.add_argument("--sha", help="require this head SHA or 7–40 character hex prefix")
    pr.add_argument("--require", action="append", default=[], metavar="NAME",
                    help="verify an exact job name, including matrix parameters")
    pr.add_argument("--expect-prefix", action="append", default=[], nargs=2,
                    metavar=("PREFIX", "COUNT"),
                    help="require exactly COUNT checks with distinct names starting with PREFIX")
    pr.add_argument("--all", action="store_true", help="also print every successful check")
    first = next((a for a in argv if a not in ("--json", "--demo")), None)
    if first not in ("pr", "repo", "inbox", "diff", "review-delta", "doctor", "brief", "query",
                     "--help", "-h", "--version"):
        # The command name was not typed, so keep the general hint.
        brief.hint = None
        argv = ["brief", *argv]
    args = parser.parse_args(argv)
    args.demo = getattr(args, "demo", False)
    if args.command == "inbox" and not 1 <= args.limit <= 100:
        raise Problem("USAGE", "Use an inbox limit from 1 to 100.")
    if args.command == "repo":
        if not 1 <= args.limit <= 100 or bool(args.target) == args.demo:
            raise Problem("USAGE", "Give OWNER/REPO or --demo and a limit from 1 to 100.")
        if not args.demo and (not re.fullmatch(REPO, args.target) or
                              args.target.split("/")[1] in (".", "..")):
            raise Problem("INVALID_REPO", "Use OWNER/REPO.")
    if args.command in ("diff", "review-delta"):
        if (args.demo and args.before is not None) or (not args.demo and
                (args.after is None or args.before == args.after == "-")):
            raise Problem("USAGE", f"Use {args.command} BEFORE AFTER or {args.command} --demo. "
                          "Only one input may be -.")
    if args.command == "query" and args.demo:
        query.error("query needs a real target")
    if args.command in ("pr", "brief"):
        if bool(args.target) == args.demo or (args.demo and args.sha is not None):
            raise Problem("USAGE", "Give a PR target, or use --demo without a target or SHA.")
        if args.sha is not None and not re.fullmatch("[0-9a-fA-F]{7,40}", args.sha):
            raise Problem("INVALID_SHA", "Expected 7 to 40 hexadecimal characters.")
    if args.command == "pr":
        if not all(printable(name) for name in args.require):
            raise Problem("INVALID_JOB", "Use an exact printable job name.")
        for prefix, n in args.expect_prefix:
            if not printable(prefix) or not re.fullmatch(r"[1-9][0-9]{0,3}", n) or int(n) > 1000:
                raise Problem("USAGE", "Use --expect-prefix PREFIX COUNT with a count of 1 to 1000.")
    return args


def render(data, show_all=False):
    if "error" in data:
        print(data["error"], data["message"])
        if "head" in data:
            print(f"  expected {data['expected']}  current {data['head']}")
        return
    if "query" in data:
        print(data["query"])
        print(json.dumps(data["variables"]))
        return
    if data.get("mode") == "review-delta":
        render_review_delta(data)
        return
    if "changes" in data:
        render_diff(data)
        return
    if "viewer" in data:
        render_inbox(data)
        return
    if "items" in data:
        render_queue(data)
        return
    prefix = "[DEMO] " if data["demo"] else ""
    if "actions" in data:
        print(prefix + brief_line(data))
        return
    if "version" in data:
        print(f"{prefix}{PROGRAM} {VERSION}  Python {data['python']}  "
              f"{data['endpoint']}  {data.get('login', 'built-in example')}")
        return
    counts = data["counts"]
    print(f"{prefix}{data['decision']}  {data['url']}  @ {data['head']}")
    print(f"GitHub {data['rollup'] or 'NO ROLLUP'}  |  {counts['PASS']} passed, "
          f"{counts['FAIL']} failed, {counts['WAIT']} pending, {counts['UNKNOWN']} inconclusive")
    if not data["jobs"]:
        print("  No checks reported for this head.")
    for group in data["groups"]:
        print(f"  {group['prefix']!r}  {group['matched']} matched, "
              f"{group['distinct']} distinct, {group['expected']} expected"
              f"{prefix_mismatch(group)}")
    for name in data["missing"]:
        print(f"  MISSING         {name}")
    hid_passing_checks = False
    for job in data["jobs"]:
        if show_all or job["required"] or job["decision"] != "PASS":
            print(f"  {job['result']:<15} {job['name']}")
            if job["url"] and job["decision"] != "PASS":
                print("  " + job["url"])
        else:
            hid_passing_checks = True
    if hid_passing_checks:
        print("  Use --all to show every passing check.")


def prefix_mismatch(group):
    """Name which --expect-prefix requirement missed; the counts stay on the line."""
    matched, distinct, expected = group["matched"], group["distinct"], group["expected"]
    reasons = []
    if matched > distinct:
        reasons.append(f"{matched - distinct} duplicate")
    if distinct > expected:
        reasons.append(f"{distinct - expected} more than expected")
    elif distinct < expected:
        reasons.append(f"{expected - distinct} fewer than expected")
    return f"  MISMATCH: {', '.join(reasons)}" if reasons else ""


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    code, workflow = 0, None
    try:
        args = parse(argv)
        if args.command == "doctor":
            data = doctor(args.demo)
        elif args.command == "review-delta":
            if args.demo:
                data = example_review_delta()
            else:
                before, after = read_report(args.before, "before"), read_report(args.after, "after")
                data = review_delta(before, after)
                # Terminal-only: the JSON contract keeps the validated run IDs out.
                workflow = workflow_change(before, after)
            if data["changed"] or data["limited"]:
                code = 2
        elif args.command == "diff":
            data = (example_diff() if args.demo else
                    report_diff(read_report(args.before, "before"),
                                read_report(args.after, "after")))
            if data["changes"] or data["limited"]:
                code = 2
        elif args.command == "inbox":
            data = inbox_report(args.limit, args.demo)
            if data["truncated"] or any(i["actions"] or i["partial"]
                                        for group in data["groups"].values() for i in group):
                code = 2
        elif args.command == "repo":
            data = demo_queue(args.limit) if args.demo else repo_report(args.target, args.limit)
            if (data["truncated"] or data["annotations_partial"] or
                    any(i["actions"] or i["partial"] for i in data["items"])):
                code = 2
        elif args.command == "query":
            data = dict(query=QUERY, variables=resolve(args.target))
        else:
            brief = args.command == "brief"
            source, context = (demo_snapshot(brief) if args.demo else
                               snapshot(resolve(args.target), (args.sha or "").lower(), brief))
            if brief:
                data = brief_report(report(source, set(), args.demo, []), context)
                code = 2 if data["actions"] else 0
            else:
                groups = [(prefix, int(n)) for prefix, n in args.expect_prefix]
                data = report(source, set(args.require), args.demo, groups)
                code = 0 if data["decision"] == "PASS" else 2
    except Problem as exc:
        data = exc.report
        code = 3 if data["error"] == "HEAD_MOVED" else 1
    except (KeyError, TypeError, IndexError, AttributeError, ValueError):
        data = dict(error="INVALID_RESPONSE", message="Unexpected GitHub response. No verdict issued.")
        code = 1
    if "--json" in argv:
        print(json.dumps(data, sort_keys=True))
    elif data.get("mode") == "review-delta":
        render_review_delta(data, workflow)
    else:
        render(data, "--all" in argv)
    return code


if __name__ == "__main__":
    sys.exit(main())
