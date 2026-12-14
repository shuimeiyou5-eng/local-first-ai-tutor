# Security policy

## Reporting a vulnerability

Please report security issues privately through GitHub's private
vulnerability reporting for this repository
(**Security → Report a vulnerability** on the repository page), rather
than opening a public issue. There is no security contact email for
this project; do not send reports to any address you find elsewhere.

Please include what you observed, how to reproduce it, and which
version/commit you tested.

## Scope and design notes

- The web UI binds to loopback only and refuses non-loopback binds.
  API requests require a per-session token (`X-Tutor-Token`), a
  loopback `Host` header, loopback `Origin`/`Referer` when present,
  and an `application/json` Content-Type for POST — defences against
  CSRF and DNS rebinding from other websites open in the same browser.
- Math input is parsed by a hand-written parser (no `eval`) with
  length/depth/exponent/size caps, so pathological expressions fail
  fast as `undecided` instead of consuming resources.
- Learning-record writes are serialized (thread + OS file lock,
  reload-under-lock, atomic replace) so concurrent writers cannot
  corrupt or lose records.
- The Ollama adapter accepts loopback hosts only, disables environment
  proxies, refuses redirects, and caps response size.
- Expected answers are never sent to the browser.
- Learning records are stored locally as summaries only; submitted
  answers are not stored. Exports contain personal data and carry a
  warning (see PRIVACY.md).

Reports about any of these boundaries being bypassable are especially
welcome.
