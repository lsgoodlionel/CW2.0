// Real page in local Chrome, mocked API only. Reuse installed playwright-core; no downloads.
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'
import assert from 'node:assert/strict'
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright-core')
const source = `
import React from 'react';import {createRoot} from 'react-dom/client';import {MemoryRouter} from 'react-router-dom';
import Rules from '/src/pages/FinancialRules.tsx';
createRoot(document.getElementById('entry')).render(<MemoryRouter initialEntries={['/financial-rules'+window.location.search]}><Rules/></MemoryRouter>);`
const server=await createServer({configFile:false,root:fileURLToPath(new URL('..',import.meta.url)),esbuild:{jsx:'automatic'},logLevel:'error',server:{host:'127.0.0.1',port:0},plugins:[{name:'financial-auto-fixture',resolveId(id){if(id==='/auto-fixture.jsx')return id},load(id){if(id==='/auto-fixture.jsx')return source}}]})
const policy={label:'通用核验自动覆盖',checks:[{code:'identity',label:'主体与归属核对',basis:'当前企业与原件身份',implemented_by:'intake_perspective'}],guidance:'固定资产应具备验收与使用证据，资本化条件不从票面猜测',auto_posting:false}
const rule={code:'office',name:'办公用品已付款',signal:'办公用品',role:'buyer',event:'payment_confirmed',lines:[{side:'debit',account_code:'6602',sub_account_name:'办公费'},{side:'credit',account_code:'1002',sub_account_name:''}],standard:'small',rationale:'管理费用归属',required_evidence:'发票与本次付款原件',source_note:'财政部依据',references:[],disabled:false,usable:false,overridden:false,unavailable_reasons:['常规明细待自动准备'],matching_basis:['小企业会计准则适用','商贸行业及通用规则适用','小规模纳税人不自动抵扣进项税'],activation_state:'pending_details'}
const profile={version:'auto-test-v1',pack_version:'2026.12.6',standard:'small',industry:'trade',industry_label:'商贸',taxpayer_kind:'small',ready:true,summary:{rules:1,active:0,pending:1,overrides:0,disabled:0,accounts:1,policy_covered:1},missing_profile:[],exceptions:[],basis:[{title:'财政部科目设置依据',explanation:'明细按实际业务核算',url:'https://www.mof.gov.cn/'}],priority:['企业批准覆盖优先','系统默认自动匹配'],details:{pending:1,blocked:0},profile_note:'常规规则自动关联，例外再调整。'}
let browser
try{
 await server.listen();browser=await chromium.launch({channel:'chrome',headless:true});const page=await browser.newPage();page.setDefaultTimeout(10000)
 const errors=[],writes=[];let failAutomation=false
 page.on('pageerror',e=>errors.push(e.message))
 await page.route('**/api/**',async route=>{
  const req=route.request(),url=new URL(req.url());if(req.method()!=='GET')writes.push(req.method()+' '+url.pathname)
  let data=[]
  if(url.pathname==='/api/financial-rules/automation'){
   if(failAutomation)return route.fulfill({status:500,json:{detail:'fixture'}})
   data=profile
  }else if(url.pathname==='/api/financial-rules/packs')data={standard:'small',industry:'trade',industry_label:'商贸',pack_version:'2026.12.6',rules:[rule]}
  else if(url.pathname==='/api/financial-rules/coverage')data={account_count:1,subaccount_count:1,auto_account_count:0,policy_covered_count:1,policy_subaccount_count:1,accounts:[{code:'1601',name:'固定资产',active:true,report_key:'1601',auto_candidate:false,rule_count:0,policy,subaccounts:[{code:'160101',name:'办公设备',active:true,rule_count:0,usable_count:0,policy}]}]}
  else if(url.pathname==='/api/financial-rules/standard-accounts')data={standard:'small',source_url:'https://www.mof.gov.cn/',catalog_status:'原目录',accounts:[],migration:{voucher_entry_count:0,blocking_code_collisions:0,unmapped_legacy_accounts:[],report_status:'核验'}}
  else if(url.pathname==='/api/financial-rules/account-pack')data={standard:'small',industry:'trade',accounts:[]}
  await route.fulfill({json:data})
 })
 await page.route('**/fixture*',route=>route.fulfill({contentType:'text/html',body:'<div id="entry"></div><script type="module" src="/auto-fixture.jsx"></script>'}))
 const root=server.resolvedUrls.local[0]+'fixture'
 await page.goto(root)
 await page.getByText('已根据企业信息自动匹配，无需逐项初始化',{exact:true}).waitFor()
 assert.equal(await page.getByRole('tab').count(),4)
 assert.equal(await page.getByRole('tab',{name:'企业自动方案',exact:true}).getAttribute('aria-selected'),'true')
 assert.equal(await page.getByRole('button',{name:'预览并补齐行业明细',exact:true}).count(),0)
 await page.getByText('适用规则包、账套版本与科目覆盖是什么关系？',{exact:true}).click()
 await page.getByText(/空白表示沿用系统默认/).waitFor()
 await page.getByRole('tab',{name:'适用规则包',exact:true}).click()
 await page.getByText('使用时自动准备明细',{exact:true}).waitFor()
 await page.getByText('条件与原文',{exact:true}).click()
 await page.getByText('小规模纳税人不自动抵扣进项税',{exact:true}).waitFor()
 await page.getByRole('tab',{name:'科目覆盖',exact:true}).click()
 await page.locator('summary:visible').filter({hasText:'通用核验自动覆盖'}).click()
 await page.locator('p:visible').filter({hasText:'固定资产应具备验收与使用证据，资本化条件不从票面猜测'}).waitFor()
 assert.equal(await page.getByText('暂无预设',{exact:true}).count(),0)
 await page.getByRole('tab',{name:'默认与例外版本',exact:true}).click()
 await page.getByText('没有企业例外版本，沿用系统自动基线即可',{exact:true}).waitFor()
 await page.getByRole('button',{name:'特殊情况与高级设置',exact:true}).click()
 await page.getByRole('tab',{name:'科目迁移对照',exact:true}).waitFor()
 await page.getByRole('button',{name:'收起高级设置',exact:true}).click()
 assert.equal(await page.getByRole('tab').count(),4)
 await page.goto(root+'?tab=migration')
 await page.getByRole('tab',{name:'科目迁移对照',exact:true}).waitFor()
 assert.equal(await page.getByRole('tab',{name:'科目迁移对照',exact:true}).getAttribute('aria-selected'),'true')
 failAutomation=true;await page.goto(root)
 await page.getByText('自动方案读取失败',{exact:true}).waitFor()
 failAutomation=false;await page.getByRole('button',{name:'重新读取',exact:true}).click()
 await page.getByText('已根据企业信息自动匹配，无需逐项初始化',{exact:true}).waitFor()
 await page.goto(root+'?tab=catalog&q=office&unavailable=1')
 await page.getByText('办公用品已付款',{exact:true}).waitFor()
 assert.deepEqual(writes,[]);assert.deepEqual(errors,[])
 console.log('Passed default automation overview, four tabs, matching basis, full policy coverage, exception-only versions, legacy deep links, read failure recovery and no initialization writes')
}finally{await browser?.close();await server.close()}
