"""A made-up AWS account in memory for the web setup's tests: IAM and Roles Anywhere (test_machine_identity.World), KMS and
S3 as far as setup needs them, a sign-in that can run out, and a failure at any call. Nothing here reaches AWS."""

from __future__ import annotations

from typing import Any

import conftest as kit
from botocore.exceptions import ClientError
from test_machine_identity import World

from tidewater_s3.setup import SETUP_ALLOWED
from tidewater_toolkit.apply import method_name
from tidewater_toolkit.aws import GuardedClient, allow_list

ACCOUNT = kit.ACCOUNT


def error(code: str, operation: str = "Any") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": f"made up for {ACCOUNT}"}}, operation)


class Kms:
    def __init__(self, w: "Account") -> None:
        self.w = w

    def list_aliases(self, **_: Any) -> Any:
        return {"Aliases": [{"AliasName": a, "TargetKeyId": k, "AliasArn": f"arn:aws:kms:us-east-1:{ACCOUNT}:{a}"}
                            for a, k in self.w.aliases.items()]}

    def describe_key(self, KeyId: str) -> Any:
        key = self.w.aliases.get(KeyId.split(":", 5)[-1], KeyId)
        if key not in self.w.keys:
            raise error("NotFoundException", "DescribeKey")
        return {"KeyMetadata": {"KeyId": key, "KeyState": "Enabled", "Enabled": True, "KeyManager": "CUSTOMER"}}

    def get_key_rotation_status(self, KeyId: str) -> Any:
        return {"KeyRotationEnabled": self.w.keys[KeyId]["rotates"]}

    def create_key(self, **_: Any) -> Any:
        key = f"00000000-0000-4000-8000-{len(self.w.keys) + 1:012d}"
        self.w.keys[key] = {"rotates": False}
        return {"KeyMetadata": {"KeyId": key}}

    def enable_key_rotation(self, KeyId: str) -> Any:
        self.w.keys[KeyId]["rotates"] = True
        return {}

    def create_alias(self, AliasName: str, TargetKeyId: str) -> Any:
        self.w.aliases[AliasName] = TargetKeyId
        return {}


class S3:
    def __init__(self, w: "Account") -> None:
        self.w = w

    def get_bucket_tagging(self, Bucket: str, **_: Any) -> Any:
        if Bucket not in self.w.buckets:
            raise error("NoSuchBucket", "GetBucketTagging")
        if "tags" not in self.w.buckets[Bucket]:
            raise error("NoSuchTagSet", "GetBucketTagging")
        return {"TagSet": self.w.buckets[Bucket]["tags"]}

    def create_bucket(self, Bucket: str, **_: Any) -> Any:
        self.w.buckets[Bucket] = {}
        return {}

    def put_bucket_tagging(self, Bucket: str, Tagging: Any, **_: Any) -> Any:
        self.w.buckets[Bucket]["tags"] = Tagging["TagSet"]
        return {}

    def __getattr__(self, name: str) -> Any:
        if name.startswith("put_"):
            return lambda **_: {}
        raise AttributeError(name)


class Lens:
    def __init__(self, w: "Account") -> None:
        self.w = w

    def get_storage_lens_configuration(self, **_: Any) -> Any:
        if self.w.lens is None:
            raise error("NoSuchConfiguration", "GetStorageLensConfiguration")
        return {"StorageLensConfiguration": self.w.lens}

    def put_storage_lens_configuration(self, StorageLensConfiguration: Any, **_: Any) -> Any:
        self.w.lens = StorageLensConfiguration
        return {}


class _Watched:
    """Every call noted; one can be made to fail, once or from then on."""

    def __init__(self, inner: Any, w: "Account") -> None:
        self._inner, self._w = inner, w

    def __getattr__(self, name: str) -> Any:
        method = getattr(self._inner, name)

        def call(**kwargs: Any) -> Any:
            self._w.asked.append(name)
            if name in self._w.failing:
                code, after = self._w.failing[name]
                if after:       # AWS did it, and the answer said otherwise
                    method(**kwargs)
                raise error(code, name)
            return method(**kwargs)
        return call


class Account(World):
    def __init__(self) -> None:
        super().__init__()
        self.keys: dict[str, Any] = {}
        self.aliases: dict[str, str] = {}
        self.buckets: dict[str, Any] = {}
        self.lens: Any = None
        self.asked: list[str] = []
        self.failing: dict[str, tuple[str, bool]] = {}

    def client(self, service: str, region: str) -> Any:
        mine = {"kms": Kms, "s3": S3, "s3control": Lens}.get(service)
        raw = mine(self) if mine else super().client(service, region)
        guarded = GuardedClient(raw, service, allow_list(SETUP_ALLOWED).get(service, frozenset())) if mine else raw
        return _Watched(guarded, self)

    def fail(self, operation: str, code: str = "ServiceUnavailable", after: bool = False) -> None:
        self.failing[method_name(operation)] = (code, after)

    def changes(self) -> list[str]:
        return [n for n in self.asked if not n.startswith(("get_", "list_", "describe_"))]


class Access:
    def __init__(self, w: Account) -> None:
        self.w = w
        self.client = w.client

    def account_id(self) -> str:
        return ACCOUNT


class Machine:
    """The service's own AWS access after setup: signs in when this machine's identity is in the account."""

    def __init__(self, w: Account, settings: Any = None) -> None:
        self.w, self.settings, self.profile = w, settings, None

    def account_id(self) -> str:
        from botocore.exceptions import NoCredentialsError
        if self.settings is None or not self.settings.role_arn:
            raise NoCredentialsError()
        return ACCOUNT

    def signs_in(self, folder: Any, arns: dict[str, str]) -> str:
        """AWS's own checks, as far as they can be made up: the anchor holds this machine's authority and is on, the
        profile names the role, and the role trusts this anchor and this machine's name."""
        from tidewater_s3 import identity as ID
        from tidewater_s3.setup import machine_statement
        anchor = next((a for a in self.w.anchors.values() if a["trustAnchorArn"] == arns["trust_anchor_arn"]), None)
        profile = next((p for p in self.w.profiles.values() if p["profileArn"] == arns["profile_arn"]), None)
        role = self.w.roles.get(arns["role_arn"].rsplit("/", 1)[-1])
        if not anchor or not anchor["enabled"] or not profile or arns["role_arn"] not in profile["roleArns"] or not role:
            return "made up: refused"
        if anchor["source"]["sourceData"]["x509CertificateData"].strip() != ID.ca_pem(folder).strip():
            return "made up: another authority"
        name = ID.status(folder)["name"]
        trusted = machine_statement(anchor["trustAnchorArn"], name) in role["AssumeRolePolicyDocument"]["Statement"]
        return "" if trusted else "made up: not trusted"
