const FILES = {
  jobs: { repo: "XLS", path: "PY-JOB/LINKEDIN/jobs.csv" },
  logs: { repo: "CSV", path: "PY-JOB/LINKEDIN/CSV.csv" },
};
const WORKFLOWS = new Set(["scrape.yml", "pending.yml", "applied.yml", "review.yml", "py-job.yml"]);

function workflowRepo(workflow) {
  return workflow === "py-job.yml" ? "YML" : "py-job";
}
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

async function commitPullLog(token, record) {
  const path = "/repos/jayreck996/LOG/contents/PY-JOB/PULL.log";
  const line = JSON.stringify(record);
  for (let attempt = 0; attempt < 3; attempt++) {
    const currentResponse = await githubRequest(token, path);
    let sha = "";
    let currentText = "";
    if (currentResponse.status === 200) {
      const file = await currentResponse.json();
      sha = file.sha || "";
      currentText = decodeBase64(file.content || "");
      const alreadyWritten = currentText.split(/\r?\n/).some((entry) => {
        try { return JSON.parse(entry).event_id === record.event_id; }
        catch { return false; }
      });
      if (alreadyWritten) return { duplicate: true };
    } else if (currentResponse.status !== 404) {
      return { error: `GitHub read failed (${currentResponse.status}).` };
    }

    const content = record.event === "run-start" ? `${line}\n` : `${currentText}${line}\n`;
    const body = {
      message: `chore(log): ${record.workflow} ${record.event} (${record.run_id})`,
      content: encodeBase64(content),
      ...(sha ? { sha } : {}),
    };
    const writeResponse = await githubRequest(token, path, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (writeResponse.ok) return { ok: true };
    if (![409, 422].includes(writeResponse.status)) {
      return { error: `GitHub commit failed (${writeResponse.status}).` };
    }
  }
  return { error: "GitHub polling log changed during all commit retries." };
}

async function reportPullLog(request, env) {
  const expected = env.STATUS_INGEST_TOKEN || "";
  const supplied = (request.headers.get("Authorization") || "").replace(/^Bearer\s+/i, "");
  if (!expected || supplied.length !== expected.length || supplied !== expected) {
    return json(request, env, { error: "Unauthorized." }, 401);
  }
  const githubToken = request.headers.get("X-GitHub-Token") || "";
  if (!githubToken) return json(request, env, { error: "GitHub write token required." }, 401);
  let body;
  try { body = await request.json(); }
  catch { return json(request, env, { error: "Invalid JSON." }, 400); }

  const workflow = String(body.workflow || "");
  const runId = String(body.run_id || "");
  const eventId = String(body.event_id || "");
  const event = String(body.event || "");
  const events = new Set(["run-start", "scrape-start", "scrape-job", "scrape-result", "job-start", "job-result", "task-poll", "task-complete", "answer-debug", "check-start", "check-result"]);
  if (!["scrape", "pending", "review", "applied"].includes(workflow) ||
      !/^\d{1,20}$/.test(runId) || !/^[a-f0-9]{32}$/.test(eventId) || !events.has(event)) {
    return json(request, env, { error: "Invalid polling log record." }, 400);
  }
  const record = {
    timestamp: new Date().toISOString(),
    workflow,
    run_id: runId,
    event_id: eventId,
    event,
  };
  const jobId = body.job_id == null ? "" : String(body.job_id);
  const taskId = body.task_id == null ? "" : String(body.task_id);
  const state = body.state == null ? "" : String(body.state);
  if (jobId) {
    if (!/^\d{6,20}$/.test(jobId)) return json(request, env, { error: "Invalid job ID." }, 400);
    record.job_id = jobId;
  }
  if (taskId) {
    if (taskId.length > 128 || !/^[A-Za-z0-9._:-]+$/.test(taskId)) return json(request, env, { error: "Invalid task ID." }, 400);
    record.task_id = taskId;
  }
  for (const [field, maxLength] of [["job_title", 200], ["company", 160], ["location", 160], ["error_type", 100]]) {
    if (body[field] == null || body[field] === "") continue;
    const value = String(body[field]).trim();
    if (value) record[field] = value.slice(0, maxLength);
  }
  if (state) {
    if (!["queued", "running", "applied", "needs-review", "failed", "archived", "poll-error", "completed", "pending"].includes(state)) {
      return json(request, env, { error: "Invalid polling state." }, 400);
    }
    record.state = state;
  }
  if (body.reason_code != null && body.reason_code !== "") {
    const reasons = new Set([
      "applied", "archived", "field_validation", "stuck_page_validation",
      "submit_unconfirmed", "navigation_button_missing", "page_limit_reached",
      "modal_closed_unconfirmed", "task_timeout", "needs_review_unspecified", "apply_failed",
      "job_page_unconfirmed",
    ]);
    const reasonCode = String(body.reason_code);
    if (!reasons.has(reasonCode)) return json(request, env, { error: "Invalid reason code." }, 400);
    record.reason_code = reasonCode;
  }
  for (const field of ["elapsed_seconds", "found", "new_jobs"]) {
    if (body[field] == null) continue;
    const value = Number(body[field]);
    if (!Number.isSafeInteger(value) || value < 0) return json(request, env, { error: `Invalid ${field}.` }, 400);
    record[field] = value;
  }
  if (event === "answer-debug") {
    const diagnostics = body.diagnostics;
    const types = new Set(["text", "email", "tel", "number", "url", "password", "search", "date", "datetime", "datetime-local", "month", "week", "time", "range", "color", "select", "combobox", "radio", "checkbox", "file", "hidden", "button", "submit", "reset", "image", "textarea", "unknown"]);
    const sources = new Set(["preset", "profile", "ollama", "existing", "none", "invalid-preset"]);
    const answerFormats = new Set(["", "scalar", "number", "option_id", "option_ids[]"]);
    const outcomes = new Set(["filled", "missing", "invalid", "empty"]);
    const clean = (value, maxLength) => String(value ?? "").replace(/[\u0000-\u001f\u007f]/g, " ").trim().slice(0, maxLength);
    if (!jobId || !["captured", "no-fields"].includes(body.diagnostic_status) || !Array.isArray(diagnostics)) {
      return json(request, env, { error: "Invalid answer diagnostics." }, 400);
    }
    record.diagnostic_status = body.diagnostic_status;
    record.diagnostics = [];
    for (const item of diagnostics) {
      if (!item || typeof item !== "object" || !/^[a-f0-9]{16}$/.test(String(item.field_id || "")) ||
          !types.has(item.field_type) || typeof item.required !== "boolean" || typeof item.has_value !== "boolean" ||
          typeof item.field_issue !== "boolean" ||
          !sources.has(item.source) || !outcomes.has(item.outcome) || !Array.isArray(item.options) || item.options.length > 12 ||
          (item.answer_format != null && !answerFormats.has(String(item.answer_format))) ||
          (item.numeric_candidate_count != null && (!Number.isSafeInteger(item.numeric_candidate_count) || item.numeric_candidate_count < 0 || item.numeric_candidate_count > 10000)) ||
          !Number.isSafeInteger(item.page) || item.page < 1 || item.page > 12 ||
          !Number.isSafeInteger(item.elapsed_ms) || item.elapsed_ms < 0 || item.elapsed_ms > 120000) {
        return json(request, env, { error: "Invalid answer diagnostic item." }, 400);
      }
      if (item.selected_option != null && typeof item.selected_option !== "string") {
        return json(request, env, { error: "Invalid selected option." }, 400);
      }
      if (item.options.some((option) => typeof option !== "string")) {
        return json(request, env, { error: "Invalid answer diagnostic options." }, 400);
      }
      record.diagnostics.push({
        field_id: item.field_id,
        page: item.page,
        question: clean(item.question, 240),
        question_source: clean(item.question_source, 40) || "unknown",
        field_type: item.field_type,
        answer_format: answerFormats.has(String(item.answer_format ?? "")) ? String(item.answer_format ?? "") : "",
        numeric_candidate_count: Number.isSafeInteger(item.numeric_candidate_count) && item.numeric_candidate_count >= 0 ? item.numeric_candidate_count : 0,
        required: item.required,
        options: item.options.map((option) => clean(option, 100)),
        selected_option: item.selected_option == null ? null : clean(item.selected_option, 120),
        has_value: item.has_value,
        field_issue: item.field_issue,
        source: item.source,
        preset_key: clean(item.preset_key, 160),
        selector_reason: clean(item.selector_reason, 180),
        validation_message: clean(item.validation_message, 220),
        elapsed_ms: item.elapsed_ms,
        outcome: item.outcome,
      });
    }
    if (new TextEncoder().encode(JSON.stringify(record)).length > 60000) {
      return json(request, env, { error: "Answer diagnostics exceed the size limit." }, 413);
    }
  }

  const commit = await commitPullLog(githubToken, record);
  if (commit.error) return json(request, env, { error: commit.error }, 502);
  return json(request, env, { ok: true });
}

export class PullLog {
  constructor(ctx) {
    this.ctx = ctx;
  }

  async fetch(request) {
    if (request.method === "GET") {
      return Response.json(await this.ctx.storage.get("current") || { records: [] });
    }
    if (request.method !== "POST" || new URL(request.url).pathname !== "/append") {
      return new Response("Not found", { status: 404 });
    }
    const record = await request.json();
    const current = await this.ctx.storage.get("current");
    if (current?.records?.some((entry) => entry.event_id === record.event_id)) {
      return Response.json({ ok: true, duplicate: true });
    }
    const records = record.event === "run-start" || !current || current.run_id !== record.run_id
      ? [] : current.records || [];
    records.push(record);
    await this.ctx.storage.put("current", {
      workflow: record.workflow,
      run_id: record.run_id,
      records: records.slice(-3000),
    });
    return Response.json({ ok: true });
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
    `/repos/jayreck996/${workflowRepo(workflow)}/actions/workflows/${workflow}/runs?per_page=5`);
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
  const response = await githubRequest(session.accessToken,
    `/repos/jayreck996/${workflowRepo(workflow)}/actions/workflows/${workflow}/dispatches`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ref: "main" }),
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
    if (url.pathname === "/api/pull-log/report" && request.method === "POST") return reportPullLog(request, env);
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
