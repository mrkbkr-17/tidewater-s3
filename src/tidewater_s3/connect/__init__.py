"""Connect AWS in one visit, the S3 side: what the console's setup pages call.

- template() -> str: the CloudFormation template (YAML).
- certificate(settings) -> str: this computer's CA certificate, made on the first call.
- setup_file(region, address, certificate, account=None) -> str: the same template written for this computer (the values
  as each parameter's Default; with account, a rule that refuses any other account), to upload on AWS's page;
  upload_address(region) -> str is that page.
- parse(value) -> Connection: the value the stack gives back; anything else is a ConnectError of one sentence.
- test(connection) -> list[Check]: the three tests. The only call that reaches AWS; it changes nothing there.
- save(connection): the settings and the service's sign-in, as tw-s3 setup writes them.
- resources() -> the lines AWS's Resources tab lists (the key's alias is one of its own).
- connected(settings) -> Connection | None, stack_link(region, stack) -> str, disconnect(settings) -> dict: Disconnect from
  AWS. Where the stack is on AWS's page, and taking this computer's sign-in away (leave.py). No AWS call.

The service answers these, and Disconnect's two, under /v1/setup/connect/ (routes.py); the console asks there and never imports this.

Nothing here is a command of tw-s3 and nothing here makes or changes anything in AWS: the person does, by choosing
Create stack on AWS's own page.
"""
from .checks import Check, certificate, test
from .errors import ConnectError
from .leave import connected, disconnect, stack_link
from .quick import parameters, setup_file, upload_address
from .saved import save
from .tpl import document, resources, template
from .value import Connection, parse

__all__ = ["Check", "ConnectError", "Connection", "certificate", "connected", "disconnect", "document",
           "parameters", "parse", "resources", "save", "setup_file", "stack_link",
           "template", "test", "upload_address"]
