import copy
import json
import shutil
from datetime import datetime, timedelta

import pytest

import main
import orders
import storage
from orders import (
    MANAGEABLE_ORDER_STATUSES,
    build_order_report,
    cancel_order,
    change_order_status,
    find_order_by_id,
    format_order_details,
)


FIXED_NOW = datetime(2026, 8, 15, 12, 0, 0)


def make_order(status="NEW", payment_method="CARD", created_at=FIXED_NOW):
    """Buduje niezależne zamówienie testowe, aby nie zmieniać pliku danych."""
    return {
        "id": "ORD-0100",
        "customer_id": "CUS-001",
        "created_at": created_at.isoformat(timespec="seconds"),
        "status": status,
        "payment_method": payment_method,
        "delivery_method": "COURIER",
        "items": [
            {"product_id": "PRD-001", "quantity": 1, "unit_price": 329.9},
            {"product_id": "PRD-017", "quantity": 2, "unit_price": 32.9},
        ],
        "total": 395.7,
    }


@pytest.fixture(autouse=True)
def fixed_current_time(monkeypatch):
    """Ustala bieżący czas, aby testy zależne od czasu były powtarzalne."""
    set_current_time(monkeypatch, FIXED_NOW)


def set_current_time(monkeypatch, current_datetime):
    monkeypatch.setattr(orders, "get_current_datetime", lambda: current_datetime)


@pytest.fixture
def data_copy(monkeypatch, tmp_path):
    """Kieruje odczyt i zapis do kopii katalogu data w katalogu tymczasowym."""
    shutil.copytree(storage.DATA_DIRECTORY, tmp_path, dirs_exist_ok=True)
    monkeypatch.setattr(storage, "DATA_DIRECTORY", tmp_path)
    return tmp_path


def save_test_order(data_directory, order):
    """Zapisuje w kopii danych jedno zamówienie o znanym wieku."""
    (data_directory / "orders.json").write_text(json.dumps([order]), encoding="utf-8")


def read_saved_orders(data_directory):
    with (data_directory / "orders.json").open(encoding="utf-8") as file:
        return json.load(file)


def answer_inputs(monkeypatch, *answers):
    """Podstawia kolejne odpowiedzi użytkownika i zapamiętuje zadane pytania."""
    remaining = iter(answers)
    prompts = []

    def fake_input(prompt=""):
        prompts.append(prompt)
        return next(remaining)

    monkeypatch.setattr("builtins.input", fake_input)
    return prompts


# AC1 - zamówienie NEW bez limitu czasu


@pytest.mark.parametrize("payment_method", ["CARD", "TRANSFER", "CASH_ON_DELIVERY"])
@pytest.mark.parametrize("order_age", [timedelta(0), timedelta(days=90)])
def test_cancels_new_order_regardless_of_age(payment_method, order_age):
    order = make_order("NEW", payment_method, FIXED_NOW - order_age)

    cancel_order(order)

    assert order["status"] == "CANCELLED"


# AC2, AC3, AC4 - limity czasu: PAID 30 minut, PROCESSING 15 minut


@pytest.mark.parametrize("status, limit_minutes", [("PAID", 30), ("PROCESSING", 15)])
@pytest.mark.parametrize("seconds_from_limit", [-1, 0])
def test_cancels_order_within_time_limit(status, limit_minutes, seconds_from_limit):
    order_age = timedelta(minutes=limit_minutes, seconds=seconds_from_limit)
    order = make_order(status, "CARD", FIXED_NOW - order_age)

    cancel_order(order)

    assert order["status"] == "CANCELLED"


@pytest.mark.parametrize("status, limit_minutes", [("PAID", 30), ("PROCESSING", 15)])
@pytest.mark.parametrize("seconds_over_limit", [1, 86400])
def test_rejects_order_after_time_limit(status, limit_minutes, seconds_over_limit):
    order_age = timedelta(minutes=limit_minutes, seconds=seconds_over_limit)
    order = make_order(status, "TRANSFER", FIXED_NOW - order_age)
    original = copy.deepcopy(order)

    with pytest.raises(ValueError, match=f"więcej niż {limit_minutes} minut"):
        cancel_order(order)

    assert order == original


def test_time_limit_ignores_fractions_of_second(monkeypatch):
    order = make_order("PROCESSING", "CARD", FIXED_NOW - timedelta(minutes=15))
    set_current_time(monkeypatch, FIXED_NOW.replace(microsecond=999999))

    cancel_order(order)

    assert order["status"] == "CANCELLED"


# AC5, AC6, AC7 - statusy, dla których anulowanie jest zabronione


@pytest.mark.parametrize(
    "status, expected_message",
    [
        ("SHIPPED", "przekazano do procesu dostawy"),
        ("DELIVERED", "niedozwolone dla zamówienia dostarczonego"),
        ("CANCELLED", "już anulowane"),
        ("ON_HOLD", "niedozwolone dla statusu ON_HOLD"),
    ],
)
def test_rejects_forbidden_status_and_keeps_order_unchanged(status, expected_message):
    order = make_order(status, "TRANSFER")
    original = copy.deepcopy(order)

    with pytest.raises(ValueError, match=expected_message):
        cancel_order(order)

    assert order == original


@pytest.mark.parametrize("status", ["PAID", "PROCESSING"])
@pytest.mark.parametrize(
    "created_at, expected_message",
    [
        ("brak-daty", "niepoprawną datę"),
        (None, "niepoprawną datę"),
        ("2026-08-15T12:00:01", "późniejsza niż bieżący czas"),
    ],
)
def test_rejects_order_when_time_limit_cannot_be_verified(status, created_at, expected_message):
    order = make_order(status)
    order["created_at"] = created_at
    original = copy.deepcopy(order)

    with pytest.raises(ValueError, match=expected_message):
        cancel_order(order)

    assert order == original


# AC8 - informacja o ręcznym zwrocie środków zapisana w zamówieniu


@pytest.mark.parametrize("status", ["PAID", "PROCESSING"])
@pytest.mark.parametrize("payment_method", ["CARD", "TRANSFER"])
def test_saves_manual_refund_information_for_prepaid_order(status, payment_method):
    order = make_order(status, payment_method)

    cancel_order(order)

    assert order["manual_refund_required"] is True


@pytest.mark.parametrize(
    "status, payment_method",
    [
        ("NEW", "TRANSFER"),
        ("NEW", "CARD"),
        ("NEW", "CASH_ON_DELIVERY"),
        ("PAID", "CASH_ON_DELIVERY"),
        ("PROCESSING", "CASH_ON_DELIVERY"),
    ],
)
def test_does_not_add_refund_information_in_other_cases(status, payment_method):
    order = make_order(status, payment_method)

    cancel_order(order)

    assert "manual_refund_required" not in order


@pytest.mark.parametrize(
    "payment_method, is_refund_visible",
    [("CARD", True), ("TRANSFER", True), ("CASH_ON_DELIVERY", False)],
)
def test_order_details_show_required_manual_refund(payment_method, is_refund_visible):
    customer = {
        "id": "CUS-001",
        "first_name": "Anna",
        "last_name": "Nowak",
        "email": "anna@example.com",
    }
    order = make_order("PAID", payment_method)

    cancel_order(order)
    details = format_order_details(order, customer, [])

    assert ("Wymagany ręczny zwrot środków: TAK" in details) is is_refund_visible


# AC9 - zachowanie danych historycznych


def test_cancellation_keeps_all_other_order_data():
    order = make_order("PAID", "TRANSFER")
    original = copy.deepcopy(order)

    cancel_order(order)

    assert order == {**original, "status": "CANCELLED", "manual_refund_required": True}


# AC8 - AC13 - przebieg operacji z menu i zapis danych


def test_menu_cancels_order_and_saves_it(monkeypatch, capsys, data_copy):
    answer_inputs(monkeypatch, "ord-0001", "t")
    orders_before = read_saved_orders(data_copy)

    main.handle_order_cancellation()

    orders_after = read_saved_orders(data_copy)
    cancelled = find_order_by_id(orders_after, "ORD-0001")
    assert cancelled["status"] == "CANCELLED"
    assert len(orders_after) == len(orders_before)
    assert [order for order in orders_after if order["id"] != "ORD-0001"] == [
        order for order in orders_before if order["id"] != "ORD-0001"
    ]
    assert "zostało anulowane" in capsys.readouterr().out


@pytest.mark.parametrize("payment_method", ["CARD", "TRANSFER"])
def test_menu_shows_and_saves_manual_refund_information(
    monkeypatch, capsys, data_copy, payment_method
):
    save_test_order(data_copy, make_order("PAID", payment_method))
    answer_inputs(monkeypatch, "ORD-0100", "T")

    main.handle_order_cancellation()

    saved_order = read_saved_orders(data_copy)[0]
    assert saved_order["status"] == "CANCELLED"
    assert saved_order["manual_refund_required"] is True
    assert f"ręczny zwrot środków (płatność {payment_method})" in capsys.readouterr().out


def test_menu_hides_refund_information_for_cash_on_delivery(monkeypatch, capsys, data_copy):
    save_test_order(data_copy, make_order("PROCESSING", "CASH_ON_DELIVERY"))
    answer_inputs(monkeypatch, "ORD-0100", "T")

    main.handle_order_cancellation()

    output = capsys.readouterr().out
    assert "zostało anulowane" in output
    assert "zwrot" not in output


@pytest.mark.parametrize("answer", ["N", "", "tak"])
def test_menu_does_not_change_data_without_confirmation(monkeypatch, capsys, data_copy, answer):
    answer_inputs(monkeypatch, "ORD-0001", answer)
    orders_before = read_saved_orders(data_copy)

    main.handle_order_cancellation()

    assert read_saved_orders(data_copy) == orders_before
    assert "Anulowanie przerwane" in capsys.readouterr().out


@pytest.mark.parametrize(
    "order_id, expected_message",
    [
        ("ORD-0004", "przekazano do procesu dostawy"),
        ("ORD-0005", "niedozwolone dla zamówienia dostarczonego"),
        ("ORD-0006", "już anulowane"),
        ("ORD-0002", "więcej niż 30 minut"),
        ("ORD-0038", "więcej niż 15 minut"),
    ],
)
def test_menu_rejects_order_without_asking_for_confirmation(
    monkeypatch, capsys, data_copy, order_id, expected_message
):
    prompts = answer_inputs(monkeypatch, order_id)
    orders_before = read_saved_orders(data_copy)

    main.handle_order_cancellation()

    assert read_saved_orders(data_copy) == orders_before
    assert len(prompts) == 1
    assert expected_message in capsys.readouterr().out


def test_menu_rechecks_time_limit_after_confirmation(
    monkeypatch, capsys, data_copy
):
    order = make_order("PROCESSING", "TRANSFER", FIXED_NOW - timedelta(minutes=15))
    save_test_order(data_copy, order)

    def confirm_after_limit(prompt=""):
        if "ID" in prompt:
            return "ORD-0100"
        set_current_time(monkeypatch, FIXED_NOW + timedelta(seconds=1))
        return "T"

    monkeypatch.setattr("builtins.input", confirm_after_limit)

    main.handle_order_cancellation()

    assert read_saved_orders(data_copy) == [order]
    assert "więcej niż 15 minut" in capsys.readouterr().out


@pytest.mark.parametrize("order_id", ["42", "ORD-1", "", "CUS-001"])
def test_menu_rejects_invalid_identifier(monkeypatch, capsys, data_copy, order_id):
    answer_inputs(monkeypatch, order_id)
    orders_before = read_saved_orders(data_copy)

    main.handle_order_cancellation()

    assert read_saved_orders(data_copy) == orders_before
    assert "format ORD-0001" in capsys.readouterr().out


def test_menu_reports_missing_order(monkeypatch, capsys, data_copy):
    answer_inputs(monkeypatch, "ord-9999")
    orders_before = read_saved_orders(data_copy)

    main.handle_order_cancellation()

    assert read_saved_orders(data_copy) == orders_before
    assert "Nie znaleziono zamówienia o ID ORD-9999" in capsys.readouterr().out


# AC14, AC15 - regresja istniejących funkcji


def test_standard_status_change_does_not_offer_cancelled():
    assert "CANCELLED" not in MANAGEABLE_ORDER_STATUSES

    with pytest.raises(ValueError):
        change_order_status(make_order("NEW"), "CANCELLED")


def test_standard_status_change_still_works_for_active_order():
    order = make_order("DELIVERED")

    change_order_status(order, "NEW")

    assert order["status"] == "NEW"


def test_cancelled_order_cannot_be_reactivated_by_status_change():
    order = make_order("NEW")
    cancel_order(order)

    with pytest.raises(ValueError):
        change_order_status(order, "NEW")

    assert order["status"] == "CANCELLED"


def test_report_includes_cancelled_order():
    active = make_order("NEW")
    cancelled = make_order("PAID")
    cancelled["id"] = "ORD-0101"
    cancel_order(cancelled)

    report = build_order_report([active, cancelled])

    assert report["order_count"] == 2
    assert report["status_counts"]["CANCELLED"] == 1
    assert report["status_values"]["CANCELLED"] == 395.7


def test_cancelled_order_is_still_found_after_save(monkeypatch, data_copy):
    answer_inputs(monkeypatch, "ORD-0001", "T")

    main.handle_order_cancellation()

    order = find_order_by_id(orders.load_orders(), "ORD-0001")
    assert order is not None
    assert order["created_at"] == "2026-05-02T09:15:00"
    assert order["total"] == 395.7
