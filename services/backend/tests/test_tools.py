import json

import pytest

from app.tools.registry import DATA_PATH, ToolRegistry

registry = ToolRegistry()


def search(**args):
    return registry.execute("search_properties", args)


def test_sample_data_shape():
    data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    assert len(data) == 10
    assert {d["city"] for d in data} == {"Gurugram", "Noida", "Pune"}
    assert sum(not d["price_verified"] for d in data) == 2
    assert sum(not d["available"] for d in data) == 1


def test_hard_filters_hold_and_sold_listings_never_show():
    found = search(city="noida", bhk=2, max_price_inr=8_000_000)["results"]
    assert [p["property_id"] for p in found] == ["NOI-001"]
    everything = search(city="Noida")["results"]
    assert "NOI-003" not in [p["property_id"] for p in everything]
    assert all(p["price_inr"] >= 10_000_000 for p in search(min_price_inr=10_000_000)["results"])


def test_no_match_gives_one_labelled_closest_option_in_the_same_city():
    response = search(city="Pune", bhk=2, max_price_inr=6_000_000)
    assert response["results"] == []
    closest = response["closest_option"]
    assert closest["city"] == "Pune" and "not an exact match" in closest["label"]
    assert closest["differs_on"]
    assert search(city="Mumbai") == {"results": []}


def test_details():
    found = registry.execute("get_property_details", {"property_id": "GGN-001"})
    assert found["property"]["price_spoken"] == "85 lakh"


@pytest.mark.parametrize(
    "name,args",
    [
        ("get_property_details", {"property_id": "nope"}),
        ("get_property_details", {}),
        ("search_properties", {"colour": "red"}),
        ("search_properties", {"bhk": "many"}),
        ("search_properties", None),
        ("delete_everything", {}),
        ("end_call", {}),
    ],
)
def test_bad_input_returns_an_error_dict(name, args):
    assert set(registry.execute(name, args)) == {"error"}


def test_specs_are_plain_schemas():
    specs = {s.name: s.parameters for s in registry.specs()}
    assert set(specs) == {"search_properties", "get_property_details", "end_call"}
    assert specs["search_properties"]["required"] == []
    assert specs["search_properties"]["properties"]["bhk"] == {"type": "integer"}
    assert "anyOf" not in json.dumps(specs)
    assert registry.execute("end_call", {"reason": "bye"}) == {"ok": True}


def test_a_city_sent_as_the_locality_still_finds_its_listings():
    found = registry.execute("search_properties", {"locality": "Noida", "bhk": 2})
    assert found["results"] and {item["city"] for item in found["results"]} == {"Noida"}
