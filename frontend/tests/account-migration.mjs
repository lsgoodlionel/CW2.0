// Uses local Chrome and an existing playwright-core installation; no network downloads.
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'
import assert from 'node:assert/strict'
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright-core')
const source = `
import React,{useState} from 'react'
import {createRoot} from 'react-dom/client'
import {MemoryRouter} from 'react-router-dom'
import Review from '/src/components/AccountMigrationReview.tsx'
import {http} from '/src/api.ts'
function App(){
 const [plan,setPlan]=useState(null),[busy,setBusy]=useState(false)
 async function prepare(){const {data}=await http.get('/financial-rules/account-migration');setPlan(data)}
 async function submit(ids,sync){setBusy(true);try{await http.post('/financial-rules/account-migration',{token:plan.token,account_ids:ids,sync_subaccounts:sync});setPlan(null)}finally{setBusy(false)}}
 return <MemoryRouter><button onClick={prepare}>核对测试计划</button><Review plan={plan} displayedStandard="enterprise" saving={busy} close={()=>setPlan(null)} submit={submit}/></MemoryRouter>
}
createRoot(document.getElementById('entry')).render(<App/>);`
const server = await createServer({ configFile: false, root: fileURLToPath(new URL('..', import.meta.url)),
  esbuild: { jsx: 'automatic' }, logLevel: 'error', server: { host: '127.0.0.1', port: 0 }, plugins: [{
    name: 'migration-inspection', resolveId(id) { if (id === '/migration-test.jsx') return id },
    load(id) { if (id === '/migration-test.jsx') return source },
  }] })
const rows = [
  { id: 1, action: 'update', old_code: '1001', old_name: '库存资金', code: '1001', name: '库存现金', blocked: false, reason: '名称含义一致，保留原ID', usage_count: 4, subaccount_count: 1 },
  { id: 2, action: 'update', old_code: '5001', old_name: '生产成本', code: '4001', name: '生产成本', blocked: false, reason: '需迁移占号关联科目', depends_on: [3], usage_count: 8 },
  { id: 3, action: 'update', old_code: '4001', old_name: '实收资本', code: '3001', name: '实收资本', blocked: false, reason: '按名称保留身份调整', usage_count: 2 },
  { id: -1121, action: 'create', old_code: '', old_name: '', code: '1121', name: '应收票据', blocked: false, reason: '目录缺失，可新增' },
  { id: 4, action: 'update', old_code: '6602', old_name: '管理费用', code: '5602', name: '管理费用', blocked: false, reason: '一级可调整', subaccount_count: 3,
    subaccount_blocked: true, subaccount_reason: '标准前缀明细目标已被自设明细占用' },
  { id: -1601, action: 'create', old_code: '', old_name: '', code: '1601', name: '固定资产', blocked: true, reason: '当前编号为无法确定含义的已用科目，不直接覆盖', usage_count: 3, blocker_account_code: '1601' },
  { id: 6, action: 'update', old_code: '2001', old_name: '待核对', code: '2501', name: '长期借款', blocked: false, reason: '依赖占号科目', depends_on: [-1601] },
  { id: 7, action: 'update', old_code: '1702', old_name: '无形资产减值准备', code: 'LEGACY-1702-7', name: '无形资产减值准备', blocked: false,
    preserved_legacy: true, reason: '保留未使用旧科目身份，仅腾出官方编号', source_url: 'https://example.com/official-source' },
]
let browser
try {
  await server.listen()
  browser = await chromium.launch({ channel: 'chrome', headless: true })
  const page = await browser.newPage()
  page.setDefaultTimeout(10000)
  const errors = [], posted = []
  let revision = 0
  page.on('pageerror', error => errors.push(error.message))
  await page.route('**/api/financial-rules/account-migration', async route => {
    if (route.request().method() === 'POST') {
      posted.push(route.request().postDataJSON())
      await route.fulfill({ json: { message: '已补齐，原ID与金额保留' } })
    } else await route.fulfill({ json: { token: String(++revision).padStart(64, '0'), standard: 'small', rows } })
  })
  await page.route('**/fixture', route => route.fulfill({ contentType: 'text/html', body: '<div id="entry"></div><script type="module" src="/migration-test.jsx"></script>' }))
  await page.goto(server.resolvedUrls.local[0] + 'fixture')
  await page.getByRole('button', { name: '核对测试计划', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByText('本次按企业信息中的「小企业会计准则」处理', { exact: true }).waitFor()
  await dialog.getByText('已选新增 1 项', { exact: true }).waitFor()
  await dialog.getByText('保留旧科目腾号', { exact: true }).waitFor()
  assert.equal(await dialog.getByRole('link', { name: '核对原文', exact: true }).getAttribute('href'), 'https://example.com/official-source')
  await dialog.getByRole('columnheader', { name: '目标科目', exact: true }).waitFor()
  const checkbox = (code, name) => dialog.getByRole('checkbox', { name: `选择${code}${name}`, exact: true })
  assert.equal(await checkbox('1121', '应收票据').isChecked(), true)
  assert.equal(await checkbox('1601', '固定资产').isDisabled(), true)
  assert.equal(await checkbox('2501', '长期借款').isDisabled(), true)
  assert.equal(await checkbox('5602', '管理费用').isDisabled(), true)
  assert.equal(await dialog.getByRole('link', { name: '定位占号科目 1601', exact: true }).getAttribute('href'), '/accounts?code=1601')
  await checkbox('3001', '实收资本').uncheck()
  assert.equal(await checkbox('4001', '生产成本').isChecked(), false)
  await checkbox('4001', '生产成本').check()
  assert.equal(await checkbox('3001', '实收资本').isChecked(), true)
  await dialog.getByRole('checkbox', { name: '同步标准前缀的二级明细编号', exact: true }).uncheck()
  assert.equal(await checkbox('5602', '管理费用').isChecked(), true)
  await dialog.getByRole('button', { name: '确认补齐与调整', exact: true }).click()
  await dialog.waitFor({ state: 'hidden' })
  assert.equal(posted.length, 1)
  assert.equal(posted[0].sync_subaccounts, false)
  assert.deepEqual(posted[0].account_ids.sort((a, b) => a - b), [-1121, 1, 2, 3, 4, 7])
  assert.equal(posted[0].token.length, 64)
  await page.getByRole('button', { name: '核对测试计划', exact: true }).click()
  await dialog.getByRole('checkbox', { name: '同步标准前缀的二级明细编号', exact: true }).waitFor()
  assert.equal(await dialog.getByRole('checkbox', { name: '同步标准前缀的二级明细编号', exact: true }).isChecked(), true)
  assert.equal(await checkbox('5602', '管理费用').isDisabled(), true)
  assert.deepEqual(errors, [])
  console.log('Passed missing-account creation selection, migration dependency closure, detail-sync choice, blocked reasons and POST payload')
} finally {
  await browser?.close()
  await server.close()
}
