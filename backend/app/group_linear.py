"""显式直接权益矩阵的经济归属；不代替控制判断，不处理持有母公司股份。"""
from decimal import Decimal,localcontext

ZERO=Decimal(0)

def solve(ids,edges,rhs,transpose=False):
    names=list(ids);index={name:i for i,name in enumerate(names)};n=len(names)
    with localcontext() as ctx:
        ctx.prec=100
        matrix=[[Decimal(int(i==j)) for j in range(n)] for i in range(n)]
        for owner,child,share in edges:
            i,j=(index[child],index[owner]) if transpose else (index[owner],index[child])
            matrix[i][j]-=share
        original=[row[:] for row in matrix];b=[rhs.get(name,ZERO) for name in names];original_b=b[:]
        for col in range(n):
            pivot=max(range(col,n),key=lambda r:abs(matrix[r][col]))
            if not matrix[pivot][col]:raise ValueError('循环持股矩阵奇异，缺少可辨认的外部权益，不能猜经济归属')
            matrix[col],matrix[pivot]=matrix[pivot],matrix[col];b[col],b[pivot]=b[pivot],b[col]
            value=matrix[col][col];matrix[col]=[v/value for v in matrix[col]];b[col]/=value
            for row in range(n):
                if row==col or not matrix[row][col]:continue
                factor=matrix[row][col];matrix[row]=[v-factor*w for v,w in zip(matrix[row],matrix[col])];b[row]-=factor*b[col]
        for row in range(n):
            residual=sum((original[row][col]*b[col] for col in range(n)),ZERO)-original_b[row]
            if abs(residual)>Decimal('1e-60')*max(1,abs(original_b[row])):raise ValueError('循环持股矩阵残差超限，须核实权益条件及计量来源')
        return dict(zip(names,b))
