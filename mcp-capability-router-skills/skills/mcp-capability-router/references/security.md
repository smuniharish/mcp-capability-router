# Security

## Isolation

- Use one `MCPRuntime` per tenant or trust boundary. Default in-memory state is
  local to the runtime; separate runtimes do not isolate a shared backend.
- Keep credentials and backing state separate across trust boundaries, including
  custom registries, retrieval indexes, refresh state, circuit storage, and caches.
- Scope agents to the servers they need with `RouteToolsRequest(server_id=...)`,
  or `CapabilityRoutingConfig(runtime=runtime, server_id=...)` from
  `mcp_capability_router.integrations.langchain`.
- A gateway from `as_mcp_server` can call the tools exposed by each server's
  registration. Serve it over HTTP only behind authentication.

## Credentials

- Pass credentials through the target or its `client_options`, such as
  `client_options={"auth": token}` or `StreamableHttpTransport(url, headers=...)`,
  or read them in an adapter factory:

```python
def crm_adapter() -> FastMCPAdapter:
    return FastMCPAdapter(
        FastMCPConfig(
            target="https://crm.example.com/mcp", client_options={"auth": vault.token("crm")}
        )
    )


await runtime.register(RegisterServerRequest(server_id="crm", adapter_factory=crm_adapter))
```

- Never put credentials in tool arguments, prompts, capability metadata, or logs.
- The router does not log tool arguments, results, or credentials; metrics carry only
  identifiers.

## Restrict tools

Tools expose their annotations as `read_only`, `destructive`, `idempotent`, and
`open_world`. Enforce policy in an interceptor so that it applies to every caller,
including the gateway:

```python
async def read_only(request: InterceptorRequest) -> Any:
    capability = request.context.capability
    if isinstance(capability, Tool) and not capability.read_only:
        msg = f"{capability.capability_id} may change data"
        raise AuthorizationError(msg)
    return await request.call_next()
```

- Annotations are hints from the server; prefer explicit allow-lists of capability
  IDs for authorization. Set `RegisterServerRequest(capability_filter=...)` to
  restrict both discovery and use of capabilities already in the registry.
- Require human approval for destructive tools with LangChain's
  `HumanInTheLoopMiddleware` and a checkpointer.
- Bound runaway agents with `RuntimeConfig.max_concurrency`, and the policy's
  `max_concurrency`, `rate_limiter`, and `operation_timeout`.

## Untrusted content

- Tool descriptions, resource contents, prompts, and tool results reach models and can
  carry prompt injection. Register only trusted servers; pin versions of local
  servers.
- Automatic refreshes add new tools immediately. For servers outside your control,
  refresh manually after review, or filter with an allow-list.
- stdio servers run with the process's permissions; scope them, such as the
  Filesystem server to one directory, or run them in a container.
