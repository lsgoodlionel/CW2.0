"""同一账套成本中心分摊试算。外部企业分割及税务抵扣须另有凭证。"""
from decimal import Decimal, ROUND_HALF_UP
from pydantic import BaseModel, Field


class AllocationPart(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    weight: Decimal = Field(gt=0, max_digits=16, decimal_places=6)


class AllocationPreview(BaseModel):
    total: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    parts: list[AllocationPart] = Field(min_length=1, max_length=100)


def allocate(payload):
    total_weight=sum((p.weight for p in payload.parts),Decimal(0))
    total_cents=payload.total*100
    cumulative=Decimal(0)
    previous=Decimal(0)
    rows=[]
    for part in payload.parts:
        cumulative+=part.weight
        current=(total_cents*cumulative/total_weight).quantize(Decimal('1'),rounding=ROUND_HALF_UP)
        rows.append(dict(label=part.label,weight=str(part.weight),amount=f'{(current-previous)/100:.2f}'))
        previous=current
    return dict(total=f'{payload.total:.2f}',rows=rows,basis='按已核实的用量、面积、人数或受益比例输入权重；累计四舍五入，尾差分配到各行，合计守恒',
        tax_note='本试算不确认进项抵扣。跨企业支出需原始凭证、分割单和独立交易依据；不直接写入凭证。')
