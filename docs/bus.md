# The bus

The bus is a small abstraction for coordination between requests and, with
Redis, between worker processes. It has two parts: a publish/subscribe
**notifier** and a key/value **cache** with optional TTL. It is not a job queue
and it does not hold any data that must survive a restart; durable state is in
the database.

| File | Contents |
|---|---|
| `src/fast_chat_server/bus/base.py` | `Bus`, and the `Notifier`, `Cache`, `Subscription` protocols |
| `src/fast_chat_server/bus/memory.py` | In-memory backend (`MemoryNotifier`, `MemoryCache`) |
| `src/fast_chat_server/bus/redis.py` | Redis/Dragonfly backend (`RedisNotifier`, `RedisCache`) |
| `src/fast_chat_server/bus/factory.py` | `create_bus` |
| `src/fast_chat_server/services/notifier.py` | `StreamNotifier`, the main user of the notifier |

## Interface

```python
class Subscription(Protocol):
    async def get(self, timeout: float | None = None) -> str | None: ...

class Notifier(Protocol):
    async def publish(self, channel: str, message: str) -> None: ...
    def subscribe(self, channel: str) -> AbstractAsyncContextManager[Subscription]: ...

class Cache(Protocol):
    async def get(self, key: str) -> bytes | None: ...
    async def set(self, key: str, value: bytes, ttl_ms: int | None = None) -> None: ...
    async def delete(self, key: str) -> None: ...
    async def pop(self, key: str) -> bytes | None: ...  # get and delete atomically
    async def add(self, key: str, value: bytes, ttl_ms: int) -> bool: ...  # set if absent (SET NX PX): leases

@dataclass
class Bus:
    notifier: Notifier
    cache: Cache
    backend: str            # "memory" or "redis"
    _closers: tuple[object, ...] = ()
    async def close(self) -> None: ...   # calls aclose() on each closer
```

Semantics shared by both backends:

- `subscribe` is an async context manager. Messages published after the
  context is entered are delivered; earlier ones are not. Messages are strings.
- `Subscription.get(timeout)` returns the next message, or `None` after
  `timeout` seconds.
- Publishing to a channel with no subscribers is a no-op.
- `Cache.set` without `ttl_ms` stores the value without expiry.
- `Cache.pop` returns the value and deletes it in one atomic step, or returns
  `None` if the key is missing or expired. Of several concurrent `pop` calls
  for one key, only one gets the value. Use it for values that may be used
  once.
- `Cache.add` sets the key only if it has no live value, atomically, and
  returns `True` if it did. Of several concurrent `add` calls for one key, only
  one succeeds until the TTL expires. Use it for leases ("only one worker does
  this for a while").

## `create_bus(redis_url, *, namespace)`

`MatrixServer.startup` (`app.py`) calls
`create_bus(settings.redis_url, namespace=settings.server_name)`:

- `redis_url` empty or `None`: an in-memory bus, `backend="memory"`.
- Otherwise: imports `redis.asyncio` (raises `RuntimeError` pointing to the
  `redis` extra if missing), creates one client with `Redis.from_url`, and
  returns a bus with `backend="redis"` that closes the client on
  `Bus.close()`.

Every Redis key and channel name is prefixed with `fcs:{namespace}:`. Because the
namespace is the server name, several homeservers (for example a few department
servers, or a test and a dev server) can share one Redis or Dragonfly instance
without seeing each other's keys or messages. The in-memory backend ignores the
namespace; each bus instance is separate anyway.

`MatrixServer.bus` is only available while the server is started; before that it
raises `RuntimeError`.

## In-memory backend (`bus/memory.py`)

- `MemoryNotifier` keeps a set of subscriptions per channel. `publish` puts the
  message on each subscription's `asyncio.Queue`. It only reaches subscribers in
  the same process.
- `MemoryCache` is a dict of `key -> (value, expiry)` using `time.monotonic()`.
  Expired entries are removed when read. It holds at most 10,000 entries
  (`max_entries`); when full, inserting a new key evicts the oldest inserted key.
  `pop` and `add` have no `await` between the lookup and the change, so they
  are atomic within the event loop.

## Redis / Dragonfly backend (`bus/redis.py`)

- `RedisNotifier.publish` runs `PUBLISH fcs:{ns}:{channel} message`.
- `RedisNotifier.subscribe` opens a `PubSub` (its own connection), sends
  `SUBSCRIBE`, and waits for the server's `subscribe` confirmation before
  yielding, so no publish after that point is missed. If no confirmation arrives
  within 5 seconds it raises `TimeoutError`. On exit it unsubscribes and closes
  the `PubSub`.
- `RedisSubscription.get` calls `get_message(ignore_subscribe_messages=True,
  timeout=...)` and decodes bytes to `str`.
- `RedisCache` uses `GET`, `SET key value PX ttl_ms` (no `PX` when `ttl_ms` is
  `None`), `SET key value PX ttl_ms NX` for `add`, `DEL`, and `GETDEL` for `pop`
  (Redis 6.2 or later).

### Dragonfly compatibility

Only plain commands are used: `GET`, `SET` with `PX` (and `NX`), `DEL`, `GETDEL`,
`PUBLISH`, `SUBSCRIBE`, `UNSUBSCRIBE`. There are no Lua scripts, modules,
streams or transactions, so Dragonfly works as a drop-in replacement. CI runs
the test suite against Redis 7 and against Dragonfly (`.github/workflows`, matrix entries
`bus: redis` and `bus: dragonfly`), and `docker-compose.yml` uses Dragonfly.

## Who uses the bus

A search for `bus.` in `src/` finds these users.

### `StreamNotifier` (`services/notifier.py`): waking `/sync`

- On startup, `StreamNotifier.start` starts a background task that subscribes
  to the channel `wake` and waits (up to 10 seconds) until the subscription is
  ready. If it isn't ready in time, startup fails.
- Each message on `wake` increments a local *generation* counter and notifies an
  `asyncio.Condition`.
- A long-polling `/sync` (`services/sync.py`) records the generation, and if
  there is nothing new, waits until the generation changes or the timeout
  expires, then re-reads the database. Wake-ups are only hints; the database is
  the source of truth.
- Writers mark a transaction with `request_wake(session)` (events, account
  data, receipts, federation memberships). After the transaction commits,
  `MatrixServer.transaction` calls `notifier.wake()`, which publishes `"1"` on
  `wake`. `TypingTracker` also calls `wake()` when typing state changes.
- If the subscription fails (for example Redis restarts), the task logs the
  error, bumps the generation to wake every waiter, sleeps 1 second and
  resubscribes.
- On shutdown, `StreamNotifier.close()` wakes every waiter and makes later
  waits return at once, so long-polling requests finish instead of being
  cancelled.

With Redis, a commit in any worker wakes `/sync` waiters in every worker. With
the in-memory bus, only waiters in the same process are woken.

### `SsoService` (`services/sso.py`): SSO state

`sso_state:{state}` holds the redirect URL, nonce and PKCE verifier between the
redirect and the callback, with a 10-minute TTL. The callback takes it with
`cache.pop`, so a state can be used only once.

### `AuthService` (`services/auth.py`): login tokens

`login_token:{sha256(token)}` holds the user ID for 2 minutes, between the SSO
callback and `POST /login`. `POST /login` takes it with `cache.pop`, so two
concurrent logins with the same token cannot both succeed.

### `AuthService` (`services/auth.py`): failed password logins

`login_failures:{user_id}` counts failed password logins. Each failure sets it
again with a TTL of `auth.login_attempt_window_seconds`; once it reaches
`auth.login_attempts_per_window`, `check_password` answers 429
`M_LIMIT_EXCEEDED`. A successful login deletes it.

See [`authentication.md`](authentication.md) for these flows.

### Leases (`Cache.add`)

- `RemoteMediaService.sweep` (`services/remote_media.py`) takes
  `media:remote_sweep` for 90% of the sweep interval (1 hour), so only one
  worker expires cached remote media per interval.
- `AgentRuntime` (`agents/runtime.py`) takes
  `agents:needs_provider:...` and `agents:needs_connection:...` keys for 1
  hour, so an agent tells a person at most hourly per room that they need to
  set up a provider or connect a service.

## Running several workers

`fcs run` always runs one process; it has no `--workers` option. To run
several workers, start several processes against Postgres with `redis_url`
set. This is what is shared and what is not:

| Concern | Where it lives | Shared across workers? |
|---|---|---|
| Events, state, accounts, tokens, media metadata, receipts, account data | Database | Yes |
| Federation delivery progress (`federation_destinations`) | Database | Yes |
| `/sync` wake-ups | Bus notifier | Yes with Redis; per process with the memory bus |
| SSO state, login tokens, failed login counters, leases | Bus cache | Yes with Redis; per process with the memory bus |
| `StreamNotifier` generation counter | Process memory | No (fed by the bus) |
| Typing notifications (`TypingTracker`) | Process memory | No |
| Outbound federation senders, EDU queues, backoff set, transaction counter (`federation/outbound.py`) | Process memory | No |
| Remote server key cache (`federation/keyring.py`) | Process memory, backed by the database | Memory part: no |
| Per-room locks for inbound federation events (`federation/inbound.py`) | Process memory | No (the room row is also locked in the database) |
| Agent jobs and per-room ordering (`agents/runtime.py`) | Process memory | No |
| Event listeners (`MatrixServer.add_event_listener`) | Process memory | No: only events persisted by this process |
| OIDC metadata and JWKS cache (`SsoService`) | Process memory | No |
| Remote media downloads in flight and remembered fetch failures (`services/remote_media.py`) | Process memory | No |
| Media files | `media.store_path` on disk, or S3 (`media.backend = "s3"`) | Local: only if the path is shared storage. S3: yes |

Practical consequences:

- **Redis is required** for multiple workers. Without it, the SSO callback or
  `POST /login` can land on a process that never saw the state or login token,
  and `/sync` requests are not woken by writes in other processes (they only
  return when their timeout expires).
- **Typing** is per process: a client only sees typing from users whose updates
  reached the same process. Sync tokens (`s{main}_{typing}`) include the typing
  serial of the process that produced them, and serials of different processes
  are unrelated. Moving typing to the bus is a planned Phase 4 item (module
  docstring of `services/ephemeral.py`).
- **Federation sending**: every process starts a sender for each known
  destination at startup, and a new local event triggers the sender in the
  process that persisted it. Progress is in the database, but the senders are
  not coordinated with each other.
- **Agents** run in the process that persisted the triggering event; ordering per
  room holds within one process only (module docstring of `agents/runtime.py`).

## Tests

`tests/unit/test_bus.py` runs each test against the memory backend, and also
against Redis when `FCS_TEST_REDIS_URL` is set (the selected Redis database is
flushed first; it may point to Dragonfly):

| Test | Checks |
|---|---|
| `test_publish_subscribe` | Delivery on the subscribed channel only; `get` returns `None` on timeout |
| `test_multiple_subscribers` | Every subscriber of a channel gets the message |
| `test_publish_without_subscribers` | Publishing to an empty channel does not fail |
| `test_cache` | `get`/`set`/`delete`, and TTL expiry |
| `test_namespaces_are_isolated` | Two buses with different namespaces don't share cache keys |
| `test_cache_pop_is_atomic` | Of 10 concurrent `pop` calls only one gets the value; `pop` of a missing or expired key returns `None` |
| `test_cache_add_is_atomic` | Of 10 concurrent `add` calls only one succeeds until the TTL expires; `add` does not overwrite a live key |

With `FCS_TEST_REDIS_URL` set, the integration tests' `hs` fixture
(`tests/integration/conftest.py`) also starts `TestHomeserver` with that Redis
URL, so login and `/sync` run over the Redis bus.

```sh
FCS_TEST_REDIS_URL=redis://localhost:6379/0 uv run pytest tests/unit/test_bus.py
```
