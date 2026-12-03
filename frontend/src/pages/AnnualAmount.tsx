import { Popover } from 'antd'
import { useState } from 'react'
import { formatYuan } from '../api'

export interface AnnualEvidence {
  formula?: string
  source?: string
  review?: string
}

type Row = AnnualEvidence & { line_no: string; label: string }
type Editor = 'A105000' | 'A106000' | 'A105080' | 'A107012' | 'A105050' | 'A105060'
type Schedule = Editor | 'A100000' | 'A101010' | 'A102010' | 'A104000'

// 行次按 CW 年度底稿展示，引用已保存的附表值。编辑中的数字尚未参与测算。
const formulaByLine: Partial<Record<Editor, Record<string, string>>> = {
  A105000: {
    '1':'合计第2–8、10、11行', '12':'合计第13–24、26–30行', '31':'合计第32–35行',
    '39':'合计第39.1、39.2、39.4–39.7行', '36':'合计第37–43行，不再加第39行子项',
    '46':'合计第1、12、31、36、44、45行',
  },
  A105080: { '1':'合计第2–7行', '8':'合计第9、10行', '11':'合计第12–19行',
    '20':'合计第21–25行', '30':'合计第1、8、11、20、26、27行' },
  A107012: {
    '3':'合计第4–6行', '7':'合计第8–15行', '16':'合计第17、18行', '19':'合计第20–22行',
    '23':'合计第24–27行', '28':'合计第29–33行', '2':'合计第3、7、16、19、23、34行',
    '35':'合计第36、37、39行', '40':'第2行 + 第36行 × 80%（四舍五入到分）+ 第38行',
    '45':'第41行 + 第43行 + 第44行', '47':'第45行 − 第46行',
    '52':'第48、49行之和超过第47行的部分，结转以后年度', '51':'第47行减第48、49行，负数按0，再乘第50行比例',
  },
  A105060: {
    '3':'（营业收入 + A105000第2行调增，最低为零）× 第2行扣除率，四舍五入到分', '5':'第1行加第4行，与第3行取较小值',
    '6':'第1行 − 第5行', '7':'第1行 + 第4行 − 第5行',
  },
}
const reviews: Record<Editor, string> = {
  A105000: '核对税会差异台账和关联附表，避免专表调整再次手填。调增和调减分别汇总。',
  A106000: '对照历年申报及弥补台账，核对有效期限、待弥补余额及当年可用所得。列出十年不代表每年均可抵扣。',
  A105080: '按资产卡片核对投入使用日期、计税基础、年限和加速折旧，检查同一资产有无重复扣除。',
  A107012: '按项目核对研发辅助账、委托合同、费用范围和限额。查验第34、38行调整和第50行适用比例，避免资本化支出重复扣除。',
  A105050: '对照工资表、支付流水、社保凭证及以前年度台账。结转列仅为算术差额，逐项核实可否结转。',
  A105060: '核对广告合同、发票、营业收入及以前年度结转。按行业和年度确认比例及收入基数，检查是否存在特殊分摊。',
}
const columnTitles: Record<string,string> = {
  book:'账载金额', tax:'税收金额', add:'调增', reduce:'调减', adjust:'纳税调整',
  orig:'资产原值', book_dep:'账载折旧摊销', tax_basis:'计税基础', tax_dep:'税收折旧摊销',
  actual:'实际发生', prev:'以前结转', carry:'可结转', loss:'亏损额', pending:'待弥补', offset:'本年弥补',
}
function editorEvidence(table: Editor, line: string, column: string): AnnualEvidence {
  let source = table + ' 本年度已保存明细'
  let formula = formulaByLine[table]?.[line]
  if (table === 'A105000') {
    const linked: Record<string,string> = {'14':'A105050 第13行', '16':'A105060 第6行', '32':'A105080 第30行'}
    if ((column === 'book' || column === 'tax') && (line === '14' || line === '16')) {
      source = line === '14' ? 'A105050 第13行' : 'A105060 第' + (column === 'book' ? '1' : '5') + '行'
      formula = '从对应专表带入' + columnTitles[column]
    } else if (linked[line]) {
      source = linked[line] + ' 纳税调整金额'
      formula = column === 'add' ? '正差额调增，其余列零' : column === 'reduce'
        ? '负差额取绝对值调减，其余列零' : '此列暂列零，仅调增和调减列从专表带入'
    }
  }
  if (table === 'A106000') formula = line === '12'
    ? (column === 'offset' ? '合计第1–10行，排除本年度' : '合计第1–11行')
    : '本行待弥补亏损额 − 本年弥补额'
  if (table === 'A105080' && column === 'adjust') formula = '本行账载折旧摊销额 − 税收折旧摊销额'
  if (table === 'A105050') formula = column === 'adjust' ? '本行账载金额 − 税收金额'
    : column === 'carry' ? '实际发生额 + 以前结转 − 税收金额' : '合计第1、3、4、7–12行'
  if (table === 'A105060') source += '及已过账营业收入和视同销售调增额'
  return { source, formula, review: reviews[table] }
}

export function EditorAmount({table, row, value, column='amount'}: {
  table: Editor; row: {line_no: string; label?: string; item?: string}; value: number; column?: string
}) {
  const label = [row.item || row.label, columnTitles[column]].filter(Boolean).join(' · ')
  return <AnnualAmount table={table} row={{line_no:row.line_no, label}} value={value} code={column} />
}

function evidence(table: Schedule, row: Row, code?: string): AnnualEvidence {
  if (table === 'A100000') return row
  if (table === 'A104000') return {
    formula: row.line_no === '26' ? '全年借方发生额减贷方发生额' : '按明细名称归集借贷净额，未分类差额归第25行',
    source: '已过账凭证 · CW 报表映射 ' + code,
    review: '核对费用明细账与第25行其他项目，管理费用合计对应主表第5与第6行之和，检查用途、结转和研发费用是否重复列示。',
  }
  if (table !== 'A101010' && table !== 'A102010') return editorEvidence(table, row.line_no, code || 'amount')
  const income = table === 'A101010'
  const [main, other, extra] = income ? ['6001', '6051', '6301'] : ['6401', '6402', '6711']
  const codes: Record<string, string> = { '1': main+' + '+other, '2':main, '3':main, '5':main, '6':main, '7':main, '8':main,
    '9':other, '15':other, '16':extra, '26':extra }
  return {
    source: codes[row.line_no] ? '已过账凭证 · CW 报表映射 '+codes[row.line_no] : '系统未按实际业务分拆此项',
    formula: codes[row.line_no] ? (income ? '全年贷方减借方' : '全年借方减贷方') : '暂列零',
    review: '主营二级科目名称按商品、劳务、建造合同和使用权匹配第3、5、6、7行，其余归第8行。其他业务和营业外项目暂集中在第15、26行。按合同、商品和劳务明细核对分类。零值不表示无业务。',
  }
}

export function AnnualAmount({ table, row, value, code }: { table: Schedule; row: Row; value: number; code?: string }) {
  const [open, setOpen] = useState(false)
  const detail = evidence(table, row, code)
  const amount = row.label.startsWith('税率') ? (Number(value)*100)+'%' : formatYuan(value)
  return <Popover trigger={['hover','click']} open={open} onOpenChange={setOpen}
    title={table+' · 第 '+row.line_no+' 行'}
    content={<div style={{ maxWidth: 'min(400px, 75vw)' }}>
      <strong>{row.label} · {amount}</strong>
      <p>取数来源　{detail.source || '待核对'}</p>
      <p>计算方法　{detail.formula || '待核对'}</p>
      <p>风险与核验　{detail.review || '按列示来源核对本年度原始记录及关联行，确认未漏计或重复。'}</p>
    </div>}>
    <button type="button" aria-expanded={open} aria-label={row.label+' '+amount+' 查看取数依据'}
      onKeyDown={(event) => { if (event.key === 'Escape') setOpen(false) }}
      style={{ border:0, background:'transparent', color:'#0958d9', cursor:'pointer',
        font:'inherit', padding:'2px 0', textDecoration:'underline dotted', textUnderlineOffset:3 }}>{amount}</button>
  </Popover>
}
