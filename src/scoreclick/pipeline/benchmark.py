"""Stage 12 · real-script benchmark: gold datasets, exam splits, grading variant comparison, workflow & manual baseline metrics."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from scoreclick.core.errors import InvalidInputError
from scoreclick.pipeline.exam_intake import QuestionItem
from scoreclick.pipeline.grading import (
    Observations,
    assess_diagram,
    assess_equation,
    assess_numerical,
    assess_objective,
    assess_theory,
)
from scoreclick.pipeline.rubric import QuestionRubric, RubricDraft


@dataclass(frozen=True, slots=True)
class ReferenceQuestionLabel:
    """Teacher-reviewed gold reference for a single student question answer."""

    script_id: str
    content_sha256: str
    exam_id: str
    exam_revision_id: str
    question_id: str
    question_type: str
    scan_quality: str  # clean | skewed | low_contrast | clipped
    teacher_half_marks: int
    max_half_marks: int
    criterion_marks: dict[str, int]
    matching_evidence: str
    review_disposition: str  # matched | confirmed_blank | needs_review
    second_marker_half_marks: int | None = None
    teacher_disagreement: bool = False
    disagreement_note: str | None = None
    ocr_text: str = ""
    crop_refs: tuple[str, ...] = ()
    diagram_links: tuple[dict[str, str], ...] = ()
    useful_feedback: bool | None = None
    critical_item: bool = False


@dataclass(frozen=True, slots=True)
class GoldDataset:
    """Validated real-script gold dataset preserving unresolved teacher disagreements."""

    exams: dict[str, dict[str, Any]]
    rubrics_by_exam: dict[str, RubricDraft]
    labels: tuple[ReferenceQuestionLabel, ...]
    teacher_disagreements: tuple[ReferenceQuestionLabel, ...]
    scripts_by_id: dict[str, dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "exam_count": len(self.exams),
            "script_count": len(self.scripts_by_id),
            "label_count": len(self.labels),
            "teacher_disagreement_count": len(self.teacher_disagreements),
        }


@dataclass(frozen=True, slots=True)
class EvaluationSplit:
    """Strictly isolated development vs holdout exam split."""

    development_exam_ids: tuple[str, ...]
    holdout_exam_ids: tuple[str, ...]
    development_labels: tuple[ReferenceQuestionLabel, ...]
    holdout_labels: tuple[ReferenceQuestionLabel, ...]
    rubrics_by_exam: dict[str, RubricDraft]
    holdout_never_tuned: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "development_exam_ids": list(self.development_exam_ids),
            "holdout_exam_ids": list(self.holdout_exam_ids),
            "development_label_count": len(self.development_labels),
            "holdout_label_count": len(self.holdout_labels),
            "holdout_never_tuned": self.holdout_never_tuned,
        }


@dataclass(frozen=True, slots=True)
class QuestionPrediction:
    """Predicted mark, review flag, and telemetry for one question under a benchmark variant."""

    script_id: str
    question_id: str
    question_type: str
    scan_quality: str
    predicted_half_marks: int | None
    max_half_marks: int
    pending_visual: bool
    flagged_for_review: bool
    used_vision: bool
    provider_calls: int
    cost_micro_usd: int
    tutor_review_minutes: float
    useful_feedback: bool | None = None


@dataclass(frozen=True, slots=True)
class Predictions:
    """Benchmark variant execution result with baseline-vs-vision deltas and cost/time accounting."""

    variant: str
    split_name: str
    items: tuple[QuestionPrediction, ...]
    errors_corrected_by_vision: int
    errors_introduced_by_vision: int
    unflagged_marking_errors: int
    tutor_review_minutes: float
    provider_calls: int
    cost_micro_usd: int
    visual_coverage: dict[str, Any]
    baseline_reference: dict[str, int | None] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "variant": self.variant,
            "split_name": self.split_name,
            "prediction_count": len(self.items),
            "errors_corrected_by_vision": self.errors_corrected_by_vision,
            "errors_introduced_by_vision": self.errors_introduced_by_vision,
            "unflagged_marking_errors": self.unflagged_marking_errors,
            "tutor_review_minutes": round(self.tutor_review_minutes, 3),
            "provider_calls": self.provider_calls,
            "cost_micro_usd": self.cost_micro_usd,
            "visual_coverage": dict(self.visual_coverage),
        }


@dataclass(frozen=True, slots=True)
class Metrics:
    """Exact agreement, error rates, review coverage, feedback utility, and type/quality breakdowns with denominators."""

    exact_question_agreement: dict[str, Any]
    question_mark_mae: dict[str, Any]
    script_mark_mae: dict[str, Any]
    critical_misses: dict[str, Any]
    unflagged_errors: dict[str, Any]
    review_coverage: dict[str, Any]
    useful_feedback: dict[str, Any]
    by_question_type: dict[str, dict[str, Any]]
    by_scan_quality: dict[str, dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "exact_question_agreement": self.exact_question_agreement,
            "question_mark_mae": self.question_mark_mae,
            "script_mark_mae": self.script_mark_mae,
            "critical_misses": self.critical_misses,
            "unflagged_errors": self.unflagged_errors,
            "review_coverage": self.review_coverage,
            "useful_feedback": self.useful_feedback,
            "by_question_type": self.by_question_type,
            "by_scan_quality": self.by_scan_quality,
        }


@dataclass(frozen=True, slots=True)
class WorkflowMetrics:
    """Operational tutor/founder time and next-test SLA metrics without fabricated missing timings."""

    scanning_minutes: float | None
    setup_minutes: float | None
    review_minutes: float | None
    release_minutes: float | None
    total_active_tutor_minutes: float | None
    elapsed_turnaround_minutes: float | None
    share_released_before_next_test: dict[str, Any]
    incomplete_scripts: int
    next_test_misses: int
    manual_founder_interventions: int
    missing_timings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "scanning_minutes": self.scanning_minutes,
            "setup_minutes": self.setup_minutes,
            "review_minutes": self.review_minutes,
            "release_minutes": self.release_minutes,
            "total_active_tutor_minutes": self.total_active_tutor_minutes,
            "elapsed_turnaround_minutes": self.elapsed_turnaround_minutes,
            "share_released_before_next_test": self.share_released_before_next_test,
            "incomplete_scripts": self.incomplete_scripts,
            "next_test_misses": self.next_test_misses,
            "manual_founder_interventions": self.manual_founder_interventions,
            "missing_timings": list(self.missing_timings),
        }


@dataclass(frozen=True, slots=True)
class PilotComparison:
    """Manual vs pilot workload comparison surfacing missing timings and mark discrepancies honestly."""

    baseline_total_minutes: float | None
    pilot_total_minutes: float | None
    time_reduction_pct: float | None
    meets_30pct_target: bool | None
    missing_timings: tuple[str, ...]
    mark_discrepancies: tuple[dict[str, Any], ...]
    pilot_gates: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline_total_minutes": self.baseline_total_minutes,
            "pilot_total_minutes": self.pilot_total_minutes,
            "time_reduction_pct": round(self.time_reduction_pct, 2) if self.time_reduction_pct is not None else None,
            "meets_30pct_target": self.meets_30pct_target,
            "missing_timings": list(self.missing_timings),
            "mark_discrepancies": list(self.mark_discrepancies),
            "pilot_gates": dict(self.pilot_gates),
        }


# 1. load_reference_labels
def load_reference_labels(
    exams: Sequence[Mapping[str, Any]],
    labels: Sequence[Mapping[str, Any]],
) -> GoldDataset:
    """Require real script references, record unresolved teacher disagreements, and store criterion/evidence labels."""
    if not exams or not labels:
        raise InvalidInputError("Real benchmark exams and reference labels are required")

    exams_by_id: dict[str, dict[str, Any]] = {}
    rubrics_by_exam: dict[str, RubricDraft] = {}
    for ex in exams:
        eid = str(ex.get("exam_id") or "").strip()
        erid = str(ex.get("exam_revision_id") or "").strip()
        if not eid or not erid:
            raise InvalidInputError("Each exam entry requires exam_id and exam_revision_id")
        exams_by_id[eid] = dict(ex)
        if "rubric" in ex and ex["rubric"] is not None:
            rub = ex["rubric"] if isinstance(ex["rubric"], RubricDraft) else RubricDraft.from_dict(dict(ex["rubric"]))
            rubrics_by_exam[eid] = rub

    parsed_labels: list[ReferenceQuestionLabel] = []
    disagreements: list[ReferenceQuestionLabel] = []
    scripts_by_id: dict[str, dict[str, Any]] = {}

    for row in labels:
        source_kind = str(row.get("source_kind", "real_script")).strip().lower()
        if source_kind != "real_script":
            raise InvalidInputError(
                f"Benchmark requires real handwritten script references, got source_kind='{source_kind}'"
            )
        sid = str(row.get("script_id") or "").strip()
        csha = str(row.get("content_sha256") or "").strip()
        eid = str(row.get("exam_id") or "").strip()
        qid = str(row.get("question_id") or "").strip()
        if not sid or not csha or not eid or not qid:
            raise InvalidInputError("Each reference label requires script_id, content_sha256, exam_id, and question_id")
        if eid not in exams_by_id:
            raise InvalidInputError(f"Label references unknown exam_id '{eid}'")
        erid = str(row.get("exam_revision_id") or exams_by_id[eid]["exam_revision_id"]).strip()

        matching_ev = str(row.get("matching_evidence") or "").strip()
        disp = str(row.get("review_disposition") or "").strip()
        if not matching_ev or not disp:
            raise InvalidInputError(f"Label ({sid}, {qid}) requires matching_evidence and review_disposition")

        t_hm = int(row["teacher_half_marks"])
        mx_hm = int(row["max_half_marks"])
        crit_marks = {str(k): int(v) for k, v in dict(row.get("criterion_marks") or {}).items()}
        if not crit_marks:
            raise InvalidInputError(f"Label ({sid}, {qid}) must record criterion_marks")

        sec_hm = int(row["second_marker_half_marks"]) if row.get("second_marker_half_marks") is not None else None
        has_disagree = bool(row.get("teacher_disagreement", False)) or (sec_hm is not None and sec_hm != t_hm)

        ref = ReferenceQuestionLabel(
            script_id=sid,
            content_sha256=csha,
            exam_id=eid,
            exam_revision_id=erid,
            question_id=qid,
            question_type=str(row.get("question_type", "theory")).strip().lower(),
            scan_quality=str(row.get("scan_quality", "clean")).strip().lower(),
            teacher_half_marks=t_hm,
            max_half_marks=mx_hm,
            criterion_marks=crit_marks,
            matching_evidence=matching_ev,
            review_disposition=disp,
            second_marker_half_marks=sec_hm,
            teacher_disagreement=has_disagree,
            disagreement_note=row.get("disagreement_note"),
            ocr_text=str(row.get("ocr_text", matching_ev)),
            crop_refs=tuple(str(c) for c in row.get("crop_refs", ())),
            diagram_links=tuple(dict(d) for d in row.get("diagram_links", ())),
            useful_feedback=row.get("useful_feedback"),
            critical_item=bool(row.get("critical_item", False)),
        )
        parsed_labels.append(ref)
        if has_disagree:
            disagreements.append(ref)
        scripts_by_id[sid] = {"script_id": sid, "content_sha256": csha, "exam_id": eid, "exam_revision_id": erid}

    return GoldDataset(
        exams=exams_by_id,
        rubrics_by_exam=rubrics_by_exam,
        labels=tuple(parsed_labels),
        teacher_disagreements=tuple(disagreements),
        scripts_by_id=scripts_by_id,
    )


# 2. split_by_exam
def split_by_exam(
    dataset: GoldDataset,
    assignments: Mapping[str, str],
) -> EvaluationSplit:
    """Pin separate development and holdout exams; reject repeated exam revisions and cross-split scripts."""
    dev_exams: list[str] = []
    hold_exams: list[str] = []
    seen_revs: dict[str, str] = {}

    for eid, ex_meta in dataset.exams.items():
        raw_split = assignments.get(eid)
        if not raw_split:
            raise InvalidInputError(f"Missing split assignment for exam '{eid}'")
        sp = raw_split.strip().lower()
        if sp not in {"development", "holdout"}:
            raise InvalidInputError(f"Invalid split '{raw_split}' for exam '{eid}'")

        erid = str(ex_meta["exam_revision_id"])
        if erid in seen_revs and seen_revs[erid] != sp:
            raise InvalidInputError(
                f"Exam revision '{erid}' cannot appear in both development and holdout splits"
            )
        seen_revs[erid] = sp
        if sp == "development":
            dev_exams.append(eid)
        else:
            hold_exams.append(eid)

    if not dev_exams or not hold_exams:
        raise InvalidInputError("Benchmark requires at least one development exam and one separate holdout exam")

    dev_labels: list[ReferenceQuestionLabel] = []
    hold_labels: list[ReferenceQuestionLabel] = []
    dev_scripts: set[str] = set()
    hold_scripts: set[str] = set()
    dev_hashes: set[str] = set()
    hold_hashes: set[str] = set()

    for lbl in dataset.labels:
        sp = assignments[lbl.exam_id].strip().lower()
        if sp == "development":
            dev_labels.append(lbl)
            dev_scripts.add(lbl.script_id)
            dev_hashes.add(lbl.content_sha256)
        else:
            hold_labels.append(lbl)
            hold_scripts.add(lbl.script_id)
            hold_hashes.add(lbl.content_sha256)

    cross_scripts = dev_scripts & hold_scripts
    if cross_scripts:
        raise InvalidInputError(f"Duplicate script(s) cross development/holdout boundary: {sorted(cross_scripts)}")
    cross_hashes = dev_hashes & hold_hashes
    if cross_hashes:
        raise InvalidInputError("Identical script PDF content hash crosses development/holdout boundary")

    return EvaluationSplit(
        development_exam_ids=tuple(sorted(dev_exams)),
        holdout_exam_ids=tuple(sorted(hold_exams)),
        development_labels=tuple(dev_labels),
        holdout_labels=tuple(hold_labels),
        rubrics_by_exam=dataset.rubrics_by_exam,
        holdout_never_tuned=True,
    )


def _grade_label_locally(
    lbl: ReferenceQuestionLabel,
    qrub: QuestionRubric,
    *,
    enable_vision: bool,
    vision_predictor: Callable[[ReferenceQuestionLabel, QuestionRubric], tuple[int | None, bool, int, int]] | None = None,
    text_only_baseline: dict[str, int | None] | None = None,
) -> tuple[QuestionPrediction, bool, bool]:
    qitem = QuestionItem(lbl.question_id, lbl.question_id, lbl.question_id, lbl.max_half_marks)
    is_visual = lbl.question_type == "diagram" or (
        lbl.question_type in {"numerical", "equation"} and ("?" in lbl.ocr_text or lbl.scan_quality != "clean")
    )

    # Text-only baseline: keep unsupported visual criteria pending instead of hallucinating from text!
    if not enable_vision and lbl.question_type == "diagram":
        pred = QuestionPrediction(
            script_id=lbl.script_id,
            question_id=lbl.question_id,
            question_type=lbl.question_type,
            scan_quality=lbl.scan_quality,
            predicted_half_marks=None,
            max_half_marks=lbl.max_half_marks,
            pending_visual=True,
            flagged_for_review=True,
            used_vision=False,
            provider_calls=0,
            cost_micro_usd=0,
            tutor_review_minutes=1.5,
            useful_feedback=lbl.useful_feedback,
        )
        return pred, False, False

    if enable_vision and is_visual and vision_predictor is not None:
        v_marks, v_flag, v_calls, v_cost = vision_predictor(lbl, qrub)
        pred_hm = v_marks
        flagged = v_flag
        calls = v_calls
        cost = v_cost
        used_vision = True
    else:
        obs = Observations(
            answer_id=f"bench_{lbl.script_id}_{lbl.question_id}",
            question_id=lbl.question_id,
            answer_status=lbl.review_disposition,
            answer_type=lbl.question_type,
            text=lbl.ocr_text,
            alternatives=(),
            equation_tokens=(),
            diagram_links=lbl.diagram_links if enable_vision else (),
            region_ids=("reg_1",),
            crop_refs=lbl.crop_refs,
            crossed_out=False,
            needs_review=(lbl.review_disposition == "needs_review"),
            review_reason=None,
            second_read_attempted=False,
            second_read_text=None,
            evidence_hash="bench_eh",
            criterion_hashes={},
        )
        if lbl.question_type == "mcq":
            drafts = assess_objective(qitem, obs, qrub)
        elif lbl.question_type == "numerical":
            drafts = assess_numerical(qitem, obs, qrub)
        elif lbl.question_type == "equation":
            drafts = assess_equation(qitem, obs, qrub)
        elif lbl.question_type == "diagram":
            drafts = assess_diagram(qitem, lbl.crop_refs, qrub, observations=obs)
        else:
            drafts = assess_theory(qitem, obs, qrub)

        if all(d.status == "scored" and d.awarded_half_marks is not None for d in drafts):
            pred_hm = min(lbl.max_half_marks, sum(int(d.awarded_half_marks or 0) for d in drafts))
            flagged = False
        else:
            pred_hm = None
            flagged = True
        calls = 0
        cost = 0
        used_vision = False

    if not enable_vision and lbl.scan_quality != "clean" and pred_hm is None:
        flagged = True

    corrected = False
    introduced = False
    if enable_vision and text_only_baseline is not None:
        key = f"{lbl.script_id}:{lbl.question_id}"
        base_hm = text_only_baseline.get(key)
        base_ok = base_hm == lbl.teacher_half_marks
        cur_ok = pred_hm == lbl.teacher_half_marks
        if not base_ok and cur_ok:
            corrected = True
        elif base_ok and not cur_ok:
            introduced = True

    tutor_mins = 1.2 if flagged else 0.2
    pred = QuestionPrediction(
        script_id=lbl.script_id,
        question_id=lbl.question_id,
        question_type=lbl.question_type,
        scan_quality=lbl.scan_quality,
        predicted_half_marks=pred_hm,
        max_half_marks=lbl.max_half_marks,
        pending_visual=False,
        flagged_for_review=flagged,
        used_vision=used_vision,
        provider_calls=calls,
        cost_micro_usd=cost,
        tutor_review_minutes=tutor_mins,
        useful_feedback=lbl.useful_feedback,
    )
    return pred, corrected, introduced


# 3. run_benchmark_variant
def run_benchmark_variant(
    split: EvaluationSplit,
    configuration: Mapping[str, Any],
    *,
    split_name: str = "holdout",
    adapters: Mapping[str, Any] | None = None,
) -> Predictions:
    """Compare paddle_text_only vs paddle_plus_selective_vision on the same scripts holding local checks/rubrics fixed."""
    variant = str(configuration.get("variant", "paddle_text_only")).strip().lower()
    if variant not in {"paddle_text_only", "paddle_plus_selective_vision"}:
        raise InvalidInputError(f"Unsupported benchmark variant '{variant}'")
    sp_norm = split_name.strip().lower()
    target_labels = split.holdout_labels if sp_norm == "holdout" else split.development_labels
    enable_vision = variant == "paddle_plus_selective_vision"

    baseline_ref: dict[str, int | None] = dict(configuration.get("baseline_predictions") or {})
    if enable_vision and not baseline_ref:
        base_run = run_benchmark_variant(split, {"variant": "paddle_text_only"}, split_name=sp_norm, adapters=adapters)
        baseline_ref = {f"{p.script_id}:{p.question_id}": p.predicted_half_marks for p in base_run.items}

    vision_predictor = (adapters or {}).get("vision_predictor")
    preds: list[QuestionPrediction] = []
    corrected_cnt = 0
    introduced_cnt = 0
    unflagged_err = 0
    total_mins = 0.0
    total_calls = 0
    total_cost = 0
    visual_total = 0
    visual_covered = 0

    for lbl in target_labels:
        rub = split.rubrics_by_exam.get(lbl.exam_id)
        if rub is None:
            raise InvalidInputError(f"Approved rubric missing for exam '{lbl.exam_id}'")
        qrub = next((q for q in rub.questions if q.question_id == lbl.question_id), None)
        if qrub is None:
            raise InvalidInputError(f"Question '{lbl.question_id}' missing from approved rubric of '{lbl.exam_id}'")

        if lbl.question_type == "diagram":
            visual_total += 1

        pred, corr, intr = _grade_label_locally(
            lbl,
            qrub,
            enable_vision=enable_vision,
            vision_predictor=vision_predictor,
            text_only_baseline=baseline_ref if enable_vision else None,
        )
        if lbl.question_type == "diagram" and not pred.pending_visual and pred.predicted_half_marks is not None:
            visual_covered += 1
        if corr:
            corrected_cnt += 1
        if intr:
            introduced_cnt += 1
        if not pred.flagged_for_review and pred.predicted_half_marks != lbl.teacher_half_marks:
            unflagged_err += 1

        total_mins += pred.tutor_review_minutes
        total_calls += pred.provider_calls
        total_cost += pred.cost_micro_usd
        preds.append(pred)

    return Predictions(
        variant=variant,
        split_name=sp_norm,
        items=tuple(preds),
        errors_corrected_by_vision=corrected_cnt,
        errors_introduced_by_vision=introduced_cnt,
        unflagged_marking_errors=unflagged_err,
        tutor_review_minutes=total_mins,
        provider_calls=total_calls,
        cost_micro_usd=total_cost,
        visual_coverage={
            "covered": visual_covered,
            "total_visual": visual_total,
            "rate": round(visual_covered / visual_total, 4) if visual_total > 0 else None,
        },
        baseline_reference={f"{p.script_id}:{p.question_id}": p.predicted_half_marks for p in preds},
    )


# 4. compute_quality_metrics
def compute_quality_metrics(
    gold: GoldDataset | Sequence[ReferenceQuestionLabel],
    predictions: Predictions,
    *,
    min_examples_for_type_verification: int = 5,
) -> Metrics:
    """Report agreement, mark errors, critical misses, unflagged errors, coverage, and useful feedback with denominators."""
    gold_labels = gold.labels if isinstance(gold, GoldDataset) else tuple(gold)
    gold_map = {(l.script_id, l.question_id): l for l in gold_labels}

    exact_num = 0
    scored_den = 0
    abs_q_err = 0
    crit_num = 0
    crit_den = 0
    err_total = 0
    flagged_err = 0
    unflagged_err = 0
    useful_num = 0
    useful_den = 0

    script_pred_sums: dict[str, int] = {}
    script_gold_sums: dict[str, int] = {}
    by_qtype: dict[str, dict[str, int]] = {}
    by_quality: dict[str, dict[str, int]] = {}

    for p in predictions.items:
        lbl = gold_map.get((p.script_id, p.question_id))
        if lbl is None:
            continue

        qt = p.question_type
        sq = p.scan_quality
        by_qtype.setdefault(qt, {"total": 0, "exact": 0, "scored": 0, "unflagged_errors": 0, "pending": 0})
        by_quality.setdefault(sq, {"total": 0, "exact": 0, "scored": 0, "unflagged_errors": 0, "pending": 0})
        by_qtype[qt]["total"] += 1
        by_quality[sq]["total"] += 1

        if lbl.useful_feedback is not None:
            useful_den += 1
            if lbl.useful_feedback:
                useful_num += 1

        if lbl.critical_item:
            crit_den += 1
            if not p.flagged_for_review and p.predicted_half_marks != lbl.teacher_half_marks:
                crit_num += 1

        is_wrong = p.predicted_half_marks != lbl.teacher_half_marks
        if is_wrong:
            err_total += 1
            if p.flagged_for_review:
                flagged_err += 1
            else:
                unflagged_err += 1
                by_qtype[qt]["unflagged_errors"] += 1
                by_quality[sq]["unflagged_errors"] += 1

        if p.predicted_half_marks is not None:
            scored_den += 1
            by_qtype[qt]["scored"] += 1
            by_quality[sq]["scored"] += 1
            abs_q_err += abs(p.predicted_half_marks - lbl.teacher_half_marks)
            if p.predicted_half_marks == lbl.teacher_half_marks:
                exact_num += 1
                by_qtype[qt]["exact"] += 1
                by_quality[sq]["exact"] += 1
            script_pred_sums[p.script_id] = script_pred_sums.get(p.script_id, 0) + p.predicted_half_marks
            script_gold_sums[p.script_id] = script_gold_sums.get(p.script_id, 0) + lbl.teacher_half_marks
        else:
            by_qtype[qt]["pending"] += 1
            by_quality[sq]["pending"] += 1

    script_den = len(script_pred_sums)
    script_err_sum = sum(abs(script_pred_sums[s] - script_gold_sums[s]) for s in script_pred_sums)

    for qt, d in by_qtype.items():
        d["verified"] = d["total"] >= min_examples_for_type_verification

    return Metrics(
        exact_question_agreement={
            "numerator": exact_num,
            "denominator": scored_den,
            "rate": round(exact_num / scored_den, 4) if scored_den else None,
        },
        question_mark_mae={
            "numerator": abs_q_err,
            "denominator": scored_den,
            "mae_half_marks": round(abs_q_err / scored_den, 4) if scored_den else None,
        },
        script_mark_mae={
            "numerator": script_err_sum,
            "denominator": script_den,
            "mae_half_marks": round(script_err_sum / script_den, 4) if script_den else None,
        },
        critical_misses={
            "numerator": crit_num,
            "denominator": crit_den,
            "rate": round(crit_num / crit_den, 4) if crit_den else None,
        },
        unflagged_errors={
            "numerator": unflagged_err,
            "denominator": len(predictions.items),
            "rate": round(unflagged_err / len(predictions.items), 4) if predictions.items else None,
        },
        review_coverage={
            "numerator": flagged_err,
            "denominator": err_total,
            "rate": round(flagged_err / err_total, 4) if err_total else 1.0,
        },
        useful_feedback={
            "numerator": useful_num,
            "denominator": useful_den,
            "rate": round(useful_num / useful_den, 4) if useful_den else None,
        },
        by_question_type=by_qtype,
        by_scan_quality=by_quality,
    )


# 5. measure_batch_workflow
def measure_batch_workflow(
    batch_run: Mapping[str, Any],
    tutor_log: Mapping[str, Any],
) -> WorkflowMetrics:
    """Record scanning/setup/review/release minutes, turnaround, SLA share, and founder interventions without estimating missing timings."""
    missing: list[str] = []

    def _opt_float(key: str) -> float | None:
        val = tutor_log.get(key)
        if val is None:
            missing.append(key)
            return None
        return float(val)

    scan_m = _opt_float("scanning_minutes")
    setup_m = _opt_float("setup_minutes")
    rev_m = _opt_float("review_minutes")
    rel_m = _opt_float("release_minutes")
    turn_m = tutor_log.get("elapsed_turnaround_minutes")
    if turn_m is None:
        missing.append("elapsed_turnaround_minutes")
        turn_val = None
    else:
        turn_val = float(turn_m)

    total_active = (
        round(scan_m + setup_m + rev_m + rel_m, 3)
        if None not in (scan_m, setup_m, rev_m, rel_m)
        else None
    )

    total_complete = int(batch_run.get("total_complete_scripts", 0))
    released_before = int(batch_run.get("released_before_next_test", 0))
    incomplete = int(batch_run.get("incomplete_scripts", 0))
    next_test_misses = max(0, total_complete - released_before)
    interventions = int(tutor_log.get("manual_founder_interventions", 0))

    return WorkflowMetrics(
        scanning_minutes=scan_m,
        setup_minutes=setup_m,
        review_minutes=rev_m,
        release_minutes=rel_m,
        total_active_tutor_minutes=total_active,
        elapsed_turnaround_minutes=turn_val,
        share_released_before_next_test={
            "numerator": released_before,
            "denominator": total_complete,
            "rate": round(released_before / total_complete, 4) if total_complete > 0 else None,
        },
        incomplete_scripts=incomplete,
        next_test_misses=next_test_misses,
        manual_founder_interventions=interventions,
        missing_timings=tuple(missing),
    )


# 6. compare_with_manual
def compare_with_manual(
    baseline: Mapping[str, Any],
    pilot: Mapping[str, Any],
) -> PilotComparison:
    """Compare real timed manual full-paper sessions against pilot; expose missing timings and mark discrepancies honestly."""
    missing: list[str] = []
    base_mins = baseline.get("total_active_tutor_minutes")
    if base_mins is None:
        parts = [baseline.get(k) for k in ("grading_minutes", "review_minutes", "feedback_minutes", "release_minutes")]
        if any(p is None for p in parts) or not parts:
            missing.append("baseline.total_active_tutor_minutes")
            base_total = None
        else:
            base_total = float(sum(float(p) for p in parts if p is not None))
    else:
        base_total = float(base_mins)

    pilot_wf = pilot.get("workflow")
    if isinstance(pilot_wf, WorkflowMetrics):
        pilot_total = pilot_wf.total_active_tutor_minutes
        missing.extend(f"pilot.{m}" for m in pilot_wf.missing_timings)
        next_test_misses = pilot_wf.next_test_misses
    else:
        pilot_total = float(pilot["total_active_tutor_minutes"]) if pilot.get("total_active_tutor_minutes") is not None else None
        if pilot_total is None:
            missing.append("pilot.total_active_tutor_minutes")
        next_test_misses = int(pilot.get("next_test_misses", 0))

    if base_total is not None and base_total > 0 and pilot_total is not None:
        reduction_pct = ((base_total - pilot_total) / base_total) * 100.0
        meets_target = reduction_pct >= 30.0
    else:
        reduction_pct = None
        meets_target = None

    discrepancies: list[dict[str, Any]] = list(pilot.get("mark_discrepancies", ()))
    if (
        baseline.get("paper_max_half_marks") is not None
        and pilot.get("paper_max_half_marks") is not None
        and int(baseline["paper_max_half_marks"]) != int(pilot["paper_max_half_marks"])
    ):
        discrepancies.append(
            {
                "code": "paper_scale_mismatch",
                "baseline_max_half_marks": int(baseline["paper_max_half_marks"]),
                "pilot_max_half_marks": int(pilot["paper_max_half_marks"]),
            }
        )

    wrong_assoc = int(pilot.get("wrong_associations", 0))
    unreviewed_err = int(pilot.get("unreviewed_material_errors", 0))

    return PilotComparison(
        baseline_total_minutes=base_total,
        pilot_total_minutes=pilot_total,
        time_reduction_pct=reduction_pct,
        meets_30pct_target=meets_target,
        missing_timings=tuple(missing),
        mark_discrepancies=tuple(discrepancies),
        pilot_gates={
            "no_wrong_association": wrong_assoc == 0,
            "no_unreviewed_material_error": unreviewed_err == 0,
            "all_complete_returned_before_next_test": next_test_misses == 0,
            "proposed_30pct_time_reduction_met": meets_target,
        },
    )
