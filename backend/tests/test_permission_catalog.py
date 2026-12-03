"""角色编辑页依赖的权限目录必须可序列化，且不能扩大免审批范围。"""
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.routers.auth import router
from app.auth_svc import MODULES


def test_permission_catalog():
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get("/api/auth/permission-catalog")
    assert response.status_code == 200
    data = response.json()
    assert {row["module"] for row in data} == set(MODULES)
    direct = set()
    for row in data:
        for item in row["actions"]:
            assert item["label"].strip()
            if item["action"] == "direct":
                direct.add(row["module"])
                assert "免审批" in item["label"]
    assert direct == {"contract", "tax", "voucher"}
