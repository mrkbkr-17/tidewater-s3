"""The roles setup makes beside its own (replication, organization, scanner): for each, what setup plans when the
role is not there, is there without its permissions, trusts somebody else, may do something else, or is right. The calls
with their whole text, what it says is there already, and the reads it makes are held character for character in
fixtures/setup_roles.json, written on the code from before the shared way of making a role.
After a change people are meant to see: TW_S3_WRITE_WAYS=1 pytest tests/test_setup_roles_one_way.py, and read the diff.
A made-up IAM; offline."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path

import pytest

from tidewater_s3 import setup as SETUP
from tidewater_s3.settings import from_dict

KEPT = Path(__file__).parent / "fixtures" / "setup_roles.json"
WRITE = os.environ.get("TW_S3_WRITE_WAYS") == "1"
ACCOUNT = "111122223333"
TAGS = [{"Key": "ManagedBy", "Value": "made-up"}]
SETTINGS = from_dict({"regions": ["us-east-1"], "role_trusted": [f"arn:aws:iam::{ACCOUNT}:role/service", f"arn:aws:iam::{ACCOUNT}:role/second"],
                      "scan_buckets": ["example-one", "example-two"]})
OTHER = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"AWS": "arn:aws:iam::444455556666:root"},
                                                 "Action": "sts:AssumeRole"}]}


class Refused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class Iam:
    """trust, permissions: the role's; None is not there. refuse: the read that AWS refuses."""

    def __init__(self, trust=None, permissions=None, refuse=""):
        self.trust, self.permissions, self.refuse, self.log = trust, permissions, refuse, []

    def _answer(self, name, value, **kw):
        self.log.append([name, kw])
        if self.refuse == name:
            raise Refused("AccessDenied")
        if value is None:
            raise Refused("NoSuchEntity")
        return value

    def get_role(self, **kw):
        return {"Role": self._answer("get_role", self.trust and {"AssumeRolePolicyDocument": self.trust}, **kw)}

    def get_role_policy(self, **kw):
        return {"PolicyDocument": self._answer("get_role_policy", self.permissions, **kw)}

    def describe_organization(self):
        return {"Organization": {"MasterAccountId": ACCOUNT}}


def _beside(make):
    def plan(client):
        found = SETUP.SetupPlan(ACCOUNT)
        make(found, SETTINGS, client, ACCOUNT, TAGS)
        return found
    return plan


ROLES = {"replication": _beside(SETUP._plan_replication_role), "scanner": _beside(SETUP._plan_scan_role), "organization": lambda client: SETUP.plan_org_role(SETTINGS, client, ACCOUNT)}


def _right(name):
    """The trust and the permissions setup writes when nothing is there."""
    calls = {c.operation: c.parameters for c in ROLES[name](None).calls}
    return (json.loads(calls["CreateRole"]["AssumeRolePolicyDocument"]), json.loads(calls["PutRolePolicy"]["PolicyDocument"]))


def _other_order(doc):
    """As IAM may give it back: each list of actions and of who is trusted the other way round."""
    out = json.loads(json.dumps(doc))
    for st in out["Statement"]:
        if isinstance(st.get("Action"), list):
            st["Action"].reverse()
        for who in (st.get("Principal") or {}).values():
            if isinstance(who, list):
                who.reverse()
    return out


def _states(name):
    trust, may = _right(name)
    return {"offline": None, "not there": Iam(), "no permissions": Iam(trust), "other trust": Iam(OTHER, may),
            "other trust, no permissions": Iam(OTHER), "other permissions": Iam(trust, OTHER), "right": Iam(trust, may),
            "right, another order": Iam(_other_order(trust), _other_order(may)),
            "role not read": Iam(trust, may, "get_role"), "permissions not read": Iam(trust, may, "get_role_policy")}


@pytest.mark.parametrize("name", ROLES)
def test_each_role_is_planned_as_it_was(name):
    found = {}
    for state, iam in _states(name).items():
        try:
            doc = asdict(ROLES[name](iam and (lambda _service, _region: iam)))
        except Exception as e:
            doc = {"stops": f"{type(e).__name__}: {e}"}
        found[state] = json.loads(json.dumps({**doc, "reads": iam.log if iam else []}, default=str))
    kept = json.loads(KEPT.read_text(encoding="utf-8")) if KEPT.exists() else {}
    if WRITE:
        KEPT.write_text(json.dumps({**kept, name: found}, indent=1) + "\n", encoding="utf-8")
        return
    for state, doc in found.items():
        assert json.dumps(doc) == json.dumps(kept[name][state]), f"{name}, {state}"
