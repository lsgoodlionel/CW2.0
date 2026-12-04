// Installed Chrome, cached modules, real backend form metadata; no model calls.
import {createServer} from 'vite'
import {fileURLToPath} from 'node:url'
import {writeFileSync} from 'node:fs'
import {execFileSync} from 'node:child_process'
import assert from 'node:assert/strict'
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE||'playwright-core')
const fixture=JSON.parse(execFileSync(process.env.CW_TEST_PYTHON||fileURLToPath(new URL('../../backend/.venv/bin/python',import.meta.url)),['-c',"import json; from app.sector_statements import evidence_forms,PeriodEvidence; print(json.dumps(dict(forms=evidence_forms(),period=PeriodEvidence(basis='模板：尚需实际核实',complete=False).model_dump(mode='json'))))"],{cwd:fileURLToPath(new URL('../../backend',import.meta.url)),encoding:'utf8'}))
const initial={year:2026,sector:'insurance',current:fixture.period,comparative:fixture.period}
const source=`import React,{useState} from 'react';import {createRoot} from 'react-dom/client';import Editor from '/src/components/SectorEvidenceEditor.tsx';import {http} from '/src/api.ts';function App(){const [data,setData]=useState(${JSON.stringify(initial)});const [saved,setSaved]=useState(false);return <><Editor value={data} onChange={setData} year={2026}/><button onClick={async()=>{await http.post('/reports/sector/statements/preview',data);setSaved(true)}}>保存证据草稿</button>{saved&&<p>证据草稿已提交，尚未确认完整</p>}</>}createRoot(document.getElementById('root')).render(<App/>);`
const server=await createServer({configFile:false,root:fileURLToPath(new URL('..',import.meta.url)),esbuild:{jsx:'automatic'},logLevel:'error',server:{host:'127.0.0.1',port:0,hmr:false},plugins:[{name:'evidence-fixture',resolveId(id){if(id==='/evidence.jsx')return id},load(id){if(id==='/evidence.jsx')return source}}]})
let browser,page
try{
 await server.listen();browser=await chromium.launch({channel:'chrome',headless:true});page=await browser.newPage();page.setDefaultTimeout(12000)
 const errors=[];let captured;page.on('pageerror',e=>errors.push(e.message))
 await page.route('**/api/reports/sector/statements/template*',r=>r.fulfill({json:{forms:fixture.forms}}))
 await page.route('**/api/reports/sector/statements/preview',r=>{captured=r.request().postDataJSON();return r.fulfill({json:{statements_ready:false,pending:['尚需核实']}})})
 await page.route('**/fixture',r=>r.fulfill({contentType:'text/html',body:'<div id="root"></div><script type="module" src="/evidence.jsx"></script>'}))
 await page.goto(server.resolvedUrls.local[0]+'fixture')
 await page.getByRole('button',{name:/保险及再保险合同组与滚动核验/}).click()
 await page.getByRole('button',{name:'新增待核实合同组',exact:true}).click()
 await page.getByRole('textbox',{name:'current合同组0group_id',exact:true}).fill('GROUP-ONLY-SYNTHETIC')
 await page.getByRole('textbox',{name:'current合同组0portfolio',exact:true}).fill('合成组合A')
 await page.getByRole('combobox',{name:'current合同组0kind',exact:true}).click()
 await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:/^签发合同$/}).click()
 await page.getByRole('combobox',{name:'current合同组0method',exact:true}).click()
 await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:/^一般计量模型$/}).click()
 await page.getByRole('textbox',{name:'current合同组0依据',exact:true}).fill('合成精算草稿，尚未确认全部输入')
 const csm=fixture.forms.insurance_groups.numbers.find(f=>f.key==='csm_opening').label
 await page.getByRole('textbox',{name:'current合同组0'+csm,exact:true}).fill('100.25')
 await page.getByRole('button',{name:'保存证据草稿',exact:true}).click()
 await page.getByText('证据草稿已提交，尚未确认完整',{exact:true}).waitFor()
 assert.equal(captured.current.insurance_groups[0].csm_opening,'100.25')
 assert.equal(captured.current.insurance_groups[0].csm_closing,null)
 assert.equal(captured.current.insurance_groups[0].complete,false)
 assert.equal(captured.current.insurance_groups[0].basis,'合成精算草稿，尚未确认全部输入')
 assert.equal(captured.current.complete,false)
 assert.deepEqual(errors,[])
 writeFileSync('/tmp/cw-v32-sector-ui-captured.json',JSON.stringify(captured))
 console.log('Passed insurance draft UI: typed amount preserved, unknown stays null, no automatic confirmation')
}catch(error){console.error('Synthetic sector UI body',await page?.locator('body').innerText());throw error}
finally{await browser?.close();await server.close()}
