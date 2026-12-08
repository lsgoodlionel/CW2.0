"""个人支付个税只读工作台与给定事实测算，不提交税务机关或自动写申报。"""
from datetime import date
from decimal import Decimal
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException,Query
from pydantic import BaseModel,Field
from sqlalchemy.orm import Session
from ..database import get_db
from .. import personal_income_tax as iit

router=APIRouter(prefix='/api/tax/personal-income',tags=['tax'])

class CalculationFacts(BaseModel):
    asset_type:Literal['unconfirmed','movable','housing']='unconfirmed'
    confirmed:bool=False
    resident_confirmed:bool=False
    facts_source:str=Field(default='',max_length=1000)
    cumulative_income:Decimal|None=Field(default=None,ge=0,le=10**15,allow_inf_nan=False)
    cumulative_deduction:Decimal|None=Field(default=None,ge=0,le=10**15,allow_inf_nan=False,description="已核累计减除费用、专项、专项附加及其他扣除合计，不含另列免税收入")
    cumulative_withheld:Decimal|None=Field(default=None,ge=0,le=10**15,allow_inf_nan=False)
    cumulative_exempt:Decimal=Field(default=Decimal('0'),ge=0,le=10**15,allow_inf_nan=False)
    cumulative_relief:Decimal=Field(default=Decimal('0'),ge=0,le=10**15,allow_inf_nan=False)
    tax_exclusive_income:Decimal|None=Field(default=None,ge=0,le=10**15,allow_inf_nan=False)
    deductible_taxes:Decimal=Field(default=Decimal('0'),ge=0,le=10**15,allow_inf_nan=False)
    repairs:Decimal=Field(default=Decimal('0'),ge=0,le=10**15,allow_inf_nan=False)

class CalculationIn(BaseModel):
    income_type:Literal['salary','rental','labor','manuscript','royalty','interest','transfer','incidental']
    gross_income:Decimal=Field(ge=0,le=10**15,allow_inf_nan=False)
    facts:CalculationFacts=Field(default_factory=CalculationFacts)

@router.get('')
def personal_income(year:int=Query(default_factory=lambda:date.today().year,ge=2000,le=2100),as_of:date|None=None,db:Session=Depends(get_db)):
    return iit.review(db,year,as_of)

@router.post('/preview')
def preview(payload:CalculationIn):
    try:
        result=iit.calculate(payload.income_type,payload.gross_income,payload.facts.model_dump(exclude_none=True))
        if result['ready'] and not (payload.facts.confirmed and payload.facts.facts_source):
            result['ready']=False;result['pending'].append('仅按输入金额给出数学候选，尚未确认本月完整税前收入、对象归集与实际来源')
        return result
    except (ValueError,ArithmeticError) as error:raise HTTPException(400,str(error)) from error
