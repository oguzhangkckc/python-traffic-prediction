"""calendar_overrides tablosu için repository (admin API ve takvim cache'i kullanır)."""

from __future__ import annotations

from datetime import date

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.infrastructure.database.models import CalendarOverrideDB


class CalendarOverrideRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_all(self) -> list[CalendarOverrideDB]:
        result = await self._session.execute(select(CalendarOverrideDB).order_by(CalendarOverrideDB.date))
        return list(result.scalars())

    async def upsert(self, day: date, kind: str, note: str | None) -> CalendarOverrideDB:
        stmt = insert(CalendarOverrideDB).values(date=day, kind=kind, note=note)
        stmt = stmt.on_conflict_do_update(
            index_elements=[CalendarOverrideDB.date],
            set_={"kind": stmt.excluded.kind, "note": stmt.excluded.note},
        ).returning(CalendarOverrideDB)
        # populate_existing: aynı session'da önceden yüklenmiş satır identity map'ten eski haliyle dönmesin.
        row = (await self._session.execute(stmt, execution_options={"populate_existing": True})).scalar_one()
        await self._session.commit()
        return row

    async def delete(self, day: date) -> bool:
        result = await self._session.execute(delete(CalendarOverrideDB).where(CalendarOverrideDB.date == day))
        await self._session.commit()
        return (result.rowcount or 0) > 0
