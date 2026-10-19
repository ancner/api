"""Task authentication/composition; no task state is cached between transactions."""

from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import TypeVar

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from api_platform.application.device_tasks import (
    TaskActor,
    TaskConflict,
    TaskHuman,
    TaskMachine,
    TaskService,
)
from api_platform.application.identity_sessions import AuthenticationFailed
from api_platform.application.identity_tokens import IdentityForbidden
from api_platform.bootstrap.auth_operations import ComposedAuthOperations
from api_platform.bootstrap.resources import Resources
from api_platform.domain.task_rules import TaskUnavailableError
from api_platform.infrastructure.access_tokens import InvalidAccessToken
from api_platform.infrastructure.data_json import JcsCanonicalizer
from api_platform.infrastructure.data_records import unique_constraint
from api_platform.infrastructure.device_tasks import SqlTaskWork
from api_platform.infrastructure.token_security import CredentialTokenSecurity

T = TypeVar("T")


class ComposedTaskOperations:
    def __init__(self, resources: Resources, auth: ComposedAuthOperations) -> None:
        if resources.tasks is None:
            raise TaskUnavailableError()
        self.auth = auth
        self.security = CredentialTokenSecurity()
        self.tasks = TaskService(
            lambda: SqlTaskWork(resources.sessions),
            self.security,
            resources.tasks,
            JcsCanonicalizer(),
        )

    async def actor(self, bearer: str) -> TaskActor:
        if bearer.startswith("apt1."):
            identity = await self.auth._machine(bearer)
            if not identity.device_managed or "task.read" not in identity.permissions:
                raise IdentityForbidden()
            return TaskMachine(identity.user_id, self.security.parse(bearer))
        try:
            claims = self.auth._identity.access_tokens.verify(bearer)
        except InvalidAccessToken:
            raise AuthenticationFailed() from None
        reference = await self.auth.actor(bearer)
        return TaskHuman(
            reference.user_id, reference.session_id, datetime.fromtimestamp(claims.expires_at, UTC)
        )

    async def run(self, operation: Awaitable[T]) -> T:
        try:
            return await operation
        except IntegrityError as error:
            codes = {
                "pk_device_tasks": "TASK_ID_CONFLICT",
                "uq_device_tasks_instance": "TASK_INSTANCE_CONFLICT",
                "uq_device_tasks_report": "TASK_REPORT_CONFLICT",
                "uq_device_tasks_inflight": "TASK_STATE_CONFLICT",
            }
            code = codes.get(unique_constraint(error) or "")
            if code:
                raise TaskConflict(code) from None
            raise TaskUnavailableError() from None
        except (SQLAlchemyError, TimeoutError, OSError):
            raise TaskUnavailableError() from None
