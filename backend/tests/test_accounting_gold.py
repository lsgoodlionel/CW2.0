from app.accounting_gold import cases,evaluate_predictions,evaluate_system


def test_official_answers_are_external_and_policy_derived_never_expand_denominator():
    data=cases();assert len(data)==10
    assert all(r['source_url'].startswith('https://') and r['source_date'] and r['authority'] for r in data)
    report=evaluate_predictions({})
    assert report['official_denominator']==6 and report['excluded_policy_derived']==4
    assert report['passed']==0 and report['unsupported']==6 and report['coverage']==0


def test_comparison_rejects_wrong_amounts_and_keeps_unsupported_in_denominator():
    item=next(r for r in cases() if r['answer_kind']=='official_worked_example')
    correct={'ready_to_save':True,'lines':item['expected_lines']}
    report=evaluate_predictions({item['id']:correct})
    assert report['passed']==1 and report['unsupported']==5
    correct['lines'][0]['amount']='1'
    report=evaluate_predictions({item['id']:correct})
    assert report['failed']==1 and report['passed']==0


def test_real_service_evaluation_reports_all_cases_without_calling_model():
    report=evaluate_system()
    assert report['official_denominator']==6
    assert report['passed']+report['failed']+report['unsupported']==6
    assert report['failed']==0
    assert report['passed']==5 and report['unsupported']==1
    assert report['numeric_assertions']['denominator']==4 and report['numeric_assertions']['passed']==4
    assert all(next(r for r in report['results'] if r['id']==key)['status']=='passed'
               for key in ('contract_cash_2018','contract_cash_2019'))
    assert report['source_documents']==2
