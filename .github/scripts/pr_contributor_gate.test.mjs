// Run: node --test .github/scripts/pr_contributor_gate.test.mjs
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import {
  COMMENT_MARKER,
  findBlockedFiles,
  parseIssueRefs,
  parseList,
  pyprojectViolation,
  run,
} from "./pr_contributor_gate.mjs";

const REPO_ROOT = fileURLToPath(new URL("../../", import.meta.url));
const ENV = {
  AUTO_CLOSE_UNVERIFIED: "false",
  APPROVED_ISSUE_LABELS: "triaged,agent-friendly",
  ALLOWED_BOTS: "dependabot[bot],mcp-hangar-release-bot[bot],release-please[bot]",
};

const httpError = (status) => Object.assign(new Error(`HTTP ${status}`), { status });
const changed = (filename, extra = {}) => ({ filename, status: "modified", additions: 0, deletions: 0, ...extra });
const issue = (extra = {}) => ({
  number: 7,
  state: "open",
  labels: [{ name: "agent-friendly" }],
  user: { login: "maintainer" },
  author_association: "MEMBER",
  ...extra,
});
const labeled = (name, actor) => ({ event: "labeled", label: { name }, actor: { login: actor } });

// A fake GitHub that serves lists one page at a time, so code that reads only
// the first page sees only the first page.
async function gate({ pr = {}, files = [changed("README.md")], issues = {}, events = {}, comments = [], env = {}, fail = {} }) {
  const calls = { created: [], updated: [], closed: 0, failed: [], warnings: [], pages: 0 };
  const store = [...comments];
  const pull = {
    number: 1,
    body: "",
    user: { login: "newcomer", type: "User" },
    author_association: "FIRST_TIME_CONTRIBUTOR",
    changed_files: files.length,
    ...pr,
  };
  const page = (items) => async ({ page: n = 1, per_page: size = 30 }) => {
    calls.pages += 1;
    return { data: items.slice((n - 1) * size, n * size) };
  };
  const guard = (name, fn) => async (args) => {
    if (fail[name]) throw httpError(fail[name]);
    return fn(args);
  };
  const github = {
    rest: {
      pulls: {
        get: guard("pull", async () => ({ data: pull })),
        listFiles: guard("files", page(files)),
        update: guard("close", async ({ state }) => {
          assert.equal(state, "closed");
          calls.closed += 1;
        }),
      },
      issues: {
        get: guard("issue", async ({ issue_number: n }) => {
          if (!issues[n]) throw httpError(404);
          return { data: { ...issues[n], number: n } };
        }),
        listEvents: guard("events", (args) => page(events[args.issue_number] ?? [])(args)),
        listComments: guard("comments", (args) => page(store)(args)),
        createComment: guard("comment", async ({ body }) => {
          calls.created.push(body);
          store.push({ id: 1000 + store.length, user: { login: "github-actions[bot]" }, body });
        }),
        updateComment: guard("comment", async ({ comment_id: id, body }) => {
          calls.updated.push({ id, body });
          store.find((c) => c.id === id).body = body;
        }),
      },
    },
    async paginate(method, args) {
      const all = [];
      for (let n = 1; ; n += 1) {
        const { data } = await method({ ...args, page: n });
        all.push(...data);
        if (data.length < args.per_page) return all;
      }
    },
  };
  const core = { info() {}, warning: (m) => calls.warnings.push(m), setFailed: (m) => calls.failed.push(m) };
  const context = { repo: { owner: "o", repo: "r" }, payload: { pull_request: { number: 1 } } };
  const result = await run({ github, context, core, env: { ...ENV, ...env } });
  assert.equal(calls.failed.length, result.ok ? 0 : 1, "the check is red exactly when the gate fails");
  return { ...result, calls, store };
}

const patch = (body, start = 1) => {
  const lines = body.split("\n");
  const count = (sign) => lines.filter((line) => line.startsWith(sign)).length;
  return changed("pyproject.toml", {
    patch: `@@ -${start},9 +${start},9 @@\n${body}`,
    additions: count("+"),
    deletions: count("-"),
  });
};
const VERSION_BUMP = patch(' [project]\n name = "mcp-hangar"\n-version = "1.0.0"\n+version = "2.0.0"');

for (const association of ["OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR"]) {
  test(`${association} needs no linked issue`, async () => {
    const r = await gate({ pr: { author_association: association } });
    assert.equal(r.reason, "collaborator");
  });
}

for (const login of ["dependabot[bot]", "mcp-hangar-release-bot[bot]", "release-please[bot]"]) {
  test(`allowlisted ${login} passes, workflow files included`, async () => {
    const r = await gate({
      pr: { user: { login, type: "Bot" }, author_association: "NONE" },
      files: [changed(".github/workflows/ci.yml")],
    });
    assert.equal(r.reason, "bot");
  });
}

test("a bot that is not allowlisted, or a user with an allowlisted name, is a newcomer", async () => {
  assert.equal((await gate({ pr: { user: { login: "other[bot]", type: "Bot" } } })).ok, false);
  assert.equal((await gate({ pr: { user: { login: "dependabot[bot]", type: "User" } } })).ok, false);
});

for (const association of ["FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER", "NONE", "MANNEQUIN", "SOMETHING_NEW", undefined]) {
  test(`${association} without an issue reference fails`, async () => {
    const r = await gate({ pr: { author_association: association, body: null } });
    assert.equal(r.reason, "no-approved-issue");
  });
}

const refusals = {
  "a pull request number": [issue({ pull_request: { url: "x" } }), /is a pull request/],
  "a closed issue": [issue({ state: "closed" }), /is not open/],
  "an issue without a label": [issue({ labels: [] }), /no triage label/],
  "an issue with only another label": [issue({ labels: [{ name: "status/triage" }] }), /no triage label/],
  "an issue that does not exist": [undefined, /was not found/],
};
for (const [name, [data, message]] of Object.entries(refusals)) {
  test(`a newcomer linking ${name} fails`, async () => {
    const r = await gate({ pr: { body: "Closes #7" }, issues: data ? { 7: data } : {} });
    assert.equal(r.reason, "no-approved-issue");
    assert.match(r.calls.failed[0], message);
  });
}

for (const name of ["triaged", "agent-friendly"]) {
  test(`a newcomer linking an issue labelled ${name} passes, and gets no comment`, async () => {
    const r = await gate({ pr: { body: "Closes #7" }, issues: { 7: issue({ labels: [{ name }] }) } });
    assert.equal(r.reason, "approved-issue");
    assert.deepEqual(r.calls.created, []);
  });

  test(`${name} on a newcomer's own issue counts only when someone else applied it`, async () => {
    const own = issue({ labels: [{ name }], user: { login: "newcomer" }, author_association: "NONE" });
    const verdict = async (list) =>
      (await gate({ pr: { body: "Closes #7" }, issues: { 7: own }, events: { 7: list } })).ok;
    assert.equal(await verdict([labeled(name, "newcomer")]), false);
    assert.equal(await verdict([]), false);
    assert.equal(await verdict([labeled(name, "maintainer")]), true);
    // Taken off by a maintainer, then back on by the author.
    assert.equal(await verdict([labeled(name, "maintainer"), labeled(name, "newcomer")]), false);
  });
}

test("a maintainer adding triaged approves an issue whose template set agent-friendly", async () => {
  const own = { user: { login: "newcomer" }, author_association: "NONE" };
  const both = issue({ ...own, labels: [{ name: "agent-friendly" }, { name: "triaged" }] });
  const verdict = async (data, list) =>
    (await gate({ pr: { body: "Closes #7" }, issues: { 7: data }, events: { 7: list } })).ok;
  const list = [labeled("agent-friendly", "newcomer"), labeled("triaged", "maintainer")];
  assert.equal(await verdict(both, list), true);
  // The label was removed again: its old event approves nothing.
  assert.equal(await verdict(issue(own), list), false);
});

test("the failure comment names both labels", async () => {
  assert.match((await gate({})).calls.created[0], /`triaged` or `agent-friendly`/);
});

test("one approved issue among several is enough, and labels match in any case", async () => {
  const r = await gate({
    pr: { body: "Refs #5\nfixes #6\nResolved #7" },
    issues: { 5: issue({ state: "closed" }), 7: issue({ labels: ["Agent-Friendly"] }) },
  });
  assert.equal(r.issue, 7);
});

test("a label the issue author got from an issue template is not an approval", async () => {
  const own = issue({ user: { login: "newcomer" }, author_association: "NONE" });
  const verdict = async (list) =>
    (await gate({ pr: { body: "Closes #7" }, issues: { 7: own }, events: { 7: list } })).ok;
  const self = labeled("agent-friendly", "newcomer");
  const maintainer = labeled("agent-friendly", "maintainer");
  assert.equal(await verdict([self]), false);
  const told = await gate({ pr: { body: "Closes #7" }, issues: { 7: own }, events: { 7: [self] } });
  assert.match(told.calls.failed[0], /has `agent-friendly` only from its issue template/);
  assert.equal(await verdict([]), false);
  assert.equal(await verdict([self, labeled("priority/p2-normal", "maintainer")]), false);
  assert.equal(await verdict([self, maintainer]), true);
  // The maintainer's event is on page two.
  assert.equal(await verdict([...Array(120).fill({ event: "mentioned" }), maintainer]), true);
});

const FORBIDDEN = [
  "AGENTS.md",
  "CLAUDE.md",
  ".github/workflows/ci.yml",
  ".github/CODEOWNERS",
  ".github/scripts/pr_contributor_gate.mjs",
  "src/mcp_hangar/server/api/middleware.py",
];
for (const association of ["FIRST_TIME_CONTRIBUTOR", "CONTRIBUTOR", undefined]) {
  for (const file of [...FORBIDDEN.map((name) => changed(name)), VERSION_BUMP]) {
    test(`${association} changing ${file.filename} fails even with a triaged issue`, async () => {
      const r = await gate({
        pr: { author_association: association, body: "Closes #7" },
        files: [changed("README.md"), file],
        issues: { 7: issue() },
      });
      assert.equal(r.reason, "forbidden-paths");
      assert.deepEqual(r.blocked.map((b) => b.name), [file.filename]);
      assert.ok(r.calls.created[0].includes(`\`${file.filename}\``));
    });
  }
}

for (const association of ["OWNER", "MEMBER", "COLLABORATOR"]) {
  test(`${association} may change workflows and the version`, async () => {
    const r = await gate({
      pr: { author_association: association },
      files: [changed(".github/workflows/ci.yml"), VERSION_BUMP],
    });
    assert.equal(r.ok, true);
  });
}

test("a rename out of a protected path is blocked, a lookalike path is not", () => {
  const names = (...files) => findBlockedFiles(files).map((b) => b.name);
  assert.deepEqual(names(changed("x.yml", { status: "renamed", previous_filename: ".github/workflows/ci.yml" })), [
    ".github/workflows/ci.yml",
  ]);
  assert.deepEqual(names(changed("docs/AGENTS.md"), changed("examples/pyproject.toml"), changed("AGENTS.md.txt")), []);
});

test("pyproject edits that leave the package version alone pass", () => {
  const harmless = [
    ' dependencies = [\n+    "versioneer>=0.29",\n+    "httpx>=1.0",',
    ' [tool.ruff]\n-target-version = "py311"\n+target-version = "py312"',
    ' [tool.mypy]\n-python_version = "3.11"\n+python_version = "3.12"',
    ' [project]\n-requires-python = ">=3.11"\n+requires-python = ">=3.12"',
    '+[tool.example]\n+version = "1"',
    ' [project]\n version = "1.0.0"\n-description = "a"\n+description = "b"',
  ];
  for (const body of harmless) assert.equal(pyprojectViolation(patch(body, 40)), null, body);
});

test("pyproject edits that can change the package version are blocked", () => {
  const blocked = [
    '-version = "1.0.0"\n+version = "1.0.1"',
    ' [project]\n-version = "1.0.0"',
    ' [ "project" ] # x\n+"version" = "2"',
    '+project.version = "2"',
    ' [project]\n+[tool.example]\n version = "1.0.0"',
    ' [tool.example]\n text = """\n+version = "2"',
  ];
  for (const body of blocked) assert.match(pyprojectViolation(patch(body)) ?? "", /version field/, body);
});

test("a pyproject patch that is missing or truncated, or a removed file, fails closed", async () => {
  const truncated = { ...patch('+    "httpx>=1.0",'), additions: 900 };
  for (const file of [changed("pyproject.toml"), truncated, changed("pyproject.toml", { status: "removed" })]) {
    const r = await gate({ pr: { author_association: "CONTRIBUTOR" }, files: [file] });
    assert.equal(r.reason, "forbidden-paths");
  }
});

test("a forbidden file on page two is found, and a large clean change passes", async () => {
  const many = Array.from({ length: 130 }, (_, i) => changed(`docs/${i}.md`));
  const pr = { author_association: "CONTRIBUTOR" };
  const r = await gate({ pr, files: [...many, changed("AGENTS.md")] });
  assert.deepEqual(r.blocked.map((b) => b.name), ["AGENTS.md"]);
  assert.ok(r.calls.pages >= 2);
  assert.equal((await gate({ pr, files: many })).ok, true);
});

test("a file list shorter than the pull request says fails closed", async () => {
  const r = await gate({ pr: { author_association: "CONTRIBUTOR", changed_files: 3001 } });
  assert.equal(r.reason, "lookup-error");
});

for (const name of ["pull", "files", "issue", "events"]) {
  test(`an API error on ${name} fails closed and never closes the pull request`, async () => {
    const r = await gate({
      pr: { body: "Closes #7" },
      issues: { 7: issue({ author_association: "NONE" }) },
      events: { 7: [labeled("agent-friendly", "someone-else")] },
      env: { AUTO_CLOSE_UNVERIFIED: "true" },
      fail: { [name]: 500 },
    });
    assert.equal(r.reason, "lookup-error");
    assert.equal(r.calls.closed, 0);
  });
}

test("a comment that cannot be written changes neither verdict", async () => {
  const red = await gate({ fail: { comment: 403 } });
  const green = await gate({ pr: { author_association: "OWNER" }, fail: { comments: 403 } });
  assert.deepEqual([red.ok, green.ok], [false, true]);
  assert.equal(red.calls.warnings.length + green.calls.warnings.length, 2);
});

test("one comment is created, kept, then marked as passing", async () => {
  // Past page one, and a planted marker from another user, which is ignored.
  const noise = Array.from({ length: 105 }, (_, id) => ({ id, user: { login: "x" }, body: "hi" }));
  const planted = { id: 500, user: { login: "newcomer" }, body: `${COMMENT_MARKER} planted` };
  const first = await gate({ comments: [planted, ...noise] });
  assert.equal(first.calls.created.length, 1);

  const second = await gate({ comments: first.store });
  assert.deepEqual([second.calls.created.length, second.calls.updated.length], [0, 0]);

  const other = await gate({ comments: second.store, files: [changed("AGENTS.md")] });
  assert.deepEqual([other.calls.created.length, other.calls.updated.length], [0, 1]);

  const passing = await gate({ comments: other.store, pr: { body: "Closes #7" }, issues: { 7: issue() } });
  assert.equal(passing.calls.updated.length, 1);
  assert.match(passing.calls.updated[0].body, /now passes/);
  assert.equal(passing.store.find((c) => c.id === 500).body, planted.body);
});

test("auto-close applies only when enabled, and only to a missing issue", async () => {
  const on = { AUTO_CLOSE_UNVERIFIED: "true" };
  const closed = await gate({ env: on });
  assert.equal(closed.calls.closed, 1);
  assert.match(closed.calls.created[0], /closed for now/);
  assert.equal((await gate({})).calls.closed, 0);
  assert.equal((await gate({ env: on, files: [changed("AGENTS.md")] })).calls.closed, 0);
  assert.equal((await gate({ env: on, pr: { body: "Closes #7" }, issues: { 7: issue() } })).calls.closed, 0);
});

test("a hostile file name cannot break out of the comment or the log", async () => {
  const r = await gate({ files: [changed(".github/workflows/a`\n::error::x @someone.yml")] });
  assert.ok(!r.calls.failed[0].includes("\n"));
  assert.ok(r.calls.created[0].includes("`.github/workflows/a??::error::x @someone.yml`"));
});

test("issue references", () => {
  assert.deepEqual(parseIssueRefs("Closes #1, fixed #2 RESOLVES #3 ref #4 refs #4 fix #1"), [1, 2, 3, 4]);
  assert.deepEqual(parseIssueRefs("see #1, encloses #2, closes o/r#3, Closes #N"), []);
});

test("every approved label is in the label manifest, and no template applies triaged", () => {
  const read = (path) => readFileSync(`${REPO_ROOT}.github/${path}`, "utf8");
  const approved = parseList(/APPROVED_ISSUE_LABELS: "([^"]*)"/.exec(read("workflows/pr-contributor-gate.yml"))[1]);
  assert.deepEqual(approved, ["triaged", "agent-friendly"]);
  for (const label of approved) assert.ok(read("labels.yml").includes(`- name: ${label}\n`), label);
  for (const file of readdirSync(`${REPO_ROOT}.github/ISSUE_TEMPLATE`)) {
    assert.doesNotMatch(read(`ISSUE_TEMPLATE/${file}`), /^labels:.*\btriaged\b/m, file);
  }
});

test("the workflow loads this module, and never the pull request head", async () => {
  const workflow = readFileSync(`${REPO_ROOT}.github/workflows/pr-contributor-gate.yml`, "utf8");
  const path = /await import\(`\$\{process\.env\.GITHUB_WORKSPACE\}\/([^`]+)`\)/.exec(workflow)?.[1];
  assert.equal(typeof (await import(`${REPO_ROOT}${path}`)).run, "function");
  assert.doesNotMatch(workflow, /pull_request\.(head|title|body)|head_ref|^\s*(-\s+)?run:/m);
});
