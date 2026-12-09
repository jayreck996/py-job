const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('worker/src/index.js','utf8').replace('export class PullLog','class PullLog').replace('export default {','const worker = {');
const ctx = vm.createContext({Request,Response,Headers,URL,TextEncoder,TextDecoder});
vm.runInContext(source,ctx);
(async()=>{
 await vm.runInContext(`(async()=>{
   const accepted=[];
   commitPullLog=async(token,record)=>{accepted.push(record);return {ok:true};};
   const env={STATUS_INGEST_TOKEN:'test-secret',PAGES_ORIGIN:'https://example.test'};
   const event={workflow:'review',run_id:'48270005178',event_id:'524abe0b65e646efb7ebacca18c1bc2b',event:'task-complete',job_id:'4496758789',state:'needs-review',reason_code:'job_page_unconfirmed'};
   const send=body=>reportPullLog(new Request('https://example.test/api/pull-log/report',{method:'POST',headers:{Authorization:'Bearer test-secret','X-GitHub-Token':'test-github-token','Content-Type':'application/json'},body:JSON.stringify(body)}),env);
   for(const type of ['task-complete','job-result']){
     const response=await send({...event,event:type});
     if(response.status!==200)throw Error('Valid unconfirmed result rejected: '+await response.text());
   }
   if(accepted.length!==2 || accepted.some(r=>r.reason_code!=='job_page_unconfirmed'))throw Error('Reason not preserved');
   const invalid=await send({...event,reason_code:'invented-code'});
   if(invalid.status!==400 || accepted.length!==2)throw Error('Invalid reason accepted');
 })()`,ctx);
 console.log('PASS: unconfirmed task-complete/job-result accepted and committed; invalid reasons rejected');
})().catch(error=>{console.error(error);process.exitCode=1;});
