// Installed Chrome and existing playwright-core only, no dependency downloads.
import {createServer} from 'vite'
import {fileURLToPath} from 'node:url'
import assert from 'node:assert/strict'
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE || 'playwright-core')
const source=`import React from 'react';import {createRoot} from 'react-dom/client';import AI from '/src/pages/AISettings.tsx';import Reports from '/src/pages/Reports.tsx';createRoot(document.getElementById('entry')).render(window.location.search.includes('reports')?<Reports/>:<AI/>);`
const server=await createServer({configFile:false,root:fileURLToPath(new URL('..',import.meta.url)),esbuild:{jsx:'automatic'},logLevel:'error',server:{host:'127.0.0.1',port:0},plugins:[{name:'acceptance-fixture',resolveId(id){if(id==='/acceptance.jsx')return id},load(id){if(id==='/acceptance.jsx')return source}}]})
let browser
try{
 await server.listen();browser=await chromium.launch({channel:'chrome',headless:true});const page=await browser.newPage();page.setDefaultTimeout(12000)
 const errors=[],writes=[];page.on('pageerror',e=>errors.push(e.message))
 await page.route('**/api/**',async route=>{
  const path=new URL(route.request().url()).pathname
  if(route.request().method()==='POST')writes.push(path)
  let data={}
  if(path==='/api/llm-settings')data={base_url:'https://example.com/',model:'test-model',enabled:true,has_api_key:true}
  if(path==='/api/llm-settings/evaluate')data={total:4,correct:2,incorrect:1,abstained:0,error:1,scope:'固定公开案例建议评估',results:[{case_id:'office',expected_account_code:'6602',predicted_account_code:'6602',status:'correct',answer_kind:'policy_derived',source_url:'https://www.mof.gov.cn/'}]}
  if(path==='/api/reports/profile')data={enterprise:true}
  if(path==='/api/reports/enterprise')data={company:'合成企业',period:'2026年度',notes:['核对版'],issues:[],applicability:{industry_label:'农业',required_disclosures:['生物资产折旧及减值'],sources:[{title:'准则依据',url:'https://www.mof.gov.cn/'}]},sheets:['资产负债表','利润表','现金流量表','所有者权益变动表','勾稽'].map(title=>({title,labels:['本期','比较期'],rows:[{item:'生产性生物资产',current:title==='勾稽'?'0':'85000',previous:'0',source_accounts:['生产性生物资产','累计折旧'],formula:'原值减折旧减减值',basis:'财政部格式'}]}))}
  if(path==='/api/reports/enterprise-worksheet')data=[]
  await route.fulfill({json:data})
 })
 await page.route('**/fixture*',r=>r.fulfill({contentType:'text/html',body:'<div id="entry"></div><script type="module" src="/acceptance.jsx"></script>'}))
 const url=server.resolvedUrls.local[0]+'fixture'
 await page.goto(url);await page.getByRole('button',{name:'运行公开案例模型评估',exact:true}).click()
 await page.getByText('共 4 例，正确 2，错误 1，弃答 0，调用失败 1。',{exact:true}).waitFor()
 await page.getByRole('link',{name:'法规推导',exact:true}).waitFor()
 assert.deepEqual(writes,['/api/llm-settings/evaluate'])
 await page.goto(url+'?reports');await page.getByRole('tab',{name:'资产负债表',exact:true}).waitFor()
 await page.getByText('计算与来源',{exact:true}).first().click();await page.getByText('原值减折旧减减值',{exact:true}).first().waitFor()
 await page.getByRole('tab',{name:'附注与待核对',exact:true}).click();await page.getByText('生物资产折旧及减值',{exact:true}).waitFor()
 assert.deepEqual(errors,[]);assert.equal(writes.length,1)
 console.log('Passed public model evaluation display, no financial writes, report source formulas and industry disclosures')
}finally{await browser?.close();await server.close()}
