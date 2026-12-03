from decimal import Decimal
import pytest
from pydantic import ValidationError
from app.settlement_allocation import AllocationPreview, allocate


@pytest.mark.parametrize('amount,weights',[('100.00',['1','1','1']),('0.01',['1','1','1']),
                                           ('99.99',['3','2','7']),('888.88',['1']*100)])
def test_allocation_conserves_amount(amount,weights):
    result=allocate(AllocationPreview(total=amount,parts=[dict(label=f'部门{i}',weight=w) for i,w in enumerate(weights)]))
    assert sum(Decimal(p['amount']) for p in result['rows'])==Decimal(amount)
    assert all(Decimal(p['amount'])>=0 for p in result['rows'])
    assert '不确认进项抵扣' in result['tax_note']


@pytest.mark.parametrize('amount,weight',[('NaN','1'),('100','Infinity'),('100','0'),('1.111','1'),('-1','1')])
def test_invalid_allocation_rejected(amount,weight):
    with pytest.raises(ValidationError):
        AllocationPreview(total=amount,parts=[dict(label='部门',weight=weight)])
