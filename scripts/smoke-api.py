"""对运行中的后端做 API 冒烟检查(仅用标准库,CI 与本地通用)。

覆盖完整应用栈:鉴权中间件、操作日志中间件、数据库、Excel/PDF 导出与备份往返。
用法:python scripts/smoke-api.py [base_url] [username] [password]
默认 http://127.0.0.1:8000 admin admin123;任一步失败即以非零退出。
"""
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import date

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
USER = sys.argv[2] if len(sys.argv) > 2 else "admin"
PASSWORD = sys.argv[3] if len(sys.argv) > 3 else "admin123"
failures: list[str] = []
token = ""


def call(method, path, body=None, headers=None, raw=False):
    """发起请求,返回 (状态码, 响应体);JSON 自动解析,raw=True 时返回字节。"""
    h = {"Authorization": f"Bearer {token}"} if token else {}
    h.update(headers or {})
    data = body
    if isinstance(body, (dict, list)):
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            content = r.read()
            return r.status, content if raw else _json(content)
    except urllib.error.HTTPError as e:
        return e.code, _json(e.read())


def _json(content):
    try:
        return json.loads(content)
    except ValueError:
        return content


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        failures.append(name)


def wait_ready():
    for _ in range(60):
        try:
            if call("GET", "/api/health")[0] == 200:
                return True
        except OSError:
            pass
        time.sleep(1)
    return False


def multipart(field, filename, content: bytes):
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; "
            f"filename=\"{filename}\"\r\nContent-Type: application/zip\r\n\r\n").encode()
    body += content + f"\r\n--{boundary}--\r\n".encode()
    return body, {"Content-Type": f"multipart/form-data; boundary={boundary}"}


def main():
    global token
    check("服务就绪 /api/health", wait_ready())
    if failures:
        return

    status, _ = call("GET", "/api/accounts")
    check("未登录访问被拒绝(401)", status == 401, status)

    status, res = call("POST", "/api/auth/login", {"username": USER, "password": PASSWORD})
    token = res.get("token", "") if isinstance(res, dict) else ""
    check("登录获得令牌", status == 200 and bool(token), status)
    if not token:
        return

    status, me = call("GET", "/api/auth/me")
    check("当前用户", status == 200 and me.get("username") == USER, status)

    status, about = call("GET", "/api/about")
    check("关于系统返回版本", status == 200 and bool(about.get("version")), status)

    status, accounts = call("GET", "/api/accounts")
    check("预置科目 81 个", status == 200 and len(accounts) == 81,
          f"{status} {len(accounts) if isinstance(accounts, list) else accounts}")

    by_code = {a["code"]: a["id"] for a in accounts} if isinstance(accounts, list) else {}
    today = date.today()
    voucher = {
        "voucher_date": today.isoformat(), "note": "冒烟测试凭证", "status": "posted",
        "entries": [
            {"summary": "支付办公费", "account_id": by_code.get("6602"), "debit": "100.00", "credit": "0"},
            {"summary": "支付办公费", "account_id": by_code.get("1002"), "debit": "0", "credit": "100.00"},
        ],
    }
    status, v = call("POST", "/api/vouchers", voucher)
    check("新建凭证", status == 201 and isinstance(v, dict) and v.get("id"), f"{status} {v}")

    status, page = call("GET", "/api/vouchers")
    before = page.get("total") if isinstance(page, dict) else None
    check("凭证列表", status == 200 and isinstance(before, int) and before >= 1, status)

    status, dash = call("GET", f"/api/reports/dashboard?period_type=month&ref_date={today.isoformat()}")
    check("仪表盘", status == 200, status)

    q = f"report_type=month&year={today.year}&month={today.month}"
    status, _ = call("GET", f"/api/reports/official?{q}")
    check("官方财务报表", status == 200, status)
    status, xls = call("GET", f"/api/reports/export-excel?{q}", raw=True)
    check("财务报表导出 .xls", status == 200 and isinstance(xls, bytes) and len(xls) > 1000, status)
    status, ledger = call("GET", f"/api/ledgers/export-excel?ledger_type=all&{q}", raw=True)
    check("会计账簿导出 Excel", status == 200 and isinstance(ledger, bytes) and ledger[:2] == b"PK", status)
    status, pdf = call("GET", f"/api/logs/export-pdf?year={today.year}", raw=True)
    check("操作日志导出 PDF", status == 200 and isinstance(pdf, bytes) and pdf[:4] == b"%PDF", status)

    status, cfg = call('GET', '/api/llm-settings')
    check('模型超时默认20秒', status == 200 and cfg.get('timeout_seconds') == 20, status)
    status, _ = call('POST', '/api/llm-settings/evaluations', {})
    check('未配置模型禁止后台推理', status == 409, status)
    status, employee = call('POST', '/api/personnel/employees', {
        'name':'隔离会计主管','employee_no':'SMOKE-SUPERVISOR','status':'active',
        'positions':[{'position':'会计主管','role_type':'management'}]})
    check('隔离主管及任职创建',status==201,status)
    status, company = call('GET','/api/company')
    if status == 200 and isinstance(employee,dict) and employee.get('id'):
        company.update(accountant='隔离会计主管',accountant_employee_id=employee['id'])
        status, assigned = call('PUT','/api/company',company)
        check('企业主管关联员工',status==200 and assigned.get('accountant_employee_id')==employee['id'],status)
    status, options = call('GET','/api/company/staff-options')
    check('主管任职匹配',status==200 and options.get('roles',[{}])[0].get('matched') is True,status)
    status, notes = call('PUT',f'/api/reports/disclosures?year={today.year}',{
        'facts':[{'key':'compliance_statement','value':'隔离合成准则声明，非生产财务签收','status':'confirmed','basis':'仅用于API隔离冒烟验证'}]})
    check('披露事实真实持久化',status==200 and any(f['key']=='compliance_statement' and f['status']=='confirmed' for f in notes.get('facts',[])),status)
    status, package = call('GET',f'/api/reports/package?year={today.year}')
    check('小企业八项附注核验包',status==200 and len([s for s in package.get('sections',[]) if s['key'].startswith('small_')])==8 and not package.get('filing_ready',True),status)
    status, _ = call('GET',f'/api/reports/package/export?year={today.year}',raw=True)
    check('附注核验包Excel下载',status==200,status)
    status, _ = call('GET',f'/api/reports/sector?year={today.year}')
    check('普通企业禁止冒用金融专表',status==409,status)
    status, template = call('GET','/api/reports/consolidation/statements/template')
    check('合并四表示例明确标记合成',status==200 and template.get('synthetic') is True,status)
    if status==200:
        status, statements = call('POST','/api/reports/consolidation/statements/preview',template['example'])
        check('合并四表HTTP计算与勾稽',status==200 and statements.get('statements_ready') is True and len(statements.get('sheets',[]))==4,status)
    status, workspace = call('POST','/api/reports/workspaces',dict(title='隔离附注底稿',kind='statutory_notes',year=today.year,
        payload=dict(year=today.year,evidence=[],scope_complete=False)))
    check('附注模板自动匹配并保存底稿',status==201 and not workspace.get('stale',True),status)
    if status==201:
        status, reloaded=call('GET',f'/api/reports/workspaces/{workspace["id"]}')
        check('底稿重开来源一致',status==200 and reloaded.get('fingerprint')==workspace['fingerprint'] and not reloaded.get('stale',True),status)
        status, archived=call('GET',f'/api/reports/workspaces/{workspace["id"]}/revisions/1')
        check('归档保留当时输入与结果',status==200 and archived.get('historical') is True and archived.get('result',{}).get('year')==today.year,status)
        status, workbook=call('GET',f'/api/reports/workspaces/{workspace["id"]}/export?revision=1',raw=True)
        check('归档底稿含修订签收页的Excel',status==200 and isinstance(workbook,bytes) and workbook[:2]==b'PK',status)
    status, scenarios=call('GET','/api/reports/consolidation/complex/statements/template')
    check('复杂两期四表示例明确标识合成',status==200 and scenarios.get('synthetic') is True,status)
    if status==200:
        status, complex_result=call('POST','/api/reports/consolidation/complex/statements/preview',scenarios['example'])
        check('复杂多层两期四表计算',status==200 and complex_result.get('statements_ready') is True,status)

    status, valuation_template=call('GET',f'/api/reports/valuation/template?year={today.year}')
    check('估值空白模板及中文参数模式',status==200 and bool(valuation_template.get('input_schema')) and valuation_template.get('synthetic') is False,status)
    if status==200:
        dcf=next(case['input'] for case in valuation_template['examples'] if case['input']['kind']=='dcf')
        status, valuation=call('POST','/api/reports/workspaces',dict(title='隔离合成DCF测算',kind='valuation',year=today.year,payload=dcf,synthetic=True))
        check('DCF真实HTTP保存及手算200',status==201 and valuation.get('ready') is True and valuation.get('result',{}).get('measures',{}).get('discounted_value')=='200',status)
        if status==201:
            status, valuation_excel=call('GET',f'/api/reports/workspaces/{valuation["id"]}/export',raw=True)
            check('估值底稿实际Excel导出',status==200 and isinstance(valuation_excel,bytes) and valuation_excel[:2]==b'PK',status)
            status, denied=call('POST',f'/api/reports/workspaces/{valuation["id"]}/decisions',dict(decision='submit',expected_revision=valuation['revision'],fingerprint=valuation['fingerprint'],basis='合成测算不应提交实际签收'))
            check('合成估值底稿不能提交真实签收',status==409,status)
    status, regulatory=call('GET',f'/api/reports/regulatory/template?year={today.year}')
    check('监管目录明确表式覆盖边界',status==200 and bool(regulatory.get('catalog')) and bool(regulatory.get('input_schema')),status)
    if status==200:
        status, _=call('POST','/api/reports/regulatory/preview',regulatory['blank'])
        check('非金融小企不能冒用金融监管表',status==409,status)

    status, backup = call("GET", "/api/data/export", raw=True)
    check("导出备份 zip", status == 200 and isinstance(backup, bytes) and backup[:2] == b"PK", status)
    if isinstance(backup, bytes) and backup[:2] == b"PK":
        body, headers = multipart("file", "backup.zip", backup)
        status, res = call("POST", "/api/data/import", body, headers)
        check("导入备份恢复", status == 200 and isinstance(res, dict) and res.get("success"),
              f"{status} {res}")
        # 整站恢复会按备份重建账号(PostgreSQL 下用户 id 变化),原令牌失效属预期;与前端一致,重新登录
        token = ""
        status, res = call("POST", "/api/auth/login", {"username": USER, "password": PASSWORD})
        token = res.get("token", "") if isinstance(res, dict) else ""
        check("恢复后可用备份中的账号重新登录", status == 200 and bool(token), status)
        status, accounts2 = call("GET", "/api/accounts")
        check("恢复后科目仍为 81 个", status == 200 and len(accounts2) == 81, status)
        status, page2 = call("GET", "/api/vouchers")
        total = page2.get("total") if isinstance(page2, dict) else None
        check("恢复后凭证数与导出前一致", status == 200 and total == before,
              f"{status} total={total} before={before}")
        status, options = call('GET','/api/company/staff-options')
        check('恢复后主管员工引用重连',status==200 and options.get('roles',[{}])[0].get('matched') is True,status)
        status, notes = call('GET',f'/api/reports/disclosures?year={today.year}')
        check('恢复后披露事实仍在',status==200 and any(f['key']=='compliance_statement' and f['status']=='confirmed' for f in notes.get('facts',[])),status)
        status, restored_workspaces=call('GET',f'/api/reports/workspaces?year={today.year}')
        check('恢复后财务底稿保留',status==200 and isinstance(restored_workspaces,list) and len(restored_workspaces)==2 and {row['kind'] for row in restored_workspaces}=={'statutory_notes','valuation'},status)
        if status==200 and isinstance(restored_workspaces,list) and restored_workspaces:
            status, restored_workspace=call('GET',f'/api/reports/workspaces/{restored_workspaces[0]["id"]}')
            check('恢复后保留归档并要求重新核验',status==200 and restored_workspace.get('stale') is True and len(restored_workspace.get('revisions',[]))==1,status)


if __name__ == "__main__":
    main()
    print("\n结果:" + ("全部通过" if not failures else f"{len(failures)} 项失败: {failures}"))
    sys.exit(1 if failures else 0)
