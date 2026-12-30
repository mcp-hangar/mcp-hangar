// Decision logic for .github/workflows/pr-contributor-gate.yml.
//
// It runs under pull_request_target with a write token, so everything read from
// the pull request (body, file names, patches) is data: it is matched, never
// executed, and escaped before it is printed. When a fact cannot be
// established, the answer is "fail".

export const COMMENT_MARKER = "<!-- mcp-hangar-pr-contributor-gate -->";

const COMMENT_AUTHOR = "github-actions[bot]";
const TRUSTED = new Set(["OWNER", "MEMBER", "COLLABORATOR"]);
const MAX_ISSUE_LOOKUPS = 20;
const MAX_LISTED_FILES = 50;

const FORBIDDEN_PATHS = [
  /^src\/mcp_hangar\/server\/api\/middleware/,
  /^(AGENTS|CLAUDE)\.md$/,
  /^\.github\/CODEOWNERS$/,
  /^\.github\/workflows\//,
  /^\.github\/scripts\//,
];

const VERSION_KEY = /^\s*(?:(?:project|"project"|'project')\s*\.\s*)?(?:version|"version"|'version')\s*=/;
const TABLE_HEADER = /^\s*\[{1,2}([^[\]]+)\]{1,2}\s*(?:#.*)?$/;

export function parseList(value) {
  return (value ?? "").split(",").map((item) => item.trim()).filter(Boolean);
}

export function parseIssueRefs(body) {
  const pattern = /\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|refs?)\s+#(\d+)\b/gi;
  return [...new Set([...(body ?? "").matchAll(pattern)].map((match) => Number(match[1])))];
}

// Why a pyproject.toml change is blocked, or null when the package version is
// untouched. A table the patch does not show counts as [project].
export function pyprojectViolation(file) {
  if (file.status !== "modified") return `file was ${file.status ?? "changed in an unknown way"}`;
  if (typeof file.patch !== "string" || file.patch === "") return "patch unavailable, cannot verify the version field";

  const lines = file.patch.split(/\r?\n/);
  // A table header inside a multi-line string is not a header, so with one
  // in sight no header is trusted.
  const ambiguous = /"""|'''/.test(file.patch);
  const table = { "+": null, "-": null };
  let inHunk = false;
  let added = 0;
  let removed = 0;
  let versionChanged = false;

  for (const line of lines) {
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
    if (hunk) {
      inHunk = true;
      table["-"] = null;
      table["+"] = null;
      continue;
    }
    // `---` / `+++` are file headers only before the first hunk.
    if (!inHunk) continue;

    const sign = line[0];
    const text = line.slice(1);
    if (sign === "+") added += 1;
    if (sign === "-") removed += 1;
    const sides = sign === " " ? ["+", "-"] : sign === "+" || sign === "-" ? [sign] : [];

    const header = TABLE_HEADER.exec(text);
    if (header) {
      for (const side of sides) table[side] = header[1].replace(/["'\s]/g, "");
      continue;
    }
    if (!VERSION_KEY.test(text)) continue;
    const inProject = (side) => ambiguous || table[side] === null || table[side] === "project";
    if (sides.length === 1 && inProject(sides[0])) versionChanged = true;
    // An unchanged line that a header edit moved into or out of [project].
    if (sides.length === 2 && table["+"] !== table["-"] && sides.some(inProject)) versionChanged = true;
  }

  if (added !== file.additions || removed !== file.deletions) return "patch truncated, cannot verify the version field";
  return versionChanged ? "changes the package version field" : null;
}

export function findBlockedFiles(files) {
  const blocked = [];
  for (const file of files) {
    // A rename out of a protected path removes the protected file.
    const names = [file.filename, file.previous_filename].filter(Boolean);
    const hit = names.find((name) => FORBIDDEN_PATHS.some((pattern) => pattern.test(name)));
    if (hit) {
      blocked.push({ name: hit, detail: null });
    } else if (names.includes("pyproject.toml")) {
      const detail = pyprojectViolation(file);
      if (detail) blocked.push({ name: "pyproject.toml", detail });
    }
  }
  return blocked;
}

// An approved label counts only when a maintainer is behind it. Issue templates
// apply their labels in the name of whoever opens the issue, and agent_task.yml
// applies `agent-friendly`, so the label alone would let a contributor approve
// their own issue. Applying a label any other way needs triage permission.
// Returns null when approved, otherwise what is missing.
async function labelProblem({ github, repo, issue, approvedLabels }) {
  const approved = new Set(approvedLabels.map((label) => label.toLowerCase()));
  const present = (issue.labels ?? [])
    .map((label) => (typeof label === "string" ? label : label?.name ?? "").toLowerCase())
    .filter((name) => approved.has(name));
  if (present.length === 0) return "has no triage label";
  if (TRUSTED.has(issue.author_association)) return null;

  const events = await github.paginate(github.rest.issues.listEvents, {
    ...repo,
    issue_number: issue.number,
    per_page: 100,
  });
  const approvedByOther = present.some((name) => {
    const last = events.filter((e) => e.event === "labeled" && e.label?.name?.toLowerCase() === name).at(-1);
    return Boolean(last?.actor?.login && issue.user?.login) && last.actor.login !== issue.user.login;
  });
  // Adding a label that is already there records no event, hence "remove".
  return approvedByOther
    ? null
    : `has \`${present.join("`, `")}\` only from its issue template; a maintainer has to add another approved label, or remove this one and add it again`;
}

async function checkIssues({ github, repo, refs, approvedLabels }) {
  const problems = [];
  let lookupFailed = false;
  for (const number of refs.slice(0, MAX_ISSUE_LOOKUPS)) {
    try {
      const { data: issue } = await github.rest.issues.get({ ...repo, issue_number: number });
      if (issue.pull_request) problems.push(`#${number} is a pull request, not an issue`);
      else if (issue.state !== "open") problems.push(`#${number} is not open`);
      else {
        const problem = await labelProblem({ github, repo, issue, approvedLabels });
        if (problem === null) return { approved: number };
        problems.push(`#${number} ${problem}`);
      }
    } catch (error) {
      if (error?.status === 404 || error?.status === 410) {
        problems.push(`#${number} was not found`);
      } else {
        lookupFailed = true;
        problems.push(`#${number} could not be looked up`);
      }
    }
  }
  return { approved: null, problems, lookupFailed };
}

// Returns { ok, reason, ... }. `reason` is one of: bot, collaborator,
// approved-issue, forbidden-paths, no-approved-issue, lookup-error.
export async function evaluate({ github, repo, pr, approvedLabels, allowedBots }) {
  if (pr.user?.type === "Bot" && allowedBots.includes(pr.user.login)) return { ok: true, reason: "bot" };

  if (!TRUSTED.has(pr.author_association)) {
    let files;
    try {
      files = await github.paginate(github.rest.pulls.listFiles, { ...repo, pull_number: pr.number, per_page: 100 });
    } catch {
      return { ok: false, reason: "lookup-error", problems: ["the list of changed files could not be read"] };
    }
    const blocked = findBlockedFiles(files);
    if (blocked.length > 0) return { ok: false, reason: "forbidden-paths", blocked };
    // The API stops at 3000 files; a file it did not list was not checked.
    if (files.length !== pr.changed_files) {
      return { ok: false, reason: "lookup-error", problems: ["the list of changed files is incomplete"] };
    }
  }

  if (TRUSTED.has(pr.author_association) || pr.author_association === "CONTRIBUTOR") {
    return { ok: true, reason: "collaborator" };
  }

  const refs = parseIssueRefs(pr.body);
  if (refs.length === 0) {
    return { ok: false, reason: "no-approved-issue", problems: ["the description links no issue"] };
  }
  const { approved, problems, lookupFailed } = await checkIssues({ github, repo, refs, approvedLabels });
  if (approved !== null) return { ok: true, reason: "approved-issue", issue: approved };
  return { ok: false, reason: lookupFailed ? "lookup-error" : "no-approved-issue", problems };
}

// File names come from the pull request: no control characters (a newline could
// start a workflow command in the log) and no backticks (they end a code span).
function safeName(name) {
  return name.replace(/[\u0000-\u001f\u007f`]/g, "?");
}

export function describeFailure(result) {
  if (result.reason === "forbidden-paths") {
    const names = result.blocked.map(({ name, detail }) => safeName(name) + (detail ? ` (${detail})` : ""));
    return `Paths that need a maintainer-authored PR: ${names.join(", ")}`;
  }
  const lead = result.reason === "lookup-error" ? "The check could not be completed" : "No maintainer-triaged issue is linked";
  return `${lead}: ${result.problems.join("; ")}`;
}

export function failureComment(result, { approvedLabels, closing }) {
  const out = [COMMENT_MARKER, "Thank you for the pull request. The contributor check did not pass.", ""];
  if (result.reason === "forbidden-paths") {
    out.push("These files can only be changed in a pull request written by a maintainer:", "");
    for (const { name, detail } of result.blocked.slice(0, MAX_LISTED_FILES)) {
      out.push(`- \`${safeName(name)}\`${detail ? ` (${detail})` : ""}`);
    }
    const hidden = result.blocked.length - MAX_LISTED_FILES;
    if (hidden > 0) out.push(`- and ${hidden} more, listed in the check log`);
    out.push("", "Please remove those changes. If one of them is needed, open an issue that describes it.");
  } else if (result.reason === "lookup-error") {
    out.push(...result.problems.map((problem) => `- ${problem}`));
    out.push("", "This can be a temporary API error. A maintainer can re-run the check.");
  } else {
    const labels = approvedLabels.map((label) => `\`${label}\``).join(" or ");
    out.push("A first contribution needs a linked issue that a maintainer has triaged:", "");
    out.push(...result.problems.map((problem) => `- ${problem}`));
    out.push(
      "",
      "What to do next:",
      "",
      "1. Open an issue, or comment on an existing one, and describe the change.",
      `2. Wait for a maintainer to add the label ${labels}.`,
      "3. Put `Closes #N` or `Refs #N` in the description. An edit or a new commit runs this check again.",
    );
    if (closing) out.push("", "This pull request is closed for now. A maintainer can reopen it once the issue is triaged.");
  }
  return out.join("\n");
}

export function passComment() {
  return `${COMMENT_MARKER}\nThe contributor check now passes. No further action is needed for it.`;
}

async function upsertComment({ github, repo, number, body, create }) {
  const comments = await github.paginate(github.rest.issues.listComments, { ...repo, issue_number: number, per_page: 100 });
  // The author check keeps someone else's comment holding the marker out of it.
  const existing = comments.find((c) => c.user?.login === COMMENT_AUTHOR && c.body?.startsWith(COMMENT_MARKER));
  if (existing) {
    if (existing.body !== body) await github.rest.issues.updateComment({ ...repo, comment_id: existing.id, body });
  } else if (create) {
    await github.rest.issues.createComment({ ...repo, issue_number: number, body });
  }
}

export async function run({ github, context, core, env }) {
  const repo = context.repo;
  const number = context.payload.pull_request.number;
  const approvedLabels = parseList(env.APPROVED_ISSUE_LABELS);

  let result;
  try {
    // Read live: a re-run replays the original event with its old description.
    const { data: pr } = await github.rest.pulls.get({ ...repo, pull_number: number });
    result = await evaluate({ github, repo, pr, approvedLabels, allowedBots: parseList(env.ALLOWED_BOTS) });
  } catch {
    result = { ok: false, reason: "lookup-error", problems: ["the pull request could not be read"] };
  }

  // The verdict is recorded first, so a failing comment cannot change it.
  if (result.ok) core.info(`Contributor gate passed: ${result.reason}`);
  else core.setFailed(describeFailure(result));

  const closing = result.reason === "no-approved-issue" && env.AUTO_CLOSE_UNVERIFIED === "true";
  try {
    const body = result.ok ? passComment() : failureComment(result, { approvedLabels, closing });
    await upsertComment({ github, repo, number, body, create: !result.ok });
  } catch (error) {
    core.warning(`Could not write the contributor gate comment (HTTP ${error?.status ?? "unknown"})`);
  }
  if (closing) {
    try {
      await github.rest.pulls.update({ ...repo, pull_number: number, state: "closed" });
    } catch (error) {
      core.warning(`Could not close the pull request (HTTP ${error?.status ?? "unknown"})`);
    }
  }
  return result;
}
