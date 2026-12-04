// Installed Chrome + actual Pydantic schema; synthetic evidence only, no external model.
import {createServer} from 'vite'
import {fileURLToPath} from 'node:url'
import {execFileSync} from 'node:child_process'
import {writeFileSync} from 'node:fs'
import assert from 'node:assert/strict'
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE||'playwright-core')
const backend=fileURLToPath(new URL('../../backend',import.meta.url))
const fixture=JSON.parse(execFileSync(process.env.CW_TEST_PYTHON||backend+'/.venv/bin/python',['-c','import json; from app.valuation_workpapers import template; print(json.dumps(template(2026)))'],{cwd:backend,encoding:'utf8'}))
const source=`import React,{useState} from 'react';import {createRoot} from 'react-dom/client';import Editor from '/src/components/StructuredEvidenceEditor.tsx';function App(){const [value,setValue]=useState(${JSON.stringify(fixture.blank)});return <><Editor schema={${JSON.stringify(fixture.input_schema)}} value={value} onChange={setValue}/><button onClick={()=>fetch('/capture',{method:'POST',body:JSON.stringify(value)})}>保存参数草稿</button></>}createRoot(document.getElementById('root')).render(<App/>);`
const server=await createServer({configFile:false,root:fileURLToPath(new URL('..',import.meta.url)),esbuild:{jsx:'automatic'},logLevel:'error',server:{host:'127.0.0.1',port:0,hmr:false},plugins:[{name:'valuation-fixture',resolveId(id){if(id==='/valuation.jsx')return id},load(id){if(id==='/valuation.jsx')return source}}]})
let browser,page
try{
 await server.listen();browser=await chromium.launch({channel:'chrome',headless:true});page=await browser.newPage();page.setDefaultTimeout(12000)
 let captured;const errors=[];page.on('pageerror',e=>errors.push(e.message))
 await page.route('**/capture',r=>{captured=r.request().postDataJSON();return r.fulfill({json:{saved:true}})})
 await page.route('**/fixture',r=>r.fulfill({contentType:'text/html',body:'<div id="root"></div><script type="module" src="/valuation.jsx"></script>'}))
 await page.goto(server.resolvedUrls.local[0]+'fixture')
 await page.getByRole('textbox',{name:'测算资料 / 现金流估值 / 计量对象编号',exact:true}).fill('SYN-UI-VALUATION')
 await page.getByRole('button',{name:'新增明确预测现金流',exact:true}).click()
 await page.getByText('第1项',{exact:true}).click()
 await page.getByRole('textbox',{name:'测算资料 / 现金流估值 / 明确预测现金流第1项 / 现金流事件编号',exact:true}).fill('SYN-FLOW-1')
 await page.getByRole('textbox',{name:'测算资料 / 现金流估值 / 明确预测现金流第1项 / 距计量日年数',exact:true}).fill('1.5')
 await page.getByRole('textbox',{name:'测算资料 / 现金流估值 / 明确预测现金流第1项 / 金额（按输入单位）',exact:true}).fill('123456789012345.123456')
 const posted=page.waitForResponse(r=>r.url().endsWith('/capture'))
 await page.getByRole('button',{name:'保存参数草稿',exact:true}).click();await posted
 assert.equal(captured.dcf.flows[0].amount,'123456789012345.123456')
 assert.equal(captured.dcf.flows[0].years,'1.5')
 assert.equal(captured.dcf.flows[0].complete,false)
 assert.equal(captured.dcf.curve,undefined)
 assert.deepEqual(errors,[])
 execFileSync(process.env.CW_TEST_PYTHON||backend+'/.venv/bin/python',['-c','import json,sys; from app.valuation_workpapers import workspace_validate,workspace_preview; raw=json.load(sys.stdin); normalized=workspace_validate(raw); assert not workspace_preview(None,normalized)["valuation_ready"]'],{cwd:backend,input:JSON.stringify(captured),encoding:'utf8'})
 writeFileSync('/tmp/cw-valuation-ui-captured.json',JSON.stringify(captured))
 console.log('Passed actual-schema Chrome valuation draft: exact decimal, missing curve and unconfirmed evidence stay pending')
}catch(error){console.error('Synthetic valuation UI',await page?.locator('body').innerText());throw error}
finally{await browser?.close();await server.close()}
