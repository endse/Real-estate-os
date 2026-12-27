from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.domain.matching import SearchQuery, _in_locality, format_price_inr, search

NOW = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("price", "spoken"),
    [
        (8_500_000, "85 lakh"),
        (12_000_000, "1.2 crore"),
        (7_250_000, "72.5 lakh"),
        (17_500_000, "1.75 crore"),
        (10_000_000, "1 crore"),
        (8_525_000, "85.25 lakh"),
        (12_350_000, "123.5 lakh"),
        (8_512_345, "85,12,345 rupees"),
        (12_345_678, "1,23,45,678 rupees"),
        (50_000, "50,000 rupees"),
    ],
)
def test_spoken_prices_are_never_rounded(price, spoken):
    assert format_price_inr(price) == spoken


async def add(
    owner,
    org,
    ref,
    price,
    *,
    city="Gurugram",
    locality="Sector 82",
    bhk=2,
    kind="apartment",
    age=1,
    published=True,
    available=True,
    purposes=("live_in", "investment"),
):
    async with owner.begin() as c:
        await c.execute(
            text(
                "INSERT INTO properties (org_id, external_ref, name, city, locality,"
                " property_type, bhk, price_inr, price_verified_at, published, available,"
                " purposes) VALUES (:org, :ref, :ref, :city, :locality, :kind, :bhk, :price,"
                " :verified, :published, :available, CAST(:purposes AS text[]))"
            ),
            {
                "org": org.id,
                "ref": ref,
                "city": city,
                "locality": locality,
                "kind": kind,
                "bhk": bhk,
                "price": price,
                "verified": None if age is None else NOW - timedelta(days=age),
                "published": published,
                "available": available,
                "purposes": list(purposes),
            },
        )


async def run(db, org, **query):
    async with db.tenant(org.id) as c:
        return await search(c, org.id, SearchQuery(**query), NOW)


def refs(result):
    return [m.property.external_ref for m in result.results]


async def test_fresh_prices_first_then_price_order_and_limit(db, owner, make_org):
    org = await make_org()
    await add(owner, org, "stale", 8_900_000, age=15)
    await add(owner, org, "never", 8_800_000, age=None)
    await add(owner, org, "cheap", 7_000_000, age=14)
    await add(owner, org, "near", 8_700_000)
    budget = await run(db, org, max_price_inr=9_000_000)
    assert refs(budget) == ["near", "cheap", "stale"]
    assert [m.price_verified for m in budget.results] == [True, True, False]
    assert refs(await run(db, org)) == ["cheap", "near", "never"]


async def test_reasons(db, owner, make_org):
    org = await make_org()
    await add(owner, org, "A", 8_500_000)
    result = await run(db, org, bhk=2, max_price_inr=9_800_000, city="Gurugram")
    (match,) = result.results
    assert match.reasons == ["2 BHK as asked", "13 lakh under budget"]
    assert (match.price_spoken, match.differs_on, result.closest) == ("85 lakh", [], None)


async def test_places_ignore_case_spaces_and_aliases(db, owner, make_org):
    org = await make_org()
    await add(owner, org, "G", 8_000_000, locality="Sohna Road")
    await add(owner, org, "B", 8_000_000, city="Bangalore", locality="Whitefield")
    assert refs(await run(db, org, city="  GURGAON ", locality=" sohna ")) == ["G"]
    assert refs(await run(db, org, city="bengaluru")) == ["B"]


async def test_wildcards_are_literal(db, owner, make_org):
    org = await make_org()
    await add(owner, org, "A", 8_000_000)
    for query in ({"locality": "%"}, {"locality": "Sector _2"}, {"city": "%"}):
        assert (await run(db, org, **query)).results == []


async def test_unpublished_and_unavailable_are_never_returned(db, owner, make_org):
    org = await make_org()
    await add(owner, org, "draft", 8_000_000, published=False)
    await add(owner, org, "sold", 8_000_000, available=False)
    for query in ({}, {"bhk": 2}, {"bhk": 5}):
        result = await run(db, org, **query)
        assert (result.results, result.closest) == ([], None)


async def test_closest_option_stays_in_the_city(db, owner, make_org):
    org = await make_org()
    await add(owner, org, "noida", 8_000_000, city="Noida", bhk=4)
    await add(owner, org, "three", 9_500_000, bhk=3)
    await add(owner, org, "five", 9_000_000, bhk=5)
    result = await run(db, org, city="Gurgaon", bhk=4, max_price_inr=9_000_000)
    assert result.results == []
    assert result.closest.property.external_ref == "five"
    assert result.closest.differs_on == ["bhk"]
    result = await run(db, org, city="Gurgaon", bhk=2, max_price_inr=8_500_000)
    assert result.closest.property.external_ref == "three"
    assert result.closest.differs_on == ["bhk", "max_price_inr"]
    assert result.closest.reasons == ["3 BHK instead of 2", "10 lakh over budget"]
    nowhere = await run(db, org, city="Mumbai", bhk=4)
    assert (nowhere.results, nowhere.closest) == ([], None)


async def test_type_purpose_and_minimum_are_hard_filters(db, owner, make_org):
    org = await make_org()
    await add(owner, org, "plot", 3_500_000, kind="plot", bhk=None, purposes=("investment",))
    for query, differs in (
        ({"property_type": "villa"}, "property_type"),
        ({"purpose": "live_in"}, "purpose"),
        ({"min_price_inr": 4_000_000}, "min_price_inr"),
    ):
        result = await run(db, org, **query)
        assert result.results == [] and result.closest.differs_on == [differs]


async def test_freshness_follows_the_organisations_setting(db, owner, make_org):
    org = await make_org()
    await add(owner, org, "A", 8_000_000, age=20)
    assert not (await run(db, org)).results[0].price_verified
    async with owner.begin() as c:
        await c.execute(
            text("UPDATE organizations SET price_fresh_days = 30 WHERE id = :i"), {"i": org.id}
        )
    assert (await run(db, org)).results[0].price_verified


async def test_another_organisations_listings_are_invisible(db, owner, make_org):
    org, other = await make_org(), await make_org()
    await add(owner, org, "A", 8_000_000)
    assert (await run(db, other)).results == []
    assert (await run(db, other)).closest is None


@pytest.mark.parametrize(
    ("asked", "found"),
    [("sector 8", False), ("Sector 82", True), ("ector 82", True), ("Sector 82A", False)],
)
def test_sector_numbers_match_whole(asked, found):
    assert _in_locality(asked, "Sector 82, Noida") is found


async def test_a_city_sent_as_the_locality_still_finds_its_listings(db, owner, make_org):
    org = await make_org()
    await add(owner, org, "N", 7_200_000, city="Noida", locality="Sector 137")
    await add(owner, org, "G", 8_000_000)
    assert refs(await run(db, org, locality="noida ")) == ["N"]
    assert refs(await run(db, org, city="Noida", locality="Noida")) == ["N"]
    assert refs(await run(db, org, locality="Gurgaon")) == ["G"]
