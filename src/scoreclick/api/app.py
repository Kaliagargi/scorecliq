"""Stage 11 FastAPI application wiring all 12 API routes to shared pipeline services."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from scoreclick.core.auth import Actor, MembershipLookup, Scope, scope_actor
from scoreclick.core.domain import Role
from scoreclick.core.errors import (
    ConflictError,
    Denied,
    InvalidInputError,
    PrerequisiteBlockedError,
    ScoreClickError,
)
from scoreclick.core.services import Services, check_readiness
from scoreclick.pipeline.exam_intake import register_document
from scoreclick.pipeline.release import commit_release, get_released_report, validate_release
from scoreclick.pipeline.review_feedback import (
    apply_review_decision,
    approve_feedback,
    get_review_queue,
    lock_reviewed_scores,
)
from scoreclick.pipeline.rubric import RubricDraft, approve_rubric
from scoreclick.pipeline.worker_jobs import create_batch, enqueue_stage, get_batch_status


class ExamSubmitBody(BaseModel):
    exam_id: str
    paper_path: str | None = None
    document_id: str | None = None
    edition: str = "NCERT-2025"


class RubricApproveBody(BaseModel):
    draft: dict[str, Any]
    expected_version: int = 0


class BatchCreateBody(BaseModel):
    request_key: str
    manifest: dict[str, Any]


class EnqueueRunBody(BaseModel):
    stage: str
    input_revision: dict[str, Any] = Field(default_factory=dict)
    max_attempts: int = 3


class ReviewDecisionBody(BaseModel):
    decision_type: str
    reason: str
    expected_version: int
    question_id: str | None = None
    criterion_id: str | None = None
    awarded_half_marks: int | None = None
    mapping_edit: dict[str, Any] | None = None


class BatchApproveBody(BaseModel):
    script_revision_ids: list[str]


class FeedbackApproveBody(BaseModel):
    score_revision: str
    feedback_revision_id: str


class ReleaseCreateBody(BaseModel):
    report_revision_ids: list[str]
    request_key: str
    destination: str = "sandbox"
    next_test_at: str | None = None


def _raise_http_for_scoreclick_error(exc: ScoreClickError) -> HTTPException:
    if isinstance(exc, Denied):
        return HTTPException(status_code=403, detail={"code": exc.code, "message": str(exc)})
    if isinstance(exc, (ConflictError, PrerequisiteBlockedError)):
        return HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)})
    if isinstance(exc, InvalidInputError):
        return HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)})
    return HTTPException(status_code=500, detail={"code": exc.code, "message": str(exc)})


def create_app(
    services: Services,
    *,
    membership_lookup: MembershipLookup | None = None,
    serve_frontend: bool = False,
) -> FastAPI:
    """Create FastAPI app serving all ScoreClick API contracts and optional built frontend SPA."""
    app = FastAPI(title="ScoreClick API", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    lookup_fn = membership_lookup or services.db.lookup_membership

    def _resolve_scope(
        required_role: Role,
        *,
        action: str | None = None,
        x_actor_id: str | None = Header(default=None),
        x_centre_id: str | None = Header(default=None),
    ) -> Scope:
        if not x_actor_id or not x_centre_id:
            raise HTTPException(status_code=403, detail={"code": "access_denied", "message": "X-Actor-Id and X-Centre-Id headers are required"})
        actor = Actor(actor_id=x_actor_id.strip())
        try:
            return scope_actor(
                actor,
                x_centre_id.strip(),
                required_role,
                action=action,
                membership_lookup=lookup_fn,
            )
        except ScoreClickError as exc:
            raise _raise_http_for_scoreclick_error(exc) from exc

    def _scope_operator(
        x_actor_id: str | None = Header(default=None),
        x_centre_id: str | None = Header(default=None),
    ) -> Scope:
        return _resolve_scope(Role.OPERATOR, x_actor_id=x_actor_id, x_centre_id=x_centre_id)

    def _scope_reviewer(
        x_actor_id: str | None = Header(default=None),
        x_centre_id: str | None = Header(default=None),
    ) -> Scope:
        return _resolve_scope(Role.REVIEWER, x_actor_id=x_actor_id, x_centre_id=x_centre_id)

    def _scope_approver(
        x_actor_id: str | None = Header(default=None),
        x_centre_id: str | None = Header(default=None),
    ) -> Scope:
        return _resolve_scope(Role.TUTOR, action="approve", x_actor_id=x_actor_id, x_centre_id=x_centre_id)

    def _scope_releaser(
        x_actor_id: str | None = Header(default=None),
        x_centre_id: str | None = Header(default=None),
    ) -> Scope:
        return _resolve_scope(Role.TUTOR, action="release", x_actor_id=x_actor_id, x_centre_id=x_centre_id)

    def _scope_report_reader(
        x_actor_id: str | None = Header(default=None),
        x_centre_id: str | None = Header(default=None),
        x_role: str | None = Header(default="student"),
    ) -> Scope:
        role_str = (x_role or "student").strip().lower()
        try:
            req_role = Role(role_str)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail={"code": "access_denied", "message": "Invalid X-Role"}) from exc
        return _resolve_scope(req_role, x_actor_id=x_actor_id, x_centre_id=x_centre_id)

    @app.exception_handler(ScoreClickError)
    async def _sc_exc_handler(_request: Request, exc: ScoreClickError) -> JSONResponse:
        http_exc = _raise_http_for_scoreclick_error(exc)
        return JSONResponse(status_code=http_exc.status_code, content={"detail": http_exc.detail})

    # 1. GET /health/ready -> check_readiness -> 200 ready or 503 unavailable
    @app.get("/health/ready")
    def health_ready() -> JSONResponse:
        readiness = check_readiness(services, run_id="api_health")
        code = 200 if readiness.ready else 503
        return JSONResponse(status_code=code, content=readiness.to_dict())

    # 2. POST /v1/exams -> register_document and read_exam_structure submitted through a job -> 202 and job ID
    @app.post("/v1/exams", status_code=202)
    def post_exams(body: ExamSubmitBody, scope: Scope = Depends(_scope_operator)) -> dict[str, Any]:
        doc_id = body.document_id
        if body.paper_path:
            doc = register_document(
                scope,
                Path(body.paper_path),
                "paper",
                storage=services.storage,
                db=services.db,
            )
            doc_id = doc.document_id
        job = enqueue_stage(
            scope,
            None,
            "exam_intake",
            {"exam_id": body.exam_id, "document_id": doc_id, "edition": body.edition},
            db=services.db,
        )
        return {"job_id": job.job_id, "status": job.status, "document_id": doc_id}

    # 3. POST /v1/exams/{id}/rubrics/approve -> approve_rubric -> 201 with immutable revision
    @app.post("/v1/exams/{exam_id}/rubrics/approve", status_code=201)
    def post_rubric_approve(
        exam_id: str,
        body: RubricApproveBody,
        scope: Scope = Depends(_scope_approver),
    ) -> dict[str, Any]:
        draft_dict = dict(body.draft)
        draft_dict.setdefault("exam_id", exam_id)
        draft = RubricDraft.from_dict(draft_dict)
        if draft.exam_id != exam_id:
            raise InvalidInputError(f"Path exam_id '{exam_id}' disagrees with draft.exam_id '{draft.exam_id}'")
        rev = approve_rubric(
            scope,
            draft,
            body.expected_version,
            db=services.db,
            storage=services.storage,
        )
        return rev.to_dict()

    # 4. POST /v1/batches -> create_batch -> 201 with batch ID
    @app.post("/v1/batches", status_code=201)
    def post_batches(body: BatchCreateBody, scope: Scope = Depends(_scope_operator)) -> dict[str, Any]:
        ref = create_batch(scope, body.manifest, body.request_key, db=services.db)
        return ref.to_dict()

    # 5. POST /v1/batches/{id}/runs -> enqueue_stage -> 202 with job ID
    @app.post("/v1/batches/{batch_id}/runs", status_code=202)
    def post_batch_runs(
        batch_id: str,
        body: EnqueueRunBody,
        scope: Scope = Depends(_scope_operator),
    ) -> dict[str, Any]:
        job = enqueue_stage(
            scope,
            batch_id,
            body.stage,
            body.input_revision,
            db=services.db,
            max_attempts=body.max_attempts,
        )
        return job.to_dict()

    # 6. GET /v1/batches/{id} -> get_batch_status -> 200 with counts and outstanding blockers
    @app.get("/v1/batches/{batch_id}", status_code=200)
    def get_batch(batch_id: str, scope: Scope = Depends(_scope_reviewer)) -> dict[str, Any]:
        return get_batch_status(scope, batch_id, db=services.db).to_dict()

    # 7. GET /v1/batches/{id}/review-items -> get_review_queue -> 200 with paginated scoped results
    @app.get("/v1/batches/{batch_id}/review-items", status_code=200)
    def get_batch_review_items(
        batch_id: str,
        status: str | None = Query(default=None),
        severity: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        scope: Scope = Depends(_scope_reviewer),
    ) -> dict[str, Any]:
        items = get_review_queue(
            scope,
            batch_id,
            {"status": status, "severity": severity, "limit": limit, "offset": offset},
            db=services.db,
        )
        return {"items": [it.to_dict() for it in items], "limit": limit, "offset": offset, "count": len(items)}

    # 8. PATCH /v1/review-items/{id} -> apply_review_decision -> 200 with revision or 409 on stale edit
    @app.patch("/v1/review-items/{review_item_id}", status_code=200)
    def patch_review_item(
        review_item_id: str,
        body: ReviewDecisionBody,
        scope: Scope = Depends(_scope_reviewer),
    ) -> dict[str, Any]:
        rev = apply_review_decision(
            scope,
            {
                "review_item_id": review_item_id,
                "decision_type": body.decision_type,
                "reason": body.reason,
                "question_id": body.question_id,
                "criterion_id": body.criterion_id,
                "awarded_half_marks": body.awarded_half_marks,
                "mapping_edit": body.mapping_edit,
            },
            body.expected_version,
            db=services.db,
        )
        return rev.to_dict()

    # 9. POST /v1/batches/{id}/approve -> lock_reviewed_scores -> 200 with approved score revisions
    @app.post("/v1/batches/{batch_id}/approve", status_code=200)
    def post_batch_approve(
        batch_id: str,
        body: BatchApproveBody,
        scope: Scope = Depends(_scope_approver),
    ) -> dict[str, Any]:
        res = lock_reviewed_scores(
            scope,
            body.script_revision_ids,
            scope.actor_id,
            db=services.db,
            batch_id=batch_id,
        )
        return res.to_dict()

    # 10. POST /v1/scripts/{id}/feedback/approve -> approve_feedback -> 200 bound to both revisions
    @app.post("/v1/scripts/{script_revision_id}/feedback/approve", status_code=200)
    def post_feedback_approve(
        script_revision_id: str,
        body: FeedbackApproveBody,
        scope: Scope = Depends(_scope_approver),
    ) -> dict[str, Any]:
        res = approve_feedback(
            scope,
            script_revision_id,
            body.score_revision,
            body.feedback_revision_id,
            scope.actor_id,
            db=services.db,
        )
        return res.to_dict()

    # 11. POST /v1/batches/{id}/releases -> validate_release and commit_release -> 201 or 409 with blockers
    @app.post("/v1/batches/{batch_id}/releases", status_code=201)
    def post_batch_releases(
        batch_id: str,
        body: ReleaseCreateBody,
        scope: Scope = Depends(_scope_releaser),
    ) -> JSONResponse:
        plan = validate_release(
            scope,
            batch_id,
            body.report_revision_ids,
            db=services.db,
            next_test_at=body.next_test_at,
        )
        if not plan.valid:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": {
                        "code": "release_blocked",
                        "blockers": [b.to_dict() for b in plan.blockers],
                        "pending_unselected": list(plan.pending_unselected),
                    }
                },
            )
        receipt = commit_release(
            scope,
            plan,
            body.request_key,
            db=services.db,
            storage=services.storage,
            destination=body.destination,
        )
        return JSONResponse(status_code=201, content=receipt.to_dict())

    # 12. GET /v1/releases/{id}/reports/{report_id} -> scoped retrieval -> 200 only for authorized tutor or recipient
    @app.get("/v1/releases/{release_id}/reports/{report_id}", status_code=200)
    def get_release_report(
        release_id: str,
        report_id: str,
        scope: Scope = Depends(_scope_report_reader),
    ) -> dict[str, Any]:
        return get_released_report(scope, release_id, report_id, db=services.db)

    from scoreclick.api.ui_routes import create_ui_router

    app.include_router(create_ui_router(services, _resolve_scope))

    if serve_frontend:
        dist_dir = Path(__file__).resolve().parents[3] / "frontend" / "dist"
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

        index_file = dist_dir / "index.html"
        if index_file.is_file():
            @app.get("/{full_path:path}", include_in_schema=False)
            def spa_fallback(full_path: str) -> FileResponse:
                if full_path.startswith("v1/") or full_path.startswith("health/"):
                    raise HTTPException(status_code=404, detail={"code": "not_found", "message": "API route not found"})
                return FileResponse(str(index_file))

    return app
