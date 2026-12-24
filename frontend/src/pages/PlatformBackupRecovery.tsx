import { useState } from 'react'
import { Alert, Button, Card, Space, Upload } from 'antd'

const localRecovery = 'http://127.0.0.1:18742/'
const limit = 3 * 1024 ** 3

export default function PlatformBackupRecovery({recoveryUrl}: {recoveryUrl?: string | null}) {
  let remoteUrl: string | undefined
  try {
    const candidate = new URL(recoveryUrl || '')
    if (candidate.protocol === 'https:' && candidate.hostname !== window.location.hostname &&
        !candidate.username && !candidate.password && candidate.pathname === '/' && !candidate.search && !candidate.hash) {
      remoteUrl = candidate.href
    }
  } catch { /* 未配置时保留本机恢复说明。 */ }

  const [selection, setSelection] = useState<{ error: boolean; text: string }>()
  const [checking, setChecking] = useState(false)

  async function inspect(file: File) {
    setChecking(true)
    try {
      const bytes = new Uint8Array(await file.slice(0, 10).arrayBuffer())
      const headerSize = bytes.length === 10 ? new DataView(bytes.buffer).getUint32(6) : 0
      const magic = [67, 87, 80, 66, 49, 0]
      if (!magic.every((byte, index) => bytes[index] === byte) ||
          headerSize < 1 || headerSize > 16384 || file.size <= 10 + headerSize + 16) {
        setSelection({ error: true, text: '未识别到完整的 CW 全平台加密备份文件头' })
      } else if (file.size > limit) {
        setSelection({ error: true, text: '备份文件超过隔离上传工具的 3 GiB 上限，请使用离线命令恢复' })
      } else {
        setSelection({ error: false, text: `${file.name}：文件头已识别，尚未解密或验证内容。` })
      }
    } catch {
      setSelection({ error: true, text: '无法读取所选文件，请检查本机文件是否可读' })
    } finally {
      setChecking(false)
    }
  }

  return <Card size="small" title="恢复加密备份">
    <Space direction="vertical">
      <Alert showIcon type="info" message="在目标站的独立恢复页选择备份和恢复私钥"
        description="下载已经核验的加密备份后，直接打开独立恢复页。恢复工具自动核对备份中的公钥指纹，再向部署负责人指定的隔离空库及新附件目录写入。这里的文件头检查可选。" />
      <Space wrap>
        {remoteUrl && <Button type="primary" href={remoteUrl} target="_blank" rel="noopener noreferrer">打开独立恢复上传页</Button>}
        <Upload showUploadList={false} beforeUpload={file => { void inspect(file); return false }} disabled={checking}>
          <Button loading={checking}>可选：检查加密备份文件头</Button>
        </Upload>
      </Space>
      {!remoteUrl && <Alert showIcon type="warning" message="尚未配置独立恢复域名"
        description="远程访问本平台不会启动你电脑上的恢复工具。由部署负责人启用受控 HTTPS 恢复站后使用独立上传入口，或在运行了恢复工具的电脑上使用本机入口。" />}
      {selection && <Alert showIcon type={selection.error ? 'error' : 'info'} message={selection.text} />}
      <details>
        <summary>在运行恢复工具的电脑上打开本机入口</summary>
        <p>127.0.0.1 指当前打开浏览器的电脑。先在同一台电脑运行命令，再打开下方链接。</p>
        <Button href={localRecovery} target="_blank" rel="noopener noreferrer">工具已启动，打开本机恢复上传页</Button>
        <p>在部署负责人的受控电脑上，用备份对应版本的 CW2.0 源码及后端依赖，从 backend 目录运行：</p>
        <pre>CW_PLATFORM_RESTORE_ISOLATED=1 python -m app.platform_backup_restore_ui{' \\\n'}
          {'  --destination "/未创建的本机恢复目录"'}</pre>
        <p>按提示设置本机访问口令，然后在上传页选择加密备份和恢复私钥。新目录包含 SQLite 数据库和附件，用于本机演练。新的 PostgreSQL 空库由部署负责人预先绑定到独立恢复工具。</p>
        <p>如果备份对应的旧版尚无上传工具，可从该旧版 backend 目录运行新版工具文件：</p>
        <pre>CW_PLATFORM_RESTORE_ISOLATED=1 PYTHONPATH=. python /新版CW2.0/backend/app/platform_backup_restore_ui.py{' \\\n'}
          {'  --destination "/未创建的本机恢复目录" --private-key "/离线恢复私钥.pem"'}</pre>
      </details>
    </Space>
  </Card>
}
