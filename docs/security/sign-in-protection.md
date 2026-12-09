# Sign-in protection

`POST /api/v1/auth/login` limits password guessing without letting anyone lock other users out.
Every checked password is recorded in the `login_attempts` table (time, client address,
submitted username, user, result), so the limits hold across several API processes.

## Limits

| Limit | Default | Setting | What happens |
| --- | --- | --- | --- |
| Failed sign-ins from one client address, any username | 30 per 15 minutes | `MODELRYX_LOGIN_MAX_FAILURES_PER_IP` | That address gets HTTP 429 for every account |
| Failed sign-ins for one username from one address | 5 per 15 minutes | `MODELRYX_LOGIN_MAX_FAILURES_PER_ACCOUNT_AND_IP` | That address gets HTTP 429 for that username |
| Failed sign-ins for one account from anywhere | 10 | `MODELRYX_LOGIN_ACCOUNT_LOCK_FAILURES` | The account is locked for 15 minutes, for unknown clients only |

The window is `MODELRYX_LOGIN_WINDOW_MINUTES` (15) and the lock lasts
`MODELRYX_LOGIN_LOCKOUT_MINUTES` (15).

- **HTTP 429** responses carry `Retry-After` in seconds and a message that says when to try
  again. They are returned before the password is checked, so they cost no hashing time and say
  nothing about the password. Limits are keyed on the submitted username, so a 429 does not
  reveal whether an account exists.
- **Known clients.** A client address that signed in to an account successfully within
  `MODELRYX_LOGIN_KNOWN_CLIENT_DAYS` (30) still signs in while that account is locked; the lock
  stays in place for every other address. Set it to `0` to make locks apply to everyone, as
  before. After an upgrade nobody is a known client until they sign in once.
- A locked account still answers `401 Invalid username or password`, as before. Administrators
  can clear a lock in the admin console (**Unlock account**) or by resetting the password.
- Each lock is written to the audit log as `user.login_locked` with the client address.
  Throttled requests are logged as warnings by the API, not audited.

## Client addresses behind a reverse proxy

By default the client address is the TCP peer. Behind a reverse proxy that would make every user
share the proxy's address, and one user's typos could throttle everyone. List the proxy in
`MODELRYX_TRUSTED_PROXIES` (JSON list of addresses or CIDR ranges). When the peer is a trusted
proxy, the API reads `X-Forwarded-For` from the right and uses the first address that is not a
trusted proxy, so clients cannot choose their own address by sending the header.

With Compose and a proxy on the same host, the proxy's connections reach the API from the Docker
network gateway, so trust the Docker address range:

```dotenv
MODELRYX_TRUSTED_PROXIES=["172.16.0.0/12"]
```

The proxy must set `X-Forwarded-For` (for nginx, `proxy_set_header X-Forwarded-For
$proxy_add_x_forwarded_for;`). Do not trust a range that untrusted clients can connect from.

## Not covered

These limits apply to sign-in only. Rate limits for other routes are tracked in the
[development to-do list](../development/todo-list.md).
