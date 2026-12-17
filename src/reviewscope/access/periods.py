"""Read-only aggregation over two published, broker-verified monitor results."""

from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import HTTPException, Query, Request, Response
from pydantic import Field, field_validator

from .aspects import Strict
from .monitors import MonitorPage, MonitorScope


class PeriodSelection(MonitorScope):
    ra: UUID
    rb: UUID
    a1: date
    a2: date
    b1: date
    b2: date
    zone: Literal["UTC", "Europe/Moscow"]
    common: bool = Field(strict=True)

    @field_validator("a1", "a2", "b1", "b2", mode="before")
    @classmethod
    def calendar_day(cls, value):
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError("calendar_day")
        return value


class PeriodCommand(PeriodSelection):
    idempotency_key: UUID
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class PeriodPreview(Strict):
    code: int
    document: dict[str, Any]
    digest: str


class PeriodSaved(Strict):
    code: int
    id: UUID
    digest: str


class PeriodResult(Strict):
    id: UUID
    created_at: datetime
    created_by: UUID
    document: dict[str, Any]
    digest: str


class PeriodHistory(MonitorScope):
    offset: int = Field(default=0, ge=0, le=2**31 - 1)


class PeriodMembers(PeriodHistory):
    side: Literal["a", "b"]
    group: Literal[
        "inside",
        "original",
        "eligible",
        "complaint",
        "mention",
        "uncertain",
        "missed",
        "defined",
        "undated",
        "outside",
        "blank",
    ]
    point: int | None = Field(default=None, ge=0, le=9999)


def install(app, base, read, write, authenticated, authorize, checked, command, page, verify_run):
    from .http import Strict as Empty

    path = base + "/{monitor}/periods/comparisons"

    def access(cur, actor, request, w, action):
        authorize(cur, actor, request, w, action)
        if not cur.execute(
            "SELECT to_regclass('public.period_comparison') IS NOT NULL AS ok"
        ).fetchone()["ok"]:
            raise HTTPException(503)

    def verify(cur, actor, request, scope, runs):
        w, _, src, _ = scope
        for run in dict.fromkeys(runs):
            data = page(cur, *scope, None, "run", run=run)
            if data["status"] != "succeeded":
                raise HTTPException(409)
            verify_run(cur, actor, request, w, src, data)

    def prepare(w, p, m, request, response, data):
        scope = w, p, data.source_id, m
        # Release broker and read locks before the publication transaction takes job_writer.
        with authenticated(request) as (cur, actor):
            access(cur, actor, request, w, "start_analysis")
            verify(cur, actor, request, scope, (data.ra, data.rb))
        with authenticated(request) as (cur, actor):
            access(cur, actor, request, w, "start_analysis")
            row = cur.execute(
                "SELECT period_prepare(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS data",
                (
                    *scope,
                    data.ra,
                    data.rb,
                    data.a1,
                    data.a2,
                    data.b1,
                    data.b2,
                    data.zone,
                    data.common,
                    getattr(data, "idempotency_key", None),
                    getattr(data, "digest", None),
                ),
            ).fetchone()
            return command(response, checked(row["data"]))

    @app.post(path + "/preview", response_model=PeriodPreview, **write)
    def preview_periods(
        workspace: UUID,
        project: UUID,
        monitor: UUID,
        request: Request,
        response: Response,
        data: PeriodSelection,
        _: Annotated[Empty, Query()],
    ):
        return prepare(workspace, project, monitor, request, response, data)

    @app.post(path, response_model=PeriodSaved, status_code=201, **write)
    def publish_periods(
        workspace: UUID,
        project: UUID,
        monitor: UUID,
        request: Request,
        response: Response,
        data: PeriodCommand,
        _: Annotated[Empty, Query()],
    ):
        return prepare(workspace, project, monitor, request, response, data)

    def fetch(w, p, m, request, q, cid=None):
        scope = w, p, q.source_id, m
        with authenticated(request) as (cur, actor):
            access(cur, actor, request, w, "review_evidence")

            def load(side=None, group=None, offset=0, point=None):
                return checked(
                    cur.execute(
                        "SELECT period_page(%s,%s,%s,%s,%s,%s,%s,%s,%s) AS data",
                        (*scope, cid, side, group, offset, point),
                    ).fetchone()["data"]
                )

            if cid is None:
                return load(offset=q.offset)
            result = load()
            runs = [UUID(result["document"][side]["run_id"]) for side in ("a", "b")]
            verify(cur, actor, request, scope, runs)
            if isinstance(q, PeriodMembers):
                return load(q.side, q.group, q.offset, q.point)
            return result

    @app.get(path, response_model=MonitorPage, **read)
    def period_history(
        workspace: UUID,
        project: UUID,
        monitor: UUID,
        request: Request,
        q: Annotated[PeriodHistory, Query()],
    ):
        return fetch(workspace, project, monitor, request, q)

    @app.get(path + "/{comparison}", response_model=PeriodResult, **read)
    def open_periods(
        workspace: UUID,
        project: UUID,
        monitor: UUID,
        comparison: UUID,
        request: Request,
        q: Annotated[MonitorScope, Query()],
    ):
        return fetch(workspace, project, monitor, request, q, comparison)

    @app.get(path + "/{comparison}/members", response_model=MonitorPage, **read)
    def period_members(
        workspace: UUID,
        project: UUID,
        monitor: UUID,
        comparison: UUID,
        request: Request,
        q: Annotated[PeriodMembers, Query()],
    ):
        return fetch(workspace, project, monitor, request, q, comparison)
