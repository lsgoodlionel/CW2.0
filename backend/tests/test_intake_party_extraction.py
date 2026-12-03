"""交易角色必须来自明确字段，不从合同甲乙方顺序推断购销方向。"""
import pytest

from app.intake_service import extract_text_fields, extract_xml_fields, validation_warnings


def value(fields, key):
    return fields[key]["value"]


@pytest.mark.parametrize("buyer,seller", [("本企业有限公司", "供应方有限公司"),
                                          ("客户有限公司", "本企业有限公司")])
def test_contract_roles_are_independent_of_our_company_or_party_order(buyer, seller):
    text = (f"采购合同\n供货方（甲方）：{seller}\n供货方税号：913100000000000001\n"
            f"采购方（乙方）：{buyer}\n采购方统一社会信用代码：913100000000000002\n")
    fields = extract_text_fields(text, "pdf:text")
    assert value(fields, "buyer_name") == buyer
    assert value(fields, "seller_name") == seller
    assert value(fields, "buyer_tax_id") == "913100000000000002"
    assert value(fields, "seller_tax_id") == "913100000000000001"
    assert fields["seller_name"]["source"] == "pdf:text"
    start, end = fields["seller_name"]["position"].values()
    assert text[start:end] == fields["seller_name"]["original_text"]


def test_party_a_and_b_do_not_imply_roles():
    fields = extract_text_fields("买卖合同\n甲方：本企业有限公司\n乙方：其他企业有限公司\n", "pdf:text")
    assert not {"buyer_name", "seller_name", "principal_name", "agent_name"} & fields.keys()


def test_rental_roles_and_delegated_roles_remain_separate():
    fields = extract_text_fields("租赁合同\n出租方：业主有限公司\n承租方：租户有限公司\n"
                                "出租方税号：913100000000000001\n承租方税号：913100000000000002\n", "ocr")
    assert value(fields, "seller_name") == "业主有限公司"
    assert value(fields, "buyer_name") == "租户有限公司"
    delegated = extract_text_fields("委托代理合同\n委托方：客户有限公司\n受托方：代理有限公司\n"
                                   "委托方税号：913100000000000003\n受托方税号：913100000000000004\n", "pdf:text")
    assert value(delegated, "attachment_type") == "合同"
    assert value(delegated, "principal_name") == "客户有限公司"
    assert value(delegated, "agent_name") == "代理有限公司"
    assert value(delegated, "principal_tax_id") == "913100000000000003"
    assert value(delegated, "agent_tax_id") == "913100000000000004"
    assert not {"buyer_name", "seller_name"} & delegated.keys()


def test_role_conflicts_are_retained_for_review():
    fields = extract_text_fields("订单确认单\n采购方：购方一有限公司\n买方：购方二有限公司\n"
                                "供货方：供方有限公司\n", "ocr")
    assert value(fields, "buyer_name") == "购方一有限公司"
    assert fields["buyer_name"]["conflicts"][0]["value"] == "购方二有限公司"
    assert any("buyer_name" in warning for warning in validation_warnings(fields))


def test_bank_payer_and_payee_tax_ids_and_company_names_are_not_mixed():
    text = ("银行回单\n付款人名称：本企业有限公司\n付款人税号：913100000000000001\n"
            "收款单位：其他企业有限公司\n收款单位纳税人识别号：913100000000000002\n")
    fields = extract_text_fields(text, "pdf:text")
    assert value(fields, "payer_name") == "本企业有限公司"
    assert value(fields, "payee_name") == "其他企业有限公司"
    assert value(fields, "payer_tax_id") == "913100000000000001"
    assert value(fields, "payee_tax_id") == "913100000000000002"


def test_xml_explicit_roles_keep_original_values_and_conflicts():
    text = ("<Document><SupplierName>供方有限公司</SupplierName>"
            "<PurchaserName>购方有限公司</PurchaserName>"
            "<PayerTaxId>913100000000000001</PayerTaxId>"
            "<Payee_Tax_Id>913100000000000002</Payee_Tax_Id>"
            "<PrincipalName>客户有限公司</PrincipalName>"
            "<PrincipalTaxId>913100000000000003</PrincipalTaxId>"
            "<AgentName>代理一有限公司</AgentName><agent_name>代理二有限公司</agent_name>"
            "<agent_tax_id>913100000000000004</agent_tax_id></Document>")
    fields = extract_xml_fields(text.encode())
    assert value(fields, "buyer_name") == "购方有限公司"
    assert value(fields, "seller_name") == "供方有限公司"
    assert value(fields, "payer_tax_id") == "913100000000000001"
    assert value(fields, "payee_tax_id") == "913100000000000002"
    assert value(fields, "principal_name") == "客户有限公司"
    assert value(fields, "principal_tax_id") == "913100000000000003"
    assert value(fields, "agent_tax_id") == "913100000000000004"
    assert fields["agent_name"]["conflicts"][0]["value"] == "代理二有限公司"
    assert fields["principal_name"]["original_text"] == "客户有限公司"
    assert fields["principal_name"]["source"] == "xml:principalname"
