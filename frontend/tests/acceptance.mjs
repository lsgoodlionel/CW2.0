// Installed Chrome and existing playwright-core only, no dependency downloads.
import {createServer} from 'vite'
import {fileURLToPath} from 'node:url'
import assert from 'node:assert/strict'
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE || 'playwright-core')
const source=`import React from 'react';import {createRoot} from 'react-dom/client';import AI from '/src/pages/AISettings.tsx';import Reports from '/src/pages/Reports.tsx';createRoot(document.getElementById('entry')).render(window.location.search.includes('reports')?<Reports/>:<AI/>);`
const server=await createServer({configFile:false,root:fileURLToPath(new URL('..',import.meta.url)),esbuild:{jsx:'automatic'},logLevel:'error',server:{host:'127.0.0.1',port:0,hmr:false},plugins:[{name:'acceptance-fixture',resolveId(id){if(id==='/acceptance.jsx')return id},load(id){if(id==='/acceptance.jsx')return source}}]})
let browser
try{
 await server.listen();browser=await chromium.launch({channel:'chrome',headless:true});const page=await browser.newPage();page.setDefaultTimeout(12000)
 const errors=[],writes=[],factBodies=[]
 const basisText='已核对合成期初和本年账务数据'
 let savedFact,persistedReads=0
 page.on('pageerror',e=>errors.push(e.message))
 await page.route('**/api/**',async route=>{
  const path=new URL(route.request().url()).pathname
  if(['POST','PUT'].includes(route.request().method()))writes.push(path)
  let data={}
  if(path==='/api/llm-settings')data={base_url:'https://example.com/',model:'test-model',enabled:true,has_api_key:true}
  if(path==='/api/llm-settings/evaluations')data={job_id:1,status:'pending'}
  if(path==='/api/llm-settings/evaluations/1')data={status:'complete',result:{total:4,correct:2,incorrect:1,abstained:0,error:1,scope:'固定公开案例建议评估',results:[{case_id:'office',expected_account_code:'6602',predicted_account_code:'6602',status:'correct',answer_kind:'policy_derived',source_url:'https://www.mof.gov.cn/'}]}}
  if(path==='/api/reports/profile')data={enterprise:true}
  if(path==='/api/reports/enterprise')data={company:'合成企业',period:'2026年度',notes:['核对版'],issues:[],applicability:{industry_label:'农业',required_disclosures:['生物资产折旧及减值'],sources:[{title:'准则依据',url:'https://www.mof.gov.cn/'}]},sheets:['资产负债表','利润表','现金流量表','所有者权益变动表','勾稽'].map(title=>({title,labels:['本期','比较期'],rows:[{item:'生产性生物资产',current:title==='勾稽'?'0':'85000',previous:'0',source_accounts:['生产性生物资产','累计折旧'],formula:'原值减折旧减减值',basis:'财政部格式'}]}))}
  if(path==='/api/reports/enterprise-worksheet')data=[]
  if(path==='/api/reports/disclosures'){
    if(route.request().method()==='PUT'){
     const body=route.request().postDataJSON()
     factBodies.push(body)
     savedFact=body.facts.find(fact=>fact.key==='data_complete')
    }
    if(route.request().method()==='GET'&&savedFact)persistedReads++
    data={year:2026,can_edit:true,can_confirm:false,data_complete:false,balance_convention:'借方为正、贷方为负',facts:[
      {key:'data_complete',label:'本年及期初账务数据完整',kind:'boolean',required:true,value:savedFact?.value??null,status:savedFact?.status??'pending',basis:savedFact?.basis,editable:true,source:'合成说明'},
      {key:'eps_weighted_shares',label:'普通股加权平均数',kind:'decimal',required:false,value:null,status:'pending',editable:true}],
      pending:[],numeric_notes:[],equity:{columns:['实收资本'],rows:[],unclassified:[],checks:{}},tax_depreciation_checks:[]}
  }
  await route.fulfill({json:data})
 })
 await page.route('**/fixture*',r=>r.fulfill({contentType:'text/html',body:'<div id="entry"></div><script type="module" src="/acceptance.jsx"></script>'}))
 const url=server.resolvedUrls.local[0]+'fixture'
 await page.goto(url);await page.getByRole('button',{name:'运行公开案例模型评估',exact:true}).click()
 await page.getByText('共 4 例，正确 2，错误 1，弃答 0，调用失败 1。',{exact:true}).waitFor()
 await page.getByRole('link',{name:'法规推导',exact:true}).waitFor()
 assert.deepEqual(writes,['/api/llm-settings/evaluations'])
 await page.goto(url+'?reports');await page.getByRole('tab',{name:'资产负债表',exact:true}).waitFor()
 await page.getByText('计算与来源',{exact:true}).first().click();await page.getByText('原值减折旧减减值',{exact:true}).first().waitFor()
 await page.getByRole('tab',{name:'附注与待核对',exact:true}).click();await page.getByText('生物资产折旧及减值',{exact:true}).waitFor()
 await page.getByRole('tab',{name:'数值附注与例外',exact:true}).click()
 const choice=page.getByRole('combobox',{name:'本年及期初账务数据完整',exact:true});await choice.waitFor()
 assert.equal(await page.getByRole('spinbutton',{name:'普通股加权平均数',exact:true}).count(),0)
 const basisInput=page.getByRole('textbox',{name:'本次披露调整依据',exact:true})
 const focusReturns=[]
 await page.exposeFunction('recordDisclosureFocusReturn',()=>focusReturns.push(true))
 await basisInput.evaluate(input=>{
  input.addEventListener('focusout',event=>{
   if(event.relatedTarget?.getAttribute('aria-label')==='本年及期初账务数据完整'){
    void window.recordDisclosureFocusReturn()
   }
  })
 })
 await choice.click()
 await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:/^是$/}).click()
 await basisInput.click()
 await page.keyboard.insertText(basisText)
 assert.equal(await basisInput.inputValue(),basisText)
 await page.getByRole('button',{name:'保存本次事实并重新核验',exact:true}).click()
 try{await page.getByText('披露事实已保存，数值和例外已重新核对',{exact:true}).waitFor()}
 catch(e){console.error('Disclosure diagnostics',JSON.stringify({writes,factBodies,errors,choice:await choice.textContent(),basis:await page.getByRole('textbox',{name:'本次披露调整依据',exact:true}).inputValue(),saveDisabled:await page.getByRole('button',{name:'保存本次事实并重新核验',exact:true}).isDisabled(),body:await page.locator('body').innerText()}));throw e}
 assert.deepEqual(factBodies,[{facts:[{key:'data_complete',value:true,status:'confirmed',basis:basisText}]}])
 assert.deepEqual(focusReturns,[],'选择下拉选项后，焦点不得从依据输入框返回下拉框')
 await page.getByRole('row',{name:/本年及期初账务数据完整.*已确认/}).waitFor()
 const readsBeforeReload=persistedReads
 await page.reload();await page.getByRole('tab',{name:'数值附注与例外',exact:true}).click()
 await page.getByRole('row',{name:/本年及期初账务数据完整.*已确认/}).waitFor()
 assert.ok(persistedReads>readsBeforeReload)
 assert.deepEqual(errors,[]);assert.deepEqual(writes,['/api/llm-settings/evaluations','/api/reports/disclosures'])
 console.log('Passed asynchronous model evaluation, source formulas, required-only disclosures and persisted fact request')
}finally{await browser?.close();await server.close()}
