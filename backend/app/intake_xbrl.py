"""财政部电子凭证会计数据标准（推广应用版）原始凭证字段。只读实例，不加载远端模式。"""
INSTANCE = "{http://www.xbrl.org/2003/instance}"
PREFIX = "{http://xbrl.mof.gov.cn/taxonomy/2023-12-31/"
PARTIES = {
    "NameOfPurchaser": "buyer_name", "NameOfSeller": "seller_name",
    "UnifiedSocialCreditCodeOfPurchaser": "buyer_tax_id",
    "UnifiedSocialCreditCodeOfSeller": "seller_tax_id",
}
MAP = {
    "rai": {**PARTIES, "DateOfIssue": "issued_on", "ETicketNumber": "ticket_no",
            "ElectronicInvoiceRailwayETicketNumber": "invoice_no", "TravelDate": "occurred_on",
            "Fare": "total_amount", "TaxAmount": "tax_amount", "TotalAmountExcludingTax": "net_amount"},
    "atr": {**PARTIES, "IssueDate": "issued_on", "ETicketNumber": "ticket_no",
            "ElectronicInvoiceAirTransportReceiptNumber": "invoice_no",
            "TotalAmount": "total_amount", "VatTaxAmount": "tax_amount"},
    "inv": {**PARTIES, "NumberOfInvoice": "invoice_no", "CodeOfInvoice": "invoice_code",
            "DateOfIssue": "issued_on", "TypeOfInvoice": "invoice_type",
            "TaxpayerIdentificationNumberUnifiedSocialCreditCodeOfPurchaser": "buyer_tax_id",
            "TaxpayerIdentificationNumberUnifiedSocialCreditCodeOfSeller": "seller_tax_id",
            "TaxIncludedAmountInFigures": "total_amount", "TotalTaxAmount": "tax_amount",
            "TotalAmountExcludingTax": "net_amount"},
    "bker": {"DateOfBookkeeping": "transaction_on", "BusinessSerialNumber": "transaction_no",
             "AccountNameOfPayee": "payee_name", "AccountNameOfPayer": "payer_name",
             "TransactionAmountInFigures": "transaction_amount", "Usage": "description"},
}


def extract_instance(root):
    from .intake_service import _append_candidate, _normalized_xml_value

    facts = [node for node in root.iter() if node.get("contextRef")]
    namespaces = {node.tag.split("}")[0] for node in facts}
    contexts = root.findall(INSTANCE+"context")
    if len(namespaces) != 1 or len(contexts) != 1 or any(
            node.get("contextRef") != contexts[0].get("id") for node in facts):
        return {}
    namespace = namespaces.pop()
    family = namespace.removeprefix(PREFIX)
    if not namespace.startswith(PREFIX) or family not in MAP:
        return {}
    prefix = namespace + "}"
    # 入账信息含原凭证字段，不当作另一份发票或回单。
    if any(n.tag.endswith("}InformationOfAccountingDocumentsTuple") for n in root.iter()):
        return {}
    units = root.findall(INSTANCE+"unit")
    if family == "bker" and [n.text for n in root.findall(prefix+"Currency")] != ["CNY"]:
        return {}
    fields = {}
    for node in root:
        if not node.tag.startswith(prefix) or not node.get("contextRef"):
            continue
        key = node.tag[len(prefix):]
        name, raw = MAP[family].get(key), (node.text or "").strip()
        if not name or not raw:
            continue
        if name.endswith("_amount"):
            matches = [u for u in units if u.get("id") and u.get("id") == node.get("unitRef")]
            if (len(matches) != 1 or len(matches[0]) != 1
                    or matches[0].findtext(INSTANCE+"measure") != "iso4217:CNY"):
                return {}
        value = _normalized_xml_value("issued_on" if name == "occurred_on" else name, raw)
        if value is not None:
            _append_candidate(fields, name, value, f"xbrl:{family}:{key}", raw)
    label = {"rai": "铁路电子客票", "atr": "航空行程单", "bker": "银行回单"}.get(family)
    if label:
        _append_candidate(fields, "attachment_type", label, "xbrl:taxonomy", namespace[1:])
        if family in {"rai", "atr"}:
            _append_candidate(fields, "description", label, "xbrl:taxonomy", namespace[1:])
    if family == "inv":
        items = list(dict.fromkeys(n.text for n in facts
                                   if n.tag == prefix+"NameOfTaxableGoodsOrServices" and n.text))
        if items:
            joined = "；".join(items)[:300]
            _append_candidate(fields, "description", joined, "xbrl:inv:NameOfTaxableGoodsOrServices", joined)
    return fields
