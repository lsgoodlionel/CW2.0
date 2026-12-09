"""同页PDF与OCR的嵌套项目描述不是金额/税额冲突；所有原始候选保留。"""
import re
from copy import deepcopy


def clean(value):
    # Remove table numeric columns only if a tax rate or two decimal columns prove a table tail.
    text=' '.join(str(value).split())
    if re.search(r'\d{1,2}\s*%',text) or len(re.findall(r'\d+\.\d{2}',text))>=2:
        text=re.split(r'\s+(?=\d)',text,maxsplit=1)[0]
    return text


def equivalent(left,right):
    a,b=clean(left.get('value','')),clean(right.get('value',''))
    if left.get('value')==right.get('value'):return bool(a)
    sa,sb=left.get('source',''),right.get('source','')
    pa=re.search(r'pdf:(?:text|ocr):page(\d+)',sa);pb=re.search(r'pdf:(?:text|ocr):page(\d+)',sb)
    ca=re.match(r'^[*＊]([^*＊]+)[*＊]',a);cb=re.match(r'^[*＊]([^*＊]+)[*＊]',b)
    return bool(pa and pb and pa[1]==pb[1] and ca and cb and ca[1]==cb[1]
                and min(len(a),len(b))>=8 and (a.startswith(b) or b.startswith(a)))


def merge(left,right):
    """Only non-conflicting nested descriptions; genuine differing items remain conflicts."""
    if left == right and not left.get("conflicts"):
        return deepcopy(left)
    candidates=[]
    for entry in (left,right):
        for candidate in [entry,*entry.get('conflicts',[]),*entry.get('equivalent_candidates',[])]:
            candidates.append({k:v for k,v in candidate.items() if k not in ('conflicts','equivalent_candidates','normalization')})
    unique=[]
    for c in candidates:
        if c not in unique:unique.append(c)
    if len(unique)>40 or not all(equivalent(a,b) for i,a in enumerate(unique) for b in unique[i+1:]):return None
    best=max(unique,key=lambda c:len(clean(c.get('value',''))))
    result={k:v for k,v in best.items() if k not in ('conflicts','equivalent_candidates')}
    result['value']=clean(best['value'])
    result['equivalent_candidates']=unique
    result['normalization']='同页PDF/OCR嵌套项目描述，去除表格数值尾列；原始候选保留'
    return result
