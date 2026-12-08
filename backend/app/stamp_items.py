"""印花税税目名称及保守的历史文本识别；不从税额、税率或期间猜税目。"""
STAMP_ITEMS = ('营业账簿','借款合同','融资租赁合同','买卖合同','承揽合同','建设工程合同',
               '运输合同','技术合同','租赁合同','保管合同','仓储合同','财产保险合同','产权转移书据','证券交易')
LEGACY_SERVICE_ITEM = '历史服务合同（税目待核）'
ALIASES = {'服务合同':LEGACY_SERVICE_ITEM,'资金账簿':'营业账簿','购销合同':'买卖合同',**{name:name for name in STAMP_ITEMS}}

def infer_stamp_items(text: str) -> set[str]:
    remaining=text or '';found=set()
    for word,item in sorted(ALIASES.items(),key=lambda pair:len(pair[0]),reverse=True):
        if word in remaining:
            found.add(item);remaining=remaining.replace(word,'')
    return found

def infer_stamp_item(text: str) -> str:
    found=infer_stamp_items(text)
    return next(iter(found)) if len(found)==1 else ''

def filing_item(filing) -> str:
    if filing.tax_type!='stamp':return ''
    return filing.tax_item or infer_stamp_item(filing.note)
