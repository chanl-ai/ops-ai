# One caller cannot spend everyone's limits

Status: retired 2026-12-02: a use case reaches its target only as a signed-in person (`client(service, role, run)`), and no person can call the tools gateway directly or choose the address a sign-in comes from; run on a shared target, the steps would also spend a role account's limit and lock the runner's own address. The same steps run through the real routes in tools-service `tests/test_call_limits.py` (a person's own limit, another person going on, a service acting for nobody) and platform-service `tests/test_signin_lockout.py` (an address locked across emails, the same person signing in from another address). Kept as the record of the behaviour. Id: `uc-967`. Service: `platform-service`. Layers: api.

Short title: One caller cannot spend everyone's limits

## Story

As a workspace admin, I want each person's tool calls and each source address's sign-in attempts counted on their own,
so that one caller cannot use up a team's limit or guess passwords across many accounts.

## People

| Person | Role | Does what |
|---|---|---|
| Tomas Reyes | Member of Platform | Runs an agent that reads a customer past his limit |
| Wanjiru Kamau | Admin in Platform | Reads the same customer while Tomas is held |
| Priya Shah | Admin in Operations | Signs in from the branch while the office address is locked |
| Someone at the office | Not signed in | Guesses passwords for three people from one address |

## In this example

In this example two people in the Platform team, which owns the core-banking connection, read the same customer, and someone
at the office guesses passwords for three people. It assumes the install sets the per-person tool limit to two calls a
minute and the per-address sign-in limit to six wrong passwords, so the run stays short; the shipped defaults are 30
and 50 (`docs/architecture/roles-and-permissions.md`, "Install settings").

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | Tomas is held at his own limit while Wanjiru, in the same team, goes on | api | 1-3 | 3 |
| S2 | One address guessing across several emails is locked whatever email it names | api | 4-5 | 5 |
| S3 | The lock belongs to the address: the same person signs in from another one | api | 6 | 6 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| Free use-case ports | the runner picks free ports and its own database |

Part 1 starts platform-service and tools-service with platform sign-in and `OPS_TOOLS_RATE_PER_CALLER_PER_MIN=2`; the
seeded core-banking read `get_customer_profile` answers from its stub, so no outside system is needed. Each call is a gateway call as agents-service makes it
for a run a person started, with the acting-for token platform-service signs. Part 2 starts platform-service alone
with `OPS_SIGNIN_ADDRESS_MAX_FAILURES=6`; loopback is its trusted proxy, so each sign-in names its address in
`X-Forwarded-For` as the install's proxy does.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Tomas's run reads customer `CUS-118842` twice | 200 both times |
| 2 | Tomas's run reads it a third time in the minute | 429 `RATE_LIMITED`, `details.limit` 2 |
| 3 | Wanjiru's run reads the same customer | 200: Tomas's limit is his own |
| 4 | From 203.0.113.24, wrong passwords for James, Maya and Ravi, two each | 401 five times, then 429: the address is locked though no email reached five |
| 5 | Priya's right password from 203.0.113.24 | 429 `signin_locked` with a `Retry-After` |
| 6 | Priya's right password from 198.51.100.7 | 200 with a token |

Related steps proved elsewhere: a seeded viewer is refused a mailbox on a stack with the shipped seed (uc-199 step 1),
and a person removed from a team loses their own sign-ins on its apps (uc-618 step 3).

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | removed 2026-12-02, see Status | retired |

A person's own SDK or CLI cannot send another person's acting-for token or choose its source address, so this use
case has the api layer only.

## Non-vacuous check

Step 2 fails (Tomas's third read answers 200) when the gateway spends only the operation's count, and step 4 fails
(the sixth wrong password answers 401) when sign-in counts only per email. Both were seen failing on the branch
before the fix.
