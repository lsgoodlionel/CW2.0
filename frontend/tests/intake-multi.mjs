// Run with node tests/intake-multi.mjs and playwright-core + local Chrome.
// PLAYWRIGHT_MODULE may point at an existing external playwright-core/index.mjs.
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'
import assert from 'node:assert/strict'
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE || 'playwright-core')
const source=`
import React from 'react'
import {createRoot} from 'react-dom/client'
import {MemoryRouter, Routes, Route, useLocation} from 'react-router-dom'
import Intake from '/src/pages/Intake.tsx'
function Result(){const loc = useLocation(); return <span id="next">{loc.pathname+loc.search}</span>}
createRoot(document.getElementById('entry')).render(<MemoryRouter initialEntries={['/intake']}><Routes><Route path="/intake" element={<Intake/>}/><Route path="/vouchers/:id" element={<Result/>}/></Routes></MemoryRouter>)`
const server=await createServer({configFile:false,root:fileURLToPath(new URL('..',import.meta.url)),
  esbuild:{jsx:'automatic'},logLevel:'error',
  server:{host:'127.0.0.1',port:0},plugins:[{
    name:'temporary-inspection',resolveId(id){if(id==='/testEntry.jsx') return id},
    load(id){if(id==='/testEntry.jsx') return source}}]})
let browser
try {
 await server.listen()
 browser=await chromium.launch({channel:'chrome',headless:true})
 const page=await browser.newPage()
 page.setDefaultTimeout(12000)
 const errors=[], docs=[], groups=[], uploads=[], confirmations=[], focused=[]
 let inaccessibleDocument
 page.on('pageerror',error=>errors.push(error.message))
 const reason='同一笔差旅报销业务'
 await page.route('**/api/**',async route=>{
   const req=route.request(), url=new URL(req.url())
   let json=[]
   if(url.pathname==='/api/intake/manual-groups' && req.method()==='GET') json=[]
   else if(url.pathname==='/api/intake/groups/perspective' && req.method()==='POST') {
     json={documents:req.postDataJSON().document_ids.map(document_id=>({document_id,
       trade_role:'buyer',trade_label:'本企业购买方',cash_direction:'unknown',cash_label:'收付方向待核',
       category:'purchase',category_label:'采购、费用或资产候选',basis:['购买方税号与当前企业一致'],issues:[],blocking:false,
       next_step:'核对同笔业务履约与结算材料'})),issues:[],blocking:false}
   }
   else if(url.pathname==='/api/intake/relation-candidates' && req.method()==='POST') json=[]
   else if(url.pathname.endsWith('/documents/bulk')) {
     const files = [...req.postDataBuffer().toString().matchAll(/name="files"; filename="(.*?)"/g)].map(m=>m[1])
     uploads.push([url.searchParams.get('batch_id'),files])
     json={batch_id:7,results:files.map((name,index)=>{
       if(name==='bad.pdf') return {index,status:'error',error:'格式有误'}
       const doc={id:docs.length+1,original_name:name,document_type:'invoice',batch_id:7,status:'needs_review',warnings:[],extracted_fields:{}}
       docs.push(doc)
       return {index,status:'created',document:doc}
     })}
   } else if(/\/documents\/\d+$/.test(url.pathname) && req.method()==='GET') {
     const id=Number(url.pathname.split('/').at(-1))
     focused.push(id)
     if(id===inaccessibleDocument) {
       await route.fulfill({status:404,json:{detail:'原件不属于当前账套或已移除'}})
       return
     }
     json=docs.find(doc=>doc.id===id)
   } else if(url.pathname.endsWith('/documents')) json=docs
   else if(url.pathname.endsWith('/batches') && docs.length)
     json=[{id:7,status:'open',total:docs.length,assigned:0,needs_review:docs.length,document_ids:docs.map(d=>d.id)}]
   else if(url.pathname.endsWith('/complete-upload')){
     const {document_ids}=req.postDataJSON()
     groups.push(document_ids)
     json={status:'draft',voucher_id:758,document_ids}
     docs.forEach(doc=>{if(document_ids.includes(doc.id)) doc.voucher_id=758})
   } else if(url.pathname.endsWith('/manual-groups/preview')){
     if(req.postDataJSON().document_ids.includes(1)) json={action:'attach',token:'reference'}
     else json={action:'related',token:'fixture',proposal:null,issues:['待补付款回单']}
   } else if(url.pathname.endsWith('/manual-groups/confirm')){
     confirmations.push(req.postDataJSON())
     if(req.postDataJSON().token==='reference') json={status:'attached',voucher_id:758,document_ids:[5]}
     else json={status:'related',document_ids:[5,6],group_id:99,issues:['待补付款回单']}
   }
   await route.fulfill({json})
 })
 await page.route('**/fixture',route=>route.fulfill({contentType:'text/html',body:'<div id="entry"></div><script type="module" src="/testEntry.jsx"></script>'}))
 await page.goto(server.resolvedUrls.local[0]+'fixture')
 const upload=names=>page.locator('input[type=file]').setInputFiles(names.map(name=>({name,mimeType:'application/pdf',buffer:Buffer.from('fixture')})))
 await upload(['a.pdf','b.pdf','c.pdf','d.pdf'])
 await page.getByText('已生成或已补件 1 组（展开复核）',{exact:true}).click()
 await page.getByText('复核草稿 #758',{exact:true}).waitFor()
 assert.deepEqual(groups,[[1,2,3,4]])
 assert.deepEqual(uploads,[[null,['a.pdf','b.pdf','c.pdf']],['7',['d.pdf']]])
 assert.equal(await page.getByText('查看识别',{exact:true}).count(),4)
 assert.equal(await page.locator('#next').count(),0)
 await upload(['x.pdf','bad.pdf','y.pdf'])
 await page.getByText('上传不完整，本次暂未自动制证',{exact:true}).waitFor()
 assert.equal(groups.length,1)
 await page.getByText('手动关联所选原件（2 份）',{exact:true}).click()
 await page.getByPlaceholder('关联依据',{exact:false}).fill(reason)
 await page.getByText('预览关联',{exact:true}).click()
 await page.getByText('待补付款回单',{exact:true}).waitFor()
 await page.getByText('只保存关联，待补证',{exact:true}).click()
 await page.getByText('已关联待补证 #99',{exact:true}).waitFor()
 await page.getByText('仍有 1 组需要处理',{exact:true}).waitFor()
 await Promise.all([
   page.waitForResponse(response=>response.url().endsWith('/documents/6')),
   page.getByRole('button',{name:'查看本组原件',exact:true}).click(),
 ])
 assert.deepEqual(focused.slice(-2).sort(),[5,6])
 assert.equal(await page.getByRole('checkbox',{name:'选择原件 x.pdf'}).isChecked(),true)
 assert.equal(await page.getByRole('checkbox',{name:'选择原件 y.pdf'}).isChecked(),true)
 assert.equal(groups.length,1)
 inaccessibleDocument=6
 await page.getByRole('button',{name:'查看本组原件',exact:true}).click()
 await page.locator('.ant-alert-message').getByText('原件不属于当前账套或已移除',{exact:true}).waitFor()
 assert.equal(await page.getByRole('checkbox',{name:'选择原件 x.pdf'}).isChecked(),true)
 assert.equal(await page.getByRole('checkbox',{name:'选择原件 y.pdf'}).isChecked(),true)
 assert.equal(groups.length,1)
 inaccessibleDocument=undefined
 assert.deepEqual(confirmations,[{document_ids:[5,6],reason,token:'fixture'}])
 await page.getByRole('checkbox',{name:'选择原件 y.pdf'}).uncheck()
 await page.getByText('手动关联所选原件（1 份）',{exact:true}).click()
 await page.getByRole('dialog').getByRole('combobox').click()
 await page.getByText('凭证 #758 · 原件 #1 · a.pdf',{exact:true}).last().click()
 await page.getByPlaceholder('关联依据',{exact:false}).fill(reason)
 await page.getByText('预览关联',{exact:true}).click()
 await page.getByText('确认补到原凭证',{exact:true}).click()
 await page.getByText('已生成或已补件 1 组（展开复核）',{exact:true}).click()
 await page.getByText('核对凭证 #758',{exact:true}).waitFor()
 assert.deepEqual(confirmations[1],{document_ids:[5,1],reason,token:'reference'})
 assert.deepEqual(errors,[])
 console.log('Passed multi-file upload, exception focus, missing document guard, partial failure and manual association')
}finally{await browser?.close();await server.close()}
