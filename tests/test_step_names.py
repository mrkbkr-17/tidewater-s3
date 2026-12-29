"""When an apply or setup stops, the message names the step in plain words and not by its AWS operation.
The AWS name stays in the rows of calls. No AWS calls, no network."""

from __future__ import annotations

import ast
import re

import pytest
from test_cli_output_coverage import no_aws  # noqa: F401
from test_partial_failure_replay import CASES, STEPS as HALF_WAY, failed_half_way, made  # noqa: F401
from test_refusals_plain import SRC

from tidewater_s3 import trouble as TR
from tidewater_s3.aws import ALLOWED
from tidewater_s3.setup import SETUP_ALLOWED, SetupCall, SetupPlan, apply_setup
from tidewater_s3.sample import SampleError
from tidewater_s3.step_names import STEPS, UNNAMED, step_name, step_start

WRITES = re.compile(r"(Put|Create|Delete|Update|Tag|Untag|Enable|Disable|Attach|Revoke)[A-Z]?")
AWS_NAME = re.compile(r"\b(?:" + "|".join(STEPS) + r")\b")


def planned_in_the_source() -> set[str]:
    """Every operation the source names in a Call or a SetupCall."""
    found = set()
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("Call", "SetupCall") and node.args:
                found |= {n.value for n in ast.walk(node.args[0]) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                          and WRITES.match(n.value)}
    return found


def test_every_call_the_tool_plans_has_plain_words():
    planned = planned_in_the_source()
    assert len(planned) > 50 and planned - set(STEPS) == set()


def test_every_step_is_a_call_the_tool_may_make():
    may = {op for ops in (*ALLOWED.values(), *SETUP_ALLOWED.values()) for op in ops}
    assert set(STEPS) - may == set()


@pytest.mark.parametrize("operation", sorted(STEPS))
def test_the_words_fit_in_a_sentence(operation):
    words = step_name(operation)
    assert re.match(r"[a-z]+ing ", words) and not words.endswith(".") and not re.search(r"[a-z][A-Z]", words)
    assert step_start(operation) == words[0].upper() + words[1:]


@pytest.mark.parametrize("operation", ["PutSomethingNew", "", None])
def test_a_call_with_no_words_is_not_named_by_its_aws_name(operation):
    assert step_name(operation) == UNNAMED
    assert TR.stopped(operation, "AccessDenied", "").startswith("One step of the plan failed. ")


@pytest.mark.parametrize("case, k", HALF_WAY)
def test_a_stopped_apply_names_the_step_and_not_the_aws_call(made, case, k):  # noqa: F811
    *_, answer = failed_half_way(made, case, k)
    result = answer["result"]
    assert result["status"] == "failed" and not AWS_NAME.search(result["message"]), result["message"]
    assert result["calls"][-1]["operation"] == CASES[case][2][k - 1]      # for scripts and CloudTrail


@pytest.mark.parametrize("operation, code", [(op, code) for op in ("CreateKey", "CreateRole", "PutBucketPolicy")
                                             for code in ("AccessDenied", "RequestTimeout")])
def test_a_stopped_setup_names_the_step_and_not_the_aws_call(operation, code):
    class Refuses:
        def __getattr__(self, _name):
            def call(**_):
                raise SampleError(code, "made-up refusal")
            return call
    plan = SetupPlan("111122223333", [SetupCall(operation, {}, "made up", "s3", "us-east-1")])
    result = apply_setup(plan, lambda *_: Refuses(), "111122223333")
    assert result.status == "failed" and result.message.startswith(f"Stopped at {step_name(operation)} in us-east-1. ")
    assert not AWS_NAME.search(result.message) and result.calls[0]["operation"] == operation
