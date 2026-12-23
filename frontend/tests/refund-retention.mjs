import {createServer} from 'vite'
import {fileURLToPath} from 'node:url'
import assert from 'node:assert/strict'
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE || 'playwright-core')
const source=`import React from 'react';import {createRoot} from 'react-dom/client';
import Billing from '/src/pages/BillingAftercare.tsx';import Lifecycle from '/src/pages/DataLifecycle.tsx';
createRoot(document.getElementById('entry')).render(<><Billing orders={[{state:'paid',provider:'alipay',amount_fen:10000,order_no:'fixture-order',plan_snapshot:{name:'月度'}}]}/><Lifecycle platform/></>);`
const server=await createServer({configFile:false,root:fileURLToPath(new URL('..',import.meta.url)),esbuild:{jsx:'automatic'},logLevel:'error',server:{host:'127.0.0.1',port:0,hmr:false},plugins:[{name:'refund-test',resolveId(id){if(id==='/fixture.jsx')return id},load(id){if(id==='/fixture.jsx')return source}}]})
let browser
try{
 await server.listen()
 browser=await chromium.launch({channel:'chrome',headless:true})
 const page=await browser.newPage()
 const errors=[],posts=[]
 page.on('pageerror',error=>errors.push(error.message))
 await page.route('**/api/**',async route=>{
   const path=new URL(route.request().url()).pathname
   let data={}
   if(route.request().method()==='POST')posts.push(route.request().postDataJSON())
   else if(path.endsWith('refund-quote'))data={quote_digest:'a'.repeat(64),calculation:{start:'2026-12-01',end:'2026-12-31',amount_fen:6774,total_days:31,unused_days:21,previous_refunded_fen:0}}
   else if(path.endsWith('aftercare'))data={refunds:[],invoices:[]}
   else if(path.endsWith('data-lifecycle'))data={policy:{enabled:false,response_workdays:15,business_days:30,backup_days:90,security_log_days:180,email_challenge_days:30},policy_revision:0,journal_ready:false,requests:[]}
   else throw Error('unexpected request '+path)
   await route.fulfill({json:data})
 })
 await page.route('**/fixture',route=>route.fulfill({contentType:'text/html',body:'<div id="entry"></div><script type="module" src="/fixture.jsx"></script>'}))
 await page.goto(server.resolvedUrls.local[0]+'fixture')
 assert(await page.getByRole('button',{name:'启用定时清理'}).isDisabled())
 await page.getByRole('button',{name:/申请退款：/}).click()
 await page.getByText('本次拟退 ¥67.74',{exact:true}).waitFor()
 await page.getByRole('textbox',{name:'退款原因'}).fill('合成申请核算未使用服务期')
 await page.getByRole('button',{name:'提交退款申请'}).click()
 await page.getByRole('dialog').waitFor({state:'hidden'})
 assert.equal(posts.length,1)
 assert.equal(posts[0].quote_digest,'a'.repeat(64))
 assert(posts[0].request_key)
 assert.deepEqual(errors,[])
 console.log('Chrome passed: quoted amount, application payload, journal setup guard')
}finally{await browser?.close();await server.close()}
