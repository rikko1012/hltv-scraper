import pytest
from dota.props import validate

def test_complete_dota_only():
    row={'relationships':{'league':{'data':{'id':'174'}}}}
    assert validate({'data':[row]})['data']==[row]
    assert validate({'data':[]})['data']==[]
    for body in ({'data':[row],'links':{'next':'next'}}, {'data':[row]*1000},
                 {'data':[{'relationships':{'league':{'data':{'id':'265'}}}}]}, {}):
        with pytest.raises(ValueError): validate(body)
