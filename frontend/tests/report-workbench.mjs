// Cached dependencies and installed Chrome; synthetic API fixtures only.
import {createServer} from 'vite'
import {fileURLToPath} from 'node:url'
import assert from 'node:assert/strict'
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE||'playwright-core')
const source=`import React from 'react';import {createRoot} from 'react-dom/client';import {MemoryRouter} from 'react-router-dom';import Workbench from '/src/components/ReportWorkbench.tsx';import Settings from '/src/pages/Settings.tsx';createRoot(document.getElementById('entry')).render(location.search.includes('settings')?<MemoryRouter initialEntries={['/settings/personnel']}><Settings admin/></MemoryRouter>:<Workbench year={2026}/>);`
const server=await createServer({configFile:false,root:fileURLToPath(new URL('..',import.meta.url)),esbuild:{jsx:'automatic'},logLevel:'error',server:{host:'127.0.0.1',port:0},plugins:[{name:'workbench-fixture',resolveId(id){if(id==='/workbench.jsx')return id},load(id){if(id==='/workbench.jsx')return source}}]})
let browser,page
try{
 await server.listen();browser=await chromium.launch({channel:'chrome',headless:true});page=await browser.newPage();page.setDefaultTimeout(12000)
 const errors=[],writes=[];page.on('pageerror',e=>errors.push(e.message));let review
 let company={id:1,name:'合成企业',accountant:'历史主管',accountant_employee_id:null,large_voucher_threshold:'0'}
 await page.route('**/api/**',async route=>{
  const path=new URL(route.request().url()).pathname;let data={}
  if(['POST','PUT'].includes(route.request().method()))writes.push({path,body:route.request().postDataJSON()})
  if(path==='/api/reports/package')data={fingerprint:'a'.repeat(64),can_submit:true,blockers:[],sections:[{key:'notes',title:'合成附注章节',basis:'准则第30号',source_url:'https://kjs.mof.gov.cn/',status:'confirmed',facts:[]}],reviews:review?[{id:1,...review,actor_name:'制表人',current:true}]:[]}
  if(path==='/api/reports/package/reviews'){review=route.request().postDataJSON();data=review}
  if(path==='/api/reports/sector')data={pending:[{item:'现金流',reason:'缺少用途证据'}],sheets:[{title:'资产负债表',rows:[{item:'发放贷款及垫款',current:'100',previous:null,formula:'净额',source_accounts:['贷款'] }]}]}
  if(path==='/api/reports/consolidation/preview')data={errors:[],pending:['须核实控制范围'],rows:[{category:'asset',account_name:'银行存款',closing:'2200',movement:'0',sources:[{entity_id:'P',source_ref:'TB-P'}]}]}
  if(path==='/api/reports/consolidation/statements/preview')data={company:'合成集团',year:2026,statements_ready:true,pending:[],sheets:[{title:'合并利润表',rows:[{item:'净利润',current:'580',previous:'100',formula:'已核验集团损益扣除内部抵销',source_url:'https://www.mof.gov.cn/'}]}]}
  if(path==='/api/company'){
   if(route.request().method()==='PUT')company=route.request().postDataJSON()
   data=company
  }
  if(path==='/api/company/staff-options')data={roles:['accountant','auditor','bookkeeper','recorder'].map(key=>({key,legacy_name:key==='accountant'?'历史主管':'',matched:!!company.accountant_employee_id,candidates:[{id:12,name:'合成主管',employee_no:'E012',positions:['会计主管']}]}))}
  await route.fulfill({json:data})
 })
 await page.route('**/fixture*',r=>r.fulfill({contentType:'text/html',body:'<div id="entry"></div><script type="module" src="/workbench.jsx"></script>'}))
 const url=server.resolvedUrls.local[0]+'fixture';await page.goto(url)
 await page.getByRole('button',{name:/合成附注章节/}).waitFor()
 const basis=page.getByRole('textbox',{name:'核验结论依据',exact:true});await basis.fill('合成完整证据与台账核验')
 assert.equal(await basis.inputValue(),'合成完整证据与台账核验')
 await page.getByRole('button',{name:'保存核验记录',exact:true}).click()
 await page.getByText('当前快照的人工核验记录已保存',{exact:true}).waitFor()
 assert.equal(writes[0].body.decision,'submit');assert.equal(writes[0].body.fingerprint,'a'.repeat(64))
 await page.getByRole('tab',{name:'金融保险专用核对',exact:true}).click();await page.getByRole('button',{name:'读取本企业专用核对表',exact:true}).click()
 await page.getByText('发放贷款及垫款',{exact:true}).waitFor();await page.getByText('待核对',{exact:true}).waitFor()
 await page.getByRole('tab',{name:'合并范围与抵销底稿',exact:true}).click()
 await page.locator('input[type=file]').setInputFiles({name:'synthetic.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify({parent_id:'P',entities:[]}))})
 await page.getByText('须核实控制范围',{exact:true}).waitFor();await page.getByText('2200',{exact:true}).waitFor()
 await page.getByRole('tab',{name:'非金融集团合并四表',exact:true}).click()
 await page.getByRole('button',{name:'导入资料计算合并四表',exact:true}).waitFor()
 await page.locator('input[type=file]').last().setInputFiles({name:'statements.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify({current:{parent_id:'P'}}))})
 await page.getByRole('cell',{name:'580',exact:true}).waitFor();await page.getByRole('cell',{name:'100',exact:true}).waitFor()
 await page.goto(url+'?settings')
 await page.getByText('财务责任人关联人员档案',{exact:true}).waitFor()
 const supervisor=page.locator('#accountant_employee_id');await supervisor.click()
 await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:'合成主管'}).click()
 await page.locator('.ant-select-selection-item').filter({hasText:'合成主管'}).first().waitFor()
 await page.getByRole('button',{name:'保存本页',exact:true}).click()
 await page.getByText('人员与审批已保存',{exact:true}).waitFor()
 assert.equal(company.accountant_employee_id,12);assert.equal(company.accountant,'合成主管')
 assert.deepEqual(errors,[])
 console.log('Passed report review UI, sector pending evidence, consolidation trial/statements import and supervisor employee association')
}catch(error){console.error('Synthetic UI diagnostics',await page?.locator('body').innerText());throw error}
finally{await browser?.close();await server.close()}
