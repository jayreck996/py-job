const FILES = {
  jobs: { repo: "XLS", path: "PY-JOB/LINKEDIN/jobs.csv" },
  logs: { repo: "CSV", path: "PY-JOB/LINKEDIN/CSV.csv" },
};
const WORKFLOWS = new Set(["scrape.yml", "pending.yml", "applied.yml", "review.yml", "py-job.yml"]);

// Step aliases: old per-step workflow filenames → py-job.yml step input in YML repo
const STEP_ALIASES = { "scrape.yml": "scrape", "pending.yml": "pending", "review.yml": "review", "applied.yml": "applied" };

function workflowRepo(_workflow) { return "YML"; }
function resolvedWorkflow(w) { return STEP_ALIASES[w] ? "py-job.yml" : w; }
const SESSION_TTL = 60 * 60 * 8;
const APPLICATION_STATUS_TTL = 60 * 60 * 24;

function cors(request, env) {
  const origin = request.headers.get("Origin");
  const headers = new Headers({
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Authorization, Content-Type",
    "Access-Control-Max-Age": "86400",
    "Vary": "Origin",
  });
  if (origin === env.PAGES_ORIGIN) headers.set("Access-Control-Allow-Origin", origin);
  return headers;
}

function json(request, env, data, status = 200) {
  const headers = cors(request, env);
  headers.set("Content-Type", "application/json; charset=utf-8");
  headers.set("Cache-Control", "no-store");
  return new Response(JSON.stringify(data), { status, headers });
}

function sessionId(request) {
  const value = request.headers.get("Authorization") || "";
  return value.match(/^Bearer ([a-f0-9]{64})$/i)?.[1] || "";
}

async function refreshSession(session, env) {
  if (!session.refreshToken) return null;
  const response = await fetch("https://github.com/login/oauth/access_token", {
    method: "POST",
    headers: { "Accept": "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({
      client_id: env.GITHUB_CLIENT_ID,
      client_secret: env.GITHUB_CLIENT_SECRET,
      grant_type: "refresh_token",
      refresh_token: session.refreshToken,
    }),
  });
  const data = await response.json();
  if (!response.ok || !data.access_token) return null;
  return {
    accessToken: data.access_token,
    refreshToken: data.refresh_token || session.refreshToken,
    expiresAt: Date.now() + Number(data.expires_in || 0) * 1000,
  };
}

async function getSession(request, env) {
  const id = sessionId(request);
  if (!id) return null;
  const key = `session:${id}`;
  const session = await env.SESSIONS.get(key, "json");
  if (!session) return null;
  if (session.expiresAt && session.expiresAt < Date.now() + 60_000) {
    const refreshed = await refreshSession(session, env);
    if (!refreshed) {
      await env.SESSIONS.delete(key);
      return null;
    }
    await env.SESSIONS.put(key, JSON.stringify(refreshed), { expirationTtl: SESSION_TTL });
    return refreshed;
  }
  return session;
}

function decodeBase64(value) {
  const binary = atob(value.replace(/\s/g, ""));
  return new TextDecoder().decode(Uint8Array.from(binary, ch => ch.charCodeAt(0)));
}

function encodeBase64(value) {
  const bytes = new TextEncoder().encode(value);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(binary);
}

function parseCSV(text) {
  const rows = [];
  let row = [], value = "", quoted = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') { value += '"'; i++; }
      else if (ch === '"') quoted = false;
      else value += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === ",") { row.push(value); value = ""; }
    else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      row.push(value); value = "";
      if (row.some(cell => cell !== "")) rows.push(row);
      row = [];
    } else value += ch;
  }
  if (value !== "" || row.length) { row.push(value); rows.push(row); }
  return rows;
}

function serializeCSV(rows) {
  const quote = value => `"${String(value ?? "").replace(/"/g, '""')}"`;
  return rows.map(row => row.map(quote).join(",")).join("\n") + "\n";
}

async function githubRequest(token, path, options = {}) {
  return fetch(`https://api.github.com${path}`, {
    ...options,
    headers: {
      "Authorization": `Bearer ${token}`,
      "Accept": "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "py-job-dashboard",
      ...(options.headers || {}),
    },
  });
}

async function readFile(token, name) {
  const file = FILES[name];
  if (!file) throw new Error("Unknown dashboard data source.");
  const response = await githubRequest(token, `/repos/jayreck996/${file.repo}/contents/${file.path}`);
  if (!response.ok) throw new Error(`GitHub read failed (${response.status}).`);
  return response.json();
}

const SNAPSHOT_FIELDS = ["timestamp", "type", "pending", "reviewed", "applied", "archived", "deleted", "event_id", "mode"];

async function appendSnapshot(token, kind, eventId, deleted = 0) {
  for (let attempt = 0; attempt < 5; attempt++) {
    const historyFile = await readFile(token, "logs");
    const history = parseCSV(decodeBase64(historyFile.content));
    if (history[0]?.join(",") === SNAPSHOT_FIELDS.slice(0, -1).join(",")) {
      history[0] = [...SNAPSHOT_FIELDS];
      history.slice(1).forEach(row => row.push("unknown"));
    }
    if (history[0]?.join(",") !== SNAPSHOT_FIELDS.join(",")) throw new Error("Unexpected snapshot CSV columns.");
    if (history.slice(1).some(row => row[7] === eventId)) return;
    const jobsFile = await readFile(token, "jobs");
    const jobs = parseCSV(decodeBase64(jobsFile.content));
    const statusIndex = jobs[0].indexOf("status");
    if (statusIndex < 0) throw new Error("Jobs status column is missing.");
    const count = status => jobs.slice(1).filter(row => row[statusIndex] === status).length;
    const previousDeleted = Math.max(0, ...history.slice(1).map(row => Number(row[6]) || 0));
    history.push([new Date().toISOString(), kind, count("pending"), count("needs-review"),
      count("applied"), count("archived"), previousDeleted + deleted, eventId, "manual"]);
    const response = await githubRequest(token, `/repos/jayreck996/${FILES.logs.repo}/contents/${FILES.logs.path}`, {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: `chore(snapshot): ${kind}`, sha: historyFile.sha,
        content: encodeBase64(serializeCSV(history)) }),
    });
    if ([409, 422].includes(response.status)) continue;
    if (!response.ok) throw new Error(`Snapshot write failed (${response.status}).`);
    return;
  }
  throw new Error("Snapshot CSV kept changing.");
}

async function saveActionSnapshot(token, env, kind, eventId, deleted = 0) {
  // Keep a recovery record until the cross-repository snapshot has succeeded.
  const key = `snapshot-pending:${eventId}`;
  await env.SESSIONS.put(key, JSON.stringify({ kind, eventId, deleted }));
  try {
    await appendSnapshot(token, kind, eventId, deleted);
    await env.SESSIONS.delete(key);
    return false;
  } catch { return true; }
}

async function retrySnapshots(token, env) {
  let cursor;
  do {
    const page = await env.SESSIONS.list({ prefix: "snapshot-pending:", cursor });
    for (const key of page.keys) {
      const task = await env.SESSIONS.get(key.name, "json");
      if (!task) continue;
      await appendSnapshot(token, task.kind, task.eventId, task.deleted);
      await env.SESSIONS.delete(key.name);
    }
    cursor = page.list_complete ? undefined : page.cursor;
  } while (cursor);
}

async function getCsv(request, env, name) {
  const session = await getSession(request, env);
  if (!session) return json(request, env, { error: "Sign in with GitHub to load private dashboard data." }, 401);
  try {
    if (name === "logs") await retrySnapshots(session.accessToken, env);
    const file = await readFile(session.accessToken, name);
    return json(request, env, { text: decodeBase64(file.content), sha: file.sha });
  } catch (error) {
    return json(request, env, { error: error.message }, 502);
  }
}

async function getPullLog(request, env) {
  const session = await getSession(request, env);
  if (!session) return json(request, env, { error: "Sign in with GitHub first." }, 401);
  const response = await githubRequest(session.accessToken, "/repos/jayreck996/LOG/contents/PY-JOB/PULL.log");
  if (response.status === 404) return json(request, env, { records: [], text: "", total: 0 });
  if (!response.ok) return json(request, env, { error: `GitHub polling log read failed (${response.status}).` }, 502);
  try {
    const file = await response.json();
    const text = decodeBase64(file.content);
    const lines = text.split(/\r?\n/).filter(Boolean);
    const parsed = lines.flatMap(line => {
      try { return [JSON.parse(line)]; } catch { return []; }
    });
    return json(request, env, { records: parsed, text: lines.join("\n"), total: parsed.length });
  } catch {
    return json(request, env, { error: "GitHub polling log is not valid JSONL." }, 502);
  }
}


async function reportApplicationStatus(request, env) {
  const expected = env.STATUS_INGEST_TOKEN || "";
  const supplied = (request.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "");
  if (!expected || supplied.length !== expected.length || supplied !== expected) {
    return json(request, env, { error: "Unauthorized." }, 401);
  }
  let body;
  try { body = await request.json(); }
  catch { return json(request, env, { error: "Invalid JSON." }, 400); }
  const jobId = String(body.job_id || "");
  const runId = String(body.run_id || "");
  const state = String(body.state || "");
  const startedAt = Number(body.started_at);
  const updatedAt = Number(body.updated_at);
  if (!/^\d{6,20}$/.test(jobId) || !/^\d{1,20}$/.test(runId) ||
      !["queued", "running", "applied", "needs-review", "failed", "archived"].includes(state) ||
      !Number.isFinite(startedAt) || !Number.isFinite(updatedAt) ||
      updatedAt < startedAt || updatedAt > Date.now() + 60_000) {
    return json(request, env, { error: "Invalid application status." }, 400);
  }
  const record = { job_id: jobId, run_id: runId, state, started_at: startedAt, updated_at: updatedAt };
  await env.SESSIONS.put(`application-status:${jobId}`, JSON.stringify(record), {
    expirationTtl: APPLICATION_STATUS_TTL,
  });
  return json(request, env, { ok: true });
}

async function getApplicationStatuses(request, env) {
  const session = await getSession(request, env);
  if (!session) return json(request, env, { error: "Sign in with GitHub first." }, 401);
  const entries = await env.SESSIONS.list({ prefix: "application-status:", limit: 1000 });
  const statuses = await Promise.all(entries.keys.map(async key => {
    const record = await env.SESSIONS.get(key.name, "json");
    return record && typeof record === "object" ? record : null;
  }));
  return json(request, env, { statuses: statuses.filter(Boolean) });
}

async function deleteJobs(request, env) {
  if (request.headers.get("Origin") !== env.PAGES_ORIGIN) return json(request, env, { error: "Origin denied." }, 403);
  const session = await getSession(request, env);
  if (!session) return json(request, env, { error: "Sign in with GitHub first." }, 401);
  let body;
  try { body = await request.json(); }
  catch { return json(request, env, { error: "Invalid JSON." }, 400); }
  const ids = [...new Set(Array.isArray(body.job_ids) ? body.job_ids.map(String) : [])];
  if (!ids.length || ids.length > 500 || ids.some(id => id.length > 200)) {
    return json(request, env, { error: "Choose between 1 and 500 valid job IDs." }, 400);
  }
  const wanted = new Set(ids);
  for (let attempt = 0; attempt < 5; attempt++) {
    try {
      const file = await readFile(session.accessToken, "jobs");
      const rows = parseCSV(decodeBase64(file.content));
      const headers = rows[0] || [];
      const idIndex = headers.indexOf("job_id");
      if (idIndex < 0) return json(request, env, { error: "The jobs CSV has no job_id column." }, 422);
      const remaining = [rows[0], ...rows.slice(1).filter(row => !wanted.has(row[idIndex]))];
      if (remaining.length === rows.length) return json(request, env, { error: "No matching jobs were found." }, 404);
      const response = await githubRequest(session.accessToken, `/repos/jayreck996/XLS/contents/${FILES.jobs.path}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: `chore(jobs): delete selected job(s)`,
          content: encodeBase64(serializeCSV(remaining)),
          sha: file.sha,
        }),
      });
      if (response.status === 409 || response.status === 422) continue;
      if (!response.ok) return json(request, env, { error: `GitHub write failed (${response.status}).` }, 502);
      const commit = await response.json();
      const snapshot_pending = await saveActionSnapshot(session.accessToken, env, "delete", commit.commit.sha, rows.length - remaining.length);
      return json(request, env, { ok: true, deleted: rows.length - remaining.length, snapshot_pending });
    } catch (error) {
      return json(request, env, { error: error.message }, 502);
    }
  }
  return json(request, env, { error: "The jobs CSV kept changing; refresh and retry." }, 409);
}

async function archiveJobs(request, env) {
  if (request.headers.get("Origin") !== env.PAGES_ORIGIN) return json(request, env, { error: "Origin denied." }, 403);
  const session = await getSession(request, env);
  if (!session) return json(request, env, { error: "Sign in with GitHub first." }, 401);
  let body;
  try { body = await request.json(); }
  catch { return json(request, env, { error: "Invalid JSON." }, 400); }
  const ids = [...new Set(Array.isArray(body.job_ids) ? body.job_ids.map(String) : [])];
  if (!ids.length || ids.length > 500 || ids.some(id => id.length > 200)) {
    return json(request, env, { error: "Choose between 1 and 500 valid job IDs." }, 400);
  }
  const wanted = new Set(ids);
  for (let attempt = 0; attempt < 5; attempt++) {
    try {
      const file = await readFile(session.accessToken, "jobs");
      const rows = parseCSV(decodeBase64(file.content));
      const headers = rows[0] || [];
      const idIndex = headers.indexOf("job_id");
      const statusIndex = headers.indexOf("status");
      if (idIndex < 0 || statusIndex < 0) return json(request, env, { error: "The jobs CSV is missing required columns." }, 422);
      let changed = 0;
      const updated = rows.map((row, i) => {
        if (i === 0 || !wanted.has(row[idIndex])) return row;
        const copy = [...row];
        copy[statusIndex] = "archived";
        changed++;
        return copy;
      });
      if (!changed) return json(request, env, { error: "No matching jobs were found." }, 404);
      const response = await githubRequest(session.accessToken, `/repos/jayreck996/XLS/contents/${FILES.jobs.path}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: `chore(jobs): archive selected job(s)`,
          content: encodeBase64(serializeCSV(updated)),
          sha: file.sha,
        }),
      });
      if (response.status === 409 || response.status === 422) continue;
      if (!response.ok) return json(request, env, { error: `GitHub write failed (${response.status}).` }, 502);
      const commit = await response.json();
      const snapshot_pending = await saveActionSnapshot(session.accessToken, env, "archive", commit.commit.sha);
      return json(request, env, { ok: true, archived: changed, snapshot_pending });
    } catch (error) {
      return json(request, env, { error: error.message }, 502);
    }
  }
  return json(request, env, { error: "The jobs CSV kept changing; refresh and retry." }, 409);
}

function validWorkflow(value) {
  const workflow = String(value || "");
  return WORKFLOWS.has(workflow) ? workflow : "";
}

async function workflowRuns(request, env, url) {
  const session = await getSession(request, env);
  if (!session) return json(request, env, { error: "Sign in with GitHub first." }, 401);
  const workflow = validWorkflow(url.searchParams.get("workflow"));
  if (!workflow) return json(request, env, { error: "Unknown workflow." }, 400);
  const response = await githubRequest(session.accessToken,
    `/repos/jayreck996/YML/actions/workflows/${resolvedWorkflow(workflow)}/runs?per_page=5`);
  if (!response.ok) return json(request, env, { error: `GitHub workflow read failed (${response.status}).` }, 502);
  return json(request, env, await response.json());
}

async function workflowRun(request, env, url) {
  const session = await getSession(request, env);
  if (!session) return json(request, env, { error: "Sign in with GitHub first." }, 401);
  const id = url.searchParams.get("run_id") || "";
  if (!/^\d{1,20}$/.test(id)) return json(request, env, { error: "Invalid workflow run ID." }, 400);
  const repo = url.searchParams.get("repo") === "YML" ? "YML" : "py-job";
  const response = await githubRequest(session.accessToken, `/repos/jayreck996/${repo}/actions/runs/${id}`);
  if (!response.ok) return json(request, env, { error: `GitHub workflow read failed (${response.status}).` }, 502);
  return json(request, env, await response.json());
}

async function dispatchWorkflow(request, env) {
  if (request.headers.get("Origin") !== env.PAGES_ORIGIN) return json(request, env, { error: "Origin denied." }, 403);
  const session = await getSession(request, env);
  if (!session) return json(request, env, { error: "Sign in with GitHub first." }, 401);
  let body;
  try { body = await request.json(); }
  catch { return json(request, env, { error: "Invalid JSON." }, 400); }
  const workflow = validWorkflow(body.workflow);
  if (!workflow) return json(request, env, { error: "Unknown workflow." }, 400);
  const step = STEP_ALIASES[workflow];
  const dispatchBody = step ? { ref: "main", inputs: { step } } : { ref: "main" };
  const response = await githubRequest(session.accessToken,
    `/repos/jayreck996/YML/actions/workflows/${resolvedWorkflow(workflow)}/dispatches`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(dispatchBody),
    });
  if (response.status !== 204) return json(request, env, { error: `GitHub dispatch failed (${response.status}).` }, 502);
  return json(request, env, { ok: true });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: cors(request, env) });
    const origin = request.headers.get("Origin");
    if (origin && origin !== env.PAGES_ORIGIN) return json(request, env, { error: "Origin denied." }, 403);

    if (url.pathname === "/auth/login" && request.method === "GET") {
      const stateBytes = crypto.getRandomValues(new Uint8Array(32));
      const state = [...stateBytes].map(value => value.toString(16).padStart(2, "0")).join("");
      await env.SESSIONS.put(`state:${state}`, "py-job", { expirationTtl: 600 });
      const authorize = new URL("https://github.com/login/oauth/authorize");
      authorize.searchParams.set("client_id", env.GITHUB_CLIENT_ID);
      authorize.searchParams.set("redirect_uri", `${url.origin}/auth/callback`);
      authorize.searchParams.set("state", state);
      return Response.redirect(authorize.toString(), 302);
    }
    if (url.pathname === "/auth/callback" && request.method === "GET") {
      const state = url.searchParams.get("state") || "";
      const validState = state && await env.SESSIONS.get(`state:${state}`);
      if (validState !== "py-job" || url.searchParams.has("error")) {
        return Response.redirect(`${env.PAGES_RETURN_URL}?auth=failed`, 302);
      }
      await env.SESSIONS.delete(`state:${state}`);
      const response = await fetch("https://github.com/login/oauth/access_token", {
        method: "POST",
        headers: { "Accept": "application/json", "Content-Type": "application/json" },
        body: JSON.stringify({
          client_id: env.GITHUB_CLIENT_ID,
          client_secret: env.GITHUB_CLIENT_SECRET,
          code: url.searchParams.get("code"),
          redirect_uri: `${url.origin}/auth/callback`,
        }),
      });
      const token = await response.json();
      if (!response.ok || !token.access_token) return Response.redirect(`${env.PAGES_RETURN_URL}?auth=failed`, 302);
      const bytes = crypto.getRandomValues(new Uint8Array(32));
      const id = [...bytes].map(value => value.toString(16).padStart(2, "0")).join("");
      await env.SESSIONS.put(`session:${id}`, JSON.stringify({
        accessToken: token.access_token,
        refreshToken: token.refresh_token || "",
        expiresAt: token.expires_in ? Date.now() + Number(token.expires_in) * 1000 : 0,
      }), { expirationTtl: SESSION_TTL });
      return Response.redirect(`${env.PAGES_RETURN_URL}#gh_session=${id}`, 302);
    }
    if (url.pathname === "/api/session" && request.method === "GET") {
      const session = await getSession(request, env);
      return json(request, env, { authenticated: !!session });
    }
    if (url.pathname === "/api/application-status/report" && request.method === "POST") return reportApplicationStatus(request, env);
    if (url.pathname === "/api/application-status" && request.method === "GET") return getApplicationStatuses(request, env);
    if (url.pathname === "/auth/logout" && request.method === "POST") {
      const id = sessionId(request);
      if (id) await env.SESSIONS.delete(`session:${id}`);
      return json(request, env, { ok: true });
    }
    if (url.pathname === "/api/jobs" && request.method === "GET") return getCsv(request, env, "jobs");
    if (url.pathname === "/api/pull-log" && request.method === "GET") return getPullLog(request, env);
    if (url.pathname === "/api/logs" && request.method === "GET") return getCsv(request, env, "logs");
    if (url.pathname === "/api/jobs/delete" && request.method === "POST") return deleteJobs(request, env);
    if (url.pathname === "/api/jobs/archive" && request.method === "POST") return archiveJobs(request, env);
    if (url.pathname === "/api/workflows" && request.method === "GET") return workflowRuns(request, env, url);
    if (url.pathname === "/api/workflow-run" && request.method === "GET") return workflowRun(request, env, url);
    if (url.pathname === "/api/workflows/dispatch" && request.method === "POST") return dispatchWorkflow(request, env);
    return json(request, env, { error: "Not found." }, 404);
  },
};
