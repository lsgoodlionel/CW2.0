import { useEffect, useState } from 'react'
import { Alert, Card, Descriptions, Tag, Button, Space, Spin, Typography } from 'antd'
import {
  BookOutlined, DownloadOutlined, GithubOutlined, BugOutlined, MailOutlined,
} from '@ant-design/icons'
import { http } from '../api'

const { Paragraph, Text } = Typography

interface AboutInfo {
  name: string
  version: string
  build_commit: string
  released: string
  description: string
  developer: string
  repo_url: string
  feedback_url: string
  contact: string
  manual_url: string
  manual_download: string
  tech_stack: string[]
}

export default function About() {
  const [info, setInfo] = useState<AboutInfo | null>(null)
  const [frontend, setFrontend] = useState<{version:string;released:string;build_commit:string}|null>(null)

  useEffect(() => {
    http.get<AboutInfo>('/about').then((r) => setInfo(r.data)).catch(() => setInfo(null))
    fetch('/build-info.json',{cache:'no-store'}).then(r=>r.ok?r.json():Promise.reject()).then(setFrontend).catch(()=>setFrontend(null))
  }, [])

  if (!info) return <Spin style={{ display: 'block', marginTop: 80 }} />

  return (
    <Space direction="vertical" size={16} style={{ display: 'flex', maxWidth: 820 }}>
      {frontend && (frontend.version!==info.version || frontend.released!==info.released || frontend.build_commit && info.build_commit && frontend.build_commit!==info.build_commit) && <Alert type="warning" showIcon message="前后端构建信息不一致" description="可能仍在切换版本或浏览器缓存了旧页面，请核对部署的前后端镜像并刷新。当前不视为完整升级通过。"/>}
      <Card>
        <div style={{ display: 'flex', alignItems: 'center', gap: 16, flexWrap: 'wrap' }}>
          <div style={{ fontSize: 40 }}>💰</div>
          <div>
            <h2 style={{ margin: 0 }}>{info.name}
              <Tag color="blue" style={{ marginLeft: 10 }}>v{info.version}</Tag>
            </h2>
            <Text type="secondary">发布日期 {info.released} · 开发者 {info.developer}</Text>
          </div>
        </div>
        <Paragraph style={{ marginTop: 16, marginBottom: 0 }}>{info.description}</Paragraph>
      </Card>

      <Card title={<span><BookOutlined /> 用户与管理员操作手册</span>}>
        <Paragraph type="secondary" style={{ marginBottom: 12 }}>
          覆盖服务器安装 → 管理员设置 → 用户使用 → 数据备份 → 升级 → 卸载 全流程,含界面示意与常见问题。
        </Paragraph>
        <Space wrap>
          <Button type="primary" icon={<BookOutlined />} href={info.manual_url} target="_blank">
            在线查看手册
          </Button>
          <Button icon={<DownloadOutlined />} href={info.manual_download} download="小企业财务记账系统-操作手册.html">
            下载手册
          </Button>
        </Space>
      </Card>

      <Card title="系统信息">
        <Descriptions column={1} size="small" bordered>
          <Descriptions.Item label="系统名称">{info.name}</Descriptions.Item>
          <Descriptions.Item label="当前版本">v{info.version}</Descriptions.Item>
          <Descriptions.Item label="构建提交">{info.build_commit?<Text copyable style={{wordBreak:'break-all'}}>{info.build_commit}</Text>:'未登记（本地源码或未注入构建身份）'}</Descriptions.Item>
          <Descriptions.Item label="发布日期">{info.released}</Descriptions.Item>
          <Descriptions.Item label="前端构建">{frontend?<Space direction="vertical" size={2}><span>v{frontend.version} · {frontend.released}</span><Text style={{wordBreak:'break-all'}}>{frontend.build_commit||'构建提交未登记'}</Text></Space>:'构建信息未登记'}</Descriptions.Item>
          <Descriptions.Item label="技术栈">
            <Space wrap>{info.tech_stack.map((t) => <Tag key={t}>{t}</Tag>)}</Space>
          </Descriptions.Item>
        </Descriptions>
      </Card>

      <Card title={<span><BugOutlined /> 问题反馈与联系</span>}>
        <Space direction="vertical" size={10} style={{ display: 'flex' }}>
          <div><GithubOutlined /> 项目仓库:<a href={info.repo_url} target="_blank" rel="noreferrer">{info.repo_url}</a></div>
          <div><BugOutlined /> 问题反馈:<a href={info.feedback_url} target="_blank" rel="noreferrer">提交 GitHub Issue</a></div>
          <div><MailOutlined /> 联系方式:{info.contact}</div>
        </Space>
      </Card>
    </Space>
  )
}
