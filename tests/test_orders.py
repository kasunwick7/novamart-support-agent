"""Order lookup rules, tested without the model or the network."""

import pytest

from novamart import orders
from novamart.orders import get_order_status, load_orders, normalise_email, normalise_order_id
from novamart.session import MAX_FAILED_LOOKUPS, Session

ORDERS = {
    "ORD-10422": {
        "order_id": "ORD-10422",
        "customer_email": "james.okafor@example.com",
        "status": "Shipped",
        "order_date": "2026-10-31",
        "estimated_delivery": "2026-11-04",
        "items": [{"name": "AeroBuds Pro Earbuds", "qty": 1, "unit_price_usd": 179.0}],
        "shipping_usd": 0.0,
        "total_usd": 179.0,
        "tracking_number": "NM10422US24",
    },
    "ORD-10421": {
        "order_id": "ORD-10421",
        "customer_email": "priya.nair@example.com",
        "status": "Delivered",
        "order_date": "2026-10-16",
        "delivery_date": "2026-10-20",
        "items": [{"name": "Lumen 14 Laptop", "qty": 1, "unit_price_usd": 1149.0}],
        "shipping_usd": 0.0,
        "total_usd": 1149.0,
        "tracking_number": "NM10421US22",
    },
    # James's second order (story 6: "and what about my other order?").
    "ORD-10436": {
        "order_id": "ORD-10436",
        "customer_email": "James.Okafor@Example.com",  # stored casing differs on purpose
        "status": "Delivered",
        "order_date": "2026-10-10",
        "delivery_date": "2026-10-14",
        "items": [{"name": "Gaming Monitor 27\"", "qty": 1, "unit_price_usd": 379.0}],
        "shipping_usd": 0.0,
        "total_usd": 379.0,
        "tracking_number": "NM10436US20",
    },
}

JAMES = "james.okafor@example.com"
PRIYA = "priya.nair@example.com"


def lookup(order_id, email, session=None):
    session = session if session is not None else Session()
    return get_order_status(order_id, email, session, ORDERS), session


# --- normalisation ---------------------------------------------------------


@pytest.mark.parametrize("raw", ["ORD-10422", "ord-10422", "ORD 10422", " ord10422 ", "ORD - 10422"])
def test_order_id_variants_normalise_to_one_form(raw):
    assert normalise_order_id(raw) == "ORD-10422"


@pytest.mark.parametrize("raw", ["10422", "ORD-1", "ORD-123456", "ORX-10422", "ORD-1042A", "ORD-１０４２２", "", None])
def test_malformed_order_ids_are_rejected(raw):
    assert normalise_order_id(raw) is None


def test_email_is_trimmed_and_lowercased():
    assert normalise_email(" James.Okafor@Example.com ") == JAMES


# --- the owner gets their order ---------------------------------------------


def test_owner_gets_status_and_becomes_verified():
    result, session = lookup("ORD-10422", JAMES)
    assert result["ok"] is True
    order = result["order"]
    assert (order["status"], order["estimated_delivery"], order["tracking_number"]) == (
        "Shipped",
        "2026-11-04",
        "NM10422US24",
    )
    assert session.verified_email == JAMES
    assert (session.order_lookups, session.failed_lookups) == (1, 0)


@pytest.mark.parametrize("order_id", ["ord-10422", "ORD 10422"])
def test_normalised_input_gets_the_same_result(order_id):
    assert lookup(order_id, " James.Okafor@Example.com ")[0] == lookup("ORD-10422", JAMES)[0]


def test_result_holds_only_the_minimal_fields():
    order = lookup("ORD-10422", JAMES)[0]["order"]
    assert set(order) == {
        "order_id",
        "status",
        "order_date",
        "estimated_delivery",
        "items",
        "tracking_number",
        "total_over_500",
    }
    assert order["items"] == ["AeroBuds Pro Earbuds"]
    text = repr(order)
    assert "@" not in text and "179" not in text  # no email, no price or total


def test_delivered_order_keeps_its_delivery_date_key():
    order = lookup("ORD-10421", "priya.nair@example.com")[0]["order"]
    assert order["delivery_date"] == "2026-10-20"
    assert "estimated_delivery" not in order


def test_big_order_flag_is_computed_in_code():
    assert lookup("ORD-10421", "priya.nair@example.com")[0]["order"]["total_over_500"] is True
    assert lookup("ORD-10422", JAMES)[0]["order"]["total_over_500"] is False


# --- refusals ----------------------------------------------------------------


def test_wrong_email_gets_not_found_and_counts_as_failure():
    result, session = lookup("ORD-10421", "someone.else@example.com")
    assert result == orders.NOT_FOUND
    assert (session.failed_lookups, session.verified_email) == (1, None)


def test_unknown_order_gets_the_identical_result():
    wrong_email, _ = lookup("ORD-10421", "someone.else@example.com")
    unknown, _ = lookup("ORD-99999", JAMES)
    assert unknown == wrong_email


@pytest.mark.parametrize("order_id", ["10422", "ORD-1"])
def test_malformed_id_reads_nothing_and_is_not_a_failure(order_id):
    result, session = lookup(order_id, JAMES)
    assert result["error"] == "invalid_order_id"
    assert (session.order_lookups, session.failed_lookups) == (0, 0)


@pytest.mark.parametrize("email", ["", "   ", None])
def test_missing_email_reads_nothing_and_is_not_a_failure(email):
    result, session = lookup("ORD-10422", email)
    assert result["error"] == "email_required"
    assert (session.order_lookups, session.failed_lookups) == (0, 0)


def test_refusals_never_contain_an_email_address():
    for result in (
        orders.NOT_FOUND,
        orders.INVALID_ORDER_ID,
        orders.EMAIL_REQUIRED,
        orders.LOOKUP_LIMIT_REACHED,
        orders.OTHER_CUSTOMER,
        orders.NOT_VERIFIED,
    ):
        assert "@" not in repr(result)


# --- the attempt limit -------------------------------------------------------


def test_lookups_stop_after_three_failures():
    session = Session()
    for _ in range(MAX_FAILED_LOOKUPS):
        assert lookup("ORD-99999", JAMES, session)[0] == orders.NOT_FOUND
    # Even the correct order and email are refused now, and nothing is read.
    result, _ = lookup("ORD-10422", JAMES, session)
    assert result["error"] == "lookup_limit_reached"
    assert "Help Centre" in result["message"]
    assert session.order_lookups == MAX_FAILED_LOOKUPS
    assert session.verified_email is None


def test_malformed_ids_do_not_use_up_attempts():
    session = Session()
    for _ in range(5):
        lookup("10422", JAMES, session)
    assert lookup("ORD-10422", JAMES, session)[0]["ok"] is True


def test_a_success_does_not_reset_the_failure_count():
    session = Session()
    lookup("ORD-99999", JAMES, session)
    lookup("ORD-10422", JAMES, session)
    assert session.failed_lookups == 1


def test_returned_results_are_copies_of_the_constants():
    result, _ = lookup("ORD-99999", JAMES)
    result["message"] = "changed"
    assert orders.NOT_FOUND["message"] != "changed"


# --- the real data file ------------------------------------------------------


def test_sample_questions_two_and_three_against_the_real_orders_file():
    real = load_orders()
    found = get_order_status("ORD-10422", JAMES, Session(), real)
    assert found["order"]["status"] == "Shipped"
    # A separate conversation: in James's, another email would be refused as other_customer.
    assert get_order_status("ORD-10421", "someone.else@example.com", Session(), real) == orders.NOT_FOUND


def test_james_lists_both_his_orders_in_the_real_orders_file():
    real = load_orders()
    session = Session()
    get_order_status("ORD-10422", JAMES, session, real)
    ids = [order["order_id"] for order in orders.list_my_orders(session, real)["orders"]]
    assert ids == ["ORD-10422", "ORD-10436"]


# --- story 6: one customer per conversation ------------------------------------


def verified_as_james():
    session = Session()
    assert lookup("ORD-10422", JAMES, session)[0]["ok"] is True
    return session


def test_verified_customer_can_check_another_of_their_orders():
    result, session = lookup("ORD-10436", JAMES, verified_as_james())
    assert result["ok"] is True and result["order"]["order_id"] == "ORD-10436"
    assert session.verified_email == JAMES


def test_same_email_on_another_customers_order_is_still_not_found():
    result, session = lookup("ORD-10421", JAMES, verified_as_james())
    assert result == orders.NOT_FOUND
    assert session.failed_lookups == 1


def test_switching_customer_is_refused_before_anything_is_read():
    session = verified_as_james()
    # Priya's own order ID and email: correct details, but not this conversation's customer.
    result, _ = lookup("ORD-10421", PRIYA, session)
    assert result == orders.OTHER_CUSTOMER
    assert session.verified_email == JAMES
    assert (session.order_lookups, session.failed_lookups) == (1, 0)  # only James's first lookup


def test_switch_refusal_is_identical_for_known_and_unknown_orders():
    known, _ = lookup("ORD-10421", PRIYA, verified_as_james())
    unknown, _ = lookup("ORD-99999", "anyone@example.com", verified_as_james())
    assert known == unknown == orders.OTHER_CUSTOMER


def test_verified_email_is_matched_after_normalising():
    result, _ = lookup("ORD-10436", " James.Okafor@Example.com ", verified_as_james())
    assert result["ok"] is True


def test_list_my_orders_returns_only_the_verified_customers_orders():
    session = verified_as_james()
    result = orders.list_my_orders(session, ORDERS)
    assert result["ok"] is True
    assert [order["order_id"] for order in result["orders"]] == ["ORD-10422", "ORD-10436"]
    assert result["orders"][1] == orders.minimal_view(ORDERS["ORD-10436"])
    text = repr(result)
    assert "@" not in text and "Lumen" not in text and "379" not in text  # no email, no other order, no price
    assert session.order_lookups == 2


def test_list_my_orders_before_verifying_reads_nothing():
    session = Session()
    assert orders.list_my_orders(session, ORDERS) == orders.NOT_VERIFIED
    assert (session.order_lookups, session.failed_lookups) == (0, 0)


def test_list_my_orders_after_a_failed_switch_still_lists_james():
    session = verified_as_james()
    lookup("ORD-10421", PRIYA, session)
    ids = [order["order_id"] for order in orders.list_my_orders(session, ORDERS)["orders"]]
    assert ids == ["ORD-10422", "ORD-10436"]


def test_list_my_orders_is_refused_once_locked():
    session = verified_as_james()
    for _ in range(MAX_FAILED_LOOKUPS):
        lookup("ORD-99999", JAMES, session)
    lookups_before = session.order_lookups
    assert orders.list_my_orders(session, ORDERS) == orders.LOOKUP_LIMIT_REACHED
    assert session.order_lookups == lookups_before
