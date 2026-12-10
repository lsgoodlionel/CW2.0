"""关于系统:版本、开发、反馈、联系、用户手册等信息。仅需登录即可访问。"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from ..database import get_db

from .. import version
from ..schemas_read import AboutOut

router = APIRouter(prefix="/api", tags=["about"])


@router.get("/about", response_model=AboutOut)
def about(db: Session = Depends(get_db)):
    from ..billing_router import operator_public
    result=version.about()
    operator=operator_public(db)
    result.update(operator=operator, developer=operator.get("company_name") or result["developer"])
    return result
