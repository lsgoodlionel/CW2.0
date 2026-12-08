import {readFileSync, writeFileSync, existsSync} from 'node:fs'
import {execFileSync} from 'node:child_process'
import {fileURLToPath} from 'node:url'
import {resolve} from 'node:path'
const root = fileURLToPath(new URL('../', import.meta.url))
const info = JSON.parse(readFileSync(root+'public/version.json', 'utf8'))
const pkg = JSON.parse(readFileSync(root+'package.json', 'utf8'))
if (pkg.version !== info.version) throw new Error('前端版本元数据不同步')
let commit = process.env.CW_BUILD_COMMIT || ''
if (!commit && existsSync(root+'../VERSION')) {
  try {
    const top = execFileSync('git',['rev-parse','--show-toplevel'],{cwd:root,encoding:'utf8',stdio:['ignore','pipe','ignore']}).trim()
    if (resolve(root,'..') === resolve(top))
      commit = execFileSync('git',['rev-parse','HEAD'],{cwd:root,encoding:'utf8'}).trim()
  } catch { /* 无Git的本地构建明确保留未登记 */ }
}
if (commit && !/^[0-9a-f]{40}$/.test(commit)) throw new Error('构建提交必须为40位Git提交')
writeFileSync(root+'public/build-info.json',JSON.stringify({...info,build_commit:commit},null,2)+'\n')
