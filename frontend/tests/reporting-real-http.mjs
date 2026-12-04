// Entire application, real HTTP/PG supplied by isolated runner. No API fixtures or user account.
import {createServer} from 'vite'
import {fileURLToPath} from 'node:url'
import assert from 'node:assert/strict'
const {chromium}=await import(process.env.PLAYWRIGHT_MODULE||'playwright-core')
if(!process.env.CW_REPORT_TEST_BASE||!process.env.CW_REPORT_TEST_PASSWORD)throw new Error('仅允许带隔离服务和临时凭据运行')
const server=await createServer({configFile:false,root:fileURLToPath(new URL('..',import.meta.url)),esbuild:{jsx:'automatic'},logLevel:'error',server:{host:'127.0.0.1',port:0,hmr:false,proxy:{'/api':{target:process.env.CW_REPORT_TEST_BASE,changeOrigin:true}}}})
let browser,page
try{
 await server.listen();browser=await chromium.launch({channel:'chrome',headless:true});page=await browser.newPage();page.setDefaultTimeout(15000)
 const errors=[];page.on('pageerror',e=>errors.push(e.message))
 const url=server.resolvedUrls.local[0]
 await page.goto(url+'login');await page.getByPlaceholder('用户名',{exact:true}).fill('admin');await page.getByPlaceholder('密码',{exact:true}).fill(process.env.CW_REPORT_TEST_PASSWORD)
 await page.getByRole('button',{name:/^登\s*录$/}).click();await page.waitForURL(url)
 await page.goto(url+'reports');await page.getByRole('tab',{name:'附注与专用核验',exact:true}).click()
 async function choose(text){await page.locator('.ant-select').filter({has:page.getByRole('combobox',{name:'财务底稿类型',exact:true})}).click();await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({hasText:text}).click()}
 await choose('精算估值测算')
 const created=page.waitForResponse(r=>r.url().endsWith('/api/reports/workspaces')&&r.request().method()==='POST')
 await page.getByRole('button',{name:'按企业信息新建底稿',exact:true}).click();const creation=await created;assert.equal(creation.status(),201);const initial=await creation.json();assert.equal(initial.ready,false)
 const title='SYN-REAL-HTTP-DCF-未完底稿';await page.getByRole('textbox',{name:'工作底稿名称',exact:true}).fill(title)
 assert.equal(await page.getByRole('button',{name:'执行底稿处理',exact:true}).isDisabled(),true)
 const updated=page.waitForResponse(r=>r.url().endsWith('/api/reports/workspaces/'+initial.id)&&r.request().method()==='PUT')
 await page.getByRole('button',{name:'保存修订并重新核验',exact:true}).click();assert.equal((await updated).status(),200)
 await page.reload();await page.getByRole('tab',{name:'附注与专用核验',exact:true}).click()
 await page.getByRole('row').filter({hasText:title}).getByRole('button',{name:'打开并核验来源',exact:true}).click()
 await page.getByRole('textbox',{name:'工作底稿名称',exact:true}).waitFor();assert.equal(await page.getByRole('textbox',{name:'工作底稿名称',exact:true}).inputValue(),title)
 const download=page.waitForEvent('download');await page.getByRole('button',{name:'下载底稿与修订签收依据',exact:true}).click();assert.equal((await download).suggestedFilename(),title+'.xlsx')
 await page.getByText('公开方法的合成手算示例（仅供学习）',{exact:true}).click()
 const demoCreated=page.waitForResponse(r=>r.url().endsWith('/api/reports/workspaces')&&r.request().method()==='POST')
 await page.locator('.ant-list-item').filter({hasText:'非平坦即期曲线'}).getByRole('button',{name:'保存为演示底稿',exact:true}).click()
 const demo=await (await demoCreated).json();assert.equal(demo.ready,true);assert.equal(demo.synthetic,true);assert.equal(demo.result.measures.discounted_value,'200')
 await page.getByRole('textbox',{name:'底稿处理依据',exact:true}).fill('合成测算用于隔离验证，不得提交实际财务签收')
 const denied=page.waitForResponse(r=>r.url().endsWith('/decisions')&&r.request().method()==='POST');await page.getByRole('button',{name:'执行底稿处理',exact:true}).click();assert.equal((await denied).status(),409)
 await page.getByText('合成演示底稿不能提交实际财务签收',{exact:true}).first().waitFor()
 await choose('复杂合并两期四表')
 const nextCreated=page.waitForResponse(r=>r.url().endsWith('/api/reports/workspaces')&&r.request().method()==='POST')
 await page.getByText('公开方法的合成手算示例（仅供学习）',{exact:true}).click()
 await page.locator('.ant-list-item').filter({hasText:'同控合并追溯重述'}).getByRole('button',{name:'保存为演示底稿',exact:true}).click()
 const common=await (await nextCreated).json();assert.equal(common.ready,true);assert.equal(common.result.sheets.length,4)
 assert.ok(common.result.calculations.common_restatements.length)
 assert.deepEqual(errors,[])
 console.log('Passed complete installed-Chrome / real HTTP / isolated PG flow: login, draft, revision, reload, Excel, DCF200, synthetic-signoff409 and common-control four statements')
}catch(error){console.error('Isolated reporting UI state',await page?.locator('body').innerText());throw error}
finally{await browser?.close();await server.close()}
