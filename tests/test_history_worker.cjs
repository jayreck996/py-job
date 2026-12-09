const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const source = fs.readFileSync('worker/src/index.js', 'utf8').replace('export class PullLog', 'class PullLog').replace('export default {', 'const worker = {');
const ctx = vm.createContext({ console, TextEncoder, TextDecoder, Response, Request, URL,
  atob: s => Buffer.from(s, 'base64').toString('binary'), btoa: s => Buffer.from(s, 'binary').toString('base64') });
vm.runInContext(source, ctx);
(async () => {
  await vm.runInContext(`(async () => {
    let history = [SNAPSHOT_FIELDS], jobs = [['job_id','status'],['1','pending'],['2','needs-review'],['3','applied'],['4','archived']];
    let writes = 0, conflict = true;
    readFile = async (_, name) => ({ content: encodeBase64(serializeCSV(name === 'jobs' ? jobs : history)), sha: String(writes) });
    githubRequest = async (_, path, options) => {
      if (!path.includes('/CSV/contents/PY-JOB/LINKEDIN/CSV.csv')) throw Error('wrong history destination');
      writes++;
      if (conflict) { conflict = false; return new Response('{}', {status:409}); }
      history = parseCSV(decodeBase64(JSON.parse(options.body).content));
      return new Response('{}');
    };
    await appendSnapshot('token','delete','event-1',2);
    if (history[1][8] !== 'manual') throw Error('dashboard action must be manual');
    if (writes !== 2 || history.length !== 2 || history[1].slice(2,7).join(',') !== '1,1,1,1,2') throw Error('counts or conflict retry');
    await appendSnapshot('token','delete','event-1',2);
    if (history.length !== 2 || writes !== 2) throw Error('duplicate deletion counted twice');
    jobs = [['job_id','status'],['1','archived']];
    await appendSnapshot('token','archive','event-2');
    if (history[2].slice(2,7).join(',') !== '0,0,0,1,2') throw Error('archive/deleted totals');
    history = [SNAPSHOT_FIELDS.slice(0,-1), ...history.slice(1).map(row => row.slice(0,-1))];
    await appendSnapshot('token','archive','migration-test');
    if (history[1][8] !== 'unknown' || history.at(-1)[8] !== 'manual') throw Error('legacy migration modes');
    const data = new Map();
    const env = { SESSIONS: { put: async (k,v) => data.set(k,v), delete: async k => data.delete(k),
      get: async k => JSON.parse(data.get(k)), list: async () => ({keys:[...data.keys()].map(name=>({name})),list_complete:true}) } };
    const original = appendSnapshot;
    appendSnapshot = async () => { throw Error('temporary outage'); };
    if (!(await saveActionSnapshot('token',env,'delete','event-3',3)) || data.size !== 1) throw Error('missing recovery record');
    appendSnapshot = original;
    await retrySnapshots('token',env);
    if (data.size !== 0 || history.at(-1)[6] !== '5') throw Error('recovery failed');
  })()`, ctx);
  console.log('PASS: Worker counts, conflict retries, deduplication, cumulative deletes, archive and recovery');
})().catch(e => { console.error(e); process.exitCode = 1; });
