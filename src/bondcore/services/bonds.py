"""Mapping between database bond rows and engine instruments."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from bondcore.db import models as m
from bondcore.engine.calendar import BusinessDayConvention
from bondcore.engine.daycount import DayCount
from bondcore.engine.errors import InvalidBondError
from bondcore.engine.instruments import Bond, BondType, YieldConvention


def to_engine(row: m.Bond) -> Bond:
    if not row.priceable:
        raise InvalidBondError(f"{row.security_code} is not priceable by BondCore ({row.notes or row.bond_type})")
    btype = BondType(row.bond_type)
    return Bond(
        identifier=row.security_code,
        name=row.name,
        isin=row.isin,
        issuer=row.issuer.name if row.issuer else None,
        coupon_rate=Decimal(row.coupon_rate),
        frequency=row.frequency if btype is BondType.FIXED else 2,
        face_value=Decimal(row.face_value),
        redemption=Decimal(row.redemption),
        issue_date=row.issue_date,
        first_coupon_date=row.first_coupon_date,
        maturity_date=row.maturity_date,
        day_count=DayCount(row.day_count),
        business_day_convention=BusinessDayConvention(row.business_day_convention),
        calendar=row.calendar,
        bond_type=btype,
        yield_convention=YieldConvention(row.yield_convention),
        currency=row.currency,
    ).validate()


def get_or_create_issuer(session: Session, name: str, issuer_type: str = "SOVEREIGN") -> m.Issuer:
    row = session.scalar(select(m.Issuer).where(m.Issuer.name == name))
    if row is None:
        row = m.Issuer(name=name, issuer_type=issuer_type, country="IN")
        session.add(row)
        session.flush()
    return row
