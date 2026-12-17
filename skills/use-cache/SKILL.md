---
name: use-cache
description: "当需要用 use-cache 为 Python 函数或 FastAPI 路由加缓存、在 InMemory 与 Redis 后端之间做选择、安装 redis/fastapi 等 extras，或排查缓存不生效问题时使用；覆盖 CacheManager、@cache、cache_one_minute、RedisBackend、FastAPICache 的真实 API 与常见坑。"
---

<!-- 可复用模板：保留下面 10 个二级标题，替换包名、版本、API 事实与示例即可。 -->

# use-cache

基准版本：**use-cache 0.2.1**（tag `0.2.1`，对应 2026-12-17 的 `main`）。Python 下限 **3.11**。
本文件以仓库 `src/`、`pyproject.toml` 和 `tests/` 为准；README 中个别旧示例与 0.2.0 不一致，已在 Common pitfalls 标出。

## When to use / When not to use

**适合使用：**

- 给 async 或 sync 函数做 key-value 结果缓存，并希望测试用 InMemory、线上换 Redis 时少改业务代码。
- FastAPI 的 GET 路由需要 TTL 缓存，并需要 `X-Cache-Status`、ETag、304 这类响应行为。
- 从 `fastapi-cache` 迁移，想复用 `FastAPICache` 兼容入口。
- 只需要 TTL + 手动按 key/namespace 清理，不需要缓存击穿保护或后台刷新。

**不适合使用：**

- 需要 single-flight/防击穿、stale-while-revalidate、发布订阅式失效：库没有提供这些能力。
- 纯同步调用栈且不想引入 asyncio：`@cache` 包装后仍返回协程，调用方必须 `await`。
- 多进程/多实例共享缓存但不想上 Redis：`InMemoryBackend` 只在进程内，重启即丢。
- 缓存值含不可 JSON 化的自定义对象，且不能接受 `PickleCoder` 的安全与跨版本成本：默认 `JsonCoder` 会把它降级成字符串。
- 需要按业务标签批量失效：只有按完整 key 或 namespace 前缀清理，没有 tag/依赖失效。

## Install & prerequisites

```bash
# shell：按需选一个安装命令
pip install use-cache                 # 仅 InMemory；唯一运行时依赖是 typing-extensions
pip install "use-cache[redis]"        # + redis>=5.0.0，提供 RedisBackend
pip install "use-cache[fastapi]"      # + fastapi、starlette，提供 FastAPI 集成
pip install "use-cache[all]"          # redis + memcached + dynamodb + fastapi
```

预期：`pip show use-cache` 显示 `0.2.1`；只装基础包且环境里没有 redis 时，`use_cache.RedisBackend` 不会被导出。

| extra | 拉取的依赖 | 用途 |
| --- | --- | --- |
| `redis` | `redis>=5.0.0` | `RedisBackend` |
| `memcached` | `aiomcache>=0.8.2` | `MemcachedBackend` |
| `dynamodb` | `aiobotocore>=2.13.1` | `DynamoDBBackend` |
| `fastapi` | `fastapi`、`starlette`（均未锁上限） | `use_cache.integrations.fastapi` |
| `test` | `pytest>=7.0.0`、`pytest-asyncio>=0.21.0`、`httpx>=0.23.0` | 仓库测试 |
| `all` | 上述所有后端 + FastAPI | 一次装齐 |

前置条件：

- Python `>=3.11`；仓库 CI 覆盖 3.11、3.12。
- Redis 后端需要一个可连接的 Redis，并把 **client 实例**传给 `RedisBackend`；client 必须是 `decode_responses=False`（默认值）。
- Memcached/DynamoDB 分别需要 `aiomcache.Client` 和已存在的 DynamoDB 表，本技能不覆盖它们的部署。

## Quick start

```python
# file: quickstart.py
import asyncio

from use_cache import CacheManager, InMemoryBackend, JsonCoder, cache

calls = 0


@cache(expire=60)
async def get_user(user_id: int) -> dict:
    global calls
    calls += 1
    return {"id": user_id, "calls": calls}


async def main() -> None:
    manager = CacheManager.init(
        backend=InMemoryBackend(),
        coder=JsonCoder,
        prefix="demo",
        expire=300,
    )

    first = await get_user(1)
    second = await get_user(1)
    print("decorator:", first, second, "executions:", calls)

    await manager.set("direct:1", JsonCoder.encode({"id": 1}))
    raw = await manager.get("direct:1")
    print("direct:", raw, JsonCoder.decode(raw))


asyncio.run(main())
```

预期输出：

- `decorator: {'id': 1, 'calls': 1} {'id': 1, 'calls': 1} executions: 1` —— 第二次调用命中缓存，函数只执行一次。
- `direct: b'{"id": 1}' {'id': 1}` —— `CacheManager.get/set` 是**原始字节**通道，编码要自己做。

## Decorator

顶层装饰器签名为 `cache(expire=None, coder=None, key_builder=None, namespace="", cache_manager=None)`。

- `cache_manager` 为空时使用 `CacheManager.get_instance()`；全局也未初始化则运行时抛 `RuntimeError`。
- `expire`、`coder`、`key_builder` 为空时取 manager 的默认值；`coder` 要传**类**（如 `JsonCoder`），不是实例。
- `namespace` 会追加到 key 中；key 形状为 `{prefix}:{namespace}:{md5(module:function:args:kwargs)}`。默认 `prefix="use-cache:"` 自带冒号，因此实际键形如 `use-cache::<md5>`。
- 可传独立的 `CacheManager(...)` 实例做测试隔离或多租户，不污染全局单例。
- 后端读/写抛异常时，装饰器会记 warning 并降级：读失败按 miss 执行函数，写失败只丢缓存，不影响本次返回值。

```python
# file: decorator_options.py
import asyncio

from use_cache import CacheManager, InMemoryBackend, JsonCoder, cache


async def main() -> None:
    manager = CacheManager(
        backend=InMemoryBackend(),
        coder=JsonCoder,
        prefix="app",
        expire=120,
    )
    calls = 0

    @cache(expire=30, namespace="users", cache_manager=manager)
    async def load(user_id: int, *, active: bool = True) -> dict:
        nonlocal calls
        calls += 1
        return {"id": user_id, "active": active, "calls": calls}

    print(await load(1))
    print(await load(1))
    print("executions:", calls)


asyncio.run(main())
```

预期输出：

- 两次 `{'id': 1, 'active': True, 'calls': 1}`。
- `executions: 1`。

同步函数也能装饰，但包装结果仍是协程，必须 `await`；且同步函数在事件循环线程里直接执行，阻塞逻辑会卡住 loop（FastAPI 集成才用线程池）。

```python
# file: sync_function.py
import asyncio

from use_cache import CacheManager, InMemoryBackend, cache


async def main() -> None:
    CacheManager.init(backend=InMemoryBackend(), prefix="sync")
    calls = 0

    @cache(expire=60)
    def add(a: int, b: int) -> int:
        nonlocal calls
        calls += 1
        return a + b

    print(await add(1, 2), calls)


asyncio.run(main())
```

预期输出：`3 1`。

`cache_one_minute`、`cache_one_hour`、`cache_one_day` 是**装饰器工厂**，要写成 `@cache_one_minute()`，不能写成 `@cache_one_minute`。自定义 `key_builder` 的调用形式是 `key_builder(func, namespace, *, args, kwargs, **extra)`，必须返回 `str`（也允许返回 awaitable）。

## FastAPI

FastAPI 路由要用 `use_cache.integrations.fastapi.cache`，不要用顶层 `use_cache.cache`。装饰顺序是 `@app.get(...)` 在上、`@cache(...)` 紧贴函数。

```python
# file: fastapi_app.py
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.testclient import TestClient

from use_cache import CacheManager, InMemoryBackend, JsonCoder
from use_cache.integrations.fastapi import cache

calls = 0


@asynccontextmanager
async def lifespan(app: FastAPI):
    CacheManager.init(
        backend=InMemoryBackend(),
        coder=JsonCoder,
        prefix="api",
        expire=300,
    )
    yield
    CacheManager.reset()


app = FastAPI(lifespan=lifespan)


@app.get("/users/{user_id}")
@cache(expire=60)
async def get_user(user_id: int):
    global calls
    calls += 1
    return {"id": user_id, "calls": calls}


if __name__ == "__main__":
    with TestClient(app) as client:
        miss = client.get("/users/1")
        hit = client.get("/users/1")
        not_modified = client.get(
            "/users/1", headers={"If-None-Match": hit.headers["etag"]}
        )
        print(
            miss.headers["x-cache-status"],
            hit.headers["x-cache-status"],
            not_modified.status_code,
        )
        print(hit.json(), "executions:", calls)
```

预期输出：

- `MISS HIT 304`
- `{'id': 1, 'calls': 1} executions: 1`

FastAPI 集成的行为边界：

- 只缓存 `GET`；`POST`、`HEAD` 等直接执行函数，不写缓存、不设缓存头。
- 请求头 `Cache-Control` **精确等于** `no-store` 时绕过缓存；精确等于 `no-cache` 时强制重算并回写。
- 命中时设置 `X-Cache-Status: HIT`、`Cache-Control: max-age=<剩余TTL>`、`ETag`；未命中设置 `X-Cache-Status: MISS`。`If-None-Match` 匹配时返回 304。
- 忘记 `CacheManager.init()` 时不会报错，而是**静默绕过缓存**（仓库测试已固定这一行为）。
- `enable_status=False` 不只是关状态头，它会关闭整个 FastAPI 缓存。
- ETag 由进程内 `hash(bytes)` 生成，跨进程/重启不稳定；多 worker 下不要把它当强一致性版本号。
- 缓存 key 只包含被装饰函数的参数；未声明为参数的 query/header/cookie 不参与 key，需要自定义 `key_builder` 才能纳入。
- 从 `fastapi-cache` 迁移可用兼容层：`FastAPICache.init(backend, prefix="fastapi-cache", expire=600, coder=None, key_builder=None, enable=True)`，并提供 `reset/get_backend/get_prefix/get_expire/get_coder/get_key_builder/get_enable/get_cache_status_header/clear`。

## Backend choices

| 场景 | 选择 | 说明 |
| --- | --- | --- |
| 单进程、开发/测试、短 TTL、丢数据可接受 | `InMemoryBackend()` | 零外部服务；进程重启即丢，不能跨 worker 共享。 |
| 多 worker、多实例、重启后仍要保留、集中清理 | `RedisBackend(client)` | 需要可连接的 Redis；客户端必须 `decode_responses=False`。 |
| 已有 Memcached，只做简单 get/set/TTL | `MemcachedBackend(mcache)` | 不支持按 namespace 清理；TTL 读取固定返回 3600。 |
| AWS 环境且已有 DynamoDB 表 | `DynamoDBBackend(table_name, region)` | 表需有 `key`/`value` 属性；用 TTL 时要在表上启用 `ttl` 属性。 |
| 需要按 namespace 清理 | InMemory 或 Redis | Memcached/DynamoDB 的 namespace 清理会抛 `NotImplementedError`。 |

```python
# file: redis_cache.py
import asyncio
import os

from redis.asyncio import Redis

from use_cache import CacheManager, JsonCoder, RedisBackend, cache


async def main() -> None:
    client = Redis.from_url(
        os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),
        decode_responses=False,
    )
    manager = CacheManager.init(
        backend=RedisBackend(client),
        coder=JsonCoder,
        prefix="app",
        expire=300,
    )
    calls = 0

    @cache(expire=30, namespace="users")
    async def get_user(user_id: int) -> dict:
        nonlocal calls
        calls += 1
        return {"id": user_id, "calls": calls}

    print(await get_user(1))
    print(await get_user(1), "executions:", calls)
    print("keys:", len(await client.keys("app:users:*")))

    await manager.clear(namespace="app:users")
    print("after clear:", await get_user(1))

    await client.aclose()
    CacheManager.reset()


asyncio.run(main())
```

预期输出：

- 两次 `{'id': 1, 'calls': 1}`，且 `executions: 1`。
- `keys: 1`。
- `after clear: {'id': 1, 'calls': 2}` —— namespace 清理后重新执行。

构造器速查：

| 后端 | 构造方式 | 备注 |
| --- | --- | --- |
| InMemory | `InMemoryBackend()` | 无参数；同一个进程内所有实例共享类级存储。 |
| Redis | `RedisBackend(redis.asyncio.Redis 或 RedisCluster)` | 不收 URL 字符串；传入的 client 不要解码响应。 |
| Memcached | `MemcachedBackend(aiomcache.Client(...))` | 不收 `host, port` 两个位置参数。 |
| DynamoDB | `DynamoDBBackend(table_name="...", region="...")` | 首次操作会懒初始化；也可显式 `await backend.init()`，用完 `await backend.close()`。 |

## Configuration matrix

| 位置 | 参数 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `CacheManager(...)` / `CacheManager.init(...)` | `backend` | 无，必填 | `Backend` 实例，不是类。 |
| 同上 | `prefix` | `"use-cache:"` | key 前缀；默认自带尾部冒号。 |
| 同上 | `expire` | `600` | 默认 TTL，单位秒。 |
| 同上 | `coder` | `JsonCoder` | 传类；manager 内部实例化。 |
| 同上 | `key_builder` | `default_key_builder` | 支持同步或异步 callable。 |
| 同上 | `enable_status` | `True` | 仅 FastAPI 集成读取；`False` 等于关闭 FastAPI 缓存。 |
| `@cache(...)` | `expire` / `coder` / `key_builder` | 继承 manager | 显式值优先；`expire=0` 会被当作未设置。 |
| `@cache(...)` | `namespace` | `""` | 追加到 key；清理时按 `{prefix}:{namespace}` 前缀。 |
| `@cache(...)` | `cache_manager` | 全局单例 | 传独立实例可做测试隔离。 |
| `FastAPICache.init(...)` | `prefix` / `expire` | `"fastapi-cache"` / `600` | 兼容层默认值，和 `CacheManager` 不同。 |

| 后端行为 | InMemory | Redis | Memcached | DynamoDB |
| --- | --- | --- | --- | --- |
| `set` 不传 TTL | TTL=0，同一秒内可能命中、下一秒过期 | 无过期时间 | `exptime=0`，永不过期 | 不写 `ttl` 属性 |
| `get_with_ttl` | 剩余秒数 | Redis TTL | 固定 `3600` | 剩余秒数；无 TTL 时 `-1` |
| `clear(namespace=...)` | 前缀匹配 | Lua `KEYS ns:*` | `NotImplementedError` | `NotImplementedError` |
| `clear(key=...)` | 1/0 | `DEL` | 1 | 1 |
| `clear()` 无参 | 清空全部 | 返回 0，不删除 | 返回 0，不删除 | 返回 0，不删除 |

## Common pitfalls

1. **初始化是同步类方法**：`CacheManager.init(...)` 不要 `await`；`CacheManager(...)` 必须传 `backend` 实例。README 旧版 `await cache_manager.init(...)` 的写法会失败。
2. **装饰器结果永远是协程**：`@cache` 包装 sync 函数后也要 `await`；只调用不 await，函数体不会执行。
3. **便捷装饰器要加括号**：`@cache_one_minute()` 正确；`@cache_one_minute` 会在调用时抛 `TypeError: ... missing 1 required positional argument: 'func'`。
4. **coder 传类不传实例**：`coder=JsonCoder` 正确；`coder=JsonCoder()` 会抛 `TypeError: 'JsonCoder' object is not callable`。
5. **`CacheManager.get/set` 不编码**：`set` 的类型标注是 `bytes`，InMemory 不校验但 Redis 会对 dict 抛 `DataError`；需要 `JsonCoder.encode/decode` 或直接用装饰器。
6. **InMemory 是进程内且类级共享**：多个 `InMemoryBackend()` 共用同一个 `_store`；`CacheManager.reset()` 不会清数据。InMemory 下应用内清空用 `await manager.clear()`，测试隔离可新建进程或清空后端。
7. **InMemory 直接调 backend 要传 TTL**：`await backend.set(key, value)` 不传 `expire` 时 TTL=0；走 `CacheManager.set` 才会补 manager 默认值。
8. **Redis/Memcached 收 client 实例**：`RedisBackend("redis://...")` 构造时不会报错，首次操作才 `AttributeError: 'str' object has no attribute ...`；`MemcachedBackend("127.0.0.1", 11211)` 会直接 TypeError；DynamoDB 用 `region=`，不是 README 里的 `region_name=`。
9. **Redis client 不要解码响应**：`decode_responses=True` 时 `get` 返回 `str`，`JsonCoder.decode` 会对它调用 `.decode()` 而失败。
10. **`clear()` 不是统一的“清空”**：只有 InMemory 无参清空；Redis/Memcached/DynamoDB 返回 0 且不删除。Redis 的 namespace 清理用 `KEYS`，大库会阻塞。
11. **FastAPI 未初始化时静默绕过**：不报错、不缓存；只有 GET 会缓存；`enable_status=False` 会整体关闭 FastAPI 缓存。
12. **ETag 不稳定**：FastAPI 集成用进程内 `hash(bytes)`，跨进程/重启可能变化，不能当持久版本号。
13. **JsonCoder 有损**：tuple 解码成 list，set/自定义对象降级成 `str`，dict 的非字符串键会变成字符串；需要精确类型用 `PickleCoder`，且只反序列化可信数据。
14. **`expire` 会写回闭包**：首次调用后装饰器记住解析结果，运行中改 manager 默认值不会影响它；`expire=0` 被当作未设置并回落到 manager 默认值，`CacheManager.set(..., expire=0)` 也一样。
15. **默认 prefix 会出现双冒号**：默认 `use-cache:` + key builder 再拼冒号，得到 `use-cache::<md5>`；按 namespace 清理时要传实际前缀，如 `app:users`。
16. **两个 `cache` 同名但不同**：顶层 `use_cache.cache` 是框架无关版；FastAPI 路由必须用 `use_cache.integrations.fastapi.cache`，否则不会注入 Request/Response，也没有缓存头。

## Validation

仓库自身基线：

```bash
# shell：在仓库根目录执行
uv sync --extra test --extra redis --extra fastapi
uv run pytest -q
```

预期：本机没有 Redis 服务时 `17 passed, 2 skipped`（2 个 Redis 用例跳过）；`127.0.0.1:6379` 有 Redis 时 `19 passed`。

隔离环境验证（不要复用仓库 `.venv`）：

```bash
# shell：安装发布版并检查公开 API
uv venv /tmp/use-cache-skill-venv --python 3.11
uv pip install --python /tmp/use-cache-skill-venv/bin/python "use-cache[all,test]==0.2.1"
/tmp/use-cache-skill-venv/bin/python check_public_api.py
```

如果验证的是仓库源码，把安装命令换成 `uv pip install --python /tmp/use-cache-skill-venv/bin/python -e ".[all,test]"`。预期输出 `public API OK: 17 names`。

```python
# file: check_public_api.py
import use_cache

REQUIRED = [
    "CacheManager",
    "cache",
    "cache_one_minute",
    "cache_one_hour",
    "cache_one_day",
    "Backend",
    "Coder",
    "KeyBuilder",
    "InMemoryBackend",
    "JsonCoder",
    "PickleCoder",
    "StringCoder",
    "default_key_builder",
    "simple_key_builder",
    "RedisBackend",
    "MemcachedBackend",
    "DynamoDBBackend",
]

missing = [name for name in REQUIRED if not hasattr(use_cache, name)]
assert not missing, f"missing: {missing}"
print(f"public API OK: {len(REQUIRED)} names")
```

接入后的行为验收：

- 连续两次调用同一被装饰函数，函数体只执行一次。
- FastAPI 连续两次 GET 依次得到 `X-Cache-Status: MISS`、`HIT`；带第一次的 ETag 发 `If-None-Match` 得到 304。
- Redis 后端下用 `TTL <key>` 确认过期时间大于 0；`manager.clear(namespace=...)` 后同一 key 会重新执行。

## Version & compatibility

- **基准**：`use-cache 0.2.1`（tag `0.2.1`，commit `9bd3ac9`，2026-12-17）；PyPI 元数据 `Requires-Python >=3.11`、MIT。
- **Python 边界**：0.2.0 要求 `>=3.11`，classifiers 与 CI 覆盖 3.11/3.12；0.1.0 曾支持 `>=3.8`，升级到 0.2.0 前要先抬 Python 版本。
- **依赖下限**：`typing-extensions>=4.1.0`；`redis>=5.0.0`；`aiomcache>=0.8.2`；`aiobotocore>=2.13.1`。FastAPI/starlette 未锁上限，本文件在仓库 `.venv`（FastAPI 0.163.2、starlette 1.3.1、redis 6.4.0、Python 3.11.15）和隔离 venv（FastAPI 0.167.0、starlette 1.10.0、redis 8.2.0）上各跑通一次。
- **FastAPI 兼容风险**：集成依赖 `fastapi.dependencies.utils` 的 `get_typed_signature`/`get_typed_return_annotation` 和 `run_in_threadpool`，FastAPI 大版本升级可能破坏签名注入；对稳定性敏感时给 FastAPI 加上限。
- **版本号**：0.2.1 起 `use_cache.__version__` 从已安装包元数据读取，与 `importlib.metadata.version("use-cache")` 一致；0.2.0 及更早的包内写死 `0.1.0`，遇到旧版本不要信 `__version__`。
- **API 稳定性**：项目仍是 0.x，minor 版本可能承载 breaking change（0.2.0 已抬 Python 下限）；建议约束为 `use-cache>=0.2,<0.3`。
- **发布边界**：`skills/use-cache/SKILL.md` 只存在于仓库，不会进入 wheel；wheel 只包含 `use_cache/` 包。
