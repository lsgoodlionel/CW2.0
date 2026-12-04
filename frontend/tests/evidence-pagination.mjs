// Actual backend Fact schema, synthetic rows; ensure filtering edits the original financial row.
import {createServer} from 'vite'
import {fileURLToPath} from 'node:url'
import {execFileSync} from 'node:child_process'
import assert from 'node:assert/strict'
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE||'playwright-core')
const backend=fileURLToPath(new URL('../../backend',import.meta.url)),python=process.env.CW_TEST_PYTHON||backend+'/.venv/bin/python'
const schema=JSON.parse(execFileSync(python,['-c',"import json;from pydantic import BaseModel,Field;from app.regulatory_workpapers import Fact\nclass Rows(BaseModel):\n facts:list[Fact]=Field(title='实际明细')\nprint(json.dumps(Rows.model_json_schema()))"],{cwd:backend,encoding:'utf8'}))
const initial={facts:Array.from({length:20},(_,i)=>({key:'SYN-'+(i+1),value:String(i+1),source_ref:'合成来源'+(i+1),complete:true}))}
const names=Object.fromEntries(initial.facts.map((row,index)=>[row.key,'合成项目'+(index+1)]))
const source=`import React,{useState} from 'react';import {createRoot} from 'react-dom/client';import Editor from '/src/components/StructuredEvidenceEditor.tsx';function App(){const [value,setValue]=useState(${JSON.stringify(initial)});return <><Editor schema={${JSON.stringify(schema)}} value={value} onChange={setValue} fieldLabels={${JSON.stringify(names)}}/><button onClick={()=>fetch('/capture',{method:'POST',body:JSON.stringify(value)})}>保存索引测试</button></>}createRoot(document.getElementById('root')).render(<App/>);`
const server=await createServer({configFile:false,root:fileURLToPath(new URL('..',import.meta.url)),esbuild:{jsx:'automatic'},logLevel:'error',server:{host:'127.0.0.1',port:0,hmr:false},plugins:[{name:'pagination-fixture',resolveId(id){if(id==='/pagination.jsx')return id},load(id){if(id==='/pagination.jsx')return source}}]})
let browser,page
try{
 await server.listen();browser=await chromium.launch({channel:'chrome',headless:true});page=await browser.newPage();page.setDefaultTimeout(12000)
 let captured;const errors=[];page.on('pageerror',e=>errors.push(e.message))
 await page.route('**/capture',r=>{captured=r.request().postDataJSON();return r.fulfill({json:{saved:true}})})
 await page.route('**/fixture',r=>r.fulfill({contentType:'text/html',body:'<div id="root"></div><script type="module" src="/pagination.jsx"></script>'}))
 await page.goto(server.resolvedUrls.local[0]+'fixture')
 assert.equal(await page.getByText('合成项目20',{exact:true}).count(),0)
 await page.getByRole('textbox',{name:'测算资料 / 实际明细查找明细',exact:true}).fill('合成项目20')
 await page.getByText('合成项目20',{exact:true}).click()
 await page.getByRole('textbox',{name:'测算资料 / 实际明细第20项 / 金额或百分点',exact:true}).fill('88.123456')
 const saved=page.waitForResponse(r=>r.url().endsWith('/capture'));await page.getByRole('button',{name:'保存索引测试',exact:true}).click();await saved
 assert.equal(captured.facts.length,20)
 assert.equal(captured.facts[19].value,'88.123456')
 assert.equal(captured.facts[0].value,'1')
 assert.equal(captured.facts[0].complete,true)
 assert.equal(captured.facts[19].complete,false)
 assert.deepEqual(errors,[])
 console.log('Passed paginated actual-schema evidence: filtered row20 preserved original index, precision and unconfirmed state')
}catch(error){console.error('Synthetic pagination UI',await page?.locator('body').innerText());throw error}
finally{await browser?.close();await server.close()}
