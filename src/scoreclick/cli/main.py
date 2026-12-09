"""CLI entrypoint for `scoreclick` commands."""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Mapping, Sequence

from scoreclick.core.auth import Actor, Membership, Scope, scope_actor
from scoreclick.core.domain import AnswerDisposition, Role
from scoreclick.core.errors import (
    EXIT_BLOCKED_PREREQUISITE,
    EXIT_INVALID_INPUT,
    EXIT_OK,
    EXIT_OPERATIONAL_FAILURE,
    ConfigError,
    Denied,
    InvalidInputError,
    ScoreClickError,
)
from scoreclick.core.reporting import StageSummary, scrub_text, sha256_file, write_stage_summary
from scoreclick.core.services import check_readiness, open_services
from scoreclick.core.settings import load_settings
from scoreclick.gateway import (
    GatewayPolicy,
    ProviderRequest,
    RateCard,
    plan_provider_calls,
)
from scoreclick.pipeline.exam_intake import (
    ExamDraft,
    KeyMapping,
    RenderProfile,
    check_exam_structure,
    map_key_to_questions,
    read_case_manifest,
    read_exam_structure,
    register_document,
    render_pages,
    save_exam_draft_revision,
)
from scoreclick.pipeline.rubric import (
    RubricDraft,
    apply_rubric_edits,
    approve_rubric,
    draft_criteria,
    validate_rubric,
)
from scoreclick.pipeline.textbook import (
    IndexRevision,
    ProposedRef,
    VerifiedRef,
    build_section_index,
    extract_book_pages,
    retrieve_revision_sources,
    verify_book_reference,
)
from scoreclick.pipeline.script_intake import (
    BatchContext,
    ObservedCover,
    PageQuality,
    ScriptInput,
    ScriptPages,
    assess_page_quality,
    build_private_contact_sheet,
    commit_intake,
    import_script,
    load_roster_from_case,
    parse_script_manifest,
    validate_script_binding,
)
from scoreclick.pipeline.answer_mapping import (
    assemble_answer_regions,
    detect_answer_regions,
    finalize_answer_map_dispositions,
    propose_question_matches,
    render_mapping_overlays,
    save_answer_map_revision,
)
from scoreclick.pipeline.ocr_routing import (
    AnswerEvidence,
    EvidenceRegion,
    GeminiBatchLimits,
    build_answer_evidence_json,
    build_gemini_batches,
    route_answer_evidence,
    run_paddleocr_page,
)
from scoreclick.pipeline.extraction_eval import (
    AcceptancePolicy,
    check_extraction_gate,
    create_extraction_split,
    evaluate_extraction_variants,
    load_extraction_reference,
    save_extraction_evaluation,
)
from scoreclick.gateway import ExecutionMode
from scoreclick.pipeline.grading import (
    CriterionDraft,
    Observations,
    aggregate_marks,
    assess_diagram,
    assess_equation,
    assess_numerical,
    assess_objective,
    assess_theory,
    build_grading_input,
    persist_grading_results,
    read_answer_evidence,
    validate_criterion_drafts,
)
from scoreclick.pipeline.verification import (
    RoutingPolicy,
    find_disagreement,
    persist_run_usage_telemetry,
    persist_verification_results,
    reassess_selected,
    route_review,
    select_second_reads,
    summarize_run_usage,
)
from scoreclick.pipeline.review_feedback import (
    ApprovedScore,
    apply_feedback_edit,
    apply_review_decision,
    approve_feedback,
    get_review_queue,
    lock_reviewed_scores,
    plan_feedback,
    render_feedback,
    save_feedback_draft_revision,
    validate_feedback,
)
from scoreclick.pipeline.release import (
    amend_release,
    build_student_report,
    commit_release,
    deliver_report,
    get_released_report,
    render_student_report_pdf,
    validate_release,
)
from scoreclick.pipeline.worker_jobs import (
    claim_job,
    get_batch_status,
    recover_jobs,
    run_job,
)
from scoreclick.pipeline.benchmark import (
    compare_with_manual,
    compute_quality_metrics,
    load_reference_labels,
    measure_batch_workflow,
    run_benchmark_variant,
    split_by_exam,
)


def _load_case_context(case_dir: Path) -> tuple[dict[str, Any], dict[str, str]]:
    """Read non-PII identifiers and hashes from case.json if present."""
    if not case_dir.exists():
        raise InvalidInputError(f"Case directory does not exist: {case_dir}")
    if not case_dir.is_dir():
        raise InvalidInputError(f"Case path is not a directory: {case_dir}")

    case_json_path = case_dir / "case.json"
    if not case_json_path.exists():
        return {"case_dir": str(case_dir)}, {}

    try:
        raw = json.loads(case_json_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InvalidInputError(f"Invalid case.json in {case_dir}: {type(exc).__name__}") from exc

    if not isinstance(raw, dict):
        raise InvalidInputError("case.json root must be a JSON object")

    input_ids: dict[str, Any] = {"case_dir": str(case_dir)}
    for key in ("centre_id", "exam_id", "batch_id", "edition", "timezone"):
        if key in raw and raw[key] is not None:
            input_ids[key] = raw[key]

    input_hashes = {"case_json_sha256": sha256_file(case_json_path)}
    return input_ids, input_hashes


def _resolve_default_env(case_dir: Path, env: Mapping[str, str] | None) -> Mapping[str, str]:
    import os

    merged = dict(os.environ if env is None else env)
    if "SCORECLICK_BLOB_ROOT" not in merged or not merged["SCORECLICK_BLOB_ROOT"].strip():
        merged["SCORECLICK_BLOB_ROOT"] = str(case_dir / "blobs")
    return merged


def run_doctor(
    case_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    actor_id: str | None = None,
    required_role: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 01 `doctor` check and emit out/01-bootstrap/summary.json."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "01-bootstrap"
    summary_path = case_dir / "out" / stage / "summary.json"
    secrets: tuple[str, ...] = ()

    try:
        input_ids, input_hashes = _load_case_context(case_dir)
    except ScoreClickError as exc:
        elapsed = time.perf_counter() - started
        payload = StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids={"case_dir": str(case_dir)},
            status="invalid_input",
            counts={"checks_passed": 0, "checks_failed": 1, "issues": 1},
            elapsed_seconds=elapsed,
            issues=[{"component": "case", "code": exc.code, "message": str(exc)}],
            artifact_paths={},
        ).to_dict()
        return exc.exit_code, payload

    try:
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
    except ConfigError as exc:
        elapsed = time.perf_counter() - started
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                input_hashes=input_hashes,
                status="invalid_input",
                counts={"checks_passed": 0, "checks_failed": 1, "issues": 1},
                elapsed_seconds=elapsed,
                issues=[{"component": "settings", "code": exc.code, "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return EXIT_INVALID_INPUT, payload

    try:
        with open_services(settings) as services:
            readiness = check_readiness(services, run_id=run_id)

            if actor_id and "centre_id" in input_ids:
                centre_id = str(input_ids["centre_id"])
                role_name = required_role or Role.OPERATOR.value
                membership = (
                    services.db.lookup_membership(actor_id, centre_id)
                    if readiness.database == "ok"
                    else None
                )
                actor = Actor(
                    actor_id=actor_id,
                    memberships=(membership,) if membership else (),
                )
                scope_actor(actor, centre_id, role_name)
    except Denied as exc:
        elapsed = time.perf_counter() - started
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                input_hashes=input_hashes,
                status="blocked",
                counts={"checks_passed": 0, "checks_failed": 1, "issues": 1},
                elapsed_seconds=elapsed,
                issues=[{"component": "auth", "code": exc.code, "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
                config=settings.to_safe_dict(),
            ),
            secrets=secrets,
        )
        return EXIT_BLOCKED_PREREQUISITE, payload
    except ScoreClickError as exc:
        elapsed = time.perf_counter() - started
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                input_hashes=input_hashes,
                status="error",
                counts={"checks_passed": 0, "checks_failed": 1, "issues": 1},
                elapsed_seconds=elapsed,
                issues=[
                    {
                        "component": "services",
                        "code": exc.code,
                        "message": scrub_text(str(exc), secrets),
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
                config=settings.to_safe_dict(),
            ),
            secrets=secrets,
        )
        return exc.exit_code, payload
    except Exception as exc:
        elapsed = time.perf_counter() - started
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                input_hashes=input_hashes,
                status="error",
                counts={"checks_passed": 0, "checks_failed": 1, "issues": 1},
                elapsed_seconds=elapsed,
                issues=[
                    {
                        "component": "services",
                        "code": "operational_failure",
                        "message": scrub_text(type(exc).__name__, secrets),
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
                config=settings.to_safe_dict(),
            ),
            secrets=secrets,
        )
        return EXIT_OPERATIONAL_FAILURE, payload

    elapsed = time.perf_counter() - started
    passed = int(readiness.database == "ok") + int(readiness.blob_write_read == "ok")
    failed = 2 - passed
    exit_code = EXIT_OK if readiness.ready else EXIT_BLOCKED_PREREQUISITE
    status = "ready" if readiness.ready else "blocked"

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            input_hashes=input_hashes,
            status=status,
            counts={
                "checks_passed": passed,
                "checks_failed": failed,
                "issues": len(readiness.issues),
            },
            elapsed_seconds=elapsed,
            issues=list(readiness.issues),
            artifact_paths={"summary": str(summary_path)},
            config=readiness.config,
        ),
        secrets=secrets,
    )
    return exit_code, payload


def run_db_init(case_dir: Path, *, env: Mapping[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    """Apply Stage 01 PostgreSQL bootstrap schema idempotently."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "01-bootstrap"
    try:
        input_ids, input_hashes = _load_case_context(case_dir)
        settings = load_settings(_resolve_default_env(case_dir, env))
        with open_services(settings) as services:
            version = services.db.apply_bootstrap_migration()
        return EXIT_OK, {
            "stage": stage,
            "run_id": run_id,
            "input_ids": input_ids,
            "input_hashes": input_hashes,
            "status": "migrated",
            "schema_version": version,
            "elapsed_seconds": round(time.perf_counter() - started, 6),
        }
    except ScoreClickError as exc:
        return exc.exit_code, {"stage": stage, "run_id": run_id, "status": "error", "error": str(exc)}
    except Exception as exc:
        return EXIT_OPERATIONAL_FAILURE, {
            "stage": stage,
            "run_id": run_id,
            "status": "error",
            "error": type(exc).__name__,
        }


def _load_budget_plan_requests(
    case_dir: Path,
    stage_name: str,
    provider_alias: str,
    requests_file: Path | None = None,
) -> tuple[list[ProviderRequest], dict[str, str]]:
    """Load planned provider requests from an explicit file, scripts.csv, or empty plan."""
    hashes: dict[str, str] = {}
    candidate = requests_file or (case_dir / f"{stage_name}-requests.json")
    if candidate.exists():
        raw_items = json.loads(candidate.read_text(encoding="utf-8"))
        if not isinstance(raw_items, list):
            raise InvalidInputError("Budget requests JSON must be a list of request objects")
        hashes["requests_json_sha256"] = sha256_file(candidate)
        requests: list[ProviderRequest] = []
        for idx, item in enumerate(raw_items):
            if not isinstance(item, dict):
                raise InvalidInputError(f"Budget request at index {idx} must be an object")
            requests.append(
                ProviderRequest(
                    stage=str(item.get("stage", stage_name)),
                    request_claim=str(item["request_claim"]),
                    input_hashes=dict(item.get("input_hashes", {})),
                    preprocessing_revision=str(item.get("preprocessing_revision", "v1")),
                    provider_alias=str(item.get("provider_alias", provider_alias)),
                    model_name=str(item.get("model_name", "default-vision")),
                    prompt_revision=str(item.get("prompt_revision", "p1")),
                    schema_revision=str(item.get("schema_revision", "s1")),
                    payload=dict(item.get("payload", {})),
                    rubric_revision=item.get("rubric_revision"),
                    script_id=item.get("script_id"),
                    input_tokens_bound=item.get("input_tokens_bound"),
                    output_tokens_bound=item.get("output_tokens_bound"),
                    image_count_bound=item.get("image_count_bound"),
                    attempt_number=int(item.get("attempt_number", 1)),
                )
            )
        return requests, hashes

    scripts_csv = case_dir / "scripts.csv"
    if scripts_csv.is_file():
        import csv

        hashes["scripts_csv_sha256"] = sha256_file(scripts_csv)
        requests = []
        with scripts_csv.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                script_id = (row.get("script_id") or "").strip()
                if not script_id:
                    continue
                expected_pages = int(row.get("expected_pages") or 1)
                requests.append(
                    ProviderRequest(
                        stage=stage_name,
                        request_claim=f"{stage_name}:{script_id}",
                        input_hashes={"script_id": script_id},
                        preprocessing_revision="v1",
                        provider_alias=provider_alias,
                        model_name="default-vision",
                        prompt_revision="p1",
                        schema_revision="s1",
                        payload={"script_id": script_id},
                        script_id=script_id,
                        input_tokens_bound=2000 * expected_pages,
                        output_tokens_bound=1000 * expected_pages,
                        image_count_bound=expected_pages,
                    )
                )
        return requests, hashes

    return [], hashes


def run_budget_plan(
    case_dir: Path,
    *,
    stage_name: str,
    dry_run: bool = True,
    requests_file: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 01A `budget plan` and emit out/01A-paid-provider-gateway/summary.json."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "01A-paid-provider-gateway"
    summary_path = case_dir / "out" / stage / "summary.json"
    secrets: tuple[str, ...] = ()

    if not dry_run:
        return EXIT_INVALID_INPUT, {
            "stage": stage,
            "run_id": run_id,
            "status": "invalid_input",
            "issues": [
                {
                    "component": "budget",
                    "code": "dry_run_required",
                    "message": "budget plan only plans without dispatch; pass --dry-run",
                }
            ],
        }

    try:
        input_ids, input_hashes = _load_case_context(case_dir)
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
        requests, req_hashes = _load_budget_plan_requests(
            case_dir, stage_name, settings.provider_alias, requests_file
        )
        input_hashes.update(req_hashes)
    except ScoreClickError as exc:
        elapsed = time.perf_counter() - started
        payload = StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids={"case_dir": str(case_dir)},
            status="invalid_input",
            counts={"attempts": 0, "issues": 1},
            elapsed_seconds=elapsed,
            issues=[{"component": "budget", "code": exc.code, "message": str(exc)}],
            artifact_paths={},
        ).to_dict()
        return exc.exit_code, payload

    centre_id = str(input_ids.get("centre_id") or "local_centre")
    scope = Scope(
        actor_id="cli_planner",
        centre_id=centre_id,
        granted_role=Role.OPERATOR,
        required_role=Role.OPERATOR,
    )
    rate_card = RateCard(
        revision="rc-default-v1",
        provider_alias=settings.provider_alias,
        model_name="default-vision",
        input_micro_usd_per_1k_tokens=150,
        output_micro_usd_per_1k_tokens=600,
        image_micro_usd_per_image=250,
    )
    policy = GatewayPolicy(
        run_id=run_id,
        centre_id=centre_id,
        max_paid_calls=settings.limits.max_paid_calls,
        max_cost_micro_usd=settings.limits.max_cost_micro_usd,
        rate_card=rate_card,
        retry_allowance=0,
    )

    with open_services(settings) as services:
        grading_plan_extra: dict[str, Any] = {}
        evidence_jsonl = case_dir / "out" / "06-answer-mapping" / "answer-evidence.jsonl"
        if stage_name == "grading" and requests_file is None and evidence_jsonl.is_file():
            input_hashes["answer_evidence_sha256"] = sha256_file(evidence_jsonl)
            rubric_criteria_by_q: dict[str, list[Any]] = {}
            rubric_rev_id: str | None = None
            rubric_draft_file = case_dir / "out" / "03-rubric-approval" / "rubric_draft.json"
            rubric_rev_file = case_dir / "out" / "03-rubric-approval" / "rubric_revision.json"
            if rubric_rev_file.is_file():
                rubric_rev_id = json.loads(rubric_rev_file.read_text(encoding="utf-8")).get("rubric_revision_id")
            if rubric_draft_file.is_file():
                r_draft = RubricDraft.from_dict(json.loads(rubric_draft_file.read_text(encoding="utf-8")))
                for q in r_draft.questions:
                    rubric_criteria_by_q[q.question_id] = list(q.criteria)

            routed_items: list[tuple[AnswerEvidence, Any, list[Any]]] = []
            for raw_ln in evidence_jsonl.read_text(encoding="utf-8").splitlines():
                if not raw_ln.strip():
                    continue
                obj = json.loads(raw_ln)
                regs = tuple(
                    EvidenceRegion(
                        region_id=str(r["region_id"]),
                        page=int(r["page"]),
                        polygon=tuple((float(p[0]), float(p[1])) for p in r.get("polygon", [])),
                        bbox=tuple(float(x) for x in r["bbox"]),  # type: ignore[arg-type]
                        line_text=str(r.get("line_text", "")),
                        confidence=float(r.get("confidence", 0.0)),
                        kind=str(r.get("kind", "text")),
                    )
                    for r in obj.get("regions", [])
                )
                ans_ev = AnswerEvidence(
                    schema_version=str(obj.get("schema_version", "1.0")),
                    script_ref=str(obj["script_ref"]),
                    answer_id=str(obj["answer_id"]),
                    question_id=str(obj["question_id"]),
                    answer_type=str(obj["answer_type"]),
                    status=str(obj["status"]),
                    raw_ocr_text=str(obj.get("raw_ocr_text", "")),
                    regions=regs,
                    crop_refs=tuple(str(c) for c in obj.get("crop_refs", [])),
                    uncertainty_flags=tuple(str(f) for f in obj.get("uncertainty_flags", [])),
                )
                crits = rubric_criteria_by_q.get(ans_ev.question_id, [])
                dec = route_answer_evidence(ans_ev, crits)
                routed_items.append((ans_ev, dec, crits))

            provider_plan = build_gemini_batches(
                routed_items,
                GeminiBatchLimits(),
                policy=policy,
                scope=scope,
                storage=services.storage,
                rubric_revision=rubric_rev_id,
                stage="grading",
            )
            plan = provider_plan.call_plan
            grading_plan_extra = {
                "local_item_count": provider_plan.local_item_count,
                "tutor_review_item_count": provider_plan.tutor_review_item_count,
                "text_request_count": provider_plan.text_request_count,
                "vision_request_count": provider_plan.vision_request_count,
            }
        else:
            plan = plan_provider_calls(
                requests,
                policy,
                scope=scope,
                storage=services.storage,
            )

    issues: list[dict[str, Any]] = []
    status = "planned"
    exit_code = EXIT_OK
    if not plan.dispatchable:
        status = "blocked"
        exit_code = EXIT_BLOCKED_PREREQUISITE
        issues.append(
            {
                "component": "budget",
                "code": "unbounded_chargeable_unit",
                "message": f"Unbounded requests cannot dispatch live: {', '.join(plan.unbounded_items)}",
            }
        )

    elapsed = time.perf_counter() - started
    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids={**input_ids, "planned_stage": stage_name},
            input_hashes=input_hashes,
            status=status,
            counts={
                "attempts": 0,
                "total_requests": plan.total_requests,
                "cache_hits": plan.cache_hits,
                "live_dispatches_needed": plan.live_dispatches_needed,
                "issues": len(issues),
            },
            elapsed_seconds=elapsed,
            issues=issues,
            artifact_paths={"summary": str(summary_path)},
            config={
                **settings.to_safe_dict(),
                "mode": "dry_run",
                **grading_plan_extra,
                "call_plan": plan.to_dict(),
            },
        ),
        secrets=secrets,
    )
    return exit_code, payload


def run_exam_ingest(
    case_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    expected_total_half_marks: int = 160,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 02 `exam ingest` and emit out/02-exam-intake artifacts."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "02-exam-intake"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        input_ids: dict[str, Any] = {
            "case_dir": str(case_dir),
            "centre_id": manifest.centre_id,
            "exam_id": manifest.exam_id,
            "batch_id": manifest.batch_id,
            "edition": manifest.edition,
            "timezone": manifest.timezone,
        }
        input_hashes: dict[str, str] = {
            "case_json_sha256": sha256_file(case_dir / "case.json"),
        }
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
    except ScoreClickError as exc:
        elapsed = time.perf_counter() - started
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input" if exc.exit_code == EXIT_INVALID_INPUT else "blocked",
                counts={"issues": 1},
                elapsed_seconds=elapsed,
                issues=[{"component": "exam_intake", "code": exc.code, "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return exc.exit_code, payload

    scope = Scope(
        actor_id="cli_exam_ingest",
        centre_id=manifest.centre_id,
        granted_role=Role.TUTOR,
        required_role=Role.TUTOR,
    )

    try:
        with open_services(settings) as services:
            db_status = services.db.check_schema()
            if db_status.status != "ok":
                elapsed = time.perf_counter() - started
                payload = write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        input_hashes=input_hashes,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=elapsed,
                        issues=[
                            {
                                "component": "database",
                                "code": db_status.status,
                                "message": db_status.detail or "database schema is not ready",
                            }
                        ],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )
                return EXIT_BLOCKED_PREREQUISITE, payload

            paper_doc = register_document(
                scope,
                manifest.paper_pdf,
                "paper",
                storage=services.storage,
                db=services.db,
                max_pdf_bytes=settings.limits.max_pdf_bytes,
                max_pdf_pages=settings.limits.max_pdf_pages,
            )
            key_doc = register_document(
                scope,
                manifest.key_pdf,
                "key",
                storage=services.storage,
                db=services.db,
                max_pdf_bytes=settings.limits.max_pdf_bytes,
                max_pdf_pages=settings.limits.max_pdf_pages,
            )
            input_hashes["paper_pdf_sha256"] = paper_doc.sha256
            input_hashes["key_pdf_sha256"] = key_doc.sha256

            profile = RenderProfile()
            paper_pages = render_pages(
                paper_doc,
                profile,
                scope=scope,
                storage=services.storage,
                db=services.db,
            )
            key_pages = render_pages(
                key_doc,
                profile,
                scope=scope,
                storage=services.storage,
                db=services.db,
            )

            exam_draft = read_exam_structure(paper_pages, exam_id=manifest.exam_id)
            key_mapping = map_key_to_questions(exam_draft, key_pages)
            check_report = check_exam_structure(
                exam_draft,
                expected_total_half_marks=expected_total_half_marks,
            )
            revision_id = save_exam_draft_revision(
                services.db,
                scope,
                exam_draft,
                key_mapping,
                check_report,
            )
    except ScoreClickError as exc:
        elapsed = time.perf_counter() - started
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                input_hashes=input_hashes,
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=elapsed,
                issues=[
                    {
                        "component": "exam_intake",
                        "code": exc.code,
                        "message": scrub_text(str(exc), secrets),
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )
        return exc.exit_code, payload
    except Exception as exc:
        elapsed = time.perf_counter() - started
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                input_hashes=input_hashes,
                status="error",
                counts={"issues": 1},
                elapsed_seconds=elapsed,
                issues=[
                    {
                        "component": "exam_intake",
                        "code": "operational_failure",
                        "message": scrub_text(type(exc).__name__, secrets),
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )
        return EXIT_OPERATIONAL_FAILURE, payload

    out_dir.mkdir(parents=True, exist_ok=True)
    draft_path = out_dir / "exam_draft.json"
    mapping_path = out_dir / "key_mapping.json"
    draft_path.write_text(json.dumps(exam_draft.to_dict(), indent=2) + "\n", encoding="utf-8")
    mapping_path.write_text(json.dumps(key_mapping.to_dict(), indent=2) + "\n", encoding="utf-8")

    choice_group_ids = {q.choice_group_id for q in exam_draft.questions if q.choice_group_id}
    issues_list = [i.to_dict() for i in check_report.issues]
    status = "invalid_structure" if check_report.has_errors else "completed"
    exit_code = EXIT_INVALID_INPUT if check_report.has_errors else EXIT_OK
    elapsed = time.perf_counter() - started

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids={
                **input_ids,
                "exam_revision_id": revision_id,
                "paper_document_id": paper_doc.document_id,
                "key_document_id": key_doc.document_id,
            },
            input_hashes=input_hashes,
            status=status,
            counts={
                "paper_pages": len(paper_pages.pages),
                "key_pages": len(key_pages.pages),
                "questions": len(exam_draft.questions),
                "choice_groups": len(choice_group_ids),
                "legal_paths": check_report.legal_path_count,
                "min_path_half_marks": check_report.min_path_half_marks,
                "max_path_half_marks": check_report.max_path_half_marks,
                "key_matched": len(key_mapping.matched_entries),
                "key_unmatched": len(key_mapping.unmatched_entries),
                "questions_missing_key": len(key_mapping.questions_missing_key),
                "issues": len(issues_list),
            },
            elapsed_seconds=elapsed,
            issues=issues_list,
            artifact_paths={
                "summary": str(summary_path),
                "exam_draft": str(draft_path),
                "key_mapping": str(mapping_path),
            },
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return exit_code, payload


def run_rubric_draft(
    case_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 03 `rubric draft` and emit draft + template review files."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "03-rubric-approval"
    intake_dir = case_dir / "out" / "02-exam-intake"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"

    draft_in = intake_dir / "exam_draft.json"
    mapping_in = intake_dir / "key_mapping.json"
    intake_summary_in = intake_dir / "summary.json"

    if not draft_in.is_file() or not mapping_in.is_file():
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="blocked",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[
                    {
                        "component": "rubric",
                        "code": "missing_exam_intake",
                        "message": "Stage 02 exam_draft.json and key_mapping.json are required before drafting rubric",
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return EXIT_BLOCKED_PREREQUISITE, payload

    try:
        input_ids, input_hashes = _load_case_context(case_dir)
        exam_draft = ExamDraft.from_dict(json.loads(draft_in.read_text(encoding="utf-8")))
        key_mapping = KeyMapping.from_dict(json.loads(mapping_in.read_text(encoding="utf-8")))
        input_hashes["exam_draft_sha256"] = sha256_file(draft_in)
        input_hashes["key_mapping_sha256"] = sha256_file(mapping_in)

        exam_revision_id: str | None = None
        if intake_summary_in.is_file():
            intake_sum = json.loads(intake_summary_in.read_text(encoding="utf-8"))
            exam_revision_id = intake_sum.get("input_ids", {}).get("exam_revision_id")
            if exam_revision_id:
                input_ids["exam_revision_id"] = exam_revision_id
    except (ScoreClickError, OSError, json.JSONDecodeError, KeyError, ValueError) as exc:
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "rubric", "code": "invalid_input", "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return EXIT_INVALID_INPUT, payload

    expected_version = 0
    try:
        settings = load_settings(_resolve_default_env(case_dir, env))
        with open_services(settings) as services:
            if services.db.check_schema().status == "ok":
                from sqlalchemy import text

                with services.db.engine.connect() as conn:
                    row = conn.execute(
                        text(
                            "SELECT COALESCE(MAX(version), 0) FROM rubric_revisions "
                            "WHERE centre_id = :cid AND exam_id = :eid"
                        ),
                        {
                            "cid": str(input_ids.get("centre_id") or "local_centre"),
                            "eid": exam_draft.exam_id,
                        },
                    ).first()
                    if row is not None:
                        expected_version = int(row[0])
    except Exception:
        pass

    rubric_draft = draft_criteria(
        exam_draft,
        key_mapping,
        exam_revision_id=exam_revision_id,
        expected_version=expected_version,
    )
    validation = validate_rubric(rubric_draft)

    out_dir.mkdir(parents=True, exist_ok=True)
    draft_path = out_dir / "rubric_draft.json"
    template_path = out_dir / "rubric_review_template.json"
    review_path = case_dir / "rubric-review.json"

    draft_path.write_text(json.dumps(rubric_draft.to_dict(), indent=2) + "\n", encoding="utf-8")
    template_json = json.dumps(rubric_draft.to_review_template(), indent=2) + "\n"
    template_path.write_text(template_json, encoding="utf-8")
    if not review_path.exists():
        review_path.write_text(template_json, encoding="utf-8")

    open_issues_dicts = [i.to_dict() for i in rubric_draft.open_issues]
    status = "needs_review" if open_issues_dicts else "draft_ready"
    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            input_hashes=input_hashes,
            status=status,
            counts={
                "questions": len(rubric_draft.questions),
                "criteria": validation.criterion_count,
                "open_issues": len(open_issues_dicts),
                "min_path_half_marks": validation.min_path_half_marks,
                "max_path_half_marks": validation.max_path_half_marks,
                "issues": len(open_issues_dicts),
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=open_issues_dicts,
            artifact_paths={
                "summary": str(summary_path),
                "rubric_draft": str(draft_path),
                "rubric_review_template": str(template_path),
                "rubric_review": str(review_path),
            },
        ),
    )
    return EXIT_OK, payload


def run_rubric_approve(
    case_dir: Path,
    *,
    review_path: Path,
    tutor: str = "tutor_local",
    env: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 03 `rubric approve` with tutor review resolution and concurrency check."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "03-rubric-approval"
    out_dir = case_dir / "out" / stage
    draft_in = out_dir / "rubric_draft.json"
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    if not draft_in.is_file():
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="blocked",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[
                    {
                        "component": "rubric",
                        "code": "missing_rubric_draft",
                        "message": "Run `scoreclick rubric draft` before approving",
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return EXIT_BLOCKED_PREREQUISITE, payload

    try:
        input_ids, input_hashes = _load_case_context(case_dir)
        draft = RubricDraft.from_dict(json.loads(draft_in.read_text(encoding="utf-8")))
        input_hashes["rubric_draft_sha256"] = sha256_file(draft_in)
        if not review_path.is_file():
            raise InvalidInputError(f"Rubric review file not found: {review_path}")
        input_hashes["rubric_review_sha256"] = sha256_file(review_path)

        edited_draft = apply_rubric_edits(draft, review_path, tutor)
        validation = validate_rubric(edited_draft)
        if validation.has_errors:
            err_dicts = [i.to_dict() for i in validation.issues if i.severity == "error"]
            payload = write_stage_summary(
                summary_path,
                StageSummary(
                    stage=stage,
                    run_id=run_id,
                    input_ids=input_ids,
                    input_hashes=input_hashes,
                    status="invalid_rubric",
                    counts={"issues": len(err_dicts)},
                    elapsed_seconds=time.perf_counter() - started,
                    issues=err_dicts,
                    artifact_paths={"summary": str(summary_path)},
                ),
            )
            return EXIT_INVALID_INPUT, payload

        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
        centre_id = str(input_ids.get("centre_id") or "local_centre")
        scope = Scope(
            actor_id=tutor,
            centre_id=centre_id,
            granted_role=Role.TUTOR,
            required_role=Role.TUTOR,
        )

        with open_services(settings) as services:
            db_status = services.db.check_schema()
            if db_status.status != "ok":
                payload = write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        input_hashes=input_hashes,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[
                            {
                                "component": "database",
                                "code": db_status.status,
                                "message": db_status.detail or "database schema is not ready",
                            }
                        ],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )
                return EXIT_BLOCKED_PREREQUISITE, payload

            revision = approve_rubric(
                scope,
                edited_draft,
                edited_draft.expected_version,
                db=services.db,
                storage=services.storage,
            )
    except ScoreClickError as exc:
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[
                    {
                        "component": "rubric",
                        "code": exc.code,
                        "message": scrub_text(str(exc), secrets),
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )
        return exc.exit_code, payload

    rev_path = out_dir / "rubric_revision.json"
    rev_path.write_text(json.dumps(revision.to_dict(), indent=2) + "\n", encoding="utf-8")

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids={
                **input_ids,
                "rubric_revision_id": revision.rubric_revision_id,
                "rubric_hash": revision.rubric_hash,
                "version": revision.version,
            },
            input_hashes=input_hashes,
            status="approved",
            counts={
                "questions": len(edited_draft.questions),
                "criteria": revision.criterion_count,
                "total_half_marks": revision.total_half_marks,
                "issues": 0,
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths={
                "summary": str(summary_path),
                "rubric_revision": str(rev_path),
            },
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def run_book_index(
    case_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 04 `book index` and emit out/04-textbook-indexing artifacts."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "04-textbook-indexing"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        input_ids: dict[str, Any] = {
            "case_dir": str(case_dir),
            "centre_id": manifest.centre_id,
            "exam_id": manifest.exam_id,
            "edition": manifest.edition,
        }
        input_hashes: dict[str, str] = {
            "case_json_sha256": sha256_file(case_dir / "case.json"),
        }
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
    except ScoreClickError as exc:
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input" if exc.exit_code == EXIT_INVALID_INPUT else "blocked",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "textbook", "code": exc.code, "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return exc.exit_code, payload

    scope = Scope(
        actor_id="cli_book_index",
        centre_id=manifest.centre_id,
        granted_role=Role.OPERATOR,
        required_role=Role.OPERATOR,
    )

    try:
        with open_services(settings) as services:
            db_status = services.db.check_schema()
            if db_status.status != "ok":
                payload = write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        input_hashes=input_hashes,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[
                            {
                                "component": "database",
                                "code": db_status.status,
                                "message": db_status.detail or "database schema is not ready",
                            }
                        ],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )
                return EXIT_BLOCKED_PREREQUISITE, payload

            book_doc = register_document(
                scope,
                manifest.textbook_pdf,
                "textbook",
                storage=services.storage,
                db=services.db,
                max_pdf_bytes=settings.limits.max_pdf_bytes,
                max_pdf_pages=max(settings.limits.max_pdf_pages, 500),
            )
            input_hashes["textbook_pdf_sha256"] = book_doc.sha256
            pages = extract_book_pages(book_doc, scope=scope, storage=services.storage)
            index_rev = build_section_index(
                pages,
                manifest.edition,
                document_id=book_doc.document_id,
                scope=scope,
                db=services.db,
            )
    except ScoreClickError as exc:
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                input_hashes=input_hashes,
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[
                    {
                        "component": "textbook",
                        "code": exc.code,
                        "message": scrub_text(str(exc), secrets),
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )
        return exc.exit_code, payload

    out_dir.mkdir(parents=True, exist_ok=True)
    index_path = out_dir / "book_index.json"
    index_path.write_text(json.dumps(index_rev.to_dict(), indent=2) + "\n", encoding="utf-8")

    ocr_pages = sum(1 for p in pages if p.used_ocr)
    ambiguous_pages = sum(1 for p in pages if p.ambiguous_material)
    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids={
                **input_ids,
                "document_id": book_doc.document_id,
                "index_revision_id": index_rev.index_revision_id,
                "index_hash": index_rev.index_hash,
            },
            input_hashes=input_hashes,
            status="indexed",
            counts={
                "pages": index_rev.page_count,
                "sections": len(index_rev.sections),
                "ocr_pages": ocr_pages,
                "ambiguous_pages": ambiguous_pages,
                "issues": 0,
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths={
                "summary": str(summary_path),
                "book_index": str(index_path),
            },
            config={
                **settings.to_safe_dict(),
                "section_titles": [
                    {
                        "section_id": s.section_id,
                        "title": s.title,
                        "pdf_page_start": s.pdf_page_start,
                        "pdf_page_end": s.pdf_page_end,
                        "printed_page_start": s.printed_page_start,
                        "printed_page_end": s.printed_page_end,
                    }
                    for s in index_rev.sections
                ],
            },
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def run_book_lookup(
    case_dir: Path,
    *,
    query: str,
    concept: str = "",
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 04 `book lookup` against the indexed textbook edition."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "04-textbook-indexing"
    out_dir = case_dir / "out" / stage
    index_path = out_dir / "book_index.json"
    summary_path = out_dir / "summary.json"
    lookup_path = out_dir / "lookup_result.json"

    if not index_path.is_file():
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir), "query": query},
                status="blocked",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[
                    {
                        "component": "textbook",
                        "code": "missing_book_index",
                        "message": "Run `scoreclick book index` before querying",
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return EXIT_BLOCKED_PREREQUISITE, payload

    if not query.strip():
        return EXIT_INVALID_INPUT, {
            "stage": stage,
            "run_id": run_id,
            "status": "invalid_input",
            "issues": [{"component": "textbook", "code": "empty_query", "message": "Query cannot be empty"}],
        }

    index_rev = IndexRevision.from_dict(json.loads(index_path.read_text(encoding="utf-8")))
    sources = retrieve_revision_sources(index_rev, concept or query, query)
    verified_results: list[dict[str, Any]] = []
    for src in sources:
        check = verify_book_reference(
            index_rev,
            ProposedRef(
                edition=index_rev.edition,
                section_id=src.section_id,
                excerpt=src.excerpt,
                pdf_page=src.pdf_page_start,
                printed_page=src.printed_page_start,
            ),
        )
        verified_results.append(
            {
                **src.to_dict(),
                "citation_verified": isinstance(check, VerifiedRef),
            }
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    lookup_payload = {
        "edition": index_rev.edition,
        "index_revision_id": index_rev.index_revision_id,
        "query": query,
        "results": verified_results,
    }
    lookup_path.write_text(json.dumps(lookup_payload, indent=2) + "\n", encoding="utf-8")

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids={
                "case_dir": str(case_dir),
                "edition": index_rev.edition,
                "index_revision_id": index_rev.index_revision_id,
                "query": query,
            },
            input_hashes={"book_index_sha256": sha256_file(index_path)},
            status="completed",
            counts={"matches": len(verified_results), "issues": 0},
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths={
                "summary": str(summary_path),
                "book_index": str(index_path),
                "lookup_result": str(lookup_path),
            },
            config={"lookup_results": verified_results},
        ),
    )
    return EXIT_OK, payload


def run_scripts_ingest(
    case_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    observed_covers: Mapping[str, ObservedCover] | None = None,
    tutor_evidence: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 05 `scripts ingest` and emit out/05-script-intake artifacts."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "05-script-intake"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        input_ids: dict[str, Any] = {
            "case_dir": str(case_dir),
            "centre_id": manifest.centre_id,
            "exam_id": manifest.exam_id,
            "batch_id": manifest.batch_id,
        }
        input_hashes: dict[str, str] = {
            "case_json_sha256": sha256_file(case_dir / "case.json"),
        }
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
    except ScoreClickError as exc:
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input" if exc.exit_code == EXIT_INVALID_INPUT else "blocked",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "script_intake", "code": exc.code, "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return exc.exit_code, payload

    scope = Scope(
        actor_id="cli_scripts_ingest",
        centre_id=manifest.centre_id,
        granted_role=Role.OPERATOR,
        required_role=Role.OPERATOR,
    )

    try:
        with open_services(settings) as services:
            db_status = services.db.check_schema()
            if db_status.status != "ok":
                payload = write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        input_hashes=input_hashes,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[
                            {
                                "component": "database",
                                "code": db_status.status,
                                "message": db_status.detail or "database schema is not ready",
                            }
                        ],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )
                return EXIT_BLOCKED_PREREQUISITE, payload

            roster = load_roster_from_case(case_dir, scope=scope, db=services.db)
            script_inputs = parse_script_manifest(
                scope,
                manifest.scripts_manifest,
                roster,
                case_dir=manifest.case_dir,
            )
            input_hashes["scripts_csv_sha256"] = sha256_file(manifest.scripts_manifest)

            loaded_covers: dict[str, ObservedCover] = dict(observed_covers or {})
            cover_file = case_dir / "cover-evidence.json"
            if not loaded_covers and cover_file.is_file():
                raw_cov = json.loads(cover_file.read_text(encoding="utf-8"))
                if isinstance(raw_cov, dict):
                    for sid, val in raw_cov.items():
                        if isinstance(val, dict):
                            loaded_covers[str(sid)] = ObservedCover(
                                cover_readable=bool(val.get("cover_readable", True)),
                                student_ref=val.get("student_ref"),
                                declared_pages=val.get("declared_pages"),
                                missing_page_suspected=bool(val.get("missing_page_suspected", False)),
                            )

            loaded_tutor_ev: dict[str, str] = dict(tutor_evidence or {})
            ev_file = case_dir / "tutor-evidence.json"
            if not loaded_tutor_ev and ev_file.is_file():
                raw_ev = json.loads(ev_file.read_text(encoding="utf-8"))
                if isinstance(raw_ev, dict):
                    for sid, sref in raw_ev.items():
                        loaded_tutor_ev[str(sid)] = str(sref)

            batch_ctx = BatchContext(
                batch_id=manifest.batch_id,
                replaced_students=frozenset(s.student_ref for s in script_inputs),
            )
            seen_page_hashes: set[str] = set()
            script_pages_list = []
            qualities_by_script: dict[str, list[Any]] = {}
            decisions = []

            for s_in in script_inputs:
                sp = import_script(
                    scope,
                    s_in,
                    storage=services.storage,
                    db=services.db,
                    batch_context=batch_ctx,
                    max_pdf_bytes=settings.limits.max_pdf_bytes,
                    max_pdf_pages=settings.limits.max_pdf_pages,
                )
                script_pages_list.append(sp)
                q_list = [
                    assess_page_quality(
                        pg,
                        scope=scope,
                        storage=services.storage,
                        seen_page_hashes=seen_page_hashes,
                    )
                    for pg in sp.pages
                ]
                qualities_by_script[s_in.script_id] = q_list

            # Re-evaluate cross-student identity conflicts across all imported scripts before binding
            for sp in script_pages_list:
                has_cross_conflict = len(batch_ctx.hash_to_students.get(sp.document.sha256, set())) > 1
                if has_cross_conflict and not sp.identity_conflict:
                    from scoreclick.pipeline.script_intake import ScriptPages as _SP

                    sp = _SP(
                        script_input=sp.script_input,
                        document=sp.document,
                        pages=sp.pages,
                        deduplicated_for_student=sp.deduplicated_for_student,
                        identity_conflict=True,
                        conflicting_students=tuple(
                            sorted(batch_ctx.hash_to_students.get(sp.document.sha256, set()))
                        ),
                        content_conflict_for_student=sp.content_conflict_for_student,
                    )
                dec = validate_script_binding(
                    sp.script_input,
                    sp,
                    loaded_covers.get(sp.script_input.script_id),
                    tutor_evidence=loaded_tutor_ev,
                )
                decisions.append(dec)

            intake_rev = commit_intake(
                manifest.batch_id,
                script_pages_list,
                decisions,
                scope=scope,
                db=services.db,
                exam_id=manifest.exam_id,
                manifest_sha256=input_hashes["scripts_csv_sha256"],
                page_qualities_by_script=qualities_by_script,
                tutor_evidence=loaded_tutor_ev,
            )

            out_dir.mkdir(parents=True, exist_ok=True)
            contact_sheet_path = build_private_contact_sheet(
                script_pages_list,
                out_dir / "contact_sheet.png",
                scope=scope,
                storage=services.storage,
                qualities_by_script=qualities_by_script,
            )
    except ScoreClickError as exc:
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                input_hashes=input_hashes,
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[
                    {
                        "component": "script_intake",
                        "code": exc.code,
                        "message": scrub_text(str(exc), secrets),
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )
        return exc.exit_code, payload

    rev_path = out_dir / "intake_revision.json"
    rev_path.write_text(json.dumps(intake_rev.to_dict(), indent=2) + "\n", encoding="utf-8")

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            input_hashes=input_hashes,
            status=intake_rev.batch_state,
            counts={
                "scripts": len(intake_rev.committed_revisions),
                "pages": sum(len(sp.pages) for sp in script_pages_list),
                "duplicates": intake_rev.deduplicated_count,
                "held_identity_conflicts": intake_rev.held_conflict_count,
                "blocked": intake_rev.blocked_count,
                "invalidated_prior_revisions": len(intake_rev.invalidated_prior_revisions),
                "issues": len(intake_rev.issues),
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=list(intake_rev.issues),
            artifact_paths={
                "summary": str(summary_path),
                "intake_revision": str(rev_path),
                "contact_sheet": str(contact_sheet_path),
            },
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def run_answers_map(
    case_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    ocr_backend: Any | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 06 `answers map` with PaddleOCR checkpoints, mapping, and answer-evidence.jsonl."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "06-answer-mapping"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    exam_draft_path = case_dir / "out" / "02-exam-intake" / "exam_draft.json"
    intake_rev_path = case_dir / "out" / "05-script-intake" / "intake_revision.json"
    secrets: tuple[str, ...] = ()

    if not exam_draft_path.is_file() or not intake_rev_path.is_file():
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="blocked",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[
                    {
                        "component": "answer_mapping",
                        "code": "missing_prerequisites",
                        "message": "Stages 02 (exam_draft.json) and 05 (intake_revision.json) must run before answer mapping",
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return EXIT_BLOCKED_PREREQUISITE, payload

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        exam_draft = ExamDraft.from_dict(json.loads(exam_draft_path.read_text(encoding="utf-8")))
        input_ids: dict[str, Any] = {
            "case_dir": str(case_dir),
            "centre_id": manifest.centre_id,
            "exam_id": manifest.exam_id,
            "batch_id": manifest.batch_id,
        }
        input_hashes: dict[str, str] = {
            "case_json_sha256": sha256_file(case_dir / "case.json"),
            "exam_draft_sha256": sha256_file(exam_draft_path),
            "intake_revision_sha256": sha256_file(intake_rev_path),
        }
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
    except ScoreClickError as exc:
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input" if exc.exit_code == EXIT_INVALID_INPUT else "blocked",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "answer_mapping", "code": exc.code, "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return exc.exit_code, payload

    scope = Scope(
        actor_id="cli_answers_map",
        centre_id=manifest.centre_id,
        granted_role=Role.OPERATOR,
        required_role=Role.OPERATOR,
    )
    profile = RenderProfile()

    try:
        with open_services(settings) as services:
            if services.db.check_schema().status != "ok":
                payload = write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        input_hashes=input_hashes,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[
                            {
                                "component": "database",
                                "code": "schema_not_ready",
                                "message": "Database schema is not initialized",
                            }
                        ],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )
                return EXIT_BLOCKED_PREREQUISITE, payload

            from sqlalchemy import text

            with services.db.engine.connect() as conn:
                script_rows = conn.execute(
                    text(
                        "SELECT sr.script_revision_id, sr.script_id, sr.student_ref, sr.document_id, "
                        "sr.content_sha256, sr.expected_pages, sr.page_qualities_json, d.blob_key, "
                        "d.byte_size, d.page_count, d.original_filename "
                        "FROM script_revisions sr "
                        "JOIN documents d ON d.document_id = sr.document_id "
                        "WHERE sr.centre_id = :cid AND sr.batch_id = :bid AND sr.is_current = TRUE "
                        "ORDER BY sr.script_id"
                    ),
                    {"cid": manifest.centre_id, "bid": manifest.batch_id},
                ).mappings().all()

            from scoreclick.pipeline.exam_intake import DocumentRef

            evidence_records: list[AnswerEvidence] = []
            mapped_summaries: list[dict[str, Any]] = []
            total_pages_ocr = 0
            checkpoints_reused = 0
            total_regions = 0
            ambiguous_groups_count = 0
            needs_review_count = 0
            confirmed_blank_count = 0
            overlay_paths: list[str] = []

            for sr in script_rows:
                doc_ref = DocumentRef(
                    document_id=str(sr["document_id"]),
                    centre_id=manifest.centre_id,
                    kind="script",
                    sha256=str(sr["content_sha256"]),
                    byte_size=int(sr["byte_size"]),
                    page_count=int(sr["page_count"]),
                    blob_key=str(sr["blob_key"]),
                    original_filename=str(sr["original_filename"]),
                    reused=True,
                )
                page_manifest = render_pages(
                    doc_ref,
                    profile,
                    scope=scope,
                    storage=services.storage,
                    db=services.db,
                )
                s_in = ScriptInput(
                    script_id=str(sr["script_id"]),
                    student_ref=str(sr["student_ref"]),
                    relative_pdf_path="",
                    pdf_path=Path(str(sr["original_filename"])),
                    expected_pages=sr["expected_pages"],
                )
                sp = ScriptPages(
                    script_input=s_in,
                    document=doc_ref,
                    pages=page_manifest.pages,
                )

                raw_pqs = sr["page_qualities_json"] or []
                pq_map: dict[int, PageQuality] = {}
                for raw_pq in raw_pqs:
                    pq_obj = PageQuality(
                        page_number=int(raw_pq["page_number"]),
                        page_sha256=str(raw_pq["page_sha256"]),
                        unreadable=bool(raw_pq["unreadable"]),
                        clipped=bool(raw_pq["clipped"]),
                        rotated=bool(raw_pq["rotated"]),
                        blank_looking=bool(raw_pq["blank_looking"]),
                        duplicate_candidate=bool(raw_pq["duplicate_candidate"]),
                        flags=tuple(str(f) for f in raw_pq.get("flags", [])),
                        metrics=dict(raw_pq.get("metrics", {})),
                    )
                    pq_map[pq_obj.page_number] = pq_obj

                page_ocrs = []
                for pg in sp.pages:
                    po = run_paddleocr_page(
                        pg,
                        profile,
                        scope=scope,
                        storage=services.storage,
                        db=services.db,
                        ocr_backend=ocr_backend,
                        content_sha256=doc_ref.sha256,
                    )
                    page_ocrs.append(po)
                    total_pages_ocr += 1
                    if po.reused_checkpoint:
                        checkpoints_reused += 1

                regions = detect_answer_regions(
                    sp,
                    page_ocrs=page_ocrs,
                    scope=scope,
                    storage=services.storage,
                )
                total_regions += len(regions)
                candidates = propose_question_matches(regions, exam_draft)
                ans_map = assemble_answer_regions(
                    candidates,
                    exam_draft,
                    script_id=s_in.script_id,
                )
                ans_map = finalize_answer_map_dispositions(
                    ans_map,
                    exam_draft,
                    pq_map,
                )

                ambiguous_groups_count += len(ans_map.ambiguous_choice_groups)
                for disp in ans_map.dispositions.values():
                    if disp == AnswerDisposition.NEEDS_REVIEW:
                        needs_review_count += 1
                    elif disp == AnswerDisposition.CONFIRMED_BLANK:
                        confirmed_blank_count += 1

                script_evidence = build_answer_evidence_json(
                    ans_map,
                    page_ocrs,
                    script_ref=s_in.script_id,
                    exam=exam_draft,
                    page_qualities=pq_map,
                )
                evidence_records.extend(script_evidence)

                ev_blob_key = f"evidence/{s_in.script_id}/answer-evidence.jsonl"
                ev_jsonl_text = "".join(
                    json.dumps(rec.to_dict(), sort_keys=False) + "\n"
                    for rec in script_evidence
                )
                services.storage.write_bytes(scope, ev_blob_key, ev_jsonl_text.encode("utf-8"))

                map_rev = save_answer_map_revision(
                    services.db,
                    scope,
                    manifest.batch_id,
                    str(sr["script_revision_id"]),
                    ans_map,
                    evidence_blob_key=ev_blob_key,
                )
                written_overlays = render_mapping_overlays(
                    sp,
                    ans_map,
                    out_dir / "overlays",
                    scope=scope,
                    storage=services.storage,
                )
                overlay_paths.extend(str(p) for p in written_overlays)
                mapped_summaries.append(
                    {
                        "map_revision_id": map_rev.map_revision_id,
                        "script_id": s_in.script_id,
                        "version": map_rev.version,
                        "mapped_questions": len(ans_map.answers_by_question),
                        "ambiguous_choice_groups": list(ans_map.ambiguous_choice_groups),
                    }
                )
    except ScoreClickError as exc:
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                input_hashes=input_hashes,
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[
                    {
                        "component": "answer_mapping",
                        "code": exc.code,
                        "message": scrub_text(str(exc), secrets),
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )
        return exc.exit_code, payload

    out_dir.mkdir(parents=True, exist_ok=True)
    evidence_path = out_dir / "answer-evidence.jsonl"
    evidence_path.write_text(
        "".join(json.dumps(rec.to_dict()) + "\n" for rec in evidence_records),
        encoding="utf-8",
    )
    maps_path = out_dir / "answer_maps.json"
    maps_path.write_text(json.dumps(mapped_summaries, indent=2) + "\n", encoding="utf-8")

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            input_hashes=input_hashes,
            status="mapped",
            counts={
                "scripts_mapped": len(mapped_summaries),
                "pages_ocr": total_pages_ocr,
                "checkpoints_reused": checkpoints_reused,
                "regions_detected": total_regions,
                "evidence_records": len(evidence_records),
                "ambiguous_choice_groups": ambiguous_groups_count,
                "needs_review_dispositions": needs_review_count,
                "confirmed_blank_dispositions": confirmed_blank_count,
                "overlays_rendered": len(overlay_paths),
                "issues": 0,
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths={
                "summary": str(summary_path),
                "answer_evidence_jsonl": str(evidence_path),
                "answer_maps": str(maps_path),
                "overlays_dir": str(out_dir / "overlays"),
            },
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def _load_split_assignments(case_dir: Path, gold_exams: tuple[str, ...]) -> dict[str, str]:
    split_file = case_dir / "extraction-split.json"
    if split_file.is_file():
        raw = json.loads(split_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise InvalidInputError("extraction-split.json must map exam_id -> 'development' or 'holdout'")
        return {str(k): str(v) for k, v in raw.items()}
    return {eid: "development" for eid in gold_exams}


def run_extraction_plan(
    case_dir: Path,
    *,
    split_name: str = "development",
    dry_run: bool = True,
    env: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 06A `extraction plan` without live provider dispatch."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "06A-extraction-acceptance-test"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    if not dry_run:
        return EXIT_INVALID_INPUT, {
            "stage": stage,
            "run_id": run_id,
            "status": "invalid_input",
            "issues": [{"component": "extraction", "code": "dry_run_required", "message": "Pass --dry-run to extraction plan"}],
        }

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        labels_path = case_dir / "extraction-reference.jsonl"
        gold = load_extraction_reference(manifest, labels_path)
        assignments = _load_split_assignments(case_dir, gold.exam_ids)
        split = create_extraction_split(gold, assignments)
        records = split.get_records(split_name)
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
    except ScoreClickError as exc:
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir), "split": split_name},
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"attempts": 0, "issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "extraction", "code": exc.code, "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return exc.exit_code, payload

    scope = Scope(
        actor_id="cli_extraction_plan",
        centre_id=manifest.centre_id,
        granted_role=Role.OPERATOR,
        required_role=Role.OPERATOR,
    )
    rate_card = RateCard(
        revision="rc-ext-v1",
        provider_alias=settings.provider_alias,
        model_name="gemini-vision",
        input_micro_usd_per_1k_tokens=150,
        output_micro_usd_per_1k_tokens=600,
        image_micro_usd_per_image=250,
    )
    policy = GatewayPolicy(
        run_id=run_id,
        centre_id=manifest.centre_id,
        max_paid_calls=settings.limits.max_paid_calls,
        max_cost_micro_usd=settings.limits.max_cost_micro_usd,
        rate_card=rate_card,
    )

    requests: list[ProviderRequest] = []
    for rec in records:
        if rec.question_type in {"equation", "diagram"} or rec.legibility in {"ambiguous", "unreadable"}:
            requests.append(
                ProviderRequest(
                    stage="extraction",
                    request_claim=f"ext06A:{rec.exam_id}:{rec.script_id}:{rec.question_id}",
                    input_hashes={"script_id": rec.script_id, "question_id": rec.question_id},
                    preprocessing_revision="prep_v1",
                    provider_alias=settings.provider_alias,
                    model_name="gemini-vision",
                    prompt_revision="ext_06a_v1",
                    schema_revision="ext_record_v1",
                    payload={"question_id": rec.question_id},
                    rubric_revision=None,
                    script_id=rec.script_id,
                    input_tokens_bound=1100,
                    output_tokens_bound=300,
                    image_count_bound=max(1, len(rec.crop_refs)),
                )
            )

    with open_services(settings) as services:
        plan = plan_provider_calls(requests, policy, scope=scope, storage=services.storage)

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids={
                "case_dir": str(case_dir),
                "centre_id": manifest.centre_id,
                "split": split_name,
            },
            input_hashes={"extraction_reference_sha256": sha256_file(case_dir / "extraction-reference.jsonl")},
            status="planned",
            counts={
                "attempts": 0,
                "records_in_split": len(records),
                "total_requests": plan.total_requests,
                "cache_hits": plan.cache_hits,
                "live_dispatches_needed": plan.live_dispatches_needed,
                "issues": 0,
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths={"summary": str(summary_path)},
            config={**settings.to_safe_dict(), "mode": "dry_run", "call_plan": plan.to_dict()},
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def run_extraction_evaluate(
    case_dir: Path,
    *,
    split_name: str,
    mode: str,
    max_paid_calls: int | None = None,
    max_cost_micro_usd: int | None = None,
    acceptance_policy: AcceptancePolicy | None = None,
    local_ocr_by_strategy: Mapping[str, Any] | None = None,
    adjudication_decisions: Mapping[str, Mapping[str, Any]] | None = None,
    review_minutes_by_strategy: Mapping[str, float] | None = None,
    adapter_override: Any | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 06A `extraction evaluate` and check the extraction acceptance gate."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "06A-extraction-acceptance-test"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    try:
        exec_mode = ExecutionMode(mode.strip().lower())
    except ValueError:
        return EXIT_INVALID_INPUT, {
            "stage": stage,
            "run_id": run_id,
            "status": "invalid_input",
            "issues": [{"component": "extraction", "code": "invalid_mode", "message": f"Invalid mode: {mode!r}"}],
        }

    if exec_mode == ExecutionMode.LIVE:
        if max_paid_calls is None or max_paid_calls <= 0 or max_cost_micro_usd is None or max_cost_micro_usd <= 0:
            payload = write_stage_summary(
                summary_path,
                StageSummary(
                    stage=stage,
                    run_id=run_id,
                    input_ids={"case_dir": str(case_dir), "split": split_name},
                    status="blocked",
                    counts={"issues": 1},
                    elapsed_seconds=time.perf_counter() - started,
                    issues=[
                        {
                            "component": "extraction",
                            "code": "positive_budget_required",
                            "message": "Live extraction evaluation requires positive --max-paid-calls and --max-cost-micro-usd",
                        }
                    ],
                    artifact_paths={"summary": str(summary_path)},
                ),
            )
            return EXIT_BLOCKED_PREREQUISITE, payload

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        labels_path = case_dir / "extraction-reference.jsonl"
        gold = load_extraction_reference(manifest, labels_path)
        assignments = _load_split_assignments(case_dir, gold.exam_ids)
        split = create_extraction_split(gold, assignments)
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
    except ScoreClickError as exc:
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir), "split": split_name},
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "extraction", "code": exc.code, "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return exc.exit_code, payload

    scope = Scope(
        actor_id="cli_extraction_eval",
        centre_id=manifest.centre_id,
        granted_role=Role.TUTOR,
        required_role=Role.TUTOR,
    )
    approved_rubric: RubricDraft | None = None
    rubric_file = case_dir / "out" / "03-rubric-approval" / "rubric_draft.json"
    if rubric_file.is_file():
        approved_rubric = RubricDraft.from_dict(json.loads(rubric_file.read_text(encoding="utf-8")))

    rate_card = RateCard(
        revision="rc-ext-v1",
        provider_alias=settings.provider_alias,
        model_name="gemini-vision",
        input_micro_usd_per_1k_tokens=150,
        output_micro_usd_per_1k_tokens=600,
        image_micro_usd_per_image=250,
    )
    policy = GatewayPolicy(
        run_id=run_id,
        centre_id=manifest.centre_id,
        max_paid_calls=max_paid_calls if max_paid_calls is not None else settings.limits.max_paid_calls,
        max_cost_micro_usd=max_cost_micro_usd if max_cost_micro_usd is not None else settings.limits.max_cost_micro_usd,
        rate_card=rate_card,
    )

    try:
        with open_services(settings) as services:
            if services.db.check_schema().status != "ok":
                return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids={"case_dir": str(case_dir), "split": split_name},
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[{"component": "database", "code": "schema_not_ready", "message": "Database schema not initialized"}],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )

            report = evaluate_extraction_variants(
                split,
                ["paddleocr_page", "paddleocr_plus_vision"],
                policy,
                split_name=split_name,
                mode=exec_mode,
                approved_rubric=approved_rubric,
                local_ocr_by_strategy=local_ocr_by_strategy,
                adjudication_decisions=adjudication_decisions,
                review_minutes_by_strategy=review_minutes_by_strategy,
                scope=scope,
                db=services.db,
                storage=services.storage,
                adapter=adapter_override or services.provider,
            )
            gate_policy = acceptance_policy or AcceptancePolicy()
            gate = check_extraction_gate(report, gate_policy)
            eval_run_id = save_extraction_evaluation(
                services.db, scope, report, gate, exam_id=manifest.exam_id
            )
    except ScoreClickError as exc:
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir), "split": split_name},
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "extraction", "code": exc.code, "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )
        return exc.exit_code, payload

    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / f"extraction_report_{split_name}.json"
    report_path.write_text(
        json.dumps({"eval_run_id": eval_run_id, "report": report.to_dict(), "gate": gate.to_dict()}, indent=2) + "\n",
        encoding="utf-8",
    )

    primary_metrics = report.strategies.get(gate.strategy_checked)
    exit_code = EXIT_OK if gate.passed else EXIT_BLOCKED_PREREQUISITE
    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids={
                "case_dir": str(case_dir),
                "centre_id": manifest.centre_id,
                "split": split_name,
                "mode": exec_mode.value,
                "eval_run_id": eval_run_id,
            },
            input_hashes={"extraction_reference_sha256": sha256_file(case_dir / "extraction-reference.jsonl")},
            status=gate.status,
            counts={
                "scripts": report.script_count,
                "items": primary_metrics.total_items if primary_metrics else 0,
                "paid_attempts": primary_metrics.paid_attempts if primary_metrics else 0,
                "cost_micro_usd": primary_metrics.cost_micro_usd if primary_metrics else 0,
                "unflagged_critical_errors": primary_metrics.unflagged_critical_errors if primary_metrics else 0,
                "blockers": len(gate.blockers),
                "unverified_types": len(gate.unverified_question_types),
                "issues": len(gate.blockers),
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[{"component": "extraction_gate", "code": "gate_blocked", "message": b} for b in gate.blockers],
            artifact_paths={
                "summary": str(summary_path),
                "extraction_report": str(report_path),
            },
            config={
                **settings.to_safe_dict(),
                "report": report.to_dict(),
                "gate": gate.to_dict(),
            },
        ),
        secrets=secrets,
    )
    return exit_code, payload


def run_grade_run(
    case_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    mode: str = "auto",
    adapter_override: Any | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 07 `grade run` and emit out/07-criterion-grading artifacts."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "07-criterion-grading"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    exam_draft_path = case_dir / "out" / "02-exam-intake" / "exam_draft.json"
    rubric_rev_path = case_dir / "out" / "03-rubric-approval" / "rubric_revision.json"
    rubric_draft_path = case_dir / "out" / "03-rubric-approval" / "rubric_draft.json"
    evidence_path = case_dir / "out" / "06-answer-mapping" / "answer-evidence.jsonl"

    if (
        not exam_draft_path.is_file()
        or not rubric_rev_path.is_file()
        or not evidence_path.is_file()
    ):
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="blocked",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[
                    {
                        "component": "grading",
                        "code": "missing_prerequisites",
                        "message": "Stages 02, 03 (approved rubric), and 06 (answer-evidence.jsonl) must run before grading",
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return EXIT_BLOCKED_PREREQUISITE, payload

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        exam_draft = ExamDraft.from_dict(json.loads(exam_draft_path.read_text(encoding="utf-8")))
        rubric_rev_meta = json.loads(rubric_rev_path.read_text(encoding="utf-8"))
        rubric_rev_id = str(rubric_rev_meta["rubric_revision_id"])
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
        mode_norm = mode.strip().lower()
        requested_mode = None if mode_norm == "auto" else ExecutionMode(mode_norm)
    except (ScoreClickError, KeyError, ValueError, json.JSONDecodeError) as exc:
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "grading", "code": "invalid_input", "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return EXIT_INVALID_INPUT, payload

    scope = Scope(
        actor_id="cli_grade_run",
        centre_id=manifest.centre_id,
        granted_role=Role.OPERATOR,
        required_role=Role.OPERATOR,
    )
    input_ids = {
        "case_dir": str(case_dir),
        "centre_id": manifest.centre_id,
        "exam_id": manifest.exam_id,
        "batch_id": manifest.batch_id,
        "rubric_revision_id": rubric_rev_id,
    }
    input_hashes = {
        "exam_draft_sha256": sha256_file(exam_draft_path),
        "rubric_revision_sha256": sha256_file(rubric_rev_path),
        "answer_evidence_sha256": sha256_file(evidence_path),
    }

    try:
        with open_services(settings) as services:
            provider = adapter_override or services.provider
            if requested_mode is None:
                exec_mode = (
                    ExecutionMode.LIVE
                    if settings.limits.max_paid_calls > 0 and provider.live_capable
                    else ExecutionMode.DRY_RUN
                )
            else:
                exec_mode = requested_mode
            if services.db.check_schema().status != "ok":
                return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        input_hashes=input_hashes,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[{"component": "database", "code": "schema_not_ready", "message": "Database schema not initialized"}],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )

            from sqlalchemy import text

            with services.db.engine.connect() as conn:
                rub_row = conn.execute(
                    text(
                        "SELECT rubric_json FROM rubric_revisions "
                        "WHERE rubric_revision_id = :rrid AND centre_id = :cid"
                    ),
                    {"rrid": rubric_rev_id, "cid": manifest.centre_id},
                ).first()
                if rub_row is not None:
                    rubric_obj = RubricDraft.from_dict(rub_row[0])
                elif rubric_draft_path.is_file():
                    rubric_obj = RubricDraft.from_dict(
                        json.loads(rubric_draft_path.read_text(encoding="utf-8"))
                    )
                else:
                    return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                        summary_path,
                        StageSummary(
                            stage=stage,
                            run_id=run_id,
                            input_ids=input_ids,
                            input_hashes=input_hashes,
                            status="blocked",
                            counts={"issues": 1},
                            elapsed_seconds=time.perf_counter() - started,
                            issues=[{"component": "grading", "code": "missing_rubric", "message": f"Approved rubric '{rubric_rev_id}' not found"}],
                            artifact_paths={"summary": str(summary_path)},
                        ),
                        secrets=secrets,
                    )

                script_rows = conn.execute(
                    text(
                        "SELECT sr.script_revision_id, sr.script_id, am.map_json "
                        "FROM script_revisions sr "
                        "JOIN answer_map_revisions am ON am.script_revision_id = sr.script_revision_id AND am.is_current = TRUE "
                        "WHERE sr.centre_id = :cid AND sr.batch_id = :bid AND sr.is_current = TRUE "
                        "ORDER BY sr.script_id"
                    ),
                    {"cid": manifest.centre_id, "bid": manifest.batch_id},
                ).mappings().all()

            from scoreclick.pipeline.answer_mapping import AnswerMap

            evidence_by_script: dict[str, dict[str, AnswerEvidence]] = {}
            for raw_ln in evidence_path.read_text(encoding="utf-8").splitlines():
                if not raw_ln.strip():
                    continue
                obj = json.loads(raw_ln)
                regs = tuple(
                    EvidenceRegion(
                        region_id=str(r["region_id"]),
                        page=int(r["page"]),
                        polygon=tuple((float(p[0]), float(p[1])) for p in r.get("polygon", [])),
                        bbox=tuple(float(x) for x in r["bbox"]),  # type: ignore[arg-type]
                        line_text=str(r.get("line_text", "")),
                        confidence=float(r.get("confidence", 0.0)),
                        kind=str(r.get("kind", "text")),
                    )
                    for r in obj.get("regions", [])
                )
                ev = AnswerEvidence(
                    schema_version=str(obj.get("schema_version", "1.0")),
                    script_ref=str(obj["script_ref"]),
                    answer_id=str(obj["answer_id"]),
                    question_id=str(obj["question_id"]),
                    answer_type=str(obj["answer_type"]),
                    status=str(obj["status"]),
                    raw_ocr_text=str(obj.get("raw_ocr_text", "")),
                    regions=regs,
                    crop_refs=tuple(str(c) for c in obj.get("crop_refs", [])),
                    uncertainty_flags=tuple(str(f) for f in obj.get("uncertainty_flags", [])),
                )
                evidence_by_script.setdefault(ev.script_ref, {})[ev.question_id] = ev

            q_by_id = {q.question_id: q for q in exam_draft.questions}
            q_rubric_by_id = {qr.question_id: qr for qr in rubric_obj.questions}

            rate_card = RateCard(
                revision="rc-grade-v1",
                provider_alias=settings.provider_alias,
                model_name="gemini-2.5-flash",
                input_micro_usd_per_1k_tokens=150,
                output_micro_usd_per_1k_tokens=600,
                image_micro_usd_per_image=250,
            )
            policy = GatewayPolicy(
                run_id=run_id,
                centre_id=manifest.centre_id,
                max_paid_calls=settings.limits.max_paid_calls,
                max_cost_micro_usd=settings.limits.max_cost_micro_usd,
                rate_card=rate_card,
            )

            script_grade_outputs: list[dict[str, Any]] = []
            total_drafts = 0
            total_scored = 0
            total_review = 0
            total_validation_issues = 0
            provisional_scripts = 0

            for sr in script_rows:
                srev_id = str(sr["script_revision_id"])
                sid = str(sr["script_id"])
                ans_map = AnswerMap.from_dict(sr["map_json"])
                script_ev_map = evidence_by_script.get(sid, {})
                all_drafts: list[CriterionDraft] = []

                for q in exam_draft.questions:
                    qrub = q_rubric_by_id.get(q.question_id)
                    if qrub is None:
                        continue
                    ev = script_ev_map.get(q.question_id)
                    if ev is None:
                        ev = AnswerEvidence(
                            schema_version="1.0",
                            script_ref=sid,
                            answer_id=f"ans_{sid}_{q.question_id}",
                            question_id=q.question_id,
                            answer_type="theory",
                            status="missing",
                            raw_ocr_text="",
                            regions=(),
                            crop_refs=(),
                        )
                    g_in = build_grading_input(
                        q,
                        qrub,
                        ev,
                        scope=scope,
                        storage=services.storage,
                    )
                    obs = read_answer_evidence(
                        g_in,
                        provider=adapter_override or services.provider,
                        scope=scope,
                        policy=policy,
                        db=services.db,
                        storage=services.storage,
                        mode=exec_mode,
                    )

                    if ev.answer_type == "mcq":
                        q_drafts = assess_objective(q, obs, qrub)
                    elif ev.answer_type == "numerical":
                        q_drafts = assess_numerical(q, obs, qrub)
                    elif ev.answer_type == "equation":
                        q_drafts = assess_equation(q, obs, qrub)
                    elif ev.answer_type == "diagram":
                        q_drafts = assess_diagram(
                            q,
                            ev.crop_refs,
                            qrub,
                            provider=adapter_override or services.provider,
                            observations=obs,
                            scope=scope,
                            policy=policy,
                            db=services.db,
                            storage=services.storage,
                            mode=exec_mode,
                        )
                    else:
                        q_drafts = assess_theory(q, obs, qrub)
                    all_drafts.extend(q_drafts)

                val_issues = validate_criterion_drafts(all_drafts, rubric_obj, ans_map)
                total_validation_issues += len(val_issues)
                score_draft = aggregate_marks(all_drafts, rubric_obj)
                score_draft_id = persist_grading_results(
                    services.db,
                    scope,
                    batch_id=manifest.batch_id,
                    script_revision_id=srev_id,
                    rubric_revision_id=rubric_rev_id,
                    drafts=all_drafts,
                    score_draft=score_draft,
                )

                total_drafts += len(all_drafts)
                total_scored += sum(1 for d in all_drafts if d.status == "scored")
                total_review += sum(1 for d in all_drafts if d.status != "scored")
                if score_draft.provisional:
                    provisional_scripts += 1

                script_grade_outputs.append(
                    {
                        "script_id": sid,
                        "script_revision_id": srev_id,
                        "score_draft_id": score_draft_id,
                        "score_draft": score_draft.to_dict(),
                        "criterion_drafts": [d.to_dict() for d in all_drafts],
                        "validation_issues": [vi.to_dict() for vi in val_issues],
                    }
                )
    except ScoreClickError as exc:
        return exc.exit_code, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                input_hashes=input_hashes,
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "grading", "code": exc.code, "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    drafts_path = out_dir / "grade_drafts.json"
    drafts_path.write_text(json.dumps(script_grade_outputs, indent=2) + "\n", encoding="utf-8")

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            input_hashes=input_hashes,
            status="graded",
            counts={
                "scripts_graded": len(script_grade_outputs),
                "criterion_drafts": total_drafts,
                "scored_criteria": total_scored,
                "pending_or_review_criteria": total_review,
                "provisional_scripts": provisional_scripts,
                "validation_issues": total_validation_issues,
                "issues": total_validation_issues,
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths={
                "summary": str(summary_path),
                "grade_drafts": str(drafts_path),
            },
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def run_grade_verify(
    case_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    mode: str = "auto",
    deadline_seconds: float | None = None,
    adapter_override: Any | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 08 `grade verify` and emit out/08-verification-and-routing artifacts."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "08-verification-and-routing"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    exam_draft_path = case_dir / "out" / "02-exam-intake" / "exam_draft.json"
    rubric_rev_path = case_dir / "out" / "03-rubric-approval" / "rubric_revision.json"
    rubric_draft_path = case_dir / "out" / "03-rubric-approval" / "rubric_draft.json"
    evidence_path = case_dir / "out" / "06-answer-mapping" / "answer-evidence.jsonl"

    if not exam_draft_path.is_file() or not rubric_rev_path.is_file():
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="blocked",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[
                    {
                        "component": "verification",
                        "code": "missing_prerequisites",
                        "message": "Stages 02 and 03 (approved rubric) must run before verification",
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
            ),
        )
        return EXIT_BLOCKED_PREREQUISITE, payload

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        exam_draft = ExamDraft.from_dict(json.loads(exam_draft_path.read_text(encoding="utf-8")))
        rubric_rev_meta = json.loads(rubric_rev_path.read_text(encoding="utf-8"))
        rubric_rev_id = str(rubric_rev_meta["rubric_revision_id"])
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
        mode_norm = mode.strip().lower()
        requested_mode = None if mode_norm == "auto" else ExecutionMode(mode_norm)
    except (ScoreClickError, KeyError, ValueError, json.JSONDecodeError) as exc:
        return EXIT_INVALID_INPUT, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "verification", "code": "invalid_input", "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    scope = Scope(
        actor_id="cli_grade_verify",
        centre_id=manifest.centre_id,
        granted_role=Role.OPERATOR,
        required_role=Role.OPERATOR,
    )
    input_ids = {
        "case_dir": str(case_dir),
        "centre_id": manifest.centre_id,
        "exam_id": manifest.exam_id,
        "batch_id": manifest.batch_id,
        "rubric_revision_id": rubric_rev_id,
    }
    input_hashes: dict[str, str] = {
        "exam_draft_sha256": sha256_file(exam_draft_path),
        "rubric_revision_sha256": sha256_file(rubric_rev_path),
    }
    if evidence_path.is_file():
        input_hashes["answer_evidence_sha256"] = sha256_file(evidence_path)

    try:
        with open_services(settings) as services:
            provider = adapter_override or services.provider
            if requested_mode is None:
                exec_mode = (
                    ExecutionMode.LIVE
                    if settings.limits.max_paid_calls > 0 and provider.live_capable
                    else ExecutionMode.DRY_RUN
                )
            else:
                exec_mode = requested_mode

            if services.db.check_schema().status != "ok":
                return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        input_hashes=input_hashes,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[{"component": "database", "code": "schema_not_ready", "message": "Database schema not initialized"}],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )

            from sqlalchemy import text

            with services.db.engine.connect() as conn:
                rub_row = conn.execute(
                    text(
                        "SELECT rubric_json FROM rubric_revisions "
                        "WHERE rubric_revision_id = :rrid AND centre_id = :cid"
                    ),
                    {"rrid": rubric_rev_id, "cid": manifest.centre_id},
                ).first()
                if rub_row is not None:
                    rubric_obj = RubricDraft.from_dict(rub_row[0])
                elif rubric_draft_path.is_file():
                    rubric_obj = RubricDraft.from_dict(
                        json.loads(rubric_draft_path.read_text(encoding="utf-8"))
                    )
                else:
                    return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                        summary_path,
                        StageSummary(
                            stage=stage,
                            run_id=run_id,
                            input_ids=input_ids,
                            input_hashes=input_hashes,
                            status="blocked",
                            counts={"issues": 1},
                            elapsed_seconds=time.perf_counter() - started,
                            issues=[{"component": "verification", "code": "missing_rubric", "message": f"Approved rubric '{rubric_rev_id}' not found"}],
                            artifact_paths={"summary": str(summary_path)},
                        ),
                        secrets=secrets,
                    )

                script_rows = conn.execute(
                    text(
                        "SELECT sr.script_revision_id, sr.script_id, sr.binding_status, sr.blocks_release, "
                        "sr.page_count, sr.expected_pages, sr.page_qualities_json, sr.binding_decision_json, "
                        "am.map_json "
                        "FROM script_revisions sr "
                        "LEFT JOIN answer_map_revisions am "
                        "ON am.script_revision_id = sr.script_revision_id AND am.is_current = TRUE "
                        "WHERE sr.centre_id = :cid AND sr.batch_id = :bid AND sr.is_current = TRUE "
                        "ORDER BY sr.script_id"
                    ),
                    {"cid": manifest.centre_id, "bid": manifest.batch_id},
                ).mappings().all()

            from scoreclick.pipeline.answer_mapping import AnswerMap

            evidence_by_script: dict[str, dict[str, AnswerEvidence]] = {}
            if evidence_path.is_file():
                for raw_ln in evidence_path.read_text(encoding="utf-8").splitlines():
                    if not raw_ln.strip():
                        continue
                    obj = json.loads(raw_ln)
                    regs = tuple(
                        EvidenceRegion(
                            region_id=str(r["region_id"]),
                            page=int(r["page"]),
                            polygon=tuple((float(p[0]), float(p[1])) for p in r.get("polygon", [])),
                            bbox=tuple(float(x) for x in r["bbox"]),  # type: ignore[arg-type]
                            line_text=str(r.get("line_text", "")),
                            confidence=float(r.get("confidence", 0.0)),
                            kind=str(r.get("kind", "text")),
                        )
                        for r in obj.get("regions", [])
                    )
                    ev = AnswerEvidence(
                        schema_version=str(obj.get("schema_version", "1.0")),
                        script_ref=str(obj["script_ref"]),
                        answer_id=str(obj["answer_id"]),
                        question_id=str(obj["question_id"]),
                        answer_type=str(obj["answer_type"]),
                        status=str(obj["status"]),
                        raw_ocr_text=str(obj.get("raw_ocr_text", "")),
                        regions=regs,
                        crop_refs=tuple(str(c) for c in obj.get("crop_refs", [])),
                        uncertainty_flags=tuple(str(f) for f in obj.get("uncertainty_flags", [])),
                    )
                    evidence_by_script.setdefault(ev.script_ref, {})[ev.question_id] = ev

            q_by_id = {q.question_id: q for q in exam_draft.questions}
            q_rubric_by_id = {qr.question_id: qr for qr in rubric_obj.questions}

            rate_card = RateCard(
                revision="rc-verify-v1",
                provider_alias=settings.provider_alias,
                model_name="gemini-2.5-flash",
                input_micro_usd_per_1k_tokens=150,
                output_micro_usd_per_1k_tokens=600,
                image_micro_usd_per_image=250,
            )
            policy = GatewayPolicy(
                run_id=run_id,
                centre_id=manifest.centre_id,
                max_paid_calls=settings.limits.max_paid_calls,
                max_cost_micro_usd=settings.limits.max_cost_micro_usd,
                rate_card=rate_card,
            )
            routing_policy = RoutingPolicy()

            all_review_items = []
            script_reports: list[dict[str, Any]] = []
            total_signals = 0
            total_second_reads = 0
            total_blockers = 0
            blocked_scripts = 0

            for sr in script_rows:
                srev_id = str(sr["script_revision_id"])
                sid = str(sr["script_id"])
                ans_map = AnswerMap.from_dict(sr["map_json"]) if sr["map_json"] is not None else None
                script_ev_map = evidence_by_script.get(sid, {})

                with services.db.engine.connect() as conn:
                    draft_rows = conn.execute(
                        text(
                            "SELECT question_id, criterion_id, evidence_hash, criterion_hash, status, "
                            "awarded_half_marks, method, evidence_region_ids_json, rationale, review_reason "
                            "FROM criterion_drafts "
                            "WHERE centre_id = :cid AND script_revision_id = :srid AND rubric_revision_id = :rrid "
                            "ORDER BY question_id, criterion_id"
                        ),
                        {"cid": manifest.centre_id, "srid": srev_id, "rrid": rubric_rev_id},
                    ).mappings().all()

                crit_meta_map = {
                    c.criterion_id: c for qr in rubric_obj.questions for c in qr.criteria
                }
                drafts = [
                    CriterionDraft(
                        criterion_id=str(dr["criterion_id"]),
                        question_id=str(dr["question_id"]),
                        status=str(dr["status"]),
                        awarded_half_marks=dr["awarded_half_marks"],
                        max_half_marks=(
                            crit_meta_map[str(dr["criterion_id"])].awarded_half_marks
                            if str(dr["criterion_id"]) in crit_meta_map
                            else 0
                        ),
                        method=str(dr["method"]),
                        evidence_region_ids=tuple(str(r) for r in (dr["evidence_region_ids_json"] or [])),
                        rationale=str(dr["rationale"] or ""),
                        review_reason=dr["review_reason"],
                        alternative_group_id=(
                            crit_meta_map[str(dr["criterion_id"])].alternative_group_id
                            if str(dr["criterion_id"]) in crit_meta_map
                            else None
                        ),
                        criterion_hash=str(dr["criterion_hash"] or ""),
                        evidence_hash=str(dr["evidence_hash"] or ""),
                    )
                    for dr in draft_rows
                ]

                obs_map: dict[str, Observations] = {}
                pinned_inputs: dict[str, Any] = {}
                qtype_by_qid: dict[str, str] = {}
                for qid, ev in script_ev_map.items():
                    qtype_by_qid[qid] = ev.answer_type
                    q_obj = q_by_id.get(qid)
                    qrub = q_rubric_by_id.get(qid)
                    obs_map[qid] = Observations(
                        answer_id=ev.answer_id,
                        question_id=qid,
                        answer_status=ev.status,
                        answer_type=ev.answer_type,
                        text=ev.raw_ocr_text,
                        alternatives=(),
                        equation_tokens=(),
                        diagram_links=(),
                        region_ids=tuple(r.region_id for r in ev.regions),
                        crop_refs=ev.crop_refs,
                        crossed_out=False,
                        needs_review=(ev.status == "needs_review" or bool(ev.uncertainty_flags)),
                        review_reason=(", ".join(ev.uncertainty_flags) if ev.uncertainty_flags else None),
                        second_read_attempted=False,
                        second_read_text=None,
                        evidence_hash="",
                        criterion_hashes={},
                    )
                    if q_obj is not None and qrub is not None:
                        pinned_inputs[qid] = build_grading_input(
                            q_obj,
                            qrub,
                            ev,
                            scope=scope,
                            storage=services.storage,
                        )

                val_issues = validate_criterion_drafts(drafts, rubric_obj, ans_map) if drafts else []
                script_meta = {
                    "binding_status": sr["binding_status"],
                    "blocks_release": sr["blocks_release"],
                    "page_count": sr["page_count"],
                    "expected_pages": sr["expected_pages"],
                    "page_qualities": sr["page_qualities_json"],
                    "binding_decision": sr["binding_decision_json"],
                }

                signals = find_disagreement(
                    drafts,
                    obs_map,
                    val_issues,
                    answer_map=ans_map,
                    evidence_by_question=script_ev_map,
                    script_meta=script_meta,
                    rubric=rubric_obj,
                    question_types=qtype_by_qid,
                )
                plan = select_second_reads(signals, policy, deadline=deadline_seconds)
                proposals = reassess_selected(
                    plan,
                    pinned_inputs,
                    provider=provider,
                    scope=scope,
                    policy=policy,
                    db=services.db,
                    storage=services.storage,
                    mode=exec_mode,
                )
                review_items = route_review(
                    drafts,
                    signals,
                    routing_policy,
                    proposals=proposals,
                    observations=obs_map,
                    rubric=rubric_obj,
                    centre_id=manifest.centre_id,
                    batch_id=manifest.batch_id,
                    script_revision_id=srev_id,
                    rubric_revision_id=rubric_rev_id,
                )
                persist_verification_results(
                    services.db,
                    scope,
                    run_id=run_id,
                    batch_id=manifest.batch_id,
                    script_revision_id=srev_id,
                    rubric_revision_id=rubric_rev_id,
                    review_items=review_items,
                    proposals=proposals,
                )

                total_signals += len(signals)
                total_second_reads += len(proposals)
                total_blockers += review_items.blocker_count
                if review_items.release_blocked:
                    blocked_scripts += 1
                all_review_items.extend(review_items.items)

                script_reports.append(
                    {
                        "script_id": sid,
                        "script_revision_id": srev_id,
                        "release_blocked": review_items.release_blocked,
                        "blocker_count": review_items.blocker_count,
                        "review_item_count": review_items.total_count,
                        "second_read_plan": plan.to_dict(),
                        "proposals": [p.to_dict() for p in proposals],
                        "review_items": [ri.to_dict() for ri in review_items.items],
                    }
                )

            usage_summary = summarize_run_usage(
                {
                    "run_id": run_id,
                    "centre_id": manifest.centre_id,
                    "stage": stage,
                    "elapsed_seconds": time.perf_counter() - started,
                    "review_items": all_review_items,
                },
                db=services.db,
            )
            persist_run_usage_telemetry(services.db, usage_summary, batch_id=manifest.batch_id)
    except ScoreClickError as exc:
        return exc.exit_code, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                input_hashes=input_hashes,
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "verification", "code": exc.code, "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    queue_path = out_dir / "review_queue.json"
    queue_path.write_text(
        json.dumps([ri.to_dict() for ri in all_review_items], indent=2) + "\n",
        encoding="utf-8",
    )
    usage_path = out_dir / "usage_summary.json"
    usage_path.write_text(json.dumps(usage_summary.to_dict(), indent=2) + "\n", encoding="utf-8")
    reports_path = out_dir / "verification_reports.json"
    reports_path.write_text(json.dumps(script_reports, indent=2) + "\n", encoding="utf-8")

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            input_hashes=input_hashes,
            status="blocked_for_review" if total_blockers > 0 else "verified",
            counts={
                "scripts_verified": len(script_reports),
                "signals": total_signals,
                "second_reads": total_second_reads,
                "review_items": len(all_review_items),
                "release_blockers": total_blockers,
                "blocked_scripts": blocked_scripts,
                "issues": total_blockers,
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths={
                "summary": str(summary_path),
                "review_queue": str(queue_path),
                "usage_summary": str(usage_path),
                "verification_reports": str(reports_path),
            },
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def _cli_tutor_scope(
    centre_id: str,
    actor_id: str,
    role_str: str,
    *,
    action: str | None = None,
) -> Scope:
    role_val = Role(role_str.strip().lower())
    actor = Actor(actor_id=actor_id, memberships=(Membership(centre_id=centre_id, role=role_val),))
    return scope_actor(actor, centre_id, role_val, action=action)


def run_review_export(
    case_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    include_closed: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 09 `review export` and emit out/09-tutor-review-and-feedback artifacts."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "09-tutor-review-and-feedback"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
        scope = _cli_tutor_scope(manifest.centre_id, "tutor_local", "tutor")
    except (ScoreClickError, ValueError) as exc:
        return EXIT_INVALID_INPUT, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "review", "code": "invalid_input", "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    input_ids = {
        "case_dir": str(case_dir),
        "centre_id": manifest.centre_id,
        "exam_id": manifest.exam_id,
        "batch_id": manifest.batch_id,
    }
    try:
        with open_services(settings) as services:
            if services.db.check_schema().status != "ok":
                return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[{"component": "database", "code": "schema_not_ready", "message": "Database schema not initialized"}],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )
            items = get_review_queue(
                scope,
                manifest.batch_id,
                {"include_closed": include_closed},
                db=services.db,
            )
    except ScoreClickError as exc:
        return exc.exit_code, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "review", "code": exc.code, "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    export_path = out_dir / "review_queue_export.json"
    export_path.write_text(json.dumps([it.to_dict() for it in items], indent=2) + "\n", encoding="utf-8")
    template_path = out_dir / "review-decisions.template.json"
    template_path.write_text(
        json.dumps(
            [
                {
                    "review_item_id": it.review_item_id,
                    "expected_version": it.version,
                    "decision_type": "mark_update",
                    "question_id": it.question_id,
                    "criterion_id": it.criterion_id,
                    "awarded_half_marks": it.proposed_half_marks if it.proposed_half_marks is not None else 0,
                    "reason": "Tutor decision required",
                }
                for it in items
            ],
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            status="review_exported",
            counts={
                "review_items": len(items),
                "release_blockers": sum(1 for it in items if it.blocks_release),
                "issues": 0,
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths={
                "summary": str(summary_path),
                "review_queue_export": str(export_path),
                "decisions_template": str(template_path),
            },
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def run_review_apply(
    case_dir: Path,
    decisions_path: Path,
    *,
    env: Mapping[str, str] | None = None,
    tutor: str = "tutor_local",
    role: str = "tutor",
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 09 `review apply` from a tutor review-decisions.json file."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "09-tutor-review-and-feedback"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    if not decisions_path.is_file():
        return EXIT_INVALID_INPUT, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "review", "code": "missing_decisions_file", "message": f"Missing decisions file: {decisions_path}"}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        raw_dec = json.loads(decisions_path.read_text(encoding="utf-8"))
        dec_list = raw_dec.get("decisions", []) if isinstance(raw_dec, dict) else raw_dec
        if not isinstance(dec_list, list):
            raise InvalidInputError("Decisions file must contain a list or {'decisions': [...]}")
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
        scope = _cli_tutor_scope(manifest.centre_id, tutor, role)
        exam_draft_path = case_dir / "out" / "02-exam-intake" / "exam_draft.json"
        exam_obj = ExamDraft.from_dict(json.loads(exam_draft_path.read_text(encoding="utf-8"))) if exam_draft_path.is_file() else None
    except (ScoreClickError, ValueError, json.JSONDecodeError) as exc:
        return getattr(exc, "exit_code", EXIT_INVALID_INPUT), write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "review", "code": "invalid_input", "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    input_ids = {
        "case_dir": str(case_dir),
        "centre_id": manifest.centre_id,
        "exam_id": manifest.exam_id,
        "batch_id": manifest.batch_id,
    }
    applied: list[dict[str, Any]] = []
    try:
        with open_services(settings) as services:
            if services.db.check_schema().status != "ok":
                return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[{"component": "database", "code": "schema_not_ready", "message": "Database schema not initialized"}],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )
            for item in dec_list:
                exp_ver = int(item.get("expected_version", 1))
                rev = apply_review_decision(
                    scope,
                    item,
                    exp_ver,
                    db=services.db,
                    exam=exam_obj,
                )
                applied.append(rev.to_dict())
    except ScoreClickError as exc:
        return exc.exit_code, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "review", "code": exc.code, "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    applied_path = out_dir / "review_decisions_applied.json"
    applied_path.write_text(json.dumps(applied, indent=2) + "\n", encoding="utf-8")

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            status="decisions_applied",
            counts={
                "decisions_applied": len(applied),
                "invalidated_approvals": sum(int(x["invalidated_approvals"]) for x in applied),
                "issues": 0,
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths={
                "summary": str(summary_path),
                "review_decisions_applied": str(applied_path),
            },
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def run_review_approve(
    case_dir: Path,
    selection_path: Path,
    *,
    env: Mapping[str, str] | None = None,
    tutor: str = "tutor_local",
    role: str = "tutor",
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 09 `review approve` to lock scores for explicitly selected script revisions."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "09-tutor-review-and-feedback"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    if not selection_path.is_file():
        return EXIT_INVALID_INPUT, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "review", "code": "missing_selection", "message": f"Missing selection file: {selection_path}"}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        raw_sel = json.loads(selection_path.read_text(encoding="utf-8"))
        sel_ids = raw_sel.get("script_revision_ids", []) if isinstance(raw_sel, dict) else raw_sel
        if not isinstance(sel_ids, list):
            raise InvalidInputError("Selection file must contain a list or {'script_revision_ids': [...]}")
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
        scope = _cli_tutor_scope(manifest.centre_id, tutor, role, action="approve")
    except (ScoreClickError, ValueError, json.JSONDecodeError) as exc:
        return getattr(exc, "exit_code", EXIT_INVALID_INPUT), write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="blocked" if getattr(exc, "exit_code", 2) == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "review", "code": getattr(exc, "code", "invalid_input"), "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    input_ids = {
        "case_dir": str(case_dir),
        "centre_id": manifest.centre_id,
        "exam_id": manifest.exam_id,
        "batch_id": manifest.batch_id,
    }
    try:
        with open_services(settings) as services:
            if services.db.check_schema().status != "ok":
                return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[{"component": "database", "code": "schema_not_ready", "message": "Database schema not initialized"}],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )
            score_set = lock_reviewed_scores(
                scope,
                [str(x["script_revision_id"] if isinstance(x, dict) else x) for x in sel_ids],
                tutor,
                db=services.db,
                batch_id=manifest.batch_id,
            )
    except ScoreClickError as exc:
        return exc.exit_code, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "review", "code": exc.code, "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    approved_path = out_dir / "approved_scores.json"
    approved_path.write_text(json.dumps(score_set.to_dict(), indent=2) + "\n", encoding="utf-8")

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            status="scores_approved",
            counts={
                "approved_scripts": len(score_set.approved_scores),
                "issues": 0,
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths={
                "summary": str(summary_path),
                "approved_scores": str(approved_path),
            },
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def run_feedback_generate(
    case_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    mode: str = "dry_run",
    edits_path: Path | None = None,
    tutor: str = "tutor_local",
    adapter_override: Any | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 09 `feedback generate` on approved score snapshots."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "09-tutor-review-and-feedback"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
        exec_mode = ExecutionMode(mode.strip().lower())
        scope = _cli_tutor_scope(manifest.centre_id, tutor, "tutor")
        exam_draft_path = case_dir / "out" / "02-exam-intake" / "exam_draft.json"
        exam_obj = ExamDraft.from_dict(json.loads(exam_draft_path.read_text(encoding="utf-8"))) if exam_draft_path.is_file() else None
        edits_by_srev: dict[str, Mapping[str, Any]] = {}
        if edits_path is not None:
            if not edits_path.is_file():
                raise InvalidInputError(f"Feedback edits file not found: {edits_path}")
            edits_raw = json.loads(edits_path.read_text(encoding="utf-8"))
            if isinstance(edits_raw, dict):
                edits_by_srev = {str(k): v for k, v in edits_raw.items() if isinstance(v, Mapping)}
    except (ScoreClickError, ValueError, json.JSONDecodeError) as exc:
        return getattr(exc, "exit_code", EXIT_INVALID_INPUT), write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "feedback", "code": "invalid_input", "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    input_ids = {
        "case_dir": str(case_dir),
        "centre_id": manifest.centre_id,
        "exam_id": manifest.exam_id,
        "batch_id": manifest.batch_id,
    }
    evidence_path = case_dir / "out" / "06-answer-mapping" / "answer-evidence.jsonl"
    evidence_by_script: dict[str, dict[str, AnswerEvidence]] = {}
    if evidence_path.is_file():
        for raw_ln in evidence_path.read_text(encoding="utf-8").splitlines():
            if not raw_ln.strip():
                continue
            obj = json.loads(raw_ln)
            regs = tuple(
                EvidenceRegion(
                    region_id=str(r["region_id"]),
                    page=int(r["page"]),
                    polygon=tuple((float(p[0]), float(p[1])) for p in r.get("polygon", [])),
                    bbox=tuple(float(x) for x in r["bbox"]),  # type: ignore[arg-type]
                    line_text=str(r.get("line_text", "")),
                    confidence=float(r.get("confidence", 0.0)),
                    kind=str(r.get("kind", "text")),
                )
                for r in obj.get("regions", [])
            )
            ev = AnswerEvidence(
                schema_version=str(obj.get("schema_version", "1.0")),
                script_ref=str(obj["script_ref"]),
                answer_id=str(obj["answer_id"]),
                question_id=str(obj["question_id"]),
                answer_type=str(obj["answer_type"]),
                status=str(obj["status"]),
                raw_ocr_text=str(obj.get("raw_ocr_text", "")),
                regions=regs,
                crop_refs=tuple(str(c) for c in obj.get("crop_refs", [])),
                uncertainty_flags=tuple(str(f) for f in obj.get("uncertainty_flags", [])),
            )
            evidence_by_script.setdefault(ev.script_ref, {})[ev.question_id] = ev

    revisions_out: list[dict[str, Any]] = []
    invalid_count = 0
    try:
        with open_services(settings) as services:
            if services.db.check_schema().status != "ok":
                return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[{"component": "database", "code": "schema_not_ready", "message": "Database schema not initialized"}],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )
            from sqlalchemy import text

            with services.db.engine.connect() as conn:
                snap_rows = conn.execute(
                    text(
                        "SELECT ss.score_revision, ss.approval_id, ss.script_revision_id, sr.script_id, "
                        "ss.rubric_revision_id, ss.version, ss.total_half_marks, ss.max_half_marks, "
                        "ss.question_scores_json, ss.criterion_scores_json, ss.rubric_snapshot_json, ss.approved_by "
                        "FROM score_snapshots ss "
                        "JOIN script_revisions sr ON sr.script_revision_id = ss.script_revision_id "
                        "WHERE ss.centre_id = :cid AND ss.batch_id = :bid AND ss.is_current = TRUE AND ss.valid = TRUE "
                        "AND sr.is_current = TRUE AND sr.blocks_release = FALSE "
                        "ORDER BY sr.script_id"
                    ),
                    {"cid": manifest.centre_id, "bid": manifest.batch_id},
                ).mappings().all()

                book_row = conn.execute(
                    text(
                        "SELECT index_revision_id, document_id, edition, index_hash, page_count, index_json "
                        "FROM book_index_revisions "
                        "WHERE centre_id = :cid AND edition = :ed ORDER BY created_at DESC LIMIT 1"
                    ),
                    {"cid": manifest.centre_id, "ed": manifest.edition},
                ).mappings().first()
                if book_row is not None:
                    raw_idx = {
                        **dict(book_row["index_json"] or {}),
                        "index_revision_id": book_row["index_revision_id"],
                        "document_id": book_row["document_id"],
                        "edition": book_row["edition"],
                        "index_hash": book_row["index_hash"],
                        "page_count": book_row["page_count"],
                    }
                    book_index = IndexRevision.from_dict(raw_idx)
                else:
                    book_index = None

            if not snap_rows:
                return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[{"component": "feedback", "code": "no_approved_scores", "message": "No valid approved scores found; run `review approve` first"}],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )

            policy = GatewayPolicy(
                run_id=run_id,
                centre_id=manifest.centre_id,
                max_paid_calls=settings.limits.max_paid_calls,
                max_cost_micro_usd=settings.limits.max_cost_micro_usd,
                rate_card=RateCard("rc-fb-v1", settings.provider_alias, "gemini-2.5-flash", 150, 600, 0),
            )
            provider = adapter_override or services.provider

            for sr in snap_rows:
                approved_score = ApprovedScore(
                    score_revision=str(sr["score_revision"]),
                    approval_id=str(sr["approval_id"]),
                    script_revision_id=str(sr["script_revision_id"]),
                    script_id=str(sr["script_id"]),
                    rubric_revision_id=str(sr["rubric_revision_id"]),
                    version=int(sr["version"]),
                    total_half_marks=int(sr["total_half_marks"]),
                    max_half_marks=int(sr["max_half_marks"]),
                    question_scores=dict(sr["question_scores_json"]),
                    criterion_scores=dict(sr["criterion_scores_json"]),
                    approved_by=str(sr["approved_by"]),
                )
                rub_snap = RubricDraft.from_dict(sr["rubric_snapshot_json"])
                script_ev = evidence_by_script.get(approved_score.script_id, {})
                plan = plan_feedback(
                    approved_score,
                    script_ev,
                    book_index,
                    rubric=rub_snap,
                    exam=exam_obj,
                )
                draft = render_feedback(
                    plan,
                    provider=provider,
                    scope=scope,
                    policy=policy,
                    db=services.db,
                    storage=services.storage,
                    mode=exec_mode,
                    book_index=book_index,
                )
                validated = validate_feedback(draft, approved_score, index=book_index)
                frev = save_feedback_draft_revision(services.db, scope, validated)
                if approved_score.script_revision_id in edits_by_srev:
                    frev = apply_feedback_edit(
                        scope,
                        approved_score.script_revision_id,
                        frev.feedback_revision_id,
                        edits_by_srev[approved_score.script_revision_id],
                        tutor,
                        db=services.db,
                        score_set=approved_score,
                        index=book_index,
                    )
                if frev.validation_status != "valid":
                    invalid_count += 1
                revisions_out.append(frev.to_dict())
    except ScoreClickError as exc:
        return exc.exit_code, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "feedback", "code": exc.code, "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    drafts_path = out_dir / "feedback_drafts.json"
    drafts_path.write_text(json.dumps(revisions_out, indent=2) + "\n", encoding="utf-8")
    sel_tmpl_path = out_dir / "reviewed-feedback.template.json"
    sel_tmpl_path.write_text(
        json.dumps(
            [
                {
                    "script_revision_id": rev["script_revision_id"],
                    "score_revision": rev["score_revision"],
                    "feedback_revision_id": rev["feedback_revision_id"],
                }
                for rev in revisions_out
            ],
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            status="feedback_generated",
            counts={
                "feedback_revisions": len(revisions_out),
                "invalid_feedback": invalid_count,
                "issues": invalid_count,
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths={
                "summary": str(summary_path),
                "feedback_drafts": str(drafts_path),
                "approval_selection_template": str(sel_tmpl_path),
            },
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def run_feedback_approve(
    case_dir: Path,
    selection_path: Path,
    *,
    env: Mapping[str, str] | None = None,
    tutor: str = "tutor_local",
    role: str = "tutor",
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 09 `feedback approve` pinning both exact score_revision and feedback_revision_id."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "09-tutor-review-and-feedback"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    if not selection_path.is_file():
        return EXIT_INVALID_INPUT, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "feedback", "code": "missing_selection", "message": f"Missing selection file: {selection_path}"}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        raw_sel = json.loads(selection_path.read_text(encoding="utf-8"))
        entries = raw_sel.get("selections", []) if isinstance(raw_sel, dict) else raw_sel
        if not isinstance(entries, list) or not entries:
            raise InvalidInputError("Feedback approval selection must contain a non-empty list")
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
        scope = _cli_tutor_scope(manifest.centre_id, tutor, role, action="approve")
    except (ScoreClickError, ValueError, json.JSONDecodeError) as exc:
        return getattr(exc, "exit_code", EXIT_INVALID_INPUT), write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="blocked" if getattr(exc, "exit_code", 2) == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "feedback", "code": getattr(exc, "code", "invalid_input"), "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    input_ids = {
        "case_dir": str(case_dir),
        "centre_id": manifest.centre_id,
        "exam_id": manifest.exam_id,
        "batch_id": manifest.batch_id,
    }
    approvals_out: list[dict[str, Any]] = []
    try:
        with open_services(settings) as services:
            if services.db.check_schema().status != "ok":
                return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[{"component": "database", "code": "schema_not_ready", "message": "Database schema not initialized"}],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )
            for entry in entries:
                app = approve_feedback(
                    scope,
                    str(entry["script_revision_id"]),
                    str(entry["score_revision"]),
                    str(entry["feedback_revision_id"]),
                    tutor,
                    db=services.db,
                )
                approvals_out.append(app.to_dict())
    except (ScoreClickError, KeyError) as exc:
        return getattr(exc, "exit_code", EXIT_INVALID_INPUT), write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                status="blocked" if getattr(exc, "exit_code", 2) == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "feedback", "code": getattr(exc, "code", "invalid_input"), "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    approvals_path = out_dir / "feedback_approvals.json"
    approvals_path.write_text(json.dumps(approvals_out, indent=2) + "\n", encoding="utf-8")

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            status="feedback_approved",
            counts={
                "approved_feedback": len(approvals_out),
                "issues": 0,
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths={
                "summary": str(summary_path),
                "feedback_approvals": str(approvals_path),
            },
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def _parse_release_selection(selection_path: Path) -> list[str | dict[str, Any]]:
    raw = json.loads(selection_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        if "report_revision_ids" in raw:
            items = raw["report_revision_ids"]
        elif "reports" in raw:
            items = raw["reports"]
        else:
            items = raw.get("selections", [])
    else:
        items = raw
    if not isinstance(items, list) or not items:
        raise InvalidInputError("Release selection file must contain a non-empty list")
    return items


def _ensure_report_revision_ids(
    scope: Scope,
    items: Sequence[str | dict[str, Any]],
    *,
    db: Any,
) -> list[str]:
    from sqlalchemy import text

    resolved_ids: list[str] = []
    for entry in items:
        if isinstance(entry, str):
            resolved_ids.append(entry.strip())
            continue
        if isinstance(entry, dict) and "report_revision_id" in entry:
            resolved_ids.append(str(entry["report_revision_id"]).strip())
            continue
        if isinstance(entry, dict) and "script_revision_id" in entry:
            srev_id = str(entry["script_revision_id"])
            score_rev = str(entry["score_revision"])
            frev_id = str(entry["feedback_revision_id"])
            with db.engine.connect() as conn:
                ss = conn.execute(
                    text(
                        "SELECT ss.score_revision, ss.script_revision_id, ss.total_half_marks, ss.max_half_marks, "
                        "ss.question_scores_json, sr.script_id, sr.batch_id, sr.student_ref, sr.binding_status, sr.blocks_release "
                        "FROM score_snapshots ss JOIN script_revisions sr ON sr.script_revision_id = ss.script_revision_id "
                        "WHERE ss.centre_id = :cid AND ss.script_revision_id = :srid AND ss.score_revision = :srev"
                    ),
                    {"cid": scope.centre_id, "srid": srev_id, "srev": score_rev},
                ).mappings().first()
                fr = conn.execute(
                    text(
                        "SELECT feedback_revision_id, valid, feedback_json FROM feedback_revisions "
                        "WHERE centre_id = :cid AND feedback_revision_id = :frid"
                    ),
                    {"cid": scope.centre_id, "frid": frev_id},
                ).mappings().first()
            if ss is None or fr is None:
                raise InvalidInputError(f"Cannot build report for unknown selection '{entry}'")
            draft = build_student_report(
                {
                    "script_revision_id": ss["script_revision_id"],
                    "script_id": ss["script_id"],
                    "score_revision": ss["score_revision"],
                    "total_half_marks": ss["total_half_marks"],
                    "max_half_marks": ss["max_half_marks"],
                    "question_scores": ss["question_scores_json"],
                },
                {
                    "feedback_revision_id": fr["feedback_revision_id"],
                    "valid": fr["valid"],
                    "draft": fr["feedback_json"],
                },
                {
                    "script_revision_id": ss["script_revision_id"],
                    "batch_id": ss["batch_id"],
                    "student_ref": ss["student_ref"],
                    "binding_status": ss["binding_status"],
                    "blocks_release": ss["blocks_release"],
                },
                scope=scope,
                db=db,
            )
            resolved_ids.append(draft.report_revision_id)
            continue
        raise InvalidInputError(f"Unsupported release selection entry: {entry!r}")
    return resolved_ids


def run_release_preview(
    case_dir: Path,
    selection_path: Path,
    *,
    env: Mapping[str, str] | None = None,
    tutor: str = "tutor_local",
    role: str = "tutor",
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 10 `release preview` without delivering reports."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "10-release-and-correction"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    if not selection_path.is_file():
        return EXIT_INVALID_INPUT, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "release", "code": "missing_selection", "message": f"Missing selection file: {selection_path}"}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        raw_items = _parse_release_selection(selection_path)
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
        scope = _cli_tutor_scope(manifest.centre_id, tutor, role, action="release")
    except (ScoreClickError, ValueError, json.JSONDecodeError) as exc:
        return getattr(exc, "exit_code", EXIT_INVALID_INPUT), write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="blocked" if getattr(exc, "exit_code", 2) == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "release", "code": getattr(exc, "code", "invalid_input"), "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    input_ids = {
        "case_dir": str(case_dir),
        "centre_id": manifest.centre_id,
        "exam_id": manifest.exam_id,
        "batch_id": manifest.batch_id,
    }
    try:
        with open_services(settings) as services:
            if services.db.check_schema().status != "ok":
                return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[{"component": "database", "code": "schema_not_ready", "message": "Database schema not initialized"}],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )
            rep_ids = _ensure_report_revision_ids(scope, raw_items, db=services.db)
            plan = validate_release(
                scope,
                manifest.batch_id,
                rep_ids,
                db=services.db,
                next_test_at=manifest.next_test_at,
            )
    except ScoreClickError as exc:
        return exc.exit_code, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "release", "code": exc.code, "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    plan_path = out_dir / "release_plan.json"
    plan_path.write_text(json.dumps(plan.to_dict(), indent=2) + "\n", encoding="utf-8")

    exit_code = EXIT_OK if plan.valid else EXIT_BLOCKED_PREREQUISITE
    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            status="ready_for_release" if plan.valid else "blocked",
            counts={
                "selected_reports": len(plan.selected_report_ids),
                "ready_reports": len(plan.ready_reports),
                "blockers": len(plan.blockers),
                "pending_unselected": len(plan.pending_unselected),
                "late_delivery": 1 if plan.late_delivery else 0,
                "issues": len(plan.blockers),
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[b.to_dict() for b in plan.blockers],
            artifact_paths={
                "summary": str(summary_path),
                "release_plan": str(plan_path),
            },
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return exit_code, payload


def run_release_publish(
    case_dir: Path,
    selection_path: Path,
    *,
    env: Mapping[str, str] | None = None,
    destination: str = "sandbox",
    request_key: str,
    tutor: str = "tutor_local",
    role: str = "tutor",
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 10 `release publish` atomically and deliver reports to the authorized destination."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "10-release-and-correction"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    if not selection_path.is_file():
        return EXIT_INVALID_INPUT, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "release", "code": "missing_selection", "message": f"Missing selection file: {selection_path}"}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        raw_items = _parse_release_selection(selection_path)
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
        scope = _cli_tutor_scope(manifest.centre_id, tutor, role, action="release")
    except (ScoreClickError, ValueError, json.JSONDecodeError) as exc:
        return getattr(exc, "exit_code", EXIT_INVALID_INPUT), write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="blocked" if getattr(exc, "exit_code", 2) == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "release", "code": getattr(exc, "code", "invalid_input"), "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    input_ids = {
        "case_dir": str(case_dir),
        "centre_id": manifest.centre_id,
        "exam_id": manifest.exam_id,
        "batch_id": manifest.batch_id,
    }
    try:
        with open_services(settings) as services:
            if services.db.check_schema().status != "ok":
                return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[{"component": "database", "code": "schema_not_ready", "message": "Database schema not initialized"}],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )
            rep_ids = _ensure_report_revision_ids(scope, raw_items, db=services.db)
            plan = validate_release(
                scope,
                manifest.batch_id,
                rep_ids,
                db=services.db,
                next_test_at=manifest.next_test_at,
            )
            receipt = commit_release(
                scope,
                plan,
                request_key,
                db=services.db,
                storage=services.storage,
                destination=destination,
            )
            delivery_results = []
            if not receipt.idempotent_replay:
                for del_rec in receipt.deliveries:
                    delivery_results.append(
                        deliver_report(
                            del_rec,
                            destination,
                            scope=scope,
                            db=services.db,
                            storage=services.storage,
                        ).to_dict()
                    )
            else:
                delivery_results = [d.to_dict() for d in receipt.deliveries]
    except ScoreClickError as exc:
        return exc.exit_code, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "release", "code": exc.code, "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    report_pdf_paths: list[str] = []
    for rep in plan.ready_reports:
        pdf_path = out_dir / f"{rep.report_revision_id}.pdf"
        render_student_report_pdf(rep, out_path=pdf_path)
        report_pdf_paths.append(str(pdf_path))

    receipt_path = out_dir / "release_receipt.json"
    receipt_path.write_text(
        json.dumps(
            {
                **receipt.to_dict(),
                "delivery_results": delivery_results,
                "report_pdf_paths": report_pdf_paths,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    artifact_paths: dict[str, str] = {
        "summary": str(summary_path),
        "release_receipt": str(receipt_path),
    }
    if report_pdf_paths:
        artifact_paths["report_pdf"] = report_pdf_paths[0]
        for idx, p in enumerate(report_pdf_paths):
            artifact_paths[f"report_pdf_{idx + 1}"] = p

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            status=receipt.batch_state,
            counts={
                "released_reports": len(receipt.deliveries),
                "pending_unselected": len(plan.pending_unselected),
                "idempotent_replay": 1 if receipt.idempotent_replay else 0,
                "late_delivery": 1 if receipt.late_delivery else 0,
                "report_pdfs": len(report_pdf_paths),
                "issues": 0,
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths=artifact_paths,
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def run_batch_status(
    case_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 11 `batch status` and emit out/11-API-and-worker-integration/summary.json."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "11-API-and-worker-integration"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"
    secrets: tuple[str, ...] = ()

    try:
        manifest = read_case_manifest(case_dir / "case.json")
        settings = load_settings(_resolve_default_env(case_dir, env))
        secrets = settings.secret_values()
        scope = _cli_tutor_scope(manifest.centre_id, "operator_local", "operator")
    except (ScoreClickError, ValueError) as exc:
        return EXIT_INVALID_INPUT, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir)},
                status="invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "batch", "code": "invalid_input", "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    input_ids = {
        "case_dir": str(case_dir),
        "centre_id": manifest.centre_id,
        "exam_id": manifest.exam_id,
        "batch_id": manifest.batch_id,
    }
    try:
        with open_services(settings) as services:
            if services.db.check_schema().status != "ok":
                return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
                    summary_path,
                    StageSummary(
                        stage=stage,
                        run_id=run_id,
                        input_ids=input_ids,
                        status="blocked",
                        counts={"issues": 1},
                        elapsed_seconds=time.perf_counter() - started,
                        issues=[{"component": "database", "code": "schema_not_ready", "message": "Database schema not initialized"}],
                        artifact_paths={"summary": str(summary_path)},
                    ),
                    secrets=secrets,
                )
            b_status = get_batch_status(scope, manifest.batch_id, db=services.db)
    except ScoreClickError as exc:
        return exc.exit_code, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids=input_ids,
                status="blocked" if exc.exit_code == EXIT_BLOCKED_PREREQUISITE else "invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "batch", "code": exc.code, "message": scrub_text(str(exc), secrets)}],
                artifact_paths={"summary": str(summary_path)},
            ),
            secrets=secrets,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    status_path = out_dir / "batch_status.json"
    status_path.write_text(json.dumps(b_status.to_dict(), indent=2) + "\n", encoding="utf-8")

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids=input_ids,
            status=b_status.state,
            counts={
                "total_scripts": b_status.script_counts.get("total", 0),
                "open_review_items": int(b_status.review_blockers.get("open_total", 0)),
                "release_blockers": int(b_status.review_blockers.get("release_blockers", 0)),
                "failure_count": len(b_status.failure_reasons),
                "issues": int(b_status.review_blockers.get("release_blockers", 0)),
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=list(b_status.failure_reasons),
            artifact_paths={
                "summary": str(summary_path),
                "batch_status": str(status_path),
            },
            config=settings.to_safe_dict(),
        ),
        secrets=secrets,
    )
    return EXIT_OK, payload


def run_worker_run(
    *,
    case_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    worker_id: str | None = None,
    lease_seconds: float = 60.0,
    max_jobs: int = 50,
    adapters: Mapping[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 11 `worker run`: recover expired/transient jobs, then claim & run available stage jobs."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "11-API-and-worker-integration"
    wid = worker_id or f"worker_{uuid.uuid4().hex[:8]}"
    secrets: tuple[str, ...] = ()

    try:
        resolved_env = _resolve_default_env(case_dir, env) if case_dir is not None else (env or _load_env_file(Path.cwd() / ".env"))
        settings = load_settings(resolved_env)
        secrets = settings.secret_values()
        centre_id: str | None = None
        if case_dir is not None and (case_dir / "case.json").is_file():
            centre_id = read_case_manifest(case_dir / "case.json").centre_id
    except (ScoreClickError, ValueError) as exc:
        err_payload = {"stage": stage, "run_id": run_id, "status": "invalid_input", "error": str(exc)}
        return EXIT_INVALID_INPUT, err_payload

    results: list[dict[str, Any]] = []
    try:
        with open_services(settings) as services:
            if services.db.check_schema().status != "ok":
                return EXIT_BLOCKED_PREREQUISITE, {"stage": stage, "run_id": run_id, "status": "blocked", "error": "Database schema not initialized"}
            recovery = recover_jobs(None, {"max_attempts": 3}, db=services.db, centre_id=centre_id)
            for _ in range(max(1, max_jobs)):
                lease = claim_job(wid, lease_seconds, db=services.db, centre_id=centre_id)
                if lease is None:
                    break
                job_scope = Scope(wid, lease.centre_id, Role.OPERATOR, Role.OPERATOR)
                res = run_job(lease, adapters or {}, db=services.db, storage=services.storage, scope=job_scope)
                results.append(res.to_dict())
    except ScoreClickError as exc:
        return exc.exit_code, {"stage": stage, "run_id": run_id, "status": "blocked", "error": scrub_text(str(exc), secrets)}

    payload: dict[str, Any] = {
        "stage": stage,
        "run_id": run_id,
        "worker_id": wid,
        "status": "worker_drained",
        "recovery": recovery.to_dict(),
        "jobs_processed": len(results),
        "results": results,
        "elapsed_seconds": round(time.perf_counter() - started, 6),
    }
    if case_dir is not None:
        out_dir = case_dir / "out" / stage
        summary_path = out_dir / "summary.json"
        payload = write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir), "worker_id": wid},
                status="worker_drained",
                counts={
                    "jobs_processed": len(results),
                    "requeued_on_recovery": recovery.requeued_count,
                    "preserved_committed": recovery.preserved_committed_count,
                    "manual_intervention": recovery.manual_intervention_count,
                    "issues": recovery.manual_intervention_count,
                },
                elapsed_seconds=time.perf_counter() - started,
                issues=[],
                artifact_paths={"summary": str(summary_path)},
                config=settings.to_safe_dict(),
            ),
            secrets=secrets,
        )
    return EXIT_OK, payload


def run_benchmark_evaluate(
    case_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    split_name: str = "holdout",
) -> tuple[int, dict[str, Any]]:
    """Execute Stage 12 `benchmark evaluate` comparing text-only vs selective-vision variants on real held-out labels."""
    started = time.perf_counter()
    run_id = uuid.uuid4().hex
    stage = "12-real-script-benchmark"
    out_dir = case_dir / "out" / stage
    summary_path = out_dir / "summary.json"

    bench_dir = case_dir / "benchmark"
    gold_path = bench_dir / "gold-labels.json"
    split_path = bench_dir / "split-assignments.json"
    missing = [str(p) for p in (gold_path, split_path) if not p.is_file()]
    if missing:
        return EXIT_BLOCKED_PREREQUISITE, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir), "split": split_name},
                status="blocked",
                counts={"issues": len(missing)},
                elapsed_seconds=time.perf_counter() - started,
                issues=[
                    {
                        "component": "benchmark",
                        "code": "missing_real_benchmark_inputs",
                        "message": f"Real benchmark inputs missing: {missing}",
                        "missing_inputs": missing,
                    }
                ],
                artifact_paths={"summary": str(summary_path)},
            ),
        )

    try:
        gold_raw = json.loads(gold_path.read_text(encoding="utf-8"))
        split_raw = json.loads(split_path.read_text(encoding="utf-8"))
        dataset = load_reference_labels(gold_raw.get("exams", []), gold_raw.get("labels", []))
        eval_split = split_by_exam(dataset, split_raw)
        pred_text = run_benchmark_variant(eval_split, {"variant": "paddle_text_only"}, split_name=split_name)
        pred_vis = run_benchmark_variant(
            eval_split,
            {"variant": "paddle_plus_selective_vision", "baseline_predictions": pred_text.baseline_reference},
            split_name=split_name,
        )
        m_text = compute_quality_metrics(dataset, pred_text)
        m_vis = compute_quality_metrics(dataset, pred_vis)

        wf_metrics = None
        pilot_cmp = None
        tutor_log_path = bench_dir / "tutor-log.json"
        batch_run_path = bench_dir / "batch-run.json"
        if tutor_log_path.is_file() and batch_run_path.is_file():
            wf_metrics = measure_batch_workflow(
                json.loads(batch_run_path.read_text(encoding="utf-8")),
                json.loads(tutor_log_path.read_text(encoding="utf-8")),
            )
        baseline_path = bench_dir / "manual-baseline.json"
        if baseline_path.is_file():
            pilot_cmp = compare_with_manual(
                json.loads(baseline_path.read_text(encoding="utf-8")),
                {"workflow": wf_metrics} if wf_metrics is not None else {},
            )
    except (ScoreClickError, ValueError, KeyError, json.JSONDecodeError) as exc:
        return EXIT_INVALID_INPUT, write_stage_summary(
            summary_path,
            StageSummary(
                stage=stage,
                run_id=run_id,
                input_ids={"case_dir": str(case_dir), "split": split_name},
                status="invalid_input",
                counts={"issues": 1},
                elapsed_seconds=time.perf_counter() - started,
                issues=[{"component": "benchmark", "code": "invalid_input", "message": str(exc)}],
                artifact_paths={"summary": str(summary_path)},
            ),
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "benchmark_report.json"
    report_payload = {
        "dataset": dataset.to_dict(),
        "split": eval_split.to_dict(),
        "paddle_text_only": {"predictions": pred_text.to_dict(), "metrics": m_text.to_dict()},
        "paddle_plus_selective_vision": {"predictions": pred_vis.to_dict(), "metrics": m_vis.to_dict()},
        "workflow": wf_metrics.to_dict() if wf_metrics is not None else None,
        "manual_comparison": pilot_cmp.to_dict() if pilot_cmp is not None else None,
    }
    report_path.write_text(json.dumps(report_payload, indent=2) + "\n", encoding="utf-8")

    payload = write_stage_summary(
        summary_path,
        StageSummary(
            stage=stage,
            run_id=run_id,
            input_ids={"case_dir": str(case_dir), "split": split_name},
            input_hashes={"gold_labels_sha256": sha256_file(gold_path), "split_sha256": sha256_file(split_path)},
            status="evaluated",
            counts={
                "holdout_labels": len(eval_split.holdout_labels),
                "teacher_disagreements": len(dataset.teacher_disagreements),
                "errors_corrected_by_vision": pred_vis.errors_corrected_by_vision,
                "errors_introduced_by_vision": pred_vis.errors_introduced_by_vision,
                "issues": 0,
            },
            elapsed_seconds=time.perf_counter() - started,
            issues=[],
            artifact_paths={
                "summary": str(summary_path),
                "benchmark_report": str(report_path),
            },
        ),
    )
    return EXIT_OK, payload


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for `scoreclick`."""
    parser = argparse.ArgumentParser(prog="scoreclick", description="ScoreClick CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor_cmd = subparsers.add_parser("doctor", help="Run Stage 01 bootstrap readiness checks")
    doctor_cmd.add_argument("--case", required=True, help="Path to case directory (e.g. .\\private\\pilot-01)")
    doctor_cmd.add_argument("--actor", default=None, help="Optional actor_id to verify centre scope")
    doctor_cmd.add_argument("--role", default=None, help="Optional required role for actor scope check")

    db_cmd = subparsers.add_parser("db", help="Database schema management")
    db_sub = db_cmd.add_subparsers(dest="db_command", required=True)
    db_init_cmd = db_sub.add_parser("init", help="Apply Stage 01/01A SQL schema migrations")
    db_init_cmd.add_argument("--case", required=True, help="Path to case directory")

    budget_cmd = subparsers.add_parser("budget", help="Paid provider budget planning (Stage 01A)")
    budget_sub = budget_cmd.add_subparsers(dest="budget_command", required=True)
    budget_plan_cmd = budget_sub.add_parser("plan", help="Plan provider calls without live dispatch")
    budget_plan_cmd.add_argument("--case", required=True, help="Path to case directory")
    budget_plan_cmd.add_argument("--stage", required=True, help="Target pipeline stage (e.g. extraction)")
    budget_plan_cmd.add_argument("--dry-run", action="store_true", help="Plan without dispatching provider requests")
    budget_plan_cmd.add_argument("--requests", default=None, help="Optional JSON file of planned requests")

    exam_cmd = subparsers.add_parser("exam", help="Exam paper and key intake (Stage 02)")
    exam_sub = exam_cmd.add_subparsers(dest="exam_command", required=True)
    exam_ingest_cmd = exam_sub.add_parser("ingest", help="Register, render, parse, and validate exam paper and key")
    exam_ingest_cmd.add_argument("--case", required=True, help="Path to case directory")

    rubric_cmd = subparsers.add_parser("rubric", help="Rubric drafting and approval (Stage 03)")
    rubric_sub = rubric_cmd.add_subparsers(dest="rubric_command", required=True)
    rubric_draft_cmd = rubric_sub.add_parser("draft", help="Draft criterion-level rubric from Stage 02 output")
    rubric_draft_cmd.add_argument("--case", required=True, help="Path to case directory")
    rubric_approve_cmd = rubric_sub.add_parser("approve", help="Apply tutor review and commit immutable rubric revision")
    rubric_approve_cmd.add_argument("--case", required=True, help="Path to case directory")
    rubric_approve_cmd.add_argument("--review", required=True, help="Path to tutor rubric-review.json file")
    rubric_approve_cmd.add_argument("--tutor", default="tutor_local", help="Approving tutor actor ID")

    book_cmd = subparsers.add_parser("book", help="Textbook indexing and lookup (Stage 04)")
    book_sub = book_cmd.add_subparsers(dest="book_command", required=True)
    book_index_cmd = book_sub.add_parser("index", help="Extract and index textbook sections by edition")
    book_index_cmd.add_argument("--case", required=True, help="Path to case directory")
    book_lookup_cmd = book_sub.add_parser("lookup", help="Query indexed textbook sections")
    book_lookup_cmd.add_argument("--case", required=True, help="Path to case directory")
    book_lookup_cmd.add_argument("--query", required=True, help="Concept or keyword query")
    book_lookup_cmd.add_argument("--concept", default="", help="Optional concept tag")

    scripts_cmd = subparsers.add_parser("scripts", help="Student script batch intake (Stage 05)")
    scripts_sub = scripts_cmd.add_subparsers(dest="scripts_command", required=True)
    scripts_ingest_cmd = scripts_sub.add_parser("ingest", help="Import script batch, assess quality, and validate bindings")
    scripts_ingest_cmd.add_argument("--case", required=True, help="Path to case directory")

    answers_cmd = subparsers.add_parser("answers", help="Answer region mapping and PaddleOCR evidence (Stage 06)")
    answers_sub = answers_cmd.add_subparsers(dest="answers_command", required=True)
    answers_map_cmd = answers_sub.add_parser("map", help="Run OCR checkpoints, map answers, and emit answer-evidence.jsonl")
    answers_map_cmd.add_argument("--case", required=True, help="Path to case directory")

    ext_cmd = subparsers.add_parser("extraction", help="Extraction acceptance test (Stage 06A)")
    ext_sub = ext_cmd.add_subparsers(dest="extraction_command", required=True)
    ext_plan_cmd = ext_sub.add_parser("plan", help="Plan extraction calls for development/holdout split")
    ext_plan_cmd.add_argument("--case", required=True, help="Path to case directory")
    ext_plan_cmd.add_argument("--split", default="development", choices=["development", "holdout"])
    ext_plan_cmd.add_argument("--dry-run", action="store_true")
    ext_eval_cmd = ext_sub.add_parser("evaluate", help="Evaluate extraction variants and check acceptance gate")
    ext_eval_cmd.add_argument("--case", required=True, help="Path to case directory")
    ext_eval_cmd.add_argument("--split", required=True, choices=["development", "holdout"])
    ext_eval_cmd.add_argument("--mode", required=True, choices=["replay", "live"])
    ext_eval_cmd.add_argument("--max-paid-calls", type=int, default=None)
    ext_eval_cmd.add_argument("--max-cost-micro-usd", type=int, default=None)

    grade_cmd = subparsers.add_parser("grade", help="Criterion grading and verification (Stages 07-08)")
    grade_sub = grade_cmd.add_subparsers(dest="grade_command", required=True)
    grade_run_cmd = grade_sub.add_parser("run", help="Run Stage 07 criterion grading on mapped scripts")
    grade_run_cmd.add_argument("--case", required=True, help="Path to case directory")
    grade_run_cmd.add_argument("--mode", default="auto", choices=["auto", "dry_run", "replay", "live"])
    grade_verify_cmd = grade_sub.add_parser("verify", help="Run Stage 08 verification and priority review routing")
    grade_verify_cmd.add_argument("--case", required=True, help="Path to case directory")
    grade_verify_cmd.add_argument("--mode", default="auto", choices=["auto", "dry_run", "replay", "live"])
    grade_verify_cmd.add_argument("--deadline-seconds", type=float, default=None)

    review_cmd = subparsers.add_parser("review", help="Tutor review queue, decisions, and score approval (Stage 09)")
    review_sub = review_cmd.add_subparsers(dest="review_command", required=True)
    rev_export_cmd = review_sub.add_parser("export", help="Export scoped priority review queue")
    rev_export_cmd.add_argument("--case", required=True, help="Path to case directory")
    rev_export_cmd.add_argument("--include-closed", action="store_true")
    rev_apply_cmd = review_sub.add_parser("apply", help="Apply tutor review decisions with optimistic locking")
    rev_apply_cmd.add_argument("--case", required=True, help="Path to case directory")
    rev_apply_cmd.add_argument("--decisions", required=True, help="Path to review-decisions.json")
    rev_apply_cmd.add_argument("--tutor", default="tutor_local")
    rev_apply_cmd.add_argument("--role", default="tutor")
    rev_approve_cmd = review_sub.add_parser("approve", help="Approve and lock reviewed scores for explicit script revisions")
    rev_approve_cmd.add_argument("--case", required=True, help="Path to case directory")
    rev_approve_cmd.add_argument("--selection", required=True, help="Path to ready-scripts.json")
    rev_approve_cmd.add_argument("--tutor", default="tutor_local")
    rev_approve_cmd.add_argument("--role", default="tutor")

    fb_cmd = subparsers.add_parser("feedback", help="Feedback generation and approval (Stage 09)")
    fb_sub = fb_cmd.add_subparsers(dest="feedback_command", required=True)
    fb_gen_cmd = fb_sub.add_parser("generate", help="Generate and validate feedback for approved score snapshots")
    fb_gen_cmd.add_argument("--case", required=True, help="Path to case directory")
    fb_gen_cmd.add_argument("--mode", default="dry_run", choices=["dry_run", "replay", "live"])
    fb_gen_cmd.add_argument("--edits", default=None, help="Optional JSON map of script_revision_id -> edit dict")
    fb_gen_cmd.add_argument("--tutor", default="tutor_local")
    fb_app_cmd = fb_sub.add_parser("approve", help="Approve exact score and feedback revision pairs")
    fb_app_cmd.add_argument("--case", required=True, help="Path to case directory")
    fb_app_cmd.add_argument("--selection", required=True, help="Path to reviewed-feedback.json")
    fb_app_cmd.add_argument("--tutor", default="tutor_local")
    fb_app_cmd.add_argument("--role", default="tutor")

    rel_cmd = subparsers.add_parser("release", help="Report assembly, validation, publishing, and amendment (Stage 10)")
    rel_sub = rel_cmd.add_subparsers(dest="release_command", required=True)
    rel_prev_cmd = rel_sub.add_parser("preview", help="Preview and validate release selection without delivering")
    rel_prev_cmd.add_argument("--case", required=True, help="Path to case directory")
    rel_prev_cmd.add_argument("--selection", required=True, help="Path to ready-reports.json")
    rel_prev_cmd.add_argument("--tutor", default="tutor_local")
    rel_prev_cmd.add_argument("--role", default="tutor")
    rel_pub_cmd = rel_sub.add_parser("publish", help="Commit and deliver approved report selection idempotently")
    rel_pub_cmd.add_argument("--case", required=True, help="Path to case directory")
    rel_pub_cmd.add_argument("--selection", required=True, help="Path to ready-reports.json")
    rel_pub_cmd.add_argument("--destination", default="sandbox", choices=["sandbox", "email_stub", "portal_stub"])
    rel_pub_cmd.add_argument("--request-key", required=True, help="Unique centre-scoped release idempotency key")
    rel_pub_cmd.add_argument("--tutor", default="tutor_local")
    rel_pub_cmd.add_argument("--role", default="tutor")

    batch_cmd = subparsers.add_parser("batch", help="Batch operations and status (Stage 11)")
    batch_sub = batch_cmd.add_subparsers(dest="batch_command", required=True)
    batch_status_cmd = batch_sub.add_parser("status", help="Inspect scoped batch operational status")
    batch_status_cmd.add_argument("--case", required=True, help="Path to case directory")

    worker_cmd = subparsers.add_parser("worker", help="Background stage worker and lease recovery (Stage 11)")
    worker_sub = worker_cmd.add_subparsers(dest="worker_command", required=True)
    worker_run_cmd = worker_sub.add_parser("run", help="Recover expired jobs, claim queued jobs, and commit outputs")
    worker_run_cmd.add_argument("--case", default=None, help="Optional case directory for env and summary output")
    worker_run_cmd.add_argument("--worker-id", default=None)
    worker_run_cmd.add_argument("--lease-seconds", type=float, default=60.0)
    worker_run_cmd.add_argument("--max-jobs", type=int, default=50)

    bench_cmd = subparsers.add_parser("benchmark", help="Real-script benchmark evaluation (Stage 12)")
    bench_sub = bench_cmd.add_subparsers(dest="benchmark_command", required=True)
    bench_eval_cmd = bench_sub.add_parser("evaluate", help="Compare text-only vs selective vision grading on real labels")
    bench_eval_cmd.add_argument("--case", required=True, help="Path to case directory")
    bench_eval_cmd.add_argument("--split", default="holdout", choices=["development", "holdout"])

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run CLI command, print machine-readable JSON, and return standard exit code."""
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return EXIT_INVALID_INPUT if exc.code != 0 else EXIT_OK

    if args.command == "doctor":
        exit_code, payload = run_doctor(
            Path(args.case),
            actor_id=args.actor,
            required_role=args.role,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "db" and args.db_command == "init":
        exit_code, payload = run_db_init(Path(args.case))
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "budget" and args.budget_command == "plan":
        exit_code, payload = run_budget_plan(
            Path(args.case),
            stage_name=args.stage,
            dry_run=args.dry_run,
            requests_file=Path(args.requests) if args.requests else None,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "exam" and args.exam_command == "ingest":
        exit_code, payload = run_exam_ingest(Path(args.case))
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "rubric" and args.rubric_command == "draft":
        exit_code, payload = run_rubric_draft(Path(args.case))
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "rubric" and args.rubric_command == "approve":
        exit_code, payload = run_rubric_approve(
            Path(args.case),
            review_path=Path(args.review),
            tutor=args.tutor,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "book" and args.book_command == "index":
        exit_code, payload = run_book_index(Path(args.case))
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "book" and args.book_command == "lookup":
        exit_code, payload = run_book_lookup(
            Path(args.case),
            query=args.query,
            concept=args.concept,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "scripts" and args.scripts_command == "ingest":
        exit_code, payload = run_scripts_ingest(Path(args.case))
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "answers" and args.answers_command == "map":
        exit_code, payload = run_answers_map(Path(args.case))
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "extraction" and args.extraction_command == "plan":
        exit_code, payload = run_extraction_plan(
            Path(args.case),
            split_name=args.split,
            dry_run=args.dry_run,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "extraction" and args.extraction_command == "evaluate":
        exit_code, payload = run_extraction_evaluate(
            Path(args.case),
            split_name=args.split,
            mode=args.mode,
            max_paid_calls=args.max_paid_calls,
            max_cost_micro_usd=args.max_cost_micro_usd,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "grade" and args.grade_command == "run":
        exit_code, payload = run_grade_run(Path(args.case), mode=args.mode)
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "grade" and args.grade_command == "verify":
        exit_code, payload = run_grade_verify(
            Path(args.case),
            mode=args.mode,
            deadline_seconds=args.deadline_seconds,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "review" and args.review_command == "export":
        exit_code, payload = run_review_export(
            Path(args.case),
            include_closed=args.include_closed,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "review" and args.review_command == "apply":
        exit_code, payload = run_review_apply(
            Path(args.case),
            decisions_path=Path(args.decisions),
            tutor=args.tutor,
            role=args.role,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "review" and args.review_command == "approve":
        exit_code, payload = run_review_approve(
            Path(args.case),
            selection_path=Path(args.selection),
            tutor=args.tutor,
            role=args.role,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "feedback" and args.feedback_command == "generate":
        exit_code, payload = run_feedback_generate(
            Path(args.case),
            mode=args.mode,
            edits_path=Path(args.edits) if args.edits else None,
            tutor=args.tutor,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "feedback" and args.feedback_command == "approve":
        exit_code, payload = run_feedback_approve(
            Path(args.case),
            selection_path=Path(args.selection),
            tutor=args.tutor,
            role=args.role,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "release" and args.release_command == "preview":
        exit_code, payload = run_release_preview(
            Path(args.case),
            selection_path=Path(args.selection),
            tutor=args.tutor,
            role=args.role,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "release" and args.release_command == "publish":
        exit_code, payload = run_release_publish(
            Path(args.case),
            selection_path=Path(args.selection),
            destination=args.destination,
            request_key=args.request_key,
            tutor=args.tutor,
            role=args.role,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "batch" and args.batch_command == "status":
        exit_code, payload = run_batch_status(Path(args.case))
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "worker" and args.worker_command == "run":
        exit_code, payload = run_worker_run(
            case_dir=Path(args.case) if args.case else None,
            worker_id=args.worker_id,
            lease_seconds=args.lease_seconds,
            max_jobs=args.max_jobs,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    if args.command == "benchmark" and args.benchmark_command == "evaluate":
        exit_code, payload = run_benchmark_evaluate(
            Path(args.case),
            split_name=args.split,
        )
        print(json.dumps(payload, indent=2))
        return exit_code

    return EXIT_INVALID_INPUT


if __name__ == "__main__":
    sys.exit(main())
