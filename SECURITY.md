# Security

Report suspected vulnerabilities privately to the maintainer. Use GitHub’s **Report a vulnerability** on the Security tab if available. Otherwise open a discussion or issue requesting a private contact channel without describing the vulnerability. Wait for a private channel before sharing details.

Include the version, impact, expected behavior and a minimal synthetic reproduction. Omit credentials, identifiers, account data and raw logs. If a key was exposed, revoke it at the exchange immediately.

Use the current main branch for fixes. Install only reviewed code. Keep credentials outside the checkout and limit permissions. Treat agent inputs and exchange messages as untrusted data. `--submit` can send live orders without another prompt. An unknown outcome requires reconciliation before any further action.
