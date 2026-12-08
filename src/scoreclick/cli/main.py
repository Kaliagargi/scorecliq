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
from scoreclick.core.domain import Role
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
    RenderProfile,
    check_exam_structure,
    map_key_to_questions,
    read_case_manifest,
    read_exam_structure,
    register_document,
    render_pages,
    save_exam_draft_revision,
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

    return EXIT_INVALID_INPUT


if __name__ == "__main__":
    sys.exit(main())
