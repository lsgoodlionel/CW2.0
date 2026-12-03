"""多原件按请求顺序回执，单件错误隔离，重复文件不重绑。"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import intake_service
from app.config import settings
from app.database import Base, get_db
from app.intake_models import IntakeDocument
from app.intake_router import router
from app.tenant import set_current_tenant


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(router)

    def database():
        with Session(engine) as db:
            yield db

    @app.middleware("http")
    async def tenant(request, call_next):
        set_current_tenant(int(request.headers.get("x-test-tenant", "1")))
        return await call_next(request)

    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:
        yield client, engine
    engine.dispose()


def invoice(n):
    return f'<?xml version="1.0"?><Invoice><Fphm>{10000000+n}</Fphm><Jshj>16.20</Jshj></Invoice>'.encode()


def bulk(client, contents, batch=None, tenant=1):
    return client.post("/api/intake/documents/bulk", params={} if batch is None else {"batch_id": batch},
                       headers={"x-test-tenant": str(tenant)},
                       files=[("files", ("同名.xml", content, "application/xml")) for content in contents])


def test_order_partial_failure_retry_and_finish(api):
    client, engine = api
    data = bulk(client, [invoice(1), b"", invoice(2), invoice(1), b"invalid"]).json()
    batch, rows = data["batch_id"], data["results"]
    assert [r["status_code"] for r in rows] == [201, 400, 201, 200, 400]
    assert [r["index"] for r in rows] == list(range(5))
    assert rows[0]["document"]["id"] == rows[3]["document"]["id"]
    assert all(r["document"]["batch_id"] == batch for r in rows if r["document"])
    assert rows[1]["error"] and rows[4]["document"] is None
    again = bulk(client, [invoice(2), invoice(3)], batch).json()["results"]
    assert [r["status"] for r in again] == ["duplicate", "created"]
    assert client.post(f"/api/intake/batches/{batch}/finish").status_code == 200
    assert bulk(client, [invoice(4)], batch).status_code == 409
    assert bulk(client, [invoice(1)]).json()["results"][0]["document"]["batch_id"] == batch
    with Session(engine) as db:
        assert db.query(IntakeDocument).count() == 3


def test_tenant_and_digest_isolation(api):
    client, _ = api
    first = bulk(client, [invoice(1)]).json()
    assert bulk(client, [invoice(1)], first["batch_id"], tenant=2).status_code == 404
    second = bulk(client, [invoice(1)], tenant=2).json()
    assert second["results"][0]["status"] == "created"
    assert first["results"][0]["document"]["id"] != second["results"][0]["document"]["id"]


def test_recognition_failure_isolated_and_retryable(api, monkeypatch):
    client, engine = api
    real = intake_service.recognize

    def broken(path, kind):
        if path.read_bytes() == invoice(2):
            raise RuntimeError("internal error")
        return real(path, kind)

    monkeypatch.setattr(intake_service, "recognize", broken)
    response = bulk(client, [invoice(1), invoice(2), invoice(3)])
    assert "internal error" not in response.text
    assert [r["status_code"] for r in response.json()["results"]] == [201, 500, 201]
    monkeypatch.setattr(intake_service, "recognize", real)
    assert bulk(client, [invoice(2)], response.json()["batch_id"]).json()["results"][0]["status"] == "created"
    with Session(engine) as db:
        assert db.query(IntakeDocument).count() == 3


def test_count_and_size(api, monkeypatch):
    client, _ = api
    assert bulk(client, [invoice(1)] * 101).status_code == 422
    monkeypatch.setattr(settings, "max_upload_bytes", len(invoice(1)))
    rows = bulk(client, [invoice(1) + b" ", invoice(2)]).json()["results"]
    assert [r["status_code"] for r in rows] == [413, 201]


def test_create_permission_required_before_allocating_batch(api, monkeypatch):
    from app import auth_svc
    from app.auth_mw import current_user
    from app.intake_models import IntakeBatch
    client, engine = api
    client.app.dependency_overrides[current_user] = lambda: object()
    monkeypatch.setattr(auth_svc, "user_has", lambda *args: False)
    assert bulk(client, [invoice(1)]).status_code == 403
    with Session(engine) as db:
        assert not db.query(IntakeBatch).count()
        assert not db.query(IntakeDocument).count()


def test_batch_closed_during_recognition_leaves_no_unbound_original(api, monkeypatch, tmp_path):
    from app.intake_models import IntakeBatch
    client, engine = api
    real = intake_service.recognize

    def close_batch(path, kind):
        with Session(engine) as db:
            db.query(IntakeBatch).one().status = "finished"
            db.commit()
        return real(path, kind)

    monkeypatch.setattr(intake_service, "recognize", close_batch)
    response = bulk(client, [invoice(1)])
    assert response.json()["results"][0]["status_code"] == 409
    with Session(engine) as db:
        assert not db.query(IntakeDocument).count()
    assert not any(path.is_file() for path in tmp_path.rglob("*"))


def test_bulk_actual_xml_then_manual_confirmation_http_creates_one_voucher(api):
    from app import models
    from app.seed_accounts import ACCOUNTS
    from app.seed_financial_rules import seed_financial_rule_presets
    client,engine=api
    set_current_tenant(1)
    with Session(engine) as db:
        db.add(models.CompanyInfo(tenant_id=1,name='本企业',tax_number='A'*18,accounting_standard='小企业会计准则'))
        db.add(models.Customer(tenant_id=1,name='供应商',tax_number='B'*18))
        db.add_all(models.Account(tenant_id=1,code=c,name=n,category=k,direction=d) for c,n,k,d in ACCOUNTS)
        seed_financial_rule_presets(db);db.commit()
    bill=('<?xml version="1.0"?><Invoice><Fphm>12345678901234567890</Fphm><Jshj>200.00</Jshj>'
          '<Se>0.00</Se><Hjje>200.00</Hjje><Kprq>2026-11-20</Kprq><Xmmc>通信服务费</Xmmc>'
          '<Gfmc>本企业</Gfmc><Gfsh>'+ 'A'*18 +'</Gfsh><Xfmc>供应商</Xfmc><Xfsh>'+'B'*18+'</Xfsh></Invoice>').encode()
    receipt=('<?xml version="1.0"?><Receipt><AttachmentType>银行回单</AttachmentType><TransactionNo>TX1234567</TransactionNo><ReceiptNo>RC1234567</ReceiptNo>'
             '<TransactionStatus>成功</TransactionStatus><TransactionDate>2026-11-20</TransactionDate>'
             '<TransactionAmount>200.00</TransactionAmount><PayerName>本企业</PayerName><PayeeName>供应商</PayeeName></Receipt>').encode()
    uploaded=bulk(client,[bill,receipt]).json()
    assert all(r['document'] for r in uploaded['results']),uploaded
    ids=[r['document']['id'] for r in uploaded['results']]
    request=dict(document_ids=ids,reason='已核对发票及付款回单同一笔业务')
    plan=client.post('/api/intake/manual-groups/preview',json=request)
    assert plan.status_code==200,plan.text
    assert plan.json()['action']=='draft',plan.json()
    saved=client.post('/api/intake/manual-groups/confirm',json={**request,'token':plan.json()['token']})
    assert saved.status_code==200 and saved.json()['status']=='draft',saved.text
    retry=client.post('/api/intake/manual-groups/confirm',json={**request,'token':plan.json()['token']})
    assert retry.json()['voucher_id']==saved.json()['voucher_id']
    with Session(engine) as db:
        assert db.query(models.Voucher).count()==1 and db.query(models.Attachment).count()==2
