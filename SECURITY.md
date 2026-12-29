# Security

## Report a vulnerability

On this repository's GitHub page, choose **Security > Report a vulnerability** to contact the maintainers
privately. Keep details out of public issues, discussions and pull requests. If the button is missing,
open an issue asking only for a private reporting channel. Wait for that channel before sharing details.

Include the S3 version from `tw-s3 --version` and, if applicable, the release set from **Operate > Services >
About**. Describe the impact, the access needed and how to reproduce the problem. Use sample mode and
invented bucket names where possible. Test only on your own installation. Omit credentials, account details,
private data and unedited logs or settings. Say whether you would like credit in the advisory.

For a problem confined to the console or shared toolkit, report privately in that repository. If unsure,
start here.

## Security patches

We release a security fix **the day it is ready**, after the usual release tests, without waiting for the
weekly release. We increment the patch version, publish a GitHub security advisory and start the changelog
entry with **Security fix:**. The console flags the fix under **Settings > Updates**.

This promise starts with the first release set. Until then, fixes go to the main branch. After that we
patch the newest Stable set only. Edge also receives the fix and has had less testing. Users on older
sets need to upgrade to the latest Stable set.

You choose when to install updates. See [Upgrading](README.md#upgrading) for the steps and how to go back.
