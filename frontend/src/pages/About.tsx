import {useEffect,useState} from 'react'
import {Alert,Card,Descriptions,Tag,Button,Space,Spin,Typography,Row,Col,Collapse} from 'antd'
import {BookOutlined,DownloadOutlined,GithubOutlined,BugOutlined} from '@ant-design/icons'
import {http} from '../api'
const {Text}=Typography
interface AboutInfo {name:string;version:string;build_commit:string;released:string;description:string;developer:string;operator?:Record<string,string>;repo_url:string;feedback_url:string;contact:string;manual_url:string;manual_download:string;tech_stack:string[]}
export default function About(){
 const [info,setInfo]=useState<AboutInfo|null>(null),[front,setFront]=useState<{version:string;released:string;build_commit:string}|null>(null)
 useEffect(()=>{http.get<AboutInfo>('/about').then(r=>setInfo(r.data)).catch(()=>setInfo(null));fetch('/build-info.json',{cache:'no-store'}).then(r=>r.ok?r.json():Promise.reject()).then(setFront).catch(()=>setFront(null))},[])
 if(!info)return <Spin style={{display:'block',marginTop:80}}/>
 const op=info.operator||{}
 const mismatch=front&&(front.version!==info.version||front.released!==info.released||front.build_commit&&info.build_commit&&front.build_commit!==info.build_commit)
 return <Space direction="vertical" size={12} style={{display:'flex',maxWidth:1100}}>
  {mismatch&&<Alert type="warning" showIcon message="前后端构建信息不一致，请刷新并核对升级镜像"/>}
  <Card size="small"><Space wrap><h2 style={{margin:'4px 0'}}>{info.name}</h2><Tag color="blue">v{info.version}</Tag><Text type="secondary">发布日期 {info.released}</Text></Space><div style={{marginTop:8}}><Text strong>开发者：{info.developer}</Text></div></Card>
  <Row gutter={[12,12]}>
   <Col xs={24} lg={14}><Card size="small" title="系统信息" style={{height:'100%'}}><Descriptions column={{xs:1,sm:2}} size="small">
    <Descriptions.Item label="当前版本">v{info.version}</Descriptions.Item><Descriptions.Item label="发布日期">{info.released}</Descriptions.Item>
    <Descriptions.Item label="构建提交" span={2}><Text copyable={{text:info.build_commit}} ellipsis={{tooltip:info.build_commit}} style={{maxWidth:'100%'}}>{info.build_commit||'本地源码未注入构建提交'}</Text></Descriptions.Item>
    <Descriptions.Item label="前端构建" span={2}>{front?<Text ellipsis={{tooltip:front.build_commit}} style={{maxWidth:'100%'}}>v{front.version} · {front.released} · {front.build_commit?.slice(0,12)||'未登记'}</Text>:'未登记'}</Descriptions.Item>
   </Descriptions><Collapse size="small" ghost items={[{key:'tech',label:'功能说明与技术栈',children:<><p>{info.description}</p><Space wrap>{info.tech_stack.map(t=><Tag key={t}>{t}</Tag>)}</Space></>}]}/></Card></Col>
   <Col xs={24} lg={10}><Card size="small" title="操作手册与支持" style={{height:'100%'}}><Space direction="vertical" size={12}>
    <Space wrap><Button type="primary" icon={<BookOutlined/>} href={info.manual_url} target="_blank">查看手册</Button><Button icon={<DownloadOutlined/>} href={info.manual_download} download="CW2.0操作手册.html">下载</Button></Space>
    <Space wrap><Button icon={<GithubOutlined/>} href={info.repo_url} target="_blank" rel="noreferrer">项目仓库</Button><Button icon={<BugOutlined/>} href={info.feedback_url} target="_blank" rel="noreferrer">问题反馈</Button></Space>
    <Text type="secondary">联系：{op.contact_email||info.contact}{op.contact_phone?' · '+op.contact_phone:''}</Text>
   </Space></Card></Col>
  </Row>
  <Card size="small" title={op.website_name||'网站运营与备案'}><Descriptions column={{xs:1,sm:2}} size="small">
   <Descriptions.Item label="运营企业">{op.company_name||'运营方尚未维护公开企业信息'}</Descriptions.Item><Descriptions.Item label="网站">{op.website_url?<a href={op.website_url} target="_blank" rel="noreferrer">{op.website_name||op.website_url}</a>:'未登记'}</Descriptions.Item>
   {op.icp_number&&<Descriptions.Item label="ICP备案"><a href="https://beian.miit.gov.cn/" target="_blank" rel="noreferrer">{op.icp_number}</a></Descriptions.Item>}
   {op.public_security_number&&<Descriptions.Item label="公安备案">{op.public_security_url?<a href={op.public_security_url} target="_blank" rel="noreferrer">{op.public_security_number}</a>:op.public_security_number}</Descriptions.Item>}
  </Descriptions>{op.copyright&&<Text type="secondary">{op.copyright}</Text>}<Collapse ghost size="small" items={[{key:'details',label:'查看运营登记详情',children:<Descriptions column={1} size="small"><Descriptions.Item label="统一社会信用代码">{op.credit_code||'未登记'}</Descriptions.Item><Descriptions.Item label="注册地址">{op.registered_address||'未登记'}</Descriptions.Item></Descriptions>}]}/></Card>
 </Space>
}
