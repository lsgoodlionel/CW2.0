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
 let workspace
 const workspaceResult={pending:[{title:'应收账款',reason:'须核实资料'}],errors:[],notes:[{id:'receivables',title:'应收账款明细',status:'pending',required:true,trigger_reason:'存在已过账应收账款',source:{title:'准则依据',url:'https://kjs.mof.gov.cn/'},missing:[],subledger_rows:[{name:'应收账款',sub_account:'合成客户',opening:'99999999999999.99',debit:'0.02',credit:'0.01',closing:'100000000000000.00',sources:[{entry_id:1,voucher_id:1,voucher_no:'SAMPLE-1'}]}]}]}
 let company={id:1,name:'合成企业',accountant:'历史主管',accountant_employee_id:null,large_voucher_threshold:'0'}
 await page.route('**/api/**',async route=>{
  const path=new URL(route.request().url()).pathname;let data={}
  if(['POST','PUT'].includes(route.request().method()))writes.push({path,body:route.request().postDataJSON()})
  if(path==='/api/reports/package')data={fingerprint:'a'.repeat(64),can_submit:true,blockers:[],sections:[{key:'notes',title:'合成附注章节',basis:'准则第30号',source_url:'https://kjs.mof.gov.cn/',status:'confirmed',facts:[]}],reviews:review?[{id:1,...review,actor_name:'制表人',current:true}]:[]}
  if(path==='/api/reports/package'&&new URL(route.request().url()).searchParams.get('notes_workspace_id')==='10')data.notes_source={id:10,title:workspace.title,revision:workspace.revision}
  if(path==='/api/reports/workspaces'){
   if(route.request().method()==='POST'){workspace={...route.request().postDataJSON(),id:10,revision:1,status:'draft',status_label:'草稿',kind_label:'法定附注',stale:false,ready:false,fingerprint:'b'.repeat(64),events:[],result:workspaceResult};data=workspace}
   else data=workspace?[workspace]:[]
  }
  if(path==='/api/reports/workspaces/10'){
   if(route.request().method()==='PUT')workspace={...workspace,...route.request().postDataJSON(),revision:workspace.revision+1}
   data=workspace
  }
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
 await page.getByRole('button',{name:'按企业信息新建底稿',exact:true}).click()
 await page.getByText('底稿已保存，可随时重新打开',{exact:true}).waitFor()
 await page.getByRole('button',{name:/应收账款明细/}).click()
 await page.getByRole('button',{name:'从账内明细预填调节表',exact:true}).click()
 assert.equal(await page.getByRole('textbox',{name:'应收账款明细changes0',exact:true}).inputValue(),'0.010000')
 assert.equal(await page.getByRole('textbox',{name:'应收账款明细closing0',exact:true}).inputValue(),'100000000000000.00')
 assert.equal(await page.getByRole('button',{name:'执行底稿处理',exact:true}).isDisabled(),true)
 await page.getByRole('button',{name:'保存修订并重新核验',exact:true}).click()
 await page.getByText('修订已保存，旧签收不再适用于新修订',{exact:true}).waitFor()
 assert.equal(workspace.payload.evidence[0].complete,false)
 assert.equal(workspace.payload.evidence[0].rows[0].changes,'0.010000')
 await page.getByRole('button',{name:'将已保存附注纳入核验包',exact:true}).click()
 await page.getByText('本核验包采用：2026年法定附注模板 · 修订2',{exact:true}).waitFor()
 await page.getByRole('button',{name:/合成附注章节/}).waitFor()
 const basis=page.getByRole('textbox',{name:'核验结论依据',exact:true});await basis.fill('合成完整证据与台账核验')
 assert.equal(await basis.inputValue(),'合成完整证据与台账核验')
 await page.getByRole('button',{name:'保存核验记录',exact:true}).click()
 await page.getByText('当前快照的人工核验记录已保存',{exact:true}).waitFor()
 const reviewWrite=writes.find(item=>item.path==='/api/reports/package/reviews')
 assert.equal(reviewWrite.body.decision,'submit');assert.equal(reviewWrite.body.fingerprint,'a'.repeat(64))
 assert.equal(reviewWrite.body.notes_workspace_id,10)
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
 console.log('Passed saved workspace, exact ledger prefill, report review, sector evidence, consolidation and supervisor association')
}catch(error){console.error('Synthetic UI diagnostics',await page?.locator('body').innerText());throw error}
finally{await browser?.close();await server.close()}
