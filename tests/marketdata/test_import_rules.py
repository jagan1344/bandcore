"""Unit tests for the manual-import rules and parser (no database).

Section letters refer to investigations/fbil-2026-12-05/TEST_MATRIX.md. All inputs are synthetic."""

from __future__ import annotations

import io
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from bondcore.config import Settings
from bondcore.marketdata import import_rules as ir
from bondcore.marketdata.files import FileRejected, ParseOptions, parse_file

TODAY = date(2026, 12, 5)
HDR = "date,instrument,observation_type,value,unit"
PRICE_UNIT = "INR per 100 face (clean)"


def obs(*rows: str, header: str = HDR, percent: bool = True, fmt: str = "auto", provider: str = "MANUAL",
        settings=None, today: date = TODAY):
    text = header + "\n" + "\n".join(rows) + "\n"
    return parse_file(text.encode(), "t.csv", "observations", percent,
                      ParseOptions(provider_code=provider, date_format=fmt, today=today, settings=settings))


def price(value: str, unit: str = PRICE_UNIT, d: str = "2026-11-27", inst: str = "7.10% TEST 2034", typ: str = "CLEAN_PRICE"):
    return f"{d},{inst},{typ},{value},{unit}"


def yld(value: str, unit: str = "percent s.a.", d: str = "2026-11-27", inst: str = "7.10% TEST 2034"):
    return f"{d},{inst},CLOSE_YIELD,{value},{unit}"


def codes(rep, i: int = 0, severity: str | None = None) -> list[str]:
    return [x.code for x in rep.rows[i].issues if severity is None or x.severity == severity]


def make_xlsx(rows: list[list], sheets: tuple[str, ...] = ("Sheet1",), number_formats: dict | None = None) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = sheets[0]
    for r in rows:
        ws.append(r)
    for (r, c), fmt in (number_formats or {}).items():
        ws.cell(row=r, column=c).number_format = fmt
    for name in sheets[1:]:
        wb.create_sheet(name)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# --------------------------------------------------------------------------- A. numbers
class TestNumbers:
    @pytest.mark.parametrize("cell,stored", [("99.1234", "99.123400000000"), (" 99.1234 ", "99.123400000000"),
                                             ("9.95E1", "99.500000000000"), ("+99.5", "99.500000000000")])
    def test_a1_a2_a3_a26_prices(self, cell, stored):
        rep = obs(price(cell))
        assert rep.rows_valid == 1 and codes(rep) == []
        assert str(rep.records[0]["value"]) == stored
        assert rep.records[0]["original_value"] == cell.strip()

    def test_a4_exponent_percent_yield(self):
        rep = obs(yld("7.15e0"))
        assert rep.records[0]["value"] == Decimal("0.0715") and codes(rep) == []

    def test_a5_exponent_decimal_yield_warns_band(self):
        rep = obs(yld("1E-3", unit="decimal"), percent=False)
        assert rep.records[0]["value"] == Decimal("0.001") and codes(rep) == ["yield_band"]

    @pytest.mark.parametrize("cell,value", [('"1,234,567.5"', "1234567.5"), ('"12,34,567.5"', "1234567.5")])
    def test_a6_a7_grouping(self, cell, value):
        rep = obs(f"2026-11-27,7.10% TEST 2034,TRADED_AMOUNT,{cell},INR crore")
        assert rep.rows_valid == 1 and rep.records[0]["value"] == Decimal(value)

    @pytest.mark.parametrize("cell", ['"1,02.5"', '"99,5"', '"12,34"'])
    def test_a8_a9_ambiguous_grouping(self, cell):
        rep = obs(price(cell))
        assert rep.rows_valid == 0 and codes(rep) == ["ambiguous_grouping"]

    @pytest.mark.parametrize("cell", ["NaN", "nan", "sNaN", "Infinity", "-inf", "INF"])
    def test_a10_a11_not_finite(self, cell):
        rep = obs(price(cell))
        assert codes(rep) == ["not_finite"]

    @pytest.mark.parametrize("cell,code", [("1E+400", "column_capacity"), ("10000000000000000", "column_capacity")])
    def test_a12_a14_capacity(self, cell, code):
        rep = obs(f"2026-11-27,X,TRADED_AMOUNT,{cell},INR")
        assert codes(rep) == [code]

    def test_a13_largest_value(self):
        rep = obs("2026-11-27,X,TRADED_AMOUNT,9999999999999999.999999999999,INR")
        assert rep.rows_valid == 1 and rep.records[0]["value"] == Decimal("9999999999999999.999999999999")

    @pytest.mark.parametrize("cell", ["abc", "12a", "--5"])
    def test_a15_not_a_number(self, cell):
        assert codes(obs(price(cell))) == ["not_a_number"]

    @pytest.mark.parametrize("cell", ["", "   "])
    def test_a16_blank(self, cell):
        rep = obs(price(cell))
        assert codes(rep) == ["value_missing"] and "value missing" in rep.errors[0]

    def test_a17_a19_scale_rounding(self):
        rep = obs(price("99.1234567890123"), price("99.12345678901234567", d="2026-11-26"))
        assert rep.records[0]["value"] == Decimal("99.123456789012")
        assert rep.records[1]["value"] == Decimal("99.123456789012")
        assert codes(rep, 0) == ["rounded_to_column_scale"] and codes(rep, 1) == ["rounded_to_column_scale"]
        assert rep.records[0]["original_value"] == "99.1234567890123"

    def test_a18_percent_divided_exactly_then_rounded(self):
        rep = obs(yld("7.123456789012345"))
        assert rep.records[0]["value"] == Decimal("0.071234567890")
        assert "rounded_to_column_scale" in codes(rep)

    def test_a20_original_too_long(self):
        cell = "1" + "0" * 9 + "." + "1" * 110  # 121 characters, numeric
        assert len(cell) == 121
        rep = obs(price(cell))
        assert codes(rep) == ["original_too_long"]

    def test_a21_a22_percent_sign(self):
        assert obs(yld("7.12%")).records[0]["value"] == Decimal("0.0712")
        assert codes(obs(yld("7.12%", unit="decimal"), percent=False)) == ["unit_conflict"]
        assert codes(obs(price("99.5%"))) == ["unit_conflict"]

    def test_a23_xlsx_float_info(self):
        content = make_xlsx([HDR.split(","), ["2026-11-27", "7.10% TEST 2034", "CLEAN_PRICE", 99.12345678, PRICE_UNIT]])
        rep = parse_file(content, "t.xlsx", "observations", True, ParseOptions(today=TODAY))
        assert rep.records[0]["value"] == Decimal("99.12345678")
        assert [i.code for i in rep.file_issues] == ["xlsx_binary_float"]

    def test_a24_float_inf(self):
        assert ir.parse_decimal  # direct check: openpyxl does not write inf, so the reader is tested on the value
        with pytest.raises(ir.RuleError) as e:
            ir.parse_decimal(float("inf"))
        assert e.value.code == "not_finite"
        with pytest.raises(ir.RuleError):
            ir.parse_decimal(float("nan"))

    def test_a25_negative_zero(self):
        rep = obs(yld("-0"))
        assert rep.records[0]["value"] == 0 and codes(rep) == ["yield_band"]


# --------------------------------------------------------------------------- B. price rules without the bond master
class TestPriceRules:
    @pytest.mark.parametrize("cell", ["0", "-5"])
    def test_b2_b3_not_positive(self, cell):
        assert codes(obs(price(cell))) == ["price_not_positive"]

    def test_b13_clean_above_dirty(self):
        rep = obs(price("101.0"), price("100.2", unit="INR per 100 face (dirty)", typ="DIRTY_PRICE"))
        assert rep.rows_valid == 2
        assert codes(rep, 0) == ["clean_above_dirty"] and codes(rep, 1) == ["clean_above_dirty"]

    def test_b14_unit_basis(self):
        assert codes(obs(price("99.5", unit="percent"))) == ["unit_basis_missing"]

    def test_b15_accrued(self):
        rep = obs(price("-0.01", typ="ACCRUED_INTEREST", unit="INR per 100 face"), price("0", typ="ACCRUED_INTEREST", unit="INR per 100 face", d="2026-11-26"))
        assert codes(rep, 0) == ["accrued_negative"] and codes(rep, 1) == []

    def test_amount_and_count(self):
        rep = obs("2026-11-27,X,TRADED_AMOUNT,-1,INR crore", "2026-11-27,X,TRADE_COUNT,2.5,trades", "2026-11-27,X,TRADE_COUNT,3,trades")
        assert codes(rep, 0) == ["amount_negative"] and codes(rep, 1) == ["count_invalid"] and codes(rep, 2) == []

    def test_price_bands_are_settings(self):
        s = Settings.model_construct()
        assert ir.price_band_issue(Decimal("49.99"), "FIXED", s) and not ir.price_band_issue(Decimal(50), "FIXED", s)
        assert not ir.price_band_issue(Decimal(150), "FIXED", s) and ir.price_band_issue(Decimal("150.01"), "FIXED", s)
        assert ir.price_band_issue(Decimal("79.99"), "TBILL", s) and not ir.price_band_issue(Decimal("4.2"), "ZERO", s)
        assert ir.price_band_issue(Decimal(5000), "OTHER", s) is None
        s2 = Settings.model_construct(import_warn_price_bands={"FIXED": {"min": Decimal(90), "max": Decimal(110)}})
        assert ir.price_band_issue(Decimal(89), "FIXED", s2)


# --------------------------------------------------------------------------- C. yields and rates
class TestYields:
    def test_c1_ok(self):
        assert obs(yld("7.1532")).records[0]["value"] == Decimal("0.071532")

    def test_c6_no_upper_bound(self):
        rep = obs(yld("750"))
        assert rep.rows_valid == 1 and codes(rep) == ["yield_band"]
        assert "750" in rep.rows[0].issues[0].message and "15%" in rep.rows[0].issues[0].message

    def test_c7_c8_units_heuristic(self):
        assert codes(obs(yld("0.0712"))) == ["looks_like_decimal_yield", "yield_band"]
        assert codes(obs(yld("7.12", unit="decimal"), percent=False)) == ["looks_like_percent", "yield_band"]

    @pytest.mark.parametrize("cell,warn", [("2.00", False), ("1.99", True), ("15.00", False), ("15.01", True)])
    def test_c9_band_edges(self, cell, warn):
        assert (codes(obs(yld(cell))) == ["yield_band"]) is warn

    def test_c10_configured_band(self):
        s = Settings.model_construct(import_warn_yield_min=Decimal("0.01"))
        assert codes(obs(yld("1.99"), settings=s)) == []
        assert ir.thresholds_snapshot(s, "MANUAL")["warn_yield_min"] == "0.01"

    def test_c11_invalid_setting_stops_startup(self, monkeypatch):
        monkeypatch.setenv("BONDCORE_DATABASE_URL", "sqlite://")
        monkeypatch.setenv("BONDCORE_IMPORT_WARN_YIELD_MIN", "abc")
        with pytest.raises(ValidationError) as e:
            Settings(_env_file=None)
        assert "import_warn_yield_min" in str(e.value)
        monkeypatch.setenv("BONDCORE_IMPORT_WARN_YIELD_MIN", "0.2")
        with pytest.raises(ValidationError, match="must be a number below"):
            Settings(_env_file=None)
        monkeypatch.delenv("BONDCORE_IMPORT_WARN_YIELD_MIN")
        monkeypatch.setenv("BONDCORE_IMPORT_WARN_PRICE_BANDS", '{"FIXED": {"min": 150, "max": 50}}')
        with pytest.raises(ValidationError, match="must be below max"):
            Settings(_env_file=None)
        monkeypatch.setenv("BONDCORE_IMPORT_WARN_PRICE_BANDS", '{"FIXED": {"min": 40, "max": 160}}')
        monkeypatch.setenv("BONDCORE_IMPORT_MIN_DATE_BY_PROVIDER", '{"RBI": "2000-01-01"}')
        with pytest.raises(ValidationError, match="unknown provider"):
            Settings(_env_file=None)
        monkeypatch.setenv("BONDCORE_IMPORT_MIN_DATE_BY_PROVIDER", '{"FBIL": "2018-03-31"}')
        s = Settings(_env_file=None)
        assert s.import_warn_price_bands["FIXED"]["max"] == Decimal(160)

    def _curve(self, text: str, layout: str, compounding: int = 0):
        return parse_file(text.encode(), "c.csv", layout, True, ParseOptions(today=TODAY, compounding=compounding))

    def test_c12_c13_tenor(self):
        rep = self._curve("curve_date,tenor_years,rate\n2026-11-27,0,7.2\n2026-11-27,60,7.2\n", "curve_points")
        assert codes(rep, 0) == ["tenor_not_positive"] and codes(rep, 1) == []

    def test_curve_rate_domain(self):
        rep = self._curve("curve_date,tenor_years,rate\n2026-11-27,1,-200\n2026-11-27,2,-150\n", "curve_points", compounding=2)
        assert codes(rep, 0) == ["yield_domain"] and codes(rep, 1) == ["yield_band"]

    def test_c14_c15_c16_nss(self):
        hdr = "date,beta0,beta1,beta2,beta3,tau1,tau2\n"
        rep = self._curve(hdr + "2026-11-27,7.35,-350,1,1,0,2\n2026-11-26,7.35,-1.8,1,1,-1,2\n2026-11-25,7.35,-350,4.6,2.9,20,2.1\n", "nss_params")
        assert codes(rep, 0) == ["tau_not_positive"] and codes(rep, 1) == ["tau_not_positive"]
        assert codes(rep, 2) == [] and abs(rep.rows[2].data["beta0"] - 0.0735) < 1e-15

    def test_yield_domain_rule(self):
        # the domain check itself (y > -f) needs the bond's frequency and runs in the import service;
        # see tests/integration/test_import_route.py (C2-C5)
        assert ir.frequency_from_unit("percent s.a.") == 2 and ir.frequency_from_unit("percent") is None


# --------------------------------------------------------------------------- D. dates
class TestDates:
    def test_d1_d2_auto_accepts(self):
        rep = obs(price("99.5", d="2026-11-27"), price("99.5", d="27-Nov-2026"), price("99.5", d="27 nov 2026"),
                  price("99.5", d="27-NOV-2026"))
        assert rep.rows_valid == 4 and {r["date"] for r in rep.records} == {date(2026, 11, 27)}

    @pytest.mark.parametrize("cell", ["27-11-2026", "05-12-2026", "11/27/2026", "27.11.2026"])
    def test_d3_d4_d5_auto_refuses_numeric(self, cell):
        assert codes(obs(price("99.5", d=cell))) == ["ambiguous_date_needs_format"]

    def test_d6_d7_d8_explicit(self):
        assert obs(price("99.5", d="05-12-2026"), fmt="DD-MM-YYYY").records[0]["date"] == date(2026, 12, 5)
        rep = obs(price("99.5", d="2026-11-27"), fmt="DD-MM-YYYY")
        assert codes(rep) == ["date_format_mismatch"] and "DD-MM-YYYY" in rep.errors[0]
        assert codes(obs(price("99.5", d="27-11-2026"), fmt="DD/MM/YYYY")) == ["date_format_mismatch"]
        assert obs(price("99.5", d="27/11/2026"), fmt="DD/MM/YYYY").rows_valid == 1
        assert obs(price("99.5", d="27-Nov-2026"), fmt="DD-Mon-YYYY").rows_valid == 1

    @pytest.mark.parametrize("fmt,cell", [("DD-MM-YYYY", "31-02-2026"), ("auto", "27-11-26"), ("DD-MM-YYYY", "27-11-26"),
                                          ("auto", "2026-11-27 x"), ("auto", "2026-02-30"), ("auto", "31-Foo-2026")])
    def test_d9_d10_d11_invalid(self, fmt, cell):
        assert codes(obs(price("99.5", d=cell), fmt=fmt)) == ["invalid_date"]

    def test_d12_d13_d14_xlsx_cells(self):
        rows = [HDR.split(","),
                [datetime(2026, 11, 27), "A", "CLEAN_PRICE", 99.5, PRICE_UNIT],
                [datetime(2026, 11, 27, 14, 30), "B", "CLEAN_PRICE", 99.5, PRICE_UNIT],
                [46353, "C", "CLEAN_PRICE", 99.5, PRICE_UNIT]]
        rep = parse_file(make_xlsx(rows), "t.xlsx", "observations", True, ParseOptions(today=TODAY))
        assert codes(rep, 0) == [] and rep.rows[0].data["date"] == date(2026, 11, 27)
        assert codes(rep, 1) == ["date_has_time"] and codes(rep, 2) == ["excel_serial_not_date"]

    def test_d15_future(self):
        rep = obs(price("99.5", d="2026-12-05"), price("99.5", d="2026-12-06"))
        assert codes(rep, 0) == [] and codes(rep, 1) == ["future_date"]

    def test_d16_today_is_india_date(self, monkeypatch):
        monkeypatch.setattr(ir, "clock", lambda: datetime(2026, 12, 5, 18, 29, tzinfo=timezone.utc))
        assert ir.today_ist() == date(2026, 12, 5)
        monkeypatch.setattr(ir, "clock", lambda: datetime(2026, 12, 5, 18, 31, tzinfo=timezone.utc))
        assert ir.today_ist() == date(2026, 12, 6)
        rep = parse_file(f"{HDR}\n{price('99.5', d='2026-12-06')}\n".encode(), "t.csv", "observations", True)
        assert rep.rows_valid == 1  # no 'today' passed: the IST date is used, although UTC is still 2026-12-05

    def test_d17_d18_d19_floors(self):
        rep = obs(price("99.5", d="1992-01-01"), price("99.5", d="1991-12-31"))
        assert codes(rep, 0) == [] and codes(rep, 1) == ["before_min_date"]
        assert "BONDCORE_IMPORT_MIN_DATE" in rep.errors[0]
        rep = obs(price("99.5", d="2018-03-31"), price("99.5", d="2018-03-30"), provider="FBIL")
        assert codes(rep, 0) == [] and codes(rep, 1) == ["before_min_date"]
        assert "BONDCORE_IMPORT_MIN_DATE_BY_PROVIDER[FBIL]" in rep.errors[0]
        s = Settings.model_construct(import_min_date=date(1980, 1, 1))
        assert obs(price("99.5", d="1985-06-30"), settings=s).rows_valid == 1
        assert ir.thresholds_snapshot(s, "MANUAL")["min_date"] == "1980-01-01"

    def test_d22_d23_settlement(self):
        h = HDR + ",settlement_date"
        rep = obs(price("99.5") + ",2026-11-27", price("99.5", d="2026-11-26") + ",2026-11-25",
                  price("99.5", d="2026-11-20") + ",2026-11-27", price("99.5", d="2026-11-19") + ",2026-11-27", header=h)
        assert codes(rep, 0) == [] and codes(rep, 1) == ["settlement_before_date"]
        assert codes(rep, 2) == [] and codes(rep, 3) == ["settlement_far"]

    def test_d24_blank_date(self):
        rep = obs(price("99.5", d=""))
        assert codes(rep) == ["date_missing"]


# --------------------------------------------------------------------------- E/F. currency and identity (pure part)
class TestIdentity:
    def test_isin_check_digit(self):
        assert ir.isin_valid("US0378331005") and not ir.isin_valid("US0378331006")
        zz = "ZZ000000001" + ir.isin_check_digit("ZZ000000001")
        assert ir.isin_valid(zz)

    def test_e7_currency_format(self):
        h = HDR + ",currency"
        rep = obs(price("99.5") + ",inr", price("99.5", d="2026-11-26") + ",RUPEE", price("99.5", d="2026-11-25") + ",USD", header=h)
        assert codes(rep, 0) == ["invalid_currency"] and codes(rep, 1) == ["invalid_currency"]
        assert rep.rows[2].data["currency"] == "USD"

    def test_e9_currency_on_yield_ignored(self):
        rep = obs(yld("7.1") + ",INR", header=HDR + ",currency")
        assert rep.rows_valid == 1 and rep.records[0]["currency"] is None and codes(rep) == ["currency_not_applicable"]

    def test_f5_f7_f12_bad_check_digit(self):
        bad = "ZZ000000001" + str((int(ir.isin_check_digit("ZZ000000001")) + 1) % 10)
        assert codes(obs(price("99.5", inst=bad))) == ["isin_check_digit"]
        rep = obs(f"2026-11-27,6.79% TEST 2031,{bad},CLEAN_PRICE,99.5,{PRICE_UNIT}",
                  header="date,instrument,isin,observation_type,value,unit")
        assert codes(rep) == ["isin_check_digit"]
        assert codes(obs(price("99.5", inst="ABCDEFGHIJK1"))) == ["isin_check_digit"]

    def test_f6_f8_f10_isin_column(self):
        good = "ZZ000000002" + ir.isin_check_digit("ZZ000000002")
        h = "date,instrument,isin,observation_type,value,unit"
        rep = obs(f"2026-11-27,6.79% TEST 2031,{good},CLEAN_PRICE,99.5,{PRICE_UNIT}",
                  f"2026-11-26,6.79% TEST 2031,,CLEAN_PRICE,99.5,{PRICE_UNIT}", header=h)
        assert rep.rows_valid == 2
        assert rep.records[0]["isin"] == good and rep.records[0]["instrument"] == "6.79% TEST 2031"
        assert rep.records[1]["isin"] is None
        rep = obs(f"2026-11-27,{good},CLEAN_PRICE,99.5,{PRICE_UNIT}", header="date,isin,observation_type,value,unit")
        assert rep.rows_valid == 1 and rep.records[0]["instrument"] == good and rep.records[0]["isin"] == good

    def test_f11_tbill_name_is_not_isin(self):
        rep = obs(price("98.5", inst="T-Bill 2027-03-04"))
        assert rep.rows_valid == 1 and rep.records[0]["isin"] is None

    def test_f13_too_long(self):
        assert codes(obs(price("99.5", inst="X" * 121))) == ["too_long"]
        assert codes(obs(price("99.5", inst="X" * 120))) == []

    def test_name_key(self):
        assert ir.normalise_name("  6.79%   test 2031 ") == ir.normalise_name("6.79% TEST 2031")


# --------------------------------------------------------------------------- G. types, units, header
class TestTypesAndHeader:
    def test_g1_g2_g3_types(self):
        assert obs(yld("7.1").replace("CLOSE_YIELD", "close_yield")).records[0]["observation_type"] == "CLOSE_YIELD"
        rep = obs(price("99.5", typ="anything at all"), price("99.5", typ="PRICE", d="2026-11-26"))
        assert codes(rep, 0) == ["unknown_observation_type"] and "CLOSE_PRICE" in rep.errors[0]
        assert codes(rep, 1) == ["unknown_observation_type"]
        assert codes(obs(price("99.5", typ="AUCTION_CUTOFF_PRICE"))) == ["reserved_observation_type"]
        assert codes(obs(price("7.1", typ="auction_cutoff_yield"))) == ["reserved_observation_type"]

    def test_g4_g5_units(self):
        assert codes(obs(yld("7.1", unit="INR per 100 face"))) == ["unit_family_mismatch"]
        assert codes(obs(price("99.5", unit="INR per 100 " + "x" * 28))) == []  # 40 characters
        assert codes(obs(price("99.5", unit="INR per 100 " + "x" * 29))) == ["too_long"]

    def _reject(self, text: str | bytes, name: str = "t.csv", layout: str = "observations") -> FileRejected:
        content = text.encode() if isinstance(text, str) else text
        with pytest.raises(FileRejected) as e:
            parse_file(content, name, layout, True, ParseOptions(today=TODAY))
        return e.value

    def test_g8_missing_unit(self):
        e = self._reject("date,instrument,observation_type,value\n2026-11-27,X,CLEAN_PRICE,99.5\n")
        assert e.code == "missing_columns" and e.details["missing"] == ["unit"]
        assert "value" in e.details["found"] and "unit" in e.details["expected"]

    def test_g9_wide_hint(self):
        e = self._reject("ISIN,Security,Maturity,Price,YTM\nX,Y,2030-01-01,99,7\n")
        assert e.code == "missing_columns" and "wide format" in e.details["hint"]

    def test_g10_delimiter_hint(self):
        e = self._reject("date;instrument;observation_type;value;unit\n2026-11-27;X;CLEAN_PRICE;99.5;INR per 100\n")
        assert e.code == "missing_columns" and "comma" in e.details["hint"]

    def test_g11_g12_g13(self):
        assert self._reject("date,instrument,observation_type,Value,value,unit\n2026-11-27,X,CLEAN_PRICE,1,2,u\n").code == "duplicate_columns"
        assert self._reject("date,instrument,observation_type,value,unit,\n2026-11-27,X,CLEAN_PRICE,1,u per 100,oops\n").code == "blank_header"
        assert self._reject(HDR + "\n").code == "empty_file"
        assert self._reject(HDR + "\n,,,,\n").code == "empty_file"
        assert self._reject(b"").code == "empty_file"

    def test_trailing_blank_header_without_data_is_fine(self):
        rep = obs(price("99.5") + ",", header=HDR + ",")
        assert rep.rows_valid == 1

    def test_g14_unknown_column(self):
        rep = obs(price("99.5") + ",hello", header=HDR + ",comment")
        assert rep.rows_valid == 1 and [i.code for i in rep.file_issues] == ["unknown_columns"]
        assert "comment" in rep.file_issues[0].message

    def test_g15_too_many_cells(self):
        rep = obs(price("99.5") + ",extra")
        assert codes(rep) == ["too_many_cells"]

    def test_g16_two_sheets(self):
        content = make_xlsx([HDR.split(","), ["2026-11-27", "X", "CLEAN_PRICE", "99.5", PRICE_UNIT]], sheets=("Data", "Notes"))
        rep = parse_file(content, "t.xlsx", "observations", True, ParseOptions(today=TODAY))
        assert rep.sheet == "Data" and rep.other_sheets == ["Notes"]
        assert [i.code for i in rep.file_issues] == ["other_sheets_ignored"]

    def test_g17_invalid_files(self):
        assert self._reject("date,x\n2026-11-27,–\n".encode("cp1252"), "t.csv").code == "invalid_file"
        assert self._reject(b"x", "a.xls").code == "invalid_file"
        assert self._reject(b"x", "a.pdf").code == "invalid_file"
        assert self._reject(b"{}", "a.json").code == "invalid_file"
        assert self._reject(b"not a zip", "a.xlsx").code == "invalid_file"

    def test_g18_bom(self):
        rep = parse_file(("﻿" + HDR + "\n" + price("99.5") + "\n").encode(), "t.csv", "observations", True,
                         ParseOptions(today=TODAY))
        assert rep.rows_valid == 1

    def test_blank_lines_and_row_numbers(self):
        rep = obs(price("99.5"), "", ",,,,", price("abc", d="2026-11-26"))
        assert rep.blank_lines == 2 and rep.rows_read == 2
        assert rep.rows[1].row == 5 and rep.errors[0].startswith("row 5:")

    def test_all_row_errors_recorded(self):
        rep = obs(price("99.5", d="27-11-26", unit=""))
        assert sorted(codes(rep)) == ["invalid_date", "value_missing"]

    def test_short_filename(self):
        name = "a" * 600 + ".csv"
        s = ir.short_filename(name)
        assert len(s) == 200 and s.endswith(".csv")
