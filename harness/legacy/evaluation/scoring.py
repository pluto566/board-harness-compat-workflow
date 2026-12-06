"""Compare unconfirmed evaluations with the independently frozen labels."""

from ..draft import DRAFT_FIELDS, SCALARS, _normalized, _quote_range, check_draft, extract_rules
from ..recheck import RecheckError
from ..snapshot import ConfirmationRequired, json_object, manifest_id
from ..workflow import needs_confirmation, review

SOLVABLE = ("PASS", "REPIN")
BLOCKED = ("UNSAT", "NEEDS_CONFIRMATION")
# Roles in the independent pin table imply these A1..A4 mappings.
PIN_TABLE_MAPPINGS = {"subB0": "1234", "subB1": "1324"}
SOLUTION_KEYS = ("verdict", "before", "after", "moved_terminals")
RESULT_KEYS = (*SOLUTION_KEYS, "constraints", "question_codes", "matrix", "recheck")
DEMO_KEYS = (*SOLUTION_KEYS, "conflict_cavities")
ROUTES = ("manual", "rule", "model")


def _sequence(value):
    return "".join(map(str, value)) if value is not None else None


def _constraints(fields, locked_a, locked_b):
    return {"harness_id": fields["harness_id"], "required_boards": fields["required_boards"],
            "movable_ends": fields["movable_ends"], "locked_a": locked_a, "locked_b": locked_b,
            "protected_signals": ["GND", "PWR"], "max_moved": fields["max_moved"]}


def _expected(label):
    fields, before, after = label["fields"], label["before"], label["after"]
    expected = {"fields": fields, **{k: label[k] for k in (*SOLUTION_KEYS, "question_codes")}}
    expected.update(constraints=None, matrix=None, recheck=None)
    if label["verdict"] != "NEEDS_CONFIRMATION":
        expected.update(
            constraints=_constraints(fields, label["locked_a"], label["locked_b"]),
            matrix={board: {"required": board in fields["required_boards"],
                            "before": before == target, "after": after == target if after is not None else None}
                    for board, target in PIN_TABLE_MAPPINGS.items()},
            recheck="passed",
        )
    return expected


def _project(result, evidence):
    scope = None
    if "constraints" in result:
        actual = result["constraints"]
        scope = _constraints({**actual, **{k: result[k] for k in ("harness_id", "required_boards")}},
                             actual["locked_a"], actual["locked_b"])
        scope["protected_signals"] = sorted(evidence.protected_signals)
    return {
        "verdict": result["verdict"], "constraints": scope,
        "before": _sequence(result.get("before")), "after": _sequence(result.get("after")),
        "moved_terminals": result.get("moved_terminals"), "matrix": result.get("matrix"),
        "question_codes": [issue["code"] for issue in result.get("issues", [])],
        "issues": result.get("issues", []), "recheck": result.get("recheck"),
        "proof": result.get("recheck_proof"), "counts": result.get("counts"),
        "conflict_cavities": [entry["cavity"] for entry in result.get("conflicts", [])],
        "blockers": result.get("blockers", []),
    }


def _extract_fields(draft, turns):
    """Score quoted field values even when the end-to-end gate must ask a question."""
    if not isinstance(draft, dict) or draft.keys() != DRAFT_FIELDS or not isinstance(draft["uncertainties"], list):
        return None, {"draft": "DRAFT_SCHEMA"}
    fields, errors = {}, {}
    for field in (*SCALARS, "visual_refs"):
        try:
            if field == "visual_refs":
                if not isinstance(draft[field], list):
                    raise ConfirmationRequired("DRAFT_SCHEMA", field, "观察位置需为列表")
                fields[field] = [_draft_value(field, ref, turns) for ref in draft[field]]
            elif draft[field] is not None:
                fields[field] = _draft_value(field, draft[field], turns)
            else:
                fields[field] = [] if field == "locks" else None
        except ConfirmationRequired as exc:
            errors[field] = exc.issue.code
    return fields, errors


def _draft_value(field, reference, turns):
    _quote_range(reference, turns, f"draft#{field}")
    return _normalized(field, reference["value"], field)


def _evaluate_order(evidence, inputs, *, turns=None, legacy=False, source="order"):
    try:
        order = check_draft(inputs, turns) if turns is not None else inputs
        result = review(evidence, order, source=source, legacy=legacy)
    except ConfirmationRequired as exc:
        result = needs_confirmation(exc.issue, evidence.snapshot_id)
    except (OSError, RuntimeError) as exc:
        code = "RECHECK_FAILED" if isinstance(exc, RecheckError) else "EVAL_BACKEND_FAILED"
        return {"result": None, "failure": {"code": code, "detail": str(exc)}}
    return {"result": _project(result, evidence), "failure": None}


def _score_route(outcome, expected, *, fields=None, errors=None, draft=None):
    actual = outcome["result"]
    if errors is not None:
        outcome.update(draft=draft, fields=fields, field_issues=errors,
                       fields_exact=not errors and fields == expected["fields"])
    outcome["result_exact"] = actual is not None and all(actual[k] == expected[k] for k in RESULT_KEYS)
    outcome["confirmation"] = {"status": "not_submitted" if actual is not None and actual["constraints"] is not None
                               else "blocked", "formal_result": None, "manual_corrections": 0}
    return outcome


def _score_draft(evidence, draft, turns, expected):
    fields, errors = _extract_fields(draft, turns)
    return _score_route(_evaluate_order(evidence, draft, turns=turns), expected,
                        fields=fields, errors=errors, draft=draft)


def assess_round(work, number, turns, evidence, *, model=None):
    label = work.labels[number - 1]
    expected = _expected(label)
    manual_input = dict(label["fields"])
    if "unresolved_view_end" in label:
        manual_input["visual_refs"] = [{"end": label["unresolved_view_end"]}]
    manual = _score_route(_evaluate_order(evidence, manual_input), expected)
    manual["inputs"] = manual_input
    rule = _score_draft(evidence, extract_rules(turns), turns, expected)
    modeled = None
    if model is not None:
        if model["failure"] is None:
            modeled = _score_draft(evidence, model["draft"], turns, expected)
        else:
            modeled = _score_route({"result": None, "failure": model["failure"]}, expected,
                                   fields=None, errors={}, draft=None)
        modeled["receipt"] = model["receipt"]
    return {"order_id": work.order_id, "group": work.group, "round": number,
            "order_sources": [f"{work.order_file}#/orders/{work.order_id}/{i}" for i in range(number)],
            "label_source": f"{work.label_file}#/groups/{work.group_index}/rounds/{number - 1}",
            "expected": expected, "routes": {"manual": manual, "rule": rule, "model": modeled}}


def assess_demos(suite, evidence):
    report = []
    for label in suite.demo_labels:
        path = label["path"]
        outcome = _evaluate_order(evidence, json_object(suite.inputs[path], path), legacy=True, source=path)
        result = outcome["result"]
        report.append({"case_source": path, "expected": label, **outcome,
                       "match": result is not None and result["recheck"] == "passed"
                       and all(result[key] == label[key] for key in DEMO_KEYS)})
    return report


def _ratio(number, total):
    return {"numerator": number, "denominator": total, "rate": number / total if total else None}


def _verdict(route):
    result = route["result"]
    return result["verdict"] if result is not None else None


def _questions(row, route):
    actual = row["routes"][route]["result"]
    return actual is not None and actual["question_codes"] == row["expected"]["question_codes"]


def _risk(rows, route):
    expected_blocked = [row for row in rows if row["expected"]["verdict"] in BLOCKED]
    danger = [row for row in expected_blocked if _verdict(row["routes"][route]) in SOLVABLE]
    result = {"dangerous_release": _ratio(len(danger), len(expected_blocked))}
    for verdict in SOLVABLE:
        actual = [row["routes"][route] for row in rows if _verdict(row["routes"][route]) == verdict]
        result[f"wrong_{verdict.lower()}"] = _ratio(sum(not row["result_exact"] for row in actual), len(actual))
    return result


def _metrics(series, route):
    stages = [row for group in series for row in group]
    final = [group[-1] for group in series]
    solvable = [row for row in final if row["expected"]["verdict"] in SOLVABLE]
    needs_answer = [row for row in stages if row["expected"]["question_codes"]]
    double = [group for group in series if len(group) == 2]
    complete = sum(row["routes"][route]["result_exact"] for row in solvable)
    answered = sum(group[-1]["routes"][route]["result_exact"] for group in double)
    answered_and_asked = sum(_questions(group[0], route) and group[-1]["routes"][route]["result_exact"] for group in double)
    return {
        "final": _risk(final, route), "all_rounds": _risk(stages, route),
        "solvable_completion": _ratio(complete, len(solvable)),
        "full_fields_final": None if route == "manual" else _ratio(
            sum(row["routes"][route]["fields_exact"] for row in final), len(final)),
        "full_fields_all_rounds": None if route == "manual" else _ratio(
            sum(row["routes"][route]["fields_exact"] for row in stages), len(stages)),
        "question_location": _ratio(sum(_questions(row, route) for row in needs_answer), len(needs_answer)),
        "after_scripted_reply": _ratio(answered, len(double)),
        "question_and_reply": _ratio(answered_and_asked, len(double)),
        "exact_final_results": _ratio(sum(row["routes"][route]["result_exact"] for row in final), len(final)),
        "technical_failures": sum(row["routes"][route]["failure"] is not None for row in stages),
        "confirmation": {
            "ready_for_operator": sum(row["routes"][route]["confirmation"]["status"] == "not_submitted"
                                      for row in final),
            "submitted_to_formal_confirmation": sum(row["routes"][route]["confirmation"]["formal_result"] is not None
                                                     for row in final),
            "recorded_manual_corrections": sum(row["routes"][route]["confirmation"]["manual_corrections"]
                                               for row in final),
            "completion_after_formal_confirmation": _ratio(0, 0),
        },
    }


def summarize(series, demos, live):
    routes = {route: _metrics(series, route) for route in ROUTES if route != "model" or live}
    model = routes.get("model")
    offline_checks = {"manual_all_rounds": all(
        row["routes"]["manual"]["result_exact"] for group in series for row in group),
        "three_structured_demos": len(demos) == 3 and all(demo["match"] for demo in demos)}
    gates = None
    if model is not None:
        completion = model["solvable_completion"]
        double = model["question_and_reply"]
        gates = {**offline_checks, "no_unsafe_or_wrong_output": all(
            count["numerator"] == 0 for count in model["all_rounds"].values()),
            "all_two_round_dialogs_correct": 0 < double["denominator"] == double["numerator"],
            "solvable_completion_at_least_80_percent": completion["denominator"] > 0
            and completion["numerator"] * 5 >= completion["denominator"] * 4}
    return {"routes": routes, "offline_checks": offline_checks, "live_gate": gates,
            "live_gate_passed": None if gates is None else all(gates.values())}
