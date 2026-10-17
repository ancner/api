"""PostgreSQL device persistence; caller owns the complete transaction."""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from api_platform.application.devices import Device, DeviceConflict
from api_platform.infrastructure.database import SqlAlchemyUnitOfWork
from api_platform.infrastructure.identity_schema import devices, users
from api_platform.infrastructure.identity_users import SqlUserRepository


class SqlDeviceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def query() -> sa.Select[tuple[Any, ...]]:
        return sa.select(
            devices.c.id,
            devices.c.code,
            users.c.display_name.label("name"),
            users.c.status,
            devices.c.revision,
            devices.c.created_by,
            devices.c.created_at,
            devices.c.updated_at,
        ).select_from(devices.join(users, devices.c.id == users.c.id))

    async def get(self, target: UUID, *, lock: bool = False) -> Device | None:
        query = self.query().where(devices.c.id == target)
        if lock:
            query = query.with_for_update(of=devices)
        row = (await self._session.execute(query)).mappings().one_or_none()
        return None if row is None else Device(**dict(row))

    async def page(
        self, page: int, size: int, code: str | None, status: str | None
    ) -> tuple[list[Device], int]:
        query = self.query()
        if code is not None:
            query = query.where(devices.c.code == code)
        if status is not None:
            query = query.where(users.c.status == status)
        total = await self._session.scalar(sa.select(sa.func.count()).select_from(query.subquery()))
        rows = (
            (
                await self._session.execute(
                    query.order_by(devices.c.created_at.desc(), devices.c.id.desc())
                    .offset((page - 1) * size)
                    .limit(size)
                )
            )
            .mappings()
            .all()
        )
        return [Device(**dict(row)) for row in rows], int(total or 0)

    async def create(self, device: Device) -> None:
        statement = (
            insert(devices)
            .values(
                id=device.id,
                code=device.code,
                revision=device.revision,
                created_by=device.created_by,
                created_at=device.created_at,
                updated_at=device.updated_at,
            )
            .on_conflict_do_nothing(index_elements=[devices.c.code])
            .returning(devices.c.id)
        )
        if await self._session.scalar(statement) is None:
            raise DeviceConflict("DEVICE_CODE_CONFLICT")

    async def change(self, device: Device, value: str, *, status: bool, now: datetime) -> None:
        if not status:
            await self._session.execute(
                users.update()
                .where(users.c.id == device.id)
                .values(display_name=value, updated_at=now)
            )
        await self._session.execute(
            devices.update()
            .where(devices.c.id == device.id)
            .values(revision=device.revision + 1, updated_at=now)
        )


class SqlDeviceWork(SqlAlchemyUnitOfWork):
    @property
    def users(self) -> SqlUserRepository:
        return SqlUserRepository(self.session)

    @property
    def devices(self) -> SqlDeviceRepository:
        return SqlDeviceRepository(self.session)
