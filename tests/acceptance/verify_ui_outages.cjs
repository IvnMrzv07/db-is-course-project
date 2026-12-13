const fs=require('node:fs');const assert=require('node:assert/strict');const {execFileSync}=require('node:child_process');const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const base='http://127.0.0.1:8081', headers={Authorization:'Bearer '+process.env.OPERATOR_TOKEN};
const args=['compose','-p','cs-acceptance','-f','docker-compose.yml','-f','deploy/docker-compose.acceptance.yml'];
function docker(...a){execFileSync('docker',[...args,...a],{stdio:'pipe',timeout:120000,env:{...process.env,HTTP_PORT:'8081'}})}
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH});const p=await b.newPage();const evidence={verified_at:new Date().toISOString(),isolated_project:'cs-acceptance',checks:[]};try{
await p.goto(base);await p.locator('.document').first().waitFor();docker('stop','mongo');let r=await p.request.get(base+'/api/v1/documents');assert.equal(r.status(),503);await p.getByRole('button',{name:'Знайти'}).click();await p.getByRole('alert').filter({hasText:'Сервіс тимчасово недоступний'}).first().waitFor({timeout:30000});await p.getByRole('button',{name:'Повторити запит'}).waitFor({timeout:30000});docker('start','mongo');await p.getByRole('button',{name:'Повторити запит'}).click();await p.locator('.document').first().waitFor({timeout:30000});evidence.checks.push('MongoDB_outage_503_localized_UI_retry_recovery');
await p.getByRole('button',{name:'Імпорт та моніторинг'}).click();
await p.getByLabel('Токен',{exact:true}).fill(process.env.OPERATOR_TOKEN);
await p.getByRole('button',{name:'Підключитися'}).click();
await p.locator('.job').first().waitFor();
docker('stop','mongo');
r=await p.request.get(base+'/api/v1/replays',{headers,timeout:30000});
assert.equal(r.status(),503);
const importAlert=p.getByRole('alert').filter({hasText:'Сервіс тимчасово недоступний'});
await importAlert.waitFor({timeout:30000});
docker('start','mongo');
await importAlert.waitFor({state:'hidden',timeout:30000});
await p.locator('.job').first().waitFor();
evidence.checks.push('MongoDB_import_outage_503_localized_UI_automatic_recovery');
docker('stop','ingestion_worker');for(let n=0;n<21;n++){const created=await p.request.post(base+'/api/v1/replays',{headers:{...headers,'Idempotency-Key':crypto.randomUUID()},data:{snapshot_id:'kaggle-cs',target_rate:10}});assert.equal(created.status(),202);const job=await created.json();const paused=await p.request.post(base+'/api/v1/replays/'+job.id+'/pause',{headers});assert.equal(paused.status(),200)}
const pages=p.getByRole('navigation',{name:'Сторінки історії імпорту'});await pages.getByRole('button',{name:'Далі'}).waitFor();await p.waitForFunction(()=>Array.from(document.querySelectorAll('nav[aria-label="Сторінки історії імпорту"] button')).some(x=>x.textContent.includes('Далі')&&!x.disabled));await pages.getByRole('button',{name:'Далі'}).click();await pages.getByText('Сторінка 2 із',{exact:false}).waitFor();await p.waitForFunction(()=>document.querySelectorAll('.job').length<20);evidence.checks.push('real_import_history_second_page');
fs.mkdirSync('artifacts/test-results',{recursive:true});
fs.writeFileSync('artifacts/test-results/ui-mongo-outage-check.json',JSON.stringify(evidence,null,2)+'\n');
console.log(JSON.stringify(evidence));
}finally{docker('start','mongo','ingestion_worker');await b.close()}})().catch(e=>{console.error(e);process.exit(1)});
