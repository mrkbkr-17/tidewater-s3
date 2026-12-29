"""S3's part of the one setup file for all tools. Switched off: only a console with its setting one_setup_file on asks for it,
and without that S3's own file (tpl.py) is the only one.

The part is made from today's document (tpl.document), never written a second time: only its logical names change, so that
no two tools use the same one. The role, its trust and rules, the names in AWS and the key stay as they are
(tests/test_setup_part.py puts the names back and compares). The console joins the parts into one stack. It writes the rules
about the region and the account, and the three parameters every tool shares, once.
"""
from __future__ import annotations

import re
from typing import Any

from . import quick as QUICK
from . import tpl as T
from .level import FULL

TOOL, LABEL = "s3", "S3"
# What the console declares for all tools: no part does.
SHARED = ("TidewaterRegion", "TidewaterAddress", "ReturnKey")
CERTIFICATE = "ComputerCertificate"
# Today's logical name -> the one in the joint file.
NAMES = {T.ROLE: LABEL + "Role", **{n: LABEL + n for n in (T.ANCHOR, T.PROFILE, T.KEY, T.KEY_ALIAS, CERTIFICATE)},
         "BucketRegion": "TidewaterRegion", "TidewaterAddress": "TidewaterAddress", "ReturnKey": "ReturnKey"}
_VARIABLE = re.compile(r"\$\{([^}]+)\}")


def _name(name: str) -> str:
    """A logical name, or one with an attribute (ThisComputer.TrustAnchorArn). AWS's own names stay. One this file does not
    know is an error, never passed on as it is: another tool's part may have it."""
    if name.startswith("AWS::"):
        return name
    head, dot, attribute = name.partition(".")
    return NAMES[head] + dot + attribute


def _sub(text: str, own: Any = ()) -> str:
    """own: the names a Fn::Sub gives its own values; they are no logical names."""
    return _VARIABLE.sub(lambda m: m[0] if m[1] in own else "${" + _name(m[1]) + "}", text)


def renamed(value: Any) -> Any:
    """Template text with every logical name in it renamed."""
    if isinstance(value, list):
        return [renamed(v) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for key, v in value.items():
        if key == "Ref":
            out[key] = _name(v)
        elif key == "Fn::GetAtt":
            out[key] = _name(v) if isinstance(v, str) else [_name(v[0]), *v[1:]]
        elif key == "Fn::Sub":
            out[key] = _sub(v) if isinstance(v, str) else [_sub(v[0], v[1]), renamed(v[1])]
        elif key == "DependsOn":
            out[key] = _name(v) if isinstance(v, str) else [_name(n) for n in v]
        elif key == "Fn::If" or key == "Condition" and isinstance(v, str):
            raise ValueError("today's file has no conditions, so the part does not rename any")
        else:
            out[key] = renamed(v)
    return out


def part(certificate: str, level: str = FULL, keep_key: bool = False) -> dict[str, Any]:
    """What the console joins with the other tools' parts. certificate: this computer's own. level, keep_key: as for tpl.document."""
    doc = T.document(level=level, keep_key=keep_key)
    rule = {**doc["Parameters"][CERTIFICATE], "Default": QUICK.one_line(certificate)}
    return {"tool": TOOL, "label": LABEL,
            "parameters": {NAMES[CERTIFICATE]: rule}, "conditions": {}, "rules": {},
            "resources": {NAMES[name]: renamed(made) for name, made in doc["Resources"].items()},
            "value": renamed(doc["Outputs"][T.CONNECTION]["Value"]),
            "makes": [f"{NAMES[name]}: {what}" for name, what in T.makes(level, keep_key)]}
