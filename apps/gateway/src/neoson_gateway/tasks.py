"""Quadro de tarefas e histórico de notificações do painel (token do dono).

Criar, pausar, retomar e cancelar passam pela mesma validação das ferramentas.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response

from neoson_contracts.api.v1.notifications import (
    NotificationHistory,
    NotificationRecord,
)
from neoson_contracts.api.v1.tasks import (
    GoalBoard,
    GoalItem,
    TaskBoard,
    TaskCreateRequest,
    TaskItem,
    TaskStatusChange,
)
from neoson_core.engine.tasks import TaskFull, TaskStore, describe, parse_rule
from neoson_core.memory.goals import SqliteGoalStore
from neoson_core.memory.queries import notification_history, task_board
from neoson_core.tools.tasks import (
    CreateArguments,
    TaskMissing,
    UpdateArguments,
    cancel_task,
    create_task,
    update_task,
)
from neoson_gateway.queries import QueryConfig


def tasks_router(
    config: QueryConfig, store: TaskStore, auth: Callable[..., Awaitable[None]]
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["tasks"], dependencies=[Depends(auth)])
    goals = SqliteGoalStore(config.db)

    @router.get("/goals", response_model=GoalBoard)
    async def goal_board() -> GoalBoard:
        return GoalBoard(
            items=[
                GoalItem(
                    id=g.id,
                    title=g.title,
                    horizon=g.horizon,
                    status=g.status,
                    progress=g.progress,
                    blocker=g.blocker,
                    target_date=None
                    if g.target_date is None
                    else g.target_date.isoformat(),
                    tasks_done=g.tasks_done,
                    tasks_open=g.tasks_open,
                    tasks_blocked=g.tasks_blocked,
                )
                for g in await goals.goals(include_closed=True)
            ]
        )

    async def board() -> TaskBoard:
        views = await asyncio.to_thread(task_board, config.db)
        return TaskBoard(
            items=[
                TaskItem(
                    id=v.task.id,
                    kind=v.task.kind,
                    title=v.task.title,
                    rule=v.task.rule,
                    schedule=describe(parse_rule(v.task.rule)),
                    status=v.task.status,
                    priority=v.task.priority,
                    next_run_at=v.task.next_run_at,
                    due_at=v.task.due_at,
                    expected_result=v.task.expected_result,
                    last_error=v.last_error,
                    updated_at=v.updated_at,
                )
                for v in views
            ]
        )

    @router.get("/tasks", response_model=TaskBoard)
    async def get_board(response: Response) -> TaskBoard:
        response.headers["Cache-Control"] = "no-store"
        return await board()

    # As escritas devolvem o quadro atualizado: o painel redesenha sem outra ida.
    @router.post("/tasks", response_model=TaskBoard, status_code=201)
    async def create(request: TaskCreateRequest) -> TaskBoard:
        arguments = CreateArguments(**request.model_dump(exclude={"protocol_version"}))
        try:
            await create_task(store, datetime.now(config.zone), arguments)
        except TaskFull:
            raise HTTPException(
                409, "Há tarefas abertas demais. Cancele alguma antes."
            ) from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        return await board()

    @router.post("/tasks/{task_id}/status", response_model=TaskBoard)
    async def change(request: TaskStatusChange, task_id: int = Path(ge=1)) -> TaskBoard:
        try:
            if request.status == "cancelled":
                await cancel_task(store, task_id)
            else:
                arguments = UpdateArguments(task_id=task_id, status=request.status)
                await update_task(store, datetime.now(config.zone), arguments)
        except TaskMissing as error:
            raise HTTPException(404, str(error)) from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        return await board()

    @router.get("/notifications", response_model=NotificationHistory)
    async def history(
        response: Response, limit: int = Query(default=50, ge=1, le=100)
    ) -> NotificationHistory:
        response.headers["Cache-Control"] = "no-store"
        views = await asyncio.to_thread(
            notification_history, config.db, datetime.now(UTC), limit
        )
        return NotificationHistory(
            items=[
                NotificationRecord.model_validate(v, from_attributes=True)
                for v in views
            ]
        )

    return router
